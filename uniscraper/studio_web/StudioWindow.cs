using System;
using System.Drawing;
using System.IO;
using System.Runtime.InteropServices;
using System.Text;
using System.Threading;
using System.Windows.Forms;
using Microsoft.Web.WebView2.Core;
using Microsoft.Web.WebView2.WinForms;

sealed class StudioWindow : Form {
    [DllImport("user32")] static extern bool SetProcessDpiAwarenessContext(IntPtr ctx);
    [DllImport("dwmapi")] static extern int DwmFlush();
    [DllImport("user32")] static extern bool IsIconic(IntPtr window);
    [DllImport("user32")] static extern bool AllowSetForegroundWindow(int process);
    readonly int controller;
    readonly WebView2 view = new WebView2();
    readonly string folder = AppDomain.CurrentDomain.BaseDirectory;
    readonly string cache;
    Size sent;
    bool listening, closing, asking;
    int result;

    [STAThread] static int Main(string[] args) {
        try { SetProcessDpiAwarenessContext(new IntPtr(-4)); } catch (EntryPointNotFoundException) {}
        Console.SetOut(new StreamWriter(Console.OpenStandardOutput(), new UTF8Encoding(false)) {AutoFlush=true});
        Console.SetIn(new StreamReader(Console.OpenStandardInput(), Encoding.UTF8));
        Application.EnableVisualStyles();
        using (var window = new StudioWindow(args)) {
            var handle = window.Handle;
            window.BeginInvoke((Action)window.StartBrowser);
            Application.Run();
            return window.result;
        }
    }
    StudioWindow(string[] args) {
        Text=args[0]; Icon=new Icon(args[1]); cache=args[2]; controller=int.Parse(args[3]);
        var area=Screen.FromPoint(Cursor.Position).WorkingArea;
        float scale;
        using (var dc=Graphics.FromHwnd(IntPtr.Zero)) scale=dc.DpiX/96f;
        ClientSize=new Size(Math.Min(area.Width-40,(int)(1360*scale)), Math.Min(area.Height-80,(int)(900*scale)));
        MinimumSize=new Size(Math.Min(area.Width,(int)(820*scale)), Math.Min(area.Height,(int)(480*scale)));
        StartPosition=FormStartPosition.CenterScreen;
        AutoScaleMode=AutoScaleMode.None;
        view.Size=area.Size;
        view.AllowExternalDrop=false;
        BackColor=view.DefaultBackgroundColor=Color.FromArgb(245,247,252);
        Controls.Add(view);
        FormClosing+=(s,e)=>{if(!closing && e.CloseReason==CloseReason.UserClosing){
            e.Cancel=true; if(!asking){asking=true;Console.WriteLine("{\"op\":\"close\"}");}
        }};
        FormClosed+=(s,e)=>Application.ExitThread();
    }
    protected override CreateParams CreateParams {
        get {var p=base.CreateParams; p.ExStyle|=0x00200000; return p;}
    }
    void Viewport(Size size) {
        if(!listening || size==sent || size.Width<1 || size.Height<1) return;
        sent=size; view.CoreWebView2.PostWebMessageAsJson("["+size.Width+","+size.Height+"]");
    }
    protected override void OnClientSizeChanged(EventArgs e) {
        base.OnClientSizeChanged(e);
        if(view==null || view.Parent!=this || WindowState==FormWindowState.Minimized) return;
        if(ClientSize.Width>view.Width || ClientSize.Height>view.Height){
            var monitor=Screen.FromControl(this).Bounds;
            view.Size=new Size(Math.Max(ClientSize.Width,monitor.Width),Math.Max(ClientSize.Height,monitor.Height));
        }
        Viewport(ClientSize);
    }
    protected override void WndProc(ref Message m) {
        base.WndProc(ref m);
        if(m.Msg!=0x83 || m.WParam==IntPtr.Zero || !listening || IsIconic(Handle)) return;
        var r=(System.Drawing.Rectangle)Marshal.PtrToStructure(m.LParam,typeof(System.Drawing.Rectangle));
        // NCCALCSIZE_PARAMS starts with a RECT (left, top, right, bottom).
        if(r.X<=-10000 || r.Y<=-10000) return;
        var next=new Size(r.Width-r.X,r.Height-r.Y);
        var old=sent; Viewport(next);
        if(!old.IsEmpty && (next.Width>old.Width*1.2 || next.Height>old.Height*1.2)) DwmFlush();
    }
    async void StartBrowser(){
        try {
            var env=await CoreWebView2Environment.CreateAsync(null,cache,null);
            await view.EnsureCoreWebView2Async(env);
            var web=view.CoreWebView2;
            web.Settings.AreHostObjectsAllowed=false;
            web.Settings.AreDefaultContextMenusEnabled=false;
            web.Settings.AreDevToolsEnabled=false;
            web.Settings.IsStatusBarEnabled=false;
            web.NewWindowRequested+=(s,e)=>e.Handled=true;
            web.DownloadStarting+=(s,e)=>e.Cancel=true;
            web.PermissionRequested+=(s,e)=>e.State=CoreWebView2PermissionState.Deny;
            bool first=true;
            web.NavigationStarting+=(s,e)=>{e.Cancel=!first; first=false;};
            web.WebMessageReceived+=(s,e)=>{
                if(e.Source!="about:blank") return;
                AllowSetForegroundWindow(controller);
                if(!listening){listening=true;Viewport(ClientSize);}
                if(e.WebMessageAsJson=="\"painted\""){if(!Visible)Show();return;}
                Console.WriteLine(e.WebMessageAsJson.Replace("\n","").Replace("\r",""));
            };
            string html=File.ReadAllText(Path.Combine(folder,"studio.html"))
                .Replace("/*STYLE*/",File.ReadAllText(Path.Combine(folder,"studio.css")))
                .Replace("/*SCRIPT*/",File.ReadAllText(Path.Combine(folder,"studio.js")))
                .Replace("__MASCOT__",Convert.ToBase64String(File.ReadAllBytes(Path.Combine(Path.GetDirectoryName(IconPath()),"deepseek-mascot.png"))));
            web.NavigateToString(html);
            new Thread(ReadController){IsBackground=true}.Start();
        } catch(Exception ex){Console.Error.WriteLine(ex);result=2;closing=true;Close();}
    }
    string IconPath(){return Environment.GetCommandLineArgs()[2];}
    void ReadController(){
        try{
            string line;
            while((line=Console.ReadLine())!=null && line!="CLOSE"){
                string msg=line;
                BeginInvoke((Action)delegate{
                    if(msg=="KEEP") asking=false;
                    else if(!closing) view.CoreWebView2.PostWebMessageAsJson(msg);
                });
            }
            BeginInvoke((Action)delegate{closing=true;Close();});
        } catch(InvalidOperationException){} catch(IOException){}
    }
}
