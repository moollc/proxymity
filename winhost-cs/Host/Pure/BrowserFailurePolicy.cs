namespace ProxymityHost.Wiring;
public static class BrowserFailurePolicy {
    public static bool Critical(string kind)=>kind is "BrowserProcessExited" or "RenderProcessExited" or "RenderProcessUnresponsive";
}
