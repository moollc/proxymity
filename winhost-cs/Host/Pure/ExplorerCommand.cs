namespace ProxymityHost.Wiring;

// Builds the explorer.exe command for an item the Authority already approved. Files are revealed,
// never executed; folders are opened. Returns null for anything that could alter the command line.
public static class ExplorerCommand {
    public static (string File, string Arguments)? Build(string path, bool isDirectory, string windowsDir) {
        string p = WinPathLite.StripVerbatim(path);
        if (WinPathLite.Normalize(p) is null || p.Contains('"') || p.Contains('\0')) return null;
        string exe = WinPathLite.Combine(windowsDir, "explorer.exe");
        return (exe, isDirectory ? $"\"{p}\"" : $"/select,\"{p}\"");
    }
}
