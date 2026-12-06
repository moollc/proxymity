namespace ProxymityHost.Wiring;

// Window close, Ctrl+W/Ctrl+Q, backend death and any host exception all land here.
// Order: stop accepting page requests, end the backend (graceful then forced), then clean up.
public sealed class ShutdownCoordinator(Action stopAccepting, Func<TimeSpan, Task> endBackend, Action killTree, Action cleanup, Action<string> log, TimeSpan grace, TimeSpan hardLimit) {
    private readonly object gate = new();
    private Task? run;
    public bool Started { get { lock (gate) return run is not null; } }
    public Task BeginAsync(string reason) { lock (gate) return run ??= RunAsync(reason); }
    private async Task RunAsync(string reason) {
        log("shutdown: " + reason);
        Try(stopAccepting, "stop accepting");
        bool ended = false;
        try {
            var end = endBackend(grace);
            if (await Task.WhenAny(end, Task.Delay(hardLimit)) == end) { await end; ended = true; }
            else log("backend did not end in time");
        } catch (Exception e) { log("backend end failed: " + e.GetType().Name); }
        if (!ended) Try(killTree, "kill tree");
        Try(cleanup, "cleanup");
        log("shutdown complete");
    }
    // Synchronous last resort for unhandled exceptions: no awaiting, the child tree must die.
    public void Emergency(string reason) {
        log("emergency: " + reason);
        Try(stopAccepting, "stop accepting");
        Try(killTree, "kill tree");
    }
    private void Try(Action a, string what) { try { a(); } catch (Exception e) { log(what + " failed: " + e.GetType().Name); } }
}

public static class EmergencyEscalation {
    public static void Run(ShutdownCoordinator? coordinator,Action fallback,string reason) {
        if(coordinator is null)fallback();else coordinator.Emergency(reason);
    }
}
