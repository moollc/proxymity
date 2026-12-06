namespace ProxymityHost.Wiring;

public enum PageOriginKind { Scheme, File }

// THE constant (brief W2G item 3). Scheme = the host serves the page itself from the registered
// proxymedia scheme (non-opaque, secure origin). File = file:// page, media from the scheme.
// A PC test decides; `--page-origin=file|scheme` overrides it for that test only.
public static class PageOriginSetting {
    public const PageOriginKind PageOrigin = PageOriginKind.Scheme;
}

public sealed record OriginPlan(PageOriginKind Kind, string PageUrl, bool HostServesPage);

public static class OriginPolicy {
    public const string Scheme = "proxymedia";
    public const string SchemeHost = "app";
    public static OriginPlan Plan(PageOriginKind kind, string normalizedPagePath) => kind switch {
        PageOriginKind.Scheme => new(kind, $"{Scheme}://{SchemeHost}/{HostArgs.PageName}", true),
        PageOriginKind.File => new(kind, FileUrl(normalizedPagePath), false),
        _ => throw new ArgumentOutOfRangeException(nameof(kind)),
    };
    // Same spelling WebView2 reports in Source (file:///C:/dir/Proxymity-page.html). Unproven on a PC for
    // unusual characters; a mismatch fails closed (messages are blocked and the log shows both URLs).
    public static string FileUrl(string normalizedPath) => new Uri(normalizedPath).AbsoluteUri;
}
