using System.Diagnostics;
using System.Text;
using System.Text.Json;

namespace ProxymityHost.Wiring;

public enum CheckStatus { Pass, Fail, Skip }
public readonly record struct CheckOutcome(CheckStatus Status, string Detail) {
    public static CheckOutcome Pass(string detail = "") => new(CheckStatus.Pass, detail);
    public static CheckOutcome Fail(string detail) => new(CheckStatus.Fail, detail);
    public static CheckOutcome Skip(string detail) => new(CheckStatus.Skip, detail);
}
public sealed class CheckFailed(string message) : Exception(message);
public sealed class SelfCheck {
    public string Name {get;} public Func<CancellationToken,Task<CheckOutcome>> Run {get;} public bool WindowsOnly {get;}
    public SelfCheck(string name,Func<Task<CheckOutcome>> run,bool windowsOnly=false):this(name,_=>run(),windowsOnly) { }
    public SelfCheck(string name,Func<CancellationToken,Task<CheckOutcome>> run,bool windowsOnly=false) { Name=name;Run=run;WindowsOnly=windowsOnly; }
}
public sealed record CheckResult(string Name, CheckStatus Status, string Detail, long Ms);

public sealed record SelfTestReport(IReadOnlyList<CheckResult> Results, bool IsWindows) {
    public int Passed => Results.Count(r => r.Status == CheckStatus.Pass);
    public int Failed => Results.Count(r => r.Status == CheckStatus.Fail);
    public int Skipped => Results.Count(r => r.Status == CheckStatus.Skip);
    // 0 only if nothing failed; a skip is acceptable only off Windows (Windows-only checks cannot run there).
    public int ExitCode => Failed == 0 && (Skipped == 0 || !IsWindows) && Results.Count > 0 ? 0 : 1;
}

public static class SelfTestRunner {
    public static void Is(bool condition, string what) { if (!condition) throw new CheckFailed(what); }
    public static async Task<SelfTestReport> RunAsync(IEnumerable<SelfCheck> checks, bool isWindows, TimeSpan perCheck, Func<string, string> scrub) {
        var results = new List<CheckResult>();
        foreach (var c in checks) {
            var sw = Stopwatch.StartNew(); CheckOutcome o;
            if (c.WindowsOnly && !isWindows) o = CheckOutcome.Skip("runs only on Windows");
            else {
                try {
                    using var cancel = new CancellationTokenSource();
                    var task = Task.Run(() => c.Run(cancel.Token));
                    if (await Task.WhenAny(task, Task.Delay(perCheck)) != task) {
                        cancel.Cancel();try { await task; } catch (Exception) { }
                        o = CheckOutcome.Fail($"timed out after {perCheck.TotalSeconds:0} s");
                    } else o = await task;
                } catch (CheckFailed e) { o = CheckOutcome.Fail(e.Message); }
                catch (Exception e) { o = CheckOutcome.Fail(e.GetType().Name + ": " + e.Message); }
            }
            results.Add(new(c.Name, o.Status, scrub(LogText.Clean(o.Detail, 400)), sw.ElapsedMilliseconds));
        }
        return new(results, isWindows);
    }
    public static string Table(SelfTestReport r) {
        var b = new StringBuilder();
        int w = r.Results.Count == 0 ? 10 : r.Results.Max(x => x.Name.Length);
        foreach (var x in r.Results) b.Append(x.Status.ToString().ToUpperInvariant().PadRight(5)).Append("  ").Append(x.Name.PadRight(w)).Append("  ").Append(x.Detail).Append('\n');
        b.Append($"\n{r.Passed} passed, {r.Failed} failed, {r.Skipped} skipped. Exit code {r.ExitCode}.\n");
        return b.ToString();
    }
    public static string Json(SelfTestReport r, IReadOnlyDictionary<string, string> info, DateTime startedUtc) {
        using var ms = new MemoryStream();
        using (var w = new Utf8JsonWriter(ms, new JsonWriterOptions { Indented = true })) {
            w.WriteStartObject();
            w.WriteNumber("schema", 1);
            w.WriteString("startedUtc", startedUtc.ToString("yyyy-MM-ddTHH:mm:ssZ"));
            w.WriteStartObject("environment"); foreach (var kv in info) w.WriteString(kv.Key, kv.Value); w.WriteEndObject();
            w.WriteStartObject("summary"); w.WriteNumber("passed", r.Passed); w.WriteNumber("failed", r.Failed); w.WriteNumber("skipped", r.Skipped); w.WriteNumber("exitCode", r.ExitCode); w.WriteEndObject();
            w.WriteStartArray("checks");
            foreach (var x in r.Results) { w.WriteStartObject(); w.WriteString("name", x.Name); w.WriteString("status", x.Status.ToString().ToUpperInvariant()); w.WriteString("detail", x.Detail); w.WriteNumber("ms", x.Ms); w.WriteEndObject(); }
            w.WriteEndArray(); w.WriteEndObject();
        }
        return Encoding.UTF8.GetString(ms.ToArray()) + "\n";
    }
}

// The result file must not carry the user's name, machine name or profile path.
public static class Scrubber {
    public static Func<string, string> For(IEnumerable<(string Find, string Replace)> pairs) {
        var list = pairs.Where(p => p.Find.Length >= 3).OrderByDescending(p => p.Find.Length).ToList();
        return s => { foreach (var (f, r) in list) s = s.Replace(f, r, StringComparison.OrdinalIgnoreCase); return s; };
    }
}
