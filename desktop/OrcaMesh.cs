using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Net;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public sealed class OrcaMesh : ApplicationContext {
    public sealed class Settings {
        public string controller {get; set;}
        public string orca {get; set;}
        public string python {get; set;}
        public string fingerprint {get; set;}
        public string name {get; set;}
    }
    public sealed class Server {
        public string installationId {get; set;}
    }
    public sealed class Inventory {
        public Server[] environments {get; set;}
        public string installationId {get; set;}
    }
    public sealed class Reply {
        public bool ok {get; set;}
        public Inventory result {get; set;}
    }
    static readonly string Root = AppDomain.CurrentDomain.BaseDirectory;
    static readonly string Local = Path.Combine(Root,
        File.Exists(Path.Combine(Root, "desktop.conf")) ? "desktop.conf" : "desktop.json");
    static readonly string State = Path.Combine(Root, "status.json");
    static readonly JavaScriptSerializer JSON = new JavaScriptSerializer {MaxJsonLength = 4000000};
    readonly Settings config;
    readonly NotifyIcon icon;
    readonly ToolStripMenuItem pause, summary;
    readonly System.Windows.Forms.Timer ui = new System.Windows.Forms.Timer();
    readonly AutoResetEvent refresh = new AutoResetEvent(false);
    volatile bool paused, closing;
    volatile string message = "Starting";
    Process engine;
    DateTime lastStart;
    string stamp;

    static string Digest(string text) {
        using (var hash = SHA256.Create()) {
            return BitConverter.ToString(hash.ComputeHash(Encoding.UTF8.GetBytes(text))).Replace("-","").ToLowerInvariant();
        }
    }

    static ProcessStartInfo StartInfo(string app, string args) {
        var si = new ProcessStartInfo(app,args);
        si.UseShellExecute=false;
        si.CreateNoWindow=true;
        si.WorkingDirectory=Root;
        si.EnvironmentVariables.Remove("ORCA_PAIRING_CODE");
        si.EnvironmentVariables.Remove("ORCA_ENVIRONMENT");
        si.EnvironmentVariables.Remove("ORCA_TERMINAL_HANDLE");
        return si;
    }

    Inventory Query(string args) {
        var si = StartInfo(config.orca, args + " --json");
        si.RedirectStandardOutput=true; si.RedirectStandardError=true;
        si.StandardOutputEncoding=Encoding.UTF8;
        using (var p = Process.Start(si)) {
            var output=p.StandardOutput.ReadToEndAsync();
            p.BeginErrorReadLine();
            if (!p.WaitForExit(15000) || !output.Wait(2000) || p.ExitCode!=0) throw new IOException();
            var reply=JSON.Deserialize<Reply>(output.Result);
            if (!reply.ok || reply.result==null) throw new IOException();
            return reply.result;
        }
    }

    void Publish() {
        // An installation digest is a hint. Only the controller's authenticated Orca
        // session can inspect a registration or acquire a pairing offer.
        string phase="Waiting for Orca";
        try {
            var installations=new SortedSet<string>(StringComparer.Ordinal);
            foreach (var r in Query("environment list").environments)
                if (!String.IsNullOrEmpty(r.installationId)) installations.Add(Digest(r.installationId));
            string current=String.Join(",",installations);
            if (current != stamp) {
                if (Digest(Query("worktree ps --limit 1").installationId) != config.fingerprint) {
                    message="Orca profile changed"; return;
                }
                stamp=current;
            }
            if (paused || closing) return;
            phase="Waiting for controller";
            var req=(HttpWebRequest)WebRequest.Create(config.controller);
            req.Method="POST"; req.Proxy=null; req.Timeout=7000; req.ReadWriteTimeout=7000;
            req.AllowAutoRedirect=false; req.KeepAlive=false;
            req.ContentType="application/json";
            req.ServicePoint.Expect100Continue=false;
            byte[] body = Encoding.UTF8.GetBytes(JSON.Serialize(new {v=1, ids=installations, origin=config.fingerprint}));
            req.ContentLength=body.Length;
            using (var stream=req.GetRequestStream()) stream.Write(body,0,body.Length);
            using (var resp=(HttpWebResponse)req.GetResponse()) {
                if (resp.StatusCode != HttpStatusCode.OK) throw new IOException();
            }
            message="Connected to controller  " + DateTime.Now.ToString("HH:mm:ss");
        } catch {message=phase;}
    }

    void RunClient() {
        while (!closing) {
            if (!paused) Publish();
            refresh.WaitOne(30000);
        }
    }

    void Controller() {
        if (engine==null || engine.HasExited) {
            if (closing || paused || (DateTime.UtcNow-lastStart).TotalSeconds < 30) return;
            if (engine!=null) engine.Dispose();
            lastStart=DateTime.UtcNow;
            message="Starting controller";
            var si=StartInfo(config.python, "-B -E -s controller.py");
            si.RedirectStandardInput=true;
            si.EnvironmentVariables["ORCA_CLI_COMMAND"]=config.orca;
            engine=Process.Start(si);
            return;
        }
        if (File.Exists(State)) {
            var v=new JavaScriptSerializer().Deserialize<Dictionary<string,object>>(File.ReadAllText(State));
            message=v["text"].ToString();
            if ((DateTime.UtcNow-File.GetLastWriteTimeUtc(State)).TotalSeconds > 140) message="Checking controller";
        }
    }

    void Signal(string verb) {
        if (engine==null || engine.HasExited) return;
        try {engine.StandardInput.WriteLine(verb); engine.StandardInput.Flush();} catch (IOException) {}
    }

    void Update(object sender, EventArgs e) {
        try {if (config.python!=null) Controller();} catch {message="Check local configuration";}
        string text=paused?"Paused":message;
        summary.Text=text;
        string tip="Orca Mesh ("+config.name+")\n"+text;
        icon.Text=tip.Substring(0,Math.Min(tip.Length,63));
    }

    OrcaMesh() {
        config=JSON.Deserialize<Settings>(File.ReadAllText(Local));
        var menu=new ContextMenuStrip();
        summary=new ToolStripMenuItem("Starting"); summary.Enabled=false;
        menu.Items.Add(summary);
        menu.Items.Add("Status / 상태",null,delegate {
            MessageBox.Show("Orca Mesh   ·   "+config.name+"\n\n"+summary.Text+
                "\n\n"+(config.python==null?"등록 변경을 컨트롤러에 알립니다.":"지정된 PC의 신규 등록을 확인합니다.")+
                "\n로그인 시 자동으로 시작됩니다.\n\n"+Root,"Orca Mesh",MessageBoxButtons.OK,MessageBoxIcon.Information);
        });
        pause=new ToolStripMenuItem("Pause / 일시 중지");
        pause.Click+=delegate {
            paused=!paused;
            Signal(paused?"pause":"resume");
            pause.Text=paused?"Resume / 다시 시작":"Pause / 일시 중지"; refresh.Set(); Update(null,null);
        };
        menu.Items.Add(pause);
        menu.Items.Add("Open folder / 폴더 열기",null,delegate {Process.Start("explorer.exe","\""+Root+"\"");});
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Quit / 종료",null,delegate {ExitThread();});
        icon=new NotifyIcon(); icon.ContextMenuStrip=menu; icon.Icon=SystemIcons.Application;
        icon.Text="Orca Mesh"; icon.Visible=true;
        if (config.python==null) {
            var worker=new Thread(RunClient);worker.IsBackground=true;worker.Start();
        }
        ui.Interval=2000;ui.Tick+=Update;ui.Start();Update(null,null);
    }

    protected override void ExitThreadCore() {
        closing=true; refresh.Set(); ui.Stop();
        Signal("quit"); icon.Visible=false;icon.Dispose();base.ExitThreadCore();
    }

    [STAThread]
    public static int Main(string[] args) {
        if (args.Length==1 && args[0]=="--check") {
            return Digest("abc")=="ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad" ? 0 : 1;
        }
        bool first;
        using (var single=new Mutex(true,@"Local\OrcaMesh.Desktop.692f3501",out first)) {
            if (!first) return 0;
            Application.EnableVisualStyles();
            Application.Run(new OrcaMesh());
        }
        return 0;
    }
}
