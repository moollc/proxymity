using ProxymityHost.Core;

namespace ProxymityHost.Wiring;

public enum RunMode { SelfTest, Run, Refused }
public sealed record HostOptions(RunMode Mode, string? Python, string? Backend, string? Page, string? DataDir, PageOriginKind Origin, string? Error) {
    public static HostOptions Refuse(string why) => new(RunMode.Refused, null, null, null, null, PageOriginSetting.PageOrigin, why);
}

// Arguments are the Mac launcher's: <python> <backend.py> <page.html> <data dir>, or --selftest.
// Everything is refused unless it is a plain absolute Windows path of the expected kind.
public static class HostArgs {
    public const string PageName = "Proxymity-page.html";
    public static HostOptions Parse(string[] args, string exeDir) {
        var dir = WinPathLite.Normalize(exeDir);
        if (dir is null) return HostOptions.Refuse("The program folder is not an absolute path");
        if (args.Length == 1 && args[0] == "--selftest") return new(RunMode.SelfTest, null, null, null, null, PageOriginSetting.PageOrigin, null);
        var origin = PageOriginSetting.PageOrigin; var pos = new List<string>();
        foreach (var a in args) {
            if (a.StartsWith("--page-origin=", StringComparison.Ordinal)) {
                string v = a["--page-origin=".Length..];
                if (v == "scheme") origin = PageOriginKind.Scheme; else if (v == "file") origin = PageOriginKind.File;
                else return HostOptions.Refuse("Unknown --page-origin value");
            } else if (a.StartsWith("--", StringComparison.Ordinal)) return HostOptions.Refuse("Unknown option");
            else pos.Add(a);
        }
        if (pos.Count != 4) return HostOptions.Refuse("Usage: Proxymity.exe <python.exe> <backend.py> <Proxymity-page.html> <data folder>");
        string? python = Checked(pos[0]), backend = Checked(pos[1]), page = Checked(pos[2]), data = Checked(pos[3]);
        if (python is null || backend is null || page is null || data is null) return HostOptions.Refuse("Every path must be a plain absolute Windows path");
        if (!python.EndsWith(".exe", StringComparison.OrdinalIgnoreCase)) return HostOptions.Refuse("The Python program must be an .exe");
        if (!backend.EndsWith(".py", StringComparison.OrdinalIgnoreCase)) return HostOptions.Refuse("The backend must be a .py file");
        if (!OwnPage(page, dir)) return HostOptions.Refuse("The page is not Proxymity-page.html next to this program");
        return new(RunMode.Run, python, backend, page, data, origin, null);
    }
    // The only page this program will ever show.
    public static bool OwnPage(string normalizedPage, string normalizedExeDir) {
        if (!string.Equals(WinPathLite.FileName(normalizedPage), PageName, StringComparison.Ordinal)) return false;
        var parent = WinPathLite.Parent(normalizedPage);
        if (parent is null) return false;
        // The folder spelling may differ in case from the exe's (c: / C:, user / User): the file name is exact and PageTrust
        // checks the real folder through handles.
        return WinPathLite.Same(parent, normalizedExeDir) || WinPathLite.Same(parent, WinPathLite.Combine(normalizedExeDir, "app", "native"));
    }
    private static string? Checked(string raw) {
        var n = WinPathLite.Normalize(raw); if (n is null) return null;
        try { WindowsPaths.ValidateMediaPath(n); } catch (ArgumentException) { return null; }
        return n;
    }
}
