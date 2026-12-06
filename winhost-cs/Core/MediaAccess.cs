using System.Text.Json.Nodes;

namespace ProxymityHost.Core;

// A media root is kept open throughout the grant; metadata must be obtained from
// the exact open file handle, and OpenStream must consume that same handle.
public interface IMediaRoot : IDisposable { }
// The root as the file system names it (DOS form, from the open handle), so a page can be tied to its folder.
public interface IVerifiedRoot : IMediaRoot { string FinalPath { get; } }
public interface IMediaHandle : IDisposable {
    bool RegularFile { get; }
    bool ReparsePoint { get; }
    uint ReparseTag => 0; // the tag when ReparsePoint is true (0 when unknown, which is refused)
    bool HasAncestor(IMediaRoot root); // Uses volume serial + file index, not path prefix.
    Stream OpenStream(); // Transfers ownership of the verified handle to the stream.
}
public interface IVerifiedPageHandle : IMediaHandle { string FinalPath {get;} uint LinkCount => 1; }
public interface IMediaFileAuthority : IFileAuthority {
    IMediaRoot OpenMediaRoot(string root);
    IMediaHandle OpenMediaFile(string candidate);
    string ExpandShortNames(string path) => path; // 8.3 names to long names, text only; identity when unsupported
}
public sealed class MediaAccess : IDisposable {
    private readonly IMediaFileAuthority fs;
    private readonly Func<JsonObject,Task<JsonObject>> backend;
    private readonly IMediaRoot root;
    public MediaAccess(IMediaFileAuthority fs,string rootPath,Func<JsonObject,Task<JsonObject>> backend) {
        this.fs=fs;this.backend=backend;root=fs.OpenMediaRoot(rootPath);
    }
    public async Task<Stream?> OpenAsync(string uri) {
        var id=Authority.MediaId(uri);if(id is null)return null;
        try {
            var result=await backend(new JsonObject{["kind"]="media_resolve",["payload"]=new JsonObject{["id"]=id}});
            if(result["ok"]?.GetValue<bool>()!=true || result["path"]?.GetValue<string>() is not string candidate)return null;
            using var handle=fs.OpenMediaFile(candidate);
            if(!handle.RegularFile || !ReparsePolicy.Allowed(handle.ReparsePoint,handle.ReparseTag) || !handle.HasAncestor(root))return null;
            return handle.OpenStream();
        } catch(Exception e) when(e is IOException or UnauthorizedAccessException or ArgumentException or NotSupportedException or System.ComponentModel.Win32Exception) { return null; }
    }
    public void Dispose()=>root.Dispose();
}
