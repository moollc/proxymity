using Microsoft.Web.WebView2.Core;

namespace ProxymityHost;
internal static class MediaEnvironment {
    // Must be used before creating the WebView2 environment. No output folder is mapped.
    public static Task<CoreWebView2Environment> CreateAsync(string userDataFolder) {
        var scheme=new CoreWebView2CustomSchemeRegistration("proxymedia") { HasAuthorityComponent=true, TreatAsSecure=true };
        var options=new CoreWebView2EnvironmentOptions(null,null,null,false,new List<CoreWebView2CustomSchemeRegistration>{scheme});
        return CoreWebView2Environment.CreateAsync(null,userDataFolder,options);
    }
}
