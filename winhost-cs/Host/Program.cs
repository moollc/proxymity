using ProxymityHost.Wiring;

namespace ProxymityHost;

internal static class Program {
    [STAThread]
    private static int Main(string[] args) {
        string exeDir = Path.GetDirectoryName(Environment.ProcessPath) ?? AppContext.BaseDirectory;
        var options = HostArgs.Parse(args, exeDir);
        switch (options.Mode) {
            case RunMode.SelfTest: return SelfTest.Run(exeDir);
            case RunMode.Run: return HostApp.Run(options, exeDir);
            default:
                Console.Error.WriteLine(options.Error);
                try {
                    string dir = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData), "Proxymity");
                    Directory.CreateDirectory(dir); new HostLog(Path.Combine(dir, "host-startup.log")).Write("refused to start: " + options.Error);
                } catch (Exception) { }
                if (args.Length == 0) MessageBox.Show("Start Proxymity from DaVinci Resolve (Workspace > Scripts > Proxymity).\n\nTo check this PC, run:  Proxymity.exe --selftest", "Proxymity", MessageBoxButtons.OK, MessageBoxIcon.Information);
                return 2;
        }
    }
}
