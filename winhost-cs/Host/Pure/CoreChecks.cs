using System.Runtime.InteropServices;
using System.Text;
using System.Text.Json.Nodes;
using ProxymityHost.Core;
using static ProxymityHost.Wiring.SelfTestRunner;

namespace ProxymityHost.Wiring;

// Every check goes through the public Core API with fakes for the file system and the child.
// They run on any OS (the Mac proves the logic) and again on the PC (where they prove the build).
public static class CoreChecks {
    private static string Req(string action = "state", JsonObject? payload = null, string id = "request-123", string token = "secret")
        => new JsonObject { ["token"] = token, ["request"] = new JsonObject { ["id"] = id, ["action"] = action, ["payload"] = payload ?? new JsonObject() } }.ToJsonString();
    private static bool Ok(JsonObject? r) => r?["ok"]?.GetValue<bool>() == true;
    private static string MediaUri() => "proxymedia://p" + new string('a', 24);

    public static IReadOnlyList<SelfCheck> All() {
        var l = new List<SelfCheck>();
        void T(string name, Func<Task> f) => l.Add(new("core: " + name, async () => { await f(); return CheckOutcome.Pass(); }));

        T("bridge drops subframe, wrong token, oversize", async () => {
            var a = new Authority("secret", @"C:\runs", new FakeFs(), _ => Task.FromResult(new JsonObject { ["ok"] = true }), _ => Task.FromResult<string?>(null), _ => { });
            Is(await a.Dispatch(Req(), false) is null, "subframe message was answered");
            Is(await a.Dispatch(Req(token: "wrong"), true) is null, "wrong token was answered");
            Is(await a.Dispatch(Req("update", new JsonObject { ["x"] = new string('x', 9000) }), true) is null, "oversize request was answered");
        });
        T("bridge validates ids, actions, paths, depth", async () => {
            var a = new Authority("secret", @"C:\runs", new FakeFs(), _ => Task.FromResult(new JsonObject { ["ok"] = true }), _ => Task.FromResult<string?>(null), _ => { });
            Is(!Ok(await a.Dispatch(Req(id: "short"), true)), "short id accepted");
            Is(!Ok(await a.Dispatch(Req(id: "under_score"), true)), "bad id characters accepted");
            Is(!Ok(await a.Dispatch(Req("grant"), true)), "host-only action accepted from page");
            int i = 0;
            foreach (var p in new[] { @"..\file", @"C:\file", @"C:relative", @"\\host\share", @"\\?\C:\file", "/x", "file:///x", "~/x" })
                Is(!Ok(await a.Dispatch(Req("update", new JsonObject { ["nested"] = new JsonArray(p) }, $"path-{i++:0000}"), true)), "path-like payload accepted: " + p);
            JsonNode deep = new JsonObject(); for (int d = 0; d < 35; d++) deep = new JsonObject { ["x"] = deep };
            Is(!Ok(await a.Dispatch(Req("update", (JsonObject)deep), true)), "deep payload accepted");
            Is(!Ok(await a.Dispatch(Req("update", new JsonObject { ["kind"] = "grant" }, "kind-0001"), true)), "forbidden key kind accepted on update");
            Is(!Ok(await a.Dispatch(Req("log_client", new JsonObject { ["kind"] = "error", ["nested"] = new JsonObject { ["kind"] = "bad" } }, "kind-0002"), true)), "nested kind accepted on log_client");
            Is(Ok(await a.Dispatch(Req("log_client", new JsonObject { ["kind"] = "error", ["message"] = " ok", ["where"] = " app.js:1" }, "kind-0003"), true)), "top-level kind refused on log_client");
        });
        T("bridge ids: strip, duplicate, state stays fresh", async () => {
            var sent = new List<JsonObject>();
            var a = new Authority("secret", @"C:\runs", new FakeFs(), e => { sent.Add((JsonObject)e.DeepClone()); return Task.FromResult(new JsonObject { ["ok"] = true }); }, _ => Task.FromResult<string?>(null), _ => { });
            Is(Ok(await a.Dispatch(Req(), true)), "state refused"); Is(sent.Last()["request"]?["id"] is null, "id was forwarded to the backend");
            int n = sent.Count;
            Is(Ok(await a.Dispatch(Req("refresh"), true)), "refresh refused");
            Is((await a.Dispatch(Req("refresh"), true))?["duplicate"]?.GetValue<bool>() == true, "duplicate not flagged");
            Is(sent.Count == n + 1, "duplicate reached the backend twice");
            await a.Dispatch(Req(), true); await a.Dispatch(Req(), true);
            Is(sent.Count == n + 3, "state polls were not answered fresh");
        });
        T("folder choosers are host-owned, run stays inside run root", async () => {
            string? choice = @"C:\out"; var sent = new List<JsonObject>();
            var a = new Authority("s", @"C:\runs", new FakeFs(), e => { sent.Add((JsonObject)e.DeepClone()); return Task.FromResult(new JsonObject { ["ok"] = true }); }, _ => Task.FromResult<string?>(choice), _ => { });
            Is(!Ok(await a.Dispatch(Req("choose_output", new JsonObject { ["path"] = "x" }, "choose-000", "s"), true)), "chooser accepted a page path");
            Is(Ok(await a.Dispatch(Req("choose_output", id: "choose-001", token: "s"), true)), "output grant refused");
            Is(sent.Last()["kind"]?.GetValue<string>() == "grant", "grant not sent as host message");
            choice = @"D:\escape"; Is(!Ok(await a.Dispatch(Req("choose_run", id: "choose-002", token: "s"), true)), "run outside root accepted");
            choice = @"C:\runs\saved"; Is(Ok(await a.Dispatch(Req("choose_run", id: "choose-003", token: "s"), true)), "run inside root refused");
            var rem = new Authority("s", @"C:\runs", new FakeFs(), e => { sent.Add((JsonObject)e.DeepClone()); return Task.FromResult(new JsonObject { ["ok"] = true }); }, _ => Task.FromResult<string?>(null), _ => { });
            Is(await rem.TryGrantRememberedAsync(@"C:\out"), "valid remembered output folder was not granted");
            Is(sent.Last()["kind"]?.GetValue<string>() == "grant", "remembered grant not sent as host message");
            Is(!await rem.TryGrantRememberedAsync(@"C:\missing"), "missing remembered folder was granted");
            Is(!await rem.TryGrantRememberedAsync(@"C:\ro"), "read-only remembered folder was granted");
            foreach (var ba in new[] { "burnin_list", "burnin_refresh", "burnin_import_resolve", "burnin_create", "burnin_update", "burnin_remove", "burnin_select", "burnin_map", "burnin_preview" })
                Is(Ok(await a.Dispatch(Req(ba, id: "bi-" + ba.Replace('_', '-'), token: "s"), true)), "burnin action refused: " + ba);
            string? fileChoice = null; byte[]? fileBytes = null;
            var bf = new Authority("s", @"C:\runs", new FakeFs(), e => { sent.Add((JsonObject)e.DeepClone()); return Task.FromResult(new JsonObject { ["ok"] = true, ["state"] = new JsonObject() }); }, _ => Task.FromResult(fileChoice), _ => { }, _ => fileBytes);
            Is(!Ok(await bf.Dispatch(Req("burnin_import_file", new JsonObject { ["path"] = "x" }, "bf-00001", "s"), true)), "burnin_import_file accepted payload");
            Is(Ok(await bf.Dispatch(Req("burnin_import_file", id: "bf-00002", token: "s"), true)) && sent.Last()["kind"]?.GetValue<string>() == "renderer" && sent.Last()["request"]?["action"]?.GetValue<string>() == "state", "cancelled burnin_import_file did not return state");
            fileChoice = @"C:\Users\me\Desktop\MyPreset.xml"; fileBytes = new byte[Authority.MaxBurninFileBytes + 1];
            Is(!Ok(await bf.Dispatch(Req("burnin_import_file", id: "bf-00003", token: "s"), true)), "oversized preset file accepted");
            fileBytes = Encoding.UTF8.GetBytes("<burnin/>");
            Is(Ok(await bf.Dispatch(Req("burnin_import_file", id: "bf-00004", token: "s"), true)), "valid preset file refused");
            Is(sent.Last()["kind"]?.GetValue<string>() == "burnin_file" && sent.Last()["payload"]?["name"]?.GetValue<string>() == "MyPreset.xml" && sent.Last()["payload"]?["xml_base64"]?.GetValue<string>() == Convert.ToBase64String(fileBytes), "burnin_file payload mismatch");
        });
        T("open stays inside granted folders, open_path stripped", async () => {
            var opened = new List<string>(); var fs = new FakeFs();
            Authority Make(string openPath) => new("s", @"C:\runs", fs, e => Task.FromResult(e["kind"]?.GetValue<string>() == "renderer" ? new JsonObject { ["ok"] = true, ["open_path"] = openPath } : new JsonObject { ["ok"] = true }), _ => Task.FromResult<string?>(@"C:\out"), opened.Add);
            var bad = Make(@"C:\out\junction\secret"); await bad.Dispatch(Req("choose_output", id: "opens-001", token: "s"), true);
            Is(!Ok(await bad.Dispatch(Req("open_output", id: "opens-002", token: "s"), true)) && opened.Count == 0, "open escaped through a junction");
            var good = Make(@"C:\out\ok"); await good.Dispatch(Req("choose_output", id: "opens-003", token: "s"), true);
            var r = await good.Dispatch(Req("open_output", id: "opens-004", token: "s"), true);
            Is(Ok(r) && r?["open_path"] is null && opened.Last() == @"C:\out\ok", "open inside the grant failed or leaked open_path");
        });
        T("navigation, new window and media address rules", () => {
            Is(Authority.NavigationAllowed("file:///page", true, "file:///page"), "page navigation refused");
            Is(!Authority.NavigationAllowed("file:///page", false, "file:///page"), "page allowed as subframe");
            Is(Authority.NavigationAllowed("about:blank", false, "file:///page"), "blank subframe refused");
            Is(!Authority.NavigationAllowed("https://evil", true, "file:///page"), "external navigation allowed");
            Is(!Authority.NewWindowAllowed(), "new window allowed");
            string good = MediaUri(); Is(Authority.MediaId(good) is not null, "good media id refused");
            foreach (var s in new[] { good + "/x", good + "?q", good + "#x", good + "\\x", good.Replace("proxymedia", "http") }) Is(Authority.MediaId(s) is null, "bad media address accepted: " + s);
            return Task.CompletedTask;
        });
        T("media byte ranges", () => {
            Is(MediaRange.Parse(null, 100) == new MediaRange(200, 0, 100), "no header");
            Is(MediaRange.Parse("bytes=10-19", 100) == new MediaRange(206, 10, 10), "bounded range");
            Is(MediaRange.Parse("bytes=90-", 100) == new MediaRange(206, 90, 10), "open range");
            Is(MediaRange.Parse("bytes=-5", 100) == new MediaRange(206, 95, 5), "suffix range");
            Is(MediaRange.Parse("bytes=50-999", 100) == new MediaRange(206, 50, 50), "end clamp");
            foreach (var r in new[] { "bytes=100-", "bytes=9-3", "bytes=-0", "bytes=1-2,4-5", "bytes=999999999999999999999-", "bytes=" }) Is(MediaRange.Parse(r, 100).Status == 416, "range not refused: " + r);
            Is(MediaRange.Parse("items=1-2", 100) == new MediaRange(200, 0, 100), "unknown unit");
            return Task.CompletedTask;
        });
        T("media responder: 206/416/403, no-store, counters, bounded read", async () => {
            var fake = new FakeMedia(); using var media = new MediaAccess(fake, "root", _ => Task.FromResult(new JsonObject { ["ok"] = true, ["path"] = "candidate" }));
            var svc = new MediaResponder(media);
            var r = await svc.RespondAsync(MediaUri(), "bytes=0-0");
            Is(r.Status == 206 && r.Headers.Contains("Content-Range: bytes 0-0/1") && r.Headers.Contains("Content-Length: 1"), "range response");
            Is(r.Body.ReadByte() == 42 && r.Body.ReadByte() == -1, "range body"); r.Body.Dispose();
            var bad = await svc.RespondAsync(MediaUri(), "bytes=2-");
            Is(bad.Status == 416 && bad.Headers.Contains("Content-Range: bytes */1") && bad.Headers.Contains("no-store"), "416 response");
            fake.SwapOutside = true; var denied = await svc.RespondAsync(MediaUri(), null);
            Is(denied.Status == 403 && denied.Headers.Contains("no-store"), "403 response"); Is(svc.Allowed == 1 && svc.Denied == 2, "counters");
            var big = new FakeMedia { Size = 300000 }; using var m2 = new MediaAccess(big, "root", _ => Task.FromResult(new JsonObject { ["ok"] = true, ["path"] = "candidate" }));
            var rb = await new MediaResponder(m2).RespondAsync(MediaUri(), null); var buf = new byte[300000];
            Is(rb.Body.Read(buf, 0, buf.Length) == 262144, "read chunk not bounded"); rb.Body.Dispose();
        });
        T("media handle swap, reparse and non-file denied", async () => {
            var fake = new FakeMedia(); using var media = new MediaAccess(fake, "root", _ => Task.FromResult(new JsonObject { ["ok"] = true, ["path"] = "candidate" }));
            fake.SwapOutside = true; Is(await media.OpenAsync(MediaUri()) is null, "outside-root handle opened"); Is(fake.Last!.Disposed && !fake.Last.StreamOpened, "handle not released");
            fake.SwapOutside = false; fake.Reparse = true; Is(await media.OpenAsync(MediaUri()) is null, "reparse point opened");
            fake.Reparse = false; fake.Regular = false; Is(await media.OpenAsync(MediaUri()) is null, "non-regular file opened");
            fake.Regular = true; using var ok = await media.OpenAsync(MediaUri()); Is(ok is not null && ok.ReadByte() == 42 && fake.Last!.StreamOpened, "good handle refused");
        });
        T("backend NDJSON: bounds, EOF, UTF-8, kill on error", async () => {
            var c = new FakeChild("{\"ok\":true}\n", false); await using (var b = await BackendProtocol.StartAsync(new FakeLauncher(c), _ => { })) Is(await b.ExchangeAsync("{}") == "{\"ok\":true}", "round trip");
            try { await BackendProtocol.ReadLineAsync(new MemoryStream(Encoding.UTF8.GetBytes("12345\n")), 4); throw new CheckFailed("oversized line accepted"); } catch (InvalidDataException) { }
            try { await BackendProtocol.ReadLineAsync(new MemoryStream(Encoding.UTF8.GetBytes("{}")), 10); throw new CheckFailed("EOF accepted"); } catch (EndOfStreamException) { }
            try { await BackendProtocol.ReadLineAsync(new MemoryStream(new byte[] { 0xff, 10 }), 10); throw new CheckFailed("bad UTF-8 accepted"); } catch (DecoderFallbackException) { }
            var k = new FakeChild("{", true); await using var b2 = await BackendProtocol.StartAsync(new FakeLauncher(k), _ => { });
            try { await b2.ExchangeAsync("{}"); throw new CheckFailed("truncated reply accepted"); } catch (EndOfStreamException) { Is(k.Killed, "child not killed after protocol error"); }
            var s = new FakeChild("{}\n", false); var b3 = await BackendProtocol.StartAsync(new FakeLauncher(s), _ => { }); await b3.ShutdownAsync(TimeSpan.Zero); Is(s.Killed && s.Disposed, "stuck child not killed");
        });
        T("command-line quoting", () => {
            Is(WindowsCommandLine.Quote("") == "\"\"", "empty"); Is(WindowsCommandLine.Quote("a b") == "\"a b\"", "space");
            Is(WindowsCommandLine.Quote("a\"b") == "\"a\\\"b\"", "quote"); Is(WindowsCommandLine.Quote(@"C:\path\") == "\"C:\\path\\\\\"", "trailing slash");
            try { WindowsCommandLine.Quote("x\0y"); throw new CheckFailed("NUL accepted"); } catch (ArgumentException) { }
            return Task.CompletedTask;
        });
        T("Windows path rules and handle identity", () => {
            foreach (var p in new[] { @"C:\out\film.mov", @"\\server\share\out\x.mov", @"\\?\C:\out\clip.mov", @"\\?\UNC\server\share\out\x.mov" }) Is(WindowsPaths.ValidateMediaPath(p).Length > 0, "valid path refused: " + p);
            foreach (var p in new[] { @"C:\out\file.mov:stream", @"\\.\PhysicalDrive0", @"C:\out\CON.txt", @"C:\out\x.", @"C:\out\x ", @"C:\out\..\x", @"C:relative", @"\\?\GLOBALROOT\Device\HarddiskVolume1\file" }) {
                bool denied = false; try { WindowsPaths.ValidateMediaPath(p); } catch (ArgumentException) { denied = true; } Is(denied, "unsafe path accepted: " + p);
            }
            Is(WindowsPaths.CanonicalInside(@"\Device\Volume1\out\sub\x", @"\Device\Volume1\out"), "inside"); // case rules are the file authority's to decide, not asserted here
            Is(!WindowsPaths.CanonicalInside(@"\Device\Volume1\out2\x", @"\Device\Volume1\out") && !WindowsPaths.CanonicalInside(@"\Device\Volume2\out\x", @"\Device\Volume1\out") && !WindowsPaths.CanonicalInside(@"\Device\Volume1\out", @"\Device\Volume1\out"), "containment boundary");
            var a = new WinFileInformation { VolumeSerial = 1, IndexHigh = 2, IndexLow = 3 }; var b = a; Is(WindowsPaths.SameIdentity(a, b), "same identity"); b.IndexLow++; Is(!WindowsPaths.SameIdentity(a, b), "different index"); b = a; b.VolumeSerial++; Is(!WindowsPaths.SameIdentity(a, b), "different volume");
            return Task.CompletedTask;
        });
        T("Win32 structure sizes (64-bit)", () => {
            Is(IntPtr.Size == 8, "not a 64-bit process");
            (string, int, int)[] sizes = { ("WinFileTime", Marshal.SizeOf<WinFileTime>(), 8), ("WinFileInformation", Marshal.SizeOf<WinFileInformation>(), 52), ("WinSecurityAttributes", Marshal.SizeOf<WinSecurityAttributes>(), 24),
                ("WinStartupInfo", Marshal.SizeOf<WinStartupInfo>(), 104), ("WinStartupInfoEx", Marshal.SizeOf<WinStartupInfoEx>(), 112), ("WinProcessInformation", Marshal.SizeOf<WinProcessInformation>(), 24), ("WinJobExtendedLimits", Marshal.SizeOf<WinJobExtendedLimits>(), 144) };
            foreach (var (n, got, want) in sizes) Is(got == want, $"{n} is {got}, expected {want}");
            Is(Marshal.OffsetOf<WinStartupInfoEx>("Attributes").ToInt32() == 104, "attribute list offset");
            return Task.CompletedTask;
        });
        return l;
    }
}

internal sealed class FakeFs : IFileAuthority {
    public string Canonical(string path) => path.Equals(@"C:\out\junction\secret", StringComparison.OrdinalIgnoreCase) ? @"D:\secret" : path;
    public bool Directory(string path) => !path.Equals(@"C:\missing", StringComparison.OrdinalIgnoreCase); public bool Writable(string path) => !path.Equals(@"C:\ro", StringComparison.OrdinalIgnoreCase); public bool RegularFile(string path) => true;
}
internal sealed class FakeLauncher(FakeChild? child) : IProcessLauncher {
    public Task<IChildProcess> LaunchAsync(CancellationToken cancellation) => child is null ? throw new InvalidOperationException("launch failed") : Task.FromResult<IChildProcess>(child);
}
internal sealed class FakeChild(string response, bool exits) : IChildProcess {
    public bool Killed, Disposed;
    public Stream Stdin { get; } = new MemoryStream();
    public Stream Stdout { get; } = new MemoryStream(Encoding.UTF8.GetBytes(response));
    public Stream Stderr { get; } = new MemoryStream();
    public Task<bool> WaitAsync(TimeSpan timeout) => Task.FromResult(exits);
    public void KillTree() => Killed = true;
    public async ValueTask DisposeAsync() { Disposed = true; await Stdout.DisposeAsync(); await Stderr.DisposeAsync(); }
}
internal sealed class FakeMedia : IMediaFileAuthority {
    public bool SwapOutside, Reparse, Regular = true; public int Size = 1; public FakeMediaHandle? Last;
    public string Canonical(string path) => path; public bool Directory(string path) => true; public bool Writable(string path) => true; public bool RegularFile(string path) => true;
    public IMediaRoot OpenMediaRoot(string root) => new FakeMediaRoot();
    public IMediaHandle OpenMediaFile(string path) => Last = new FakeMediaHandle(!SwapOutside, Reparse, Regular, Size);
}
internal sealed class FakeMediaRoot : IMediaRoot { public bool Disposed; public void Dispose() => Disposed = true; }
internal sealed class FakeMediaHandle(bool inside, bool reparse, bool regular, int size) : IMediaHandle {
    public bool Disposed, StreamOpened;
    public bool RegularFile => regular; public bool ReparsePoint => reparse; public bool HasAncestor(IMediaRoot root) => inside;
    public Stream OpenStream() { StreamOpened = true; var b = new byte[size]; b[0] = 42; return new MemoryStream(b); }
    public void Dispose() => Disposed = true;
}
