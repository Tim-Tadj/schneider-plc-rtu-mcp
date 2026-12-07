// Headless host services: no window is ever shown and no dialog is answered
// unless a rule in the request's "dialogs" list matches it. Anything else is
// declined, reported as an event, and turns the request into an
// "unexpected_dialog" error at the next checkpoint.
using System;
using System.Collections.Generic;
using System.Collections.Specialized;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using FdtDtm.Sample.ProjectFileAdapter;
using FdtDtm.Sample.ProjectService;
using FdtDtm.Sample.ProjectService.Interface;
using OEMFDTContainer.Runtime;
using TSF.ToolPattern.Hosting;
using Callbacks = OEMFDTContainer.Runtime.Callbacks;

internal sealed class HeadlessEnvironment : IEnvironment
{
    private readonly string temporaryFilesPath;

    public HeadlessEnvironment(string installPath)
    {
        BaseDirectory = installPath;
        CommonApplicationDataPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.CommonApplicationData),
            "Schneider Electric", "RemoteConnect");
        UserSettingsPath = Path.Combine(
            Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
            "Schneider Electric", "RemoteConnect");
        temporaryFilesPath = Path.Combine(AppDomain.CurrentDomain.BaseDirectory, "runtime-temp");
        Directory.CreateDirectory(temporaryFilesPath);
    }

    public string ApplicationName { get { return "schneider-plc-rtu-mcp"; } }
    public string ApplicationVersion { get { return "0.20.0rc2"; } }
    public string ApplicationManufacturer { get { return "Schneider Electric"; } }
    public string BaseDirectory { get; private set; }
    public string CommonApplicationDataPath { get; private set; }
    public string UserSettingsPath { get; private set; }
    public string TemporaryFilesPath { get { return temporaryFilesPath; } }
    public NameValueCollection InstallParams { get { return new NameValueCollection(); } }

    public string GenerateTemporaryFolder()
    {
        string path = Path.Combine(temporaryFilesPath, Guid.NewGuid().ToString("N"));
        Directory.CreateDirectory(path);
        return path;
    }
}

internal sealed class HeadlessProjectSelector : IProjectSelector
{
    public string SelectNewProject() { throw new NotSupportedException("An explicit output path is required."); }
    public string SelectExistingProject() { throw new NotSupportedException("An explicit input path is required."); }
    public string NewProjectName() { throw new NotSupportedException("An explicit project name is required."); }
}

// The request's dialog rules, and the first dialog nothing matched.
internal static class DialogPolicy
{
    private static readonly object Gate = new object();
    private static List<DialogRule> rules = new List<DialogRule>();
    private static Dictionary<string, object> unexpected;

    public static void Configure(List<DialogRule> requestRules)
    {
        lock (Gate) rules = new List<DialogRule>(requestRules ?? new List<DialogRule>());
    }

    // Returns the configured answer, or null when the dialog must be declined.
    public static string Decide(string source, string caption, string text, string buttons, ICollection<string> available)
    {
        caption = caption ?? "";
        text = (text ?? "").Replace('\r', ' ').Replace('\n', ' ');
        List<DialogRule> snapshot;
        lock (Gate) snapshot = rules;
        string reason = "no_rule";
        foreach (DialogRule rule in snapshot)
        {
            if (!rule.Matches(caption, text)) continue;
            if (available == null || available.Contains(rule.Answer))
            {
                Protocol.Event("dialog", "source", source, "caption", caption, "text", text,
                    "buttons", buttons, "answer", rule.Answer, "matched", true);
                return rule.Answer;
            }
            reason = "answer_unavailable";
            break;
        }
        Dictionary<string, object> detail = Protocol.Map(
            "source", source, "caption", caption, "text", text, "buttons", buttons, "reason", reason);
        lock (Gate)
        {
            if (unexpected == null) unexpected = detail;
        }
        Protocol.Event("dialog", "source", source, "caption", caption, "text", text,
            "buttons", buttons, "answer", "declined", "matched", false, "reason", reason);
        return null;
    }

    public static Dictionary<string, object> Unexpected
    {
        get
        {
            lock (Gate) return unexpected == null ? null : new Dictionary<string, object>(unexpected);
        }
    }

    public static string Describe(Dictionary<string, object> detail)
    {
        return "Unexpected vendor dialog was declined and the operation aborted: caption '" +
            detail["caption"] + "', text '" + detail["text"] + "'";
    }

    public static void ThrowIfAborted()
    {
        Dictionary<string, object> detail = Unexpected;
        if (detail != null) throw new BridgeException("unexpected_dialog", Describe(detail), detail, 5);
    }
}

// The IEnvironmentGui every DTM receives: no window is created.
internal sealed class HeadlessEnvironmentGui : Callbacks.IEnvironmentGui
{
    public Callbacks.IEnvironmentWindow OpenWindow(string dtmId, string caption, string c, bool d, bool e, bool f, bool g,
        Callbacks.IEnvironmentWindowCallback callback)
    {
        Protocol.Event("window", "kind", "dtm_window", "caption", caption ?? "", "shown", false);
        return new NullWindow();
    }

    public Callbacks.IEnvironmentDialog OpenDialog(string dtmId, string caption, bool c, bool d,
        Callbacks.IEnvironmentWindowCallback callback)
    {
        // A modal DTM user interface cannot be answered headlessly; only an
        // explicit rule lets the operation continue past it (ShowModal is a no-op).
        DialogPolicy.Decide("dtm_window", caption, "", "window", null);
        return new NullDialog();
    }

    public string GetWindowCaption(string dtmId, string caption, bool c) { return caption ?? ""; }

    public bool NotifyUiFunctionFailedToClose(string a, Fdt.Dtm.Functions.UiFunction b, string c, bool d) { return false; }

    public Callbacks.DTMDialog.ResultMessageEnum ShowDialog(string dtmId, string text, string caption,
        Callbacks.DTMDialog.MessageButtonsEnum buttons, Callbacks.DTMDialog.MessageTypeEnum icon,
        Callbacks.DTMDialog.DefaultMessageButtonsEnum defaultButton, string helpFile, string helpContext)
    {
        List<string> available = new List<string>();
        Callbacks.DTMDialog.ResultMessageEnum decline;
        switch (buttons)
        {
            case Callbacks.DTMDialog.MessageButtonsEnum.buttonsOk:
                available.Add("ok");
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonOk;  // the only way to dismiss it
                break;
            case Callbacks.DTMDialog.MessageButtonsEnum.buttonsOkCancel:
                available.Add("ok"); available.Add("cancel");
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonCancel;
                break;
            case Callbacks.DTMDialog.MessageButtonsEnum.buttonsYesNo:
                available.Add("yes"); available.Add("no");
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonNo;
                break;
            case Callbacks.DTMDialog.MessageButtonsEnum.buttonsYesNoCancel:
                available.Add("yes"); available.Add("no"); available.Add("cancel");
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonCancel;
                break;
            case Callbacks.DTMDialog.MessageButtonsEnum.buttonsRetryCancel:
                available.Add("cancel");
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonCancel;
                break;
            default:
                decline = Callbacks.DTMDialog.ResultMessageEnum.buttonAbort;
                break;
        }
        string answer = DialogPolicy.Decide("dtm", caption, text, buttons + "/" + icon, available);
        switch (answer)
        {
            case "ok": return Callbacks.DTMDialog.ResultMessageEnum.buttonOk;
            case "yes": return Callbacks.DTMDialog.ResultMessageEnum.buttonYes;
            case "no": return Callbacks.DTMDialog.ResultMessageEnum.buttonNo;
            case "cancel": return Callbacks.DTMDialog.ResultMessageEnum.buttonCancel;
            default: return decline;
        }
    }

    public Fdt.Frame.Ui.IProgressUi ShowProgress(string dtmId, string title, Fdt.Frame.Ui.CancelEventHandler cancel)
    {
        Protocol.Event("progress_window", "title", title ?? "");
        return new EventProgressUi();
    }
}

internal class NullWindow : Callbacks.IEnvironmentWindow
{
    public bool Sizable { get; set; }
    public object AddActiveXControl(string progId) { return null; }
    public void CloseWindow() { }
    public void Resize(int width, int height) { }
    public void AddWinFormsControl(System.Windows.Forms.Control control) { }
    public void AddWPFControl(System.Windows.UIElement element) { }
    public void RequestFocus() { }
}

internal sealed class NullDialog : NullWindow, Callbacks.IEnvironmentDialog
{
    public void ShowModal() { }
}

internal sealed class EventProgressUi : Fdt.Frame.Ui.IProgressUi
{
    private string last;

    public void UpdateProgress(Fdt.ProgressInfo info)
    {
        if (info == null) return;
        string line = info.PercentComplete + "\t" + (info.Message ?? "");
        if (line != last) Protocol.Event("progress", "percent", info.PercentComplete, "message", info.Message ?? "");
        last = line;
    }

    public void Dispose() { }
}

internal sealed class CompositeDtmEnvironment : Callbacks.IEnvironment
{
    private readonly Callbacks.IDBAdapter2 database;
    private readonly Callbacks.IEnvironment services;
    private readonly HeadlessEnvironmentGui gui = new HeadlessEnvironmentGui();

    public CompositeDtmEnvironment(Callbacks.IDBAdapter2 database, Callbacks.IEnvironment services)
    {
        this.database = database;
        this.services = services;
    }

    public Callbacks.IDBAdapter2 Database { get { return database; } }
    public Callbacks.IEnvironmentGui EnvironmentGui { get { return gui; } }
    public Callbacks.IEnvironmentCommChannels EnvironmentCommChannels { get { return services.EnvironmentCommChannels; } }
    public Callbacks.IMultiUserEnvironment MultiUserEnvironment { get { return services.MultiUserEnvironment; } }
    public Callbacks.IDTMCallbackInterceptor CallbackInterceptor { get { return services.CallbackInterceptor; } }
    public Callbacks.IClrExtensionManager ClrExtensionManager { get { return services.ClrExtensionManager; } }
    public Callbacks.ICustomBusAddressProvider CustomBusAddressProvider { get { return services.CustomBusAddressProvider; } }
}

// A WH_CBT hook on the bridge's main thread catches raw Win32 message boxes and
// dialogs (window class #32770) that bypass IEnvironmentGui, and answers them
// with the same policy by posting WM_COMMAND to the dialog. Windows created on
// other threads are not covered; the watchdog bounds those.
internal static class CbtHook
{
    private delegate IntPtr HookProc(int code, IntPtr wParam, IntPtr lParam);

    [DllImport("user32.dll", SetLastError = true)]
    private static extern IntPtr SetWindowsHookEx(int idHook, HookProc callback, IntPtr module, uint threadId);

    [DllImport("user32.dll", SetLastError = true)]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool UnhookWindowsHookEx(IntPtr hook);

    [DllImport("user32.dll")]
    private static extern IntPtr CallNextHookEx(IntPtr hook, int code, IntPtr wParam, IntPtr lParam);

    [DllImport("kernel32.dll")]
    private static extern uint GetCurrentThreadId();

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetClassName(IntPtr window, StringBuilder name, int capacity);

    [DllImport("user32.dll", CharSet = CharSet.Unicode)]
    private static extern int GetWindowText(IntPtr window, StringBuilder text, int capacity);

    [DllImport("user32.dll")]
    private static extern IntPtr GetDlgItem(IntPtr dialog, int id);

    [DllImport("user32.dll")]
    [return: MarshalAs(UnmanagedType.Bool)]
    private static extern bool PostMessage(IntPtr window, uint message, IntPtr wParam, IntPtr lParam);

    private const int WH_CBT = 5;
    private const int HCBT_DESTROYWND = 4;
    private const int HCBT_ACTIVATE = 5;
    private const uint WM_COMMAND = 0x0111;
    private const int IDOK = 1, IDCANCEL = 2, IDABORT = 3, IDYES = 6, IDNO = 7;
    private const int MessageBoxTextId = 0xFFFF;

    private static HookProc callback;  // kept alive for the lifetime of the hook
    private static IntPtr hook = IntPtr.Zero;
    private static readonly HashSet<IntPtr> Seen = new HashSet<IntPtr>();

    public static void Install()
    {
        callback = Callback;
        hook = SetWindowsHookEx(WH_CBT, callback, IntPtr.Zero, GetCurrentThreadId());
        if (hook == IntPtr.Zero)
            Protocol.Event("warning", "message", "The CBT dialog hook could not be installed",
                "win32_error", Marshal.GetLastWin32Error());
    }

    public static void Uninstall()
    {
        if (hook != IntPtr.Zero) UnhookWindowsHookEx(hook);
        hook = IntPtr.Zero;
    }

    private static IntPtr Callback(int code, IntPtr wParam, IntPtr lParam)
    {
        try
        {
            if (code == HCBT_ACTIVATE) Inspect(wParam);
            else if (code == HCBT_DESTROYWND) Seen.Remove(wParam);
        }
        catch (Exception exc)
        {
            try { Console.Error.WriteLine("cbt_hook_error=" + exc.Message); } catch { }
        }
        return CallNextHookEx(hook, code, wParam, lParam);
    }

    private static string Read(IntPtr window, bool className)
    {
        if (window == IntPtr.Zero) return "";
        StringBuilder buffer = new StringBuilder(1024);
        if (className) GetClassName(window, buffer, buffer.Capacity);
        else GetWindowText(window, buffer, buffer.Capacity);
        return buffer.ToString();
    }

    private static void Inspect(IntPtr window)
    {
        if (!Seen.Add(window)) return;
        string windowClass = Read(window, true);
        string caption = Read(window, false);
        if (windowClass != "#32770")
        {
            Protocol.Event("window", "kind", "win32", "class", windowClass, "caption", caption);
            return;
        }
        string text = Read(GetDlgItem(window, MessageBoxTextId), false);
        Dictionary<string, int> buttons = new Dictionary<string, int>();
        if (GetDlgItem(window, IDOK) != IntPtr.Zero) buttons["ok"] = IDOK;
        if (GetDlgItem(window, IDYES) != IntPtr.Zero) buttons["yes"] = IDYES;
        if (GetDlgItem(window, IDNO) != IntPtr.Zero) buttons["no"] = IDNO;
        if (GetDlgItem(window, IDCANCEL) != IntPtr.Zero) buttons["cancel"] = IDCANCEL;
        string answer = DialogPolicy.Decide("win32", caption, text, String.Join("/", new List<string>(buttons.Keys).ToArray()), buttons.Keys);
        int command;
        if (answer != null) command = buttons[answer];
        else if (buttons.ContainsKey("cancel")) command = IDCANCEL;
        else if (buttons.ContainsKey("no")) command = IDNO;
        else if (GetDlgItem(window, IDABORT) != IntPtr.Zero) command = IDABORT;
        else command = IDCANCEL;  // a message box with only OK also closes on IDCANCEL
        PostMessage(window, WM_COMMAND, new IntPtr(command), IntPtr.Zero);
    }
}
