"""Build the terrain image and 2.5D grid data from the live TGrid dump.

Terrain layering:
- 832x416 tile layer (9 bytes/cell): 4 corner types (Land/River/Sea/Beach/TidalFlat/Chasm)
  plus FlatLayout corner elevations (kept for reference but no longer used as height).
- 833x417 per-vertex height layer (2 bytes/node: absolute height level + flags), taken
  from TGrid field <symbol:0xe6f77fe360cd5481>. Land levels are 0..8; one level is
  ~0.6 world metres (player Y / level confirms it). This is the absolute height map:
  the interior of a cliff ring is lifted, not just the rim.
- Full maps use the maximum corner height. Small islands use the median
  to keep narrow passages visible.

- Land is coloured in alternating light/green layers by height level (level 0 = layer 1,
  level 1 = layer 2, ...). No purple cliff outlines are drawn.
- Output: state/terrain_bg.png and state/terrain.json (grid_types_b64, grid_heights_b64,
  height_unit, palette, names preserved).
"""
import base64
import hashlib
import json
import os
import time

import numpy as np
from PIL import Image, ImageDraw

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
LIVE = os.path.join(STATE, "terrain-live")
MARGIN = 8       # cells of ocean margin around the non-sea bounding box
SCALE = 8

TYPE_NAMES = {0: "Land", 1: "River", 2: "Sea", 3: "Beach", 4: "TidalFlat", 5: "Chasm"}
TYPE_COLORS = {
    "River": "#3a9caf", "Sea": "#2a849b", "Beach": "#e8cf95",
    "TidalFlat": "#418f87", "Chasm": "#8c82b5",
}
# Height level 0..8 -> visible layers 1..9, alternating light / green / light / green.
HEIGHT_COLORS = ["#e3f2da", "#b7d8a1", "#cfe6bf", "#93c27e", "#dfeed7",
                 "#a9d093", "#c4e2b5", "#80b478", "#d6ebd2"]
HEIGHT_UNIT = 1.0       # one grid cell is 0.6 m; one 0.6 m level = one cell high
HEIGHT_SCALE_M = 0.6    # metres per height level (player world Y 0.61 at level 1)


def dominant(types):
    # types: 4 corner types. Priority resolves ties (Land > Beach > TidalFlat > Chasm > River > Sea).
    counts = [0, 0, 0, 0, 0, 0]
    for t in types:
        if 0 <= t < 6:
            counts[t] += 1
    prio = {0: 5, 3: 4, 4: 3, 5: 2, 1: 1, 2: 0}
    return max(range(6), key=lambda k: (counts[k], prio[k]))


def _optional_layer(saved, key, width, height):
    # A probe with a tile entry lists exactly the layers of this capture.
    # Stale files can have the right byte length even on a different map.
    if "tile" in saved:
        desc = saved.get(key) or {}
        if not isinstance(desc, dict) or (desc.get("width"), desc.get("height"), desc.get("stride")) != (width, height, 2):
            return None
    path = os.path.join(LIVE, key + "-array.bin")
    try:
        if os.path.getsize(path) == width * height * 2:
            return np.fromfile(path, dtype=np.uint8).reshape(height, width, 2)
    except (FileNotFoundError, ValueError):
        pass
    return None


def main():
    probe = {}
    try:
        with open(os.path.join(LIVE, "probe.json"), encoding="utf8") as f:
            probe = json.load(f)
    except (OSError, ValueError):
        probe = {}
    saved = probe.get("saved") or {}
    tile_w = int((saved.get("tile") or {}).get("width") or 832)
    tile_h = int((saved.get("tile") or {}).get("height") or 416)
    # Home maps are 832x416; Starsea islets are smaller (e.g. 64x64). Each
    # TGrid has its own local-to-world origin; the page uses global grid
    # coordinates, so the rendered crop must be shifted by origin_grid.
    origin = probe.get("origin_grid") or [0.0, 0.0]
    origin_x, origin_y = float(origin[0]), float(origin[1])
    if origin_x < 0 or origin_y < 0 or origin_x + tile_w > 832 or origin_y + tile_h > 416:
        print(f"terrain_origin_reset {origin_x:.2f},{origin_y:.2f} tile={tile_w}x{tile_h}", flush=True)
        origin_x, origin_y = 0.0, 0.0
    tile = np.fromfile(os.path.join(LIVE, "tile-array.bin"), dtype=np.uint8).reshape(tile_h, tile_w, 9)
    hm = np.fromfile(os.path.join(LIVE, "heightmap-levels.bin"), dtype=np.uint8).reshape(tile_h + 1, tile_w + 1, 2)
    vertex_height = hm[:, :, 0]
    overlay = _optional_layer(saved, "overlay", tile_w, tile_h)

    # The map can be any player's map: derive the rendered region from the
    # non-sea cells of the current TGrid instead of fixed home-map coordinates.
    nonsea = (tile[:, :, 4:8] != 2).any(axis=2)
    ys, xs = np.where(nonsea)
    if len(xs) == 0:
        raise RuntimeError("no non-sea tiles in TGrid")
    island_bounds = [int(xs.min()), int(ys.min()), int(xs.max()), int(ys.max())]
    XMIN = max(0, island_bounds[0] - MARGIN)
    XMAX = min(tile_w - 1, island_bounds[2] + MARGIN)
    YMIN = max(0, island_bounds[1] - MARGIN)
    YMAX = min(tile_h - 1, island_bounds[3] + MARGIN)
    W = XMAX - XMIN + 1
    H = YMAX - YMIN + 1
    img = Image.new("RGB", (W * SCALE, H * SCALE), TYPE_COLORS["Sea"])
    dr = ImageDraw.Draw(img)

    types_arr = np.zeros((H, W), dtype=np.uint8)
    heights_arr = np.zeros((H, W), dtype=np.uint8)
    # Ground material/decal layer: 2 bytes/cell (low byte = surface material,
    # high byte = variant/direction). Captured from TGrid; see ground-material
    # experiment (0 grass, 5 light dirt, 9 asphalt, 13 dark dirt).
    mat = _optional_layer(saved, "material", tile_w, tile_h)
    material_arr = (mat[YMIN:YMAX + 1, XMIN:XMAX + 1] if mat is not None
                    else np.zeros((H, W, 2), dtype=np.uint8))
    overlay_arr = np.zeros((H, W), dtype=np.uint8)
    for iy in range(YMIN, YMAX + 1):
        for ix in range(XMIN, XMAX + 1):
            ts = tile[iy, ix, 4:8].astype(int)
            dom = dominant(ts)
            # Height layer is per vertex. Use the maximum of the four corner
            # levels for full-size maps; small maps use the median.
            hv = (int(vertex_height[iy, ix]), int(vertex_height[iy, ix + 1]),
                  int(vertex_height[iy + 1, ix]), int(vertex_height[iy + 1, ix + 1]))
            if tile_w == 832 and tile_h == 416:
                h = max(hv)
            else:
                sv = sorted(hv)
                h = (sv[1] + sv[2]) // 2
            types_arr[iy - YMIN, ix - XMIN] = dom
            heights_arr[iy - YMIN, ix - XMIN] = h
            # TGrid overlay 16-bit cells: high byte 0x80 is the base grass layer;
            # low-byte-only cells (high byte 0, low byte nonzero) are the ground
            # overlay layer (dirt paths/patches). Keep that as a 1-byte mask.
            if overlay is not None and overlay[iy, ix, 1] == 0 and overlay[iy, ix, 0] != 0:
                overlay_arr[iy - YMIN, ix - XMIN] = 1
            if dom == 0:
                color = HEIGHT_COLORS[min(h, len(HEIGHT_COLORS) - 1)]
            else:
                color = TYPE_COLORS.get(TYPE_NAMES.get(dom, ""), "#e6eadf")
            px = (ix - XMIN) * SCALE
            py = (YMAX - iy) * SCALE
            dr.rectangle((px, py, px + SCALE - 1, py + SCALE - 1), fill=color)

    bg_path = os.path.join(STATE, "terrain_bg.png")
    img.save(bg_path)
    with open(bg_path, "rb") as f:
        raw = f.read()
    data_url = "data:image/png;base64," + base64.b64encode(raw).decode("ascii")

    terrain_path = os.path.join(STATE, "terrain.json")
    try:
        with open(terrain_path, encoding="utf8") as f:
            meta = json.load(f)
    except (OSError, ValueError):
        # A clean distribution intentionally ships no terrain cache, so the
        # first map build must be able to create terrain.json from scratch.
        meta = {}
    try:
        with open(os.path.join(STATE, "terrain_names.json"), encoding="utf8") as f:
            names_meta = json.load(f)
        if isinstance(names_meta, dict):
            for key in ("names", "names_by_config",
                        "official_names_by_config", "official_names_by_stem"):
                if key not in meta and key in names_meta:
                    meta[key] = names_meta[key]
    except (OSError, ValueError):
        pass
    meta["image"] = data_url
    # Small-map TGrid cells are centred at origin+0.5+i. The heightmap
    # stores vertices, and TGrid float error can make an intended half-cell
    # origin read 383.4999987; rounding the raw origin produced 383 and
    # shifted terrain half a tile under trees/fences. Use the cell centre
    # explicitly (383.5 -> 384, 415.5 -> 416). Full-size home maps retain
    # their previous origin behaviour.
    if tile_w == 832 and tile_h == 416:
        cell_x0, cell_y0 = origin_x, origin_y
    else:
        cell_x0, cell_y0 = float(int(round(origin_x + 0.5))), float(int(round(origin_y + 0.5)))
    GXMIN, GYMIN = cell_x0 + XMIN, cell_y0 + YMIN
    GXMAX, GYMAX = cell_x0 + XMAX, cell_y0 + YMAX
    meta["image_extent"] = [GXMIN - 0.5, 390 - (GYMAX + 0.5), GXMAX + 0.5, 390 - (GYMIN - 0.5)]
    meta["image_rect"] = [GXMIN - 0.5, 390 - (GYMAX + 0.5), W, H]
    meta["terrain_source"] = (f"live TGridCtrl: FlatLayoutTileFeature {tile_w}x{tile_h}x9 for terrain types; "
                             f"height-level layer {tile_w + 1}x{tile_h + 1}x2 (field <symbol:0xe6f77fe360cd5481>) "
                             "for absolute vertex heights")
    meta["grid_region"] = [int(round(GXMIN)), int(round(GYMIN)), W, H]
    meta["grid_origin"] = [origin_x, origin_y]
    meta["tile_size"] = [tile_w, tile_h]
    meta["island_bounds"] = [int(round(cell_x0)) + island_bounds[0], int(round(cell_y0)) + island_bounds[1],
                             int(round(cell_x0)) + island_bounds[2], int(round(cell_y0)) + island_bounds[3]]
    meta["grid_types_b64"] = base64.b64encode(types_arr.tobytes()).decode("ascii")
    meta["grid_heights_b64"] = base64.b64encode(heights_arr.tobytes()).decode("ascii")
    meta["grid_overlay_b64"] = base64.b64encode(overlay_arr.tobytes()).decode("ascii")
    meta["grid_material_b64"] = base64.b64encode(material_arr.tobytes()).decode("ascii")
    meta["grid_material_shape"] = [W, H, 2]
    meta["ground_materials"] = {"0": "default_grass_or_beach", "5": "light_dirt_road",
                                 "9": "asphalt", "13": "dark_dirt_road"}
    meta.pop("grid_levels_b64", None)
    # The same cropped bitmap can move to a new world location.
    signature = hashlib.sha1(json.dumps(meta["grid_region"]).encode("ascii"))
    for layer in (types_arr, heights_arr, overlay_arr, material_arr):
        signature.update(layer.tobytes())
    digest = signature.hexdigest()[:16]
    meta["terrain_id"] = digest
    meta["terrain_built_at"] = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    meta["height_unit"] = HEIGHT_UNIT
    meta["height_scale_m"] = HEIGHT_SCALE_M
    meta["terrain_layers"] = {
        "height_levels": list(range(len(HEIGHT_COLORS))),
        "height_colors": HEIGHT_COLORS,
        "type_colors": TYPE_COLORS,
        "height_unit": HEIGHT_UNIT,
        "height_scale_m": HEIGHT_SCALE_M,
        "max_height": int(heights_arr.max()),
        "note": ("Absolute per-vertex terrain height levels from the live TGrid height layer (0..8; "
                 "one level is about 0.6 m). Cells use the maximum corner height on full maps "
                 "and the median on small islands. Land colours alternate by height. "
                 "No cliff outline is drawn; steps are shown by the 2.5D geometry itself."),
    }
    with open(terrain_path, "w", encoding="utf8") as f:
        json.dump(meta, f, ensure_ascii=False, separators=(",", ":"))
    hist = {int(k): int(v) for k, v in zip(*np.unique(heights_arr, return_counts=True))}
    print(json.dumps({"terrain_bg_png_bytes": len(raw), "terrain_json_bytes": os.path.getsize(terrain_path),
                      "image_rect": meta["image_rect"], "island_bounds": island_bounds,
                      "terrain_id": digest, "max_height": int(heights_arr.max()),
                      "cell_height_hist": hist, "height_unit": HEIGHT_UNIT,
                      "material_hist": {int(k): int(v) for k, v in zip(*np.unique(material_arr[:, :, 0], return_counts=True))}}, ensure_ascii=False))


if __name__ == "__main__":
    main()
