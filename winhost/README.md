# Windows host prototype — not ready to install

`bridge.py` implements and tests the request, folder-grant, path, navigation and media-id policies independently of any GUI. It requires a browser-supplied `main_frame` value; a value from JavaScript is not trustworthy. `host.py --selftest` exercises basic bridge checks. `host.py --cocoa-test <python> <fixture_backend.py> <page.html> <data-dir>` is a Mac-only guarded experiment that uses native WK frame and navigation callbacks with the real production backend class and an injected fixture.

The requested Windows entry contract is recognized, but it deliberately exits with an error. pywebview's public JS API does not supply the native frame identity, and the production WebView2 navigation and `proxymedia://` handlers are not part of it. Do not install or ship this prototype. Windows WebView2, reparse points, native dialogs, Job Objects, DPI, shortcuts and native media streaming all require a Windows implementation and PC verification.
