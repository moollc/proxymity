using Microsoft.Web.WebView2.Core;
using ProxymityHost.Core;

namespace ProxymityHost;
// Compiled but not attached to a production browser until the whole host is ready.
internal static class MediaWebHandler {
    public static void Install(CoreWebView2 web,CoreWebView2Environment environment,MediaResponder responder) {
        web.AddWebResourceRequestedFilter("proxymedia://*",CoreWebView2WebResourceContext.All);
        web.WebResourceRequested+=async (_,e)=>{
            if(!e.Request.Uri.StartsWith("proxymedia:",StringComparison.OrdinalIgnoreCase))return;
            var deferral=e.GetDeferral();
            try {
                string? range=e.Request.Headers.Contains("Range") ? e.Request.Headers.GetHeader("Range") : null;
                var r=await responder.RespondAsync(e.Request.Uri,range);
                e.Response=environment.CreateWebResourceResponse(r.Body,r.Status,r.Reason,r.Headers);
            } catch(Exception) { e.Response=environment.CreateWebResourceResponse(Stream.Null,403,"Forbidden","Content-Length: 0\r\nCache-Control: no-store\r\n"); }
            finally { deferral.Complete(); }
        };
    }
}
