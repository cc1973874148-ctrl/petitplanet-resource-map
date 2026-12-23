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


def launcher_header(revision=0x10002):
    # Only the fields read by the preflight check. This fixture is not executable.
    data = bytearray(256)
    data[:2] = b"MZ"
    struct.pack_into("<I", data, 60, 128)
    struct.pack_into("<4sH", data, 128, b"PE\0\0", 0x8664)
    struct.pack_into("<H", data, 128 + 24, 0x20B)
    struct.pack_into("<H", data, 128 + 24 + 68, 2)
    data.extend("ResourceMapLauncher.exe\0".encode("utf-16le"))
    data.extend("程序文件".encode("utf-16le"))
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
        self.assets = self.root / "maps.zip"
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
        self.entries.update(dict.fromkeys(portable.SEED_LAUNCHERS, b"old launcher"))
        self.entries.update({
            "state/wildlife.sqlite3": b"private", "state/wildlife.sqlite3-wal": b"private",
            "state/terrain.json": json.dumps({**self.names, "grid": "private"}).encode(),
            "state/star_map.json": b"private", "state/game_profile.json": b"private",
            "state/terrain_names.json": json.dumps(self.names).encode(), "snapshot_server.py": b"old code",
            "README.md": b"old docs", "icons/item.png": b"public icon",
        })

    def write_seed(self):
        with zipfile.ZipFile(self.seed, "w") as z:
            for name, data in self.entries.items():
                z.writestr(name, b"obsolete" if name.startswith(("map-assets/", "state/")) else data)
        with zipfile.ZipFile(self.assets, "w") as z:
            for name, data in self.entries.items():
                z.writestr(name, b"obsolete" if name.startswith(("icons/", "runtime/")) else data)
        return hashlib.sha256(self.seed.read_bytes()).hexdigest()

    def build_fixture(self, launcher=None):
        with patch.object(portable, "SEED_SHA256", self.write_seed()), patch.object(
                portable, "ASSETS_SHA256", hashlib.sha256(self.assets.read_bytes()).hexdigest()):
            return portable.build(self.seed, self.output, launcher, assets=self.assets)

    def test_allowlist_and_reproducibility(self):
        for name in ("runtime/python.exe", "map-assets/config.json", "icons/item.png",
                     "state/terrain.json", "state/star_map.json", "state/wildlife.sqlite3", "local.log", "test.py"):
            path = self.root / name
            path.parent.mkdir(exist_ok=True)
            path.write_bytes(b"private")
        first = self.build_fixture()
        self.assertEqual(first, hashlib.sha256(self.output.read_bytes()).hexdigest())
        with zipfile.ZipFile(self.output) as z:
            names = set(portable.CODE + portable.DOCS + portable.TABLES
                        + portable.REQUIRED + ("icons/item.png", "state/terrain_names.json"))
            self.assertEqual(z.namelist(), ["星布谷地资源地图.exe"] + ["程序文件/" + n for n in sorted(names)])
            self.assertEqual(z.read("星布谷地资源地图.exe"), launcher_header())
            self.assertNotIn("PetitPlanetMap.exe", z.namelist())
            for name in portable.CODE + portable.DOCS:
                self.assertEqual(z.read("程序文件/" + name), (self.root / name).read_bytes())
            for name in portable.TABLES + portable.REQUIRED + ("icons/item.png",):
                self.assertEqual(z.read("程序文件/" + name), self.entries[name])
            self.assertEqual(json.loads(z.read("程序文件/state/terrain_names.json")), self.names)
        os.utime(self.root / "使用说明.txt", (1600000000, 1600000000))
        custom = self.launcher.rename(self.root / "custom.exe")
        self.assertEqual(first, self.build_fixture(custom))

    def test_single_chinese_entry_after_extraction(self):
        self.build_fixture()
        folder = self.root / "测试 解压目录"
        with zipfile.ZipFile(self.output) as package:
            package.extractall(folder)
        self.assertEqual({item.name for item in folder.iterdir()}, {"星布谷地资源地图.exe", "程序文件"})
        self.assertTrue((folder / "星布谷地资源地图.exe").is_file())
        for name in ("runtime/python.exe", "snapshot_server.py", "snapshot_view.html",
                     "state/terrain_names.json", "使用说明.txt", "LICENSE"):
            self.assertTrue((folder / "程序文件" / name).is_file())
        with zipfile.ZipFile(self.output, "a") as package:
            package.writestr("another.exe", b"unexpected launcher")
        with self.assertRaisesRegex(ValueError, "one launcher"):
            portable.verify(self.output, {})

    def test_no_promotional_assets_or_update_files(self):
        self.entries.update({entry: b"not for distribution" for entry in (
            "map-assets/afdian.png", "map-assets/github.png", "map-assets/announcement.html",
            "update.json", "RELEASE_NOTES.md", "UPDATE_ANNOUNCEMENT.md",
        )})
        self.build_fixture()
        with zipfile.ZipFile(self.output) as package:
            self.assertEqual(set(portable.DOCS), {"LICENSE", "THIRD_PARTY_NOTICES.md", "使用说明.txt"})
            for name in package.namelist():
                self.assertNotIn(b"not for distribution", package.read(name))
            self.assertFalse(any(name.endswith("README.md") for name in package.namelist()))

    def test_requires_original_seed_and_protects_input(self):
        digest = self.write_seed()
        with self.assertRaisesRegex(ValueError, "SHA256"):
            portable.build(self.seed, self.output, assets=self.assets)
        with self.assertRaisesRegex(ValueError, "replace"):
            portable.build(self.seed, self.seed, assets=self.assets)
        with self.assertRaisesRegex(ValueError, "replace"):
            portable.build(self.seed, self.assets, assets=self.assets)
        self.assertEqual(digest, hashlib.sha256(self.seed.read_bytes()).hexdigest())
        self.assertFalse(self.output.exists())

    def test_refuses_seed_alias_and_wrong_build(self):
        self.entries["星布谷地资源地图.exe"] = launcher_header()
        with self.assertRaisesRegex(ValueError, "seed launcher"):
            self.build_fixture()
        for data in (launcher_header(revision=0x10001), launcher_header(revision=0x10000), launcher_header(revision=0), launcher_header(revision=1), launcher_header(revision=2),
                     launcher_header(revision=3), launcher_header(revision=4), launcher_header().replace("程序文件".encode("utf-16le"), b""), b"MZ"):
            self.launcher.write_bytes(data)
            with self.assertRaisesRegex(ValueError, "ResourceMapLauncher"):
                self.build_fixture()

    def test_missing_code_or_resource(self):
        for name in ("runtime/python.exe", "icons/manifest.json", "map-assets/road-palette.js", "map-assets/models-3d.json"):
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
        self.entries["state/terrain_names.json"] = b'{"names":{"1":{"private":1}}}'
        with self.assertRaisesRegex(ValueError, "name table"):
            self.build_fixture()

    def test_rejects_build_paths(self):
        for path, encoding in ((self.launcher, "utf-16le"), (self.root / "使用说明.txt", "utf-8")):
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
