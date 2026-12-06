namespace ProxymityHost.Wiring;

public enum ShortcutAction { None, Close, Quit }
// Host-level keys seen by the WebView2 controller (the form never sees keys while the page has focus).
// Editing keys (Ctrl+A/C/V/X/Z/Y) are deliberately NOT handled here: with browser accelerators disabled
// WebView2 keeps them natively; the PC checklist verifies that.
public static class ShortcutMap {
    public const uint VkW = 0x57, VkQ = 0x51, VkF4 = 0x73;
    public static ShortcutAction Decide(bool ctrl, bool alt, bool shift, uint vk) {
        if (ctrl && !alt && !shift && vk == VkW) return ShortcutAction.Close;
        if (ctrl && !alt && !shift && vk == VkQ) return ShortcutAction.Quit;
        if (alt && !ctrl && !shift && vk == VkF4) return ShortcutAction.Close;
        return ShortcutAction.None;
    }
}
