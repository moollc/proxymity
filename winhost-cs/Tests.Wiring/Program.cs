using System.Text.Json;
using System.Text.Json.Nodes;
using ProxymityHost.Core;
using ProxymityHost.Wiring;

// Wiring tests: argument parsing, page refusal, origin, geometry, message routing on a fake WebView surface,
// shutdown order, media gate, self-test runner. Names are what the mutation runs report.
var checks = new List<(string, Func<Task>)>();
void Test(string name, Func<Task> f) => checks.Add((name, f));
void Sync(string name, Action f) => checks.Add((name, () => { f(); return Task.CompletedTask; }));
void Assert(bool value, string what = "assertion failed") { if (!value) throw new Exception(what); }

const string ExeDir = @"C:\Proxymity\app\native";
string[] GoodArgs() => new[] { @"C:\Python311\python.exe", @"C:\Proxymity\app\native\backend_prod.py", @"C:\Proxymity\app\native\Proxymity-page.html", @"C:\Proxymity\data" };

// ---- arguments and page refusal -------------------------------------------------------------
Sync("args: --selftest alone", () => { Assert(HostArgs.Parse(new[] { "--selftest" }, ExeDir).Mode == RunMode.SelfTest); Assert(HostArgs.Parse(new[] { "--selftest", "x" }, ExeDir).Mode == RunMode.Refused); });
Sync("args: four absolute paths run", () => { var o = HostArgs.Parse(GoodArgs(), ExeDir); Assert(o.Mode == RunMode.Run && o.Page == @"C:\Proxymity\app\native\Proxymity-page.html" && o.DataDir == @"C:\Proxymity\data" && o.Origin == PageOriginKind.Scheme); });
Sync("args: wrong count, unknown option, bad kinds refused", () => {
    Assert(HostArgs.Parse(Array.Empty<string>(), ExeDir).Mode == RunMode.Refused);
    Assert(HostArgs.Parse(GoodArgs().Take(3).ToArray(), ExeDir).Mode == RunMode.Refused);
    Assert(HostArgs.Parse(GoodArgs().Append("--evil").ToArray(), ExeDir).Mode == RunMode.Refused);
    var a = GoodArgs(); a[0] = @"C:\Python311\python.bat"; Assert(HostArgs.Parse(a, ExeDir).Mode == RunMode.Refused, "python must be .exe");
    a = GoodArgs(); a[1] = @"C:\Proxymity\app\native\backend_prod.exe"; Assert(HostArgs.Parse(a, ExeDir).Mode == RunMode.Refused, "backend must be .py");
    foreach (var bad in new[] { @"python.exe", @"..\python.exe", @"C:\Python311\..\python.exe", @"C:\Python311\python.exe:ads", @"\\?\C:\Python311\python.exe", @"C:\Pyth*n\python.exe" }) { a = GoodArgs(); a[0] = bad; Assert(HostArgs.Parse(a, ExeDir).Mode == RunMode.Refused, "accepted " + bad); }
});
Sync("page-path refusal: only Proxymity-page.html next to the program", () => {
    foreach (var bad in new[] { @"C:\Proxymity\app\native\evil.html", @"C:\Temp\Proxymity-page.html", @"C:\Proxymity\app\native\sub\Proxymity-page.html", @"C:\Proxymity\app\Proxymity-page.html", @"\\server\share\app\native\Proxymity-page.html", @"C:\Proxymity\app\native\Proxymity-page.html.txt", @"C:\Proxymity\app\native\Proxymity-page.html:evil" }) {
        var a = GoodArgs(); a[2] = bad; var o = HostArgs.Parse(a, ExeDir); Assert(o.Mode == RunMode.Refused, "accepted page " + bad); }
    var ok = GoodArgs(); ok[2] = @"c:\proxymity\APP\NATIVE\proxymity-PAGE.html"; Assert(HostArgs.Parse(ok, ExeDir).Mode == RunMode.Refused, "case-only page collision accepted");
    Assert(HostArgs.Parse(GoodArgs(), @"C:\Proxymity").Mode == RunMode.Run, "page in app\\native below the exe folder refused");
    Assert(HostArgs.Parse(GoodArgs(), @"D:\Elsewhere").Mode == RunMode.Refused, "page from another install accepted");
    Assert(HostArgs.OwnPage(@"C:\Proxymity\app\native\Proxymity-page.html", @"C:\Proxymity\app\native"));
    Assert(!HostArgs.OwnPage(@"C:\x\Proxymity-page.html", @"C:\Proxymity\app\native"));
});
Sync("args: --page-origin override", () => {
    Assert(HostArgs.Parse(GoodArgs().Prepend("--page-origin=file").ToArray(), ExeDir).Origin == PageOriginKind.File);
    Assert(HostArgs.Parse(GoodArgs().Prepend("--page-origin=scheme").ToArray(), ExeDir).Origin == PageOriginKind.Scheme);
    Assert(HostArgs.Parse(GoodArgs().Prepend("--page-origin=bogus").ToArray(), ExeDir).Mode == RunMode.Refused);
});
Sync("path text: normalize, parent, verbatim", () => {
    Assert(WinPathLite.Normalize("C:/a//b/") == @"C:\a\b"); Assert(WinPathLite.Normalize(@"C:\") == @"C:\");
    foreach (var bad in new[] { "", "a", @"C:a", @"\\?\C:\a", @"\\.\x", @"\\host", @"\\\host\s", @"C:\a\..\b", "C:\\a\0" }) Assert(WinPathLite.Normalize(bad) is null, "accepted " + bad);
    Assert(WinPathLite.Parent(@"C:\a\b") == @"C:\a" && WinPathLite.Parent(@"C:\a") == @"C:\" && WinPathLite.Parent(@"C:\") is null);
    Assert(WinPathLite.StripVerbatim(@"\\?\C:\a") == @"C:\a" && WinPathLite.StripVerbatim(@"\\?\UNC\h\s\a") == @"\\h\s\a");
});

Sync("owned process requires a job snapshot taken after open, and creation time",()=>{var now=DateTime.UtcNow;Assert(OwnedProcessPolicy.IsVerified(17,now,now.AddSeconds(-1),new[]{17}));Assert(!OwnedProcessPolicy.IsVerified(17,now,now.AddSeconds(-1),new[]{18}));Assert(!OwnedProcessPolicy.IsVerified(17,now,now.AddSeconds(-1),Array.Empty<int>()));Assert(!OwnedProcessPolicy.IsVerified(17,now.AddSeconds(-2),now.AddSeconds(-1),new[]{17}));Assert(!OwnedProcessPolicy.IsVerified(18,now,now.AddSeconds(-1),new[]{17}));});
Sync("page trust checks opened handle and exact final path",()=>{var fs=new FakePageAuthority();using(var p=PageTrust.Open(fs,@"C:\Proxymity",@"C:\Proxymity\Proxymity-page.html",64)){Assert(p.Bytes.SequenceEqual(new byte[]{1,2,3}));Assert(!fs.RootDisposed && !fs.StreamDisposed);}Assert(fs.RootDisposed && fs.StreamDisposed);foreach(var mode in new[]{"escape","reparse","case","unverified"}){fs=new FakePageAuthority{Mode=mode};bool refused=false;try{using var p=PageTrust.Open(fs,@"C:\Proxymity",@"C:\Proxymity\Proxymity-page.html",64);}catch(IOException){refused=true;}Assert(refused && fs.RootDisposed);}});
Sync("install ACL rejects untrusted writers",()=>{const string me="S-1-5-21-user",other="S-1-5-21-other";Assert(AclWritePolicy.Safe(me,me,true,new[]{new AclAce(me,true,2),new AclAce("S-1-5-18",true,2),new AclAce(other,true,1)}));Assert(!AclWritePolicy.Safe(me,me,true,new[]{new AclAce(other,true,2)}));Assert(!AclWritePolicy.Safe(other,me,true,Array.Empty<AclAce>()));Assert(!AclWritePolicy.Safe(me,me,false,Array.Empty<AclAce>()));});
// ---- W2K (R3 items 2, 4, 5) ------------------------------------------------------------------
const string PageName="Proxymity-page.html";
const string AclData=@"C:\Users\u\AppData\Local\Proxymity\data";
bool Refuses(FakePageAuthority f,string root,string page){try{using var p=PageTrust.Open(f,root,page,64);return false;}catch(IOException){return f.RootDisposed;}}
Sync("page trust: the file system's spelling decides, the typed case and 8.3 spelling do not",()=>{
    var fs=new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\"+PageName};
    using(var p=PageTrust.Open(fs,@"c:\proxymity",@"c:\proxymity\"+PageName,64))Assert(p.FinalPath==@"C:\Proxymity\"+PageName,"final path not used");
    fs=new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\"+PageName};fs.Short[@"C:\PROXYM~1\"+PageName]=@"C:\Proxymity\"+PageName;
    using(var p=PageTrust.Open(fs,@"C:\PROXYM~1",@"C:\PROXYM~1\"+PageName,64))Assert(p.Bytes.Length==3,"8.3 spelling refused");
    fs=new FakePageAuthority{PageFinal=@"\\?\C:\Users\alice\AppData\Local\Proxymity\app\native\"+PageName,RootFinal=@"\\?\C:\Users\alice\AppData\Local\Proxymity\app\native"};
    using(var p=PageTrust.Open(fs,@"c:\users\alice\appdata\local\proxymity\app\native",@"c:\users\alice\appdata\local\proxymity\app\native\"+PageName,64))Assert(true);
});
Sync("page trust: junction, alias folder, case sibling, subfolder and hard link are refused",()=>{
    // a junction at the page folder: the root handle and the page handle both follow it, the typed path does not match
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\D:\evil\"+PageName,RootFinal=@"\\?\D:\evil"},@"C:\Proxymity\app\native",@"C:\Proxymity\app\native\"+PageName),"junction accepted");
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\proxymity-page.html"},@"C:\Proxymity",@"C:\Proxymity\"+PageName),"case sibling accepted");
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\sub\"+PageName},@"C:\Proxymity",@"C:\Proxymity\sub\"+PageName),"page below the root folder accepted");
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\"+PageName,Links=2},@"C:\Proxymity",@"C:\Proxymity\"+PageName),"hard-linked page accepted");
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\"+PageName,RootFinal=@"\\?\C:\Other"},@"C:\Proxymity",@"C:\Proxymity\"+PageName),"page outside the root handle's folder accepted");
    Assert(Refuses(new FakePageAuthority{PageFinal=@"\\?\C:\Proxymity\other.html"},@"C:\Proxymity",@"C:\Proxymity\"+PageName),"other file name accepted");
});
Sync("args: folder spelling may differ in case, the file name may not",()=>{
    var ok=GoodArgs();ok[2]=@"c:\proxymity\APP\NATIVE\"+PageName;Assert(HostArgs.Parse(ok,ExeDir).Mode==RunMode.Run,"case-different folder refused at start");
    var bad=GoodArgs();bad[2]=@"C:\Proxymity\app\native\proxymity-page.html";Assert(HostArgs.Parse(bad,ExeDir).Mode==RunMode.Refused,"case-different file name accepted");
    bad[2]=@"C:\Proxymity\app\other\"+PageName;Assert(HostArgs.Parse(bad,ExeDir).Mode==RunMode.Refused);
});
Sync("install root: the exe folder's grandparent when the exe is at app\\native",()=>{
    Assert(InstallLayout.Root(@"C:\Proxymity\app\native")==@"C:\Proxymity");Assert(InstallLayout.Root(@"C:\Proxymity\APP\Native\")==@"C:\Proxymity");
    Assert(InstallLayout.Root(@"C:\fixture")==@"C:\fixture");Assert(InstallLayout.Root(@"C:\Proxymity\native")==@"C:\Proxymity\native");Assert(InstallLayout.Root(@"C:\Proxymity\app")==@"C:\Proxymity\app");
});
FakeAcl AclWorld(){var a=new FakeAcl();foreach(var p in new[]{@"C:\Proxymity",@"C:\Proxymity\app",@"C:\Proxymity\app\native",@"C:\Proxymity\app\native\"+PageName,AclData})a.Existing.Add(p);return a;}
Sync("install ACL: prefix, app, app\\native, page and data folder are all read before the page is trusted",()=>{
    var a=AclWorld();var r=InstallAclCheck.Run(a,@"C:\Proxymity\app\native",AclData);Assert(r.Status==CheckStatus.Pass,r.Detail);
    foreach(var p in a.Existing)Assert(a.Reads.Contains(p,StringComparer.OrdinalIgnoreCase),"not checked: "+p);
    Assert(a.Reads.Count==5,"unexpected reads: "+string.Join(";",a.Reads));
});
Sync("install ACL: a hostile explicit ACE on any of them stops startup",()=>{
    foreach(var target in AclWorld().Existing) foreach(var mask in new uint[]{0x2,0x1F01FF,0x10000000}) {
        var a=AclWorld();a.Overrides[target]=FakeAcl.WithEntry(new AclAce(FakeAcl.Other,true,mask));
        var r=InstallAclCheck.Run(a,@"C:\Proxymity\app\native",AclData);Assert(r.Status==CheckStatus.Fail,"hostile ACE accepted on "+target);
    }
    var o=AclWorld();o.Overrides[@"C:\Proxymity\app"]=new AclInfo(FakeAcl.Other,true,Array.Empty<AclAce>());Assert(InstallAclCheck.Run(o,@"C:\Proxymity\app\native",AclData).Status==CheckStatus.Fail,"untrusted owner accepted");
    var t=AclWorld();t.Throw=true;Assert(InstallAclCheck.Run(t,@"C:\Proxymity\app\native",AclData).Status==CheckStatus.Fail,"unreadable ACL accepted");
    var f=AclWorld();f.Existing.Remove(@"C:\Proxymity\app");Assert(InstallAclCheck.Run(f,@"C:\Proxymity\app\native",AclData).Status==CheckStatus.Pass,"a missing optional folder stopped startup");
});
Sync("install ACL: the fixture layout (exe folder is the root) is checked the same way",()=>{
    var a=new FakeAcl();a.Existing.Add(@"C:\fix");a.Existing.Add(@"C:\fix\"+PageName);a.Existing.Add(@"C:\fix\data");
    Assert(InstallAclCheck.Run(a,@"C:\fix",@"C:\fix\data").Status==CheckStatus.Pass);Assert(a.Reads.Count==3);
    a.Overrides[@"C:\fix\data"]=FakeAcl.WithEntry(new AclAce(FakeAcl.Other,true,0x2));Assert(InstallAclCheck.Run(a,@"C:\fix",@"C:\fix\data").Status==CheckStatus.Fail);
});
Sync("ACL policy: every modifying right is refused for others, read rights are not, odd ACE kinds are refused",()=>{
    const string me="S-1-5-21-me",other="S-1-5-21-other";
    foreach(var bit in new uint[]{0x2,0x4,0x10,0x40,0x100,0x10000,0x40000,0x80000,0x10000000,0x40000000})
        Assert(!AclWritePolicy.Safe(me,me,true,new[]{new AclAce(other,true,bit)}),"modifying right 0x"+bit.ToString("X")+" accepted");
    foreach(var mask in new uint[]{0x1,0x8,0x20,0x80,0x20000,0x100000,0x1200A9,0x80000000,0x20000000})
        Assert(AclWritePolicy.Safe(me,me,true,new[]{new AclAce(other,true,mask)}),"read-only mask 0x"+mask.ToString("X")+" refused");
    Assert(AclWritePolicy.Safe(me,me,true,new[]{new AclAce(other,false,0x1F01FF)}),"a deny ACE refused");
    Assert(!AclWritePolicy.Safe(me,me,true,new[]{new AclAce("",false,0,false)}),"a non-common ACE accepted");
    Assert(!AclWritePolicy.Safe(me,me,true,new[]{new AclAce(me,true,1),new AclAce("S-1-5-18",true,0x1F01FF,false)}),"a non-common ACE of a trusted SID accepted");
});
Sync("browser main renderer exit stops backend",()=>{Assert(BrowserFailurePolicy.Critical("RenderProcessExited"));Assert(BrowserFailurePolicy.Critical("BrowserProcessExited"));Assert(BrowserFailurePolicy.Critical("RenderProcessUnresponsive"));Assert(!BrowserFailurePolicy.Critical("FrameRenderProcessExited"));});
Sync("frame probe needs observed blocked frame on each run",()=>{Assert(FrameProbe.Passed(true,true,true,true,false));Assert(!FrameProbe.Passed(true,true,false,true,false));Assert(!FrameProbe.Passed(true,true,true,false,false));Assert(!FrameProbe.Passed(true,true,true,true,true));});
Sync("resources deny network and invalid methods",()=>{var p=OriginPolicy.Plan(PageOriginKind.Scheme,@"C:\Proxymity\Proxymity-page.html");var media="proxymedia://p"+new string('a',24);Assert(SchemeRouter.Route("https://evil.example/x","GET",p)==RouteKind.Refuse);Assert(SchemeRouter.Route(media,"POST",p)==RouteKind.MethodNotAllowed);Assert(SchemeRouter.Route(media,"HEAD",p)==RouteKind.Media);Assert(SchemeRouter.Route(p.PageUrl,"HEAD",p)==RouteKind.Page);});
Sync("source and report failure are fail closed",()=>{Assert(CompletionPolicy.StartPage(true,"file:///page","file:///page"));Assert(!CompletionPolicy.StartPage(true,"https://evil","file:///page"));Assert(!CompletionPolicy.StartPage(false,"file:///page","file:///page"));Assert(CompletionPolicy.SelfTestExit(0,true)==0);Assert(CompletionPolicy.SelfTestExit(0,false)!=0);Assert(CompletionPolicy.SelfTestExit(1,true)!=0);});
// ---- origin ---------------------------------------------------------------------------------
Sync("origin: constant defaults to Scheme", () => Assert(PageOriginSetting.PageOrigin == PageOriginKind.Scheme));
Sync("origin: Scheme plan serves the page from the registered scheme", () => {
    var p = OriginPolicy.Plan(PageOriginKind.Scheme, @"C:\Proxymity\app\native\Proxymity-page.html");
    Assert(p.HostServesPage && p.PageUrl == "proxymedia://app/Proxymity-page.html", p.PageUrl);
    Assert(Authority.MediaId(p.PageUrl) is null, "page URL looks like a media id");
});
Sync("origin: File plan uses a file URL", () => {
    var p = OriginPolicy.Plan(PageOriginKind.File, @"C:\Pro xymity\app\native\Proxymity-page.html");
    Assert(!p.HostServesPage && p.PageUrl == "file:///C:/Pro%20xymity/app/native/Proxymity-page.html", p.PageUrl);
});
Sync("origin: media protection identical in both variants", () => {
    foreach (var kind in new[] { PageOriginKind.Scheme, PageOriginKind.File }) {
        var plan = OriginPolicy.Plan(kind, @"C:\Proxymity\app\native\Proxymity-page.html"); string id = "proxymedia://p" + new string('a', 24);
        Assert(SchemeRouter.Route(id, "GET", plan) == RouteKind.Media);
        Assert(SchemeRouter.Route(id + "/", "GET", plan) == RouteKind.Media);
        foreach (var bad in new[] { id + "/x", id + "//", id + "\n", id + "/\n", id + "?q", "proxymedia://app/other.html", "proxymedia://app/", "proxymedia://p" + new string('A', 24), "proxymedia://p" + new string('a', 23) }) Assert(SchemeRouter.Route(bad, "GET", plan) == RouteKind.Refuse, kind + " routed " + bad);
    }
    Assert(SchemeRouter.Route("proxymedia://app/Proxymity-page.html", "GET", OriginPolicy.Plan(PageOriginKind.Scheme, @"C:\a\Proxymity-page.html")) == RouteKind.Page);
    Assert(SchemeRouter.Route("proxymedia://app/Proxymity-page.html", "POST", OriginPolicy.Plan(PageOriginKind.Scheme, @"C:\a\Proxymity-page.html")) == RouteKind.MethodNotAllowed);
    Assert(SchemeRouter.Route("proxymedia://app/Proxymity-page.html", "GET", OriginPolicy.Plan(PageOriginKind.File, @"C:\a\Proxymity-page.html")) == RouteKind.Refuse, "File variant must not serve a page");
    var filePlan = OriginPolicy.Plan(PageOriginKind.File, @"C:\a\Proxymity-page.html"); Assert(SchemeRouter.Route(filePlan.PageUrl, "GET", filePlan) == RouteKind.Page, "verified file page refused");
});

// ---- geometry -------------------------------------------------------------------------------
var primary = new MonitorInfo(new Rect(0, 0, 1920, 1040), 96, true);
var right = new MonitorInfo(new Rect(1920, 0, 1920, 1040), 96, false);
var left = new MonitorInfo(new Rect(-1920, 0, 1920, 1040), 96, false);
Sync("geometry: no saved state centres the default size", () => { var p = Geometry.Place(null, new[] { primary }); Assert(p.Bounds == new Rect(360, 133, 1200, 774) && !p.Maximized, p.Bounds.ToString()); });
Sync("geometry: saved window on a present monitor is kept", () => Assert(Geometry.Place(new(2000, 100, 1000, 700, false, 96), new[] { primary, right }).Bounds == new Rect(2000, 100, 1000, 700)));
Sync("geometry: disconnected monitor falls back to the primary, centred", () => Assert(Geometry.Place(new(2000, 100, 1000, 700, false, 96), new[] { primary }).Bounds == new Rect(460, 170, 1000, 700)));
Sync("geometry: fully off-screen window comes back", () => Assert(Geometry.Place(new(-5000, -4000, 1000, 700, false, 96), new[] { primary }).Bounds == new Rect(460, 170, 1000, 700)));
Sync("geometry: partly off the edge is clamped inside the work area", () => Assert(Geometry.Place(new(1800, 900, 1000, 700, false, 96), new[] { primary }).Bounds == new Rect(920, 340, 1000, 700)));
Sync("geometry: minimum size enforced", () => Assert(Geometry.Place(new(100, 100, 300, 200, false, 96), new[] { primary }).Bounds == new Rect(100, 100, 960, 614)));
Sync("geometry: never larger than the work area", () => Assert(Geometry.Place(new(0, 0, 4000, 3000, false, 96), new[] { primary }).Bounds == new Rect(0, 0, 1920, 1040)));
Sync("geometry: work area smaller than the minimum wins", () => Assert(Geometry.Place(null, new[] { new MonitorInfo(new Rect(0, 0, 800, 600), 96, true) }).Bounds == new Rect(0, 0, 800, 600)));
Sync("geometry: DPI change scales the saved size", () => {
    var hi = new MonitorInfo(new Rect(0, 0, 2560, 1400), 144, true);
    Assert(Geometry.Place(new(100, 100, 1200, 774, false, 96), new[] { hi }).Bounds == new Rect(100, 100, 1800, 1161));
    Assert(Geometry.Place(new(100, 100, 400, 300, false, 144), new[] { hi }).Bounds == new Rect(100, 100, 1440, 921), "minimum not scaled to 144 dpi");
    Assert(Geometry.Place(null, new[] { hi }).Bounds.Width == 1800, "default size not scaled");
});
Sync("geometry: monitor left of the primary (negative coordinates)", () => Assert(Geometry.Place(new(-1500, 50, 1000, 700, false, 96), new[] { primary, left }).Bounds == new Rect(-1500, 50, 1000, 700)));
Sync("geometry: invalid saved data gives the default; maximized passes through", () => {
    Assert(Geometry.Place(new(0, 0, 0, 500, false, 96), new[] { primary }).Bounds == new Rect(360, 133, 1200, 774));
    Assert(Geometry.Place(new(10, 10, 1000, 700, true, 96), new[] { primary }).Maximized);
    Assert(Geometry.Place(null, Array.Empty<MonitorInfo>()).Bounds.Width > 0, "no monitors");
});
Sync("geometry: JSON round trip and junk refused", () => {
    var s = new SavedWindow(10, 20, 1000, 700, true, 120); Assert(Geometry.Parse(Geometry.Serialize(s)) == s);
    foreach (var junk in new[] { "", "[]", "{", "{\"x\":\"a\"}", "{\"x\":1,\"y\":1,\"width\":-5,\"height\":5}", "{\"x\":1,\"y\":1,\"width\":99999,\"height\":5}", new string(' ', 5000) }) Assert(Geometry.Parse(junk) is null, "accepted " + junk.Length);
    Assert(Geometry.Parse("{\"x\":1,\"y\":2,\"width\":900,\"height\":600}") is { Dpi: 96, Maximized: false });
});

// ---- message routing on a fake WebView surface -----------------------------------------------
const string PageUrl = "proxymedia://app/Proxymity-page.html";
string Req(string action = "state", string id = "request-123", string token = "secret") => new JsonObject { ["token"] = token, ["request"] = new JsonObject { ["id"] = id, ["action"] = action, ["payload"] = new JsonObject() } }.ToJsonString();
(FakeSurface, List<string>, List<(string, bool)>) Wire(Func<string, bool, Task<JsonObject?>>? dispatch = null) {
    var log = new List<string>(); var calls = new List<(string, bool)>();
    var router = new MessageRouter(PageUrl, dispatch ?? ((j, m) => { calls.Add((j, m)); return Task.FromResult<JsonObject?>(new JsonObject { ["ok"] = true }); }), log.Add);
    var s = new FakeSurface(); SurfaceBinder.Attach(s, PageUrl, router, log.Add); return (s, log, calls);
}
Test("routing: top-level page message is dispatched as main frame and replied", async () => {
    var (s, _, calls) = Wire(); await s.Send(new(MessageOrigin.TopLevel, PageUrl, "{\"a\":1}"));
    Assert(calls.Count == 1 && calls[0] == ("{\"a\":1}", true) && s.Replies.Count == 1 && s.Replies[0] == "{\"ok\":true}");
});
Test("routing: subframe message is never dispatched", async () => {
    var (s, log, calls) = Wire(); await s.Send(new(MessageOrigin.Frame, PageUrl, "{}"));
    Assert(calls.Count == 0 && s.Replies.Count == 0, "frame message reached the bridge"); Assert(log.Any(x => x.Contains("frame")));
});
Test("routing: message from another source is never dispatched", async () => {
    var (s, log, calls) = Wire();
    foreach (var src in new[] { "https://evil.example/", "proxymedia://app/Other.html", "proxymedia://app/Proxymity-page.html#x", "PROXYMEDIA://app/Proxymity-page.html", "", "about:blank" }) await s.Send(new(MessageOrigin.TopLevel, src, "{}"));
    Assert(calls.Count == 0 && s.Replies.Count == 0, "foreign message reached the bridge"); Assert(log.Count == 6);
});
Test("routing: log text from the page is cleaned", async () => { var (s, log, _) = Wire(); await s.Send(new(MessageOrigin.TopLevel, "x\r\nFAKE LOG LINE" + new string('y', 500), "{}")); Assert(log.Single().Split('\n').Length == 1 && log.Single().Length < 400); });
Test("routing: dispatch exception gives no reply and a log line", async () => {
    var (s, log, _) = Wire((_, _) => throw new InvalidOperationException("boom")); await s.Send(new(MessageOrigin.TopLevel, PageUrl, "{}")); Assert(s.Replies.Count == 0 && log.Contains("Bridge request failed"));
});
Test("routing: null from the bridge posts nothing", async () => { var (s, _, _) = Wire((_, _) => Task.FromResult<JsonObject?>(null)); await s.Send(new(MessageOrigin.TopLevel, PageUrl, "{}")); Assert(s.Replies.Count == 0); });
Sync("routing: navigation policy", () => {
    var (s, log, _) = Wire();
    Assert(!s.Navigate(PageUrl, true).Cancel, "page refused"); Assert(s.Navigate("https://evil.example/", true).Cancel); Assert(s.Navigate(PageUrl, false).Cancel, "page as subframe");
    Assert(!s.Navigate("about:blank", false).Cancel); Assert(s.Navigate("about:blank", true).Cancel); Assert(s.Navigate("file:///C:/x", false).Cancel); Assert(log.Count == 4);
});
Test("routing: real Authority end to end through the surface", async () => {
    var log = new List<string>(); var sent = new List<JsonObject>();
    var auth = new Authority("secret", @"C:\runs", new FakeFs(), e => { sent.Add((JsonObject)e.DeepClone()); return Task.FromResult(new JsonObject { ["ok"] = true }); }, _ => Task.FromResult<string?>(null), _ => { });
    var s = new FakeSurface(); SurfaceBinder.Attach(s, PageUrl, new MessageRouter(PageUrl, auth.Dispatch, log.Add), log.Add);
    await s.Send(new(MessageOrigin.TopLevel, PageUrl, Req())); Assert(s.Replies.Count == 1 && JsonNode.Parse(s.Replies[0])!["ok"]!.GetValue<bool>() && sent.Count == 1);
    await s.Send(new(MessageOrigin.TopLevel, PageUrl, Req(token: "wrong"))); Assert(s.Replies.Count == 1 && sent.Count == 1, "wrong token answered");
    await s.Send(new(MessageOrigin.Frame, PageUrl, Req())); await s.Send(new(MessageOrigin.TopLevel, "https://evil/", Req())); Assert(s.Replies.Count == 1 && sent.Count == 1, "untrusted sender answered");
});

// ---- shutdown --------------------------------------------------------------------------------
(ShutdownCoordinator, List<string>) Shut(Func<TimeSpan, Task>? end = null, Action? stop = null, Action? kill = null, TimeSpan? limit = null) {
    var ev = new List<string>();
    var c = new ShutdownCoordinator(() => { ev.Add("stop"); stop?.Invoke(); }, async g => { ev.Add("end"); await (end?.Invoke(g) ?? Task.CompletedTask); }, () => { ev.Add("kill"); kill?.Invoke(); }, () => ev.Add("cleanup"), m => { }, TimeSpan.FromMilliseconds(10), limit ?? TimeSpan.FromMilliseconds(200));
    return (c, ev);
}
Test("shutdown order: stop accepting, end backend, cleanup", async () => { var (c, ev) = Shut(); await c.BeginAsync("window closed"); Assert(string.Join(",", ev) == "stop,end,cleanup", string.Join(",", ev)); });
Test("shutdown ends the child tree when the graceful end throws", async () => { var (c, ev) = Shut(end: _ => throw new IOException("pipe")); await c.BeginAsync("x"); Assert(string.Join(",", ev) == "stop,end,kill,cleanup", string.Join(",", ev)); });
Test("shutdown ends the child tree when the backend hangs", async () => { var (c, ev) = Shut(end: _ => new TaskCompletionSource().Task, limit: TimeSpan.FromMilliseconds(50)); await c.BeginAsync("x"); Assert(ev.Contains("kill") && ev.Last() == "cleanup", string.Join(",", ev)); });
Test("shutdown ends the child tree even when stop-accepting fails", async () => { var (c, ev) = Shut(stop: () => throw new InvalidOperationException()); await c.BeginAsync("x"); Assert(ev.Contains("end") && ev.Contains("cleanup")); });
Test("shutdown runs once", async () => { var (c, ev) = Shut(); var a = c.BeginAsync("a"); var b = c.BeginAsync("b"); await Task.WhenAll(a, b); Assert(ReferenceEquals(a, b) && ev.Count(x => x == "end") == 1 && c.Started); });
Sync("emergency: stops accepting and kills the tree without waiting", () => { var (c, ev) = Shut(); c.Emergency("unhandled"); Assert(string.Join(",", ev) == "stop,kill"); var (c2, ev2) = Shut(kill: () => throw new InvalidOperationException()); c2.Emergency("x"); Assert(ev2.Contains("kill")); });
Test("tracking launcher kills the launched child", async () => { var child = new FakeChild("{}\n", false); var t = new TrackingLauncher(new FakeLauncher(child)); Assert(t.Current is null); t.KillTree(); await t.LaunchAsync(default); t.KillTree(); Assert(child.Killed && ReferenceEquals(t.Current, child)); });

// ---- media gate ------------------------------------------------------------------------------
string Media() => "proxymedia://p" + new string('b', 24);
Test("media gate: no grant is a 403, a grant serves, clear refuses again", async () => {
    var fake = new FakeMedia(); using var gate = new MediaGate(fake, _ => Task.FromResult(new JsonObject { ["ok"] = true, ["path"] = "candidate" }), _ => { });
    Assert((await gate.RespondAsync(Media(), null)).Status == 403 && !gate.HasRoot);
    gate.SetRoot("root"); var r = await gate.RespondAsync(Media(), "bytes=0-0"); Assert(r.Status == 206 && gate.HasRoot); r.Body.Dispose();
    gate.ClearRoot(); Assert((await gate.RespondAsync(Media(), null)).Status == 403);
});
Test("media gate: swapping the root keeps an in-flight request alive, then releases the old root", async () => {
    var released = new List<FakeMediaRoot>(); var hold = new TaskCompletionSource<JsonObject>();
    var fake = new RootTrackingMedia(released); using var gate = new MediaGate(fake, _ => hold.Task, _ => { });
    gate.SetRoot("one"); var inflight = gate.RespondAsync(Media(), null); await Task.Delay(20);
    gate.SetRoot("two"); Assert(released.Count == 2 && !released[0].Disposed, "old root closed under a request");
    hold.SetResult(new JsonObject { ["ok"] = true, ["path"] = "candidate" }); var r = await inflight; r.Body.Dispose(); await Task.Delay(20);
    Assert(released[0].Disposed && !released[1].Disposed, "old root not released after the request");
});
Test("media gate: a refused root leaves no root", async () => {
    using var gate = new MediaGate(new ThrowingMedia(), _ => Task.FromResult(new JsonObject()), _ => { }); gate.SetRoot("x"); Assert(!gate.HasRoot && (await gate.RespondAsync(Media(), null)).Status == 403);
});

// ---- self-test runner and the Core checks on fakes ---------------------------------------------
SelfCheck C(string n, Func<Task<CheckOutcome>> f, bool win = false) => new(n, f, win);
Test("selftest runner: pass, fail, throw, timeout, skip and exit code", async () => {
    var r = await SelfTestRunner.RunAsync(new[] { C("a", () => Task.FromResult(CheckOutcome.Pass("fine"))), C("b", () => Task.FromResult(CheckOutcome.Fail("bad"))), C("c", () => throw new InvalidOperationException("boom")), C("d", async () => { await Task.Delay(2000); return CheckOutcome.Pass(); }), C("e", () => Task.FromResult(CheckOutcome.Pass()), win: true) }, false, TimeSpan.FromMilliseconds(100), s => s);
    Assert(r.Passed == 1 && r.Failed == 3 && r.Skipped == 1 && r.ExitCode == 1, $"{r.Passed}/{r.Failed}/{r.Skipped}");
    Assert(r.Results[2].Detail.Contains("boom") && r.Results[3].Detail.Contains("timed out"));
    var ok = await SelfTestRunner.RunAsync(new[] { C("a", () => Task.FromResult(CheckOutcome.Pass())), C("w", () => Task.FromResult(CheckOutcome.Pass()), win: true) }, false, TimeSpan.FromSeconds(1), s => s);
    Assert(ok.ExitCode == 0 && ok.Skipped == 1, "skip must be fine off Windows");
    var win = await SelfTestRunner.RunAsync(new[] { C("a", () => Task.FromResult(CheckOutcome.Pass())), C("s", () => Task.FromResult(CheckOutcome.Skip("nope"))) }, true, TimeSpan.FromSeconds(1), s => s);
    Assert(win.ExitCode == 1, "a skip on Windows must fail the run");
    var none = await SelfTestRunner.RunAsync(Array.Empty<SelfCheck>(), true, TimeSpan.FromSeconds(1), s => s); Assert(none.ExitCode == 1, "no checks must not pass");
});
Test("selftest runner: table and JSON do not leak identity", async () => {
    var scrub = Scrubber.For(new[] { (@"C:\Users\Jane Doe", "%USERPROFILE%"), ("JANE-PC", "<machine>"), ("jd", "<short>") });
    var r = await SelfTestRunner.RunAsync(new[] { C("path", () => Task.FromResult(CheckOutcome.Fail(@"missing C:\Users\Jane Doe\AppData on jane-pc jd"))) }, true, TimeSpan.FromSeconds(1), scrub);
    string table = SelfTestRunner.Table(r), json = SelfTestRunner.Json(r, new Dictionary<string, string> { ["os"] = "Windows 11" }, DateTime.UtcNow);
    Assert(!table.Contains("Jane") && !json.Contains("Jane") && !json.Contains("jane-pc") && table.Contains("%USERPROFILE%") && json.Contains("jd"), "short names are not scrubbed, the rest is");
    var d = JsonDocument.Parse(json).RootElement; Assert(d.GetProperty("summary").GetProperty("failed").GetInt32() == 1 && d.GetProperty("checks")[0].GetProperty("status").GetString() == "FAIL" && d.GetProperty("environment").GetProperty("os").GetString() == "Windows 11");
});
Test("selftest: every Core check passes on this machine", async () => {
    var r = await SelfTestRunner.RunAsync(CoreChecks.All(), OperatingSystem.IsWindows(), TimeSpan.FromSeconds(30), s => s);
    foreach (var x in r.Results.Where(x => x.Status != CheckStatus.Pass)) Console.WriteLine($"    {x.Status} {x.Name}: {x.Detail}");
    Assert(r.Results.Count >= 13 && r.Failed == 0 && r.Skipped == 0, $"{r.Passed} passed, {r.Failed} failed");
});

Test("selftest timeout waits for cancellation cleanup",async()=>{var events=new List<string>();var checks=new[]{new SelfCheck("slow",async ct=>{try{await Task.Delay(10000,ct);}finally{events.Add("cleaned");}return CheckOutcome.Pass();}),new SelfCheck("next",()=>{events.Add("next");return Task.FromResult(CheckOutcome.Pass());})};var r=await SelfTestRunner.RunAsync(checks,true,TimeSpan.FromMilliseconds(30),x=>x);Assert(r.Failed==1 && string.Join(",",events)=="cleaned,next");});
Test("emergency during shutdown still kills",async()=>{var hold=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);int kills=0;var c=new ShutdownCoordinator(()=>{},_=>hold.Task,()=>kills++,()=>{},_=>{},TimeSpan.Zero,TimeSpan.FromSeconds(2));var running=c.BeginAsync("close");EmergencyEscalation.Run(c,()=>{},"emergency");Assert(kills==1);hold.SetResult();await running;});
// ---- small helpers ----------------------------------------------------------------------------
Sync("shortcuts: Ctrl+W, Ctrl+Q, Alt+F4 only", () => {
    Assert(ShortcutMap.Decide(true, false, false, ShortcutMap.VkW) == ShortcutAction.Close && ShortcutMap.Decide(true, false, false, ShortcutMap.VkQ) == ShortcutAction.Quit && ShortcutMap.Decide(false, true, false, ShortcutMap.VkF4) == ShortcutAction.Close);
    Assert(ShortcutMap.Decide(false, false, false, ShortcutMap.VkW) == ShortcutAction.None && ShortcutMap.Decide(true, false, true, ShortcutMap.VkW) == ShortcutAction.None && ShortcutMap.Decide(true, false, false, 0x43) == ShortcutAction.None && ShortcutMap.Decide(true, true, false, ShortcutMap.VkF4) == ShortcutAction.None);
});
Sync("explorer command: reveal files, open folders, refuse odd paths", () => {
    Assert(ExplorerCommand.Build(@"\\?\C:\out\a b\clip.mov", false, @"C:\Windows") == (@"C:\Windows\explorer.exe", "/select,\"C:\\out\\a b\\clip.mov\""));
    Assert(ExplorerCommand.Build(@"C:\out", true, @"C:\Windows") == (@"C:\Windows\explorer.exe", "\"C:\\out\""));
    foreach (var bad in new[] { "C:\\out\" /e,calc", @"relative\x", @"C:\a\..\b", "C:\\a\0" }) Assert(ExplorerCommand.Build(bad, true, @"C:\Windows") is null, "accepted " + bad);
});
Sync("host log: cap keeps the newest lines and never throws", () => {
    string dir = Path.Combine(Path.GetTempPath(), "pxw-" + Guid.NewGuid().ToString("N")); Directory.CreateDirectory(dir);
    try {
        var log = new HostLog(Path.Combine(dir, "host.log"), 2000, 800); for (int i = 0; i < 200; i++) log.Write("line number " + i);
        string text = File.ReadAllText(log.Path); Assert(text.Length < 2600 && text.Contains("line number 199") && !text.Contains("line number 0\n"));
        new HostLog(Path.Combine(dir, "missing", "x.log")).Write("no folder");
    } finally { Directory.Delete(dir, true); }
});

int failed = 0;
foreach (var (name, run) in checks) { try { await run(); Console.WriteLine($"PASS {name}"); } catch (Exception e) { failed++; Console.WriteLine($"FAIL {name} :: {e.Message}"); } }
Console.WriteLine($"{checks.Count - failed}/{checks.Count} passed");
return failed == 0 ? 0 : 1;

sealed class FakeSurface : IWebSurface {
    public event Action<NavigationRequest>? Navigating;
    public event Func<WebMessage, Task>? MessageReceived;
    public List<string> Replies { get; } = new();
    public void PostReply(string json) => Replies.Add(json);
    public NavigationRequest Navigate(string uri, bool main) { var n = new NavigationRequest(uri, main); Navigating?.Invoke(n); return n; }
    public Task Send(WebMessage m) => MessageReceived?.Invoke(m) ?? Task.CompletedTask;
}
sealed class RootTrackingMedia(List<FakeMediaRoot> roots) : IMediaFileAuthority {
    public string Canonical(string p) => p; public bool Directory(string p) => true; public bool Writable(string p) => true; public bool RegularFile(string p) => true;
    public IMediaRoot OpenMediaRoot(string root) { var r = new FakeMediaRoot(); roots.Add(r); return r; }
    public IMediaHandle OpenMediaFile(string path) => new FakeMediaHandle(true, false, true, 1);
}
sealed class ThrowingMedia : IMediaFileAuthority {
    public string Canonical(string p) => p; public bool Directory(string p) => true; public bool Writable(string p) => true; public bool RegularFile(string p) => true;
    public IMediaRoot OpenMediaRoot(string root) => throw new IOException("no");
    public IMediaHandle OpenMediaFile(string path) => throw new IOException("no");
}

sealed class FakeAcl:IAclProvider {
    public const string Me="S-1-5-21-me",Other="S-1-5-21-other";
    public string UserSid=>Me;
    public HashSet<string> Existing=new(StringComparer.OrdinalIgnoreCase);public Dictionary<string,AclInfo> Overrides=new(StringComparer.OrdinalIgnoreCase);public List<string> Reads=new();public bool Throw;
    public static AclInfo WithEntry(AclAce extra)=>new(Me,true,Safe().Append(extra).ToList());
    static IEnumerable<AclAce> Safe()=>new[]{new AclAce(Me,true,0x1F01FF),new AclAce("S-1-5-18",true,0x1F01FF),new AclAce("S-1-5-32-545",true,0x1200A9)};
    public bool Exists(string path,bool directory)=>Existing.Contains(path);
    public AclInfo Read(string path,bool directory){Reads.Add(path);if(Throw)throw new UnauthorizedAccessException();return Overrides.TryGetValue(path,out var i)?i:new AclInfo(Me,true,Safe().ToList());}
}
sealed class FakePageAuthority:IMediaFileAuthority {
 public string Mode="";public bool RootDisposed,StreamDisposed;
 public string RootFinal=@"\\?\C:\Proxymity";public string? PageFinal;public uint Links=1;public Dictionary<string,string> Short=new();
 public string ExpandShortNames(string p)=>Short.TryGetValue(p,out var l)?l:p;
 public string Canonical(string p)=>p;public bool Directory(string p)=>true;public bool Writable(string p)=>true;public bool RegularFile(string p)=>true;
 public IMediaRoot OpenMediaRoot(string p)=>new Root(this);
 public IMediaHandle OpenMediaFile(string p)=>Mode=="unverified"?new Unverified():new Handle(this,p);
 sealed class Root(FakePageAuthority owner):IVerifiedRoot {public string FinalPath=>owner.RootFinal;public void Dispose()=>owner.RootDisposed=true;}
 sealed class Handle(FakePageAuthority owner,string p):IVerifiedPageHandle {
  public bool RegularFile=>true;public bool ReparsePoint=>owner.Mode=="reparse";public bool HasAncestor(IMediaRoot root)=>owner.Mode!="escape";
  public uint LinkCount=>owner.Links;
  public string FinalPath=>owner.PageFinal ?? (owner.Mode=="case"?p.Replace("Proxymity-page.html","proxymity-page.html"):p);
  public Stream OpenStream()=>new PageStream(owner);public void Dispose(){}
 }
 sealed class Unverified:IMediaHandle {public bool RegularFile=>true;public bool ReparsePoint=>false;public bool HasAncestor(IMediaRoot r)=>true;public Stream OpenStream()=>new MemoryStream();public void Dispose(){}}
 sealed class PageStream(FakePageAuthority owner):MemoryStream(new byte[]{1,2,3}) {protected override void Dispose(bool d){if(d)owner.StreamDisposed=true;base.Dispose(d);}}
}
