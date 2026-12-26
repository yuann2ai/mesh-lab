using System;
using System.Diagnostics;
using System.Drawing;
using System.IO;
using System.Text;
using System.Text.RegularExpressions;
using System.Threading;
using System.Web.Script.Serialization;
using System.Windows.Forms;

public sealed class OrcaMesh : ApplicationContext {
    public sealed class Guest { public string name {get;set;} public string key {get;set;} }
    public sealed class View {
        public string state, name, address, notice, request, code, peer;
        public bool joined, registrar, pending, approved, issued;
        public int version, members, seats, online, verified, outbound, inbound, issues;
        public string[] candidates;
        public Guest[] guests;
    }
    static readonly string Root=AppDomain.CurrentDomain.BaseDirectory;
    static readonly JavaScriptSerializer JSON=new JavaScriptSerializer();
    static readonly string Title="Orca Mesh 2";
    readonly NotifyIcon tray=new NotifyIcon();
    readonly System.Windows.Forms.Timer tick=new System.Windows.Forms.Timer();
    readonly Control dispatch=new Control();
    readonly ToolStripMenuItem summary=new ToolStripMenuItem("연결 준비 중");
    readonly ToolStripMenuItem contact=new ToolStripMenuItem();
    readonly ToolStripMenuItem review=new ToolStripMenuItem("가입 요청 검토");
    readonly ToolStripMenuItem pause=new ToolStripMenuItem("일시 중지");
    readonly ToolStripMenuItem block=new ToolStripMenuItem("가입 기기 동기화 차단");
    View v=new View();
    Process child;
    bool closing, paused;
    DateTime lastAttempt=DateTime.MinValue;
    string shown="";
    static ProcessStartInfo Info(string args){
        return new ProcessStartInfo(Path.Combine(Root,"MeshCore.exe"),args){
            WorkingDirectory=Root,UseShellExecute=false,CreateNoWindow=true,
            RedirectStandardInput=true,RedirectStandardOutput=true,
            StandardOutputEncoding=new UTF8Encoding(false)
        };
    }
    static string Ask(string label,string initial){
        using(var form=new Form()){
            form.Text=Title;form.ClientSize=new Size(427,137);
            form.StartPosition=FormStartPosition.CenterScreen;form.FormBorderStyle=FormBorderStyle.FixedDialog;
            form.MaximizeBox=false;form.MinimizeBox=false;form.AutoScaleMode=AutoScaleMode.Font;
            var text=new TextBox{Left=18,Top=53,Width=390,Text=initial,MaxLength=48};
            var ok=new Button{Left=222,Top=92,Width=89,Height=28,DialogResult=DialogResult.OK,Text="확인"};
            var cancel=new Button{Left=319,Top=92,Width=89,Height=28,DialogResult=DialogResult.Cancel,Text="취소"};
            form.Controls.AddRange(new Control[]{new Label{Left=18,Top=12,Width=390,Height=39,Text=label},text,ok,cancel});
            form.AcceptButton=ok;form.CancelButton=cancel;
            return form.ShowDialog()==DialogResult.OK?text.Text.Trim():"";
        }
    }
    static bool FirstRun(){
        if(File.Exists(Path.Combine(Root,"client.conf")))return true;
        string name=Ask("이 PC의 고유한 별명을 정하세요.\n영문 소문자, 숫자, 밑줄, 하이픈을 사용할 수 있습니다.","");
        if(name=="")return false;
        if(!Regex.IsMatch(name,"^[a-z0-9][a-z0-9_-]{0,47}$")||name=="local"||name=="root"){
            MessageBox.Show("별명을 확인하고 다시 시작하세요.",Title);return false;
        }
        using(var p=Process.Start(Info("init "+name))){
            p.StandardInput.Close();p.StandardOutput.ReadToEnd();p.WaitForExit();
            if(p.ExitCode==0)return true;
        }
        MessageBox.Show("Orca와 Tailscale을 실행하고 다시 시작하세요.",Title);
        return false;
    }
    void Send(object data){
        try{
            if(child!=null&&!child.HasExited){
                child.StandardInput.WriteLine(JSON.Serialize(data));child.StandardInput.Flush();
            }
        }catch(IOException){}catch(InvalidOperationException){}
    }
    void Start(){
        if(closing||(child!=null&&!child.HasExited)||(DateTime.UtcNow-lastAttempt).TotalSeconds<30)return;
        lastAttempt=DateTime.UtcNow;
        if(child!=null)child.Dispose();
        child=null;
        summary.Text="구성 확인 중";
        try{
            var proc=Process.Start(Info("run"));child=proc;
            proc.OutputDataReceived+=(s,e)=>{
                if(String.IsNullOrEmpty(e.Data)||closing)return;
                try{
                    dispatch.BeginInvoke((Action)delegate{
                        if(closing||proc!=child)return;
                        try{Show(JSON.Deserialize<View>(e.Data));}catch(ArgumentException){summary.Text="상태 확인 필요";}
                    });
                }catch(InvalidOperationException){}
            };
            if(paused)Send(new {action="pause"});
            proc.BeginOutputReadLine();
        }catch(Exception){summary.Text="MeshCore 실행 실패";}
    }
    static string Status(View x){
        switch(x.state){
            case "ready":return "동기화 "+(x.online+1)+"/"+x.seats+"대  ·  송신 "+x.outbound+"  수신 "+x.inbound;
            case "new":return "가입 대기";
            case "paused":return "일시 중지";
            case "network":return "Tailscale 대기";
            case "orca":return "Orca 대기";
            case "blocked":return "메쉬 동기화 차단됨";
            case "identity":return "기기 신원 확인 필요";
            case "storage":return "설정 저장 실패";
            case "listen":return "수신 포트 확인 필요";
            default:return "시작 중";
        }
    }
    static string Hint(View x){
        switch(x.notice){
            case "contact":return "상대 PC의 응답을 기다립니다.";
            case "unreachable":return "상대 PC의 Orca Mesh와 Tailscale을 확인하세요.";
            case "expired":return "요청이 만료됐습니다. 다시 요청하세요.";
            case "review":return "두 PC에서 확인 코드를 대조하세요.";
            case "declined":return "가입을 취소했습니다.";
            case "joined":return "가입 기록을 저장했습니다. 연결을 확인합니다.";
            case "revoked":return "동기화 차단을 저장했습니다. 기존 Orca 접근 권한을 별도로 확인하세요.";
            case "invalid":return "기기 정보, 주소 또는 가입 요청을 확인하세요.";
            case "waiting":return "상대 PC의 승인을 기다립니다.";
            default:return "";
        }
    }
    void Show(View x){
        if(x==null||x.version!=2)return;
        v=x;paused=x.state=="paused";
        summary.Text=Status(x);
        string tip=Title+" · "+x.name+"\n"+summary.Text;
        tray.Text=tip.Substring(0,Math.Min(tip.Length,63));
        bool ok=x.state=="new"||x.state=="ready";
        contact.Text=x.registrar?"새 PC 초대…":"기존 PC에 가입 요청…";
        contact.Enabled=ok&&!x.pending&&(x.registrar||!x.joined);
        pause.Text=paused?"다시 시작":"일시 중지";
        review.Enabled=ok&&x.pending&&!x.issued;
        review.Text=x.pending?(x.approved?"승인 대기 · 코드 보기":"가입 요청 검토…"):"가입 요청 없음";
        block.Visible=x.registrar&&x.guests!=null&&x.guests.Length>0;
        block.Enabled=ok;
        if(!block.DropDown.Visible){
            block.DropDownItems.Clear();
            if(x.guests!=null)foreach(var g in x.guests){
                Guest guest=g;
                block.DropDownItems.Add(g.name,null,delegate{
                    if(MessageBox.Show(guest.name+"의 메쉬 동기화를 차단할까요?\n기존 원격 접근은 각 PC의 Orca에서 별도로 해제해야 합니다.",
                        Title,MessageBoxButtons.YesNo,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button2)==DialogResult.Yes)
                        Send(new {action="block",key=guest.key});
                });
            }
        }
        if(x.pending&&!String.IsNullOrEmpty(x.code)&&!x.approved&&x.request!=shown){
            shown=x.request;
            tray.ShowBalloonTip(8000,Title,"가입 요청이 있습니다. 트레이에서 양쪽 PC의 코드를 대조하세요.",ToolTipIcon.Info);
        }
    }
    void Review(){
        View x=v;
        if(!x.pending)return;
        if(String.IsNullOrEmpty(x.code)){
            if(MessageBox.Show(x.peer+"\n"+Hint(x)+"\n요청을 취소할까요?",Title,MessageBoxButtons.YesNo)==DialogResult.Yes)
                Send(new {action="decline",request=x.request});
            return;
        }
        string text=x.peer+"\n\n확인 코드   "+x.code+"\n\n";
        if(x.approved){MessageBox.Show(text+Hint(x),Title);return;}
        var choice=MessageBox.Show(text+"양쪽에서 기기와 코드가 일치하는지 확인하세요.\n가입하면 메쉬의 모든 PC와 서로 원격 터미널 작업을 할 수 있습니다.\n\n예  승인     아니요  거절     취소  나중에 검토",
            Title,MessageBoxButtons.YesNoCancel,MessageBoxIcon.Warning,MessageBoxDefaultButton.Button3);
        if(choice==DialogResult.Yes)Send(new {action="approve",request=x.request,code=x.code});
        if(choice==DialogResult.No)Send(new {action="decline",request=x.request});
    }
    void Details(){
        MessageBox.Show(v.name+"  "+v.address+"\n"+summary.Text+"\n\n"+(v.registrar?"가입 승인 가능":v.joined?"일반 멤버":"신규 기기")+
            "\n명단 "+v.members+"대   ·   최근 송신 확인 "+v.verified+"대   ·   확인 필요 "+v.issues+"대\n"+Hint(v),Title);
    }
    OrcaMesh(){
        dispatch.CreateControl();
        var menu=new ContextMenuStrip();
        summary.Enabled=false;
        menu.Items.Add(summary);
        menu.Items.Add("상태 보기",null,delegate{Details();});
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add(review);review.Enabled=false;review.Click+=delegate{Review();};
        menu.Items.Add(contact);contact.Enabled=false;contact.Click+=delegate{
            string target=Ask("상대 PC의 Tailscale IPv4 주소를 입력하세요.\n두 PC 모두 Orca Mesh 2가 실행 중이어야 합니다.",
                v.candidates!=null&&v.candidates.Length==1?v.candidates[0]:"");
            if(target!="")Send(new {action="join",ip=target});
        };
        block.Visible=false;menu.Items.Add(block);
        menu.Items.Add("지금 동기화",null,delegate{Send(new {action="refresh"});});
        menu.Items.Add(pause);pause.Click+=delegate{Send(new {action=paused?"resume":"pause"});};
        menu.Items.Add(new ToolStripSeparator());
        menu.Items.Add("Orca Mesh 종료",null,delegate{ExitThread();});
        tray.Text=Title;tray.Icon=SystemIcons.Application;tray.ContextMenuStrip=menu;tray.Visible=true;
        tray.BalloonTipClicked+=delegate{Review();};
        tray.DoubleClick+=delegate{if(v.pending)Review();else Details();};
        tick.Interval=3000;tick.Tick+=delegate{if(child==null||child.HasExited){summary.Text="구성 확인 필요";Start();}};
        tick.Start();Start();
    }
    protected override void ExitThreadCore(){
        closing=true;tick.Stop();
        Send(new {action="quit"});
        if(child!=null){
            if(!child.HasExited){try{child.StandardInput.Close();}catch(IOException){}child.WaitForExit(4500);}
            child.Dispose();
        }
        tray.Visible=false;tray.Dispose();dispatch.Dispose();base.ExitThreadCore();
    }
    [STAThread] public static int Main(string[] args){
        if(args.Length==1&&args[0]=="--check"){
            View x=JSON.Deserialize<View>("{\"version\":2,\"state\":\"new\"}");
            return x.version==2&&Status(x)=="가입 대기"?0:1;
        }
        bool first;
        using(var single=new Mutex(true,@"Local\OrcaMesh.Desktop.692f3501",out first)){
            if(!first)return 0;
            Application.EnableVisualStyles();
            if(!FirstRun())return 1;
            Application.Run(new OrcaMesh());
        }
        return 0;
    }
}
