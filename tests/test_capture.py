"""Isolated service tests. No game, worker or real map files are opened."""
import contextlib
import http.client
import json
import os
from pathlib import Path
import tempfile
import threading
import unittest
from unittest.mock import patch

import capture_diagnostics as diag
from capture_feedback import EDITION, describe
import snapshot_server as svc

GIB = 2**30
MEMORY = {"system": {"performance": {
    "physical_avail": 13 * GIB, "commit_total": 31 * GIB, "commit_limit": 32 * GIB},
    "system_disk": {"path": "PRIVATE", "free": 12 * GIB}}, "game": {"uid": "PRIVATE"}}


class FeedbackTest(unittest.TestCase):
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
