namespace ProxymityHost.Wiring;

// A PID is accepted only if it is in a job snapshot taken AFTER its name and start time were read, and it was created
// during this test. .NET keeps no OS handle after Process.StartTime, so there is no handle to retain; the later snapshot
// and the creation time are what exclude a reused PID.
public static class OwnedProcessPolicy {
    public static bool IsVerified(int pid,DateTime started,DateTime earliest,IReadOnlyCollection<int> snapshotAfterOpen) =>
        started>=earliest && snapshotAfterOpen.Contains(pid);
}
