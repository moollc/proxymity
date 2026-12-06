using System.Text;

namespace ProxymityHost.Wiring;

// One size-capped text log. Never throws. Callers pass short fixed messages, never renderer text,
// tokens or whole user paths.
public sealed class HostLog(string path, long cap = 512 * 1024, long keep = 256 * 1024) {
    private readonly object gate = new();
    public string Path { get; } = path;
    public void Write(string message) {
        lock (gate) {
            try {
                Trim();
                File.AppendAllText(Path, DateTime.UtcNow.ToString("yyyy-MM-ddTHH:mm:ss.fffZ") + " " + LogText.Clean(message, 600) + "\n", new UTF8Encoding(false));
            } catch (Exception) { }
        }
    }
    // Backend stderr is kept as the child wrote it (several lines at once), still capped.
    public void WriteRaw(string text) {
        lock (gate) { try { Trim(); File.AppendAllText(Path, text, new UTF8Encoding(false)); } catch (Exception) { } }
    }
    private void Trim() {
        var info = new FileInfo(Path);
        if (!info.Exists || info.Length <= cap) return;
        byte[] all = File.ReadAllBytes(Path);
        int start = all.Length - (int)keep;
        while (start < all.Length && all[start] != (byte)'\n') start++;
        File.WriteAllBytes(Path, all[Math.Min(start + 1, all.Length)..]);
    }
}
