using System.Text.Json.Nodes;
using ProxymityHost.Core;

namespace ProxymityHost.Wiring;

public enum MessageOrigin { TopLevel, Frame }
public sealed record WebMessage(MessageOrigin Origin, string Source, string Json);
public sealed class NavigationRequest(string uri, bool isMainFrame) {
    public string Uri { get; } = uri;
    public bool IsMainFrame { get; } = isMainFrame;
    public bool Cancel { get; set; }
}

// The one thin seam between the host policy and WebView2. The real adapter raises TopLevel only
// for the top document's WebMessageReceived and Frame for every CoreWebView2Frame message; the
// page can never choose which one it is.
public interface IWebSurface {
    event Action<NavigationRequest>? Navigating;
    event Func<WebMessage, Task>? MessageReceived;
    void PostReply(string json);
}

public sealed class MessageRouter(string pageUrl, Func<string, bool, Task<JsonObject?>> dispatch, Action<string> log) {
    // Returns the JSON reply to post to the page, or null (drop silently, as the Authority does).
    public async Task<string?> HandleAsync(WebMessage m) {
        if (m.Origin != MessageOrigin.TopLevel) { log("Blocked frame message"); return null; }
        if (!string.Equals(m.Source, pageUrl, StringComparison.Ordinal)) {
            log("Blocked message from different source: got " + LogText.Clean(m.Source) + " expected " + LogText.Clean(pageUrl));
            return null;
        }
        try { return (await dispatch(m.Json, true))?.ToJsonString(); }
        catch (Exception) { log("Bridge request failed"); return null; }
    }
}

public static class SurfaceBinder {
    public static void Attach(IWebSurface surface, string pageUrl, MessageRouter router, Action<string> log) {
        surface.Navigating += n => {
            if (!Authority.NavigationAllowed(n.Uri, n.IsMainFrame, pageUrl)) { n.Cancel = true; log(n.IsMainFrame ? "Blocked main-frame navigation" : "Blocked frame navigation"); }
        };
        surface.MessageReceived += async m => {
            string? reply = await router.HandleAsync(m);
            if (reply is not null) surface.PostReply(reply);
        };
    }
}

public enum RouteKind { Page, Media, MethodNotAllowed, Refuse }
public static class SchemeRouter {
    public static RouteKind Route(string uri,string method,OriginPlan plan) {
        bool page=string.Equals(uri,plan.PageUrl,StringComparison.Ordinal);
        bool media=Authority.MediaId(uri) is not null;
        if(!page && !media)return RouteKind.Refuse;
        if(!string.Equals(method,"GET",StringComparison.OrdinalIgnoreCase) && !string.Equals(method,"HEAD",StringComparison.OrdinalIgnoreCase))return RouteKind.MethodNotAllowed;
        return page ? RouteKind.Page : RouteKind.Media;
    }
}
