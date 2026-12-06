using System.Text.Json.Nodes;
using ProxymityHost.Core;

namespace ProxymityHost.Wiring;

// MediaAccess keeps one media root open for the life of a grant; every output-folder grant needs a new one.
// The gate swaps it. A request in flight keeps its own access object until it has opened its file.
public sealed class MediaGate(IMediaFileAuthority fs, Func<JsonObject, Task<JsonObject>> backend, Action<string> log) : IDisposable {
    private sealed class Slot(MediaAccess access) { public readonly MediaAccess Access = access; public readonly MediaResponder Responder = new(access); public int Leases; public bool Retired; }
    private readonly object gate = new();
    private Slot? slot;
    private bool disposed;
    public bool HasRoot { get { lock (gate) return slot is not null; } }
    public void SetRoot(string rootPath) {
        Slot fresh;
        try { fresh = new Slot(new MediaAccess(fs, rootPath, backend)); }
        catch (Exception e) when (e is IOException or UnauthorizedAccessException or ArgumentException or System.ComponentModel.Win32Exception) { log("media root refused: " + e.GetType().Name); ClearRoot(); return; }
        Slot? old;
        lock (gate) { if (disposed) { fresh.Access.Dispose(); return; } old = slot; slot = fresh; }
        Retire(old);
    }
    public void ClearRoot() { Slot? old; lock (gate) { old = slot; slot = null; } Retire(old); }
    private void Retire(Slot? s) {
        if (s is null) return;
        bool dispose; lock (gate) { s.Retired = true; dispose = s.Leases == 0; }
        if (dispose) s.Access.Dispose();
    }
    public async Task<MediaResponse> RespondAsync(string uri, string? range) {
        Slot? s; lock (gate) { s = slot; if (s is not null) s.Leases++; }
        if (s is null) return new(403, "Forbidden", "Content-Length: 0\r\nCache-Control: no-store\r\n", Stream.Null);
        try { return await s.Responder.RespondAsync(uri, range); }
        finally { bool dispose; lock (gate) { s.Leases--; dispose = s.Retired && s.Leases == 0; } if (dispose) s.Access.Dispose(); }
    }
    public void Dispose() { Slot? old; lock (gate) { disposed = true; old = slot; slot = null; } Retire(old); }
}
