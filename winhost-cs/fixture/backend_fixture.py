"""Fixture backend for the PC smoke test of the Windows window (the real backend needs DaVinci Resolve).
Wire format (one JSON object per line on stdin, one reply line on stdout) is the host's:
  {"kind":"renderer","request":{"action":..,"payload":{..}}}   from the page, through the host
  {"kind":"grant","payload":{"output_dir":..,"run_root":..}}    host only
  {"kind":"choose_run","payload":{"run_dir":..}}                 host only
  {"kind":"media_resolve","payload":{"id":..}}                   host only (media requests)
Results of the page's checks arrive as the action log_client and are written to fixture-results.txt in the data folder."""
import json, os, shutil, subprocess, sys, time

HERE = os.path.dirname(os.path.abspath(__file__))
DATA = os.path.join(HERE, "data")
MEDIA_ID = "p" + "0123456789abcdef01234567"
state = {"output": None, "sleeper": None}

def reply(obj):
    sys.stdout.write(json.dumps(obj) + "\n"); sys.stdout.flush()

def log_result(text):
    os.makedirs(DATA, exist_ok=True)
    with open(os.path.join(DATA, "fixture-results.txt"), "a", encoding="utf-8") as f:
        f.write(time.strftime("%H:%M:%S ") + text + "\n")

def renderer(action, payload):
    if action == "state":
        return {"ok": True, "output_granted": state["output"] is not None, "pid": os.getpid()}
    if action == "generate":   # make the fixture video available inside the granted output folder
        if not state["output"]:
            return {"ok": False, "error": "choose an output folder first"}
        shutil.copyfile(os.path.join(HERE, "fixture.mp4"), os.path.join(state["output"], "fixture.mp4"))
        return {"ok": True, "media_id": MEDIA_ID}
    if action == "open_output":  # the host opens this only because it is inside the granted folder
        return {"ok": True, "open_path": os.path.join(state["output"], "fixture.mp4")} if state["output"] else {"ok": False, "error": "no output folder"}
    if action == "open_report":  # deliberately OUTSIDE the grant: the host must refuse
        return {"ok": True, "open_path": HERE}
    if action == "spawn":        # a grandchild that outlives nothing: it must die with the host
        proc = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(600)"])
        state["sleeper"] = proc
        return {"ok": True, "backend_pid": os.getpid(), "grandchild_pid": proc.pid}
    if action == "log_client":
        log_result(str(payload.get("kind", "")) + " " + str(payload.get("message", "")))
        return {"ok": True}
    return {"ok": True, "echo": action}

def main():
    for line in sys.stdin:
        try:
            msg = json.loads(line); kind = msg.get("kind"); payload = msg.get("payload") or {}
            if kind == "renderer":
                r = msg["request"]; reply(renderer(r.get("action"), r.get("payload") or {}))
            elif kind == "grant":
                state["output"] = payload["output_dir"]; reply({"ok": True})
            elif kind == "choose_run":
                reply({"ok": True})
            elif kind == "media_resolve":
                ok = payload.get("id") == MEDIA_ID and state["output"]
                reply({"ok": True, "path": os.path.join(state["output"], "fixture.mp4")} if ok else {"ok": False})
            else:
                reply({"ok": False, "error": "unknown kind"})
        except Exception as e:   # one bad line must not end the backend
            reply({"ok": False, "error": type(e).__name__})
    if state["sleeper"] is not None:
        state["sleeper"].kill()   # normal end: tidy up. A hard host crash must be cleaned up by the job, not by this line.

if __name__ == "__main__":
    main()
