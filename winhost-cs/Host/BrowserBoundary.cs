using Microsoft.Web.WebView2.Core;
using ProxymityHost.Core;

namespace ProxymityHost;

// Wired only by a future complete host; this class does not launch a browser itself.
// The top-level WebMessageReceived event is distinct from frame WebMessageReceived.
internal static class BrowserBoundary {
    public static async Task InstallAsync(CoreWebView2 web,string pageUrl,Func<string,Task<string?>> dispatch,Action<string> log) {
        web.Settings.AreDevToolsEnabled=false;
        web.Settings.AreDefaultContextMenusEnabled=false;
        web.Settings.AreBrowserAcceleratorKeysEnabled=false;
        web.Settings.AreDefaultScriptDialogsEnabled=false;
        web.NavigationStarting+=(_,e)=>{ if(!Authority.NavigationAllowed(e.Uri,true,pageUrl)){ e.Cancel=true;log("Blocked main-frame navigation"); } };
        web.FrameNavigationStarting+=(_,e)=>{ if(!Authority.NavigationAllowed(e.Uri,false,pageUrl)){ e.Cancel=true;log("Blocked frame navigation"); } };
        web.NewWindowRequested+=(_,e)=>{ e.Handled=true;log("Blocked new window"); };
        web.LaunchingExternalUriScheme+=(_,e)=>{ e.Cancel=true;log("Blocked external URI"); };
        web.DownloadStarting+=(_,e)=>{ e.Cancel=true;e.Handled=true;log("Blocked download"); };
        web.FrameCreated+=(_,e)=>e.Frame.WebMessageReceived+=(_,_)=>log("Blocked frame message");
        web.WebMessageReceived+=async (_,e)=>{
            if(!string.Equals(e.Source,pageUrl,StringComparison.Ordinal)) { log("Blocked message from different source");return; }
            try { var reply=await dispatch(e.WebMessageAsJson);if(reply is not null)PageAdapter.Reply(web,reply); }
            catch(Exception) { log("Bridge request failed"); }
        };
        await PageAdapter.InstallAsync(web);
    }
}
