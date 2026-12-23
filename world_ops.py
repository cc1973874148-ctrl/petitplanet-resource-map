"""Map-switch support for the live collector.

The TGrid/EntityManagerCore pointers are per-world-instance. Entering another
player's map replaces them, so the collector must rediscover the current
EntityManagerCore/PlayerSyncData and re-read the current TGrid height layer
using the bridge it already owns. These helpers do that in-process (no second
bridge, no PSS snapshot) and reuse the same discovery/TGrid layout as
discover_world.py and probe_terrain_live.py.

Public functions:
- discover_world(snap, r) -> report            (also writes discovery.json/pointers.json)
- extract_terrain(snap, r) -> bool             (also writes tile-array.bin/heightmap-levels.bin)
"""
import json
import os
import struct
import sys
import time

import numpy as np
from capture_diagnostics import is_resource_error

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from entity_extract import fields  # noqa: E402

STATE = os.path.join(HERE, "state")
DISCOVERY = os.path.join(STATE, "discovery.json")
POINTERS = os.path.join(STATE, "pointers.json")
TERRAIN_DIR = os.path.join(STATE, "terrain-live")
os.makedirs(TERRAIN_DIR, exist_ok=True)
UID = int(os.environ.get("PP_PLAYER_UID") or 0)

TYPE_INDEX = {"core": 2436, "sync": 29948, "entity": 35044, "transform": 20515,
              "entity_root": 20733, "stamina": 14758, "fastdata": 4254, "treeinfo": 30402,
              "camera": 1674}
TGRID_CLASS_INDEX = 15415
SYM = {
    "grid_child": "<symbol:0xfc11c30b8c38a8db>",
    "layers": "<symbol:0xa28d083b55a2399f>",
    "tile": "<symbol:0xa7a97dbba55d8ba7>",
    "overlay": "<symbol:0xfb77c2a60d8fda5f>",
    "material": "<symbol:0xed51a5002ed7cda1>",
    "height_mgr": "<symbol:0xb4189715df9e51a4>",
    "height_a": "<symbol:0xb4e3743ad9a686b1>",
    "height_b": "<symbol:0xf0064e6c00cb5f3f>",
    "heightmap": "<symbol:0xe6f77fe360cd5481>",
}


def fmap(r, kptr):
    cl = r.cls(kptr)
    return cl, {f["name"]: f["offset"] for f in cl.get("fields", []) if not f.get("is_static")}


def dictionary(snap, p, stride):
    n = snap.u32(p + 32)
    a = snap.u64(p + 24)
    if n > 100000:
        raise ValueError("dictionary too large")
    raw = snap.read(a + 32, n * stride)
    return [raw[i * stride:(i + 1) * stride] for i in range(n)
            if struct.unpack_from("<i", raw, i * stride)[0] >= 0]


def scan_class(snap, target):
    """Find every heap word equal to the Il2CppClass pointer (4 MB bridge reads)."""
    if hasattr(snap, "find_heap_class"):
        return snap.find_heap_class(target)
    found = []
    for m in snap.regions():
        if not (0x70000000000 <= m["base"] < 0x80000000000):
            continue
        if m["state"] != 0x1000 or (m["protect"] & 0x100):
            continue
        if (m["protect"] & 0xFF) not in (2, 4, 8):
            continue
        base, size = m["base"], m["size"]
        for off in range(0, size, 4 * 1024 * 1024):
            n = min(4 * 1024 * 1024, size - off)
            try:
                data = snap.read(base + off, n)
            except Exception:
                continue
            words = np.frombuffer(data, dtype="<u8")
            for j in np.flatnonzero(words == target):
                found.append(base + off + int(j) * 8)
    return found


def discover_world(snap, r, uid=None):
    """Re-discover the current world. Mirrors discover_world.py and writes the
    same discovery.json/pointers.json so a later collector restart also works.

    The player UID is optional now: when it is absent (fresh machine/account)
    we scan every PlayerSyncData, read the UID/nickname from each, and pick the
    candidate whose avatar is closest to the local camera. The old explicit
    PP_PLAYER_UID/config path is still supported and takes precedence.
    """
    uid = int(uid or os.environ.get("PP_PLAYER_UID") or UID or 0)
    t0 = time.perf_counter()
    report = {"time": time.strftime("%Y-%m-%dT%H:%M:%S%z")}
    klass = {name: r.klass(idx) for name, idx in TYPE_INDEX.items()}
    report["pid"] = snap.pid
    report["gameassembly_base"] = hex(r.base)
    report["classes"] = {k: hex(v) for k, v in klass.items()}

    wanted = {klass["core"]: "core", klass["sync"]: "sync", klass["entity"]: "entity",
              klass["camera"]: "camera"}
    matches = {v: [] for v in wanted.values()}
    scanned = 0
    errors = 0
    if hasattr(snap, "scan_heap_classes"):
        found_by_ptr, stats = snap.scan_heap_classes(list(wanted.keys()), return_stats=True)
        for kclass, name in wanted.items():
            matches[name] = found_by_ptr.get(int(kclass), [])
        scanned = stats["bytes"]
        errors = stats["errors"]
    else:
        regions = [m for m in snap.regions()
                   if 0x70000000000 <= m["base"] < 0x80000000000
                   and m["state"] == 0x1000 and not (m["protect"] & 0x100)
                   and (m["protect"] & 0xFF) in (2, 4, 8)]
        chunk = 4 * 1024 * 1024
        for m in regions:
            base, size = m["base"], m["size"]
            for off in range(0, size, chunk):
                n = min(chunk, size - off)
                try:
                    data = snap.read(base + off, n)
                except Exception:
                    errors += 1
                    continue
                scanned += len(data)
                words = np.frombuffer(data, dtype="<u8")
                for kclass, name in wanted.items():
                    ix = np.flatnonzero(words == kclass)
                    for j in ix:
                        matches[name].append(base + off + int(j) * 8)
    report["scan"] = {"bytes": scanned, "errors": errors,
                      "seconds": round(time.perf_counter() - t0, 3),
                      "counts": {k: len(v) for k, v in matches.items()}}
    with open(POINTERS, "w", encoding="utf8") as f:
        json.dump({k: [hex(p) for p in v] for k, v in matches.items()}, f, indent=2)

    cores = []
    for p in matches["core"]:
        try:
            if snap.u64(p) != klass["core"]:
                continue
            active_raw = dictionary(snap, snap.u64(p + 0x100), 32)
            active = {str(struct.unpack_from("<Q", raw, 16)[0]):
                      struct.unpack_from("<I", raw, 24)[0] for raw in active_raw}
            cores.append({"address": hex(p), "active_count": len(active), "active": active})
        except Exception:
            pass
    cores.sort(key=lambda x: x["active_count"], reverse=True)
    report["cores"] = [{k: v for k, v in c.items() if k != "active"} for c in cores]
    if not cores:
        raise RuntimeError("no EntityManagerCore candidate survived")
    core = cores[0]
    CORE = int(core["address"], 16)
    active = core["active"]
    report["chosen_core"] = {"address": core["address"], "active_count": core["active_count"]}

    comps = []
    comp_maps = {}
    for raw in dictionary(snap, snap.u64(CORE + 0x40), 24):
        key, val = struct.unpack_from("<QQ", raw, 8)
        try:
            ti = r.typeinfo(snap.u64(key + 16))
            idx = ti.get("type_index")
            fs = {f["name"]: f["offset"] for f in r.cls(snap.u64(val))["fields"]
                  if not f.get("is_static")}
            count = snap.u32(val + fs["_count"])
            items = snap.u64(val + fs["_components"])
            ids = snap.u64(val + fs["_indexToId"])
            stride = struct.unpack("<H", snap.read(snap.u64(items) + r.element_size_offset, 2))[0]
            gp = struct.unpack("<" + str(count) + "Q", snap.read(ids + 32, count * 8))
            vp = struct.unpack("<" + str(count) + "Q", snap.read(items + 32, count * stride)) \
                if stride == 8 else ()
            comps.append({"type_index": idx, "type_name": ti.get("type_name"),
                          "count": count, "stride": stride, "array": hex(val)})
            if stride == 8:
                comp_maps[idx] = {str(g): v for g, v in zip(gp, vp) if str(g) in active}
        except Exception as e:
            comps.append({"key": hex(key), "error": str(e)})
    report["components"] = comps

    # Local camera position: the camera follows the local player, so it is a
    # reliable discriminator when several player syncs exist in a populated map.
    cam_pos = None
    for p in matches.get("camera", []):
        try:
            if snap.u64(p) != klass["camera"]:
                continue
            x, y, z = struct.unpack("<3f", snap.read(p + 0x13c, 12))
            if any(abs(v) > 0.001 for v in (x, y, z)):
                cam_pos = (x, y, z)
                break
        except Exception:
            pass
    report["camera_pos"] = list(cam_pos) if cam_pos else None

    syncs = []
    for p in matches["sync"]:
        try:
            if snap.u64(p) != klass["sync"]:
                continue
            row = {"address": hex(p), "guid_raw": snap.u64(p + 0x68),
                   "uid": snap.u32(p + 0x8C)}
            # PlayerSyncData.nickname_ is a C# string pointer at +0x50.
            try:
                nick_ptr = snap.u64(p + 0x50)
                n = snap.u32(nick_ptr + 16) if nick_ptr else 0
                row["nickname"] = (snap.read(nick_ptr + 20, n * 2).decode("utf-16-le", "replace")
                                   if 0 < n < 128 else "")
            except Exception:
                row["nickname"] = ""
            if row["uid"] == uid and uid:
                row["fields"] = fields(r, p)
            syncs.append(row)
        except Exception:
            pass
    report["sync_candidates"] = syncs

    real = [s for s in syncs if s.get("uid", 0) >= 1_000_000 and s.get("guid_raw")]
    chosen = next((s for s in real if s.get("uid") == uid), None) if uid else None
    uid_source = "configured" if chosen else None
    if not chosen and real:
        best = None
        best_dist = None
        if cam_pos:
            for s in real:
                guid = str(s["guid_raw"])
                tr = comp_maps.get(20515, {}).get(guid) if guid in active else None
                if not tr:
                    continue
                try:
                    px, py, pz = struct.unpack("<3f", snap.read(tr + 0xE0, 12))
                    d = (px - cam_pos[0]) ** 2 + (py - cam_pos[1]) ** 2 + (pz - cam_pos[2]) ** 2
                    if best_dist is None or d < best_dist:
                        best_dist = d
                        best = s
                except Exception:
                    pass
        if best is None:
            # Camera unavailable: if there is exactly one real player, use it;
            # otherwise prefer the candidate that is active and spawned.
            active_real = [s for s in real if str(s["guid_raw"]) in active]
            pool = active_real or real
            if len(pool) == 1:
                best = pool[0]
            else:
                for s in pool:
                    try:
                        if fields(r, int(s["address"], 16)).get("finishBeginPlay_"):
                            best = s
                            break
                    except Exception:
                        pass
                best = best or (pool[0] if pool else None)
        if best:
            chosen = best
            uid_source = "auto-camera" if best_dist is not None else "auto-scan"
    if chosen:
        try:
            chosen["fields"] = fields(r, int(chosen["address"], 16))
        except Exception as e:
            chosen["fields_error"] = str(e)
    report["uid_source"] = uid_source
    report["player_uid"] = int(chosen["uid"]) if chosen else 0
    player_guid = str(chosen["guid_raw"]) if chosen else None
    report["player_guid"] = player_guid
    report["player_guid_active"] = player_guid in active if player_guid else None

    report["player"] = {}
    if player_guid:
        pm = report["player"]
        tr = comp_maps.get(20515, {}).get(player_guid)
        st = comp_maps.get(14758, {}).get(player_guid)
        rt = comp_maps.get(20733, {}).get(player_guid)
        pm["transform"] = hex(tr) if tr else None
        pm["stamina_component"] = hex(st) if st else None
        pm["entity_root"] = hex(rt) if rt else None
        if tr:
            x, y, z = struct.unpack("<3f", snap.read(tr + 0xE0, 12))
            pm["world_xyz"] = [x, y, z]
            pm["grid_xy"] = [(x + 249.3) / 0.6, (z + 124.5) / 0.6]
        pm["nickname"] = chosen.get("nickname", "") if chosen else ""
        if st:
            pm["stamina"] = snap.u32(st + 0x60)
            pm["max_stamina"] = snap.u32(st + 0x58)
    report["entity_pointers"] = len(matches["entity"])
    report["discovery_s"] = round(time.perf_counter() - t0, 3)
    with open(DISCOVERY, "w", encoding="utf8") as f:
        json.dump(report, f, ensure_ascii=False, indent=2)
    return report


def read_tarray2d(snap, r, obj):
    cl, fs = fmap(r, snap.u64(obj))
    width = snap.u32(obj + fs["_width"])
    height = snap.u32(obj + fs["_height"])
    raw = snap.u64(obj + fs["rawData"])
    arr_k = snap.u64(raw)
    stride = struct.unpack("<H", snap.read(arr_k + r.element_size_offset, 2))[0]
    n = snap.u64(raw + 24)
    if n > 4_000_000 or stride not in (1, 2, 4, 8, 9, 12, 16):
        raise ValueError(f"unexpected array n={n} stride={stride}")
    data = snap.read(raw + 32, n * stride) if n else b""
    return {"class": cl["name"], "object": hex(obj), "width": width, "height": height,
            "length": n, "stride": stride, "raw_pointer": hex(raw), "data": data}


def extract_terrain(snap, r):
    """Find the current TGridCtrl and rewrite the raw terrain arrays used by
    build_terrain_height.py (tile-array.bin + heightmap-levels.bin, plus the
    legacy overlay/height arrays). Returns True on success."""
    os.makedirs(TERRAIN_DIR, exist_ok=True)
    target = r.klass(TGRID_CLASS_INDEX)
    matches = scan_class(snap, target)
    errors = []
    for p in matches:
        try:
            if snap.u64(p) != target:
                continue
            cl_ctrl, fs_ctrl = fmap(r, target)
            grid_off = fs_ctrl.get("grid")
            if grid_off is None:
                continue
            grid = snap.u64(p + grid_off)
            if not grid:
                continue
            cl_g, fs_g = fmap(r, snap.u64(grid))
            if SYM["grid_child"] not in fs_g:
                continue
            l1 = snap.u64(grid + fs_g[SYM["grid_child"]])
            cl_l1, fs_l1 = fmap(r, snap.u64(l1))
            l2 = snap.u64(l1 + fs_l1[SYM["layers"]])
            cl_l2, fs_l2 = fmap(r, snap.u64(l2))
            tile_obj = snap.u64(l2 + fs_l2[SYM["tile"]])
            heightmap_obj = snap.u64(l2 + fs_l2[SYM["heightmap"]])
            tile = read_tarray2d(snap, r, tile_obj)
            heightmap = read_tarray2d(snap, r, heightmap_obj)
            # Home maps are 832x416; Starsea islets use smaller grids (e.g.
            # 64x64). Accept any consistent grid shape and let the builder
            # place it at the map control's local-to-world origin below.
            if tile["stride"] != 9 or tile["width"] < 2 or tile["height"] < 2:
                raise ValueError(f"tile shape {tile['width']}x{tile['height']} stride {tile['stride']}")
            if heightmap["stride"] != 2:
                raise ValueError(f"heightmap stride {heightmap['stride']}")
            if (heightmap["width"] != tile["width"] + 1 or
                    heightmap["height"] != tile["height"] + 1):
                raise ValueError(f"heightmap shape {heightmap['width']}x{heightmap['height']} "
                                 f"does not match tile {tile['width']}x{tile['height']}")
            # The TGrid control's local-to-world matrix maps grid units to
            # world units (0.6 per cell). The map page uses global grid
            # coordinates: (world + 249.3)/0.6, (world + 124.5)/0.6.
            # Home has translation (-249.3,-124.5) -> origin 0;
            # an islet has translation 0 -> origin ~(415.5,207.5).
            origin = [0.0, 0.0]
            try:
                l2w = snap.read(p + fs_ctrl.get("_local2World", 304), 64)
                vals = struct.unpack("<16f", l2w)
                tx, tz = vals[12], vals[14]
                origin = [(tx + 249.3) / 0.6, (tz + 124.5) / 0.6]
                # Global map coordinates are 832x416. A full-size map must
                # have origin 0; an out-of-range origin means a malformed
                # transform or an unexpected scene, so fall back safely.
                if origin[0] < 0 or origin[1] < 0 or origin[0] + tile["width"] > 832 or origin[1] + tile["height"] > 416:
                    print(f"terrain_origin_reset {origin[0]:.2f},{origin[1]:.2f} tile={tile['width']}x{tile['height']}", flush=True)
                    origin = [0.0, 0.0]
            except Exception:
                pass
            extras = {"tile": tile, "heightmap": heightmap}
            for key, field_key in (("overlay", "overlay"), ("material", "material")):
                try:
                    obj = snap.u64(l2 + fs_l2[SYM[field_key]])
                    layer = read_tarray2d(snap, r, obj)
                    if (layer["width"] == tile["width"] and layer["height"] == tile["height"]
                            and layer["stride"] == 2
                            and len(layer["data"]) == tile["width"] * tile["height"] * 2):
                        extras[key] = layer
                except Exception as exc:
                    if is_resource_error(exc):
                        raise
            try:
                hm_obj = snap.u64(l2 + fs_l2[SYM["height_mgr"]])
                cl_hm, fs_hm = fmap(r, snap.u64(hm_obj))
                extras["height_a"] = read_tarray2d(snap, r, snap.u64(hm_obj + fs_hm[SYM["height_a"]]))
                extras["height_b"] = read_tarray2d(snap, r, snap.u64(hm_obj + fs_hm[SYM["height_b"]]))
            except Exception:
                pass
            names = {"tile": "tile-array.bin", "heightmap": "heightmap-levels.bin",
                     "overlay": "overlay-array.bin", "material": "material-array.bin",
                     "height_a": "height-a.bin", "height_b": "height-b.bin"}
            # An interrupted build can leave optional arrays from another
            # island. Never let a missing layer inherit an old file.
            for key in ("material", "overlay"):
                if key not in extras:
                    try:
                        os.remove(os.path.join(TERRAIN_DIR, names[key]))
                    except FileNotFoundError:
                        pass
            for key, obj in extras.items():
                with open(os.path.join(TERRAIN_DIR, names[key]), "wb") as f:
                    f.write(obj["data"])
            meta = {k: {"width": v["width"], "height": v["height"], "length": v["length"],
                        "stride": v["stride"], "object": v["object"], "raw_pointer": v["raw_pointer"]}
                    for k, v in extras.items()}
            with open(os.path.join(TERRAIN_DIR, "probe.json"), "w", encoding="utf8") as f:
                json.dump({"time": time.strftime("%Y-%m-%dT%H:%M:%S%z"), "pid": snap.pid,
                           "source": "world_ops auto-extract", "tgridctrl": hex(p),
                           "origin_grid": origin,
                           "saved": meta}, f, ensure_ascii=False, indent=2)
            return True
        except Exception as e:
            if is_resource_error(e):
                raise
            errors.append(f"{hex(p)}: {type(e).__name__}: {e}")
    raise RuntimeError("no valid TGridCtrl found: " + "; ".join(errors[:4]))
