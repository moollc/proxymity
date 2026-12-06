using System.Diagnostics;
using System.Runtime.InteropServices;
using System.Security.Cryptography;
using System.Text;
using System.Text.Json.Nodes;
using Microsoft.Web.WebView2.Core;
using ProxymityHost.Core;
using ProxymityHost.Wiring;

namespace ProxymityHost;

// The runnable window: arguments checked in Wiring, then backend, bridge, media gate, WebView2, window.
// Everything here is compile-only on the Mac; the decisions it relies on are tested in Tests.Wiring.
internal sealed class HostApp {
    private const long MaxPageBytes = 16 * 1024 * 1024;
    private static Mutex? instanceMutex;

    private readonly HostOptions o;
    private readonly string exeDir;
    private readonly WindowsFileAuthority fs = new();
    private HostLog log = null!, backendLog = null!;
    private TrackingLauncher tracking = null!;
    private BackendProtocol? protocol;
    private MediaGate media = null!;
    private Authority authority = null!;
    private ShutdownCoordinator shutdown = null!;
    private MainForm form = null!;
    private OriginPlan plan = null!;
    private CoreWebView2Environment? env;
    private CoreWebView2Controller? controller;
    private byte[]? pageBytes;
    private VerifiedPage? verifiedPage;
    private string token = "", runRoot = "", localRoot = "", dataDir = "";
    private volatile bool closing;
    private bool pageStarted;
    private int exitCode;

    private HostApp(HostOptions options, string exeDirectory) { o = options; exeDir = exeDirectory; }
    public static int Run(HostOptions options, string exeDirectory) => new HostApp(options, exeDirectory).Start();

    private int Fail(string message, int code) { Console.Error.WriteLine(message); log?.Write(message); return code; }

    private int Start() {
        Application.SetHighDpiMode(HighDpiMode.PerMonitorV2);
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.SetUnhandledExceptionMode(UnhandledExceptionMode.CatchException);
        dataDir = o.DataDir!;
        localRoot = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Proxymity");
        try {
            Directory.CreateDirectory(dataDir);Directory.CreateDirectory(localRoot);
            string webviewData=Path.Combine(localRoot,"webview2");Directory.CreateDirectory(webviewData);
            if(WindowsInstallAcl.Check(localRoot).Status!=CheckStatus.Pass || WindowsInstallAcl.Check(webviewData).Status!=CheckStatus.Pass)
                return Fail("The Proxymity user-data folder is not private; secure its permissions before starting.",2);
            // The install prefix, app, app\native, the page and the data folder, before the page is trusted (same rule as --selftest).
            var installAcl=WindowsInstallAcl.CheckStartup(exeDir,dataDir);
            if(installAcl.Status!=CheckStatus.Pass)return Fail("The Proxymity install or data folder is not private; secure its permissions before starting. "+installAcl.Detail,2);
        } catch (Exception e) { return Fail("The data or settings folder cannot be created: " + e.GetType().Name, 2); }
        log = new HostLog(Path.Combine(dataDir, "host.log"));
        backendLog = new HostLog(Path.Combine(dataDir, "backend.log"));

        instanceMutex = new Mutex(true, "Local\\ProxymityHost-" + Convert.ToHexString(SHA256.HashData(Encoding.UTF8.GetBytes(dataDir.ToLowerInvariant())))[..16], out bool first);
        if (!first) { log.Write("second launch: an instance is already running; exiting"); Console.Error.WriteLine("Proxymity is already running."); return 0; }
        log.Write("start; page origin " + o.Origin);

        string supervisor = WinPathLite.Combine(WinPathLite.Parent(o.Backend!)!, "supervisor.py");
        foreach (var f in new[] { o.Python!, o.Backend!, o.Page!, supervisor })
            if (!fs.RegularFile(f)) return Fail("A required file is missing: " + WinPathLite.FileName(f), 2);
        try {
            verifiedPage = PageTrust.Open(fs, WinPathLite.Parent(o.Page!) ?? exeDir, o.Page!, MaxPageBytes);
            plan = OriginPolicy.Plan(o.Origin, verifiedPage.FinalPath);
            pageBytes = verifiedPage.Bytes;
        } catch (Exception e) { return Fail("The page failed its install-folder verification: " + e.GetType().Name, 2); }
        token = Convert.ToHexString(RandomNumberGenerator.GetBytes(32));
        runRoot = Path.Combine(localRoot, "runs");
        try { Directory.CreateDirectory(runRoot); } catch (Exception e) { return Fail("The run folder cannot be created: " + e.GetType().Name, 2); }

        Environment.SetEnvironmentVariable("PROXY_SUPERVISOR_REPORT", Path.Combine(dataDir, "supervisor-shutdown.json"));
        var args = new List<string> { supervisor, o.Backend!, "--settings", Path.Combine(dataDir, "backend-settings.json"), "--profiles", Path.Combine(dataDir, "backend-profiles.json"), "--recent", Path.Combine(dataDir, "backend-recent.json") };
        string cwd = Directory.Exists(Environment.CurrentDirectory) ? Environment.CurrentDirectory : WinPathLite.Parent(o.Backend!)!;
        tracking = new TrackingLauncher(new WindowsProcessLauncher(o.Python!, args, cwd));
        try { protocol = Task.Run(() => BackendProtocol.StartAsync(tracking, backendLog.WriteRaw)).GetAwaiter().GetResult(); }
        catch (Exception e) { return Fail("The backend could not start: " + e.GetType().Name + " " + LogText.Clean(e.Message, 200), 1); }
        log.Write("backend started");

        Func<JsonObject, Task<JsonObject>> backend = async envelope => {
            if (closing) throw new IOException("closing");
            string reply = await protocol!.ExchangeAsync(envelope.ToJsonString());
            return JsonNode.Parse(reply) as JsonObject ?? throw new InvalidDataException("backend reply is not an object");
        };
        media = new MediaGate(fs, backend, log.Write);
        // A successful host-only grant is also the moment the media root changes (same canonical folder the Authority just accepted).
        Func<JsonObject, Task<JsonObject>> observed = async envelope => {
            var reply = await backend(envelope);
            if (envelope["kind"]?.GetValue<string>() == "grant" && reply["ok"]?.GetValue<bool>() == true && envelope["payload"]?["output_dir"]?.GetValue<string>() is string dir) { media.SetRoot(dir); log.Write("output folder granted"); }
            return reply;
        };
        authority = new Authority(token, runRoot, fs, observed, Choose, Open, ReadPresetFile);
        authority.Failure = e => log.Write("request failed: " + e.GetType().Name + " " + LogText.Clean(e.Message, 200));
        RestoreRememberedOutput();

        form = new MainForm(BeginShutdown);
        shutdown = new ShutdownCoordinator(() => { closing = true; media.ClearRoot(); },
            grace => protocol is null ? Task.CompletedTask : protocol.ShutdownAsync(grace),
            () => tracking.KillTree(), () => OnUi(Finish), log.Write, TimeSpan.FromSeconds(15), TimeSpan.FromSeconds(25));
        Application.ThreadException += (_, e) => Emergency("ui exception " + e.Exception.GetType().Name);
        AppDomain.CurrentDomain.UnhandledException += (_, e) => Emergency("unhandled exception " + (e.ExceptionObject as Exception)?.GetType().Name);
        TaskScheduler.UnobservedTaskException += (_, e) => { e.SetObserved(); Emergency("unobserved task exception " + e.Exception.InnerException?.GetType().Name); };
        Microsoft.Win32.SystemEvents.SessionEnding += (_, _) => Emergency("session ending");
        _ = Task.Run(WatchBackend);

        string? pageDir = WinPathLite.Parent(o.Page!), iconPath = pageDir is null || WinPathLite.Parent(pageDir) is not { } app ? null : WinPathLite.Combine(app, "resources", "Proxymity.ico");
        try { if (iconPath is not null && File.Exists(iconPath)) form.Icon = new Icon(iconPath); } catch (Exception) { }
        RestoreGeometry();
        form.GeometryChanged += SaveGeometry;
        form.Shown += async (_, _) => { try { await InitWebAsync(); } catch (Exception e) { InitFailed(e); } };
        Application.Run(form);
        log.Write("exit " + exitCode);
        return exitCode;
    }

    // ---- browser -----------------------------------------------------------------------------
    private async Task InitWebAsync() {
        env = await MediaEnvironment.CreateAsync(Path.Combine(localRoot, "webview2"));
        controller = await env.CreateCoreWebView2ControllerAsync(form.Handle);
        form.Controller = controller; controller.Bounds = form.ClientRectangle; controller.IsVisible = true;
        var web = controller.CoreWebView2;
        var surface = new WebView2Surface(web, log.Write);
        surface.BrowserGone += reason => OnUi(() => { exitCode = 1; log.Write("browser component gone: " + reason); BeginShutdown("browser component stopped"); MessageBox.Show("The Proxymity browser stopped. The backend is closing.", "Proxymity stopped", MessageBoxButtons.OK, MessageBoxIcon.Error); });
        await PageAdapter.InstallAsync(web);
        SurfaceBinder.Attach(surface, plan.PageUrl, new MessageRouter(plan.PageUrl, authority.Dispatch, log.Write), log.Write);
        web.AddWebResourceRequestedFilter("*", CoreWebView2WebResourceContext.All, CoreWebView2WebResourceRequestSourceKinds.All);
        var resources = new ResourceHandler(env, plan, pageBytes, (uri, range) => media.RespondAsync(uri, range), () => closing, log.Write);
        web.WebResourceRequested += resources.OnResource;
        controller.AcceleratorKeyPressed += OnKey;
        web.NavigationCompleted += (_, e) => {
            if(pageStarted)return;
            if(!CompletionPolicy.StartPage(e.IsSuccess,web.Source,plan.PageUrl)) {
                exitCode=1;log.Write("page navigation failed or source differed: "+LogText.Clean(web.Source));BeginShutdown("page verification failed");return;
            }
            pageStarted=true;_ = PageAdapter.StartAsync(web, token);
        };
        web.Navigate(plan.PageUrl);
    }
    private void InitFailed(Exception e) {
        exitCode = 1; log.Write("browser component failed to start: " + e.GetType().Name + " " + LogText.Clean(e.Message, 200));
        MessageBox.Show(form, "Proxymity could not start its browser component (Microsoft Edge WebView2). Make sure the WebView2 Runtime is installed.\n\nLog: " + log.Path, "Proxymity", MessageBoxButtons.OK, MessageBoxIcon.Error);
        BeginShutdown("browser component failed");
    }
    private void OnKey(object? sender, CoreWebView2AcceleratorKeyPressedEventArgs e) {
        if (e.KeyEventKind is not (CoreWebView2KeyEventKind.KeyDown or CoreWebView2KeyEventKind.SystemKeyDown)) return;
        var m = Control.ModifierKeys;
        var a = ShortcutMap.Decide((m & Keys.Control) != 0, (m & Keys.Alt) != 0, (m & Keys.Shift) != 0, e.VirtualKey);
        if (a == ShortcutAction.None) return;
        e.Handled = true; BeginShutdown(a == ShortcutAction.Quit ? "quit requested" : "window closed");
    }

    // ---- host-owned actions --------------------------------------------------------------------
    private void RestoreRememberedOutput() {
        string settingsPath = Path.Combine(dataDir, "backend-settings.json");
        string? remembered = null;
        try {
            if (!File.Exists(settingsPath) || new FileInfo(settingsPath).Length > 262144) return;
            var node = JsonNode.Parse(File.ReadAllText(settingsPath)) as JsonObject;
            remembered = node?["output"]?.GetValue<string>();
        } catch (Exception) { return; }
        if (string.IsNullOrWhiteSpace(remembered)) return;
        bool granted = Task.Run(() => authority.TryGrantRememberedAsync(remembered)).GetAwaiter().GetResult();
        log.Write(granted ? "remembered output folder re-granted at start" : "remembered output folder not re-granted (missing or not writable)");
    }
    // One folder dialog at a time is enforced by the Authority; this only shows it on the UI thread.
    private Task<string?> Choose(string action) {
        var done = new TaskCompletionSource<string?>(TaskCreationOptions.RunContinuationsAsynchronously);
        if (closing) { done.SetResult(null); return done.Task; }
        void Show() {
            try {
                if (action == "burnin_import_file") {
                    using var fd = new OpenFileDialog {
                        Title = "Import Burn-In Preset",
                        Filter = "Burn-In Preset (*.xml;*.preset)|*.xml;*.preset|XML Files (*.xml)|*.xml|Preset Files (*.preset)|*.preset|All Files (*.*)|*.*",
                        CheckFileExists = true,
                        Multiselect = false,
                        RestoreDirectory = true
                    };
                    done.SetResult(fd.ShowDialog(form) == DialogResult.OK && !string.IsNullOrEmpty(fd.FileName) ? fd.FileName : null);
                    return;
                }
                using var d = new FolderBrowserDialog { Description = action == "choose_output" ? "Choose the output folder" : "Choose a saved run folder", UseDescriptionForTitle = true, ShowNewFolderButton = action == "choose_output" };
                if (action == "choose_run" && Directory.Exists(runRoot)) d.InitialDirectory = runRoot;
                done.SetResult(d.ShowDialog(form) == DialogResult.OK && !string.IsNullOrEmpty(d.SelectedPath) ? d.SelectedPath : null);
            } catch (Exception e) { done.SetException(e); }
        }
        OnUi(Show);
        return done.Task;
    }
    private byte[]? ReadPresetFile(string path) {
        try {
            if (!fs.RegularFile(path)) return null;
            using var stream = new FileStream(path, FileMode.Open, FileAccess.Read, FileShare.Read);
            if (stream.Length > Authority.MaxBurninFileBytes) return new byte[Authority.MaxBurninFileBytes + 1];
            using var ms = new MemoryStream();
            byte[] buf = new byte[8192];
            int n;
            while ((n = stream.Read(buf, 0, buf.Length)) > 0) {
                if (ms.Length + n > Authority.MaxBurninFileBytes) return new byte[Authority.MaxBurninFileBytes + 1];
                ms.Write(buf, 0, n);
            }
            return ms.ToArray();
        } catch (Exception) { return null; }
    }
    // Called only after the Authority has decided the path is inside the granted output or run folder.
    private void Open(string path) {
        string plain = WinPathLite.StripVerbatim(path);
        var cmd = ExplorerCommand.Build(plain, fs.Directory(plain), Environment.GetFolderPath(Environment.SpecialFolder.Windows));
        if (cmd is null) { log.Write("open refused: unusable path"); return; }
        try { using var p = Process.Start(new ProcessStartInfo(cmd.Value.File, cmd.Value.Arguments) { UseShellExecute = false }); log.Write("opened an item inside the granted folders"); }
        catch (Exception e) { log.Write("open failed: " + e.GetType().Name); }
    }

    // ---- window geometry -------------------------------------------------------------------------
    private string GeometryFile => Path.Combine(localRoot, "window.json");
    private void RestoreGeometry() {
        SavedWindow? saved = null;
        try { if (File.Exists(GeometryFile) && new FileInfo(GeometryFile).Length <= Geometry.MaxFileBytes) saved = Geometry.Parse(File.ReadAllText(GeometryFile)); } catch (Exception) { }
        var monitors = Screen.AllScreens.Select(s => new MonitorInfo(new Rect(s.WorkingArea.X, s.WorkingArea.Y, s.WorkingArea.Width, s.WorkingArea.Height), NativeMonitor.Dpi(s), s.Primary)).ToList();
        var p = Geometry.Place(saved, monitors);
        form.Bounds = new Rectangle(p.Bounds.X, p.Bounds.Y, p.Bounds.Width, p.Bounds.Height);
        if (p.Maximized) form.WindowState = FormWindowState.Maximized;
    }
    private void SaveGeometry() {
        try {
            var b = form.WindowState == FormWindowState.Normal ? form.Bounds : form.RestoreBounds;
            string tmp = GeometryFile + ".tmp";
            File.WriteAllText(tmp, Geometry.Serialize(new SavedWindow(b.X, b.Y, b.Width, b.Height, form.WindowState == FormWindowState.Maximized, form.DeviceDpi)));
            File.Move(tmp, GeometryFile, true);
        } catch (Exception) { }
    }

    // ---- shutdown and failure -------------------------------------------------------------------------
    private void OnUi(Action a) { if (form is { IsHandleCreated: true, InvokeRequired: true }) form.BeginInvoke(a); else a(); }
    private void BeginShutdown(string reason) => OnUi(() => { form.Hide(); _ = shutdown.BeginAsync(reason); });
    private void Finish() {
        try {
            var report = Path.Combine(dataDir, "supervisor-shutdown.json");
            if (File.Exists(report) && JsonNode.Parse(File.ReadAllText(report)) is JsonObject r) log.Write("supervisor shutdown report: survivors=" + ((r["survivors"] as JsonArray)?.Count.ToString() ?? "n/a"));
        } catch (Exception) { }
        media.Dispose();
        verifiedPage?.Dispose();
        try { controller?.Close(); } catch (Exception) { }
        form.AllowClose = true; form.Close();
    }
    private void Emergency(string reason) {
        exitCode=1;
        try { EmergencyEscalation.Run(shutdown,()=>tracking?.KillTree(),reason); }
        catch(Exception e) { log?.Write("emergency termination failed: "+e.GetType().Name); }
        Environment.Exit(1);
    }
    private async Task WatchBackend() {
        string message="The Proxymity backend stopped unexpectedly.";
        try {
            if(!await tracking.Current!.WaitAsync(TimeSpan.FromDays(40)))message="The Proxymity backend could not be monitored.";
        } catch(Exception e) { log.Write("backend watch failed: "+e.GetType().Name);message="The Proxymity backend could not be monitored."; }
        if(shutdown.Started)return;
        exitCode=1;log.Write("backend stopped or monitor failed");
        OnUi(()=>{ BeginShutdown("backend stopped or monitor failed");MessageBox.Show(message+" Any running job is being stopped.\n\nLog: "+log.Path,"Proxymity stopped",MessageBoxButtons.OK,MessageBoxIcon.Error); });
    }

    private static class NativeMonitor {
        [DllImport("user32.dll")] private static extern IntPtr MonitorFromPoint(Point pt, uint flags);
        [DllImport("shcore.dll")] private static extern int GetDpiForMonitor(IntPtr monitor, int type, out uint x, out uint y);
        public static int Dpi(Screen s) {
            try { var m = MonitorFromPoint(new Point(s.Bounds.X + s.Bounds.Width / 2, s.Bounds.Y + s.Bounds.Height / 2), 2); if (GetDpiForMonitor(m, 0, out uint x, out _) == 0 && x > 0) return (int)x; }
            catch (Exception) { }
            return 96;
        }
    }
}
