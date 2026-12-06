using Microsoft.Web.WebView2.Core;
using ProxymityHost.Core;
using ProxymityHost.Wiring;

namespace ProxymityHost;

// Every request the page's browser makes goes through here (filter "*", all contexts, all source kinds): the verified
// page, media by id, 405 for other methods, and 403 for everything else including the whole network. Used by the real
// window and by the self-test, so the self-test exercises this code and not a copy of it.
internal sealed class ResourceHandler(CoreWebView2Environment env,OriginPlan plan,byte[]? pageBytes,Func<string,string?,Task<MediaResponse>>? media,Func<bool> closing,Action<string> log) {
    internal const string PageHeaders = "Content-Type: text/html; charset=utf-8\r\nCache-Control: no-store\r\nX-Content-Type-Options: nosniff\r\nContent-Security-Policy: default-src 'none'; img-src data:; media-src proxymedia://*; style-src 'unsafe-inline'; script-src 'unsafe-inline'; connect-src 'none'; frame-src 'none'; object-src 'none'; base-uri 'none'\r\n";
    internal const string RefuseHeaders = "Content-Length: 0\r\nCache-Control: no-store\r\n";
    private int loggedMediaUri;
    // The last URL this handler refused with 403 (the self-test reads it to prove the handler saw a network request).
    public string? LastRefused { get; private set; }

    public async void OnResource(object? sender, CoreWebView2WebResourceRequestedEventArgs e) {
        var deferral = e.GetDeferral();
        string uri = "";
        try {
            uri = e.Request.Uri;
            if (uri.StartsWith("proxymedia://p", StringComparison.OrdinalIgnoreCase) && Interlocked.Exchange(ref loggedMediaUri, 1) == 0)
                log("first media request URI: " + LogText.Clean(uri, 200));
            switch (SchemeRouter.Route(uri, e.Request.Method, plan)) {
                case RouteKind.Page when pageBytes is not null:
                    var body = string.Equals(e.Request.Method,"HEAD",StringComparison.OrdinalIgnoreCase) ? Stream.Null : new MemoryStream(pageBytes,false);
                    e.Response = env.CreateWebResourceResponse(body, 200, "OK", PageHeaders + $"Content-Length: {pageBytes.Length}\r\n"); break;
                case RouteKind.Media when !closing() && media is not null:
                    var r = await media(uri, e.Request.Headers.Contains("Range") ? e.Request.Headers.GetHeader("Range") : null);
                    if(string.Equals(e.Request.Method,"HEAD",StringComparison.OrdinalIgnoreCase)) { r.Body.Dispose();e.Response=env.CreateWebResourceResponse(Stream.Null,r.Status,r.Reason,r.Headers); }
                    else e.Response = env.CreateWebResourceResponse(r.Body, r.Status, r.Reason, r.Headers); break;
                case RouteKind.MethodNotAllowed:
                    e.Response=env.CreateWebResourceResponse(Stream.Null,405,"Method Not Allowed",RefuseHeaders+"Allow: GET, HEAD\r\n");break;
                default:
                    LastRefused = uri; e.Response = env.CreateWebResourceResponse(Stream.Null, 403, "Forbidden", RefuseHeaders); break;
            }
        } catch (Exception) { LastRefused = uri; e.Response = env.CreateWebResourceResponse(Stream.Null, 403, "Forbidden", RefuseHeaders); }
        finally { deferral.Complete(); }
    }
}
