"""Live collector: reads player, transforms, entity meta and proto state through
the in-process hook bridge. No PSS snapshot, no clone, no game memory writes.

Writes state/live-latest.json and state/live-timeline.jsonl for consumers.
"""
import argparse
import json
import math
import os
import struct
import sys
import threading
import time
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import numpy as np

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

from runtime_reader import Reader  # noqa: E402


def connect():
    """Default live source. The snapshot server replaces this module-level
    function with an external PSS snapshot reader, so the snapshot build does
    not import or ship the old hook bridge (bridge/ppbridge.dll)."""
    from live_snapshot import connect as bridge_connect
    return bridge_connect()

STATE = os.path.join(HERE, "state")
DISCOVERY = os.path.join(STATE, "discovery.json")
POINTERS = os.path.join(STATE, "pointers.json")

TYPE_INDEX = {
    "core": 2436, "entitydata": 35044, "sync": 29948, "transform": 20515,
    "root": 20733, "stamina": 14758, "fastdata": 4254, "treeinfo": 30402,
}
TRACKED = ("mineral", "item", "tree", "flower", "bush", "crop", "grass",
           "mushroom", "shell", "duckweed", "building",
           "furniture", "gameplay", "npc", "creature")
# Seaplants are decoration only and never need to reach the map.
STATIC_CACHE_CATEGORIES = ("mineral", "reef")
IGNORED_CATEGORIES = ("seaplant",)


def iso_now():
    return datetime.now().astimezone().isoformat()


def q32(b, off=0):
    return struct.unpack_from("<I", b, off)[0]


def q64(b, off=0):
    return struct.unpack_from("<Q", b, off)[0]


def pos3(b):
    return list(struct.unpack("<3f", b[:12]))


def category_of(asset):
    if not asset:
        return "unknown"
    if "/6_Ore/" in asset:
        return "mineral"
    if "/Item/" in asset:
        return "item"
    if "/1_Tree/" in asset:
        return "tree"
    if "/3_Flower/" in asset:
        return "flower"
    if "/2_Bush/" in asset:
        return "bush"
    if "/11_Crop/" in asset:
        return "crop"
    if "/4_Grass/" in asset:
        return "grass"
    if "/7_Mushroom/" in asset:
        return "mushroom"
    if "/8_Shell/" in asset:
        return "shell"
    if "/12_Reef/" in asset:
        return "reef"
    if "/13_Seaplants/" in asset:
        return "seaplant"
    if "/5_DuckWeed/" in asset:
        return "duckweed"
    if "/9_Building/" in asset:
        return "building"
    if "/Furniture/" in asset:
        return "furniture"
    if "/GameplayEntity/" in asset:
        return "gameplay"
    if "/Creature/" in asset:
        return "creature"
    # Real player avatars are plain "Avatar/GoodAvatar" (no leading slash and
    # no category in the asset path). They used to fall through to "other" and
    # were dropped by the snapshot filter, so remote players never reached the
    # page. NPC avatar assets remain ambient NPCs.
    if asset.startswith("Avatar/GoodAvatar"):
        return "otherplayer"
    if "/Avatar/" in asset or "/Character/" in asset:
        return "npc"
    if "tubao" in asset.lower():
        return "mineral"
    if asset.startswith("Scene/"):
        return "scene"
    if asset.startswith("Mesh/"):
        return "mesh"
    return "other"


def player_ready(report):
    """Do not reuse partial scene data saved during a world transition."""
    player = report.get("player") if isinstance(report, dict) else None
    if not isinstance(player, dict) or not report.get("player_guid"):
        return False
    for key in ("transform", "stamina_component"):
        value = player.get(key)
        if not isinstance(value, str):
            return False
        try:
            if not 0 < int(value, 16) < 2**64:
                return False
        except ValueError:
            return False
    return True


class Collector:
    def __init__(self, rate=20.0, write_hz=0.2, duration=0.0, http_port=0, rebind_test=0.0, uid=0, skip_aux=False, reader=None):
        # Snapshot-only map captures don't render the fishing rod or camera
        # state; skip those expensive component scans entirely.
        self.skip_aux = bool(skip_aux)
        self.rate = rate
        self.write_hz = write_hz
        self.duration = duration
        self.http_port = int(http_port)
        self.latest_state = None
        self.state_lock = threading.Lock()
        self.serialized_frame = -1
        self.serialized_json = None
        self.http_server = None
        self.player_uid = int(uid or os.environ.get("PP_PLAYER_UID") or 0)
        self.snap = connect()
        self.bridge = self.snap.bridge
        self.r = reader if reader is not None else Reader(self.snap)
        self.pid = self.snap.pid
        self.klass = {k: self.r.klass(v) for k, v in TYPE_INDEX.items()}
        # Load an existing discovery only if it still belongs to the current
        # game world. Otherwise discover the world here; a public build ships
        # no discovery at all, so this is also the first-run path.
        self.disc = None
        try:
            with open(DISCOVERY, encoding="utf8") as f:
                self.disc = json.load(f)
        except Exception:
            self.disc = None
        sig = self.snap.u64(self.klass["core"])
        fresh = False
        if player_ready(self.disc) and self.disc.get("chosen_core"):
            try:
                fresh = self.snap.u64(int(self.disc["chosen_core"]["address"], 16)) == sig
            except Exception:
                fresh = False
        if not self.disc or not fresh:
            import world_ops
            # uid is optional: world_ops auto-detects the local PlayerSyncData
            # from its camera position when no config/env UID exists.
            report = world_ops.discover_world(self.snap, self.r, uid=self.player_uid or None)
            if not player_ready(report):
                raise RuntimeError("snapshot produced no state: player not ready")
            self.player_uid = int(report.get("player_uid") or self.player_uid or 0)
            self.disc = report
        elif self.disc.get("player_uid"):
            # Reused discovery may be from the previous account after a
            # same-process switch; keep the account id consistent with it.
            self.player_uid = int(self.disc.get("player_uid") or self.player_uid or 0)
        with open(POINTERS, encoding="utf8") as f:
            self.pointers = json.load(f)
        self.core = int(self.disc["chosen_core"]["address"], 16)
        self.player_guid = str(self.disc["player_guid"])
        syncs = [s for s in self.disc.get("sync_candidates", []) if s.get("fields")]
        if not syncs:
            raise RuntimeError("PlayerSyncData not found in discovery")
        self.sync = int(syncs[0]["address"], 16)
        self.player_transform = int(self.disc["player"]["transform"], 16)
        self.player_stamina = int(self.disc["player"]["stamina_component"], 16)
        if self.snap.u64(self.core) != self.klass["core"]:
            raise RuntimeError("EntityManagerCore identity changed after discovery")

        self.read_ms = 0.0
        self.read_calls = 0
        self._init_links()
        self.meta = {}
        self.asset_cache = {}
        self.proto = {}
        self.proto_state = {}
        self.missing_seen = set()
        self.entity_candidates = [int(p, 16) for p in self.pointers.get("entity", [])]
        self.last_scan = 0.0
        self.frame = 0
        self.prev_hp = {}
        self.prev_player = None
        self.prev_who = 0
        self.total_read_ms = 0.0
        self.start = time.perf_counter()
        self.fast = None
        # Loaded by snapshot_collect when the same map is being recaptured.
        # Minerals keep their cached coordinates; reefs are replayed entirely.
        self.static_cache = None
        self.transform_map = {}
        self.root_map = {}
        self.err_streak = 0
        self.last_rebind = 0.0
        self.rebind_test = float(rebind_test)
        self.rebind_tested = False
        self.player_directory = {}
        self.player_nickname = ""
        # Public builds run with PP_PRIVACY=1: identifiers and player names are
        # redacted in every state written/served, while real GUIDs stay internal
        # so entity tracking and map selection continue to work.
        self.privacy = os.environ.get("PP_PRIVACY") == "1"
        self.anon_ids = {}
        self.anon_seq = 0
        self.cam_mgr = None
        self.fishing_rods = []
        self.fishing_drag = []
        self.last_fishing_rod = 0
        if not self.skip_aux:
            try:
                self.cam_mgr = self._find_camera_manager()
                print(f"[{iso_now()}] camera manager {hex(self.cam_mgr) if self.cam_mgr else None}", flush=True)
            except Exception as e:
                print(f"[{iso_now()}] camera manager not found: {e}", flush=True)
            try:
                self.fishing_rods = self._find_objects(self.r.klass(13991), 64)
                self.fishing_drag = self._find_objects(self.r.klass(15871), 8)
                print(f"[{iso_now()}] fishing rods={len(self.fishing_rods)} drag={len(self.fishing_drag)}", flush=True)
            except Exception as e:
                print(f"[{iso_now()}] fishing scan failed: {e}", flush=True)
            # Deep fish analysis (private bridge only): lcfish/lcFishMove
            # components are the per-spawn fish behaviour objects.  Record the
            # live object graph, FishCfg path/raw and position every frame.
            self.fish_logic = []
            self.fish_moves = []
            self._last_fish_aux_scan = 0.0
            self.bag_fish = []
            self._last_bag_scan = 0.0
            self.fish_entitydata = []
            self._last_edata_scan = 0.0
            try:
                self._scan_fish_aux(force=True)
                print(f"[{iso_now()}] fish logic={len(self.fish_logic)} moves={len(self.fish_moves)}", flush=True)
            except Exception as e:
                print(f"[{iso_now()}] fish logic scan failed: {e}", flush=True)
            try:
                self._scan_bag_fish(force=True)
                print(f"[{iso_now()}] fish bag entries={len(self.bag_fish)}", flush=True)
            except Exception as e:
                print(f"[{iso_now()}] fish bag scan failed: {e}", flush=True)
            try:
                self._scan_fish_entitydata(force=True)
                print(f"[{iso_now()}] fish entitydata={len(self.fish_entitydata)}", flush=True)
            except Exception as e:
                print(f"[{iso_now()}] fish entitydata scan failed: {e}", flush=True)
        self._refresh_players()
        self.resolve_proto_candidates()

    def _find_objects(self, klass, limit=16):
        """Find heap objects whose first word is the given Il2CppClass pointer."""
        if not klass:
            return []
        if hasattr(self.snap, 'find_heap_class'):
            return self.snap.find_heap_class(klass, limit=limit)
        out = []
        needle = struct.pack('<Q', klass)
        for m in self.snap.regions():
            if not (0x70000000000 <= m['base'] < 0x80000000000):
                continue
            if m['state'] != 0x1000 or (m['protect'] & 0x100):
                continue
            if (m['protect'] & 0xFF) not in (2, 4, 8):
                continue
            for off in range(0, m['size'], 4 * 1024 * 1024):
                base = m['base'] + off
                size = min(4 * 1024 * 1024, m['size'] - off)
                try:
                    data = self.snap.read(base, size)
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
                        if self.snap.u64(p) == klass:
                            out.append(p)
                            if len(out) >= limit:
                                return out
                    except Exception:
                        pass
        return out

    def _find_camera_manager(self):
        """Locate the singleton HYGCameraManager by scanning heap pointers."""
        target = self.r.klass(1674)
        for m in self.snap.regions():
            if not (0x70000000000 <= m['base'] < 0x80000000000):
                continue
            if m['state'] != 0x1000 or (m['protect'] & 0x100):
                continue
            if (m['protect'] & 0xFF) not in (2, 4, 8):
                continue
            for off in range(0, m['size'], 4 * 1024 * 1024):
                base = m['base'] + off
                size = min(4 * 1024 * 1024, m['size'] - off)
                try:
                    data = self.snap.read(base, size)
                except Exception:
                    continue
                needle = struct.pack('<Q', target)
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
                        if self.snap.u64(p) == target:
                            return p
                    except Exception:
                        pass
        return None

    def _scan_fish_entitydata(self, force=False):
        """Capture generic EntityData for fish entities too (no field skipped)."""
        now = time.perf_counter()
        if not force and now - self._last_edata_scan < 10.0:
            return
        self._last_edata_scan = now
        if self.skip_aux:
            return
        try:
            objs = self._find_objects(self.r.klass(35044), 3000)
            rows = []
            for p in objs:
                try:
                    cfg = self.snap.u32(p + 0x18c)
                    if not (41000 <= cfg <= 41500):
                        continue
                    raw = self.snap.read(p, 0x258)
                    rows.append({
                        "addr": hex(p), "config_id": cfg,
                        "guid": str(struct.unpack_from("<Q", raw, 0x208)[0]),
                        "level": struct.unpack_from("<I", raw, 0x250)[0],
                        "size_scale": struct.unpack_from("<d", raw, 0x1e8)[0],
                        "is_fish_king": bool(raw[0x1ad]),
                        "out_config_id": struct.unpack_from("<I", raw, 0x1fc)[0],
                        "raw": raw.hex(),
                    })
                except Exception:
                    pass
            self.fish_entitydata = rows
        except Exception as e:
            print(f"[{iso_now()}] fish entitydata scan error: {e}", flush=True)

    def _read_fish_entitydata(self):
        out = {"entries": [], "scan_age_s": None}
        if self.skip_aux:
            return out
        self._scan_fish_entitydata(force=False)
        out["entries"] = list(self.fish_entitydata)
        out["scan_age_s"] = round(time.perf_counter() - self._last_edata_scan, 2)
        return out

    def _scan_bag_fish(self, force=False):
        """Scan Proto.Item objects for the player's fish inventory.

        starLevel_ is at +0x138, conFigID_ at +0xe0, count_ at +0x12c,
        gUID_ at +0x148.  Only fish configs 41000-41500 are kept.
        """
        now = time.perf_counter()
        if not force and now - self._last_bag_scan < 5.0:
            return
        self._last_bag_scan = now
        if self.skip_aux:
            return
        try:
            objs = self._find_objects(self.r.klass(37039), 3000)
            seen = {}
            for p in objs:
                try:
                    cfg = self.snap.u32(p + 0xe0)
                    if not (41000 <= cfg <= 41500):
                        continue
                    star = self.snap.u32(p + 0x138)
                    count = self.snap.u32(p + 0x12c)
                    guid = self.snap.u64(p + 0x148)
                    key = (guid, cfg, star, count)
                    if key in seen:
                        continue
                    seen[key] = {"guid": str(guid), "config_id": cfg,
                                 "star": star, "count": count}
                except Exception:
                    pass
            self.bag_fish = sorted(seen.values(), key=lambda x: (x["config_id"], x["star"], x["guid"]))
        except Exception as e:
            print(f"[{iso_now()}] bag fish scan error: {e}", flush=True)

    def _read_bag_fish(self):
        out = {"entries": [], "scan_age_s": None}
        if self.skip_aux:
            return out
        try:
            self._scan_bag_fish(force=False)
            out["entries"] = list(self.bag_fish)
            out["scan_age_s"] = round(time.perf_counter() - self._last_bag_scan, 2)
        except Exception:
            pass
        return out

    def _read_cstr(self, p, limit=160):
        """Read an IL2CPP System.String (length at +0x10, UTF-16 at +0x14)."""
        try:
            if not p:
                return None
            n = self.snap.u32(p + 0x10)
            if n <= 0 or n > limit:
                return None
            return self.snap.read(p + 0x14, n * 2).decode("utf-16le", "replace")
        except Exception:
            return None

    def _scan_fish_aux(self, force=False):
        now = time.perf_counter()
        if not force and now - self._last_fish_aux_scan < 10.0:
            return
        self._last_fish_aux_scan = now
        try:
            self.fish_logic = self._find_objects(self.r.klass(1466), 64)
            self.fish_moves = self._find_objects(self.r.klass(22648), 64)
        except Exception as e:
            print(f"[{iso_now()}] fish aux scan failed: {e}", flush=True)

    def _read_fish_aux(self):
        out = {"logic": [], "moves": [], "scan_age_s": None}
        if self.skip_aux:
            return out
        try:
            self._scan_fish_aux(force=False)
            out["scan_age_s"] = round(time.perf_counter() - self._last_fish_aux_scan, 2)
            moves_by_lf = {}
            for m in self.fish_moves:
                try:
                    lf = self.snap.u64(m + 0x60)
                    if lf:
                        moves_by_lf[lf] = m
                except Exception:
                    pass
            for m in self.fish_moves:
                try:
                    raw = self.snap.read(m, 0xa0)
                    pos = list(struct.unpack_from("<3f", raw, 0x90))
                    lf = struct.unpack_from("<Q", raw, 0x60)[0]
                    out["moves"].append({
                        "addr": hex(m),
                        "lcfish": hex(lf) if lf else None,
                        "pos": [round(v, 4) for v in pos],
                        "raw": raw.hex(),
                    })
                except Exception:
                    pass
            for lf in self.fish_logic:
                try:
                    raw = self.snap.read(lf, 0xb0)
                    fast = struct.unpack_from("<Q", raw, 0x20)[0]
                    hr = struct.unpack_from("<Q", raw, 0x88)[0]
                    fishcfg = 0
                    path = None
                    hr_raw = None
                    if hr:
                        hr_raw = self.snap.read(hr, 0x20).hex()
                        fishcfg = self.snap.u64(hr + 0x10)
                        path = self._read_cstr(self.snap.u64(hr + 0x18))
                    fast_raw = None
                    fast_cfg = None
                    if fast:
                        fast_raw = self.snap.read(fast, 0x28).hex()
                        fast_cfg = self.snap.u32(fast + 0x20)
                    cfg_raw = None
                    if fishcfg:
                        try:
                            cfg_raw = self.snap.read(fishcfg, 0x208).hex()
                        except Exception:
                            pass
                    move = moves_by_lf.get(lf)
                    pos = None
                    if move:
                        try:
                            pos = list(struct.unpack("<3f", self.snap.read(move + 0x90, 12)))
                            pos = [round(v, 4) for v in pos]
                        except Exception:
                            pass
                    views = []
                    try:
                        lst = struct.unpack_from("<Q", raw, 0x68)[0]
                        if lst:
                            cnt = self.snap.u32(lst + 0x18)
                            items = self.snap.u64(lst + 0x10)
                            if items and 0 < cnt <= 16:
                                arr = self.snap.read(items, 0x20 + 8 * cnt)
                                for k in range(cnt):
                                    vp = struct.unpack_from("<Q", arr, 0x20 + 8 * k)[0]
                                    if not vp:
                                        continue
                                    vraw = self.snap.read(vp, 0x100)
                                    views.append({
                                        "addr": hex(vp),
                                        "fish_id": struct.unpack_from("<I", vraw, 0xd8)[0],
                                        "index": struct.unpack_from("<i", vraw, 0xec)[0],
                                        "x0xb8": hex(struct.unpack_from("<Q", vraw, 0xb8)[0]),
                                        "x0xf0_float": struct.unpack_from("<f", vraw, 0xf0)[0],
                                        "x0xf8": struct.unpack_from("<I", vraw, 0xf8)[0],
                                        "raw": vraw.hex(),
                                    })
                    except Exception:
                        pass
                    out["logic"].append({
                        "addr": hex(lf),
                        "x30": hex(struct.unpack_from("<Q", raw, 0x30)[0]),
                        "x38": hex(struct.unpack_from("<Q", raw, 0x38)[0]),
                        "fast_cfg": fast_cfg,
                        "fast_raw": fast_raw,
                        "path": path,
                        "hr_raw": hr_raw,
                        "fishcfg": hex(fishcfg) if fishcfg else None,
                        "fishcfg_raw": cfg_raw,
                        "move": hex(move) if move else None,
                        "pos": pos,
                        "views": views,
                        "q60_raw": self.snap.read(struct.unpack_from("<Q", raw, 0x60)[0], 0x40).hex() if struct.unpack_from("<Q", raw, 0x60)[0] else None,
                        "q58_raw": self.snap.read(struct.unpack_from("<Q", raw, 0x58)[0], 0x20).hex() if struct.unpack_from("<Q", raw, 0x58)[0] else None,
                        "q80_raw": self.snap.read(struct.unpack_from("<Q", raw, 0x80)[0], 0x90).hex() if struct.unpack_from("<Q", raw, 0x80)[0] else None,
                        "raw": raw.hex(),
                    })
                except Exception:
                    pass
        except Exception:
            pass
        return out

    def _read_fishing(self):
        """Read the fishing rod's FishingState and the drag task's line color."""
        states = {0: "Idle", 1: "Throw", 2: "Wait", 3: "Touch", 4: "Eat",
                  5: "Struggle", 6: "Lose", 7: "Success", 8: "GetEmpty",
                  9: "Perform"}
        out = {"rod_state": 0, "rod_state_name": "Idle", "line_color": [0, 0, 0, 0],
               "danger": False, "fish_state": None, "land_pos": None, "fish_pos": None,
               "has_input": False, "active_success": False, "yupiao": None,
               "active_rod": None, "rod_states": [], "dx_open": False,
               "touch_dis": 0.0, "touch_duration": 0.0}
        try:
            player_root = 0
            try:
                player_root = int(self.root_map.get(self.player_guid) or 0)
            except Exception:
                player_root = 0
            if not player_root:
                try:
                    player_root = int(self.meta.get(self.player_guid, {}).get("root") or 0)
                except Exception:
                    player_root = 0
            out["player_root"] = hex(player_root) if player_root else None
            candidates = []
            for addr in self.fishing_rods:
                try:
                    st = self.snap.u32(addr + 0x7c)
                    owner = self.snap.u64(addr + 0x140)
                    dx = bool(self.snap.read(addr + 0x12e, 1)[0])
                    candidates.append((addr, st, owner, dx))
                except Exception:
                    pass
            active = None
            if player_root:
                for addr, st, owner, dx in candidates:
                    if owner == player_root:
                        active = (addr, st, owner)
                        break
            if active is None:
                for addr, st, owner, dx in candidates:
                    if dx:
                        active = (addr, st, owner)
                        self.last_fishing_rod = addr
                        break
            if active is None:
                for addr, st, owner, dx in candidates:
                    if st:
                        active = (addr, st, owner)
                        self.last_fishing_rod = addr
                        break
            if active is None and self.last_fishing_rod:
                # Idle rod still holds the aim/landing state; reuse the rod
                # that was active during the last Throw/Wait.
                active = (self.last_fishing_rod, 0, 0)
            out["rod_states"] = [{"state": st, "dx": dx,
                                  "owner_match": bool(owner == player_root and owner)}
                                 for _, st, owner, dx in candidates]
            if active is not None:
                addr, st, owner = active
                out["active_rod"] = {"state": st, "owner_match": bool(player_root and owner == player_root)}
                out["rod_state"] = st
                out["rod_state_name"] = states.get(st, str(st))
                out["yupiao"] = list(struct.unpack('<3f', self.snap.read(addr + 0xd0, 12)))
                out["dx_open"] = bool(self.snap.read(addr + 0x12e, 1)[0])
                out["touch_dis"] = round(float(struct.unpack('<f', self.snap.read(addr + 0x15c, 4))[0]), 4)
                out["touch_duration"] = round(float(struct.unpack('<f', self.snap.read(addr + 0x170, 4))[0]), 4)
                out["rod_addr"] = hex(addr)
                out["last_yupiao"] = [round(v, 3) for v in struct.unpack('<3f', self.snap.read(addr + 0x70, 12))]
                out["yupiao_cur"] = [round(v, 3) for v in struct.unpack('<3f', self.snap.read(addr + 0x150, 12))]
                out["throw_pos"] = [round(v, 3) for v in struct.unpack('<3f', self.snap.read(addr + 0xb8, 12))]
                out["begin_pos"] = [round(v, 3) for v in struct.unpack('<3f', self.snap.read(addr + 0xac, 12))]
                # Raw rod memory lets us diff every field while the landing
                # circle is toggled between solid / dashed / red.
                out["rod_raw"] = self.snap.read(addr, 0x180).hex()
                try:
                    ch_list = self.snap.u64(addr + 0x20)
                    out["color_handle_count"] = self.snap.u32(ch_list + 0x18) if ch_list else 0
                    obj = self.snap.u64(addr + 0x38)
                    if obj:
                        ry = self.snap.u64(obj + 0x38)  # yupiaoRenderers list
                        out["yupiao_renderer_count"] = self.snap.u32(ry + 0x18) if ry else 0
                        out["yupiao_gameobject"] = hex(self.snap.u64(obj + 0x48))
                        # Diagnostic: renderer objects and their native chunks.
                        # This is pure data (no screenshots); it is used to find
                        # the Material / color / keyword that drives the ring.
                        ry_items = self.snap.u64(ry + 0x10) if ry else 0
                        ry_n = self.snap.u32(ry + 0x18) if ry else 0
                        renderers = []
                        for ri in range(min(ry_n, 4)):
                            rend = self.snap.u64(ry_items + 0x20 + ri * 8)
                            rec = {"addr": hex(rend)}
                            try:
                                rec["managed"] = self.snap.read(rend, 0x20).hex()
                                native = self.snap.u64(rend + 0x10)
                                rec["native"] = hex(native)
                                if native:
                                    rec["native_raw"] = self.snap.read(native, 0x200).hex()
                            except Exception as e:
                                rec["error"] = str(e)
                            renderers.append(rec)
                        out["yupiao_renderers"] = renderers
                        ch_items = self.snap.u64(ch_list + 0x10) if ch_list else 0
                        ch_n = self.snap.u32(ch_list + 0x18) if ch_list else 0
                        handles = []
                        for hi in range(min(ch_n, 8)):
                            hp = self.snap.u64(ch_items + 0x20 + hi * 8)
                            handles.append({"addr": hex(hp),
                                            "raw": self.snap.read(hp, 0x40).hex()})
                        out["color_handles"] = handles
                except Exception as e:
                    out["visual_probe_error"] = str(e)
            if self.fishing_drag:
                d = self.fishing_drag[0]
                color = struct.unpack('<4f', self.snap.read(d + 0x12c, 16))
                out["line_color"] = [round(x, 4) for x in color]
                out["has_input"] = bool(self.snap.read(d + 0x186, 1)[0])
                out["active_success"] = bool(self.snap.read(d + 0x185, 1)[0])
                out["land_pos"] = list(struct.unpack('<3f', self.snap.read(d + 0x170, 12)))
                out["fish_pos"] = list(struct.unpack('<3f', self.snap.read(d + 0x140, 12)))
                out["drag_fish_guid"] = str(self.snap.u64(d + 0xf0))
                out["drag_task_addr"] = hex(d)
                try:
                    out["drag_task_raw"] = self.snap.read(d, 0x120).hex()
                except Exception:
                    pass
                try:
                    cfg_ptr = self.snap.u64(d + 0x68)
                    out["drag_fish_cfg_addr"] = hex(cfg_ptr) if cfg_ptr else ""
                    if cfg_ptr:
                        out["drag_fish_cfg_raw"] = self.snap.read(cfg_ptr, 0x208).hex()
                except Exception as ce:
                    out["drag_fish_cfg_error"] = str(ce)
                fs = self.snap.u64(d + 0xa0)
                if fs:
                    out["fish_state"] = {
                        "color": [round(x, 4) for x in struct.unpack('<4f', self.snap.read(fs + 0x30, 16))],
                        "danger": bool(self.snap.read(fs + 0x45, 1)[0]),
                    }
            return out
        except Exception:
            return out

    def _read_camera(self):
        if not self.cam_mgr:
            return None
        try:
            mgr = self.cam_mgr
            brain = self.snap.u64(mgr + 0x50)
            pos = struct.unpack('<3f', self.snap.read(mgr + 0x13c, 12))
            rot = struct.unpack('<4f', self.snap.read(mgr + 0x110, 16))
            fov = struct.unpack('<f', self.snap.read(brain + 0xb0, 4))[0]
            near = struct.unpack('<f', self.snap.read(brain + 0xb8, 4))[0]
            far = struct.unpack('<f', self.snap.read(brain + 0xbc, 4))[0]
            aspect = struct.unpack('<f', self.snap.read(brain + 0xd8, 4))[0]
            return {"pos": list(pos), "rot": list(rot), "fov": fov,
                    "near": near, "far": far, "aspect": aspect,
                    "brain": hex(brain)}
        except Exception:
            return None

    def _read_cs_string(self, ptr):
        if not ptr:
            return ""
        try:
            n = struct.unpack_from("<I", self.read_one(ptr + 16, 4))[0]
            if not (0 < n < 128):
                return ""
            return self.read_one(ptr + 20, n * 2).decode("utf-16-le", "replace")
        except Exception:
            return ""

    def _refresh_players(self):
        """Map player GUIDs to UID + nickname from PlayerSyncData candidates.

        PlayerSyncData.nickname_ is a C# string pointer at +0x50. Only sync
        candidates with a real player UID (>= 1e6) are kept; the many 1792/0
        candidates are unrelated pooled objects.
        """
        out = {}
        for s in self.disc.get("sync_candidates", []):
            try:
                uid = int(s.get("uid") or 0)
                guid = int(s.get("guid_raw") or 0)
                addr = int(str(s.get("address", "0")), 16)
            except Exception:
                continue
            if uid < 1000000 or guid <= 0:
                continue
            live_nick = ""
            if addr:
                try:
                    live_nick = self._read_cs_string(self.snap.u64(addr + 0x50))
                except Exception:
                    live_nick = ""
            nick = live_nick or s.get("nickname") or ""
            out[str(guid)] = {"uid": uid, "nickname": nick}
        self.player_directory = out
        self.player_nickname = out.get(self.player_guid, {}).get("nickname", "")

    def _scan_player_syncs(self, guids):
        """Resolve PlayerSyncData objects for newly-seen remote avatars.

        The initial discovery sync list is a snapshot; players entering later
        are not in it. Scanning only the unknown avatar GUIDs keeps this cheap
        and lets the page show their real nickname instead of a raw GUID.
        """
        wanted = []
        for g in guids:
            try:
                n = int(g)
            except Exception:
                continue
            if n > 0:
                wanted.append((str(n), struct.pack("<Q", n)))
        if not wanted:
            return {}
        found = {}
        sync_klass = self.klass["sync"]
        for m in self.snap.regions():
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
                    data = self.read_one(base + off, n)
                except Exception:
                    continue
                for gs, pat in wanted:
                    if gs in found:
                        continue
                    pos = 0
                    while True:
                        j = data.find(pat, pos)
                        if j < 0:
                            break
                        pos = j + 1
                        addr = base + off + j - 0x68
                        if addr <= 0:
                            continue
                        try:
                            if q64(self.read_one(addr, 8)) != sync_klass:
                                continue
                            uid = q32(self.read_one(addr + 0x8C, 4))
                            nick = self._read_cs_string(q64(self.read_one(addr + 0x50, 8)))
                            found[gs] = {"address": hex(addr), "uid": uid, "nickname": nick}
                            break
                        except Exception:
                            continue
        return found

    # ---------------- low level reads ----------------
    def br(self, reqs, strict=True):
        if not reqs:
            return []
        t = time.perf_counter()
        out = []
        for i in range(0, len(reqs), 500):
            chunk = reqs[i:i + 500]
            out.extend(self.bridge.read_many(chunk, timeout=3.0, strict=strict))
        self.read_ms += (time.perf_counter() - t) * 1000
        self.read_calls += 1
        return out

    def read_one(self, addr, size):
        return self.bridge.read(addr, size)

    # ---------------- setup ----------------
    def _init_links(self):
        self.active_dict = self.snap.u64(self.core + 0x100)
        self.comp_dict = self.snap.u64(self.core + 0x40)
        self.arrays = {}
        self.array_fields = {}
        self.type_of_key = {}
        self._read_comp_arrays()
        for idx in (20515, 20733, 14758):
            if idx not in self.arrays:
                raise RuntimeError(f"component array for type {idx} not found")

    def _read_comp_arrays(self):
        ptr = self.comp_dict
        n = self.snap.u32(ptr + 0x20)
        arr = self.snap.u64(ptr + 0x18)
        if n > 100000:
            raise RuntimeError("component dictionary too large")
        raw = self.snap.read(arr + 32, n * 24)
        for i in range(n):
            h = struct.unpack_from("<i", raw, i * 24)[0]
            if h < 0:
                continue
            key, val = struct.unpack_from("<QQ", raw, i * 24 + 8)
            if not key or not val:
                continue
            try:
                tp = self.snap.u64(key + 16)
                if tp not in self.type_of_key:
                    self.type_of_key[tp] = self.r.typeinfo(tp).get("type_index")
                idx = self.type_of_key[tp]
            except Exception:
                continue
            if idx in (20515, 20733, 14758) and val:
                self.arrays[idx] = val
        for idx, val in self.arrays.items():
            try:
                cl = self.r.cls(self.snap.u64(val))
                fs = {f["name"]: f["offset"] for f in cl.get("fields", [])
                      if not f.get("is_static")}
                self.array_fields[idx] = {
                    "count": fs["_count"], "items": fs["_components"],
                    "index": fs["_indexToId"],
                }
            except Exception:
                pass

    def resolve_proto_candidates(self):
        cands = self.entity_candidates
        reqs = []
        for p in cands:
            reqs.append((p, 8))
            reqs.append((p + 0x208, 8))
        vals = self.br(reqs, strict=False)
        proto = {}
        for i, p in enumerate(cands):
            a = vals[2 * i]
            g = vals[2 * i + 1]
            if a is None or g is None:
                continue
            if q64(a) == self.klass["entitydata"]:
                guid = q64(g)
                if guid:
                    proto.setdefault(str(guid), p)
        self.proto = proto

    def rescan_entities(self):
        """Scan the IL2CPP heap for EntityData class pointers (rare path)."""
        now = time.perf_counter()
        if now - self.last_scan < 2.0:
            return
        self.last_scan = now
        target = self.klass["entitydata"]
        if hasattr(self.snap, "find_heap_class"):
            found = self.snap.find_heap_class(target)
        else:
            found = []
            for m in self.snap.regions():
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
                        data = self.snap.read(base + off, n)
                    except Exception:
                        continue
                    words = np.frombuffer(data, dtype="<u8")
                    for j in np.flatnonzero(words == target):
                        found.append(base + off + int(j) * 8)
        self.entity_candidates = found
        with open(os.path.join(STATE, "entity-pointers.json"), "w", encoding="utf8") as f:
            json.dump([hex(p) for p in found], f, indent=2)
        self.resolve_proto_candidates()

    # ---------------- fast sample ----------------
    def sample_fast(self):
        reqs = [
            (self.active_dict + 0x20, 4), (self.active_dict + 0x18, 8),
        ]
        for idx in (20515, 20733, 14758):
            obj = self.arrays[idx]
            fs = self.array_fields[idx]
            reqs += [(obj + fs["count"], 4), (obj + fs["items"], 8),
                     (obj + fs["index"], 8)]
        # player transform
        reqs += [(self.player_transform, 8), (self.player_transform + 0x30, 8),
                 (self.player_transform + 0xE0, 12), (self.player_transform + 0xEC, 16)]
        # stamina
        reqs += [(self.player_stamina, 8), (self.player_stamina + 0x30, 8),
                 (self.player_stamina + 0x58, 4), (self.player_stamina + 0x60, 4)]
        # sync
        reqs += [(self.sync, 8), (self.sync + 0x68, 8), (self.sync + 0x8C, 4),
                 (self.sync + 0x70, 4), (self.sync + 0x84, 4), (self.sync + 0x94, 4)]
        v = self.br(reqs)

        n_active = q32(v[0])
        active_arr = q64(v[1])
        comp_info = {}
        j = 2
        for idx in (20515, 20733, 14758):
            comp_info[idx] = (q32(v[j]), q64(v[j + 1]), q64(v[j + 2]))
            j += 3
        player_t_klass, player_t_guid = q64(v[j]), q64(v[j + 1])
        pxyz = pos3(v[j + 2])
        prot = list(struct.unpack("<4f", v[j + 3]))
        j += 4
        stam_klass, stam_guid = q64(v[j]), q64(v[j + 1])
        stam_max, stam_now = q32(v[j + 2]), q32(v[j + 3])
        j += 4
        sync_klass, sync_guid = q64(v[j]), q64(v[j + 1])
        sync_uid, tool_cur, tool_other, tool_equip = (
            q32(v[j + 2]), q32(v[j + 3]), q32(v[j + 4]), q32(v[j + 5]))

        if n_active > 100000:
            raise RuntimeError("active dictionary too large")
        reqs2 = []
        if n_active:
            reqs2.append((active_arr + 32, n_active * 32))
        for idx in (20515, 20733, 14758):
            count, items, ids = comp_info[idx]
            if count > 100000:
                raise RuntimeError("component array too large")
            reqs2.append((ids + 32, count * 8))
            reqs2.append((items + 32, count * 8))
        vals2 = self.br(reqs2, strict=False)

        active = {}
        if n_active and vals2[0]:
            raw = vals2[0]
            for i in range(0, len(raw) - 31, 32):
                h = struct.unpack_from("<i", raw, i)[0]
                if h >= 0:
                    key, guid, serial = struct.unpack_from("<QQI", raw, i + 8)
                    active[str(guid)] = serial
        comp_maps = {}
        k = 1 if n_active else 0
        for idx in (20515, 20733, 14758):
            count, items, ids = comp_info[idx]
            ids_raw = vals2[k] if k < len(vals2) else None
            items_raw = vals2[k + 1] if k + 1 < len(vals2) else None
            k += 2
            m = {}
            if count and ids_raw and items_raw:
                for gi, pi in zip(struct.unpack("<" + str(count) + "Q", ids_raw[:count * 8]),
                                  struct.unpack("<" + str(count) + "Q", items_raw[:count * 8])):
                    g = str(gi)
                    if g in active and pi:
                        m[g] = pi
            comp_maps[idx] = m

        transform_map = comp_maps[20515]
        root_map = comp_maps[20733]
        self.transform_map = transform_map
        self.root_map = root_map

        # Player sanity: fall back to the component map if the cached object moved.
        if player_t_klass != self.klass["transform"] or str(player_t_guid) != self.player_guid:
            if self.player_guid in transform_map:
                self.player_transform = transform_map[self.player_guid]
                self.player_xyz_ok = False
            else:
                raise RuntimeError("player transform missing")
        if stam_klass != self.klass["stamina"] or str(stam_guid) != self.player_guid:
            raise RuntimeError("stamina component identity mismatch")
        if sync_klass != self.klass["sync"] or str(sync_guid) != self.player_guid:
            raise RuntimeError("PlayerSyncData identity mismatch")

        # All active transforms in one batch (validated on every 20th frame).
        # Static minerals already have cached coordinates; only their live
        # hp/count presence is refreshed. Reefs are replayed from the static
        # cache after the capture, so their transforms do not need reading.
        static = self.static_cache if isinstance(self.static_cache, dict) else {}
        static_minerals = static.get("minerals") if isinstance(static.get("minerals"), dict) else {}
        static_reefs = static.get("reefs") if isinstance(static.get("reefs"), dict) else {}
        static_skip = set(static_minerals) | set(static_reefs)
        guards = []
        if (self.frame % 20) == 0:
            for g, p in transform_map.items():
                if g not in static_skip:
                    guards += [(p, 8), (p + 0x30, 8)]
        t_keys = [g for g in transform_map if g not in static_skip]
        # Position (+0xE0, 12 bytes) and rotation quaternion (+0xEC, 16 bytes).
        t_reqs = [(transform_map[g] + 0xE0, 28) for g in t_keys]
        tvals = self.br(t_reqs, strict=False)
        gvals = self.br(guards, strict=False) if guards else []
        positions = {}
        rotations = {}
        for g in transform_map:
            ent = static_minerals.get(g)
            xyz = ent.get("world_xyz") if isinstance(ent, dict) else None
            if isinstance(xyz, list) and len(xyz) == 3:
                positions[g] = list(xyz)
                rot = ent.get("rotation_xyzw")
                if isinstance(rot, list) and len(rot) == 4:
                    rotations[g] = tuple(rot)
        bad = []
        for i, g in enumerate(t_keys):
            p = transform_map[g]
            raw = tvals[i]
            if raw is None:
                bad.append(g)
                continue
            if guards:
                a = gvals[2 * i]
                b = gvals[2 * i + 1]
                if a is None or b is None or q64(a) != self.klass["transform"] or str(q64(b)) != g:
                    bad.append(g)
                    continue
            positions[g] = pos3(raw)
            if len(raw) >= 28:
                rotations[g] = tuple(round(v, 5) for v in struct.unpack_from("<4f", raw, 12))
        for g in bad:
            transform_map.pop(g, None)
            positions.pop(g, None)
            rotations.pop(g, None)

        # Player xyz (read directly above; retry once if the cached object moved)
        if player_t_klass == self.klass["transform"] and str(player_t_guid) == self.player_guid:
            player_xyz = pxyz
        else:
            player_xyz = pos3(self.read_one(self.player_transform + 0xE0, 12))

        player = {
            "guid": self.player_guid,
            "world_xyz": player_xyz,
            "grid_xy": [(player_xyz[0] + 249.3) / 0.6, (player_xyz[2] + 124.5) / 0.6],
            "rotation_xyzw": prot,
            "stamina": stam_now,
            "max_stamina": stam_max,
            "tool_equip_cfg_id": tool_equip,
            "current_tool_cfg_id": tool_cur,
            "other_hand_cfg_id": tool_other,
            "player_uid": sync_uid,
        }
        self.fast = {
            "active": active, "positions": positions, "rotations": rotations,
            "root_map": root_map, "player": player, "comp_info": comp_info,
        }
        return self.fast

    # ---------------- slow refresh ----------------
    def refresh(self):
        active = self.fast["active"]
        root_map = self.fast["root_map"]
        positions = self.fast["positions"]
        # Refresh entity metadata: all roots every 2 s, new ones immediately.
        full = (self.frame % 40) == 0
        # A map switch can leave the old map's GUID metadata in place (or reuse
        # GUIDs) while the Unity asset-path string pointers are reused for new
        # strings. A large batch of new active GUIDs is a map switch: drop the
        # pointer->string cache before the asset strings are read below.
        if full:
            # Only count entities that actually have a root/transform; active
            # effects with no metadata root would otherwise look like a map
            # switch on every full refresh and clear the cache every 2 s.
            new_active = sum(1 for g in active if g not in self.meta and g in root_map)
            if new_active > 20:
                self.asset_cache.clear()
        need = []
        for g in active:
            if g not in positions:
                continue
            m = self.meta.get(g)
            if m is None or not m.get("asset") or (full and m.get("root")):
                need.append(g)
        if need:
            reqs = []
            meta_tmp = {}
            for g in need:
                p = root_map.get(g)
                if not p:
                    continue
                meta_tmp[g] = p
                reqs += [(p, 8), (p + 0x30, 8), (p + 0x68, 8), (p + 0x20, 8)]
            vals = self.br(reqs, strict=False)
            info = {}
            for i, (g, p) in enumerate(meta_tmp.items()):
                a, b, c, d = vals[4 * i:4 * i + 4]
                if a is None or b is None or q64(a) != self.klass["root"] or str(q64(b)) != g:
                    continue
                asset_ptr = q64(c) if c else 0
                fd = q64(d) if d else 0
                info[g] = {"root": p, "asset_ptr": asset_ptr, "fd": fd}
            # Asset strings (only new pointers)
            new_assets = {}
            for g, x in info.items():
                ap = x["asset_ptr"]
                if ap and ap not in self.asset_cache and ap not in new_assets:
                    try:
                        head = self.read_one(ap + 16, 4)
                        n = q32(head)
                        if 0 <= n < 4096:
                            new_assets[ap] = self.read_one(ap + 20, n * 2).decode("utf-16-le", "replace")
                        else:
                            new_assets[ap] = ""
                    except Exception:
                        new_assets[ap] = ""
            self.asset_cache.update(new_assets)
            # Fast data config / active flag
            fd_reqs = []
            fd_keys = []
            for g, x in info.items():
                fd = x["fd"]
                if fd:
                    fd_reqs += [(fd, 8), (fd + 0x20, 4), (fd + 0x10, 1)]
                    fd_keys.append(g)
            fd_vals = self.br(fd_reqs, strict=False) if fd_reqs else []
            cfg_changed = set()
            for i, g in enumerate(fd_keys):
                a, c, d = fd_vals[3 * i:3 * i + 3]
                if a is None or q64(a) != self.klass["fastdata"]:
                    continue
                old_cfg = self.meta.get(g, {}).get("config_id")
                new_cfg = q32(c) if c else None
                if old_cfg is not None and new_cfg is not None and old_cfg != new_cfg:
                    # A GUID was reused by a different prefab. The asset string
                    # cached for its pointer is from the previous map; invalidate
                    # it and force an asset re-read on the next frame.
                    ap = info.get(g, {}).get("asset_ptr")
                    if ap:
                        self.asset_cache.pop(ap, None)
                    cfg_changed.add(g)
                self.meta.setdefault(g, {})["config_id"] = new_cfg
                self.meta[g]["is_active"] = bool(d[0]) if d else None
            for g, x in info.items():
                m = self.meta.setdefault(g, {})
                if g in cfg_changed:
                    m.update(root=x["root"], asset="", category="")
                else:
                    asset = self.asset_cache.get(x["asset_ptr"], "")
                    m.update(root=x["root"], asset=asset, category=category_of(asset))
            for g in list(self.meta):
                if g not in active:
                    self.meta.pop(g, None)

        # Proto states for tracked categories.
        tracked = [g for g in positions
                   if self.meta.get(g, {}).get("category") in TRACKED]
        need_proto = []
        reqs = []
        have = []
        for g in tracked:
            p = self.proto.get(g)
            if not p:
                need_proto.append(g)
                continue
            reqs += [(p, 8), (p + 0x208, 8), (p + 0x184, 4), (p + 0x174, 4),
                     (p + 0x204, 4), (p + 0x170, 4), (p + 0x1D4, 4)]
            if self.meta[g].get("category") == "tree":
                reqs.append((p + 0x98, 8))
            have.append(g)
        vals = self.br(reqs, strict=False) if reqs else []
        idx = 0
        tree_reqs = []
        tree_keys = []
        for g in have:
            cat = self.meta[g].get("category")
            p = self.proto.get(g)
            width = 8 if cat == "tree" else 7
            row = vals[idx:idx + width]
            idx += width
            a, b, hp, count, state, gadget, color_id = row[:7]
            ok = (a is not None and b is not None and q64(a) == self.klass["entitydata"]
                  and str(q64(b)) == g)
            if not ok:
                self.proto.pop(g, None)
                self.proto_state.pop(g, None)
                self.missing_seen.discard(g)
                need_proto.append(g)
                continue
            self.missing_seen.discard(g)
            st = {"hp": q32(hp), "count": q32(count),
                  "state": struct.unpack("<i", state)[0], "gadget_state": q32(gadget),
                  "color_id": q32(color_id)}
            # Oneof payload may carry creature quality/detail (e.g. fish rank).
            try:
                dptr = self.snap.u64(p + 0xC0)
                st["detail_case"] = self.snap.u32(p + 0x244)
                if dptr:
                    dc = self.r.objectclass(dptr)
                    st["detail_type"] = dc.get("name")
                    # dump first 64 payload bytes for offline field mapping
                    st["detail_raw"] = self.snap.read(dptr, 64).hex()
            except Exception:
                pass
            if cat == "tree":
                tp = q64(row[7]) if row[7] else 0
                if tp:
                    tree_reqs += [(tp + 0x30, 4), (tp + 0x34, 4)]
                    tree_keys.append(g)
            # Fish-shadow quality clues live on EntityData, not FishCfg:
            # isFishKing (gold/king?) and level (quality tier), plus size.
            # Optional metadata: read each field independently so one failed
            # read (e.g. out_config_id) cannot discard a valid size_scale/star.
            for key, fn in (
                ("is_fish_king", lambda: bool(self.snap.read(p + 429, 1)[0])),
                ("level", lambda: self.snap.u32(p + 592)),
                ("size_scale", lambda: round(struct.unpack("<d", self.snap.read(p + 488, 8))[0], 4)),
                ("out_config_id", lambda: self.snap.u32(p + 508)),
            ):
                try:
                    st[key] = fn()
                except Exception:
                    pass
            self.proto_state[g] = st
        # Gadget interaction prompt: EntityData.gamePlayOpt_ (Proto.GadgetInfo)
        # carries interactId / isEnableInteract.  The cave-lobster "head out"
        # holdable-ready state is reflected here; gadget_state/state are not it.
        gp_reqs, gp_keys = [], []
        for g in tracked:
            p = self.proto.get(g)
            if p:
                gp_reqs.append((p + 0x138, 8))
                gp_keys.append(g)
        gp_vals = self.br(gp_reqs, strict=False) if gp_reqs else []
        gp_list = []
        for i, g in enumerate(gp_keys):
            gp_raw = gp_vals[i] if i < len(gp_vals) else None
            gp = q64(gp_raw) if gp_raw else 0
            gp_list.append((g, gp))
        gi_reqs, gi_pairs = [], []
        gadget_info_klass = self.r.klass(38764)
        for g, gp in gp_list:
            if not gp:
                continue
            gi_reqs += [(gp, 8), (gp + 48, 8)]
            gi_pairs.append(g)
        gi_vals = self.br(gi_reqs, strict=False) if gi_reqs else []
        for i, g in enumerate(gi_pairs):
            cls_a = gi_vals[2 * i] if 2 * i < len(gi_vals) else None
            dat = gi_vals[2 * i + 1] if 2 * i + 1 < len(gi_vals) else None
            if not cls_a or not dat:
                continue
            if q64(cls_a) != gadget_info_klass:
                continue
            iid = struct.unpack_from('<I', dat, 0)[0]
            enabled = bool(dat[4])
            self.proto_state.setdefault(g, {}).update({
                "interact_enabled": enabled, "interact_id": iid})
        tvals = self.br(tree_reqs, strict=False) if tree_reqs else []
        for i, g in enumerate(tree_keys):
            a, b = tvals[2 * i:2 * i + 2]
            if a is not None and b is not None:
                self.proto_state.setdefault(g, {}).update({
                    "shaking_drop": q32(a), "chopping_drop": q32(b)})
        # Flower harvest flag: entity stays as an empty plant after picking.
        flower_keys = []
        flower_ptrs = []
        for g in tracked:
            if self.meta.get(g, {}).get("category") == "flower" and self.proto.get(g):
                flower_keys.append(g)
                flower_ptrs.append((self.proto[g] + 0x20, 8))
        if flower_ptrs:
            fvals = self.br(flower_ptrs, strict=False)
            info_reqs = []
            info_keys = []
            for i, g in enumerate(flower_keys):
                raw = fvals[i] if i < len(fvals) else None
                fp = q64(raw) if raw else 0
                if fp:
                    info_reqs.append((fp + 0x31, 1))
                    info_keys.append(g)
            if info_reqs:
                ivals = self.br(info_reqs, strict=False)
                for i, g in enumerate(info_keys):
                    raw = ivals[i] if i < len(ivals) else None
                    if raw is not None:
                        self.proto_state.setdefault(g, {})["is_harvested"] = bool(raw[0])
        for g in list(self.proto_state):
            if g not in positions or self.meta.get(g, {}).get("category") not in TRACKED:
                self.proto_state.pop(g, None)

        if need_proto:
            # Only pay for a candidate refresh / heap rescan when a new GUID is
            # unresolved. Some scene models simply have no EntityData; they must
            # not trigger a 500 MB rescan every couple of seconds.
            new_missing = [g for g in need_proto if g not in self.missing_seen]
            for g in new_missing:
                self.missing_seen.add(g)
            if new_missing:
                self.resolve_proto_candidates()
                still = [g for g in new_missing if g not in self.proto]
                if still:
                    self.rescan_entities()

    # ---------------- output ----------------
    def build_state(self):
        f = self.fast
        active = f["active"]
        positions = f["positions"]
        rotations = f.get("rotations", {})
        ents = []
        for g, xyz in positions.items():
            m = self.meta.get(g, {})
            if m.get("category") in IGNORED_CATEGORIES:
                continue
            e = {
                "guid": g,
                "serial": active.get(g),
                "grid_xy": [(xyz[0] + 249.3) / 0.6, (xyz[2] + 124.5) / 0.6],
                "world_xyz": [round(xyz[0], 3), round(xyz[1], 3), round(xyz[2], 3)],
                "rotation_xyzw": rotations.get(g),
                "asset_path": m.get("asset"),
                "category": m.get("category"),
                "config_id": m.get("config_id"),
                "is_active": m.get("is_active"),
            }
            st = self.proto_state.get(g)
            if st:
                e.update(st)
            ents.append(e)
        by_cat = {}
        for e in ents:
            by_cat[e["category"] or "unknown"] = by_cat.get(e["category"] or "unknown", 0) + 1
        player = dict(f["player"])
        info = self.player_directory.get(self.player_guid, {})
        player["nickname"] = info.get("nickname") or self.player_nickname or ""
        player["uid"] = info.get("uid") or player.get("player_uid")
        state = {
            "captured_at": iso_now(),
            "pid": self.pid,
            "frame": self.frame,
            "player": player,
            "players": self.player_directory,
            "entities": ents,
            "summary": {
                "active": len(active), "with_transform": len(ents),
                "with_asset": sum(1 for e in ents if e.get("asset_path")),
                "with_proto_state": sum(1 for e in ents if "hp" in e),
                "categories": by_cat,
            },
            "timing": {
                "sample_ms": None, "read_ms": round(self.read_ms, 3),
                "read_calls": self.read_calls,
                "running_s": round(time.perf_counter() - self.start, 2),
            },
        }
        if not self.skip_aux:
            state["camera"] = self._read_camera()
            state["fishing"] = self._read_fishing()
        state["fish_aux"] = self._read_fish_aux()
        state["bag_fish"] = self._read_bag_fish()
        state["fish_entitydata"] = self._read_fish_entitydata()
        return self._redact_state(state) if self.privacy else state

    def _redact_state(self, state):
        """Remove player names/UIDs and remap GUIDs in the public output."""
        def tok(g):
            if g is None:
                return None
            g = str(g)
            if g not in self.anon_ids:
                self.anon_seq += 1
                self.anon_ids[g] = f"p{self.anon_seq:05d}"
            return self.anon_ids[g]
        p = state.get("player") or {}
        p["guid"] = tok(p.get("guid"))
        p["nickname"] = "玩家"
        p["uid"] = 0
        p["player_uid"] = 0
        state["player"] = p
        state["players"] = {}
        for e in state.get("entities") or []:
            e["guid"] = tok(e.get("guid"))
            e["serial"] = 0
        state["pid"] = 0
        state["privacy"] = True
        return state

    def start_http(self):
        """Serve the live state from memory; the file is only a low-rate snapshot."""
        if not self.http_port:
            return
        collector = self
        view_path = os.path.join(HERE, "live_view.html")
        terrain_path = os.path.join(STATE, "terrain.json")

        class Handler(BaseHTTPRequestHandler):
            def _send(self, status, body, ctype):
                self.send_response(status)
                self.send_header("Content-Type", ctype)
                self.send_header("Cache-Control", "no-store")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def _json(self, status, obj):
                self._send(status, json.dumps(obj, ensure_ascii=False).encode("utf-8"),
                           "application/json; charset=utf-8")

            def do_GET(self):
                path = self.path.split("?", 1)[0]
                try:
                    if path in ("/", "/index.html", "/live_view.html"):
                        with open(view_path, "rb") as f:
                            self._send(200, f.read(), "text/html; charset=utf-8")
                        return
                    if path == "/api/live":
                        with collector.state_lock:
                            st = collector.latest_state
                            if st is None:
                                self._json(503, {"ok": False, "error": "no_state"})
                                return
                            frame = st.get("frame")
                            if collector.serialized_frame != frame:
                                collector.serialized_json = json.dumps(
                                    st, ensure_ascii=False, separators=(",", ":")
                                ).encode("utf-8")
                                collector.serialized_frame = frame
                            body = collector.serialized_json
                        self._send(200, body, "application/json; charset=utf-8")
                        return
                    if path == "/api/terrain":
                        with open(terrain_path, "rb") as f:
                            self._send(200, f.read(), "application/json; charset=utf-8")
                        return
                    if path.startswith("/map-assets/"):
                        rel = path[len("/map-assets/"):]
                        root = os.path.join(HERE, "map-assets")
                        fp = os.path.normpath(os.path.join(root, rel))
                        ext = os.path.splitext(fp)[1].lower()
                        allowed = {".png", ".webp", ".jpg", ".jpeg", ".json", ".js",
                                   ".html", ".css", ".woff2", ".ttf", ".otf"}
                        if (ext not in allowed or not fp.startswith(root + os.sep)
                                or ".." in rel.split("/") or not os.path.isfile(fp)):
                            self._json(404, {"ok": False, "error": "not_found"})
                            return
                        mime = {".png": "image/png", ".webp": "image/webp", ".jpg": "image/jpeg",
                                ".jpeg": "image/jpeg", ".json": "application/json; charset=utf-8",
                                ".js": "text/javascript; charset=utf-8", ".html": "text/html; charset=utf-8",
                                ".css": "text/css; charset=utf-8", ".woff2": "font/woff2",
                                ".ttf": "font/ttf", ".otf": "font/otf"}[ext]
                        with open(fp, "rb") as f:
                            self._send(200, f.read(), mime)
                        return
                    if path.startswith("/icons/"):
                        name = os.path.basename(path[len("/icons/"):])
                        ext = os.path.splitext(name)[1].lower()
                        if ext not in (".png", ".webp", ".jpg", ".jpeg", ".json"):
                            self._json(404, {"ok": False, "error": "not_found"})
                            return
                        fp = os.path.join(HERE, "icons", name)
                        if not os.path.isfile(fp):
                            self._json(404, {"ok": False, "error": "not_found"})
                            return
                        mime = {".png": "image/png", ".webp": "image/webp",
                                ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                                ".json": "application/json; charset=utf-8"}[ext]
                        with open(fp, "rb") as f:
                            self._send(200, f.read(), mime)
                        return
                    if path == "/api/health":
                        with collector.state_lock:
                            st = collector.latest_state or {}
                        self._json(200, {
                            "ok": True, "mode": "live-in-process-hook-read",
                            "pss": False, "frame": st.get("frame"),
                            "captured_at": st.get("captured_at"),
                            "server": "collector-inprocess",
                        })
                        return
                    self._json(404, {"ok": False, "error": "not_found"})
                except Exception as exc:
                    self._json(500, {"ok": False, "error": str(exc)})

            def log_message(self, fmt, *args):
                pass

        self.http_server = ThreadingHTTPServer(("127.0.0.1", self.http_port), Handler)
        threading.Thread(target=self.http_server.serve_forever, daemon=True).start()
        print(f"[{iso_now()}] live map: http://127.0.0.1:{self.http_port}/", flush=True)

    def rebind_world(self, reason="stale world"):
        """Map switch: rediscover the current world and rewrite the terrain.

        Entering another player's map replaces EntityManagerCore/PlayerSyncData
        and TGridCtrl. The old cached pointers then read garbage (for example
        "active dictionary too large"), so scan the heap again in-process,
        update all addresses, clear per-map caches and re-extract the TGrid
        height layer. The page notices the new terrain_id on its own.
        """
        now = time.perf_counter()
        if now - self.last_rebind < 3.0:
            return False
        self.last_rebind = now
        print(f"[{iso_now()}] REBIND start: {reason}", flush=True)
        try:
            import world_ops
            report = world_ops.discover_world(self.snap, self.r, uid=self.player_uid)
            syncs = [s for s in report.get("sync_candidates", []) if s.get("fields")]
            if not syncs:
                syncs = [s for s in report.get("sync_candidates", []) if s.get("uid")]
            if not syncs:
                raise RuntimeError("no PlayerSyncData candidate")
            player = report.get("player", {})
            if not player.get("transform") or not player.get("stamina_component"):
                raise RuntimeError("player components not found")
            self.disc = report
            self.core = int(report["chosen_core"]["address"], 16)
            self.player_guid = str(report["player_guid"])
            self.sync = int(syncs[0]["address"], 16)
            self.player_transform = int(player["transform"], 16)
            self.player_stamina = int(player["stamina_component"], 16)
            self._refresh_players()
            with open(POINTERS, encoding="utf8") as f:
                self.pointers = json.load(f)
            self.entity_candidates = [int(p, 16) for p in self.pointers.get("entity", [])]
            if self.snap.u64(self.core) != self.klass["core"]:
                raise RuntimeError("EntityManagerCore identity changed after discovery")
            self._init_links()
            # Clear per-map caches; GUIDs/objects belong to the old world.
            # asset_cache is critical: Unity asset-path string pointers can be
            # reused after a map switch. Keeping the old mapping made a new-map
            # entity show the old map's asset (e.g. a seaplant displayed as the
            # previous map's 白朱顶红株).
            self.meta = {}
            self.asset_cache = {}
            self.proto = {}
            self.proto_state = {}
            self.missing_seen = set()
            self.fast = None
            self.last_scan = 0.0
            self.transform_map = {}
            self.root_map = {}
            self.prev_hp = {}
            self.prev_player = None
            self.prev_who = 0
            self.resolve_proto_candidates()
            try:
                world_ops.extract_terrain(self.snap, self.r)
                import build_terrain_height
                build_terrain_height.main()
            except Exception as e:
                print(f"[{iso_now()}] REBIND terrain refresh failed: "
                      f"{type(e).__name__}: {e}", flush=True)
            self.err_streak = 0
            print(f"[{iso_now()}] REBIND ok: core={hex(self.core)} sync={hex(self.sync)} "
                  f"player={player.get('grid_xy')}", flush=True)
            return True
        except Exception as e:
            print(f"[{iso_now()}] REBIND failed: {type(e).__name__}: {e}", flush=True)
            return False

    def run(self, *, publish_latest=True):
        if self.http_port:
            self.start_http()
        latest_path = os.path.join(STATE, "live-latest.json")
        timeline_path = os.path.join(STATE, "live-timeline.jsonl")
        stop_path = os.path.join(STATE, "STOP")
        if os.path.exists(stop_path):
            os.remove(stop_path)
        self.prev_player = None
        self.prev_hp = {}
        timeline = open(timeline_path, "a", encoding="utf8")
        last_print = 0.0
        last_write = 0.0
        last_timeline = 0.0
        last_move_print = 0.0
        last_players = 0.0
        last_avatar_scan = 0.0
        interrupted = False
        try:
            while True:
                if self.duration and (time.perf_counter() - self.start) >= self.duration:
                    break
                if os.path.exists(stop_path):
                    break
                tick = time.perf_counter()
                self.read_ms = 0.0
                self.read_calls = 0
                self.frame += 1
                if (self.rebind_test and not self.rebind_tested
                        and (time.perf_counter() - self.start) >= self.rebind_test):
                    self.rebind_tested = True
                    self.rebind_world("scheduled rebind test")
                try:
                    self.sample_fast()
                    self.err_streak = 0
                    # Remote nicknames can be populated slightly later than the
                    # PlayerSyncData object itself; re-read them once per second.
                    if time.perf_counter() - last_players >= 1.0:
                        try:
                            self._refresh_players()
                        except Exception:
                            pass
                        last_players = time.perf_counter()
                    self.refresh()
                    # A player who joins after discovery is not in the static
                    # sync list; locate their PlayerSyncData by GUID and add the
                    # nickname while they are on the map.
                    unknown = [g for g, m in self.meta.items()
                               if m.get("asset") == "Avatar/GoodAvatar"
                               and g != self.player_guid
                               and g not in self.player_directory]
                    if unknown and time.perf_counter() - last_avatar_scan >= 2.0:
                        try:
                            found = self._scan_player_syncs(unknown)
                        except Exception:
                            found = {}
                        for g, info in found.items():
                            if info.get("uid", 0) < 1000000:
                                continue
                            self.player_directory[g] = {"uid": info["uid"],
                                                        "nickname": info["nickname"]}
                            cands = self.disc.setdefault("sync_candidates", [])
                            if not any(int(c.get("guid_raw") or 0) == int(g) for c in cands):
                                cands.append({"address": info["address"],
                                              "guid_raw": int(g),
                                              "uid": info["uid"],
                                              "nickname": info["nickname"]})
                            if not self.privacy:
                                print(f"[{iso_now()}] REMOTE_PLAYER {g} uid={info['uid']} nick={info['nickname']!r}", flush=True)
                        last_avatar_scan = time.perf_counter()
                    state = self.build_state()
                    state["timing"]["sample_ms"] = round((time.perf_counter() - tick) * 1000, 2)
                    with self.state_lock:
                        self.latest_state = state
                    # Changes
                    p = state["player"]
                    moved = False
                    if self.prev_player:
                        dx = p["world_xyz"][0] - self.prev_player["world_xyz"][0]
                        dz = p["world_xyz"][2] - self.prev_player["world_xyz"][2]
                        dist = math.hypot(dx, dz)
                        if dist > 0.02:
                            moved = True
                    now = time.perf_counter()
                    if publish_latest and now - last_write >= 1.0 / max(0.1, self.write_hz):
                        tmp = latest_path + ".tmp"
                        with open(tmp, "w", encoding="utf8") as fh:
                            json.dump(state, fh, ensure_ascii=False, separators=(",", ":"))
                        os.replace(tmp, latest_path)
                        last_write = now
                    if now - last_timeline >= 1.0:
                        # Lightweight history: player, counts, minerals and dropped items.
                        rec = {
                            "t": state["captured_at"], "frame": state["frame"],
                            "player": {k: p[k] for k in
                                       ("world_xyz", "grid_xy", "rotation_xyzw", "stamina",
                                        "max_stamina", "tool_equip_cfg_id", "current_tool_cfg_id")},
                            "summary": state["summary"],
                            "minerals": [
                                {k: e.get(k) for k in
                                 ("guid", "config_id", "grid_xy", "hp", "count")}
                                for e in state["entities"] if e.get("category") == "mineral"
                            ],
                        }
                        timeline.write(json.dumps(rec, ensure_ascii=False) + "\n")
                        timeline.flush()
                        last_timeline = now
                    # Print status / resource changes.
                    changes = []
                    for e in state["entities"]:
                        if e.get("category") in ("mineral", "item") and "hp" in e:
                            old = self.prev_hp.get(e["guid"])
                            if old is not None and old != e["hp"]:
                                changes.append((e["guid"], old, e["hp"]))
                    if changes:
                        print(f"[{iso_now()}] STATE_CHANGE {changes}", flush=True)
                    self.prev_hp = {e["guid"]: e["hp"] for e in state["entities"]
                                    if e.get("category") in ("mineral", "item") and "hp" in e}
                    if moved and now - last_move_print >= 0.5:
                        print(f"[{iso_now()}] MOVE xyz={p['world_xyz']} grid={p['grid_xy']} "
                              f"stamina={p['stamina']}/{p['max_stamina']}", flush=True)
                        last_move_print = now
                    if now - last_print >= 1.0:
                        s = state["summary"]
                        print(f"[{iso_now()}] f={self.frame} fps={self.frame / max(1e-6, now - self.start):.1f} "
                              f"sample_ms={state['timing']['sample_ms']} read_ms={self.read_ms:.2f} "
                              f"active={s['active']} pos={s['with_transform']} "
                              f"proto={s['with_proto_state']} player={p['world_xyz']} "
                              f"stamina={p['stamina']}/{p['max_stamina']}", flush=True)
                        last_print = now
                    self.prev_player = p
                except Exception as e:
                    self.err_streak += 1
                    msg = f"{type(e).__name__}: {e}"
                    print(f"[{iso_now()}] sample error: {msg}", flush=True)
                    stale_markers = (
                        "active dictionary too large", "component array too large",
                        "player transform missing", "stamina component identity mismatch",
                        "PlayerSyncData identity mismatch", "EntityManagerCore identity changed",
                    )
                    if any(m in msg for m in stale_markers) or self.err_streak >= 3:
                        if not self.rebind_world(msg):
                            time.sleep(0.2)
                    else:
                        time.sleep(0.1)
                elapsed = time.perf_counter() - tick
                sleep = (1.0 / self.rate) - elapsed
                if sleep > 0:
                    time.sleep(sleep)
        except KeyboardInterrupt:
            interrupted = True
        finally:
            timeline.close()
            if not interrupted:
                print("collector finished", flush=True)
            self.snap.close()


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--rate", type=float, default=20.0)
    ap.add_argument("--write-hz", type=float, default=0.2)
    ap.add_argument("--duration", type=float, default=0.0)
    ap.add_argument("--http-port", type=int, default=0)
    ap.add_argument("--rebind-test", type=float, default=0.0,
                    help="test only: force one in-process rediscovery after N seconds")
    ap.add_argument("--uid", type=int, default=0,
                    help="player UID used for first-run world discovery")
    args = ap.parse_args()
    col = Collector(rate=args.rate, write_hz=args.write_hz, duration=args.duration,
                    http_port=args.http_port, rebind_test=args.rebind_test,
                    uid=args.uid)
    col.run()


if __name__ == "__main__":
    main()
