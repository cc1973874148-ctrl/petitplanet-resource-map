"""Build the v1.1.0 formal source/interface/data/renderer package.

This package intentionally has no launcher EXE, no Python runtime, no HTML/CSS
layout, no icon files, no reference-site low-poly models, and no Star Station /
Auto Fishing launcher entries. It is a developer kit, not a ready-to-run app.
The test package remains the full-feature build.
"""
import hashlib
import json
import os
import re
import shutil
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent
OUT = ROOT / 'formal' / 'v1.1.0' / 'PetitPlanet-Resource-Map-v1.1.0-source'
ZIP = ROOT / 'formal' / 'v1.1.0' / 'PetitPlanet-Resource-Map-v1.1.0-source.zip'
RUNTIME_SITE = ROOT / 'dist' / '星布谷地资源地图-快照版' / 'runtime' / 'Lib' / 'site-packages'

if OUT.exists():
    shutil.rmtree(OUT)
if ZIP.exists():
    ZIP.unlink()
OUT.mkdir(parents=True, exist_ok=True)

CODE = [
    'snapshot_server.py', 'snapshot_collect.py', 'snapshot.py', 'capture_worker.py',
    'capture_diagnostics.py', 'capture_feedback.py', 'fish_shadow_info.py', 'live_collector.py',
    'runtime_reader.py', 'decode_metadata.py', 'game_process.py', 'game_profile.py',
    'entity_extract.py', 'codex_collector.py', 'world_ops.py',
    'build_terrain_height.py', 'field_audit.py',
]
for name in CODE:
    shutil.copy2(ROOT / name, OUT / name)

# Renderer: keep the inline renderer/control code, but do not ship the HTML
# document, CSS, or control layout. The JS is deliberately a source module.
html = (ROOT / 'snapshot_view.html').read_text(encoding='utf8')
scripts = re.findall(r'<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>', html, re.S | re.I)
(OUT / 'renderer').mkdir(parents=True, exist_ok=True)
(OUT / 'renderer' / 'snapshot_view.js').write_text('\n\n'.join(scripts), encoding='utf8')

# Map assets: keep self-made models and rendering resources; remove the
# reference-site model catalog and filter the mapping tables accordingly.
assets = OUT / 'map-assets'
shutil.copytree(
    ROOT / 'map-assets', assets,
    ignore=shutil.ignore_patterns('models-3d-reference.json', 'afdian.png', 'github.png'))
models_path = assets / 'models-3d.json'
models = json.load(open(models_path, encoding='utf8'))
keep = {k for k in models if k.startswith('custom/') or k.startswith('crop/')}
models = {k: v for k, v in models.items() if k in keep}
models_path.write_text(json.dumps(models, ensure_ascii=False, separators=(',', ':')), encoding='utf8')
smap_path = assets / 'site-map.json'
smap = json.load(open(smap_path, encoding='utf8'))
smap['byConfig'] = {k: v for k, v in (smap.get('byConfig') or {}).items() if v in keep}
smap['byToken'] = [[t, k] for t, k in (smap.get('byToken') or []) if k in keep]
smap['selected'] = [k for k in (smap.get('selected') or []) if k in keep]
smap['furnitureModels'] = [k for k in (smap.get('furnitureModels') or []) if k in keep]
smap['cropKeys'] = [k for k in (smap.get('cropKeys') or []) if k in keep]
smap_path.write_text(json.dumps(smap, ensure_ascii=False, separators=(',', ':')), encoding='utf8')

# Generic data tables only; never per-account terrain, star maps, schema, or
# capture caches.
state = OUT / 'state'
state.mkdir(parents=True, exist_ok=True)
for name in ('terrain_names.json', 'quality_by_name.json', 'quality_by_config.json',
             'codex_catalog.json', 'recipe_catalog.json'):
    src = ROOT / 'state' / name
    if src.exists():
        shutil.copy2(src, state / name)

# Keep the tested third-party dependency set; do not ship python.exe, DLLs or
# the Python standard library.
if not RUNTIME_SITE.exists():
    raise SystemExit('missing built runtime site-packages: ' + str(RUNTIME_SITE))
shutil.copytree(RUNTIME_SITE, OUT / 'Lib' / 'site-packages')

for name in ('LICENSE', 'THIRD_PARTY_NOTICES.md', 'requirements.txt'):
    shutil.copy2(ROOT / name, OUT / name)
shutil.copy2(ROOT / 'FORMAL_README.md', OUT / 'README.md')

with zipfile.ZipFile(ZIP, 'w', zipfile.ZIP_DEFLATED, compresslevel=6) as z:
    for base, dirs, files in os.walk(OUT):
        for f in files:
            fp = Path(base) / f
            z.write(fp, fp.relative_to(OUT))

# Hard packaging checks for the formal policy.
with zipfile.ZipFile(ZIP) as z:
    names = {n.replace('\\', '/') for n in z.namelist()}
    bad = [n for n in names if n.lower().endswith(('.exe', '.html', '.htm'))]
    if bad:
        raise SystemExit('formal package must not contain exe/html: ' + ', '.join(sorted(bad)[:20]))
    if any(n == 'PetitPlanetMap.exe' or n == 'runtime/python.exe' for n in names):
        raise SystemExit('formal package must not contain launcher/runtime')
    if any(n.startswith('launcher/') for n in names):
        raise SystemExit('formal package must not contain launcher source')
    if any(n.startswith('icons/') for n in names):
        raise SystemExit('formal package must not contain icons')
    if 'map-assets/models-3d-reference.json' in names:
        raise SystemExit('formal package must not contain reference models')
    if (OUT / 'renderer' / 'snapshot_view.js').stat().st_size <= 0:
        raise SystemExit('renderer module missing')
    if 'Lib/site-packages/numpy/__init__.py' not in names:
        raise SystemExit('site-packages missing numpy')
    if not any(n.startswith('Lib/site-packages/PIL/') for n in names):
        raise SystemExit('site-packages missing Pillow')
    if not any(n == 'README.md' for n in names):
        raise SystemExit('formal README missing')

sha = hashlib.sha256(ZIP.read_bytes()).hexdigest()
(ZIP.parent / 'SHA256.txt').write_text(f"{sha}  {ZIP.name}\n", encoding='utf8')
(ZIP.parent / 'PACKAGE_INFO.txt').write_text(
    'version=v1.1.0\nkind=formal-source-developer-kit\n'
    'contains_exe=false\ncontains_python_runtime=false\ncontains_html=false\n'
    'contains_layout=false\ncontains_icons=false\ncontains_reference_lowpoly=false\n'
    f'sha256={sha}\n', encoding='utf8')
print('formal_package', ZIP, round(ZIP.stat().st_size / 1048576, 1), 'MB')
print('models kept', len(models), 'byConfig', len(smap['byConfig']),
      'byToken', len(smap['byToken']), 'cropKeys', len(smap['cropKeys']))
print('sha256', sha)
