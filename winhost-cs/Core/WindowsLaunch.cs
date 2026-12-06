using System.Text;

namespace ProxymityHost.Core;

public static class WindowsCommandLine {
    // For individual arguments after argv[0], per Microsoft CRT parsing rules.
    public static string Quote(string value) {
        ArgumentNullException.ThrowIfNull(value);
        if(value.Contains('\0'))throw new ArgumentException("NUL in argument");
        var b=new StringBuilder("\"");int slashes=0;
        foreach(char c in value) {
            if(c=='\\') { slashes++;continue; }
            if(c=='"') { b.Append('\\',slashes*2+1);b.Append('"');slashes=0;continue; }
            b.Append('\\',slashes);slashes=0;b.Append(c);
        }
        b.Append('\\',slashes*2);b.Append('"');return b.ToString();
    }
}
public static class NativeLaunchPolicy {
    public static void RequireJobAttribute(Func<bool> configure) {
        if(!configure())throw new InvalidOperationException("Could not configure creation-time process job");
    }
}
// CreateSuspended must request creation-time job membership; AssignJob verifies
// that membership before Resume. The transaction owns every uncommitted handle.
// Abort must terminate a created child and close every partially acquired resource.
public interface IWinLaunchTransaction : IAsyncDisposable {
    void CreatePipes(); void CreateJob(); void CreateSuspended(); void AssignJob(); void Resume();
    IChildProcess Commit(); void Abort();
}
public sealed class WinLaunchCoordinator(Func<IWinLaunchTransaction> factory):IProcessLauncher {
    public async Task<IChildProcess> LaunchAsync(CancellationToken cancellation) {
        cancellation.ThrowIfCancellationRequested();await using var t=factory();
        try { t.CreatePipes();t.CreateJob();t.CreateSuspended();t.AssignJob();t.Resume();return t.Commit(); }
        catch { t.Abort();throw; }
    }
}
