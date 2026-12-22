"""Extract wild individuals from an already audited map snapshot, without I/O."""

import math
import re
from collections import Counter


# Mirror the map's hidden, collectible, snowman and display-container rules.
_NOT_WILD = {150032, 10202, 25037, 25038, 10504, 10505, 30273, 30274, 30275, 30276, 30277}
_EXCLUDED = re.compile(r"wonder_150032gugu|piaoliuxiang|/8_shell/|xueren(?:tou|shen|shou)")
_TANK = re.compile(r"shengtai.*gang|shengtaiqiu|yugang|haixiantong|kunchongtong|yulong")
_KINDS = {"fish": "fish", "insect": "insect", "beach": "coast", "shell": "coast",
          "creature": "coast", "coast": "coast"}


def _items(value):
    return value if isinstance(value, (list, tuple)) else ()


def _integer(value, limit=2**32):
    # Never pass 64-bit GUIDs through float (including ones from JSON strings).
    if isinstance(value, str) and 0 < len(value) <= 20 and value.isascii() and value.isdecimal():
        value = int(value)
    return value if type(value) is int and 0 < value < limit else None


def _id(value):
    number = _integer(value, 2**64)
    return str(number) if number else None


def _number(value):
    if type(value) not in (float, int, str):
        return None
    try:
        n = float(value)
    except (ValueError, OverflowError):
        return None
    return n if math.isfinite(n) else None


def _point(value, size):
    if len(_items(value)) == size:
        point = tuple(_number(n) for n in value)
        if None not in point:
            return point
    return None


def _star(data):
    if (data.get("rainbow") is True or data.get("is_iridescent") is True or
            data.get("quality") in ("rainbow", "彩", "炫彩") or
            _integer(data.get("color_id", data.get("colorId")))):
        return "rainbow"
    star = _number(data.get("star"))
    if star in (1, 2, 3):
        return str(int(star))
    scale = _number(data.get("size_scale", data.get("sizeScale")))
    if not scale or scale < 0:
        return "unknown"
    return "3" if scale >= 90 else "2" if scale >= 30 else "1"


def _quality(config, data, qualities, names, quality_names):
    key = str(config)
    name = names.get(key)
    by_name = quality_names.get(name) if isinstance(name, str) and name else None
    for q in (qualities.get(key), by_name, data.get("quality")):
        if isinstance(q, dict):
            q = q.get("quality")
        if q in ("white", "purple", "gold"):
            return q
    # The map's confirmed override for 豹纹守宫. Missing catalog entries
    # must not silently inflate the count of white creatures.
    return "gold" if config == 44107 else "unknown"


def _kind(path, category):
    if "/creature/3_fish/" in path:
        return "fish"
    if "/creature/4_insect/" in path:
        return "insect"
    if "/creature/" in path:
        return "coast"
    if "/item/" in path or "/furniture/" in path or "/9_building/" in path:
        return None
    return _KINDS.get(category) if isinstance(category, str) else None


def _wild(entities, bounds, excluded):
    """Yield visible wildlife, tracking intentionally excluded fish shadows."""
    box = _point(bounds, 4)
    containers, candidates = [], []
    for e in entities:
        if not isinstance(e, dict):
            continue
        path = e.get("asset_path")
        path = path.lower() if isinstance(path, str) else ""
        category = e.get("category")
        kind = _kind(path, category)
        if not kind and not (_TANK.search(path) or "shengtaiwu" in path):
            continue
        point = _point(e.get("grid_xy"), 2)
        if point and box and not (box[0]-20 <= point[0] <= box[2]+20 and
                                 box[1]-20 <= point[1] <= box[3]+20):
            point = None
        if not kind:
            if point and (category in ("furniture", "item") or "/furniture/" in path or
                          "/item/" in path or "/98_tools/" in path) and _TANK.search(path):
                containers.append((*point, 1.0))
            elif point and (category == "building" or "/9_building/" in path) and "shengtaiwu" in path:
                containers.append((*point, 2.5))
            continue
        uid = _id(e.get("guid"))
        config = _integer(e.get("config_id"))
        world = _point(e.get("world_xyz"), 3)
        ghost = (kind != "fish" and world and uid and int(uid) >= 10**15
                 and all(abs(n) < 3 for n in world))
        if (not point or ghost or config in _NOT_WILD or _EXCLUDED.search(path) or
                e.get("virtual") or e.get("hidden") or e.get("is_hidden") or e.get("is_active") is False):
            if kind == "fish" and uid:
                excluded.add(uid)
            continue
        candidates.append((kind, uid, config, point, e))
    for kind, uid, config, point, e in candidates:
        if any(math.hypot(point[0]-x, point[1]-y) <= r for x, y, r in containers):
            if kind == "fish" and uid:
                excluded.add(uid)
            continue
        yield kind, uid, config, point, e


def observe(state, bounds, qualities, names, quality_names):
    """Return (records, skipped) for one frame. Never use positions as IDs."""
    if not isinstance(state, dict):
        return [], 0
    qualities, names, quality_names = (d if isinstance(d, dict) else {}
                                        for d in (qualities, names, quality_names))
    records, conflicts = {}, set()
    skipped = 0

    def add(kind, uid, config, data):
        record = {"kind": kind, "id": uid, "config": config, "star": _star(data),
                  "quality": _quality(config, data, qualities, names, quality_names)}
        if records.setdefault(uid, record) != record:
            conflicts.add(uid)

    shadows, excluded = {}, set()
    for kind, uid, config, point, e in _wild(_items(state.get("entities")), bounds, excluded):
        if not uid:
            skipped += 1
        elif kind == "fish":
            # Actual shadows have no species. Only the resolver's logical fish
            # can supply a stable identity and config, never a nearby entity.
            if "shadow" in str(e.get("asset_path") or "").lower() or not e.get("asset_path") or config in (1, 2, 3):
                shadows[uid] = (config, point)
            elif config:
                add("fish", uid, config, e)
            else:
                skipped += 1
        elif not config:
            skipped += 1
        else:
            add(kind, uid, config, e)

    owners, unmatched = {}, set()
    for group in _items(state.get("fish_groups")):
        if not isinstance(group, dict) or group.get("virtual"):
            continue
        refs = frozenset(filter(None, map(_id, _items(group.get("shadow_guids")))))
        visible = {shadow for shadow in refs if shadow in shadows}
        if refs and not visible and refs <= excluded:
            continue
        uid = _id(group.get("logical_fish_id"))
        config = _integer(group.get("fish_config"))
        if not visible or group.get("matched", True) is not True or not uid or not config or config <= 3:
            if refs:
                unmatched.add(refs)
            else:
                skipped += 1
            continue
        for shadow in visible:
            other = owners.setdefault(shadow, uid)
            if other != uid:
                conflicts.update((other, uid))
        add("fish", uid, config, group)

    # Count unresolved groups once. If the resolver was unavailable, estimate
    # only *skipped* small schools from the remaining co-located shadows.
    for refs in unmatched:
        if refs.isdisjoint(owners):
            skipped += 1
        for shadow in refs:
            shadows.pop(shadow, None)
    small = Counter()
    for key, (config, (x, y)) in shadows.items():
        if key not in owners:
            if config == 1:
                small[round(x, 2), round(y, 2)] += 1
            else:
                skipped += 1
    skipped += sum((n + 5) // 6 for n in small.values())
    return [r for uid, r in records.items() if uid not in conflicts], skipped + len(conflicts)
