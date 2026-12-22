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
    try:
        import snapshot_collect
        if args.mode == "map":
            # The server owns live-latest.json and publishes only after audit.
            result = snapshot_collect.capture(refresh_terrain=args.refresh_terrain, publish_latest=False)
        else:
            result = snapshot_collect.capture_codex()
        tmp = args.output + ".tmp"
        with open(tmp, "w", encoding="utf8") as f:
            json.dump(result, f, ensure_ascii=False, separators=(",", ":"), default=str)
        os.replace(tmp, args.output)
        return 0
    except BaseException as exc:
        phase = None
        try:
            import snapshot as _snapshot
            phase = getattr(_snapshot, "LAST_PHASE", None)
        except Exception:
            pass
        phase = getattr(exc, "capture_stage", phase)
        info = diag.classify_error(exc)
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
            pass
        print(err["__worker_error__"], flush=True)
        return 1


if __name__ == "__main__":
    sys.exit(main())
