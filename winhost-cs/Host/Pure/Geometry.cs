using System.Text.Json;

namespace ProxymityHost.Wiring;

public readonly record struct Rect(int X, int Y, int Width, int Height) {
    public int Right => X + Width;
    public int Bottom => Y + Height;
    public long IntersectionArea(Rect o) {
        long w = Math.Min(Right, o.Right) - Math.Max(X, o.X), h = Math.Min(Bottom, o.Bottom) - Math.Max(Y, o.Y);
        return w > 0 && h > 0 ? w * h : 0;
    }
}
public sealed record MonitorInfo(Rect WorkArea, int Dpi, bool Primary);
public sealed record SavedWindow(int X, int Y, int Width, int Height, bool Maximized, int Dpi);
public sealed record Placement(Rect Bounds, bool Maximized);

// Window size and position: pure logic. Sizes are physical pixels at the DPI of the monitor they were saved on.
public static class Geometry {
    public const int MinWidth = 960, MinHeight = 614, DefaultWidth = 1200, DefaultHeight = 774, Limit = 30000;
    public static Placement Place(SavedWindow? saved, IReadOnlyList<MonitorInfo> monitors) {
        var list = monitors.Count > 0 ? monitors : new[] { new MonitorInfo(new Rect(0, 0, 1920, 1040), 96, true) };
        var primary = list.FirstOrDefault(m => m.Primary) ?? list[0];
        if (!Valid(saved)) return new(Center(Fit(primary, DefaultWidth * primary.Dpi / 96, DefaultHeight * primary.Dpi / 96), primary.WorkArea), false);
        var s = saved!;
        var rect = new Rect(s.X, s.Y, s.Width, s.Height);
        var best = list.Select(m => (m, a: rect.IntersectionArea(m.WorkArea))).OrderByDescending(t => t.a).First();
        var target = best.a > 0 ? best.m : primary;
        double scale = (double)target.Dpi / (s.Dpi > 0 ? s.Dpi : 96);
        var size = Fit(target, (int)Math.Round(s.Width * scale), (int)Math.Round(s.Height * scale));
        Rect placed = best.a > 0 ? Clamp(new Rect(s.X, s.Y, size.Width, size.Height), target.WorkArea) : Center(size, target.WorkArea);
        return new(placed, s.Maximized);
    }
    private static bool Valid(SavedWindow? s) => s is not null && s.Width > 0 && s.Height > 0 && s.Width <= Limit && s.Height <= Limit
        && Math.Abs(s.X) <= Limit && Math.Abs(s.Y) <= Limit && s.Dpi is >= 0 and <= 1000;
    // Minimum size first (scaled to the monitor), then never larger than the work area.
    private static Rect Fit(MonitorInfo m, int w, int h) {
        int minW = MinWidth * m.Dpi / 96, minH = MinHeight * m.Dpi / 96;
        return new(0, 0, Math.Min(Math.Max(w, minW), m.WorkArea.Width), Math.Min(Math.Max(h, minH), m.WorkArea.Height));
    }
    private static Rect Clamp(Rect r, Rect wa) => new(Math.Clamp(r.X, wa.X, wa.Right - r.Width), Math.Clamp(r.Y, wa.Y, wa.Bottom - r.Height), r.Width, r.Height);
    private static Rect Center(Rect size, Rect wa) => new(wa.X + (wa.Width - size.Width) / 2, wa.Y + (wa.Height - size.Height) / 2, size.Width, size.Height);

    public const int MaxFileBytes = 4096;
    public static string Serialize(SavedWindow w) => JsonSerializer.Serialize(new { x = w.X, y = w.Y, width = w.Width, height = w.Height, maximized = w.Maximized, dpi = w.Dpi });
    public static SavedWindow? Parse(string? json) {
        if (string.IsNullOrWhiteSpace(json) || json.Length > MaxFileBytes) return null;
        try {
            using var d = JsonDocument.Parse(json); var r = d.RootElement;
            if (r.ValueKind != JsonValueKind.Object) return null;
            int I(string k) => r.GetProperty(k).GetInt32();
            bool max = r.TryGetProperty("maximized", out var mv) && mv.ValueKind is JsonValueKind.True;
            var s = new SavedWindow(I("x"), I("y"), I("width"), I("height"), max, r.TryGetProperty("dpi", out _) ? I("dpi") : 96);
            return Valid(s) ? s : null;
        } catch (Exception e) when (e is JsonException or KeyNotFoundException or InvalidOperationException or FormatException) { return null; }
    }
}
