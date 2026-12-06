using System.Text;
using System.Text.Json;
using System.Text.Json.Nodes;
using System.Text.RegularExpressions;

namespace ProxymityHost.Core;

// No browser-supplied data may be used to decide whether a message is main-frame.
public interface IFileAuthority {
    string Canonical(string path); // Must resolve reparse points and aliases or throw.
    bool Directory(string path);
    bool Writable(string path);
    bool RegularFile(string path);
    // A plain-words reason this existing folder cannot be used (for example a link), or null.
    string? FolderProblem(string path) => null;
}

public sealed class Authority {
    public const int MaxRequest = 8192, MaxReply = 2097152, MaxQueued = 32, MaxBurninFileBytes = 524288;
    private static readonly Regex Id = new(@"^[A-Za-z0-9-]{8,64}\z", RegexOptions.CultureInvariant);
    private static readonly Regex Media = new(@"^proxymedia://(p[0-9a-f]{24})/?\z", RegexOptions.CultureInvariant);
    private static readonly HashSet<string> Actions = new("state refresh auto_refresh inspect include update persist apply save reset generate cancel finish_stop resume retry open_output open_report open_log job_state list_save list_load list_remove frame routing pause levels audio voice voice_config console console_save follow reel_arm reel_clear reel_now reel_cancel voice_test log_client autolink link_now open_proxy choose_output choose_run burnin_list burnin_refresh burnin_import_resolve burnin_import_file burnin_create burnin_update burnin_remove burnin_select burnin_map burnin_preview".Split(' '));
    private static readonly HashSet<string> ForbiddenKeys = new("output_dir run_root run_dir path output folder report_path log_path grant kind request".Split(' '));
    private readonly string token, runRoot;
    private readonly IFileAuthority fs;
    private readonly Func<JsonObject, Task<JsonObject>> backend;
    private readonly Func<string, Task<string?>> choose;
    private readonly Action<string> open;
    private readonly Func<string, byte[]?>? readFile;
    private readonly object gate = new();
    private readonly Dictionary<string, Task<JsonObject>> ledger = new();
    private readonly Queue<string> completed = new();
    private int pending, chooser;
    private string? output, run;

    public Authority(string token, string runRoot, IFileAuthority fs, Func<JsonObject,Task<JsonObject>> backend, Func<string,Task<string?>> choose, Action<string> open, Func<string, byte[]?>? readFile = null) {
        this.token=token; this.runRoot=runRoot; this.fs=fs; this.backend=backend; this.choose=choose; this.open=open; this.readFile=readFile;
    }
    // Host-side only (never sent to the page): lets the host log what failed.
    public Action<Exception>? Failure { get; set; }
    public static bool NavigationAllowed(string url, bool main, string allowed) => main ? url == allowed : url == "about:blank";
    public static bool NewWindowAllowed() => false;
    public static string? MediaId(string url) { var match=Media.Match(url); return match.Success ? match.Groups[1].Value : null; }
    public bool Inside(string path, string root) {
        try {
            string a=Normalize(fs.Canonical(path)), b=Normalize(fs.Canonical(root));
            return a.Equals(b,StringComparison.Ordinal) || a.StartsWith(b.EndsWith('\\') ? b : b+"\\",StringComparison.Ordinal);
        } catch { return false; }
    }
    private static string Normalize(string s) {
        s=s.Replace('/','\\');
        if (s.StartsWith(@"\\?\UNC\",StringComparison.OrdinalIgnoreCase)) s=@"\\"+s[8..];
        else if(s.StartsWith(@"\\?\",StringComparison.OrdinalIgnoreCase)) s=s[4..];
        if (!Regex.IsMatch(s,@"^(?:[A-Za-z]:\\|\\\\[^\\]+\\[^\\]+(?:\\|$))")) throw new ArgumentException("Not an absolute path");
        var parts=s.Split('\\'); if(parts.Any(p=>p=="." || p=="..")) throw new ArgumentException("Unresolved path");
        return s.TrimEnd('\\');
    }
    private static bool Forbidden(JsonNode? node, int depth=0, bool allowTopKind=false) {
        if(depth>32) return true;
        if(node is JsonObject o) return o.Any(kv=>(!(allowTopKind && depth==0 && kv.Key=="kind") && ForbiddenKeys.Contains(kv.Key)) || Forbidden(kv.Value,depth+1,false));
        if(node is JsonArray a) return a.Any(x=>Forbidden(x,depth+1,false));
        if(node is JsonValue v && v.TryGetValue<string>(out var s)) {
            if(s.Contains('\0') || s.StartsWith('/') || s.StartsWith('~') || s.StartsWith('\\') || s.StartsWith("file:",StringComparison.OrdinalIgnoreCase) || Regex.IsMatch(s,@"^[A-Za-z]:") || s.Replace('\\','/').Split('/').Contains("..")) return true;
        }
        return false;
    }
    private static JsonObject Error(string message, string? id=null) { var x=new JsonObject { ["ok"]=false,["error"]=message }; if(id!=null)x["request_id"]=id; return x; }
    public async Task<JsonObject?> Dispatch(string json, bool main) {
        if(!main || Encoding.UTF8.GetByteCount(json)>MaxRequest) return null;
        JsonObject? body; try { body=JsonNode.Parse(json,new JsonNodeOptions(),new JsonDocumentOptions{MaxDepth=40}) as JsonObject; } catch(JsonException) { return null; }
        if(body is null || body.Count!=2 || body["token"] is not JsonValue tv || !tv.TryGetValue<string>(out var t) || t!=token || body["request"] is not JsonObject req) return null;
        if(req["id"] is not JsonValue iv || !iv.TryGetValue<string>(out var id) || !Id.IsMatch(id)) return Error("request id missing or invalid; not executed");
        if(req.Count!=3 || req["action"] is not JsonValue av || !av.TryGetValue<string>(out var action) || req["payload"] is not JsonObject payload) return Error("Invalid request",id);
        if(!Actions.Contains(action)) return Error("Action not allowed",id);
        if(Forbidden(payload,0,action=="log_client")) return Error("Path or grant fields are not accepted from the page",id);
        bool tracked=action!="state"; Task<JsonObject> work; bool duplicate=false;
        lock(gate) {
            if(tracked && ledger.TryGetValue(id,out var prior)) { work=prior; duplicate=true; }
            else {
                if(pending>=MaxQueued) return Error("request queue full",id);
                pending++;
                // The first request owns the ledger entry before execution starts.
                var start=new TaskCompletionSource<JsonObject>(TaskCreationOptions.RunContinuationsAsynchronously);
                work=start.Task; if(tracked)ledger.Add(id,work);
                _=Execute(action,(JsonObject)payload.DeepClone(),id,start,tracked);
            }
        }
        try { var result=(JsonObject)(await work.WaitAsync(TimeSpan.FromSeconds(20))).DeepClone(); if(duplicate)result["duplicate"]=true; return result; }
        catch(TimeoutException) { return Error("Request still in progress",id); }
    }
    private async Task Execute(string action, JsonObject payload, string id, TaskCompletionSource<JsonObject> completion, bool tracked) {
        await Task.Yield(); JsonObject reply;
        try {
            if(action is "choose_output" or "choose_run") reply=await Folder(action,payload);
            else if(action=="burnin_import_file") reply=await BurninFile(payload);
            else reply=await Reply(await backend(new JsonObject{["kind"]="renderer",["request"]=new JsonObject{["action"]=action,["payload"]=payload}}),true);
        } catch(Exception e) { try { Failure?.Invoke(e); } catch(Exception) { } reply=Error("The request could not be completed"); } // never the exception text: it can carry paths
        reply["request_id"]=id;
        lock(gate) { pending--; if(tracked) { completed.Enqueue(id); while(completed.Count>512) ledger.Remove(completed.Dequeue()); } }
        completion.TrySetResult(reply);
    }
    private async Task<JsonObject> Folder(string action, JsonObject payload) {
        if(payload.Count!=0) return Error("Payload not allowed");
        if(Interlocked.CompareExchange(ref chooser,1,0)!=0)return Error("A folder dialog is already open");
        try {
            var path=await choose(action); if(path is null)return Error("Folder choice cancelled");
            string real=fs.Canonical(path); if(!fs.Directory(real))return Error("That folder cannot be used");
            if(fs.FolderProblem(real) is { } problem)return Error(problem);
            if(action=="choose_output") {
                if(!fs.Writable(real))return Error("Output folder is not writable");
                string rr=fs.Canonical(runRoot); var r=await Reply(await backend(new JsonObject{["kind"]="grant",["payload"]=new JsonObject{["output_dir"]=real,["run_root"]=rr}}),false);
                if(r["ok"]?.GetValue<bool>()==true) { output=real; run=rr; } return r;
            }
            if(run is null || !Inside(real,run))return Error("Choose a saved run inside the run root");
            return await Reply(await backend(new JsonObject{["kind"]="choose_run",["payload"]=new JsonObject{["run_dir"]=real}}),false);
        } finally { Interlocked.Exchange(ref chooser,0); }
    }
    private async Task<JsonObject> BurninFile(JsonObject payload) {
        if(payload.Count!=0) return Error("Payload not allowed");
        if(Interlocked.CompareExchange(ref chooser,1,0)!=0) return Error("A chooser dialog is already open");
        try {
            var path=await choose("burnin_import_file");
            if(path is null) return await Reply(await backend(new JsonObject{["kind"]="renderer",["request"]=new JsonObject{["action"]="state",["payload"]=new JsonObject()}}),false);
            string name=path.Split('\\','/').LastOrDefault()??"";
            if(string.IsNullOrWhiteSpace(name)) return Error("That file cannot be used");
            byte[]? bytes=readFile is not null ? readFile(path) : (fs.RegularFile(path) ? File.ReadAllBytes(path) : null);
            if(bytes is null) return Error("Could not read the preset file");
            if(bytes.Length>MaxBurninFileBytes) return Error("Preset file is too large (max 512 KB)");
            return await Reply(await backend(new JsonObject{["kind"]="burnin_file",["payload"]=new JsonObject{["name"]=name,["xml_base64"]=Convert.ToBase64String(bytes)}}),false);
        } finally { Interlocked.Exchange(ref chooser,0); }
    }
    public async Task<bool> TryGrantRememberedAsync(string? path) {
        if(string.IsNullOrWhiteSpace(path)) return false;
        try {
            string real=fs.Canonical(path);
            if(!fs.Directory(real) || fs.FolderProblem(real) is not null || !fs.Writable(real)) return false;
            string rr=fs.Canonical(runRoot);
            var r=await Reply(await backend(new JsonObject{["kind"]="grant",["payload"]=new JsonObject{["output_dir"]=real,["run_root"]=rr}}),false);
            if(r["ok"]?.GetValue<bool>()==true) { output=real; run=rr; return true; }
        } catch(Exception) { }
        return false;
    }
    private Task<JsonObject> Reply(JsonObject r, bool allowOpen) {
        if(Encoding.UTF8.GetByteCount(r.ToJsonString())>MaxReply)return Task.FromResult(Error("Backend reply too large"));
        var result=(JsonObject)r.DeepClone(); var p=result["open_path"]; result.Remove("open_path");
        // A host-only reply (grant, choose_run) never opens anything: strip the field silently, as the Mac host does,
        // so a grant the backend accepted is not turned into an error.
        if(p is not null && allowOpen) {
            if(p is not JsonValue v || !v.TryGetValue<string>(out var path) || !((output is not null && Inside(path,output)) || (run is not null && Inside(path,run)))) return Task.FromResult(Error("Open refused"));
            open(fs.Canonical(path));
        }
        return Task.FromResult(result);
    }
}
