"""Build a local Windows package from current sources and a pinned offline ZIP."""
from __future__ import annotations

import argparse
import hashlib
import json
import os
from pathlib import Path
import stat
import struct
import tempfile
import zipfile

ROOT = Path(__file__).resolve().parents[1]
VERSION = "1.1.1.2"
ASSETS_SHA256 = "5b99c50d6c0082800cbafda9ef8d1fa9940a3392c454cd6875503ff56a5af11c"
SEED_SHA256 = "d22a1d9fb7000193a780c6e60be50d7eb265ad52b61e36fecee1e80dedc98fbb"
LAUNCHER = "launcher/bin/Release/net48/ResourceMapLauncher.exe"
SEED_LAUNCHERS = ("PetitPlanetMap.exe", "星布谷地资源地图.exe")
ENTRY = "星布谷地资源地图.exe"
FILES = "程序文件/"
CODE = (
    "snapshot_server.py", "snapshot_view.html", "snapshot_collect.py", "snapshot.py",
    "game_process.py", "capture_worker.py", "capture_diagnostics.py", "capture_feedback.py",
    "fish_shadow_info.py", "live_collector.py", "runtime_reader.py", "decode_metadata.py",
    "entity_extract.py", "codex_collector.py", "world_ops.py", "build_terrain_height.py",
    "field_audit.py", "game_profile.py",
    "wildlife_history.py", "wildlife_species.py",
)
# Package only end-user instructions and required notices. Repository
# documentation, release history and preview images stay outside the app.
DOCS = ("LICENSE", "THIRD_PARTY_NOTICES.md", "使用说明.txt")
TABLES = (
    "state/quality_by_name.json", "state/quality_by_config.json",
    "state/codex_catalog.json", "state/recipe_catalog.json",
)
NAME_KEYS = ("names", "names_by_config", "official_names_by_config", "official_names_by_stem")
TREES = ("runtime/", "map-assets/hitmasks/", "icons/")
REQUIRED = (
    "runtime/python.exe", "runtime/python314.dll", "runtime/LICENSE.txt",
    "runtime/DLLs/_ctypes.pyd", "runtime/Lib/encodings/__init__.py",
    "runtime/DLLs/_sqlite3.pyd", "runtime/DLLs/sqlite3.dll", "runtime/Lib/sqlite3/__init__.py",
    "runtime/Lib/site-packages/PIL/__init__.py", "runtime/Lib/site-packages/numpy/__init__.py",
    "map-assets/road-palette.js", "map-assets/models-3d.json", "map-assets/site-map.json", "map-assets/vendor/three.min.js",
    "map-assets/hitmasks/manifest.json", "map-assets/textures/stone-path.png",
    "icons/manifest.json",
)


def file_hash(stream) -> str:
    digest = hashlib.sha256()
    for chunk in iter(lambda: stream.read(1024 * 1024), b""):
        digest.update(chunk)
    return digest.hexdigest()


def local_file(path: Path) -> bytes:
    if path.is_symlink() or not path.is_file():
        raise ValueError(f"Missing or linked input: {path.name}")
    data = path.read_bytes()
    if not data:
        raise ValueError(f"Empty input: {path.name}")
    # Check the actual build paths, including strings embedded in a .NET binary.
    for directory in (ROOT, Path.home(), path.resolve().parent):
        if directory == directory.parent:
            continue
        for text in {str(directory), directory.as_posix()}:
            if text.encode() in data or text.encode("utf-16le") in data:
                raise ValueError(f"Local path in {path.name}")
    return data


def check_launcher(data: bytes, seed: zipfile.ZipFile) -> None:
    if any(data == seed.read(name) for name in SEED_LAUNCHERS):
        raise ValueError("Rebuild the launcher. The seed launcher cannot be used.")
    # Check PE32+ x64 GUI, original assembly name and VS_FIXEDFILEINFO file version.
    # These catch build mistakes. The caller must supply a trusted local build.
    pe = int.from_bytes(data[60:64], "little")
    major, minor, build, revision = map(int, VERSION.split("."))
    version = struct.pack("<IIII", 0xFEEF04BD, 0x10000, major << 16 | minor, build << 16 | revision)
    if (not data.startswith(b"MZ") or pe < 64 or data[pe:pe + 6] != b"PE\0\0\x64\x86"
            or data[pe + 24:pe + 26] != b"\x0b\x02" or data[pe + 92:pe + 94] != b"\x02\0"
            or "ResourceMapLauncher.exe\0".encode("utf-16le") not in data or version not in data
            or FILES.rstrip("/").encode("utf-16le") not in data):
        raise ValueError(f"Expected an x64 GUI ResourceMapLauncher.exe version {VERSION}")


def terrain_names(seed: zipfile.ZipFile) -> bytes:
    original = json.loads(seed.read("state/terrain_names.json"))
    names = {}
    for key in NAME_KEYS:
        table = original.get(key) if isinstance(original, dict) else None
        if not isinstance(table, dict) or not table or not all(isinstance(v, str) for v in table.values()):
            raise ValueError(f"Invalid name table: {key}")
        names[key] = table
    return json.dumps(names, ensure_ascii=False, sort_keys=True, separators=(",", ":")).encode()


def seed_files(seed: zipfile.ZipFile, *, assets: bool) -> list[str]:
    def wanted(name):
        return name.startswith(("map-assets/", "state/")) == assets

    selected = []
    seen = set()
    for info in seed.infolist():
        name = info.filename
        if info.is_dir():
            continue
        if (name.casefold() in seen or "\\" in name or ":" in name
                or any(not part or part.endswith((" ", ".")) for part in name.split("/"))
                or stat.S_ISLNK(info.external_attr >> 16)):
            raise ValueError("Unsafe or duplicate seed entry")
        seen.add(name.casefold())
        if wanted(name) and (name.startswith(TREES) or name in REQUIRED or name in TABLES):
            selected.append(name)
    present = set(seed.namelist())
    for name in REQUIRED + TABLES + SEED_LAUNCHERS + ("state/terrain_names.json",):
        if wanted(name) and (name not in present or not seed.getinfo(name).file_size):
            raise ValueError(f"Missing or empty seed entry: {name}")
    return selected


def write_package(seed: zipfile.ZipFile, assets: zipfile.ZipFile, dest: Path, launcher: Path) -> dict[str, bytes]:
    copied = {name: seed for name in seed_files(seed, assets=False)}
    copied.update({name: assets for name in seed_files(assets, assets=True)})
    exe = local_file(launcher)
    check_launcher(exe, seed)
    check_launcher(exe, assets)
    local = {name: local_file(ROOT / name) for name in CODE + DOCS}
    local["state/terrain_names.json"] = terrain_names(assets)
    hashes = {}
    with zipfile.ZipFile(dest, "w") as output:
        # One visible entry. All runtime files and documentation stay together
        # relative to the launcher, regardless of the working directory.
        for name in [ENTRY, *sorted([*copied, *local])]:
            if name == ENTRY:
                dest_name, data = ENTRY, exe
            else:
                dest_name = FILES + name
                data = local[name] if name in local else copied[name].read(name)
            # Use fixed timestamps and DOS attributes, independent of the build host.
            info = zipfile.ZipInfo(dest_name, (1980, 1, 1, 0, 0, 0))
            info.create_system = 0
            info.external_attr = 0x20
            output.writestr(info, data, compress_type=zipfile.ZIP_DEFLATED, compresslevel=6)
            hashes[dest_name] = hashlib.sha256(data).digest()
    return hashes


def verify(dest: Path, hashes: dict[str, bytes]) -> None:
    with zipfile.ZipFile(dest) as package:
        if ([n for n in package.namelist() if not n.startswith(FILES)] != [ENTRY]
                or [n for n in package.namelist() if n.lower().endswith(".exe")
                    and not n.startswith(FILES + "runtime/")] != [ENTRY]):
            raise ValueError("Expected exactly one launcher at the root")
        if package.namelist() != list(hashes):
            raise ValueError("Unexpected package contents")
        for name, expected in hashes.items():
            if hashlib.sha256(package.read(name)).digest() != expected:
                raise ValueError(f"Package verification failed: {name}")


def build(seed: Path, output: Path, launcher: Path | None = None, *, assets: Path) -> str:
    launcher = launcher or ROOT / LAUNCHER
    if output.suffix.lower() != ".zip" or output.is_symlink():
        raise ValueError("Output must be a regular ZIP file")
    if output.exists() and (output.samefile(seed) or output.samefile(assets) or (launcher.exists() and output.samefile(launcher))):
        raise ValueError("Output cannot replace an input")
    with seed.open("rb") as source, assets.open("rb") as resources:
        if file_hash(resources) != ASSETS_SHA256:
            raise ValueError("Assets SHA256 mismatch. Use the original v1.1.1 Windows x64 ZIP.")
        if file_hash(source) != SEED_SHA256:
            raise ValueError("Seed SHA256 mismatch. Use the original v1.0.6.2 Windows x64 ZIP.")
        output.parent.mkdir(parents=True, exist_ok=True)
        with tempfile.NamedTemporaryFile(dir=output.parent, delete=False) as temp:
            dest = Path(temp.name)
        try:
            with zipfile.ZipFile(source) as original, zipfile.ZipFile(resources) as maps:
                hashes = write_package(original, maps, dest, launcher)
            verify(dest, hashes)
            with dest.open("rb") as complete:
                digest = file_hash(complete)
            os.replace(dest, output)
            return digest
        finally:
            dest.unlink(missing_ok=True)


def main() -> None:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--seed", required=True, type=Path)
    parser.add_argument("--assets", required=True, type=Path)
    parser.add_argument("--output", required=True, type=Path)
    parser.add_argument("--launcher", type=Path, default=ROOT / LAUNCHER)
    args = parser.parse_args()
    try:
        digest = build(args.seed, args.output, args.launcher, assets=args.assets)
    except OSError as exc:
        parser.error(exc.strerror or "File operation failed")
    except (ValueError, zipfile.BadZipFile) as exc:
        parser.error(str(exc))
    print(f"SHA256 {digest}  {args.output.name}")


if __name__ == "__main__":
    main()
