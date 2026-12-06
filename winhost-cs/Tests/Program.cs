using System.Text.Json.Nodes;
using ProxymityHost.Core;

var checks = new List<(string,Func<Task>)>();
void Test(string name,Func<Task> f)=>checks.Add((name,f));
void Assert(bool value) { if(!value)throw new Exception("assertion failed"); }
var fs=new FakeFs(); var sent=new List<JsonObject>(); var opened=new List<string>(); string? choice=@"C:\out";
var bridge=new Authority("secret",@"C:\runs",fs,e=>{sent.Add((JsonObject)e.DeepClone());return Task.FromResult(new JsonObject{["ok"]=true});},_=>Task.FromResult<string?>(choice),opened.Add);
string Request(string action="state",JsonObject? payload=null,string id="request-123",string token="secret")=>new JsonObject{["token"]=token,["request"]=new JsonObject{["id"]=id,["action"]=action,["payload"]=payload??new JsonObject()}}.ToJsonString();
bool Ok(JsonObject? r)=>r?["ok"]?.GetValue<bool>()==true;
Test("frame and token",async()=>{Assert(await bridge.Dispatch(Request(),false) is null);Assert(await bridge.Dispatch(Request(token:"wrong"),true) is null);});
Test("missing id and shape",async()=>{Assert(!Ok(await bridge.Dispatch(Request(id:"short"),true))); Assert(!Ok(await bridge.Dispatch(Request(id:"under_score"),true))); Assert(!Ok(await bridge.Dispatch(Request(id:"valid-id\n"),true)));});
Test("unknown action",async()=>Assert(!Ok(await bridge.Dispatch(Request("grant"),true))));
Test("id removed",async()=>{Assert(Ok(await bridge.Dispatch(Request(),true)));Assert(sent.Last()["request"]?["id"] is null);});
Test("oversize",async()=>Assert(await bridge.Dispatch(Request("update",new JsonObject{["x"]=new string('x',9000)}),true) is null));
Test("path attacks",async()=>{int i=0;foreach(var p in new[]{@"..\file",@"C:\file",@"C:relative",@"\\host\share",@"\\?\C:\file","/x","file:///x","~/x"}) Assert(!Ok(await bridge.Dispatch(Request("update",new JsonObject{["nested"]=new JsonArray(p)},$"path-{i++:0000}"),true)));});
Test("deep payload",async()=>{JsonNode obj=new JsonObject();for(int i=0;i<35;i++)obj=new JsonObject{["x"]=obj};Assert(!Ok(await bridge.Dispatch(Request("update",(JsonObject)obj),true)));});
Test("forbidden kind key",async()=>{Assert(!Ok(await bridge.Dispatch(Request("update",new JsonObject{["kind"]="grant"},"kind-001"),true)));Assert(!Ok(await bridge.Dispatch(Request("log_client",new JsonObject{["kind"]="error",["nested"]=new JsonObject{["kind"]="bad"}},"kind-002"),true)));});
Test("remembered output grant",async()=>{var rem=new Authority("s",@"C:\runs",fs,e=>{sent.Add((JsonObject)e.DeepClone());return Task.FromResult(new JsonObject{["ok"]=true});},_=>Task.FromResult<string?>(null),_=>{});Assert(await rem.TryGrantRememberedAsync(@"C:\out"));Assert(sent.Last()["kind"]?.GetValue<string>()=="grant");Assert(!await rem.TryGrantRememberedAsync(@"C:\missing"));Assert(!await rem.TryGrantRememberedAsync(@"C:\ro"));});
Test("burnin actions and file chooser",async()=>{foreach(var ba in new[]{"burnin_list","burnin_refresh","burnin_import_resolve","burnin_create","burnin_update","burnin_remove","burnin_select","burnin_map","burnin_preview"})Assert(Ok(await bridge.Dispatch(Request(ba,id:"bi-"+ba.Replace('_','-')),true)));string? fc=null;byte[]? fb=null;var bf=new Authority("s",@"C:\runs",fs,e=>{sent.Add((JsonObject)e.DeepClone());return Task.FromResult(new JsonObject{["ok"]=true,["state"]=new JsonObject()});},_=>Task.FromResult(fc),_=>{},_=>fb);Assert(!Ok(await bf.Dispatch(Request("burnin_import_file",new JsonObject{["x"]=1},"bf-00001","s"),true)));Assert(Ok(await bf.Dispatch(Request("burnin_import_file",id:"bf-00002",token:"s"),true)));Assert(sent.Last()["request"]?["action"]?.GetValue<string>()=="state");fc=@"C:\secret\dir\Preset.preset";fb=new byte[Authority.MaxBurninFileBytes+1];Assert(!Ok(await bf.Dispatch(Request("burnin_import_file",id:"bf-00003",token:"s"),true)));fb=System.Text.Encoding.UTF8.GetBytes("<xml/>");Assert(Ok(await bf.Dispatch(Request("burnin_import_file",id:"bf-00004",token:"s"),true)));Assert(sent.Last()["kind"]?.GetValue<string>()=="burnin_file");Assert(sent.Last()["payload"]?["name"]?.GetValue<string>()=="Preset.preset");Assert(sent.Last()["payload"]?["xml_base64"]?.GetValue<string>()==Convert.ToBase64String(fb));});
Test("duplicate and state freshness",async()=>{int n=sent.Count;Assert(Ok(await bridge.Dispatch(Request("refresh"),true))); Assert((await bridge.Dispatch(Request("refresh"),true))?["duplicate"]?.GetValue<bool>()==true);Assert(sent.Count==n+1);await bridge.Dispatch(Request(),true);await bridge.Dispatch(Request(),true);Assert(sent.Count==n+3);});
Test("chooser payload refused",async()=>Assert(!Ok(await bridge.Dispatch(Request("choose_output",new JsonObject{["path"]="x"},"choose-000"),true))));
Test("host output grant",async()=>{Assert(Ok(await bridge.Dispatch(Request("choose_output",id:"choose-001"),true)));Assert(sent.Last()["kind"]?.GetValue<string>()=="grant");});
Test("run containment",async()=>{choice=@"D:\escape";Assert(!Ok(await bridge.Dispatch(Request("choose_run",id:"choose-002"),true)));choice=@"C:\runs\saved";Assert(Ok(await bridge.Dispatch(Request("choose_run",id:"choose-003"),true)));});
Test("canonical containment",()=>{Assert(bridge.Inside(@"C:\out\ok",@"C:\out"));Assert(!bridge.Inside(@"c:\OUT\ok",@"C:\out"));Assert(!bridge.Inside(@"C:\out2\ok",@"C:\out"));Assert(!bridge.Inside(@"C:\out\junction\secret",@"C:\out"));Assert(!bridge.Inside(@"D:\out\x",@"C:\out"));Assert(bridge.Inside(@"\\?\C:\out\ok",@"C:\out"));Assert(bridge.Inside(@"\\?\UNC\host\share\out\x",@"\\host\share\out"));return Task.CompletedTask;});
Test("navigation",()=>{Assert(Authority.NavigationAllowed("file:///page",true,"file:///page"));Assert(!Authority.NavigationAllowed("file:///page",false,"file:///page"));Assert(Authority.NavigationAllowed("about:blank",false,"file:///page"));Assert(!Authority.NavigationAllowed("https://evil",true,"file:///page"));Assert(!Authority.NewWindowAllowed());return Task.CompletedTask;});
Test("media address",()=>{string good="proxymedia://p"+new string('a',24);Assert(Authority.MediaId(good)!=null);Assert(Authority.MediaId(good+"/")!=null);foreach(var s in new[]{good+"/x",good+"//",good+"\n",good+"/\n",good+"?q",good+"#x",good+"\\x",good.Replace("proxymedia","http")})Assert(Authority.MediaId(s)==null);return Task.CompletedTask;});
Test("open escape and reply stripping",async()=>{var b=new Authority("s",@"C:\runs",fs,e=>Task.FromResult(e["kind"]?.GetValue<string>()=="renderer"?new JsonObject{["ok"]=true,["open_path"] = @"C:\out\junction\secret"}:new JsonObject{["ok"]=true}),_=>Task.FromResult<string?>(@"C:\out"),opened.Add);await b.Dispatch(Request("choose_output",id:"opens-001",token:"s"),true);Assert(!Ok(await b.Dispatch(Request("open_output",id:"opens-002",token:"s"),true)));Assert(opened.Count==0);});
Test("open inside and stripped",async()=>{var b=new Authority("s",@"C:\runs",fs,e=>Task.FromResult(e["kind"]?.GetValue<string>()=="renderer"?new JsonObject{["ok"]=true,["open_path"] = @"C:\out\ok"}:new JsonObject{["ok"]=true}),_=>Task.FromResult<string?>(@"C:\out"),opened.Add);await b.Dispatch(Request("choose_output",id:"opens-003",token:"s"),true);var r=await b.Dispatch(Request("open_output",id:"opens-004",token:"s"),true);Assert(Ok(r));Assert(r?["open_path"] is null);Assert(opened.Last()==@"C:\out\ok");});
// ---- W2K (R3 items 3 and 5) -----------------------------------------------------------------
Test("reparse policy allows only cloud-file tags",()=>{
    foreach(var t in new uint[]{0x9000001A,0x9000101A,0x9000601A,0x9000F01A})Assert(ReparsePolicy.IsCloudTag(t));
    foreach(var t in new uint[]{0xA000000C,0xA0000003,0x80000017,0x9000001B,0x9001001A,0x8000001A,0,0xC0000004})Assert(!ReparsePolicy.IsCloudTag(t));
    Assert(ReparsePolicy.Allowed(false,0));Assert(ReparsePolicy.Allowed(true,0x9000601A));Assert(!ReparsePolicy.Allowed(true,0));Assert(!ReparsePolicy.Allowed(0x410u,0xA0000003));Assert(ReparsePolicy.Allowed(0x420u,0x9000001A));return Task.CompletedTask;});
Test("cloud-file media is served; symlinks, mount points and unknown tags are not",async()=>{
    var fake=new FakeMedia();using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));string id="proxymedia://p"+new string('a',24);
    fake.Reparse=true;fake.Tag=0x9000601A;using(var s=await media.OpenAsync(id)){Assert(s is not null);}
    foreach(var tag in new uint[]{0xA000000C,0xA0000003,0}){fake.Tag=tag;Assert(await media.OpenAsync(id) is null);Assert(fake.Last!.Disposed && !fake.Last.StreamOpened);}});
Test("a folder that is a link is refused in plain words before the grant",async()=>{
    int calls=0;var b=new Authority("s",@"C:\runs",new ProblemFs(),_=>{calls++;return Task.FromResult(new JsonObject{["ok"]=true});},_=>Task.FromResult<string?>(@"C:\link"),_=>{});
    var r=await b.Dispatch(Request("choose_output",id:"link-0001",token:"s"),true);Assert(!Ok(r));Assert(r!["error"]!.GetValue<string>()==ReparsePolicy.PlainMessage);Assert(calls==0);
    r=await b.Dispatch(Request("choose_output",id:"link-0002",token:"s"),true);Assert(!Ok(r));});
Test("errors to the page never carry exception text",async()=>{
    var b=new Authority("s",@"C:\runs",fs,_=>throw new IOException(@"Could not open C:\Users\someone\secret\x.json"),_=>Task.FromResult<string?>(null),_=>{});
    var r=await b.Dispatch(Request("update",id:"leak-00001",token:"s"),true);var text=r!.ToJsonString();
    Assert(!Ok(r) && !text.Contains("someone") && !text.Contains("secret") && !text.Contains("Users"));Assert(r["request_id"]!.GetValue<string>()=="leak-00001");});
Test("host-only replies drop open_path silently and still succeed",async()=>{
    var open=new List<string>();var b=new Authority("s",@"C:\runs",fs,_=>Task.FromResult(new JsonObject{["ok"]=true,["open_path"]=@"C:\out\ok"}),a=>Task.FromResult<string?>(a=="choose_output"?@"C:\out":@"C:\runs\r1"),open.Add);
    var r=await b.Dispatch(Request("choose_output",id:"hostonly-1",token:"s"),true);Assert(Ok(r) && r!["open_path"] is null && open.Count==0);
    r=await b.Dispatch(Request("choose_run",id:"hostonly-2",token:"s"),true);Assert(Ok(r) && r!["open_path"] is null && open.Count==0);});
Test("128-bit file identity",()=>{
    var a=new FileIdentity(1,2,3);Assert(WindowsPaths.SameIdentity(a,a));Assert(!WindowsPaths.SameIdentity(a,new FileIdentity(1,2,4)));Assert(!WindowsPaths.SameIdentity(a,new FileIdentity(2,2,3)));Assert(!WindowsPaths.SameIdentity(a,new FileIdentity(1,3,3)));
    Assert(WindowsPaths.IdentityOf(new WinFileInformation{VolumeSerial=1,IndexHigh=0,IndexLow=5})==new FileIdentity(1,5,0));Assert(WindowsPaths.IdentityOf(new WinFileInformation{VolumeSerial=1,IndexHigh=1,IndexLow=5})==new FileIdentity(1,(1UL<<32)|5,0));
    var root=new FileIdentity(1,2,3);Assert(WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",new FileIdentity(1,9,9),root,_=>(true,root)));
    Assert(!WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",new FileIdentity(1,9,9),root,_=>(true,new FileIdentity(1,2,4))));Assert(!WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",new FileIdentity(1,9,9),root,_=>(false,root)));
    Assert(!WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",new FileIdentity(2,9,9),root,_=>(true,root)));return Task.CompletedTask;});
Test("large backend reply",async()=>{var b=new Authority("s",@"C:\runs",fs,_=>Task.FromResult(new JsonObject{["ok"]=true,["data"]=new string('x',Authority.MaxReply+1)}),_=>Task.FromResult<string?>(null),_=>{});Assert(!Ok(await b.Dispatch(Request(token:"s"),true)));});
Test("concurrent chooser",async()=>{var hold=new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);var entered=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);var b=new Authority("s",@"C:\runs",fs,_=>Task.FromResult(new JsonObject{["ok"]=true}),_=>{entered.SetResult();return hold.Task;},_=>{});var first=b.Dispatch(Request("choose_output",id:"dialog-001",token:"s"),true);await entered.Task;Assert(!Ok(await b.Dispatch(Request("choose_run",id:"dialog-002",token:"s"),true)));hold.SetResult(@"C:\out");Assert(Ok(await first));});
// Payload from page logClient and tests/test_interface_log.py:57.
Test("real page log_client payload",async()=>{var payload=new JsonObject{["kind"]="error",["message"]=" TypeError: x is undefined",["where"]=" page.html:12"};Assert(Ok(await bridge.Dispatch(Request("log_client",payload,"client-001"),true)));Assert(sent.Last()["request"]?["payload"]?["kind"]?.GetValue<string>()=="error");});
// Payload shapes from page voice_config, include and update controls.
Test("real page control payloads",async()=>{Assert(Ok(await bridge.Dispatch(Request("voice_config",new JsonObject{["mode"]="single",["single"]=0,["messages"]=new JsonArray(new JsonObject{["text"]="Ready",["on"]=true}),["fail_message"]="Failed"},"control-01"),true)));Assert(Ok(await bridge.Dispatch(Request("include",new JsonObject{["id"]="clip-123",["included"]=true},"control-02"),true)));Assert(Ok(await bridge.Dispatch(Request("update",new JsonObject{["changes"]=new JsonObject{["size"]="Full"}},"control-03"),true)));});
Test("media byte ranges",()=>{Assert(MediaRange.Parse(null,100)==new MediaRange(200,0,100));Assert(MediaRange.Parse("bytes=10-19",100)==new MediaRange(206,10,10));Assert(MediaRange.Parse("bytes=90-",100)==new MediaRange(206,90,10));Assert(MediaRange.Parse("bytes=-5",100)==new MediaRange(206,95,5));Assert(MediaRange.Parse("bytes=50-999",100)==new MediaRange(206,50,50));foreach(var r in new[]{"bytes=100-","bytes=9-3","bytes=-0","bytes=1-2,4-5","bytes=999999999999999999999-"})Assert(MediaRange.Parse(r,100).Status==416);return Task.CompletedTask;});
Test("range policy matches Mac",()=>{Assert(MediaRange.Parse("items=1-2",100)==new MediaRange(200,0,100));Assert(MediaRange.Parse("bytes=0000000000000000000-",100).Status==416);Assert(MediaRange.Parse("bytes=",100).Status==416);return Task.CompletedTask;});
Test("fragmented backend reply",async()=>{var c=new FakeChild("{\"ok\":true}\n",false);await using var b=await BackendProtocol.StartAsync(new FakeLauncher(c),_=>{});Assert(await b.ExchangeAsync("{}") == "{\"ok\":true}");});
Test("oversized reply refused",async()=>{try{await BackendProtocol.ReadLineAsync(new MemoryStream(System.Text.Encoding.UTF8.GetBytes("12345\n")),4);throw new Exception("oversized accepted");}catch(InvalidDataException){}});
Test("early EOF refused",async()=>{try{await BackendProtocol.ReadLineAsync(new MemoryStream(System.Text.Encoding.UTF8.GetBytes("{}")),10);throw new Exception("EOF accepted");}catch(EndOfStreamException){}});
Test("invalid UTF8 refused",async()=>{try{await BackendProtocol.ReadLineAsync(new MemoryStream(new byte[]{0xff,10}),10);throw new Exception("bad UTF8 accepted");}catch(System.Text.DecoderFallbackException){}});
Test("stuck child killed",async()=>{var c=new FakeChild("{}\n",false);var b=await BackendProtocol.StartAsync(new FakeLauncher(c),_=>{});await b.ShutdownAsync(TimeSpan.Zero);Assert(c.Killed && c.Disposed);});
Test("assignment failure propagates",async()=>{bool failed=false;try{await BackendProtocol.StartAsync(new FakeLauncher(null),_=>{});}catch(InvalidOperationException){failed=true;}Assert(failed);});
Test("same handle swap denied",async()=>{var fake=new FakeMedia();using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));fake.SwapOutside=true;Assert(await media.OpenAsync("proxymedia://p"+new string('a',24)) is null);Assert(fake.Last!.Disposed);Assert(!fake.Last.StreamOpened);});
Test("same handle transfer",async()=>{var fake=new FakeMedia();using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));using var stream=await media.OpenAsync("proxymedia://p"+new string('a',24));Assert(stream is not null && stream.ReadByte()==42);Assert(fake.Last!.StreamOpened);});
Test("media reparse and type denied",async()=>{var fake=new FakeMedia();using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));fake.Reparse=true;Assert(await media.OpenAsync("proxymedia://p"+new string('a',24)) is null);fake.Reparse=false;fake.Regular=false;Assert(await media.OpenAsync("proxymedia://p"+new string('a',24)) is null);});
Test("protocol error kills child",async()=>{var c=new FakeChild("{",true);await using var b=await BackendProtocol.StartAsync(new FakeLauncher(c),_=>{});try{await b.ExchangeAsync("{}");throw new Exception("EOF accepted");}catch(EndOfStreamException){Assert(c.Killed);}});
Test("Win32 file information layout",()=>{Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinFileTime>()==8);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinFileInformation>()==52);return Task.CompletedTask;});
Test("Windows media path validation",()=>{foreach(var p in new[]{@"C:\out\film.mov",@"\\server\share\out\x.mov",@"\\?\C:\out\clip.mov",@"\\?\UNC\server\share\out\x.mov"})Assert(WindowsPaths.ValidateMediaPath(p).Length>0);foreach(var p in new[]{@"C:\out\file.mov:stream",@"\\.\PhysicalDrive0",@"C:\out\CON.txt",@"C:\out\x.",@"C:\out\x ",@"C:\out\..\x",@"C:relative",@"\\?\GLOBALROOT\Device\HarddiskVolume1\file"}){bool denied=false;try{WindowsPaths.ValidateMediaPath(p);}catch(ArgumentException){denied=true;}Assert(denied);}return Task.CompletedTask;});
Test("canonical NT containment",()=>{Assert(WindowsPaths.CanonicalInside(@"\Device\Volume1\out\sub\x",@"\Device\Volume1\out"));Assert(!WindowsPaths.CanonicalInside(@"\Device\Volume1\OUT\sub\x",@"\Device\Volume1\out"));Assert(!WindowsPaths.CanonicalInside(@"\Device\Volume1\out2\x",@"\Device\Volume1\out"));Assert(!WindowsPaths.CanonicalInside(@"\Device\Volume2\out\x",@"\Device\Volume1\out"));Assert(!WindowsPaths.CanonicalInside(@"\Device\Volume1\out",@"\Device\Volume1\out"));return Task.CompletedTask;});
Test("handle identity",()=>{var a=new WinFileInformation{VolumeSerial=1,IndexHigh=2,IndexLow=3};var b=a;Assert(WindowsPaths.SameIdentity(a,b));b.IndexLow++;Assert(!WindowsPaths.SameIdentity(a,b));b=a;b.VolumeSerial++;Assert(!WindowsPaths.SameIdentity(a,b));return Task.CompletedTask;});
Test("media response bounded and counted",async()=>{var fake=new FakeMedia();using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));var service=new MediaResponder(media);var r=await service.RespondAsync("proxymedia://p"+new string('a',24),"bytes=0-0");Assert(r.Status==206 && r.Headers.Contains("Content-Range: bytes 0-0/1") && r.Headers.Contains("Content-Length: 1"));Assert(r.Body.ReadByte()==42 && r.Body.ReadByte()==-1);r.Body.Dispose();var bad=await service.RespondAsync("proxymedia://p"+new string('a',24),"bytes=2-");Assert(bad.Status==416 && bad.Headers.Contains("Content-Range: bytes */1") && bad.Headers.Contains("no-store"));fake.SwapOutside=true;var denied=await service.RespondAsync("proxymedia://p"+new string('a',24),null);Assert(denied.Status==403 && denied.Headers.Contains("no-store"));Assert(service.Allowed==1 && service.Denied==2);});
Test("Windows argument quoting",()=>{Assert(WindowsCommandLine.Quote("")=="\"\"");Assert(WindowsCommandLine.Quote("a b")=="\"a b\"");Assert(WindowsCommandLine.Quote("a\"b")=="\"a\\\"b\"");Assert(WindowsCommandLine.Quote(@"C:\path\")=="\"C:\\path\\\\\"");bool refused=false;try{WindowsCommandLine.Quote("x\0y");}catch(ArgumentException){refused=true;}Assert(refused);return Task.CompletedTask;});
Test("launcher fault cleanup order",async()=>{foreach(var step in new[]{"pipes","job","create","assign","resume","commit"}){var t=new FakeTransaction(step);bool failed=false;try{await new WinLaunchCoordinator(()=>t).LaunchAsync(default);}catch(InvalidOperationException){failed=true;}Assert(failed && t.Log[^2]=="abort" && t.Log[^1]=="dispose");if(step=="assign")Assert(!t.Log.Contains("resume"));}var ok=new FakeTransaction("");await new WinLaunchCoordinator(()=>ok).LaunchAsync(default);Assert(string.Join(",",ok.Log)=="pipes,job,create,assign,resume,commit,dispose");});
Test("media read chunk bounded",async()=>{var fake=new FakeMedia{Size=300000};using var media=new MediaAccess(fake,"root",_=>Task.FromResult(new JsonObject{["ok"]=true,["path"]="candidate"}));var r=await new MediaResponder(media).RespondAsync("proxymedia://p"+new string('a',24),null);var b=new byte[300000];Assert(r.Body.Read(b,0,b.Length)==262144);r.Body.Dispose();});
Test("Win32 64-bit launch structure layouts",()=>{Assert(IntPtr.Size==8);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinSecurityAttributes>()==24);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinStartupInfo>()==104);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinStartupInfoEx>()==112);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinProcessInformation>()==24);Assert(System.Runtime.InteropServices.Marshal.SizeOf<WinJobExtendedLimits>()==144);return Task.CompletedTask;});
Test("Win32 startup attribute pointer type",()=>{Assert(typeof(WinStartupInfoEx).GetField("Attributes")!.FieldType==typeof(IntPtr));Assert(System.Runtime.InteropServices.Marshal.OffsetOf<WinStartupInfoEx>("Attributes").ToInt32()==104);return Task.CompletedTask;});
Test("pinned root identity and case safety",()=>{var root=new WinFileInformation{Attributes=0x10,VolumeSerial=1,IndexHigh=2,IndexLow=3};var file=new WinFileInformation{VolumeSerial=1};Assert(WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",file,root,_=>root));Assert(!WindowsPaths.MatchesPinnedRoot(@"\Device\V\ROOT\clip",@"\Device\V\root",file,root,_=>root));var replaced=root;replaced.IndexLow++;Assert(!WindowsPaths.MatchesPinnedRoot(@"\Device\V\root\clip",@"\Device\V\root",file,root,_=>replaced));return Task.CompletedTask;});
Test("creation job attribute required",()=>{int called=0;NativeLaunchPolicy.RequireJobAttribute(()=>{called++;return true;});Assert(called==1);bool failed=false;try{NativeLaunchPolicy.RequireJobAttribute(()=>false);}catch(InvalidOperationException){failed=true;}Assert(failed);return Task.CompletedTask;});
Test("native per-call fault cleanup",async()=>{for(int n=1;n<=15;n++){var api=new RecordingNative(n);bool threw=false;try{await new WinLaunchCoordinator(()=>new NativeProcessTransaction(api,"python",Array.Empty<string>(),"cwd")).LaunchAsync(default);}catch(InvalidOperationException e){threw=true;Assert(e.Message.Contains("fake failure"));}Assert(threw);Assert(api.Issued.All(h=>api.Closes.GetValueOrDefault(h)==1));Assert(api.Process is null || api.Terminated);Assert(!api.Initialized || api.Deleted==1);Assert(!api.Resumed);}});
Test("native inheritance and resume order",async()=>{var api=new RecordingNative(0);var child=await new WinLaunchCoordinator(()=>new NativeProcessTransaction(api,"python",Array.Empty<string>(),"cwd")).LaunchAsync(default);Assert(api.InheritOff.SequenceEqual(new[]{2,3,5}));Assert(api.HandleList.SequenceEqual(new[]{1,4,6}));Assert(api.JobListId==api.JobId);Assert(api.Events.IndexOf("injob")<api.Events.IndexOf("resume") && api.Resumed);await child.DisposeAsync();Assert(api.Issued.All(h=>api.Closes.GetValueOrDefault(h)==1));});
Test("native false membership refuses resume",async()=>{var api=new RecordingNative(0){Membership=false};bool failed=false;try{await new WinLaunchCoordinator(()=>new NativeProcessTransaction(api,"python",Array.Empty<string>(),"cwd")).LaunchAsync(default);}catch(InvalidOperationException){failed=true;}Assert(failed && !api.Resumed && api.Terminated);Assert(api.Issued.All(h=>api.Closes.GetValueOrDefault(h)==1));});
Test("native graceful protocol closes handles once",async()=>{var api=new RecordingNative(0);var protocol=await BackendProtocol.StartAsync(new WinLaunchCoordinator(()=>new NativeProcessTransaction(api,"python",Array.Empty<string>(),"cwd")),_=>{});await protocol.ShutdownAsync(TimeSpan.FromMilliseconds(1));Assert(api.Issued.All(h=>api.Closes.GetValueOrDefault(h)==1));});
int failed=0;foreach(var (name,run) in checks) {try{await run();Console.WriteLine($"PASS {name}");}catch(Exception e){failed++;Console.WriteLine($"FAIL {name}: {e.Message}");}}Console.WriteLine($"{checks.Count-failed}/{checks.Count} passed");return failed==0?0:1;

sealed class FakeFs:IFileAuthority {
    public bool File=true;
    public string Canonical(string path)=>path.Equals(@"C:\out\junction\secret",StringComparison.OrdinalIgnoreCase)?@"D:\secret":path;
    public bool Directory(string path)=>!path.Equals(@"C:\missing",StringComparison.OrdinalIgnoreCase);
    public bool Writable(string path)=>!path.Equals(@"C:\ro",StringComparison.OrdinalIgnoreCase);
    public bool RegularFile(string path)=>File;
}

sealed class FakeLauncher(FakeChild? child):IProcessLauncher {
    public Task<IChildProcess> LaunchAsync(CancellationToken cancellation) => child is null ? throw new InvalidOperationException("Job assignment failed") : Task.FromResult<IChildProcess>(child);
}
sealed class FakeChild(string response,bool exits):IChildProcess {
    public bool Killed,Disposed;
    public Stream Stdin {get;}=new MemoryStream();
    public Stream Stdout {get;}=new MemoryStream(System.Text.Encoding.UTF8.GetBytes(response));
    public Stream Stderr {get;}=new MemoryStream();
    public Task<bool> WaitAsync(TimeSpan timeout)=>Task.FromResult(exits);
    public void KillTree()=>Killed=true;
    public async ValueTask DisposeAsync(){Disposed=true;await Stdout.DisposeAsync();await Stderr.DisposeAsync();}
}

sealed class FakeMedia:IMediaFileAuthority {
    public bool SwapOutside,Reparse,Regular=true;
    public uint Tag;
    public int Size=1;
    public string Canonical(string path)=>path;
    public bool Directory(string path)=>!path.Equals(@"C:\missing",StringComparison.OrdinalIgnoreCase);
    public bool Writable(string path)=>!path.Equals(@"C:\ro",StringComparison.OrdinalIgnoreCase);
    public bool RegularFile(string path)=>true;
    public FakeMediaHandle? Last;
    public IMediaRoot OpenMediaRoot(string root)=>new FakeMediaRoot();
    public IMediaHandle OpenMediaFile(string path)=>Last=new FakeMediaHandle(!SwapOutside,Reparse,Regular,Size,Tag);
}
sealed class FakeMediaRoot:IMediaRoot { public void Dispose(){} }
sealed class FakeMediaHandle(bool inside,bool reparse,bool regular,int size,uint tag=0):IMediaHandle {
    public uint ReparseTag=>tag;
    public bool Disposed,StreamOpened;
    public bool RegularFile=>regular;
    public bool ReparsePoint=>reparse;
    public bool HasAncestor(IMediaRoot root)=>inside;
    public Stream OpenStream(){StreamOpened=true;var b=new byte[size];b[0]=42;return new MemoryStream(b);}
    public void Dispose()=>Disposed=true;
}

sealed class FakeTransaction(string fail):IWinLaunchTransaction {
 public List<string> Log=new();
 void Step(string n){Log.Add(n);if(n==fail)throw new InvalidOperationException(n);}
 public void CreatePipes()=>Step("pipes"); public void CreateJob()=>Step("job"); public void CreateSuspended()=>Step("create"); public void AssignJob()=>Step("assign"); public void Resume()=>Step("resume");
 public IChildProcess Commit(){Step("commit");return new FakeChild("{}\n",true);}
 public void Abort()=>Log.Add("abort"); public ValueTask DisposeAsync(){Log.Add("dispose");return ValueTask.CompletedTask;}
}

sealed class RecordingAttributes:INativeAttributes { }
sealed class RecordingNative(int failAt):INativeApi {
 int call,next=1;public List<int> Issued=new(),InheritOff=new(),HandleList=new();public Dictionary<int,int> Closes=new();public List<string> Events=new();
 public int? Process,JobId,JobListId;public bool Initialized,Terminated,Resumed,Membership=true;public int Deleted;
 void Step(string name){Events.Add(name);if(++call==failAt)throw new InvalidOperationException("fake failure: "+name);}
 Microsoft.Win32.SafeHandles.SafeFileHandle Issue(){int id=next++;Issued.Add(id);return new(new IntPtr(id),false);}
 static int Id(Microsoft.Win32.SafeHandles.SafeFileHandle h)=>(int)h.DangerousGetHandle();
 public (Microsoft.Win32.SafeHandles.SafeFileHandle Read,Microsoft.Win32.SafeHandles.SafeFileHandle Write) CreatePipe(){Step("pipe");return(Issue(),Issue());}
 public void SetHandleInformation(Microsoft.Win32.SafeHandles.SafeFileHandle h,bool inherit){Step("inherit");if(!inherit)InheritOff.Add(Id(h));}
 public Microsoft.Win32.SafeHandles.SafeFileHandle CreateJobObject(){Step("job");var h=Issue();JobId=Id(h);return h;}
 public void SetInformationJobObject(Microsoft.Win32.SafeHandles.SafeFileHandle job)=>Step("joblimits");
 public nuint ProbeAttributeList(int count){Step("probe");return 128;}
 public INativeAttributes InitializeProcThreadAttributeList(int count,nuint size){Step("init");Initialized=true;return new RecordingAttributes();}
 public void UpdateHandleList(INativeAttributes list,IReadOnlyList<Microsoft.Win32.SafeHandles.SafeFileHandle> handles){Step("handle-list");HandleList=handles.Select(Id).ToList();}
 public void UpdateJobList(INativeAttributes list,Microsoft.Win32.SafeHandles.SafeFileHandle job){Step("job-list");JobListId=Id(job);}
 public (Microsoft.Win32.SafeHandles.SafeFileHandle Process,Microsoft.Win32.SafeHandles.SafeFileHandle Thread) CreateProcessW(string exe,IReadOnlyList<string> args,string cwd,INativeAttributes list,Microsoft.Win32.SafeHandles.SafeFileHandle input,Microsoft.Win32.SafeHandles.SafeFileHandle output,Microsoft.Win32.SafeHandles.SafeFileHandle error){Step("process");var p=Issue();Process=Id(p);return(p,Issue());}
 public bool IsProcessInJob(Microsoft.Win32.SafeHandles.SafeFileHandle p,Microsoft.Win32.SafeHandles.SafeFileHandle job){Step("injob");return Membership;}
 public void ResumeThread(Microsoft.Win32.SafeHandles.SafeFileHandle t){Step("resume");Resumed=true;}
 public void TerminateProcess(Microsoft.Win32.SafeHandles.SafeFileHandle p){Events.Add("terminate");Terminated=true;}
 public void CloseHandle(Microsoft.Win32.SafeHandles.SafeFileHandle h){int id=Id(h);Closes[id]=Closes.GetValueOrDefault(id)+1;h.Dispose();}
 public void DeleteProcThreadAttributeList(INativeAttributes list){Events.Add("delete-attributes");Deleted++;}
 public Stream OpenPipeStream(Microsoft.Win32.SafeHandles.SafeFileHandle h,FileAccess access)=>new ClosingStream(()=>CloseHandle(h));
 public Task<bool> WaitAsync(Microsoft.Win32.SafeHandles.SafeFileHandle p,TimeSpan timeout)=>Task.FromResult(true);
 public uint GetExitCodeProcess(Microsoft.Win32.SafeHandles.SafeFileHandle p)=>0;
 public void TerminateJobObject(Microsoft.Win32.SafeHandles.SafeFileHandle job){}
 public IReadOnlyList<int> QueryJobProcessIds(Microsoft.Win32.SafeHandles.SafeFileHandle job)=>new[]{17,18};
}
sealed class ClosingStream(Action close):MemoryStream { bool closed;protected override void Dispose(bool disposing){if(disposing && !closed){closed=true;close();}base.Dispose(disposing);} }

sealed class ProblemFs:IFileAuthority {
    public string Canonical(string path)=>path;public bool Directory(string path)=>true;public bool Writable(string path)=>true;public bool RegularFile(string path)=>true;
    public string? FolderProblem(string path)=>path==@"C:\link"?ReparsePolicy.PlainMessage:null;
}
