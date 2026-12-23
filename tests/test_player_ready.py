"""No game access. Exercise cached and freshly returned scene metadata."""
from types import SimpleNamespace
from unittest.mock import patch
import importlib.util
import sys
import unittest
from pathlib import Path


class ReadyTest(unittest.TestCase):
    def test_partial_report_is_not_reused(self):
        path = Path(__file__).resolve().parents[1] / "live_collector.py"
        spec = importlib.util.spec_from_file_location("isolated_live", path)
        module = importlib.util.module_from_spec(spec)
        with patch.object(sys, "path", sys.path.copy()), patch.dict(
                sys.modules, runtime_reader=SimpleNamespace(Reader=object), numpy=SimpleNamespace()):
            spec.loader.exec_module(module)
        for bad in [None, {}, {"player": None}, {"player_guid": "1", "player": {}}]:
            self.assertFalse(module.player_ready(bad))
        valid = dict(transform="0x12", stamina_component="0x34")
        self.assertTrue(module.player_ready(dict(player_guid="1", player=valid)))
        for field in valid:
            for value in (None, 1, False, "0", "0x0", "unknown", "-1", "1"+"0"*16):
                with self.subTest(field=field, value=value):
                    record = dict(player_guid="1", player={**valid, field: value})
                    self.assertFalse(module.player_ready(record))
