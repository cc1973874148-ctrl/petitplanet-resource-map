"""Local map UI with external PSS snapshot capture (no injection)."""
import copy
import json
import os
import math
import ctypes
import shutil
import stat
import subprocess
import sys
import tempfile
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import glob
import field_audit
import capture_diagnostics as diag
from capture_feedback import EDITION, describe

HERE = os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(HERE, "state")
LIVE = os.path.join(STATE, "live-latest.json")
TERRAIN = os.path.join(STATE, "terrain.json")
TERRAIN_IDENTITY = os.path.join(STATE, "terrain_identity.json")
STARS = os.path.join(STATE, "star_map.json")
THEME = os.path.join(STATE, "theme.json")
QUALITY = os.path.join(STATE, "quality_by_name.json")
QUALITY_CONFIG = os.path.join(STATE, "quality_by_config.json")
PAGE = os.path.join(HERE, "snapshot_view.html")
CONFIG = os.path.join(STATE, "config.json")

PREFERENCES = os.path.join(STATE, "capture-preferences.json")


def _load_interval():
    try:
        with open(PREFERENCES, encoding="utf-8-sig") as f:
            value = float(json.load(f)["interval"])
        if 5 <= value <= 3600:
            return value
    except (OSError, ValueError, TypeError, KeyError, OverflowError):
        pass
    return 10.0


def _save_interval(interval):
    # A preference is not consent to start another capture after a restart.
    try:
        tmp = PREFERENCES + ".tmp"
        with open(tmp, "w", encoding="utf8") as f:
            json.dump({"interval": interval}, f)
        os.replace(tmp, PREFERENCES)
    except OSError:
        print("[auto] interval applies to this session only", flush=True)


_busy = False
_capture_started = 0.0
_stopping = False
# All timer transitions and capture reservations share this short-lived lock.
# A worker never holds the lock while it is running or waiting for a timer.
_lock = threading.RLock()
_last_ok = 0.0
_published_terrain = None
_history_lock = threading.Lock()
_history = None
_last_failure = {}
_error_id = 0
_codex_busy = False
_auto_on = False
_auto_interval = _load_interval()
_auto_stop = None
_auto_thread = None
_capture_requests = 0
_capture_requests_by_trigger = {}
_auto_captures = 0
_capture_proc = None
_capture_proc_lock = threading.Lock()


class _JobBasicLimitInfo(ctypes.Structure):
    _fields_ = [
        ("PerProcessUserTimeLimit", ctypes.c_int64),
        ("PerJobUserTimeLimit", ctypes.c_int64),
        ("LimitFlags", ctypes.c_uint32),
        ("MinimumWorkingSetSize", ctypes.c_size_t),
        ("MaximumWorkingSetSize", ctypes.c_size_t),
        ("ActiveProcessLimit", ctypes.c_uint32),
        ("Affinity", ctypes.c_size_t),
        ("PriorityClass", ctypes.c_uint32),
        ("SchedulingClass", ctypes.c_uint32),
    ]


class _JobIoCounters(ctypes.Structure):
    _fields_ = [
        ("ReadOperationCount", ctypes.c_uint64),
        ("WriteOperationCount", ctypes.c_uint64),
        ("OtherOperationCount", ctypes.c_uint64),
        ("ReadTransferCount", ctypes.c_uint64),
        ("WriteTransferCount", ctypes.c_uint64),
        ("OtherTransferCount", ctypes.c_uint64),
    ]


class _JobExtendedLimitInfo(ctypes.Structure):
    _fields_ = [
        ("BasicLimitInformation", _JobBasicLimitInfo),
        ("IoInfo", _JobIoCounters),
        ("ProcessMemoryLimit", ctypes.c_size_t),
        ("JobMemoryLimit", ctypes.c_size_t),
        ("PeakProcessMemoryUsed", ctypes.c_size_t),
        ("PeakJobMemoryUsed", ctypes.c_size_t),
    ]


def _create_capture_job():
    """Kill-on-job-close job for one-shot capture workers.

    This is the final safety net for a hard-killed server: when its job handle
    closes, Windows terminates any capture worker still alive in the job.
    """
    if os.name != "nt":
        return None, None
    try:
        k32 = ctypes.WinDLL("kernel32", use_last_error=True)
        k32.CreateJobObjectW.restype = ctypes.c_void_p
        k32.CreateJobObjectW.argtypes = [ctypes.c_void_p, ctypes.c_wchar_p]
        k32.SetInformationJobObject.argtypes = [ctypes.c_void_p, ctypes.c_int,
                                                ctypes.c_void_p, ctypes.c_uint32]
        k32.AssignProcessToJobObject.argtypes = [ctypes.c_void_p, ctypes.c_void_p]
        job = k32.CreateJobObjectW(None, None)
        if not job:
            return None, None
        info = _JobExtendedLimitInfo()
        info.BasicLimitInformation.LimitFlags = 0x00002000  # KILL_ON_JOB_CLOSE
        if not k32.SetInformationJobObject(job, 9, ctypes.byref(info), ctypes.sizeof(info)):
            return None, None
        return job, k32
    except Exception:
        return None, None


_CAPTURE_JOB, _CAPTURE_JOB_K32 = _create_capture_job()


def _assign_capture_job(proc):
    if proc is None or not _CAPTURE_JOB or _CAPTURE_JOB_K32 is None:
        return False
    try:
        return bool(_CAPTURE_JOB_K32.AssignProcessToJobObject(
            ctypes.c_void_p(_CAPTURE_JOB), ctypes.c_void_p(int(proc._handle))))
    except Exception:
        return False


def clear_all_caches():
    """Called on every Stop Service. Keep the shipped name/quality tables and
    structural diagnostics (schema-audit.json, schema-types.json,
    capture-analysis.json), remove account/map capture caches, and restore
    terrain.json to its names-only baseline."""
    global _last_ok, _last_failure, _published_terrain, _history
    with _history_lock:
        _history = None
    terrain_base = {}
    try:
        with open(TERRAIN, encoding="utf-8-sig") as f:
            old = json.load(f)
        if isinstance(old, dict):
            terrain_base = {k: old[k] for k in
                            ("names", "names_by_config",
                             "official_names_by_config",
                             "official_names_by_stem") if k in old}
    except Exception:
        pass

    for name in ("live-latest.json", "live-timeline.jsonl",
                 "discovery.json", "pointers.json", "entity-pointers.json",
                 "codex_objects.json", "terrain_identity.json", "terrain_hash.json", "static_entities.json",
                 "config.json", "terrain_bg.png"):
        try:
            os.remove(os.path.join(STATE, name))
        except OSError:
            pass
    for name in ("terrain-live", "terrain_live"):
        try:
            shutil.rmtree(os.path.join(STATE, name))
        except OSError:
            pass

    try:
        os.makedirs(STATE, exist_ok=True)
        with open(TERRAIN, "w", encoding="utf8") as f:
            json.dump(terrain_base, f, ensure_ascii=False)
        # Long-term Codex progress is intentionally preserved across
        # Stop Service and app exit. Use the explicit Codex cache-clear action
        # to remove star_map.json.
        if not os.path.exists(STARS):
            with open(STARS, "w", encoding="utf8") as f:
                json.dump({}, f)
    except Exception:
        pass
    with _lock:
        _last_ok = 0.0
        _last_failure = {}
        _published_terrain = None


def read_theme():
    try:
        with open(THEME, encoding="utf-8-sig") as f:
            theme = str(json.load(f).get("theme") or "")
        return theme if theme in ("light", "dark") else None
    except Exception:
        return None


def write_theme(theme):
    theme = "dark" if theme == "dark" else "light" if theme == "light" else None
    if theme is None:
        return False
    tmp = THEME + ".tmp"
    with open(tmp, "w", encoding="utf8") as f:
        json.dump({"theme": theme}, f, separators=(",", ":"))
    os.replace(tmp, THEME)
    return True


def get_player_uid():
    try:
        uid = int(os.environ.get("PP_PLAYER_UID") or 0)
        if uid > 0:
            return uid
    except ValueError:
        pass
    try:
        with open(CONFIG, encoding="utf-8-sig") as f:
            return int(json.load(f).get("player_uid") or 0)
    except Exception:
        return 0


class WorkerCaptureError(RuntimeError):
    """Structured failure from one short-lived capture worker."""

    def __init__(self, message, *, mode, code=None, category="other", legacy_kind="other",
                 phase=None, worker_traceback="", stdout="", stderr="", returncode=None,
                 timeout=False, worker_resources=None):
        super().__init__(message)
        self.mode = mode
        self.code = code
        self.category = category
        self.legacy_kind = legacy_kind
        self.phase = phase
        self.worker_traceback = worker_traceback
        self.stdout = stdout
        self.stderr = stderr
        self.returncode = returncode
        self.timeout = timeout
        self.worker_resources = worker_resources or {}
        self.before = {}

    def worker_info(self):
        return {
            "mode": self.mode,
            "code": self.code,
            "category": self.category,
            "phase": self.phase,
            "traceback": self.worker_traceback,
            "stdout": self.stdout,
            "stderr": self.stderr,
            "returncode": self.returncode,
            "timeout": self.timeout,
            "resources": self.worker_resources,
        }


def _tail_text(value, limit=8192):
    if isinstance(value, bytes):
        value = value.decode("utf-8", "replace")
    text = str(value or "")
    return text[-limit:] if len(text) > limit else text


def _memory_context():
    try:
        # The support summary needs only system and local worker counters.
        # Do not enumerate games or start a second tasklist for diagnostics.
        return diag.memory_snapshot(include_game=False, include_processes=False)
    except Exception as exc:
        return {"error": f"{type(exc).__name__}: {exc}"}


def _error_info(exc):
    if isinstance(exc, WorkerCaptureError):
        return {"code": exc.code, "category": exc.category or "other",
                "legacy_kind": exc.legacy_kind or "other"}
    return diag.classify_error(exc, fallback_code=getattr(exc, "code", None))


def _cleanup_stale_state_files():
    """Remove temp/partial files left by an interrupted capture or service."""
    try:
        for pattern in (".capture-*", "*.tmp", "*.trim"):
            for path in glob.glob(os.path.join(STATE, pattern)):
                try:
                    if os.path.isfile(path):
                        os.remove(path)
                except OSError:
                    pass
    except Exception:
        pass


def _kill_active_capture_worker():
    with _capture_proc_lock:
        proc = _capture_proc
    if proc is None:
        return
    try:
        if proc.poll() is None:
            proc.kill()
    except Exception:
        pass


def _worker_environment():
    # The portable NumPy runtime otherwise starts a BLAS pool for every short
    # job. Only change our own child environment, never Windows or the game.
    env = os.environ.copy()
    for key in ("OPENBLAS_NUM_THREADS", "OMP_NUM_THREADS", "MKL_NUM_THREADS"):
        env[key] = "1"
    return env


def _run_capture_worker(mode, refresh_terrain=False, timeout=900, trigger="manual"):
    """Run one PSS capture in a short-lived child process.

    PSS VA-clone snapshots consume commit equal to the cloned target. Windows
    and some PSS builds have been observed to retain that commit after
    PssFreeSnapshot; a long-running server then reaches 1450/1455 after a
    handful of captures. Exiting the child is the only cleanup the OS
    guarantees, so the HTTP server deliberately owns no VA-clone snapshot.
    """
    global _capture_proc
    try:
        fd, output = tempfile.mkstemp(prefix=f".capture-{mode}-", suffix=".json", dir=STATE)
        os.close(fd)
    except OSError as exc:
        exc.capture_stage = "save"
        raise
    # Let the bundled interpreter cache imported bytecode locally. Every
    # capture starts a fresh process, so recompiling modules adds up quickly.
    args = [sys.executable, "-E", "-s", "-X", "utf8", os.path.join(HERE, "capture_worker.py"),
            mode, "--output", output]
    if refresh_terrain:
        args.append("--refresh-terrain")
    started = time.monotonic()
    started_iso = time.strftime("%Y-%m-%dT%H:%M:%S%z")
    before = _memory_context()
    event = {
        "event": "capture_worker", "mode": mode, "trigger": trigger,
        "refresh_terrain": bool(refresh_terrain), "started": started_iso,
        "before": before,
    }
    failure = None
    data = None
    stdout = stderr = ""
    proc = None
    try:
        try:
            proc = subprocess.Popen(
                args, cwd=HERE, env=_worker_environment(),
                stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                text=True, encoding="utf-8", errors="replace",
                creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0))
            event["job_assigned"] = _assign_capture_job(proc)
            with _capture_proc_lock:
                _capture_proc = proc
            try:
                out, errout = proc.communicate(timeout=timeout)
            except subprocess.TimeoutExpired as exc:
                try:
                    proc.kill()
                except Exception:
                    pass
                try:
                    out, errout = proc.communicate(timeout=10)
                except Exception:
                    out, errout = "", ""
                stdout = _tail_text(out or "")
                stderr = _tail_text(errout or "")
                info = diag.classify_error(exc)
                failure = WorkerCaptureError(
                    f"capture worker timed out after {timeout}s", mode=mode,
                    code=info.get("code"), category="timeout", legacy_kind="other",
                    stdout=stdout, stderr=stderr, timeout=True)
                raise failure
            stdout = _tail_text(out or "")
            stderr = _tail_text(errout or "")
            returncode = proc.returncode
            try:
                with open(output, encoding="utf8") as f:
                    data = json.load(f)
            except (OSError, ValueError) as exc:
                if returncode == 0:
                    raise WorkerCaptureError("worker result unreadable", mode=mode,
                                             phase="files", **diag.classify_error(exc)) from exc
                marker = "[worker-file-error] "
                last = stdout.rstrip().rpartition("\n")[2]
                if last.startswith(marker):
                    try:
                        data = json.loads(last[len(marker):])
                    except ValueError:
                        pass
            if isinstance(data, dict) and data.get("__worker_error__"):
                info = diag.classify_error(
                    RuntimeError(str(data.get("__worker_error__"))),
                    fallback_code=data.get("__worker_code__"))
                failure = WorkerCaptureError(
                    f"{data.get('__worker_error__')}", mode=mode,
                    code=data.get("__worker_code__") or info.get("code"),
                    category=data.get("__worker_category__") or info.get("category", "other"),
                    legacy_kind=info.get("legacy_kind", "other"),
                    phase=data.get("__worker_phase__"),
                    worker_traceback=str(data.get("__worker_traceback__") or ""),
                    stdout=stdout, stderr=stderr, returncode=returncode,
                    worker_resources=data.get("__worker_resources__") or {})
                raise failure
            if returncode != 0 or data is None:
                tail = (stderr + "\n" + stdout).strip()
                info = diag.classify_error(RuntimeError(tail))
                failure = WorkerCaptureError(
                    "capture worker failed: " + (tail[-2000:] or f"exit {returncode}"),
                    mode=mode, code=info["code"], category=info["category"],
                    legacy_kind=info["legacy_kind"], stdout=stdout, stderr=stderr, returncode=returncode)
                raise failure
            event["ok"] = True
            # Surface the PSS clone reaper line in launcher.log as well as the
            # detailed capture-resources.jsonl event (success stdout is normally
            # not echoed to the long-running server).
            for line in stdout.splitlines():
                if line.startswith("[pss]"):
                    print(line, flush=True)
            return data
        except Exception as exc:
            if failure is None:
                if isinstance(exc, WorkerCaptureError):
                    failure = exc
                else:
                    info = diag.classify_error(exc)
                    failure = WorkerCaptureError(
                        f"{type(exc).__name__}: {exc}", mode=mode,
                        phase="launch" if proc is None else None,
                        code=info.get("code"), category=info.get("category", "other"),
                        legacy_kind=info.get("legacy_kind", "other"),
                        stdout=stdout, stderr=stderr)
            raise failure
    finally:
        with _capture_proc_lock:
            if _capture_proc is proc:
                _capture_proc = None
        if proc is not None:
            try:
                if proc.poll() is None:
                    proc.kill()
            except Exception:
                pass
            try:
                proc.stdout.close()
                proc.stderr.close()
            except Exception:
                pass
        event["duration_ms"] = int((time.monotonic() - started) * 1000)
        event["after"] = _memory_context()
        if failure is None:
            event.update(ok=bool(event.get("ok")), stdout=stdout, stderr=stderr)
        else:
            failure.before = before
            event.update(
                ok=False, code=failure.code, category=failure.category,
                error_kind=failure.legacy_kind, error=str(failure),
                worker=failure.worker_info(), stdout=stdout, stderr=stderr)
            _record_capture_failure(
                "worker:" + mode, str(failure), failure.legacy_kind,
                code=failure.code, category=failure.category,
                extra={"mode": mode, "trigger": trigger, "worker": failure.worker_info(),
                       "before": before, "after": event.get("after")})
        diag.append_jsonl(os.path.join(STATE, "capture-resources.jsonl"), event)
        for path in (output, output + ".tmp"):
            try:
                os.remove(path)
            except OSError:
                pass


def _publish_failure(issue, trigger):
    """Expose one sanitized event to the requester, the map and the launcher."""
    global _last_failure, _error_id
    with _lock:
        # Don't claim an already stopped timer was paused by this failure.
        if issue["pause_auto"] and _auto_on:
            set_auto(False)
            issue["error_summary"] += "\n持续抓取已暂停。"
        _error_id += 1
        _last_failure = {**issue, "error_id": _error_id, "trigger": trigger}
        return {"ok": False, **_last_failure}


def codex_capture_now():
    """Refresh only the player's Codex data from a PSS snapshot.

    Never publish map data. A resource failure can pause the shared timer.
    """
    global _codex_busy, _last_failure
    with _lock:
        if _stopping:
            return {"ok": False, "error": "service_stopping"}
        if _busy or _codex_busy:
            return {"ok": False, "error": "capture_in_progress"}
        _codex_busy = True
    try:
        print("[codex] begin", flush=True)
        stars = _run_capture_worker("codex", trigger="codex")
        print(f"[codex] ok configs={len(stars)}", flush=True)
        with _lock:
            if _last_failure.get("trigger") == "codex":
                _last_failure = {}
        return {"ok": True, "configs": len(stars), "unlocked": sum(1 for v in stars.values() if v > 0)}
    except Exception as exc:
        info = _error_info(exc)
        if not isinstance(exc, WorkerCaptureError):
            _record_capture_failure("codex", f"{type(exc).__name__}: {exc}",
                                    info.get("legacy_kind", "other"), info.get("code"),
                                    info.get("category"))
        issue = describe(exc, info, stage="codex", trigger="codex",
                         before=getattr(exc, "before", None),
                         failure=getattr(exc, "worker_resources", None))
        return _publish_failure(issue, "codex")
    finally:
        with _lock:
            _codex_busy = False


def _codex_cache_paths():
    """Select only the displayed account. Reject stale or ambiguous history."""
    owner = os.path.join(STATE, "star_map_owner.json")
    paths = [os.path.join(STATE, "codex_objects.json"), owner]
    names = os.listdir(STATE)
    if not any(n.startswith("star_map_") and n.endswith(".json") and
               n[len("star_map_"):-5].isdigit() for n in names):
        return paths
    try:
        with open(owner, encoding="utf-8-sig") as f:
            record = json.load(f)
        uid = record.get("uid") if isinstance(record, dict) else None
        if type(uid) is not int or uid <= 0 or get_player_uid() not in (0, uid):
            return None
        history = os.path.join(STATE, f"star_map_{uid}.json")
        with open(history, encoding="utf-8-sig") as f, open(STARS, encoding="utf-8-sig") as view:
            entries = json.load(f)
            if not isinstance(entries, dict) or entries != json.load(view):
                return None
    except (FileNotFoundError, ValueError):
        return None
    return paths + [history]


def _clear_codex_files(paths):
    # Windows can rename read-only files but refuses to delete them. Reject
    # the whole request before moving even one file in that case.
    existing = []
    for path in [*paths, STARS]:
        try:
            metadata = os.lstat(path)
        except FileNotFoundError:
            continue
        if (not stat.S_ISREG(metadata.st_mode) or not os.access(path, os.W_OK) or
                (os.name == "nt" and metadata.st_file_attributes & stat.FILE_ATTRIBUTE_REPARSE_POINT)):
            raise OSError("invalid or read-only cache file")
        if path != STARS:
            existing.append(path)
    # Check write access before touching existing data. Keep originals on
    # the same volume until publication succeeds, and never delete a backup
    # that failed to move back.
    staging = tempfile.mkdtemp(prefix=".codex-clear-", dir=STATE)
    fresh = os.path.join(staging, "empty.json")
    parked = []
    try:
        with open(fresh, "x", encoding="utf8") as f:
            f.write("{}")
        for original in existing:
            backup = os.path.join(staging, os.path.basename(original))
            os.rename(original, backup)
            parked.append((original, backup))
        os.replace(fresh, STARS)
    except OSError:
        for original, backup in reversed(parked):
            try:
                if not os.path.lexists(original):
                    os.rename(backup, original)
            except OSError:
                pass
        raise
    else:
        for _, backup in parked:
            os.remove(backup)
    finally:
        try:
            os.remove(fresh)
        except OSError:
            pass
        try:
            os.rmdir(staging)  # only if empty
        except OSError:
            pass


def _codex_view_version():
    """Match .NET UTC timestamps in 100 ns ticks since the Unix epoch."""
    try:
        return str(os.stat(STARS).st_mtime_ns // 100)
    except FileNotFoundError:
        return "missing"


def clear_codex_cache(expected_version=None):
    """Clear the current Codex view and its verified history on request."""
    with _lock:
        if _stopping:
            return {"ok": False, "error": "service_stopping"}
        if _busy or _codex_busy:
            return {"ok": False, "error": "capture_in_progress"}
        try:
            if expected_version is not None and expected_version != _codex_view_version():
                return {"ok": False, "error": "codex_view_changed"}
            paths = _codex_cache_paths()
            if paths is None:
                return {"ok": False, "error": "codex_owner_unknown"}
            _clear_codex_files(paths)
        except OSError:
            return {"ok": False, "error": "cache_clear_failed"}
    return {"ok": True, "cleared": True, "kind": "codex"}


def _capture_status():
    return {
        "ok": True, "edition": EDITION, "server_pid": os.getpid(),
        "capturing": _busy, "last_capture": _last_ok or None,
        "last_error": _last_failure.get("error"),
        "last_error_summary": _last_failure.get("error_summary"),
        "last_error_id": _last_failure.get("error_id", 0),
        "last_error_trigger": _last_failure.get("trigger"),
        "last_error_kind": _last_failure.get("error_kind"),
        "last_error_category": _last_failure.get("error_category"),
        "last_error_phase": _last_failure.get("error_phase"),
        "last_error_code": _last_failure.get("error_code"),
    }


def status():
    with _lock:
        return {**_capture_status(), "monitoring": bool(_last_ok and not _stopping),
                "uid_configured": bool(get_player_uid()),
                "auto_on": _auto_on, "auto_interval": _auto_interval,
                "capture_requests": _capture_requests,
                "capture_requests_by_trigger": dict(_capture_requests_by_trigger),
                "auto_captures": _auto_captures}


def auto_status():
    with _lock:
        now = time.monotonic()
        deadline, duration, phase = getattr(_auto_stop, "map_timer", (now, 0, "ready"))
        return {**_capture_status(), "on": _auto_on, "interval": _auto_interval,
                "phase": phase, "remaining": max(0, deadline - now),
                "duration": duration, "elapsed": max(0, now - _capture_started) if _busy else 0}


def _game_started_recently(seconds=30.0):
    """True while a freshly started game is still loading.

    If the launcher was started before the game, the auto loop can see the
    game process before its world/network is ready. Taking a PSS snapshot in
    that window can coincide with the client's initial state sync. Wait for a
    short grace period after the process creation time; when the game was
    already running before the service started this is false immediately.
    """
    try:
        from game_process import find_game_process
        ident = find_game_process()
        created = int(ident.get("create_time") or 0)
        if not created:
            return False
        now = int(time.time() * 10_000_000) + 11644473600 * 10_000_000
        return (now - created) < seconds * 10_000_000
    except Exception:
        return False


def _wait_for_interval(stop, delay, phase):
    stop.map_timer = (time.monotonic() + delay, delay, phase)
    return stop.wait(delay)


def _auto_loop(stop, initial_delay=0):
    # Changing the interval while running must not create another immediate
    # snapshot. A stopped generation cannot re-arm the new session.
    if initial_delay and _wait_for_interval(stop, initial_delay, "wait"):
        return
    failures = 0
    while not stop.is_set():
        try:
            if _game_started_recently(30.0):
                stop.map_timer = (0, 0, "startup")
                if stop.wait(1.0):
                    return
                continue
            result = capture_now(trigger="auto", session=stop)
            if stop.is_set():
                return
            if result.get("ok") or result.get("error") == "capture_in_progress":
                failures = 0
            else:
                failures = min(4, failures + 1)
        except Exception as exc:
            failures = min(4, failures + 1)
            print("[auto] capture error", type(exc).__name__, flush=True)
        delay = _auto_interval
        if failures:
            delay = max(delay, min(300.0, delay * (2 ** failures)))
        if _wait_for_interval(stop, delay, "retry" if failures else "wait"):
            return


def set_auto(on, interval=None, immediate=True):
    """Configure one timer shared by the map and launcher hotkey."""
    global _auto_on, _auto_interval, _auto_stop, _auto_thread
    with _lock:
        if on and _stopping:
            return {"ok": False, "error": "service_stopping"}
        previous = _auto_interval
        if interval is not None:
            try:
                seconds = float(interval)
                if isinstance(interval, bool) or not math.isfinite(seconds):
                    raise ValueError()
            except (TypeError, ValueError, OverflowError):
                return {"ok": False, "error": "invalid_interval"}
            _auto_interval = max(5.0, min(3600.0, seconds))
            if _auto_interval != previous:
                _save_interval(_auto_interval)
        if _auto_on == bool(on) and previous == _auto_interval:
            return auto_status()
        defer = _auto_on or _busy or _codex_busy or not immediate
        if _auto_stop is not None:
            _auto_stop.set()
        _auto_stop = None
        _auto_thread = None
        _auto_on = bool(on)
        if _auto_on:
            stop = threading.Event()
            _auto_stop = stop
            delay = _auto_interval if defer else 0
            if delay:
                stop.map_timer = (time.monotonic() + delay, delay, "wait")
            try:
                _auto_thread = threading.Thread(target=_auto_loop, args=(stop, delay), daemon=True)
                _auto_thread.start()
            except (RuntimeError, MemoryError, OSError):
                stop.set()
                _auto_thread = _auto_stop = None
                _auto_on = False
                return {"ok": False, "error": "timer_unavailable"}
        return auto_status()


def _capture_failure_context():
    """Best-effort system/process counters for 1450/1455 diagnosis."""
    out = _memory_context()
    # Keep the old top-level keys for compatibility with older diagnostics.
    system = out.get("system") or {}
    for key in ("physical_total", "physical_avail", "commit_limit", "commit_avail",
                "memory_load_percent"):
        if key in system:
            out[key] = system[key]
    return out


def _record_capture_failure(stage, error, kind, code=None, category=None, extra=None):
    try:
        rec = {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "stage": stage,
            "error_kind": kind,
            "error_category": category,
            "error_code": code,
            "error": error,
        }
        rec.update(_capture_failure_context())
        if extra:
            rec.update(extra)
        diag.append_jsonl(os.path.join(STATE, "capture-failures.jsonl"), rec)
    except Exception:
        pass


def _prepare_terrain(candidate):
    """Keep one verified, immutable view while the worker rebuilds disk files."""
    ident = candidate["identity"]
    map_id = "%s|%s" % (ident.get("core", ""), ident.get("player_guid", ""))
    fingerprint = candidate["hash"]
    prior = _published_terrain
    if prior and prior[0] == map_id and not candidate["ready"]:
        return prior
    if not candidate["ready"]:
        raise RuntimeError("snapshot produced no state: missing terrain")
    stat = os.stat(TERRAIN)
    key = (fingerprint, stat.st_mtime_ns, stat.st_size)
    if prior and prior[:2] == (map_id, key):
        return prior
    with open(TERRAIN, encoding="utf-8-sig") as f:
        data = json.load(f)
    if not isinstance(data, dict) or not data.get("terrain_id"):
        raise RuntimeError("snapshot produced no state: incomplete terrain")
    data["map_id"] = map_id
    return map_id, key, json.dumps(data, ensure_ascii=False, separators=(",", ":"),
                                   allow_nan=False).encode("utf8"), {
        k: data.get(k) for k in ("island_bounds", "grid_heights_b64")}


def _diary():
    global _history
    if _history is None or str(_history.folder) != STATE:
        from wildlife_history import History
        _history = History(STATE)
    return _history


def _record_wildlife(st, candidate, terrain):
    # A failure to open the optional history must never roll back the map,
    # trigger another capture or stop an existing continuous capture.
    try:
        _diary().record(st, candidate, terrain[3])
    except Exception as exc:
        if _history is not None:
            _history.pause("unavailable")
        print("[wildlife] skip", type(exc).__name__, flush=True)


def capture_now(refresh_terrain=False, trigger="manual", session=None):
    global _busy, _capture_started, _last_ok, _last_failure, _auto_captures
    global _published_terrain
    with _lock:
        if _stopping:
            return {"ok": False, "error": "service_stopping"}
        if session is not None and (session is not _auto_stop or session.is_set()):
            return {"ok": False, "error": "cancelled"}
        if _busy or _codex_busy:
            return {"ok": False, "error": "capture_in_progress"}
        if session is not None:
            _auto_captures += 1
        _capture_started = time.monotonic()
        _busy = True
    started = time.monotonic()
    try:
        stage = 'capture'
        print(f"[capture] begin refresh_terrain={bool(refresh_terrain)}", flush=True)
        # Each PSS snapshot lives in a one-shot capture_worker.py child.
        st = _run_capture_worker("map", refresh_terrain=refresh_terrain, trigger=trigger)
        candidate = st.pop("_map_terrain")
        # Runs after the PSS snapshot is released. Each capture validates every
        # entity; the first capture (or a changed global-metadata.dat) also
        # performs a full metadata/type audit and writes state/schema-audit.json.
        stage = 'audit'
        st, _analysis = field_audit.audit_capture(st)
        if candidate.get("profile") == "auto":
            # Use the audit of this game build, not the auto preference.
            schema = _analysis.get("schema")
            candidate["profile"] = (schema.get("profile", "domestic")
                                    if isinstance(schema, dict) and schema else None)
        terrain = _prepare_terrain(candidate)
        print(f"[capture] ok entities={(st.get('capture_analysis') or {}).get('entity_count')} "
              f"dropped={(st.get('capture_analysis') or {}).get('dropped')} "
              f"schema_ok={(st.get('capture_analysis') or {}).get('schema_ok')}", flush=True)
        stage = "save"
        live_tmp = LIVE + ".tmp"
        with open(live_tmp, "w", encoding="utf8") as f:
            json.dump(st, f, ensure_ascii=False, separators=(",", ":"), allow_nan=False)
        with _history_lock:
            with _lock:
                if _stopping:
                    os.remove(live_tmp)
                    return {"ok": False, "error": "service_stopping"}
                os.replace(live_tmp, LIVE)
                _published_terrain = terrain
                _last_ok = time.time()
                _last_failure = {}
            _record_wildlife(st, candidate, terrain)
        diag.append_jsonl(os.path.join(STATE, "capture-resources.jsonl"), {
            "time": time.strftime("%Y-%m-%dT%H:%M:%S%z"),
            "event": "capture_success", "mode": "map", "trigger": trigger,
            "duration_ms": int((time.monotonic() - started) * 1000),
            "ok": True,
            "entity_count": (st.get("capture_analysis") or {}).get("entity_count"),
            "schema_ok": (st.get("capture_analysis") or {}).get("schema_ok"),
            "after": _memory_context(),
        })
        # Return the complete captured state: the page applies it directly and
        # no longer polls /api/live for new frames.
        return {"ok": True, "state": st, "last_capture": _last_ok}
    except Exception as exc:
        info = _error_info(exc)
        issue = describe(exc, info, stage=stage, trigger=trigger,
                         before=getattr(exc, "before", None),
                         failure=getattr(exc, "worker_resources", None))
        if not isinstance(exc, WorkerCaptureError):
            _record_capture_failure(stage, str(exc), issue["error_kind"],
                                    code=issue["error_code"], category=issue["error_category"],
                                    extra={"mode": "map", "trigger": trigger})
        return _publish_failure(issue, trigger)
    finally:
        with _lock:
            _busy = False


class QuietHTTPServer(ThreadingHTTPServer):
    def handle_error(self, request, client_address):
        # Browsers routinely close/refresh a tab while images/JSON are still
        # loading. That is a normal ConnectionResetError, not an app fault.
        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


class Handler(BaseHTTPRequestHandler):
    def _send(self, code, body, mime):
        try:
            self.send_response(code)
            self.send_header("Content-Type", mime)
            self.send_header("Content-Length", str(len(body)))
            self.send_header("Cache-Control", "no-store")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("Referrer-Policy", "no-referrer")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("Content-Security-Policy", "frame-ancestors 'none'")
            self.end_headers()
            self.wfile.write(body)
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
            raise

    def _json(self, code, obj):
        self._send(code, field_audit.dumps_json(obj).encode("utf8"),
                  "application/json; charset=utf-8")

    def _file(self, fp, mime):
        try:
            with open(fp, "rb") as f:
                body = f.read()
        except OSError:
            self._json(404, {"ok": False, "error": "not_found"})
            return
        try:
            self._send(200, body, mime)
        except (ConnectionError, BrokenPipeError):
            return

    def _terrain(self):
        # The disk files are a working cache. Until the matching live frame
        # passes audit, every tab must get the previous map.
        with _lock:
            current = _published_terrain if not _stopping else None
        if current:
            self._send(200, current[2], "application/json; charset=utf-8")
        else:
            self._json(404, {"ok": False, "error": "not_found"})

    def _live(self):
        with _lock:
            try:
                if not _last_ok or _stopping:
                    raise FileNotFoundError()
                with open(LIVE, "rb") as f:
                    data = f.read()
            except OSError:
                data = None
        if data is None:
            self._json(404, {"ok": False, "error": "not_found"})
        else:
            self._send(200, data, "application/json; charset=utf-8")

    def _allowed_hosts(self):
        port = int(self.server.server_address[1])
        return {f"127.0.0.1:{port}", f"localhost:{port}", "127.0.0.1", "localhost"}

    def _host_ok(self):
        host = (self.headers.get("Host") or "").strip().lower()
        return host in self._allowed_hosts()

    def _origin_ok(self):
        origin = (self.headers.get("Origin") or "").strip().lower()
        if not origin:
            return True
        port = int(self.server.server_address[1])
        return origin in {f"http://127.0.0.1:{port}", f"http://localhost:{port}"}

    def _local_write_ok(self):
        # A custom header forces a CORS preflight for cross-origin browser JS;
        # this server never answers preflight, so a random website cannot POST
        # a capture / shutdown / config change to the localhost service. Host
        # and Origin checks also stop DNS-rebinding reads.
        return (self._host_ok() and self._origin_ok() and
                self.headers.get("X-PetitPlanet-Action") == "1")

    def _wildlife(self, payload=None):
        from urllib.parse import parse_qs, urlsplit
        write = payload is not None
        try:
            if write:
                if not 0 < len(payload) < 2048:
                    raise ValueError()
                body = json.loads(payload)
                if not isinstance(body, dict):
                    raise ValueError()
            else:
                params = parse_qs(urlsplit(self.path).query, max_num_fields=6)
                island = int(params.get("island", ["0"])[0])
                visit = int(params.get("visit", ["0"])[0])
                span = params.get("span", ["all"])[0]
            import wildlife_history
            try:
                with _history_lock:
                    if _stopping:
                        raise wildlife_history.Conflict()
                    if write:
                        data = _diary().edit(body)
                    else:
                        view = copy.copy(_diary())
                if not write:
                    # Aggregate in an independent SQLite read transaction.
                    # A slow report must not block publication of a new map.
                    data = view.report(island, visit, span)
                    with _history_lock:
                        if _stopping or _history is None or _history.revision != view.revision:
                            raise wildlife_history.Conflict()
            except wildlife_history.Conflict:
                data = None
            if data is None:
                self._json(409, {"ok": False, "error": "history_changed"})
            else:
                self._json(200, {"ok": True, "server_pid": os.getpid(), **data})
        except (ValueError, OverflowError):
            self._json(400, {"ok": False, "error": "invalid_history_request"})
        except Exception:
            self._json(503, {"ok": False, "error": "history_unavailable"})

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        try:
            if not self._host_ok():
                self._json(403, {"ok": False, "error": "forbidden_host"})
                return
            if path in ("/", "/index.html", "/snapshot_view.html"):
                self._file(PAGE, "text/html; charset=utf-8")
                return
            if path == "/api/auto/status":
                self._json(200, auto_status())
                return
            if path == "/api/live":
                self._live()
                return
            if path == "/api/wildlife":
                self._wildlife()
                return
            if path == "/api/terrain":
                self._terrain()
                return
            if path == "/api/stars":
                self._file(STARS, "application/json; charset=utf-8")
                return
            if path == "/api/theme":
                self._json(200, {"theme": read_theme()})
                return
            if path == "/api/quality":
                self._file(QUALITY, "application/json; charset=utf-8")
                return
            if path == "/api/quality-config":
                self._file(QUALITY_CONFIG, "application/json; charset=utf-8")
                return
            if path in ("/api/health", "/api/monitor/status", "/api/snapshot/status"):
                self._json(200, status())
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
                mime = {".png": "image/png", ".webp": "image/webp",
                        ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                        ".json": "application/json; charset=utf-8",
                        ".js": "text/javascript; charset=utf-8",
                        ".html": "text/html; charset=utf-8",
                        ".css": "text/css; charset=utf-8",
                        ".woff2": "font/woff2", ".ttf": "font/ttf",
                        ".otf": "font/otf"}[ext]
                self._file(fp, mime)
                return
            if path.startswith("/icons/"):
                name = os.path.basename(path[len("/icons/"):])
                ext = os.path.splitext(name)[1].lower()
                if ext not in (".png", ".webp", ".jpg", ".jpeg", ".json"):
                    self._json(404, {"ok": False, "error": "not_found"})
                    return
                fp = os.path.join(HERE, "icons", name)
                mime = {".png": "image/png", ".webp": "image/webp",
                        ".jpg": "image/jpeg", ".jpeg": "image/jpeg",
                        ".json": "application/json; charset=utf-8"}[ext]
                self._file(fp, mime)
                return
            self._json(404, {"ok": False, "error": "not_found"})
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as exc:
            try:
                self._json(500, {"ok": False, "error": str(exc)})
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True

    def _capture_result(self, result):
        if result["ok"]:
            self._json(200, result)
            return
        messages = {
            "capture_in_progress": (409, "已有抓取任务正在进行，请稍后再试。"),
            "service_stopping": (503, "地图服务正在停止。请在启动器中重新启动服务后再试。"),
            "codex_owner_unknown": (409, "无法确认当前图鉴所属账号，未清除个人记录。请先成功抓取当前图鉴，再试一次。"),
            "codex_view_changed": (409, "确认期间图鉴已更新，未清除记录。请核对当前图鉴后再确认。"),
            "cache_clear_failed": (500, "图鉴缓存未能完全清除。请检查程序目录是否可写、文件是否被占用。"),
        }
        error = result.get("error")
        if error in messages:
            status, message = messages[error]
            self._json(status, {**result, "error_summary": message})
        else:
            self._json(500, result)

    def _action_body(self):
        # Read once before dispatch, even for actions such as capture which
        # don't need JSON. Closing with unread request bytes can discard a
        # fast error response on Windows (WSAECONNABORTED).
        length = self.headers.get("Content-Length", "0")
        if (self.headers.get("Transfer-Encoding") is not None or
                not length.isascii() or not length.isdecimal() or len(length) > 6):
            raise ValueError()
        n = int(length)
        if n >= 4096:
            raise ValueError()
        if not n:
            return b""
        timeout = self.connection.gettimeout()
        try:
            self.connection.settimeout(4)
            raw = self.rfile.read(n)
        finally:
            self.connection.settimeout(timeout)
        if len(raw) != n:
            raise ValueError()
        return raw

    def do_POST(self):
        path = self.path.split("?", 1)[0]
        try:
            if not self._local_write_ok():
                self._json(403, {"ok": False, "error": "forbidden"})
                return
            try:
                raw = self._action_body()
            except (ValueError, TimeoutError):
                self.close_connection = True
                self._json(400, {"ok": False, "error": "invalid_action_body"})
                return
            owner = self.headers.get("X-PetitPlanet-Server-Pid")
            if owner is not None and owner != str(os.getpid()):
                self._json(409, {"ok": False, "error": "service_changed"})
                return
            if path == "/api/wildlife":
                if owner is None:
                    self._json(409, {"ok": False, "error": "service_changed"})
                    return
                self._wildlife(raw)
                return
            if path == "/api/snapshot/capture":
                from urllib.parse import urlparse, parse_qs
                global _capture_requests
                qs = parse_qs(urlparse(self.path).query)
                refresh = qs.get("terrain", ["0"])[0] == "1"
                trigger = (self.headers.get("X-PetitPlanet-Trigger") or "manual").strip().lower()
                if trigger not in ("manual", "hotkey", "auto"):
                    trigger = "manual"
                with _lock:
                    _capture_requests += 1
                    _capture_requests_by_trigger[trigger] = _capture_requests_by_trigger.get(trigger, 0) + 1
                r = capture_now(refresh_terrain=refresh, trigger=trigger)
                self._capture_result(r)
                return
            if path == "/api/theme":
                try:
                    body = json.loads(raw.decode("utf8") or "{}")
                except Exception:
                    self._json(400, {"ok": False, "error": "bad_json"})
                    return
                if not isinstance(body, dict) or not write_theme(body.get("theme")):
                    self._json(400, {"ok": False, "error": "invalid_theme"})
                    return
                self._json(200, {"ok": True, "theme": body.get("theme")})
                return
            if path == "/api/codex/capture":
                self._capture_result(codex_capture_now())
                return
            if path == "/api/codex/cache/clear":
                self._capture_result(clear_codex_cache(self.headers.get("X-PetitPlanet-Codex-Version")))
                return
            if path == "/api/auto":
                try:
                    body = json.loads(raw.decode("utf8") or "{}")
                except Exception:
                    self._json(400, {"ok": False, "error": "bad_json"})
                    return
                if isinstance(body, dict) and type(body.get("on")) is bool:
                    result = set_auto(body["on"], interval=body.get("interval"))
                elif isinstance(body, dict) and set(body) == {"interval"} and body["interval"] is not None:
                    # Another tab, a hotkey or a resource error may have just
                    # stopped the timer. Editing seconds never opts back in.
                    with _lock:
                        result = set_auto(_auto_on, interval=body["interval"], immediate=False)
                else:
                    result = {"ok": False, "error": "invalid_auto_setting"}
                self._json(200 if result["ok"] else 400, result)
                return
            if path == "/api/shutdown":
                # Local-only stop control. The custom header prevents a random
                # cross-origin page from stopping the local server via a
                # simple no-preflight POST. Every stop clears all capture
                # caches before the process exits.
                if self.headers.get("X-PetitPlanet-Stop") != "1":
                    self._json(403, {"ok": False, "error": "forbidden"})
                    return
                global _stopping
                with _lock:
                    already_stopping = _stopping
                    _stopping = True
                    set_auto(False)
                if already_stopping:
                    self._json(202, {"ok": True, "stopping": True})
                    return
                try:
                    deadline = time.monotonic() + 12
                    while (_busy or _codex_busy) and time.monotonic() < deadline:
                        time.sleep(0.1)
                    if _busy or _codex_busy:
                        _kill_active_capture_worker()
                        for _ in range(20):
                            if not (_busy or _codex_busy):
                                break
                            time.sleep(0.1)
                    clear_all_caches()
                    self._json(200, {"ok": True, "stopping": True})
                finally:
                    # The browser may close its tab before the reply arrives.
                    threading.Timer(0.35, lambda: os._exit(0)).start()
                return
            if path == "/api/config/player_uid":
                body = json.loads(raw.decode("utf8") or "{}")
                uid = int(body.get("player_uid") or 0)
                if uid <= 0:
                    self._json(400, {"ok": False, "error": "invalid_player_uid"})
                    return
                os.makedirs(STATE, exist_ok=True)
                with open(CONFIG, "w", encoding="utf8") as f:
                    json.dump({"player_uid": uid}, f)
                self._json(200, status())
                return
            self._json(404, {"ok": False, "error": "not_found"})
        except (ConnectionError, BrokenPipeError):
            self.close_connection = True
        except Exception as exc:
            try:
                self._json(500, {"ok": False, "error": str(exc)})
            except (ConnectionError, BrokenPipeError):
                self.close_connection = True

    def log_message(self, fmt, *args):
        pass


if __name__ == "__main__":
    port = int(sys.argv[1]) if len(sys.argv) > 1 else 8791
    os.makedirs(STATE, exist_ok=True)
    server = QuietHTTPServer(("127.0.0.1", port), Handler)
    _cleanup_stale_state_files()
    print(f"PetitPlanet snapshot map: http://127.0.0.1:{port}/", flush=True)
    server.serve_forever()
