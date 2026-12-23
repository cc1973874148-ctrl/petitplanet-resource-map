"""Local wildlife observations. No game access: consume published map data only."""
from contextlib import closing
from datetime import datetime, timedelta, timezone
import hashlib
import json
import math
from pathlib import Path
import secrets
import sqlite3
import time

import wildlife_species

ZONE = timezone(timedelta(hours=8))
CATEGORIES = ("building", "furniture", "flower", "tree", "bush")


def _digest(salt, *values):
    raw = json.dumps(values, separators=(",", ":"), ensure_ascii=True).encode("ascii")
    return hashlib.sha256(salt + raw).hexdigest()[:32]


def _number(value):
    text = str(value)
    return text if text.isascii() and text.isdecimal() and 0 < len(text) <= 20 and int(text) > 0 else ""


def landmarks(salt, entities, bounds, height):
    """Prefer stationary, personalised fixtures. Don't key on minerals, terrain
    paint/overlays, account name or a process address. Keep only salted digests.
    A bottom-k sample bounds storage and tolerates small layout edits.
    """
    if not height or len(bounds) != 4 or not all(isinstance(v, (int, float)) and math.isfinite(v) for v in bounds):
        raise ValueError("missing terrain")
    groups = {kind: set() for kind in CATEGORIES}
    flowers = set()
    for item in entities:
        kind = item.get("category")
        if kind not in groups:
            continue
        guid, cfg = _number(item.get("guid")), _number(item.get("config_id"))
        pos = item.get("grid_xy") or ()
        # High-ID scene templates include copies of buildings at the origin.
        if not guid or int(guid) >= 10**15 or not cfg or len(pos) < 2:
            continue
        x, y = pos[:2]
        if not (bounds[0] - 20 <= x <= bounds[2] + 20 and bounds[1] - 20 <= y <= bounds[3] + 20):
            continue
        # Flower variants can change every capture without a plant moving.
        # Keep the old digest for compatibility with pre-fix visit records.
        if kind == "flower":
            flowers.add(_digest(salt, kind, guid, round(x*10), round(y*10))[:20])
        groups[kind].add(_digest(salt, kind, guid, cfg, round(x*10), round(y*10))[:20])
    return {
        "land": _digest(salt, bounds, height),
        "buildings": sorted(groups["building"])[:32],
        "placed": sorted(groups["furniture"])[:48],
        "layout": sorted(groups["furniture"] | flowers)[:80],
        "decor": sorted(groups["furniture"] | groups["flower"])[:80],
        "plants": sorted(groups["tree"] | groups["bush"])[:48],
    }


def _strong(sig):
    return (len(sig["buildings"]) >= 3 and len(sig["placed"]) >= 6 and len(sig["decor"]) >= 16
            and len(sig["plants"]) >= 8)


def _overlap(left, right, key):
    a, b = left[key], right[key]
    if not a and not b:
        return 1.0
    return len(set(a).intersection(b)) / max(len(a), len(b))


def _same_decor(left, right):
    if "layout" in left and "layout" in right:
        return _overlap(left, right, "layout") >= .90
    # Legacy signatures cannot reconstruct the positions separately. Only
    # bridge changed decor with substantial, identical independent evidence.
    return (_overlap(left, right, "decor") >= .90 or
            (len(left["buildings"]) >= 8 and len(left["placed"]) >= 24
             and len(left["plants"]) >= 24
             and all(left[k] == right[k] for k in ("buildings", "placed", "plants"))))


def same_island(left, right):
    """Conservative across visits. Similar terrain alone is never proof."""
    return (_strong(left) and _strong(right) and left["land"] == right["land"]
            and _overlap(left, right, "buildings") >= .90
            and _overlap(left, right, "placed") >= .90
            and _same_decor(left, right)
            and _overlap(left, right, "plants") >= .85)


def _continuous(first, now):
    # A process can reuse the same core address after travelling. Do not
    # accept weaker evidence simply because no process change was detected.
    if _strong(first) or _strong(now):
        return same_island(first, now)
    # A weak map has no cross-visit matching. Within the same instance,
    # ignore only the legacy flower variants, not placement or terrain.
    return all(first[k] == now[k] for k in ("land", "buildings", "placed", "layout", "plants"))


_SCHEMA = """
CREATE TABLE IF NOT EXISTS settings (key TEXT PRIMARY KEY, value TEXT NOT NULL);
CREATE TABLE IF NOT EXISTS islands (
 id INTEGER PRIMARY KEY AUTOINCREMENT, actor TEXT NOT NULL, name TEXT NOT NULL,
 signature TEXT NOT NULL, strong INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS separate_accounts ON islands(actor, strong);
CREATE TABLE IF NOT EXISTS visits (
 id INTEGER PRIMARY KEY AUTOINCREMENT, island INTEGER NOT NULL REFERENCES islands(id),
 first_at INTEGER NOT NULL, last_at INTEGER NOT NULL, samples INTEGER NOT NULL,
 source TEXT NOT NULL, signature TEXT NOT NULL, visible INTEGER NOT NULL, skipped INTEGER NOT NULL);
CREATE INDEX IF NOT EXISTS visits_on_island ON visits(island);
CREATE TABLE IF NOT EXISTS seen (
 visit INTEGER NOT NULL REFERENCES visits(id), token TEXT NOT NULL,
 kind TEXT NOT NULL, config INTEGER NOT NULL, star TEXT NOT NULL, quality TEXT NOT NULL,
 first_at INTEGER NOT NULL, baseline INTEGER NOT NULL, PRIMARY KEY(visit, token)) WITHOUT ROWID;
"""


class Conflict(Exception):
    """The selected island/visit no longer belongs to this view."""


def _read_table(path):
    try:
        obj = json.loads(path.read_text(encoding="utf-8-sig"))
        return obj if isinstance(obj, dict) else {}
    except (ValueError, OSError):
        return {}


def _verify(state, candidate):
    """Do not fall back to discovery, configured UID or a cached terrain."""
    player = state.get("player") or {}
    uid = _number(player.get("player_uid"))
    guid = _number(player.get("guid"))
    ident = candidate.get("identity") or {}
    core = ident.get("core")
    profile = candidate.get("profile")
    created = _number(candidate.get("created"))
    pid = _number(state.get("pid"))
    if not (uid and guid and uid == _number(player.get("uid"))
            and guid == _number(ident.get("player_guid")) and created and pid
            and isinstance(core, str) and core.startswith("0x") and int(core, 16) > 0
            and profile in ("domestic", "international")
            and candidate.get("ready") is True and candidate.get("hash")
            and ident == candidate.get("finished_identity")
            and (state.get("capture_analysis") or {}).get("schema_ok") is True):
        return None
    directory = (state.get("players") or {}).get(guid)
    if directory and _number(directory.get("uid")) != uid:
        return None
    return (profile, uid), (pid, created, core, guid)


class History:
    """Called under the server's history lock. Nothing here starts a capture."""

    def __init__(self, folder):
        self.folder = Path(folder)
        self.path = self.folder / "wildlife.sqlite3"
        self.salt = None
        self.names = None
        self.pause("empty")

    def pause(self, reason):
        self.reason = reason
        self.salt = None
        self.account = self.instance = self.signature = self.current = None
        self.revision = secrets.token_hex(16)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=.35)
        db.row_factory = sqlite3.Row
        db.execute("PRAGMA foreign_keys = ON")
        return db

    def _init(self, db):
        db.execute("PRAGMA journal_mode=WAL")
        db.executescript(_SCHEMA)
        db.execute("INSERT OR IGNORE INTO settings VALUES ('salt', ?)", (secrets.token_hex(16),))
        db.commit()
        return bytes.fromhex(db.execute("SELECT value FROM settings WHERE key='salt'").fetchone()[0])

    def _validate(self, db):
        # A backup can replace the file with another database whose integer
        # IDs happen to be identical. Never reuse cached ownership on its own.
        if self.current is None:
            return
        current = db.execute("""
            SELECT i.id, v.signature FROM visits v JOIN islands i ON i.id=v.island
            WHERE v.id=? AND i.actor=? AND
                  (SELECT value FROM settings WHERE key='salt')=?
            """, (self.current, self.account, self.salt.hex())).fetchone()
        if not current or json.loads(current["signature"]) != self.signature:
            raise Conflict()
        return current["id"]

    def _catalog(self):
        if self.names is None:
            tables = _read_table(self.folder / "terrain_names.json")
            self.names = {**tables.get("official_names_by_config", {}),
                          **tables.get("names_by_config", {})}
            self.qualities = _read_table(self.folder / "quality_by_config.json")
            self.quality_names = _read_table(self.folder / "quality_by_name.json")

    @staticmethod
    def _new_island(db, actor, sig):
        return db.execute("INSERT INTO islands(actor,name,signature,strong) VALUES (?,'',?,?)",
                          (actor, json.dumps(sig), int(_strong(sig)))).lastrowid

    def _start(self, db, actor, sig, now):
        # Only one unambiguous candidate may be reused. Compare against fixed
        # reference layouts, never a chain of incrementally drifting samples.
        matches = []
        if _strong(sig):
            rows = db.execute("SELECT id,signature FROM islands WHERE actor=? AND strong=1", (actor,))
            for row in rows:
                if same_island(json.loads(row["signature"]), sig):
                    matches.append(row)
                    if len(matches) > 1:
                        break
        if len(matches) == 1:
            island, source = matches[0]["id"], "match"
            # Upgrade once, retaining the original visit for manual correction.
            if "layout" not in json.loads(matches[0]["signature"]):
                db.execute("UPDATE islands SET signature=? WHERE id=?", (json.dumps(sig), island))
        else:
            island = self._new_island(db, actor, sig)
            source = "new" if _strong(sig) else "separate"
        return db.execute("""INSERT INTO visits(island,first_at,last_at,samples,source,signature,visible,skipped)
            VALUES (?,?,?,0,?,?,0,0)""", (island, now, now, source, json.dumps(sig))).lastrowid

    def record(self, state, candidate, terrain):
        identity = _verify(state, candidate)
        if not identity:
            self.pause("uncertain")
            return
        owner, instance = identity
        bounds = terrain.get("island_bounds") or []
        height = terrain.get("grid_heights_b64")
        if not height or len(bounds) != 4:
            self.pause("uncertain")
            return
        self._catalog()
        items, skipped = wildlife_species.observe(state, bounds, self.qualities,
                                                   self.names, self.quality_names)
        now = int(time.time())
        if self.salt and not self.path.is_file():
            self.pause("unavailable")
        with closing(self._connect()) as db, db:
            salt = self.salt or self._init(db)
            db.execute("BEGIN IMMEDIATE")
            self._validate(db)
            actor = _digest(salt, *owner)
            sig = landmarks(salt, state["entities"], bounds, height)
            # Sparse travel maps can share the same flat height grid and even
            # reuse a game instance. A change to their already available tile
            # data breaks continuity. Never use a tile match to join visits.
            if not _strong(sig):
                instance = (*instance, candidate["hash"])
            new = (self.current is None or self.account != actor or instance != self.instance
                   or not _continuous(self.signature, sig))
            visit = self._start(db, actor, sig, now) if new else self.current
            db.execute("""UPDATE visits SET last_at=?, samples=samples+1, visible=?, skipped=?
                          WHERE id=?""", (now, len(items), skipped, visit))
            # A missing individual in an intervening frame does not re-arm its
            # counter. If a later frame resolves unknown attributes, fill them in.
            db.executemany("""
                INSERT INTO seen VALUES (?,?,?,?,?,?,?,?)
                ON CONFLICT(visit,token) DO UPDATE SET
                    star=CASE WHEN seen.star='unknown' THEN excluded.star ELSE seen.star END,
                    quality=CASE WHEN seen.quality='unknown' THEN excluded.quality ELSE seen.quality END
                WHERE (seen.star='unknown' AND excluded.star!='unknown')
                   OR (seen.quality='unknown' AND excluded.quality!='unknown')
                """, ((visit, _digest(salt, it["kind"], it["id"], it["config"]),
                       it["kind"], it["config"], it["star"], it["quality"], now, int(new))
                      for it in items))
        self.salt = salt
        if new:
            self.account, self.instance, self.signature = actor, instance, sig
            self.current = visit
            self.revision = secrets.token_hex(16)
        self.reason = "ready"

    def report(self, island=0, visit=0, span="all"):
        result = {"status": self.reason, "current": self.current, "revision": self.revision}
        if self.current is None:
            return result
        if span not in ("all", "today", "week"):
            raise ValueError("span")
        with closing(self._connect()) as db:
            db.execute("BEGIN")
            current = self._validate(db)
            island = island or current
            islands = [dict(row) for row in db.execute("""
                SELECT i.id,i.name,i.strong,MAX(v.last_at) AS last_at,COUNT(*) AS visits
                FROM islands i JOIN visits v ON i.id=v.island
                WHERE i.actor=? GROUP BY i.id ORDER BY last_at DESC,i.id DESC""", (self.account,))]
            if not any(i["id"] == island for i in islands):
                raise Conflict()
            visits = [dict(row) for row in db.execute("""
                SELECT id,first_at,last_at,samples,source,visible,skipped
                FROM visits WHERE island=? ORDER BY id DESC""", (island,))]
            if visit and not any(v["id"] == visit for v in visits):
                raise Conflict()
            midnight = datetime.now(ZONE).replace(hour=0, minute=0, second=0, microsecond=0)
            cutoff = {"all": 0, "today": int(midnight.timestamp()),
                      "week": int((midnight - timedelta(days=6)).timestamp())}[span]
            # An animal left on the island across two visits still counts
            # once. Apply date filters to first sighting, not last recapture.
            rows = db.execute("""
                WITH first_seen AS (
                    SELECT s.token, MIN(s.visit) AS first_visit,
                           MIN(CASE WHEN s.star!='unknown' THEN s.visit END) AS star_visit,
                           MIN(CASE WHEN s.quality!='unknown' THEN s.visit END) AS quality_visit
                    FROM visits v JOIN seen s ON s.visit=v.id
                    WHERE v.island=? AND (?=0 OR v.id=?)
                    GROUP BY s.token
                )
                SELECT s.kind,s.config,COALESCE(st.star,'unknown') AS star,
                       COALESCE(q.quality,'unknown') AS quality,1-s.baseline AS fresh,COUNT(*) AS n
                FROM first_seen f JOIN seen s ON s.visit=f.first_visit AND s.token=f.token
                LEFT JOIN seen st ON st.visit=f.star_visit AND st.token=f.token
                LEFT JOIN seen q ON q.visit=f.quality_visit AND q.token=f.token
                WHERE s.first_at>=? GROUP BY 1,2,3,4,5
                """, (island, visit, visit, cutoff))
            result.update(island=island, visit=visit, active_island=current, islands=islands,
                          visits=visits, counts=[dict(r) for r in rows], span=span)
            return result

    def edit(self, body):
        if not self.current or body.get("revision") != self.revision:
            raise Conflict()
        item = body.get("island")
        if type(item) is not int or item <= 0:
            raise ValueError("bad island")
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            self._validate(db)
            def owned(key):
                return db.execute("SELECT id FROM islands WHERE actor=? AND id=?",
                                  (self.account, key)).fetchone()
            if not owned(item):
                raise Conflict()
            if body.get("action") == "rename":
                name = body.get("name")
                if not (isinstance(name, str) and 1 <= len(name.strip()) <= 24 and name.isprintable()):
                    raise ValueError("name")
                db.execute("UPDATE islands SET name=? WHERE id=?", (name.strip(), item))
                target = item
            elif body.get("action") == "move":
                visit, target = body.get("visit"), body.get("target")
                if type(visit) is not int or type(target) is not int or target < 0 or target == item:
                    raise ValueError("bad visit")
                row = db.execute("SELECT signature FROM visits WHERE id=? AND island=?",
                                 (visit, item)).fetchone()
                if not row or (target and not owned(target)):
                    raise Conflict()
                if not target:
                    target = self._new_island(db, self.account, json.loads(row["signature"]))
                db.execute("UPDATE visits SET island=?,source='manual' WHERE id=?", (target, visit))
                # A correction can move away the only visit that supplied a
                # reference layout. Never match new arrivals to that stale
                # layout. Keep the original reference if it is still present.
                remaining = db.execute("""
                    SELECT v.signature, v.signature=i.signature AS original
                    FROM visits v JOIN islands i ON i.id=v.island
                    WHERE v.island=? ORDER BY original DESC, v.id LIMIT 1
                    """, (item,)).fetchone()
                if not remaining:
                    db.execute("DELETE FROM islands WHERE id=?", (item,))
                elif not remaining["original"]:
                    reference = remaining["signature"]
                    db.execute("UPDATE islands SET signature=?,strong=? WHERE id=?",
                               (reference, int(_strong(json.loads(reference))), item))
            else:
                raise ValueError("unknown action")
        self.revision = secrets.token_hex(16)
        return {"island": target}
