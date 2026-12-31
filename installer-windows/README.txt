Proxymity for Windows (beta)
Proxy builder for DaVinci Resolve Studio

@WINDOW_STATUS@

Proxymity runs on your PC, inside DaVinci Resolve Studio 21 or higher.
Author: moollc

Install by hand, in 3 steps
1. Build the Windows x64 package using RELEASING-WINDOWS.md in the source tree.
2. Unzip it (right-click > Extract All).
3. Double-click "Install Proxymity.bat".
   Proxymity is not signed. Windows SmartScreen may say "Windows protected
   your PC". Choose "More info", then "Run anyway".
   Check first without changing anything: open a Command Prompt in the
   folder and run:  Install Proxymity.bat --check

Proxymity.exe (the window) is not signed either. The first time it starts,
SmartScreen may show "Windows protected your PC": choose "More info", then
"Run anyway". The installer also limits who can change the install folder
to your Windows account, Administrators and SYSTEM (it says so in install.log).

The installer puts Proxymity in %LOCALAPPDATA%\Proxymity, writes the Resolve
script to %APPDATA%\Blackmagic Design\DaVinci Resolve\Support\Fusion\Scripts\
Utility\Proxymity.py and an install.log next to the app. Installing again
moves the old app and Python environment aside (app.old-<date> and
venv.old-<date>); nothing is deleted. Each install adds one more pair of those
folders, and they take disk space: delete them yourself (Recycle Bin) once the
new version works. The proof caches (evidence and hardware decoding) are kept
in %LOCALAPPDATA%\Proxymity\data\cache, so an upgrade does not prove every file
again.

Uninstall
Double-click "Uninstall Proxymity.bat". It deletes nothing: it moves the
install folder and the Resolve script into one folder beside it,
%LOCALAPPDATA%\Proxymity-removed-<date>. Delete that folder yourself
(Recycle Bin) when you are sure. If nothing is installed it says so.

Requirements
- Windows 10 or 11.
- DaVinci Resolve Studio 21 or higher (the installer cannot tell Studio from
  the free version; scripting from outside needs Studio).
- Python 3.11 or newer. The installer can offer Python 3.12 through winget.
- ffmpeg and ffprobe on PATH, with the libx264 encoder. In a terminal:
  winget install --id Gyan.FFmpeg -e
- The Microsoft Edge WebView2 runtime (already on Windows 11 and up-to-date
  Windows 10): https://developer.microsoft.com/microsoft-edge/webview2/
- About 1.5 GB of free disk space.
- Optional: REDline, from RED's REDCINE-X PRO, for R3D footage.

Limits
- Windows is in beta and not supported yet. Hardware decoding is macOS only.
- Paths over 260 characters (such as deep camera card folders) can fail until Windows long paths are on. An administrator can enable Win32 long paths in Group Policy or set HKLM\SYSTEM\CurrentControlSet\Control\FileSystem\LongPathsEnabled to 1.
- Cancellation is a hard stop on Windows. No ARM64 Windows package is available.
- Run-end messages are spoken with the default Windows voice (Settings > Time &
  language > Speech). If Windows has no speech voice installed, they are silent.
- Camera-raw formats are not supported: Blackmagic RAW, ARRIRAW, Canon RAW,
  and ProRes RAW.

Self-tests (in a Command Prompt), the window first:
  "%LOCALAPPDATA%\Proxymity\app\native\Proxymity.exe" --selftest
  (it writes selftest-result.json next to the exe; exit code 0 = all passed)
  cd /d "%LOCALAPPDATA%\Proxymity\app"
  "%LOCALAPPDATA%\Proxymity\venv\Scripts\python.exe" -m proxymity.windows_selftest
