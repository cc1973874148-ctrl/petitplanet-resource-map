"""One-shot PSS capture worker.

The long-running HTTP server must never own a PSS VA-clone snapshot itself.
Each capture runs in this short-lived child process; when it exits, Windows
reclaims every clone process, handle and snapshot object even if a particular
PSS/Windows build fails to release them on PssFreeSnapshot.

Mode returns:
  map    -> snapshot_collect.capture() state dict
  codex  -> star map dict
"""
import argparse
import json
import os
import sys
import traceback

import capture_diagnostics as diag

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("mode", choices=("map", "codex"))
    ap.add_argument("--output", required=True)
    ap.add_argument("--refresh-terrain", action="store_true")
    args = ap.parse_args()
    phase = "init"
    try:
        import snapshot_collect
        phase = None
        if args.mode == "map":
            # The server owns live-latest.json and publishes only after audit.
            result = snapshot_collect.capture(refresh_terrain=args.refresh_terrain, publish_latest=False)
        else:
            result = snapshot_collect.capture_codex()
        # Writing the result is a separate step after the snapshot has ended.
        phase = "save"
        tmp = args.output + ".tmp"
        with open(tmp, "w", encoding="utf8") as f:
            json.dump(result, f, ensure_ascii=False, separators=(",", ":"), default=str)
        os.replace(tmp, args.output)
        return 0
    except BaseException as exc:
        if phase is None:
            phase = getattr(exc, "capture_stage", None)
            if not phase and isinstance(exc, OSError) and exc.filename is not None:
                phase = "files"
            if not phase:
                phase = getattr(sys.modules.get("snapshot"), "LAST_PHASE", None)
        info = diag.classify_error(exc)
        if info["category"] == "permission" and (phase == "save" or
                isinstance(exc, OSError) and exc.filename is not None):
            info["category"] = "files"
        try:
            resources = diag.memory_snapshot(include_game=False, include_processes=False)
        except Exception as _de:
            resources = {"error": f"{type(_de).__name__}: {_de}"}
        err = {
            "__worker_error__": f"{type(exc).__name__}: {exc}",
            "__worker_traceback__": traceback.format_exc(),
            "__worker_code__": info.get("code"),
            "__worker_category__": info.get("category"),
            "__worker_phase__": phase,
            "__worker_resources__": resources,
            "__worker_mode__": args.mode,
            "__worker_pid__": os.getpid(),
        }
        try:
            with open(args.output, "w", encoding="utf8") as f:
                json.dump(err, f, ensure_ascii=False)
        except Exception:
            # The result file itself may be unwritable. Keep the error stage
            # even in the stdout fallback, without echoing file paths.
            if phase in ("files", "save"):
                print("[worker-file-error]", json.dumps({
                    "__worker_error__": "worker output unavailable",
                    "__worker_category__": info["category"],
                    "__worker_code__": info["code"],
                    "__worker_phase__": phase,
                }), flush=True)
                return 1
        print(err["__worker_error__"], flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
