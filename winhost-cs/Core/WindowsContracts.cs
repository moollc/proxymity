using System.Runtime.InteropServices;
using System.Text.RegularExpressions;

namespace ProxymityHost.Core;

// FILETIME is two DWORDs, not a platform-dependent C long.
[StructLayout(LayoutKind.Sequential)]
public struct WinFileTime { public uint Low, High; }
[StructLayout(LayoutKind.Sequential)]
public struct WinFileInformation {
    public uint Attributes;
    public WinFileTime Creation, Access, Write;
    public uint VolumeSerial, SizeHigh, SizeLow, Links, IndexHigh, IndexLow;
}
public static class WindowsPaths {
    private static readonly Regex Root = new(@"^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+(?:\\|$))",RegexOptions.CultureInvariant);
    private static readonly Regex Reserved = new(@"^(?:CON|CONIN\$|CONOUT\$|PRN|AUX|NUL|COM[1-9¹²³]|LPT[1-9¹²³])(?:\.|$)",RegexOptions.IgnoreCase|RegexOptions.CultureInvariant);
    public static string ValidateMediaPath(string path) {
        ArgumentNullException.ThrowIfNull(path);
        string p=path.Replace('/','\\');
        if(p.StartsWith(@"\\.\",StringComparison.OrdinalIgnoreCase))throw new ArgumentException("Device paths are not allowed");
        if(p.StartsWith(@"\\?\UNC\",StringComparison.OrdinalIgnoreCase)) p=@"\\"+p[8..];
        else if(p.StartsWith(@"\\?\",StringComparison.OrdinalIgnoreCase)) p=p[4..];
        if(!Root.IsMatch(p))throw new ArgumentException("An absolute drive or UNC path is required");
        string suffix=p.StartsWith(@"\\",StringComparison.Ordinal) ? p : p[2..];
        if(suffix.Contains(':'))throw new ArgumentException("Alternate data streams are not allowed");
        foreach(var component in suffix.Split('\\',StringSplitOptions.RemoveEmptyEntries)) {
            if(component is "." or ".." || component.EndsWith(' ') || component.EndsWith('.') || component.Any(c=>c<32 || c is '"' or '<' or '>' or '|' or '*' or '?') || Reserved.IsMatch(component))
                throw new ArgumentException("Unsafe Windows path component");
        }
        return p;
    }
    public static bool CanonicalInside(string candidate,string root) {
        root=root.TrimEnd('\\');
        return candidate.Length>root.Length && candidate.StartsWith(root,StringComparison.Ordinal) && candidate[root.Length]=='\\';
    }
    public static bool MatchesPinnedRoot(string candidate,string root,WinFileInformation file,WinFileInformation pinned,Func<string,WinFileInformation> reopen) {
        if(file.VolumeSerial!=pinned.VolumeSerial || !CanonicalInside(candidate,root))return false;
        var actual=reopen(root);
        return (actual.Attributes & 0x10)!=0 && SameIdentity(actual,pinned);
    }
    public static bool SameIdentity(WinFileInformation a,WinFileInformation b) => a.VolumeSerial==b.VolumeSerial && a.IndexHigh==b.IndexHigh && a.IndexLow==b.IndexLow;
    // 128-bit identity (FILE_ID_INFO) where the volume supports it; the 64-bit index of BY_HANDLE_FILE_INFORMATION is not
    // unique on ReFS / Dev Drive. IdentityOf is the fallback when FileIdInfo is unavailable.
    public static FileIdentity IdentityOf(WinFileInformation i) => new(i.VolumeSerial,((ulong)i.IndexHigh<<32)|i.IndexLow,0);
    public static bool SameIdentity(FileIdentity a,FileIdentity b) => a==b;
    public static bool MatchesPinnedRoot(string candidate,string root,FileIdentity file,FileIdentity pinned,Func<string,(bool Directory,FileIdentity Id)> reopen) {
        if(file.Volume!=pinned.Volume || !CanonicalInside(candidate,root))return false;
        var actual=reopen(root);
        return actual.Directory && SameIdentity(actual.Id,pinned);
    }
}
public readonly record struct FileIdentity(ulong Volume,ulong Low,ulong High);

// Which reparse points a user-chosen output folder or media file may carry. Cloud-file placeholders (OneDrive
// Files On-Demand, Known Folder Move) carry IO_REPARSE_TAG_CLOUD (0x9000001A) or _1 to _F (0x9000101A to 0x9000F01A,
// mask 0xF000). Mount points, symlinks and every other tag stay refused. The page itself never gets this allowance.
public static class ReparsePolicy {
    public const uint Attribute=0x400;
    public const string PlainMessage="That folder is a link or a special kind of folder (not a cloud-sync folder), so Proxymity will not use it. Choose an ordinary folder.";
    public static bool IsCloudTag(uint tag) => (tag & ~0xF000u)==0x9000001Au;
    public static bool Allowed(bool reparsePoint,uint tag) => !reparsePoint || IsCloudTag(tag);
    public static bool Allowed(uint attributes,uint tag) => Allowed((attributes&Attribute)!=0,tag);
}
