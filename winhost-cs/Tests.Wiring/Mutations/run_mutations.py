#!/usr/bin/env python3
"""Mutation proof for the wiring tests. Copies Core, Host/Pure and Tests.Wiring to a throwaway folder, breaks ONE
thing in the copy, runs the tests there, and records which named tests fail. The real sources are never touched.
Usage: python3 run_mutations.py [name ...]     (no names = baseline + all)
Results: Mutations/<name>/result.txt and change.txt. Needs DOTNET_ROOT etc. in the environment (see README)."""
import os, shutil, subprocess, sys, tempfile
from pathlib import Path

HERE = Path(__file__).resolve().parent
ROOT = HERE.parent.parent          # winhost-cs
# name: (file under Host/Pure, exact old text, new text, test names that must fail)
M = {
 "routing_frame_check": ("Routing.cs", 'if (m.Origin != MessageOrigin.TopLevel) { log("Blocked frame message"); return null; }', '',
     ["routing: subframe message is never dispatched", "routing: real Authority end to end through the surface"]),
 "routing_source_check": ("Routing.cs", 'if (!string.Equals(m.Source, pageUrl, StringComparison.Ordinal)) {', 'if (m.Source.Length < 0) {',
     ["routing: message from another source is never dispatched", "routing: real Authority end to end through the surface"]),
 "page_name_refusal": ("HostArgs.cs", 'if (!WinPathLite.Same(WinPathLite.FileName(normalizedPage), PageName)) return false;', '',
     ["page-path refusal: only Proxymity-page.html next to the program"]),
 "page_folder_refusal": ("HostArgs.cs", 'return WinPathLite.Same(parent, normalizedExeDir) || WinPathLite.Same(parent, WinPathLite.Combine(normalizedExeDir, "app", "native"));', 'return true;',
     ["page-path refusal: only Proxymity-page.html next to the program"]),
 "shutdown_kills_child": ("Shutdown.cs", 'if (!ended) Try(killTree, "kill tree");', 'if (!ended && ended) Try(killTree, "kill tree");',
     ["shutdown ends the child tree when the graceful end throws", "shutdown ends the child tree when the backend hangs"]),
 "shutdown_emergency_kill": ("Shutdown.cs", 'Try(stopAccepting, "stop accepting");\n        Try(killTree, "kill tree");\n    }', 'Try(stopAccepting, "stop accepting");\n    }',
     ["emergency: stops accepting and kills the tree without waiting"]),
 "shutdown_order": ("Shutdown.cs", '        Try(stopAccepting, "stop accepting");\n        bool ended = false;', '        bool ended = false;',
     ["shutdown order: stop accepting, end backend, cleanup"]),
 "navigation_cancel": ("Routing.cs", 'n.Cancel = true; log(n.IsMainFrame', 'log(n.IsMainFrame',
     ["routing: navigation policy"]),
 "scheme_page_in_file_variant": ("Routing.cs", 'if (plan.HostServesPage && string.Equals(uri, plan.PageUrl', 'if (string.Equals(uri, plan.PageUrl',
     ["origin: media protection identical in both variants"]),
 "geometry_minimum": ("Geometry.cs", 'Math.Min(Math.Max(w, minW), m.WorkArea.Width), Math.Min(Math.Max(h, minH), m.WorkArea.Height)', 'Math.Min(w, m.WorkArea.Width), Math.Min(h, m.WorkArea.Height)',
     ["geometry: minimum size enforced"]),
 "geometry_clamp": ("Geometry.cs", 'private static Rect Clamp(Rect r, Rect wa) => new(Math.Clamp(r.X, wa.X, wa.Right - r.Width), Math.Clamp(r.Y, wa.Y, wa.Bottom - r.Height), r.Width, r.Height);', 'private static Rect Clamp(Rect r, Rect wa) => r;',
     ["geometry: partly off the edge is clamped inside the work area"]),
 "selftest_skip_on_windows": ("SelfTestRunner.cs", '(Skipped == 0 || !IsWindows)', 'true',
     ["selftest runner: pass, fail, throw, timeout, skip and exit code"]),
 "explorer_quote": ("ExplorerCommand.cs", " || p.Contains('\"') || p.Contains('\\0')", '',
     ["explorer command: reveal files, open folders, refuse odd paths"]),
}

def run(work, env):
    p = subprocess.run(["dotnet", "run", "-c", "Release", "--project", str(work / "Tests.Wiring")], capture_output=True, text=True, env=env, timeout=600)
    return p.returncode, p.stdout + p.stderr

def speak(text):
    # Long run: say the result aloud (SPEAK=0 turns it off; never fails the run).
    if os.environ.get("SPEAK", "1") != "0":
        try: subprocess.Popen(["announce", "Ryan", text], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        except OSError: pass

def main():
    names = sys.argv[1:] or ["baseline"] + list(M)
    bad = []
    env = dict(os.environ)
    tmp = Path(tempfile.mkdtemp(prefix="pxmut-"))
    try:
        for name in names:
            work = tmp / name
            for sub in ("Core", "Host/Pure", "Tests.Wiring"):
                shutil.copytree(ROOT / sub, work / sub, ignore=shutil.ignore_patterns("bin", "obj", "Mutations"))
            out = HERE / name; out.mkdir(exist_ok=True)
            if name == "baseline":
                change, expected = "unmodified copy", []
            else:
                f, old, new, expected = M[name]; path = work / "Host/Pure" / f; text = path.read_text()
                if text.count(old) != 1: print(f"{name}: old text found {text.count(old)} times, skipped"); continue
                path.write_text(text.replace(old, new)); change = f"{f}\n--- old\n{old}\n--- new\n{new}\n"
            code, log = run(work, env)
            failed = [l[5:].split(" :: ")[0] for l in log.splitlines() if l.startswith("FAIL ")]
            total = [l for l in log.splitlines() if l.endswith(" passed")][-1:] or ["no summary"]
            detected = bool(failed) if name != "baseline" else code == 0
            missing = [e for e in expected if e not in failed]
            verdict = ("PASS (all tests pass)" if code == 0 else "BASELINE BROKEN") if name == "baseline" else ("DETECTED" if detected and not missing else ("MISSED" if not detected else "DETECTED BUT NAMED TEST DID NOT FAIL: " + "; ".join(missing)))
            (out / "change.txt").write_text(change)
            (out / "result.txt").write_text(f"{name}: {verdict}\nexit code {code}; {total[0]}\nfailing tests:\n" + "\n".join("  " + x for x in failed) + "\n")
            print(f"{name}: {verdict}; {total[0]}; failing: {failed}")
            if not (verdict.startswith("PASS") or verdict == "DETECTED"): bad.append(name)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)   # throwaway copies
    speak("Wiring mutation runs finished, " + ("all detected" if not bad else "failed: " + ", ".join(bad)))

if __name__ == "__main__":
    main()
