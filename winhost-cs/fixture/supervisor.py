"""Fixture stand-in for the real supervisor: runs the backend in this process and writes the shutdown report
the host reads (PROXY_SUPERVISOR_REPORT). Only for the PC smoke test of the Windows window."""
import json, os, runpy, sys

def main():
    code = 0
    try:
        sys.argv = sys.argv[1:]
        runpy.run_path(sys.argv[0], run_name="__main__")
    except SystemExit as e:
        code = e.code if isinstance(e.code, int) else 0
    finally:
        report = os.environ.get("PROXY_SUPERVISOR_REPORT")
        if report:
            try:
                with open(report, "w", encoding="utf-8") as f:
                    json.dump({"backend_returncode": code, "survivors": []}, f)
            except OSError:
                pass
    return code

if __name__ == "__main__":
    sys.exit(main())
