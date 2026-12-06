using Microsoft.Web.WebView2.Core;
using ProxymityHost.Wiring;

namespace ProxymityHost;

// The only class that touches CoreWebView2 policy. Everything decided about a message or a
// navigation is decided in Wiring (tested); this adapter only translates events and fixes settings.
internal sealed class WebView2Surface : IWebSurface {
    private readonly CoreWebView2 web;
    public event Action<NavigationRequest>? Navigating;
    public event Func<WebMessage, Task>? MessageReceived;
    public event Action<string>? BrowserGone;

    public WebView2Surface(CoreWebView2 web, Action<string> log) {
        this.web = web;
        var s = web.Settings;
        s.AreDevToolsEnabled = false;
        s.AreDefaultContextMenusEnabled = false;
        s.AreBrowserAcceleratorKeysEnabled = false;
        s.AreDefaultScriptDialogsEnabled = false;
        s.AreHostObjectsAllowed = false;
        s.IsStatusBarEnabled = false;
        s.IsZoomControlEnabled = false;
        s.IsGeneralAutofillEnabled = false;
        s.IsPasswordAutosaveEnabled = false;
        s.IsSwipeNavigationEnabled = false;
        s.IsPinchZoomEnabled = false;
        web.NavigationStarting += (_, e) => { var n = new NavigationRequest(e.Uri, true); Navigating?.Invoke(n); if (n.Cancel) e.Cancel = true; };
        web.FrameNavigationStarting += (_, e) => { var n = new NavigationRequest(e.Uri, false); Navigating?.Invoke(n); if (n.Cancel) e.Cancel = true; };
        web.NewWindowRequested += (_, e) => { e.Handled = true; log("Blocked new window"); };
        web.LaunchingExternalUriScheme += (_, e) => { e.Cancel = true; log("Blocked external URI"); };
        web.DownloadStarting += (_, e) => { e.Cancel = true; e.Handled = true; log("Blocked download"); };
        web.PermissionRequested += (_, e) => { e.State = CoreWebView2PermissionState.Deny; log("Denied a permission request"); };
        web.ProcessFailed += (_, e) => {
            log("WebView2 process failed: " + e.ProcessFailedKind);
            if (BrowserFailurePolicy.Critical(e.ProcessFailedKind.ToString())) BrowserGone?.Invoke(e.ProcessFailedKind.ToString());
        };
        // Top-level document messages and frame messages are different events; the page cannot pick which one it uses.
        web.WebMessageReceived += async (_, e) => await Raise(MessageOrigin.TopLevel, e.Source, e.WebMessageAsJson);
        web.FrameCreated += (_, f) => f.Frame.WebMessageReceived += async (_, e) => await Raise(MessageOrigin.Frame, e.Source, e.WebMessageAsJson);
    }
    private async Task Raise(MessageOrigin origin, string source, string json) {
        var handler = MessageReceived; if (handler is null) return;
        try { await handler(new WebMessage(origin, source, json)); } catch (Exception) { }
    }
    public void PostReply(string json) => web.PostWebMessageAsJson(json);
}
