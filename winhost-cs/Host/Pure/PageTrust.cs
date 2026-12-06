using ProxymityHost.Core;

namespace ProxymityHost.Wiring;

// Holds the verified file and root open until the window has shut down.
public sealed class VerifiedPage(IMediaRoot root,Stream file,byte[] bytes,string finalPath):IDisposable {
    public byte[] Bytes {get;}=bytes;
    public string FinalPath {get;}=finalPath;
    public void Dispose() { file.Dispose();root.Dispose(); }
}
public static class PageTrust {
    // rootPath is the folder that must hold the page (the page's own parent). The root and the page are opened as
    // handles; the page is accepted only if the file system says its parent is that root and its name is exact.
    public static VerifiedPage Open(IMediaFileAuthority fs,string rootPath,string requestedPath,long limit) {
        var root=fs.OpenMediaRoot(rootPath);Stream? file=null;
        try {
            using var handle=fs.OpenMediaFile(requestedPath);
            if(handle is not IVerifiedPageHandle page || root is not IVerifiedRoot anchor || !handle.RegularFile || handle.ReparsePoint || page.LinkCount!=1 || !handle.HasAncestor(root))throw new IOException("Page is not a trusted regular file");
            string actual=WinPathLite.Normalize(WinPathLite.StripVerbatim(page.FinalPath)) ?? throw new IOException("Page has an invalid final path");
            string rootFinal=WinPathLite.Normalize(WinPathLite.StripVerbatim(anchor.FinalPath)) ?? throw new IOException("Page folder has an invalid final path");
            if(!Accepts(actual,rootFinal,requestedPath,fs.ExpandShortNames))throw new IOException("Page path differs from its verified final path");
            file=handle.OpenStream();if(!file.CanRead || !file.CanSeek || file.Length>limit)throw new IOException("Page cannot be read or is too large");
            using var copy=new MemoryStream();file.CopyTo(copy);if(copy.Length>limit)throw new IOException("Page is too large");file.Position=0;
            var verified=new VerifiedPage(root,file,copy.ToArray(),actual);file=null;return verified;
        } catch { file?.Dispose();root.Dispose();throw; }
    }
    // finalPage and finalRoot come from the open handles (the file system's own spelling), so the case of the typed path
    // (user / User, c: / C:) does not matter. The typed path must still be the same place: it may differ from the
    // final path only in letter case and 8.3 short names, which is what keeps a junction or substituted drive refused.
    public static bool Accepts(string finalPage,string finalRoot,string requestedPath,Func<string,string> expandShortNames) {
        if(!string.Equals(WinPathLite.FileName(finalPage),HostArgs.PageName,StringComparison.Ordinal))return false;
        if(!string.Equals(WinPathLite.Parent(finalPage),finalRoot,StringComparison.Ordinal))return false;
        string? typed=WinPathLite.Normalize(requestedPath);if(typed is null)return false;
        string? expanded=WinPathLite.Normalize(expandShortNames(typed));
        return expanded is not null && string.Equals(expanded,finalPage,StringComparison.OrdinalIgnoreCase);
    }
}
