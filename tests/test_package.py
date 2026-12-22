"""Offline packaging checks with a tiny synthetic archive and launcher header."""
import hashlib
import json
import os
from pathlib import Path
import struct
import tempfile
import unittest
from unittest.mock import patch
import zipfile

from tools import build_portable as portable


def launcher_header(revision=1):
    # Only the fields read by the preflight check. This fixture is not executable.
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sH", data, 128, b"PE\0\0", 0x8664)
    struct.pack_into("<H", data, 128 + 24, 0x20B)
    struct.pack_into("<H", data, 128 + 24 + 68, 2)
    data.extend("ResourceMapLauncher.exe\0".encode("utf-16le"))
    data.extend(struct.pack("<IIII", 0xFEEF04BD, 0x10000, 0x10001, revision))
    return bytes(data)


class PortableTest(unittest.TestCase):
    def setUp(self):
        temp = tempfile.TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.root = Path(temp.name).resolve()
        source = patch.object(portable, "ROOT", self.root)
        source.start()
        self.addCleanup(source.stop)
        self.seed = self.root / "original.zip"
        self.output = self.root / "dist" / "portable.zip"
        self.launcher = self.root / portable.LAUNCHER
        self.launcher.parent.mkdir(parents=True)
        self.launcher.write_bytes(launcher_header())
        for name in portable.CODE + portable.DOCS:
            (self.root / name).parent.mkdir(parents=True, exist_ok=True)
            (self.root / name).write_bytes(f"current {name}".encode())
        self.names = {key: {"1": "通用名称"} for key in portable.NAME_KEYS}
        self.entries = dict.fromkeys(portable.REQUIRED + portable.TABLES, b'{"item":1}')
        self.entries.update(dict.fromkeys(portable.ALIASES, b"old launcher"))
        self.entries.update({
            "state/terrain.json": json.dumps({**self.names, "grid": "private"}).encode(),
            "state/star_map.json": b"private", "state/game_profile.json": b"private",
            "state/terrain_names.json": b"private", "snapshot_server.py": b"old code",
            "README.md": b"old docs", "icons/item.png": b"public icon",
        })

    def write_seed(self):
        with zipfile.ZipFile(self.seed, "w") as z:
            for name, data in self.entries.items():
                z.writestr(name, data)
        return hashlib.sha256(self.seed.read_bytes()).hexdigest()

    def build_fixture(self, launcher=None):
        with patch.object(portable, "SEED_SHA256", self.write_seed()):
            return portable.build(self.seed, self.output, launcher)

    def test_allowlist_and_reproducibility(self):
        for name in ("runtime/python.exe", "map-assets/config.json", "icons/item.png",
                     "state/terrain.json", "state/star_map.json", "local.log", "test.py"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"private")
        first = self.build_fixture()
        self.assertEqual(first, hashlib.sha256(self.output.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.output) as z:
            expected = set(portable.CODE + portable.DOCS + portable.ALIASES + portable.TABLES
                           + portable.REQUIRED + ("icons/item.png", "state/terrain_names.json"))
            self.assertEqual(z.namelist(), sorted(expected))
            for name in portable.CODE + portable.DOCS:
                self.assertEqual(z.read(name), (self.root / name).read_bytes())
            for name in portable.ALIASES:
                self.assertEqual(z.read(name), launcher_header())
            for name in portable.TABLES + portable.REQUIRED + ("icons/item.png",):
                self.assertEqual(z.read(name), self.entries[name])
            self.assertEqual(json.loads(z.read("state/terrain_names.json")), self.names)
        os.utime(self.root / "README.md", (1600000000, 1600000000))
        custom = self.launcher.rename(self.root / "custom.exe")
        self.assertEqual(first, self.build_fixture(custom))

    def test_requires_original_seed_and_protects_input(self):
        digest = self.write_seed()
        with self.assertRaisesRegex(ValueError, "SHA256"):
            portable.build(self.seed, self.output)
        with self.assertRaisesRegex(ValueError, "replace"):
            portable.build(self.seed, self.seed)
        self.assertEqual(digest, hashlib.sha256(self.seed.read_bytes()).hexdigest())
        self.assertFalse(self.output.exists())

    def test_refuses_seed_alias_and_wrong_build(self):
        self.entries["星布谷地资源地图.exe"] = launcher_header()
        with self.assertRaisesRegex(ValueError, "seed launcher"):
            self.build_fixture()
        for data in (launcher_header(revision=0), b"MZ"):
            self.launcher.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "ResourceMapLauncher"):
                self.build_fixture()

    def test_missing_code_or_resource(self):
        for name in ("runtime/python.exe", "icons/manifest.json", "map-assets/models-3d.json"):
            data = self.entries.pop(name)
            with self.assertRaisesRegex(ValueError, "Missing"):
                self.build_fixture()
            self.entries[name] = data
        (self.root / "capture_feedback.py").unlink()
        with self.assertRaisesRegex(ValueError, "capture_feedback"):
            self.build_fixture()

    def test_rejects_unsafe_names_and_malformed_tables(self):
        for name in ("icons/../outside.png", "runtime/PYTHON.EXE"):
            self.entries[name] = b"unsafe"
            with self.assertRaisesRegex(ValueError, "Unsafe"):
                self.build_fixture()
            del self.entries[name]
        self.entries["state/terrain.json"] = b'{"names":{"1":{"private":1}}}'
        with self.assertRaisesRegex(ValueError, "name table"):
            self.build_fixture()

    def test_rejects_build_paths(self):
        for path, encoding in ((self.launcher, "utf-16le"), (self.root / "README.md", "utf-8")):
            data = path.read_bytes()
            path.write_bytes(data + str(self.root).encode(encoding))
            with self.assertRaisesRegex(ValueError, "Local path"):
                self.build_fixture()
            path.write_bytes(data)

    def test_verification_failure_preserves_previous_package(self):
        self.output.parent.mkdir()
        self.output.write_bytes(b"previous")
        with patch.object(portable, "verify", side_effect=ValueError("damaged")):
            with self.assertRaisesRegex(ValueError, "damaged"):
                self.build_fixture()
        self.assertEqual(self.output.read_bytes(), b"previous")
        self.assertEqual(list(self.output.parent.iterdir()), [self.output])


if __name__ == "__main__":
    unittest.main()
