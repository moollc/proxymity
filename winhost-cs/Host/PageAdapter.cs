using System.Reflection;
using System.Text.Json;
using Microsoft.Web.WebView2.Core;

namespace ProxymityHost;
internal static class PageAdapter {
    public static async Task InstallAsync(CoreWebView2 web) {
        using Stream stream=Assembly.GetExecutingAssembly().GetManifestResourceStream("Proxymity.page-adapter.js")
            ?? throw new InvalidOperationException("Page adapter resource is missing");
        using var reader=new StreamReader(stream);
        await web.AddScriptToExecuteOnDocumentCreatedAsync(await reader.ReadToEndAsync());
    }
    public static Task StartAsync(CoreWebView2 web,string token) =>
        web.ExecuteScriptAsync("startProduction("+JsonSerializer.Serialize(token)+")");
    public static void Reply(CoreWebView2 web,string json) => web.PostWebMessageAsJson(json);
}
