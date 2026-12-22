"""Isolated service tests. No game, child process or real map files are opened."""
import contextlib
import http.client
import io
import json
import os
from pathlib import Path
import stat
import sys
import tempfile
import threading
from types import SimpleNamespace
import unittest
from unittest.mock import patch

import capture_diagnostics as diag
import capture_worker
from capture_feedback import EDITION, describe
import snapshot_server as svc

GIB = 2**30
MEMORY = {"system": {"performance": {
    "physical_avail": 13 * GIB, "commit_total": 31 * GIB, "commit_limit": 32 * GIB},
    "system_disk": {"path": "PRIVATE", "free": 12 * GIB}}, "game": {"uid": "PRIVATE"}}


class FeedbackTest(unittest.TestCase):
    def test_denied_game_access_is_not_a_folder_or_memory_problem(self):
        for trigger in ("manual", "auto", "hotkey", "codex"):
            with self.subTest(trigger=trigger):
                exc = svc.WorkerCaptureError("PRIVATE", mode="map", code=5, phase="open_target")
                issue = describe(exc, svc._error_info(exc), stage="capture", trigger=trigger,
                                 before=MEMORY)
                self.assertEqual((issue["error_phase"], issue["error_category"], issue["error_code"]),
                                 ("open_target", "permission", 5))
                text = issue["error_summary"]
                for field in ("Windows", "游戏进程", "运行权限", "停止重试", "错误码 5"):
                    self.assertIn(field, text)
                for field in ("PRIVATE", "解压", "目录", "已提交", "物理可用"):
                    self.assertNotIn(field, text)
                self.assertTrue(issue["pause_auto"])

    def test_winerror_errno_and_snapshot_stages(self):
        denied = PermissionError(13, "PRIVATE")
        denied.winerror = 5
        for exc, stage, phase, category, label in [
            (denied, "open_target", "open_target", "permission", "错误码 5"),
            (OSError(5, "PRIVATE"), "save", "save", "files", "Errno 5"),
            (RuntimeError("[Errno 5] PRIVATE"), "capture", "capture", "files", "Errno 5"),
            (PermissionError(13, "PRIVATE"), "capture", "capture", "permission", "Errno 13"),
            (PermissionError(13, "PRIVATE", "PRIVATE"), "capture", "files", "files", "Errno 13"),
            (OSError(28, "PRIVATE"), "save", "save", "disk", "磁盘空间不足"),
            (RuntimeError("[WinError 5] PRIVATE"), "save", "save", "files", "错误码 5"),
            (RuntimeError("[WinError 5] PRIVATE"), "launch", "launch", "permission", "启动抓取程序"),
            (RuntimeError("PssCaptureSnapshot [WinError 5] PRIVATE"), "capture",
             "pss_create", "permission", "拒绝创建快照"),
            (RuntimeError("PssQuerySnapshot [WinError 5] PRIVATE"), "capture",
             "pss_query", "permission", "拒绝查询快照"),
            (RuntimeError("PssCaptureSnapshot [WinError 1450] PRIVATE"), "capture",
             "pss_create", "system_resources", "错误码 1450"),
            (RuntimeError("PssCaptureSnapshot [WinError 1455] PRIVATE"), "capture",
             "pss_create", "commit_limit", "错误码 1455"),
        ]:
            with self.subTest(stage=stage, category=category, label=label):
                info = diag.classify_error(exc)
                issue = describe(exc, info, stage=stage, trigger="manual")
                self.assertEqual((issue["error_phase"], issue["error_category"]), (phase, category))
                self.assertIn(label, issue["error_summary"])
                self.assertNotIn("PRIVATE", json.dumps(issue))

    def test_worker_output_write_does_not_reuse_snapshot_phase(self):
        fake = SimpleNamespace(capture=lambda **kwargs: {}, capture_codex=lambda: {})
        modules = {"snapshot_collect": fake, "snapshot": SimpleNamespace(LAST_PHASE="open_target")}
        with tempfile.TemporaryDirectory() as folder, patch.dict(sys.modules, modules), \
                patch.object(diag, "memory_snapshot", return_value={}), \
                patch("builtins.print"), patch.object(os, "replace", side_effect=PermissionError(13, "PRIVATE")):
            path = Path(folder) / "test.json"
            for mode in ("map", "codex"):
                with patch.object(sys, "argv", ["capture_worker.py", mode, "--output", str(path)]):
                    self.assertEqual(capture_worker.main(), 1)
                result = json.loads(path.read_text(encoding="utf8"))
                self.assertEqual(result["__worker_phase__"], "save")

    def test_worker_write_error_survives_unwritable_error_file(self):
        fake = SimpleNamespace(capture=lambda **kwargs: {})
        out = io.StringIO()
        with patch.dict(sys.modules, {"snapshot_collect": fake}), \
                patch.object(sys, "argv", ["worker", "map", "--output", "PRIVATE"]), \
                patch.object(diag, "memory_snapshot", return_value={}), \
                patch("builtins.open", side_effect=OSError(28, "PRIVATE")), \
                contextlib.redirect_stdout(out):
            self.assertEqual(capture_worker.main(), 1)
        self.assertNotIn("PRIVATE", out.getvalue())
        with tempfile.TemporaryDirectory() as folder, patch.object(svc, "STATE", folder), \
                patch.object(svc, "_assign_capture_job", return_value=False), \
                patch.object(svc, "_memory_context", return_value={}), \
                patch.object(svc.subprocess, "Popen") as start:
            start.return_value.communicate.return_value = (out.getvalue(), "")
            start.return_value.returncode = 1
            with self.assertRaises(svc.WorkerCaptureError) as caught:
                svc._run_capture_worker("map")
            exc = caught.exception
            issue = describe(exc, svc._error_info(exc), stage="capture", trigger="manual")
            self.assertEqual((issue["error_phase"], issue["error_category"]), ("save", "disk"))

    def test_temporary_file_and_worker_launch_errors(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(svc, "STATE", folder), \
                patch.object(svc, "_memory_context", return_value={}), \
                patch.object(svc.subprocess, "Popen", side_effect=PermissionError(13, "PRIVATE")) as start:
            with patch.object(tempfile, "mkstemp", side_effect=PermissionError(13, "PRIVATE")), \
                    self.assertRaises(PermissionError) as caught:
                svc._run_capture_worker("codex")
            start.assert_not_called()
            exc = caught.exception
            issue = describe(exc, svc._error_info(exc), stage="codex", trigger="codex")
            self.assertEqual((issue["error_phase"], issue["error_category"]), ("save", "files"))
            with self.assertRaises(svc.WorkerCaptureError) as caught:
                svc._run_capture_worker("map")
            self.assertEqual(caught.exception.phase, "launch")

    def test_only_current_error_and_allowlisted_numbers(self):
        exc = RuntimeError("PssCaptureSnapshot [WinError 1455] PRIVATE")
        result = describe(exc, diag.classify_error(exc), stage="init", trigger="manual", before=MEMORY)
        text = result["error_summary"]
        for field in ("1455", "创建快照", "已提交 31.00 / 32.00", "物理可用 13.00", "余量 1.00"):
            self.assertIn(field, text)
        self.assertNotIn("PRIVATE", json.dumps(result))
        self.assertTrue(result["pause_auto"])

    def test_errors_are_not_all_commit_limit(self):
        for error, category in [
            (RuntimeError("PssCaptureSnapshot"), "snapshot"),
            (RuntimeError("PssCaptureSnapshot WinError 5"), "permission"),
            (RuntimeError("PssCaptureSnapshot [WinError 50]"), "snapshot"),
            (RuntimeError("[WinError 1450]"), "system_resources"),
            (RuntimeError("[WinError 28]"), "other"),
            (OSError(28, "no space"), "disk"),
            (RuntimeError("OSError: [Errno 28] PRIVATE"), "disk"),
            (RuntimeError("MemoryError"), "process_memory"),
            (MemoryError(), "process_memory"),
            (RuntimeError("PetitPlanet.exe is not running"), "game_missing"),
            (RuntimeError("snapshot produced no state"), "not_ready"),
            (RuntimeError("ModuleNotFoundError: PRIVATE"), "runtime"),
            (TimeoutError(), "timeout"),
        ]:
            with self.subTest(category=category, error=str(error)):
                result = describe(error, diag.classify_error(error), stage="capture", trigger="hotkey")
                self.assertEqual(result["error_category"], category)
                self.assertNotIn("PRIVATE", result["error_summary"])

    def test_bad_sample_does_not_leak_raw_input(self):
        fields = {"commit_total": float("inf"), "commit_limit": "PRIVATE", "physical_avail": -1}
        data = describe(ValueError("PRIVATE"), {"code": True}, stage="PRIVATE", trigger="PRIVATE",
                        before={"system": {"performance": fields}}, failure=MEMORY)
        self.assertIn("失败时物理可用", data["error_summary"])
        self.assertNotIn("PRIVATE", data["error_summary"])
        self.assertIsNone(data["error_code"])

    def test_child_only_limits(self):
        with patch.dict(os.environ, {"OMP_NUM_THREADS": "7"}):
            env = svc._worker_environment()
            for key in ("OPENBLAS_NUM_THREADS", "MKL_NUM_THREADS", "OMP_NUM_THREADS"):
                self.assertEqual(env[key], "1")
            self.assertEqual(os.environ["OMP_NUM_THREADS"], "7")

    def test_short_lived_workers_can_reuse_local_bytecode(self):
        with tempfile.TemporaryDirectory() as folder, patch.object(svc, "STATE", folder), \
                patch.object(svc, "_assign_capture_job", return_value=False), \
                patch.object(svc, "_memory_context", return_value={}), \
                patch.object(svc.subprocess, "Popen") as start:
            def finish(timeout):
                args = start.call_args.args[0]
                Path(args[args.index("--output") + 1]).write_text('{"frame":1}')
                return "", ""

            proc = start.return_value
            proc.communicate.side_effect = finish
            proc.returncode = 0
            self.assertEqual(svc._run_capture_worker("map"), {"frame": 1})
            args = start.call_args.args[0]
            self.assertNotIn("-B", args)
            self.assertIn("-E", args)
            self.assertIn("-s", args)
            self.assertEqual(start.call_args.kwargs["env"]["OPENBLAS_NUM_THREADS"], "1")

    def test_terrain_errors_are_not_treated_as_missing_game_data(self):
        for exc in (OSError(28, "full"), OSError(1455, "commit"), RuntimeError("[WinError 1450]"),
                    PermissionError(), MemoryError()):
            self.assertTrue(diag.is_resource_error(exc))
            worker = svc.WorkerCaptureError(str(exc), mode="map", phase="terrain", **diag.classify_error(exc))
            summary = describe(worker, svc._error_info(worker), stage="capture", trigger="auto")
            self.assertTrue(summary["pause_auto"])
            self.assertIn("生成地形", summary["error_summary"])
        self.assertFalse(diag.is_resource_error(RuntimeError("missing terrain")))


def frame(name="A"):
    return {"frame": name, "entities": [], "_map_terrain": {
        "identity": {"core": name, "player_guid": "test"}, "hash": name, "ready": True}}


class ServiceTest(unittest.TestCase):
    def setUp(self):
        stack = contextlib.ExitStack()
        self.addCleanup(stack.close)
        self.root = Path(stack.enter_context(tempfile.TemporaryDirectory()))
        files = {key: str(self.root / Path(getattr(svc, key)).name) for key in (
            "LIVE", "TERRAIN", "TERRAIN_IDENTITY", "STARS", "THEME", "CONFIG", "PREFERENCES")}
        stack.enter_context(patch.multiple(svc, STATE=str(self.root), **files,
            _busy=False, _codex_busy=False, _auto_on=False, _auto_interval=10.0, _auto_stop=None,
            _auto_thread=None, _last_ok=0, _last_failure={}, _error_id=0, _stopping=False,
            _capture_requests=0, _capture_requests_by_trigger={}, _published_terrain=None, _auto_captures=0))
        self.worker = stack.enter_context(patch.object(svc, "_run_capture_worker", return_value=frame()))
        self.audit = stack.enter_context(patch.object(svc.field_audit, "audit_capture",
                                                      side_effect=lambda st: (st, {})))
        stack.enter_context(patch.object(svc, "_game_started_recently", return_value=False))
        stack.enter_context(patch.object(svc, "_memory_context", return_value=MEMORY))
        stack.enter_context(patch.object(svc.subprocess, "Popen", side_effect=AssertionError("No live worker")))
        Path(svc.TERRAIN).write_text('{"terrain_id":"A"}')
        self.server = svc.QuietHTTPServer(("127.0.0.1", 0), svc.Handler)
        self.thread = threading.Thread(target=self.server.serve_forever, args=(0.01,), daemon=True)
        self.thread.start()

    def tearDown(self):
        worker = svc._auto_thread
        svc.set_auto(False)
        if worker:
            worker.join(2)
        self.server.shutdown()
        self.server.server_close()
        self.thread.join(2)

    def request(self, path, payload=None, **headers):
        con = http.client.HTTPConnection(*self.server.server_address, timeout=4)
        try:
            if payload is None:
                con.request("GET", path, headers=headers)
            else:
                headers.setdefault("X-PetitPlanet-Action", "1")
                con.request("POST", path, json.dumps(payload), headers)
            resp = con.getresponse()
            return resp.status, json.loads(resp.read())
        finally:
            con.close()

    def test_status_and_owner(self):
        status, info = self.request("/api/snapshot/status")
        self.assertEqual((status, info["edition"], info["server_pid"]), (200, EDITION, os.getpid()))
        self.assertEqual(info["last_error_id"], 0)
        for headers, code in [({"X-PetitPlanet-Action": "0"}, 403), ({"Origin": "null"}, 403),
                              ({"X-PetitPlanet-Server-Pid": "0"}, 409)]:
            self.assertEqual(self.request("/api/snapshot/capture", {}, **headers)[0], code)
        self.worker.assert_not_called()

    def test_codex_failure_pauses_timer_and_updates_map_and_launcher(self):
        svc.set_auto(True, 30, immediate=False)
        self.worker.side_effect = svc.WorkerCaptureError("PRIVATE", mode="codex",
                                                        code=5, phase="open_target")
        http, data = self.request("/api/codex/capture", {})
        self.assertEqual((http, data["trigger"], data["error_phase"]), (500, "codex", "open_target"))
        self.assertIn("持续抓取已暂停", data["error_summary"])
        self.assertNotIn("PRIVATE", str(data))
        for path in ("/api/snapshot/status", "/api/auto/status"):
            _, status = self.request(path)
            self.assertEqual(status["last_error_trigger"], "codex")
            self.assertEqual(status["last_error_id"], data["error_id"])
            self.assertEqual(status["last_error_summary"], data["error_summary"])
            self.assertEqual(status["last_error_phase"], "open_target")
            self.assertEqual(status["last_error_code"], 5)
        self.assertFalse(svc.auto_status()["on"])
        self.worker.side_effect = None
        self.worker.return_value = {"one": 1}
        self.assertEqual(self.request("/api/codex/capture", {})[0], 200)
        self.assertEqual(svc.status()["last_error_id"], 0)
        self.assertIsNone(svc.status()["last_error_phase"])
        self.assertFalse(svc.auto_status()["on"])

    def test_successful_codex_does_not_hide_a_map_failure(self):
        self.worker.side_effect = svc.WorkerCaptureError("PRIVATE", mode="map", code=5,
                                                        phase="save", category="permission")
        _, info = self.request("/api/snapshot/capture", {})
        self.assertEqual((info["error_phase"], info["error_category"]), ("save", "files"))
        self.assertNotIn("持续抓取已暂停", info["error_summary"])
        self.worker.side_effect = None
        self.worker.return_value = {"one": 1}
        self.assertTrue(svc.codex_capture_now()["ok"])
        self.assertEqual(svc.status()["last_error_id"], info["error_id"])
        self.assertEqual(svc.status()["last_error_trigger"], "manual")

    def test_fast_action_replies_consume_the_request_before_dispatch(self):
        for endpoint in ("/api/codex/cache/clear", "/api/codex/capture", "/api/snapshot/capture"):
            handler = object.__new__(svc.Handler)
            handler.server = self.server
            handler.path = endpoint
            handler.headers = {"Host": "localhost", "X-PetitPlanet-Action": "1", "Content-Length": "2"}
            handler.rfile = io.BytesIO(b"{}")
            timeouts = []
            handler.connection = SimpleNamespace(gettimeout=lambda: None, settimeout=timeouts.append)
            with patch.object(svc, "_busy", True), patch.object(handler, "_json") as reply:
                handler.do_POST()
                self.assertEqual(reply.call_args.args[0], 409)
            self.assertEqual(handler.rfile.tell(), 2)
            self.assertEqual(timeouts[-1], None)
        self.worker.assert_not_called()

    def test_incomplete_or_invalid_action_body_never_starts_a_capture(self):
        for length in ("-1", "bad", "4096", "3"):
            handler = object.__new__(svc.Handler)
            handler.server = self.server
            handler.path = "/api/snapshot/capture"
            handler.headers = {"Host": "localhost", "X-PetitPlanet-Action": "1", "Content-Length": length}
            handler.connection = SimpleNamespace(gettimeout=lambda: None, settimeout=lambda n: None)
            handler.rfile = io.BytesIO(b"{}")
            with patch.object(handler, "_json") as reply:
                handler.do_POST()
                self.assertEqual(reply.call_args.args[0], 400)
        self.worker.assert_not_called()

    def test_codex_busy_stopping_and_unwritable_cache(self):
        for key, http, reason in (("_busy", 409, "capture_in_progress"),
                                  ("_stopping", 503, "service_stopping")):
            with patch.object(svc, key, True):
                for endpoint in ("/api/codex/cache/clear", "/api/codex/capture"):
                    code, data = self.request(endpoint, {})
                    self.assertEqual((code, data["error"]), (http, reason))
                    self.assertTrue(data["error_summary"])
        with patch.object(os, "replace", side_effect=PermissionError("PRIVATE")):
            code, data = self.request("/api/codex/cache/clear", {})
        self.assertEqual((code, data["error"]), (500, "cache_clear_failed"))
        self.assertIn("可写", data["error_summary"])
        self.assertNotIn("PRIVATE", str(data))
        self.worker.assert_not_called()

    def seed_codex(self):
        files = {"star_map.json": {"a": 2}, "star_map_101.json": {"a": 2},
                 "star_map_102.json": {"b": 3}, "star_map_owner.json": {"uid": 101},
                 "codex_objects.json": {}, "config.json": {"player_uid": 101}}
        for name, data in files.items():
            (self.root / name).write_text(json.dumps(data), encoding="utf8")
        return files

    def test_codex_clear_is_scoped_to_the_selected_account(self):
        files = self.seed_codex()
        with patch.dict(os.environ, {"PP_PLAYER_UID": ""}):
            self.assertTrue(svc.clear_codex_cache()["ok"])
        self.assertEqual(json.loads(Path(svc.STARS).read_bytes()), {})
        for name in ("star_map_101.json", "star_map_owner.json", "codex_objects.json"):
            self.assertFalse((self.root / name).exists())
        self.assertEqual(json.loads((self.root / "star_map_102.json").read_bytes()), files["star_map_102.json"])
        self.assertFalse(list(self.root.glob(".codex-clear-*")))

    def test_changed_view_cancels_pending_clear(self):
        header = "X-PetitPlanet-Codex-Version"
        url = "/api/codex/cache/clear"
        self.assertEqual(svc._codex_view_version(), "missing")
        self.seed_codex()
        confirmed = svc._codex_view_version()
        previous = os.stat(svc.STARS).st_mtime_ns
        os.utime(svc.STARS, ns=(previous, previous + 5_000_000_000))
        current = str(os.stat(svc.STARS).st_mtime_ns // 100)
        self.assertNotEqual(current, confirmed)
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        with patch.dict(os.environ, {"PP_PLAYER_UID": ""}):
            for stale in ("missing", confirmed):
                code, result = self.request(url, {}, **{header: stale})
                self.assertEqual((code, result["error"]), (409, "codex_view_changed"))
                self.assertIn("未清除", result["error_summary"])
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
            self.assertEqual(self.request(url, {}, **{header: current})[0], 200)
        self.assertTrue((self.root / "star_map_102.json").exists())

    @unittest.skipUnless(os.name == "nt", "Windows read-only attribute")
    def test_windows_readonly_cache_is_never_partially_cleared(self):
        self.seed_codex()
        before = {p.name: p.read_bytes() for p in self.root.iterdir()}
        for name in ("star_map.json", "star_map_101.json", "star_map_owner.json", "codex_objects.json"):
            with self.subTest(name=name), patch.dict(os.environ, {"PP_PLAYER_UID": ""}):
                path = self.root / name
                path.chmod(stat.S_IREAD)
                try:
                    self.assertEqual(svc.clear_codex_cache()["error"], "cache_clear_failed")
                    self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
                finally:
                    path.chmod(stat.S_IWRITE)

    def test_ambiguous_history_and_partial_clear_leave_originals_intact(self):
        with patch.dict(os.environ, {"PP_PLAYER_UID": ""}):
            for owner in (None, "{}", '{"uid":0}', '{"uid":102}', "broken"):
                self.seed_codex()
                path = self.root / "star_map_owner.json"
                if owner is None:
                    path.unlink()
                else:
                    path.write_text(owner, encoding="utf8")
                before = {p.name: p.read_bytes() for p in self.root.iterdir()}
                code, result = self.request("/api/codex/cache/clear", {})
                self.assertEqual((code, result["error"]), (409, "codex_owner_unknown"))
                self.assertIn("未清除", result["error_summary"])
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})
            self.seed_codex()
            (self.root / "star_map_101.json").write_text('{"different":1}')
            self.assertEqual(svc.clear_codex_cache()["error"], "codex_owner_unknown")
            self.seed_codex()
            before = {p.name: p.read_bytes() for p in self.root.iterdir()}
            for operation in (patch.object(tempfile, "mkdtemp", side_effect=PermissionError()),
                              patch.object(os, "replace", side_effect=PermissionError())):
                with operation:
                    self.assertEqual(svc.clear_codex_cache()["error"], "cache_clear_failed")
                self.assertEqual(before, {p.name: p.read_bytes() for p in self.root.iterdir()})

    def test_anonymous_capture_invalidates_the_previous_owner(self):
        self.seed_codex()
        with patch.dict(sys.modules, {"runtime_reader": SimpleNamespace(Reader=None)}):
            import codex_collector as cc
        owner = self.root / "star_map_owner.json"
        with patch.multiple(cc, STATE=str(self.root), STAR_PATH=svc.STARS, STAR_OWNER_PATH=str(owner),
                            CACHE_PATH=str(self.root / "codex_objects.json")), \
                patch.object(cc, "_scan_objects", return_value=[]), \
                patch.object(cc, "_read_all", return_value=({"a": 2}, 0, 0, 0, 0, 0)):
            cc.collect(None, scan=True, uid=0, reader=SimpleNamespace(klass=lambda _: 1))
        self.assertEqual(json.loads(owner.read_bytes()), {"uid": 0})
        self.assertEqual(svc.clear_codex_cache()["error"], "codex_owner_unknown")
        self.assertTrue((self.root / "star_map_101.json").exists())

    def test_unreadable_codex_history_is_never_replaced(self):
        self.seed_codex()
        with patch.dict(sys.modules, {"runtime_reader": SimpleNamespace(Reader=None)}):
            import codex_collector as cc
        history = self.root / "star_map_101.json"
        original = Path(svc.STARS).read_bytes()
        with patch.multiple(cc, STATE=str(self.root), STAR_PATH=svc.STARS,
                            STAR_OWNER_PATH=str(self.root / "star_map_owner.json"),
                            CACHE_PATH=str(self.root / "codex_objects.json")), \
                patch.object(cc, "_scan_objects", return_value=[]), \
                patch.object(cc, "_read_all", return_value=({"a": 1}, 0, 0, 0, 0, 0)):
            def collect():
                return cc.collect(None, scan=True, uid=101, reader=SimpleNamespace(klass=lambda _: 1))

            for bad in (b"{", b"[]", b'{"a":null}', b'{"a":true}', b'{"a":1.7}',
                        b'{"a":-1}', b'{"a":4}', b'{"a":"4"}', b'{"a":"1.0"}'):
                history.write_bytes(bad)
                with self.assertRaises(OSError):
                    collect()
                self.assertEqual(history.read_bytes(), bad)
                self.assertEqual(Path(svc.STARS).read_bytes(), original)
            history.write_bytes(original)
            read = open

            def locked(path, *args, **kwargs):
                if Path(path) == history:
                    raise PermissionError(13, "PRIVATE", str(history))
                return read(path, *args, **kwargs)

            with patch("builtins.open", locked), self.assertRaises(PermissionError):
                collect()
            self.assertEqual(history.read_bytes(), original)
            self.assertEqual(Path(svc.STARS).read_bytes(), original)
            self.assertEqual(collect(), {"a": 2})
            history.write_bytes(b'{"a":"3","b":"0"}')
            self.assertEqual(collect(), {"a": 3, "b": 0})

    def test_last_good_frame_and_terrain_survive_failed_audit(self):
        Path(svc.LIVE).write_text('{"frame":"orphan"}')
        self.assertEqual(self.request("/api/live")[0], 404)
        self.assertEqual(self.request("/api/terrain")[0], 404)
        status, data = self.request("/api/snapshot/capture", {})
        self.assertEqual(status, 200, data)
        self.assertNotIn("_map_terrain", data["state"])
        Path(svc.TERRAIN).write_text('{"terrain_id":"B"}')
        self.worker.return_value = frame("B")
        self.audit.side_effect = RuntimeError("PRIVATE")
        status, data = self.request("/api/snapshot/capture", {})
        self.assertEqual((status, data["error_category"]), (500, "audit"))
        self.assertEqual(self.request("/api/live")[1]["frame"], "A")
        self.assertEqual(self.request("/api/terrain")[1]["terrain_id"], "A")
        self.assertEqual(self.request("/api/terrain")[1]["map_id"], "A|test")
        self.assertNotIn("PRIVATE", str(data))

    def test_resource_error_pauses_and_interval_edit_does_not_restart(self):
        svc.set_auto(True, 30, immediate=False)
        err = svc.WorkerCaptureError("PssCaptureSnapshot PRIVATE", mode="map", code=1455)
        err.before = MEMORY
        self.worker.side_effect = err
        status, data = self.request("/api/snapshot/capture", {}, **{"X-PetitPlanet-Trigger": "hotkey"})
        self.assertEqual((status, data["error_category"]), (500, "commit_limit"))
        self.assertIn("持续抓取已暂停", data["error_summary"])
        self.assertEqual(svc.status()["last_error_trigger"], "hotkey")
        self.assertFalse(self.request("/api/auto", {"interval": 25})[1]["on"])
        self.assertEqual(json.loads(Path(svc.PREFERENCES).read_text()), {"interval": 25})
        self.assertEqual(svc._load_interval(), 25)
        self.assertEqual(self.worker.call_count, 1)
        self.worker.side_effect = None
        self.assertTrue(svc.capture_now()["ok"])
        self.assertEqual(svc.status()["last_error_id"], 0)
        self.assertFalse(svc.auto_status()["on"])

    def test_timer_edit_cancels_old_generation(self):
        svc.set_auto(True, 20, immediate=False)
        old = svc._auto_stop
        for seconds in (5, 10, 15, 20, 25, 30, 45, 60, 90, 120):
            status, info = self.request("/api/auto", {"interval": seconds})
            self.assertEqual((status, info["on"], info["interval"]), (200, True, seconds))
            self.assertGreater(info["remaining"], 0)
        self.assertTrue(old.is_set())
        self.assertEqual(svc.capture_now(session=old)["error"], "cancelled")
        self.worker.assert_not_called()

    def test_invalid_interval_or_timer_failure(self):
        for value in (True, "NaN", "inf", None, {}):
            self.assertEqual(self.request("/api/auto", {"interval": value})[0], 400)
        with patch.object(threading.Thread, "start", side_effect=RuntimeError()):
            self.assertFalse(svc.set_auto(True)["ok"])
        self.assertFalse(svc.auto_status()["on"])
        self.worker.assert_not_called()

    def test_no_double_capture(self):
        entered, release = threading.Event(), threading.Event()
        def block(*args, **kwargs):
            entered.set()
            release.wait(3)
            return frame()
        self.worker.side_effect = block
        thread = threading.Thread(target=svc.capture_now)
        thread.start()
        try:
            self.assertTrue(entered.wait(2))
            self.assertEqual(self.request("/api/snapshot/capture", {})[0], 409)
            self.assertEqual(svc.codex_capture_now()["error"], "capture_in_progress")
            self.assertTrue(svc.auto_status()["capturing"])
            self.assertEqual(self.worker.call_count, 1)
        finally:
            release.set()
            thread.join(3)
        self.assertFalse(svc.auto_status()["capturing"])

    def test_stopping_cannot_republish_frame(self):
        def stop(*args, **kwargs):
            svc._stopping = True
            return frame()
        self.worker.side_effect = stop
        self.assertEqual(svc.capture_now()["error"], "service_stopping")
        self.assertFalse(Path(svc.LIVE).exists())
        self.assertFalse(svc.set_auto(True)["ok"])

    def _wildlife_frame(self):
        from test_wildlife_history import frame as visit_frame, add
        state, candidate, terrain = visit_frame()
        add(state, 9876)
        state["_map_terrain"] = candidate
        self.worker.return_value = state
        Path(svc.TERRAIN).write_text(json.dumps(terrain))

    def test_wildlife_api_tracks_only_published_frames_and_rejects_stale_edits(self):
        self.assertEqual(self.request("/api/wildlife")[1]["status"], "empty")
        self._wildlife_frame()
        self.assertEqual(self.request("/api/snapshot/capture", {})[0], 200)
        url = "/api/wildlife"
        code, data = self.request(url)
        self.assertEqual((code, data["counts"][0]["n"], data["counts"][0]["fresh"]), (200, 1, 0))
        self.assertNotIn("not-for-storage", str(data))
        self.assertNotIn("signature", str(data))
        self.assertEqual(self.request(url + "?span=notvalid")[0], 400)
        self.assertEqual(self.request(url + "?island=55555")[0], 409)
        self.assertNotIn("_map_terrain", self.request("/api/live")[1])
        payload = dict(action="rename", name="我的岛", revision=data["revision"], island=data["island"])
        headers = {"X-PetitPlanet-Server-Pid": str(data["server_pid"])}
        self.assertEqual(self.request(url, payload)[0], 409)
        self.assertEqual(self.request(url, payload, **headers, Origin="https://other.invalid")[0], 403)
        self.assertEqual(self.request(url, payload, **headers)[0], 200)
        self.assertEqual(self.request(url, payload, **headers)[0], 409)
        self._wildlife_frame()
        self.audit.side_effect = RuntimeError("failed audit")
        self.assertFalse(svc.capture_now()["ok"])
        self.assertEqual(self.request(url)[1]["visits"][0]["samples"], 1)
        svc.clear_all_caches()
        self.assertEqual(self.request(url)[1]["status"], "empty")
        self.assertTrue((self.root / "wildlife.sqlite3").exists())
        self.audit.side_effect = lambda st: (st, {})
        self._wildlife_frame()
        self.assertTrue(svc.capture_now(trigger="auto")["ok"])
        report = self.request(url)[1]
        self.assertEqual(len(report["visits"]), 2)
        self.assertEqual(report["islands"][0]["name"], "我的岛")
        self.assertEqual(report["counts"][0]["n"], 1)

    def test_wildlife_timer_hotkey_and_button_share_one_counter(self):
        from test_wildlife_history import add
        self._wildlife_frame()
        self.assertEqual(self.request("/api/snapshot/capture", {})[0], 200)
        self._wildlife_frame()
        add(self.worker.return_value, 9877)
        with patch.object(svc, "_wait_for_interval", return_value=True):
            self.assertTrue(svc.set_auto(True, 30)["ok"])
            svc._auto_thread.join(3)
            self.assertFalse(svc._auto_thread.is_alive())
            svc.set_auto(False)
        self._wildlife_frame()
        add(self.worker.return_value, 9877)
        code, _ = self.request("/api/snapshot/capture", {}, **{"X-PetitPlanet-Trigger":"hotkey"})
        self.assertEqual(code, 200)
        self.assertEqual([c.kwargs["trigger"] for c in self.worker.call_args_list],
                         ["manual", "auto", "hotkey"])
        report = self.request("/api/wildlife")[1]
        self.assertEqual(len(report["visits"]), 1)
        self.assertEqual(report["visits"][0]["samples"], 3)
        self.assertEqual(sum(r["n"] for r in report["counts"]), 2)
        self.assertEqual(sum(r["n"] for r in report["counts"] if r["fresh"]), 1)

    def test_wildlife_auto_region_follows_audited_profile(self):
        for profile in ("domestic", "international", "domestic"):
            self._wildlife_frame()
            self.worker.return_value["_map_terrain"]["profile"] = "auto"
            schema = {"type_count_decoded": 1}
            if profile == "international":
                schema["profile"] = profile
            self.audit.side_effect = lambda st: (st, {"schema": schema})
            self.assertTrue(svc.capture_now()["ok"])
            report = self.request("/api/wildlife")[1]
            self.assertEqual(len(report["islands"]), 1)
            self.assertEqual(report["island"], 1 if profile == "domestic" else 2)
        self.assertEqual(len(report["visits"]), 2)

    def test_slow_history_read_does_not_block_or_leak_across_switch(self):
        import wildlife_history
        self._wildlife_frame()
        self.assertTrue(svc.capture_now()["ok"])
        started, resume = threading.Event(), threading.Event()
        original = wildlife_history.History.report
        def delayed(history, *args):
            result = original(history, *args)
            started.set()
            resume.wait(3)
            return result
        responses = []
        with patch.object(wildlife_history.History, "report", delayed):
            reader = threading.Thread(target=lambda: responses.append(self.request("/api/wildlife")))
            reader.start()
            try:
                self.assertTrue(started.wait(2))
                self._wildlife_frame()
                self.worker.return_value["player"].update(uid=99912345, player_uid=99912345)
                self.assertTrue(svc.capture_now()["ok"])
            finally:
                resume.set()
                reader.join(4)
        self.assertEqual(responses[0][0], 409)
        self.assertNotIn("counts", responses[0][1])

    def test_history_io_failure_does_not_fail_the_map_or_write_private_errors(self):
        self._wildlife_frame()
        with patch("wildlife_history.History.record", side_effect=OSError("PRIVATE")):
            result = svc.capture_now(trigger="hotkey")
        self.assertTrue(result["ok"])
        self.assertEqual(self.request("/api/live")[0], 200)
        report = self.request("/api/wildlife")[1]
        self.assertEqual(report["status"], "unavailable")
        self.assertNotIn("PRIVATE", str(report))

    def test_codex_progress_retained_until_explicit_clear(self):
        Path(svc.STARS).write_text('{"test":1}')
        svc.set_auto(False, 30)
        svc.clear_all_caches()
        self.assertEqual(self.request("/api/stars")[1], {"test": 1})
        self.assertEqual(svc._load_interval(), 30)
        self.assertTrue(svc.clear_codex_cache()["ok"])
        self.assertEqual(self.request("/api/stars"), (200, {}))

    def test_broken_shutdown_reply_still_exits_once(self):
        handler = object.__new__(svc.Handler)
        handler.server = self.server
        handler.path = "/api/shutdown"
        handler.headers = {"Host": "localhost", "X-PetitPlanet-Action": "1", "X-PetitPlanet-Stop": "1"}
        with patch.object(threading, "Timer") as timer, patch.object(
                handler, "_json", side_effect=BrokenPipeError()):
            handler.do_POST()
            handler.do_POST()
            timer.return_value.start.assert_called_once()
        self.assertTrue(svc._stopping)


if __name__ == "__main__":
    unittest.main()
