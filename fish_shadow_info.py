"""PSS-only fish shadow group resolver for the independent v1.0.3 test build.

Reads the PSS snapshot through runtime_reader.Reader and returns fish_groups
entries keyed to the fish-shadow entities already present in state.entities.

No bridge/injection is used.  Star mapping is currently the experimental
1 -> 1, 50 -> 2, 99 -> 3 rule, to be validated in-game.
"""
from __future__ import annotations
import struct

LAST_DEBUG = {}


def _scan(snap, klass, limit=3000):
    if hasattr(snap, "find_heap_class"):
        return snap.find_heap_class(klass, limit=limit)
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
                p = base + i
                pos = i + 8
                if p % 8:
                    continue
                try:
                    if snap.u64(p) == klass:
                        out.append(p)
                        if limit is not None and len(out) >= limit:
                            return out
                except Exception:
                    pass
    return out


def _star(scale):
    if scale is None:
        return None
    try:
        v = float(scale)
    except Exception:
        return None
    if v <= 0:
        return None
    # Same thresholds as the page; tolerate in-between/rounded sizes instead
    # of requiring exact 1.0 / 50.0 / 99.0 (this made some fish lose their star
    # while their species quality was still available).
    if v >= 90:
        return 3
    if v >= 30:
        return 2
    return 1


def collect(snap, reader, entities, fast=None, meta=None):
    # logical fish instances captured from the PSS snapshot
    entitydata = {}
    for p in _scan(snap, reader.klass(35044), None):
        try:
            cfg = snap.u32(p + 0x18c)
            if not (41000 <= cfg <= 41500):
                continue
            guid = snap.u64(p + 0x208)
        except Exception:
            continue
        # Read the optional fields independently: a failed king/color read must
        # not discard a valid size/star. This was one cause of "quality only".
        scale = None; color_id = 0; king = False
        try:
            scale = struct.unpack("<d", snap.read(p + 0x1e8, 8))[0]
        except Exception:
            pass
        try:
            color_id = snap.u32(p + 0x1d4)
        except Exception:
            pass
        try:
            king = bool(snap.read(p + 0x1ad, 1)[0])
        except Exception:
            pass
        entitydata[(cfg, str(guid))] = (scale, _star(scale), color_id, king, hex(p))

    moves = []
    for p in _scan(snap, reader.klass(22648), 128):
        try:
            lf = snap.u64(p + 0x60)
            if lf:
                moves.append((lf, struct.unpack("<3f", snap.read(p + 0x90, 12))))
        except Exception:
            pass

    fish = []
    for lf in _scan(snap, reader.klass(1466), 128):
        if not lf:
            continue
        try:
            pos = None
            for lfp, mp in moves:
                if lfp == lf:
                    pos = mp
                    break
            fast_obj = snap.u64(lf + 0x20)
            cfg = snap.u32(fast_obj + 0x20) if fast_obj else 0
            fid = snap.u64(lf + 0x30)
            serial = snap.u32(lf + 0x38)
            # Full entity table (fast.positions) contains the logical fish
            # entity even when it has no model path and is filtered from the
            # displayed entity list.  Identity: x30 == guid, config matches,
            # x38 == entity serial (fast.active[guid]).
            epos = None
            eident = False
            if fast:
                key = str(fid)
                ppos = (fast.get("positions") or {}).get(key)
                emeta = (meta or {}).get(key) or {}
                eser = (fast.get("active") or {}).get(key)
                if (ppos and any(abs(float(v)) > 0.01 for v in ppos)
                        and emeta.get("config_id") == cfg
                        and (eser is None or int(eser) == int(serial))):
                    epos = tuple(float(v) for v in ppos[:3])
                    eident = True
            # lcFishMove position is authoritative for moving fish.  Some fish
            # have it zeroed (e.g. freshly spawned/stationary); lcfish+0x80 is
            # the fish-object interaction component and its +0x40 Vector3 is
            # the preserved anchor/spawn position.  Use it only as a fallback.
            q80 = snap.u64(lf + 0x80)
            anchor = None
            if q80:
                try:
                    anchor = struct.unpack("<3f", snap.read(q80 + 0x40, 12))
                except Exception:
                    anchor = None
            if (pos is None) or (abs(pos[0]) < 0.01 and abs(pos[2]) < 0.01):
                if epos is not None:
                    pos = epos
                elif anchor and (abs(anchor[0]) > 0.01 or abs(anchor[2]) > 0.01):
                    pos = anchor
            fish.append({"lcfish": lf, "cfg": cfg, "fish_id": str(fid),
                         "serial": serial, "entity_pos": epos, "entity_ident": eident,
                         "pos": pos, "anchor": anchor, "scale": None, "star": None})
        except Exception:
            pass
    for f in fish:
        ed = entitydata.get((f["cfg"], f["fish_id"]))
        if ed:
            f["scale"], f["star"], f["color_id"], f["is_fish_king"], f["edata"] = ed
        if f["pos"] is None:
            f["pos"] = (0.0, 0.0, 0.0)

    # group fish-shadow entities
    return _resolve_groups(entities, fish)


def _point(value, dimensions):
    import math

    if not isinstance(value, (list, tuple)) or len(value) != dimensions:
        return None
    try:
        if all(type(v) in (int, float) and math.isfinite(v) for v in value):
            return tuple(value)
    except OverflowError:
        pass
    return None


def _shadow_groups(entities):
    # Only small shadows form schools. A normal shadow is an independent
    # marker even if its size and position coincide with another marker.
    groups = {}
    seen = set()
    for e in entities or ():
        if not isinstance(e, dict):
            continue
        asset = str(e.get("asset_path") or "").lower()
        if "3_fish" not in asset or "shadow" not in asset:
            continue
        grid = _point(e.get("grid_xy"), 2)
        world = _point(e.get("world_xyz"), 3)
        guid = str(e.get("guid") or "").strip()
        if not grid or not world or not guid or guid in seen:
            continue
        seen.add(guid)
        cfg = e.get("config_id")
        small = str(cfg) == "1" or "smallshadow" in asset
        key = (str(cfg), round(grid[0], 2), round(grid[1], 2)) if small else guid
        if key not in groups:
            groups[key] = {"shadow_config": cfg, "shadow_grid": list(grid),
                           "shadow_world": list(world), "shadow_guids": [], "shadow_count": 0}
        groups[key]["shadow_guids"].append(guid)
        groups[key]["shadow_count"] += 1
    schools = []
    for row in groups.values():
        count = row["shadow_count"]
        # Five or six small shadows form a school. A pile of ten cannot
        # describe a single school. Split only complete groups; the solver
        # still requires an independent logical fish before naming each.
        parts = (count + 5) // 6
        if parts < 2 or count < parts * 5:
            schools.append(row)
            continue
        guids = sorted(row["shadow_guids"])
        for n in range(parts):
            members = guids[n*count//parts:(n+1)*count//parts]
            schools.append({**row, "shadow_guids": members, "shadow_count": len(members)})
    return schools


def _match(edges):
    """Maximize matched groups, then minimize total 3D distance.

    Start at all unassigned shadows. A path can reclaim an occupied fish by
    moving its previous owner elsewhere, subtracting its old assignment cost.
    Only nearby shadows have edges, so no dense cost matrix is needed.
    """
    from collections import deque

    chosen, owner = {}, {}
    while True:
        cost = {i: 0.0 for i, row in enumerate(edges) if row and i not in chosen}
        queue = deque(cost)
        parent = {}
        best, end = float("inf"), None
        while queue:
            i = queue.popleft()
            for fid, (distance, _) in edges[i].items():
                candidate = cost[i] + distance
                other = owner.get(fid)
                if other is None:
                    if candidate < best:
                        best, end = candidate, (i, fid)
                elif other != i:
                    delta = candidate - edges[other][fid][0]
                    if delta < cost.get(other, float("inf")) - 1e-10:
                        cost[other] = delta
                        parent[other] = i
                        queue.append(other)
        if end is None:
            break
        i, fid = end
        while True:
            old = chosen.get(i)
            chosen[i], owner[fid] = fid, i
            if old is None:
                break
            i, fid = parent[i], old

    result = {}
    for i, fid in chosen.items():
        d, fish = edges[i][fid]
        # A spare, equally close fish makes the identity ambiguous.
        if not any(k not in owner and abs(x - d) < 1e-10 for k, (x, _) in edges[i].items()):
            result[i] = (d, fish)
    return result


def _resolve_groups(entities, fish):
    import math

    glist = _shadow_groups(entities)
    edges = [{} for _ in glist]
    species, conflicts = {}, set()
    for f in fish or ():
        if not isinstance(f, dict):
            continue
        fid = str(f.get("fish_id") or "").strip()
        pos = _point(f.get("pos"), 3)
        # collect() uses (0, 0, 0) for missing positions. Never substitute
        # the origin for an unknown location.
        if not fid or fid == "0" or not f.get("cfg") or not pos or not any(pos):
            continue
        if species.setdefault(fid, str(f["cfg"])) != str(f["cfg"]):
            # Conflicting species for one identity cannot be disambiguated
            # by geometry. Keep the shadows, but do not guess the species.
            conflicts.add(fid)
            continue
        for i, group in enumerate(glist):
            distance = math.dist(group["shadow_world"], pos)
            if distance > 4.0:
                continue
            # Duplicate observations of one logical fish share one vertex.
            old = edges[i].get(fid)
            if old is None or distance < old[0]:
                edges[i][fid] = (distance, f)
    if conflicts:
        for row in edges:
            for fid in conflicts.intersection(row):
                del row[fid]
    assign = _match(edges)
    out = []
    for gi, grp in enumerate(glist):
        item = dict(grp)
        hit = assign.get(gi)
        if hit:
            d, best = hit
            item.update({
                "fish_config": best["cfg"],
                "logical_fish_id": best["fish_id"],
                "size_scale": best.get("scale"),
                "star": best.get("star"),
                "color_id": best.get("color_id", 0),
                "rainbow": bool(best.get("color_id", 0)),
                "is_fish_king": bool(best.get("is_fish_king", False)),
                "lcfish_addr": hex(best["lcfish"]) if best.get("lcfish") else None,
                "match_distance": round(d, 4),
                "matched_by": "move",
                "matched": True,
            })
        else:
            item.update({"fish_config": None, "logical_fish_id": None,
                         "size_scale": None, "star": None, "color_id": 0,
                         "rainbow": False, "is_fish_king": False, "matched": False})
        out.append(item)
    return out
