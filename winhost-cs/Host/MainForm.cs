using Microsoft.Web.WebView2.Core;
using ProxymityHost.Wiring;

namespace ProxymityHost;

// The window: no controls of its own, the WebView2 controller fills the client area.
internal sealed class MainForm : Form {
    private readonly Action<string> requestShutdown;
    public bool AllowClose;
    public CoreWebView2Controller? Controller;
    public event Action? GeometryChanged;

    public MainForm(Action<string> requestShutdown) {
        this.requestShutdown = requestShutdown;
        Text = "Proxymity";
        AutoScaleMode = AutoScaleMode.None;
        StartPosition = FormStartPosition.Manual;
        KeyPreview = true;
    }
    public void ApplyMinimumSize() => MinimumSize = new Size(Geometry.MinWidth * DeviceDpi / 96, Geometry.MinHeight * DeviceDpi / 96);
    protected override void OnShown(EventArgs e) { base.OnShown(e); ApplyMinimumSize(); }
    protected override void OnDpiChanged(DpiChangedEventArgs e) { base.OnDpiChanged(e); ApplyMinimumSize(); }
    protected override void OnResize(EventArgs e) {
        base.OnResize(e);
        if (Controller is { } c) { c.IsVisible = WindowState != FormWindowState.Minimized; if (c.IsVisible) c.Bounds = ClientRectangle; }
    }
    protected override void OnMove(EventArgs e) { base.OnMove(e); Controller?.NotifyParentWindowPositionChanged(); }
    protected override void OnResizeEnd(EventArgs e) { base.OnResizeEnd(e); GeometryChanged?.Invoke(); }
    protected override void OnActivated(EventArgs e) { base.OnActivated(e); Controller?.MoveFocus(CoreWebView2MoveFocusReason.Programmatic); }
    protected override void OnFormClosing(FormClosingEventArgs e) {
        if (!AllowClose) { e.Cancel = true; GeometryChanged?.Invoke(); Hide(); requestShutdown("window closed"); }
        base.OnFormClosing(e);
    }
    // Keys while the form (not the page) has focus. Keys inside the page arrive through the controller.
    protected override bool ProcessCmdKey(ref Message msg, Keys keyData) {
        var action = ShortcutMap.Decide((keyData & Keys.Control) != 0, (keyData & Keys.Alt) != 0, (keyData & Keys.Shift) != 0, (uint)(keyData & Keys.KeyCode));
        if (action != ShortcutAction.None) { requestShutdown(action == ShortcutAction.Quit ? "quit requested" : "window closed"); return true; }
        return base.ProcessCmdKey(ref msg, keyData);
    }
}
