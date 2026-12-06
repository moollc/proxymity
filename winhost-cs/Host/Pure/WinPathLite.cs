namespace ProxymityHost.Wiring;

// Platform-independent text helpers for Windows paths. No file system access, so every rule
// can be tested on any OS. Real resolution (junctions, 8.3 names) is the file authority's job.
public static class WinPathLite {
    // Absolute drive or UNC path with backslashes and no trailing separator, or null for anything
    // else (relative, device, verbatim, dot segments, NUL, empty).
    public static string? Normalize(string? path) {
        if (string.IsNullOrEmpty(path) || path.Contains('\0')) return null;
        string p = path.Replace('/', '\\');
        bool unc = p.StartsWith(@"\\", StringComparison.Ordinal);
        if (unc) {
            if (p.StartsWith(@"\\?\", StringComparison.Ordinal) || p.StartsWith(@"\\.\", StringComparison.Ordinal)) return null;
            if (p.StartsWith(@"\\\", StringComparison.Ordinal)) return null;
        } else if (!(p.Length >= 3 && char.IsAsciiLetter(p[0]) && p[1] == ':' && p[2] == '\\')) return null;
        string rest = unc ? p[2..] : p[3..];
        var parts = rest.Split('\\', StringSplitOptions.RemoveEmptyEntries);
        if (parts.Any(x => x is "." or "..")) return null;
        if (unc && parts.Length < 2) return null;
        string joined = string.Join('\\', parts);
        return unc ? @"\\" + joined : p[..3] + joined;
    }
    public static bool Same(string a, string b) => string.Equals(a, b, StringComparison.OrdinalIgnoreCase);
    public static string? Parent(string normalized) {
        int i = normalized.LastIndexOf('\\');
        if (i < 0) return null;
        if (i == 2 && normalized[1] == ':') return normalized.Length > 3 ? normalized[..3] : null;
        return i > 2 ? normalized[..i] : null;
    }
    public static string FileName(string normalized) => normalized[(normalized.LastIndexOf('\\') + 1)..];
    public static string Combine(string normalizedDir, params string[] names) {
        string r = normalizedDir.TrimEnd('\\');
        foreach (var n in names) r += "\\" + n;
        return r;
    }
    // Removes the \\?\ and \\?\UNC\ prefixes that GetFinalPathNameByHandle adds, for display and for Explorer.
    public static string StripVerbatim(string p) {
        if (p.StartsWith(@"\\?\UNC\", StringComparison.OrdinalIgnoreCase)) return @"\\" + p[8..];
        if (p.StartsWith(@"\\?\", StringComparison.OrdinalIgnoreCase)) return p[4..];
        return p;
    }
}

// Log text can contain page-controlled strings (URLs): remove control characters and bound the length.
public static class LogText {
    public static string Clean(string? s, int max = 160) {
        if (s is null) return "(null)";
        var b = new System.Text.StringBuilder(Math.Min(s.Length, max));
        foreach (char c in s) { if (b.Length >= max) { b.Append("..."); break; } b.Append(c < 32 || c == 127 ? '?' : c); }
        return b.ToString();
    }
}
