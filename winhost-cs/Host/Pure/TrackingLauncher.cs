using ProxymityHost.Core;

namespace ProxymityHost.Wiring;

// Remembers the one launched child so an emergency path can kill its tree without BackendProtocol.
public sealed class TrackingLauncher(IProcessLauncher inner) : IProcessLauncher {
    private volatile IChildProcess? current;
    public IChildProcess? Current => current;
    public async Task<IChildProcess> LaunchAsync(CancellationToken cancellation) {
        var child = await inner.LaunchAsync(cancellation);
        current = child;
        return child;
    }
    public void KillTree() => current?.KillTree();
}
