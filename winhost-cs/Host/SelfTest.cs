using System.Diagnostics;
using System.Reflection;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using Microsoft.Web.WebView2.Core;
using Microsoft.Win32.SafeHandles;
using ProxymityHost.Core;
using ProxymityHost.Wiring;
using static ProxymityHost.Wiring.SelfTestRunner;

namespace ProxymityHost;

// Proxymity.exe --selftest: every Core check through the public API, then the checks that need a real
// Windows (launcher, job object, handles, junction, WebView2). Windows-only checks compile everywhere
// and print SKIP elsewhere. Output: a table on the console, selftest-result.json and .txt beside the exe.
internal static class SelfTest {
    public const string BuildId = "0.9.3";

    public static int Run(string exeDir) {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        ConsoleAttach.Attach();
        Console.WriteLine("Proxymity self-test " + BuildId);
        var started = DateTime.UtcNow;
        using var form = new Form { ShowInTaskbar = false, FormBorderStyle = FormBorderStyle.None, Size = new Size(1, 1), StartPosition = FormStartPosition.Manual, Location = new Point(-32000, -32000) };
        _ = form.Handle; // created, never shown: no window appears
        SelfTestReport? report = null; Dictionary<string, string> info = new();
        Task.Run(async () => {
            try { info = Info(exeDir); report = await RunAll(form, exeDir); }
            catch (Exception e) { Console.Error.WriteLine("Self-test crashed: " + e.GetType().Name); }
            finally { form.BeginInvoke(new Action(Application.ExitThread)); }
        });
        Application.Run();
        if (report is null) return 1;
        string table = SelfTestRunner.Table(report), json = SelfTestRunner.Json(report, info, started);
        Console.Write(table);
        string where = Write(exeDir, json, table);
        Console.WriteLine(where.Length > 0 ? "Result files: selftest-result.json and selftest-result.txt in " + where : "Could not write the result files.");
        return CompletionPolicy.SelfTestExit(report.ExitCode,where.Length>0);
    }

    private static string Write(string exeDir, string json, string table) {
        foreach (var dir in new[] { exeDir, Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Proxymity") }) {
            try { Directory.CreateDirectory(dir); File.WriteAllText(Path.Combine(dir, "selftest-result.json"), json, new UTF8Encoding(false)); File.WriteAllText(Path.Combine(dir, "selftest-result.txt"), table, new UTF8Encoding(false)); return dir; }
            catch (Exception) { }
        }
        return "";
    }

    private static Dictionary<string, string> Info(string exeDir) {
        var d = new Dictionary<string, string> {
            ["build"] = BuildId, ["os"] = RuntimeInformation.OSDescription, ["osArchitecture"] = RuntimeInformation.OSArchitecture.ToString(),
            ["processArchitecture"] = RuntimeInformation.ProcessArchitecture.ToString(), ["dotnet"] = RuntimeInformation.FrameworkDescription,
            ["defaultPageOrigin"] = PageOriginSetting.PageOrigin.ToString(),
        };
        try { d["webview2"] = CoreWebView2Environment.GetAvailableBrowserVersionString(); } catch (Exception e) { d["webview2"] = "missing (" + e.GetType().Name + ")"; }
        try { if (Environment.ProcessPath is { } p) { byte[] bytes = File.ReadAllBytes(p); d["exeBytes"] = bytes.Length.ToString(); d["exeSha256"] = Convert.ToHexString(SHA256.HashData(bytes)).ToLowerInvariant(); } } catch (Exception) { }
        return d;
    }

    private static Task<SelfTestReport> RunAll(Form form, string exeDir) {
        var scrub = Scrubber.For(new[] {
            (Environment.GetFolderPath(Environment.SpecialFolder.UserProfile), "%USERPROFILE%"), (exeDir, "<program folder>"), (Path.GetTempPath().TrimEnd('\\'), "%TEMP%"),
            (Environment.UserName, "<user>"), (Environment.MachineName, "<machine>") });
        var all = new List<SelfCheck>(CoreChecks.All());
        void W(string name, Func<CancellationToken,Task<CheckOutcome>> run) => all.Add(new SelfCheck("windows: " + name, run, true));
        W("OS, architecture and runtime", _ => Task.FromResult(CheckOutcome.Pass($"{RuntimeInformation.OSDescription}; OS {RuntimeInformation.OSArchitecture}, process {RuntimeInformation.ProcessArchitecture}")));
        W("WebView2 runtime installed", _ => {
            try { return Task.FromResult(CheckOutcome.Pass("version " + CoreWebView2Environment.GetAvailableBrowserVersionString())); }
            catch (Exception e) { return Task.FromResult(CheckOutcome.Fail("WebView2 Runtime not found (" + e.GetType().Name + "); install the Evergreen runtime")); }
        });
        W("page adapter is embedded", _ => {
            using var s = Assembly.GetExecutingAssembly().GetManifestResourceStream("Proxymity.page-adapter.js");
            return Task.FromResult(s is { Length: > 0 } ? CheckOutcome.Pass($"{s.Length} bytes") : CheckOutcome.Fail("resource Proxymity.page-adapter.js missing"));
        });
        // Same rule and same root as the host start: prefix (exe folder's grandparent when the exe is at app\native), app, app\native, page, data folder.
        W("install, page and data folder ACL", _ => Task.FromResult(WindowsInstallAcl.CheckStartup(exeDir, Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Proxymity"))));
        W("settings folder writable", _ => FoldersWritable());
        W("user-data folder ACL", _ => Task.FromResult(WindowsInstallAcl.Check(Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),"Proxymity","webview2"))));
        W("launcher fails closed on a missing program", _ => MissingProgram());
        W("launcher round trip with cmd.exe through the pipes", RoundTrip);
        W("job object: closing the job ends the grandchild", JobKill);
        W("media: same-handle checks (file, ADS, junction, outside, folder)", ct => MediaHandles(ct));
        W("webview: source strings, adapter, frame isolation", ct => WebViewSmoke(form,ct));
        W("webview: production resource handler (page interception, network and media denial)", ct => ResourceHandlerSmoke(form,ct));
        return RunAsync(all, OperatingSystem.IsWindows(), TimeSpan.FromSeconds(60), scrub);
    }

    private static string Cmd => Path.Combine(Environment.SystemDirectory, "cmd.exe");

    private static Task<CheckOutcome> FoldersWritable() {
        string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Proxymity");
        Directory.CreateDirectory(Path.Combine(dir, "webview2")); string probe = Path.Combine(dir, "probe-" + Guid.NewGuid().ToString("N") + ".tmp");
        File.WriteAllText(probe, "x"); File.Delete(probe);
        return Task.FromResult(CheckOutcome.Pass("settings and webview2 folders can be created and written"));
    }

    private static async Task<CheckOutcome> MissingProgram() {
        try { await using var c = await new WindowsProcessLauncher(@"C:\proxymity-selftest-missing\nothing.exe", Array.Empty<string>(), Environment.SystemDirectory).LaunchAsync(default); return CheckOutcome.Fail("a missing program was launched"); }
        catch (Exception e) when (e is IOException or System.ComponentModel.Win32Exception) { return CheckOutcome.Pass("refused with " + e.GetType().Name); }
    }

    private static async Task<CheckOutcome> RoundTrip(CancellationToken cancel) {
        const string marker = "PROXYMITY-SELFTEST-PIPE-7F3A";
        var child = await new WindowsProcessLauncher(Cmd, Array.Empty<string>(), Environment.SystemDirectory).LaunchAsync(cancel);
        using var stop=cancel.Register(()=>{try{child.KillTree();}catch(Exception){}});
        try {
            await child.Stdin.WriteAsync(Encoding.ASCII.GetBytes($"echo {marker}\r\nexit\r\n"),cancel); await child.Stdin.FlushAsync(cancel);
            using var reader = new StreamReader(child.Stdout, Encoding.UTF8);
            int lines=0;bool found=false;string? line;
            while ((line=await reader.ReadLineAsync(cancel)) is not null) { lines++;if(line.Trim()==marker)found=true; }
            bool exited=await child.WaitAsync(TimeSpan.FromSeconds(10)).WaitAsync(cancel);
            return found && exited ? CheckOutcome.Pass($"echoed through stdin and stdout ({lines} lines), child exited") : CheckOutcome.Fail($"marker found {found}, child exited {exited}, {lines} lines");
        } finally { try { child.KillTree(); } catch(Exception) { } await child.DisposeAsync(); }
    }

    private static async Task<CheckOutcome> JobKill(CancellationToken cancel) {
        var t0 = DateTime.Now.AddSeconds(-2);
        var child = await new WindowsProcessLauncher(Cmd, Array.Empty<string>(), Environment.SystemDirectory).LaunchAsync(cancel);
        Process? ping = null; bool closed = false;
        using var stop=cancel.Register(()=>{try{child.KillTree();}catch(Exception){}});
        try {
            if (child is not IJobProcessSource source) return CheckOutcome.Fail("job process enumeration is unavailable");
            await child.Stdin.WriteAsync(Encoding.ASCII.GetBytes("ping -n 30 127.0.0.1\r\n"),cancel); await child.Stdin.FlushAsync(cancel);
            for (int i = 0; i < 80 && ping is null; i++) {
                var initial = source.JobProcessIds();
                foreach (int pid in initial) {
                    Process? candidate = null;
                    try {
                        candidate = Process.GetProcessById(pid);
                        if (!string.Equals(candidate.ProcessName, "ping", StringComparison.OrdinalIgnoreCase)) continue;
                        DateTime created = candidate.StartTime;
                        if (!OwnedProcessPolicy.IsVerified(pid, created, t0, source.JobProcessIds())) continue; // snapshot taken after the name and start time were read
                        ping = candidate; candidate = null; break;
                    } catch (Exception e) when (e is ArgumentException or InvalidOperationException or System.ComponentModel.Win32Exception) { }
                    finally { candidate?.Dispose(); }
                }
                if (ping is null) await Task.Delay(100,cancel);
            }
            if (ping is null) return CheckOutcome.Fail("an owned ping process was not found in the job");
            await child.DisposeAsync(); closed = true;
            try { await ping.WaitForExitAsync(cancel).WaitAsync(TimeSpan.FromSeconds(8),cancel); } catch(TimeoutException) { return CheckOutcome.Fail("the owned grandchild survived the job being closed"); }
            return CheckOutcome.Pass("owned ping ended within 8 s of the job handle closing");
        } finally {
            ping?.Dispose();
            if (!closed) { try { child.KillTree(); } catch (Exception) { } try { await child.DisposeAsync(); } catch (Exception) { } }
        }
    }

    private static int RunCmd(string arguments,CancellationToken cancel) {
        using var p = Process.Start(new ProcessStartInfo(Cmd, arguments) { UseShellExecute = false, CreateNoWindow = true })!;
        using var stop=cancel.Register(()=>{try{p.Kill(true);}catch(Exception){}});
        if (!p.WaitForExit(15000)) { try { p.Kill(true); } catch (Exception) { } return -1; }
        cancel.ThrowIfCancellationRequested();return p.ExitCode;
    }

    private static async Task<CheckOutcome> MediaHandles(CancellationToken cancel) {
        string root = Path.Combine(Path.GetTempPath(), "proxymity-selftest-" + Guid.NewGuid().ToString("N")), outDir = Path.Combine(root, "out"), outside = Path.Combine(root, "outside"), junction = Path.Combine(outDir, "jct"), clip = Path.Combine(outDir, "clip.mov");
        var notes = new List<string>();
        try {
            Directory.CreateDirectory(outDir); Directory.CreateDirectory(outside);
            File.WriteAllBytes(clip, new byte[] { 1, 2, 3, 4 }); File.WriteAllBytes(Path.Combine(outside, "secret.mov"), new byte[] { 9 });
            if (RunCmd($"/d /c mklink /J \"{junction}\" \"{outside}\"",cancel) != 0) return CheckOutcome.Fail("could not create the test junction with mklink /J");
            notes.Add(RunCmd($"/d /c echo x>\"{clip}:evil\"",cancel) == 0 ? "ADS created" : "ADS not created (name still tested)");
            string current = ""; using var access = new MediaAccess(new WindowsFileAuthority(), outDir, _ => Task.FromResult(new JsonObject { ["ok"] = true, ["path"] = current }));
            async Task<Stream?> Open(string path) { current = path; return await access.OpenAsync("proxymedia://p0123456789abcdef01234567"); }
            using (var good = await Open(clip)) { var buf = new byte[4]; if (good is null || await good.ReadAsync(buf) != 4 || buf[3] != 4) return CheckOutcome.Fail("a regular file inside the root was not served"); }
            foreach (var (name, path) in new[] { ("ADS name", clip + ":evil"), ("ADS default stream", clip + "::$DATA"), ("through a junction to outside", Path.Combine(junction, "secret.mov")), ("outside the root", Path.Combine(outside, "secret.mov")), ("a folder", outDir), ("device path", @"\\.\C:") }) {
                using var s = await Open(path); if (s is not null) return CheckOutcome.Fail("served: " + name);
            }
            return CheckOutcome.Pass("served the file inside the root; refused ADS, junction escape, outside file, folder, device path. " + string.Join("; ", notes));
        } finally {
            try { if (Directory.Exists(junction)) Directory.Delete(junction, false); } catch (Exception) { }
            try { Directory.Delete(root, true); } catch (Exception) { }
        }
    }

    private static Task<T> Ui<T>(Control c, Func<Task<T>> f) {
        var done = new TaskCompletionSource<T>(TaskCreationOptions.RunContinuationsAsynchronously);
        c.BeginInvoke(new Action(async () => { try { done.SetResult(await f()); } catch (Exception e) { done.SetException(e); } }));
        return done.Task;
    }

    private static async Task<CheckOutcome> WebViewSmoke(Form form,CancellationToken cancel) {
        string tmp = Path.Combine(Path.GetTempPath(), "proxymity-selftest-wv-" + Guid.NewGuid().ToString("N")), filePage = Path.Combine(tmp, "page.html");
        const string html = "<!doctype html><title>t</title><script>window.chrome.webview.postMessage('top');window.webkit.messageHandlers.proxy.postMessage('adapter');</script>"
            + "<iframe src='about:blank' onload=\"this.contentWindow.eval(&quot;window.chrome.webview.postMessage('frame')&quot;)\"></iframe>";
        Directory.CreateDirectory(tmp); File.WriteAllText(filePage, html);
        try {
            return await Ui(form, async () => {
                var env = await MediaEnvironment.CreateAsync(Path.Combine(tmp, "data"));
                foreach (var origin in new[]{PageOriginKind.Scheme,PageOriginKind.File}) {
                    var controller = await env.CreateCoreWebView2ControllerAsync(form.Handle);
                    try {
                        var web=controller.CoreWebView2;string url=OriginPolicy.Plan(origin,filePage).PageUrl;
                        bool top=false,adapter=false,frame=false,blocked=false,leaked=false;
                        var finished=new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
                        void Check() { if(top && adapter && frame && blocked)finished.TrySetResult(); }
                        var surface=new WebView2Surface(web,_=>{});
                        surface.MessageReceived += m=> { if(m.Origin==MessageOrigin.Frame){frame=true;Check();}return Task.CompletedTask; };
                        var router=new MessageRouter(url,(json,_)=>{
                            string? message=System.Text.Json.JsonSerializer.Deserialize<string>(json);
                            if(message=="top")top=true;else if(message=="adapter")adapter=true;else if(message=="frame")leaked=true;
                            Check();return Task.FromResult<JsonObject?>(null);
                        },message=>{if(message=="Blocked frame message"){blocked=true;Check();}});
                        SurfaceBinder.Attach(surface,url,router,_=>{});
                        await PageAdapter.InstallAsync(web);
                        web.AddWebResourceRequestedFilter("proxymedia://*",CoreWebView2WebResourceContext.All);
                        web.WebResourceRequested += (_,e)=>{if(e.Request.Uri==url)e.Response=env.CreateWebResourceResponse(new MemoryStream(Encoding.UTF8.GetBytes(html)),200,"OK","Content-Type: text/html; charset=utf-8");};
                        var loaded=new TaskCompletionSource<bool>(TaskCreationOptions.RunContinuationsAsynchronously);
                        web.NavigationCompleted += (_,e)=>loaded.TrySetResult(e.IsSuccess);
                        web.Navigate(url);
                        if(await Task.WhenAny(loaded.Task,Task.Delay(15000,cancel))!=loaded.Task || !await loaded.Task)return CheckOutcome.Fail(origin+": page did not load");
                        await Task.WhenAny(finished.Task,Task.Delay(5000,cancel));cancel.ThrowIfCancellationRequested();
                        await Task.Delay(250,cancel); // allow any delayed top-level leak to arrive before judging
                        if(!FrameProbe.Passed(top,adapter,frame,blocked,leaked))return CheckOutcome.Fail(origin+$": top={top}, adapter={adapter}, frame={frame}, blocked={blocked}, leak={leaked}");
                    } finally { controller.Close(); }
                }
                return CheckOutcome.Pass("Scheme and File: top and adapter arrived; frame arrived and was blocked by production wiring");
            });
        } finally { await Task.Delay(500); try { Directory.Delete(tmp,true); } catch(Exception) { } }
    }

    // Runs the SAME ResourceHandler the window uses. For each page origin: the page is served from the verified bytes (for the
    // File origin the file on disk says "disk", so a title of "intercepted" proves the file URL was intercepted, not read), a
    // network URL is answered 403 by the handler (it records the URL, so a DNS failure cannot pass for a denial), and a media-shaped
    // URL with no granted folder is refused too. Needs no network.
    private static async Task<CheckOutcome> ResourceHandlerSmoke(Form form,CancellationToken cancel) {
        string tmp = Path.Combine(Path.GetTempPath(), "proxymity-selftest-rh-" + Guid.NewGuid().ToString("N")), filePage = Path.Combine(tmp, "page.html");
        Directory.CreateDirectory(tmp); File.WriteAllText(filePage, "<!doctype html><title>disk</title>");
        byte[] served = Encoding.UTF8.GetBytes("<!doctype html><title>intercepted</title><p>ok</p>");
        const string network = "https://proxymity-selftest.invalid/denied", media = "proxymedia://p0123456789abcdef01234567";
        try {
            return await Ui(form, async () => {
                var env = await MediaEnvironment.CreateAsync(Path.Combine(tmp, "data"));
                var notes = new List<string>();
                foreach (var origin in new[] { PageOriginKind.Scheme, PageOriginKind.File }) {
                    var controller = await env.CreateCoreWebView2ControllerAsync(form.Handle);
                    try {
                        var web = controller.CoreWebView2; var plan = OriginPolicy.Plan(origin, filePage);
                        var handler = new ResourceHandler(env, plan, served, null, () => false, _ => { });
                        web.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All, CoreWebView2WebResourceRequestSourceKinds.All);
                        web.WebResourceRequested += handler.OnResource;
                        await GoAsync(web, plan.PageUrl, cancel);
                        string title = await web.ExecuteScriptAsync("document.title");
                        if (title != "\"intercepted\"") return CheckOutcome.Fail(origin + ": the page was not served from the verified bytes (title " + title + ")");
                        foreach (var (what, url) in new[] { ("network URL", network), ("media URL without a granted folder", media) }) {
                            await GoAsync(web, url, cancel);
                            if (handler.LastRefused != url) return CheckOutcome.Fail(origin + ": the handler did not refuse the " + what + " (last refused: " + LogText.Clean(handler.LastRefused) + ")");
                        }
                        notes.Add(origin + " ok");
                    } finally { controller.Close(); }
                }
                return CheckOutcome.Pass("page served from verified bytes, network and media URLs refused by the production handler: " + string.Join(", ", notes));
            });
        } finally { await Task.Delay(500); try { Directory.Delete(tmp, true); } catch (Exception) { } }
    }
    private static async Task GoAsync(CoreWebView2 web, string url, CancellationToken cancel) {
        var done = new TaskCompletionSource(TaskCreationOptions.RunContinuationsAsynchronously);
        void H(object? s, CoreWebView2NavigationCompletedEventArgs e) => done.TrySetResult();
        web.NavigationCompleted += H;
        try {
            web.Navigate(url);
            if (await Task.WhenAny(done.Task, Task.Delay(15000, cancel)) != done.Task) throw new TimeoutException("navigation to " + LogText.Clean(url, 60) + " did not finish");
        } finally { web.NavigationCompleted -= H; }
    }

    private static class ConsoleAttach {
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool AttachConsole(uint pid);
        [DllImport("kernel32.dll")] private static extern IntPtr GetStdHandle(int which);
        [DllImport("kernel32.dll", SetLastError = true)] private static extern bool SetStdHandle(int which, IntPtr handle);
        [DllImport("kernel32.dll", CharSet = CharSet.Unicode, SetLastError = true)] private static extern IntPtr CreateFileW(string name, uint access, uint share, IntPtr security, uint disposition, uint flags, IntPtr template);
        // Attach to the console of the program that started us, keeping any redirection (> file) the caller made.
        public static void Attach() {
            try {
                if (!AttachConsole(0xFFFFFFFF)) return;
                foreach (int which in new[] { -11, -12 }) {
                    IntPtr h = GetStdHandle(which);
                    if (h == IntPtr.Zero || h == new IntPtr(-1)) { IntPtr c = CreateFileW("CONOUT$", 0xC0000000, 3, IntPtr.Zero, 3, 0, IntPtr.Zero); if (c != new IntPtr(-1)) SetStdHandle(which, c); }
                }
                Console.SetOut(new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) { AutoFlush = true });
                Console.SetError(new StreamWriter(Console.OpenStandardError(), new UTF8Encoding(false)) { AutoFlush = true });
            } catch (Exception) { }
        }
    }
}
