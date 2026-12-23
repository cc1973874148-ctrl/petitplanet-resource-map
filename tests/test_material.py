"""Synthetic terrain only. No game, process access or existing map files."""
from base64 import b64decode
import contextlib
import importlib.util
import io
import json
from pathlib import Path
import sys
import tempfile
from types import SimpleNamespace
import unittest
from unittest.mock import patch

from test_wildlife_history import frame, add, count
from wildlife_history import History


@unittest.skipUnless(importlib.util.find_spec("numpy") and importlib.util.find_spec("PIL"),
                     "terrain builder needs NumPy and Pillow")
class TerrainTest(unittest.TestCase):
    def setUp(self):
        import build_terrain_height as builder
        self.builder = builder
        path = Path(__file__).resolve().parents[1] / "snapshot_collect.py"
        spec = importlib.util.spec_from_file_location("isolated_collect", path)
        self.collect = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", sys.path.copy()), patch.dict(
                sys.modules, snapshot=SimpleNamespace(Snapshot=object),
                live_collector=SimpleNamespace(), field_audit=SimpleNamespace()):
            spec.loader.exec_module(self.collect)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.state = Path(tmp.name) / "state"
        self.live = self.state / "terrain-live"
        self.live.mkdir(parents=True)
        self.cache = self.state / "terrain.json"
        for change in (patch.object(self.collect, "HERE", tmp.name),
                       patch.multiple(builder, STATE=str(self.state), LIVE=str(self.live), SCALE=1)):
            change.start()
            self.addCleanup(change.stop)
        w, h = 64, 48
        self.probe = dict(origin_grid=[0, 0], saved={
            key: dict(width=w, height=h, stride=stride)
            for key, stride in (("tile", 9), ("material", 2), ("overlay", 2))})
        self.save_probe()
        (self.live / "tile-array.bin").write_bytes(bytes(w*h*9))
        (self.live / "heightmap-levels.bin").write_bytes(bytes([3, 0]) * ((w+1)*(h+1)))
        self.material = self.live / "material-array.bin"
        self.overlay = self.live / "overlay-array.bin"
        self.blank = bytes(w*h*2)
        self.pos = 24*w + 30
        self.paint(0, 0)
        self.overlay.write_bytes(self.blank)

    def save_probe(self):
        (self.live / "probe.json").write_text(json.dumps(self.probe), encoding="utf8")

    def paint(self, surface, variant):
        buf = bytearray(self.blank)
        buf[self.pos*2:self.pos*2+2] = bytes([surface, variant])
        self.material.write_bytes(buf)

    def build(self):
        with contextlib.redirect_stdout(io.StringIO()):
            self.builder.main()
        self.assertTrue(self.collect._terrain_file_valid(self.cache))
        return self.collect._terrain_hash(), json.loads(self.cache.read_text(encoding="utf8"))

    def test_repaint_rotation_and_position_invalidate_cache(self):
        original, data = self.build()
        self.assertEqual(data["height_unit"], 1)
        self.assertEqual(set(b64decode(data["grid_heights_b64"])), {3})
        self.probe["time"] = "later"
        self.save_probe()
        self.assertEqual(original, self.collect._terrain_hash())
        for paint in ((9, 0), (9, 5)):
            self.paint(*paint)
            changed, result = self.build()
            self.assertNotEqual(changed, original)
            self.assertNotEqual(result["terrain_id"], data["terrain_id"])
            self.assertEqual(result["grid_heights_b64"], data["grid_heights_b64"])
            self.assertEqual(b64decode(result["grid_material_b64"]), self.material.read_bytes())
            original, data = changed, result
        self.probe["origin_grid"] = [18.5, 22.5]
        self.save_probe()
        changed, result = self.build()
        self.assertNotEqual(changed, original)
        self.assertNotEqual(result["terrain_id"], data["terrain_id"])
        self.assertEqual(result["grid_region"], [19, 23, 64, 48])

    def test_incomplete_or_previous_island_layers(self):
        self.paint(9, 5)
        self.overlay.write_bytes(self.material.read_bytes())
        self.probe["saved"].pop("overlay")
        self.probe["saved"].pop("material")
        self.save_probe()
        _, data = self.build()
        self.assertEqual(b64decode(data["grid_material_b64"]), self.blank)
        self.assertFalse(any(b64decode(data["grid_overlay_b64"])))
        self.probe["saved"]["material"] = dict(width=64, height=48, stride=2)
        self.save_probe()
        self.material.write_bytes(b"bad")
        self.assertEqual(b64decode(self.build()[1]["grid_material_b64"]), self.blank)
        self.material.unlink()
        self.assertEqual(b64decode(self.build()[1]["grid_material_b64"]), self.blank)
        for change in (dict(height_unit=2), dict(grid_material_b64=None),
                       dict(grid_material_shape=[48, 64, 2])):
            self.cache.write_text(json.dumps({**data, **change}), encoding="utf8")
            self.assertFalse(self.collect._terrain_file_valid(self.cache))

    def test_repaint_preserves_history_but_other_layout_is_separate(self):
        log = History(self.state)
        def record(layout):
            state, candidate, _ = frame(layout)
            add(state, 926)
            candidate["hash"], terrain = self.build()
            log.record(state, candidate, terrain)
            return log.report()
        home = record(0)
        self.paint(9, 5)
        changed = record(0)
        self.assertEqual(home["current"], changed["current"])
        self.assertEqual(count(changed), 1)
        self.assertNotEqual(home["island"], record(1)["island"])
        self.assertEqual(home["island"], record(0)["island"])
