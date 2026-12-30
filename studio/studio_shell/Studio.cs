using System;
using System.IO;
using System.Windows.Forms;
using System.Drawing;
using System.Runtime.InteropServices;
using Microsoft.Web.WebView2.WinForms;
using Microsoft.Web.WebView2.Core;

sealed class Studio : Form {
    [DllImport("user32.dll")] static extern bool SetProcessDpiAwarenessContext(IntPtr value);
    readonly WebView2 browser = new WebView2();
    readonly string address;
    readonly int server;
    protected override bool ShowWithoutActivation { get { return true; } }
    public Studio(string start, int pid) {
        address = start;
        server = pid;
        Text = "Mario Studio  ·  数字分身";
        StartPosition = FormStartPosition.CenterScreen;
        var work = Screen.PrimaryScreen.WorkingArea;
        Size = new Size(Math.Min(1290,work.Width-44), Math.Min(860,work.Height-48));
        MinimumSize = new Size(740,540);
        BackColor = Color.FromArgb(248,249,247);
        var iconPath = Path.Combine(AppContext.BaseDirectory, "Mario.ico");
        if (File.Exists(iconPath)) Icon = new Icon(iconPath);
        browser.Dock = DockStyle.Fill;
        browser.TabStop = false;
        Controls.Add(browser);
        var timer = new Timer { Interval = 2000 };
        timer.Tick += delegate {
            try { using(var p=System.Diagnostics.Process.GetProcessById(server)) if(p.HasExited) Close(); }
            catch(ArgumentException) { Close(); }
        };
        timer.Start();
        Shown += Init;
    }

    async void Init(object sender, EventArgs args) {
        try {
            var cache = Path.Combine(Environment.GetFolderPath(Environment.SpecialFolder.LocalApplicationData),
                                      "MarioRelay", "StudioWebView");
            var env = await CoreWebView2Environment.CreateAsync(null,cache);
            await browser.EnsureCoreWebView2Async(env);
            var web = browser.CoreWebView2;
            web.Settings.AreDevToolsEnabled = false;
            web.Settings.AreDefaultContextMenusEnabled = false;
            web.Settings.IsStatusBarEnabled = false;
            web.Settings.IsPasswordAutosaveEnabled = false;
            web.Settings.IsGeneralAutofillEnabled = false;
            web.NavigationStarting += (s,e) => { if (!e.Uri.StartsWith(address,StringComparison.Ordinal)) e.Cancel=true; };
            web.NewWindowRequested += (s,e) => { e.Handled=true; };
            web.Navigate(address);
        } catch {
            Controls.Clear();
            Controls.Add(new Label { Dock=DockStyle.Fill, TextAlign=ContentAlignment.MiddleCenter,
                Text="工作台无法加载，请检查系统 WebView2 运行环境。监听状态保持不变。" });
        }
    }
    [STAThread] static void Main() {
        SetProcessDpiAwarenessContext((IntPtr)(-4));
        string start = Console.ReadLine();
        int pid;
        if (start == null || !start.StartsWith("http://127.0.0.1:") || !Int32.TryParse(Console.ReadLine(),out pid)) return;
        Application.EnableVisualStyles();
        Application.SetCompatibleTextRenderingDefault(false);
        Application.Run(new Studio(start,pid));
    }
}
