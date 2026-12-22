"""Read the player's Codex progress from a PSS snapshot (read-only).

Proto.CodexData objects carry `id_` (config id) and a `detail_` pointer to
Proto.CodexCreatureData where `maxStars_` is the player's highest collected
star count. maxStars > 0 means the creature is unlocked/collected.

The object list is cached per validated game process identity: PID + full image
path + creation time (not PID alone, which Windows can reuse). Each capture
re-reads every cached object, so newly collected creatures become visible
immediately without rescanning the whole heap. A full scan is only needed on
the first capture after a game restart (or if the cache is stale).
"""
import errno
import json
import os
import struct
import time

from runtime_reader import Reader

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
STAR_PATH = os.path.join(STATE, "star_map.json")
STAR_OWNER_PATH = os.path.join(STATE, "star_map_owner.json")
CACHE_PATH = os.path.join(STATE, "codex_objects.json")
CODEX_CLASS = 38755
CODEX_CREATURE_CLASS = 36663  # Proto.CodexCreatureData
CACHE_VERSION = 3
MAX_STARS = 3

# Proto.CodexData fields
OFF_DETAIL = 0x20       # Proto.CodexCreatureData* (oneof detail)
OFF_ID = 0x48           # uint32 config id
# Proto.CodexCreatureData field
OFF_MAX_STARS = 0x54    # uint32


def star_path(uid=0):
    """Per-account Codex history. star_map.json is the current account's copy
    for the page/launcher; the per-UID file keeps different accounts separate."""
    try:
        uid = int(uid or 0)
    except (TypeError, ValueError):
        uid = 0
    return os.path.join(STATE, f"star_map_{uid}.json") if uid > 0 else STAR_PATH


def _atomic_json(path, data):
    tmp = path + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump(data, f, ensure_ascii=False, separators=(",", ":"))
    os.replace(tmp, path)


def _scan_objects(snap, klass):
    """Find all heap objects whose first word is the CodexData class pointer."""
    if hasattr(snap, "find_heap_class"):
        return snap.find_heap_class(klass)
    needle = struct.pack("<Q", klass)
    out = []
    for m in snap.regions():
        if not (0x70000000000 <= m["base"] < 0x80000000000):
            continue
        if m["state"] != 0x1000 or (m["protect"] & 0x100):
            continue
        if (m["protect"] & 0xFF) not in (2, 4, 8):
            continue
        for off in range(0, m["size"], 4 * 1024 * 1024):
            base = m["base"] + off
            size = min(4 * 1024 * 1024, m["size"] - off)
            try:
                data = snap.read(base, size)
            except Exception:
                continue
            pos = 0
            while True:
                i = data.find(needle, pos)
                if i < 0:
                    break
                pos = i + 8
                p = base + i
                if p % 8:
                    continue
                try:
                    if snap.u64(p) == klass:
                        out.append(p)
                except Exception:
                    pass
    return out


def _read_entry(snap, addr, klass, creature_klass):
    b = snap.read(addr, 0x58)
    if struct.unpack_from("<Q", b, 0)[0] != klass:
        raise ValueError("stale CodexData object")
    cid = struct.unpack_from("<I", b, OFF_ID)[0]
    if not cid:
        raise ValueError("empty CodexData id")
    detail = struct.unpack_from("<Q", b, OFF_DETAIL)[0]
    stars = 0
    if detail:
        try:
            # CodexData.detail_ is a oneof: cloth/furniture/flower/.../creature.
            # Only CodexCreatureData has maxStars_; reading +0x54 from other
            # detail classes produces bogus values like 16842752.
            if snap.u64(detail) != creature_klass:
                return cid, None
            db = snap.read(detail, 0x60)
            stars = struct.unpack_from("<I", db, OFF_MAX_STARS)[0]
        except Exception:
            stars = 0
    return cid, stars


def _read_all(snap, klass, addresses, creature_klass):
    out = {}
    bad = 0
    creatures = 0
    duplicates = 0
    conflicts = 0
    invalid_stars = 0
    for addr in addresses:
        try:
            cid, stars = _read_entry(snap, addr, klass, creature_klass)
            if stars is None:
                continue
            creatures += 1
            # maxStars_ is a small 0..3 value. Values outside that range are
            # not a real codex value and must not unlock every species.
            if not (0 <= stars <= MAX_STARS):
                invalid_stars += 1
                continue
            key = str(cid)
            old = out.get(key)
            if old is not None:
                duplicates += 1
                if old != stars:
                    conflicts += 1
            if old is None or stars > old:
                out[key] = stars
        except Exception:
            bad += 1
    return out, bad, creatures, duplicates, conflicts, invalid_stars


def collect(snap, pid=None, scan=False, identity=None, uid=0, reader=None):
    """Refresh the current account's Codex map from a PSS snapshot.

    Returns the fresh {config_id: maxStars} map. `scan=True` forces a full
    heap scan; otherwise cached object addresses are re-read. Progress is
    merged only into the same UID's history, never across accounts.
    """
    reader = reader if reader is not None else Reader(snap)
    klass = reader.klass(CODEX_CLASS)
    if not klass:
        raise RuntimeError("CodexData class not found")
    creature_klass = reader.klass(CODEX_CREATURE_CLASS)

    cache = {}
    if not scan and os.path.exists(CACHE_PATH):
        try:
            with open(CACHE_PATH, encoding="utf8") as f:
                cache = json.load(f)
        except Exception:
            cache = {}

    addresses = None
    ident = identity or getattr(snap, "identity", None) or {}
    ident_ok = (cache.get("pid") == pid and
                cache.get("image_path") == ident.get("image_path") and
                cache.get("create_time") == ident.get("create_time"))
    if (not scan and cache.get("version") == CACHE_VERSION and ident_ok and
            cache.get("class") == CODEX_CLASS and
            cache.get("creature_class") == CODEX_CREATURE_CLASS and cache.get("objects")):
        addresses = [int(a, 16) for a in cache["objects"]]
        out, bad, creatures, duplicates, conflicts, invalid_stars = _read_all(
            snap, klass, addresses, creature_klass)
        print(f"codex_cache objects={len(addresses)} creatures={creatures} "
              f"configs={len(out)} duplicate_entries={duplicates} conflicts={conflicts} "
              f"bad={bad} invalid_stars={invalid_stars}", flush=True)
        # A moved/garbage-collected object invalidates the cached list.
        if bad and bad > max(2, len(addresses) // 50):
            addresses = None
            out = {}

    if addresses is None:
        t0 = time.time()
        addresses = _scan_objects(snap, klass)
        out, bad, creatures, duplicates, conflicts, invalid_stars = _read_all(
            snap, klass, addresses, creature_klass)
        print("codex_scan", len(addresses), "objects", round(time.time() - t0, 2),
              "s", "creatures", creatures, "configs", len(out),
              "duplicate_entries", duplicates, "conflicts", conflicts,
              "bad", bad, "invalid_stars", invalid_stars, flush=True)
        _atomic_json(CACHE_PATH, {
            "version": CACHE_VERSION,
            "pid": pid,
            "image_path": ident.get("image_path"),
            "create_time": ident.get("create_time"),
            "class": CODEX_CLASS,
            "creature_class": CODEX_CREATURE_CLASS,
            "objects": [hex(a) for a in addresses],
        })

    try:
        uid = int(uid or 0)
    except (TypeError, ValueError):
        uid = 0
    target = star_path(uid)
    # Merge only the SAME account's previous progress. The old global
    # star_map.json was shared by every account, so switching accounts showed
    # the previous account's unlocked species. Unknown UID => fresh map only.
    if uid > 0:
        try:
            with open(target, encoding="utf-8-sig") as f:
                existing = json.load(f)
        except FileNotFoundError:
            existing = {}
        except ValueError as exc:
            raise OSError(errno.EIO, "Unreadable Codex history", target) from exc
        # Preserve inaccessible or damaged history instead of replacing it
        # with a partial set of stars after a transient file error.
        if not isinstance(existing, dict):
            raise OSError(errno.EIO, "Invalid Codex history", target)
        for key, value in existing.items():
            # Keep compatibility with legacy single-digit strings, but never
            # coerce booleans, fractions or values outside the Codex range.
            if isinstance(value, str) and len(value) == 1 and value in "0123456789":
                value = int(value)
            if type(value) is not int or not 0 <= value <= MAX_STARS:
                raise OSError(errno.EIO, "Invalid Codex star count", target)
            old_stars = value
            try:
                new_stars = int(out.get(key, 0))
            except (TypeError, ValueError):
                new_stars = 0
            if key not in out or old_stars > new_stars:
                out[key] = old_stars

    # Persist the account history and the current-view copy the page and
    # launcher Codex window already consume.
    if uid > 0:
        _atomic_json(target, out)
        _atomic_json(STAR_PATH, out)
        _atomic_json(STAR_OWNER_PATH, {"uid": uid})
    else:
        # Never leave another account's owner attached to an anonymous view.
        _atomic_json(STAR_OWNER_PATH, {"uid": 0})
        _atomic_json(STAR_PATH, out)
    return out
