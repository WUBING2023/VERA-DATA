// Portable launcher for the local-only workspace. No installer, registry key or
// background start. The window and the notification icon own the same session.
using System;
using System.IO;
using System.Diagnostics;
using System.Reflection;
using System.Drawing;
using System.Windows.Forms;
using System.Text;
using System.Text.RegularExpressions;
using System.Net;
using System.Threading.Tasks;
using System.Collections.Generic;
[assembly:AssemblyTitle("VERA-DATA")]
[assembly:AssemblyProduct("VERA-DATA · Nexus 本地数据工作区")]
[assembly:AssemblyCompany("VERA AI")]
[assembly:AssemblyDescription("VERA-DATA Local Workspace")]
[assembly:AssemblyVersion("0.10.0.0")]
[assembly:AssemblyCopyright("Copyright © 2026 Bin Wu")]

internal static class LocalHost
{
    private static string url;
    private static Process runtime;
    private static NotifyIcon tray;
    private static bool inspection;
    private static readonly Regex local=new Regex(@"^http://127\.0\.0\.1:\d{1,5}/workspace#local=[A-Za-z0-9_-]{32,80}$");

    private static void ShowWorkspace(object sender, EventArgs e)
    {
        try {
            if (!runtime.HasExited && local.IsMatch(url)) {
                Process.Start(new ProcessStartInfo(url) {UseShellExecute=true});
            }
        } catch (Exception) {
            MessageBox.Show("未能打开默认浏览器。请退出 Nexus，检查默认浏览器，或运行 Nexus.cmd open --no-open 获取本机链接。","Nexus");
        }
    }

    private static void RequestStop(object sender, EventArgs e)
    {
        if (runtime.HasExited) return;
        if (MessageBox.Show("要结束这次本地会话吗？打开的页面将断开连接，未保存的导入配置会丢失。原始数据保持不变。",
              "退出 Nexus",MessageBoxButtons.YesNo,MessageBoxIcon.Question,MessageBoxDefaultButton.Button2)!=DialogResult.Yes) return;
        try {
            var endpoint=new Uri(url);
            var req=(HttpWebRequest)WebRequest.Create(endpoint.GetLeftPart(UriPartial.Authority)+"/v1/end");
            req.AllowAutoRedirect=false;
            req.Proxy=null;
            req.Method="POST";
            req.Timeout=6000;
            req.ReadWriteTimeout=6000;
            req.ContentType="application/json";
            req.Headers.Add("Authorization","Bearer "+endpoint.Fragment.Substring(7));
            var data=Encoding.UTF8.GetBytes("{\"confirm\":\"end_local_session\"}");
            req.ContentLength=data.Length;
            using (var s=req.GetRequestStream()) s.Write(data,0,data.Length);
            using (req.GetResponse()) {}
        } catch (Exception) {
            if (!runtime.HasExited) MessageBox.Show("工作区可能正在计算。请稍后再试，或在页面的「本机工作区」里结束服务。","Nexus");
        }
    }

    private static int Start(string[] args)
    {
        var home=AppDomain.CurrentDomain.BaseDirectory;
        var python=Path.Combine(home,"runtime","python.exe");
        var tokens=new List<string>(args);
        inspection=tokens.Remove("--no-open");
        if (tokens.Count>1) throw new ArgumentException();
        string option="";
        if (tokens.Count==1) {
            string f=Path.GetFullPath(tokens[0]);
            if (f.StartsWith(@"\\") || f.IndexOf('"')>=0 || !File.Exists(f)) throw new ArgumentException();
            string ext=Path.GetExtension(f).ToLowerInvariant();
            if (ext==".sqlite" || ext==".db" || ext==".sqlite3") option=" --database \""+f+"\"";
            else if (ext==".json") option=" --review \""+f+"\"";
            else throw new ArgumentException();
        }
        var info=new ProcessStartInfo(python,"-I -B -X utf8 -m nexus.studio open --no-open"+option);
        info.WorkingDirectory=home;
        info.UseShellExecute=false;
        info.RedirectStandardOutput=true;
        info.RedirectStandardError=true;
        info.StandardOutputEncoding=Encoding.UTF8;
        info.StandardErrorEncoding=Encoding.UTF8;
        info.CreateNoWindow=true;

        using (runtime=Process.Start(info)) {
            // Drain stderr but do not persist URLs, paths, questions or diagnostic data.
            runtime.ErrorDataReceived+=delegate(object s,DataReceivedEventArgs e){};
            runtime.BeginErrorReadLine();
            var read=Task.Factory.StartNew(delegate {
                runtime.StandardOutput.ReadLine();
                return runtime.StandardOutput.ReadLine();
            });
            if (!read.Wait(60000) || read.Result==null || !local.IsMatch(read.Result)) {
                if (!runtime.HasExited) runtime.Kill();
                throw new InvalidOperationException();
            }
            url=read.Result;
            if (inspection) {
                // Same two-line contract as the console host. Only for an explicit
                // redirected local start. Never send the session URL to a log.
                using (var stream=new StreamWriter(Console.OpenStandardOutput(),new UTF8Encoding(false))) {
                    stream.WriteLine("Nexus Local");
                    stream.WriteLine(url);
                }
                runtime.WaitForExit();
                return runtime.ExitCode;
            }
            using (var icon=Icon.ExtractAssociatedIcon(Application.ExecutablePath))
            using (var menu=new ContextMenuStrip())
            using (tray=new NotifyIcon())
            using (var tick=new System.Windows.Forms.Timer()) {
                menu.Items.Add("打开数据工作区",null,ShowWorkspace);
                menu.Items.Add("退出 Nexus",null,RequestStop);
                tray.Text="VERA-DATA · 本机工作区";
                tray.Icon=icon;
                tray.ContextMenuStrip=menu;
                tray.DoubleClick+=ShowWorkspace;
                tray.Visible=true;
                tick.Interval=600;
                tick.Tick+=delegate {
                    if (runtime.HasExited) { tick.Stop(); tray.Visible=false; Application.Exit(); }
                };
                tick.Start();
                ShowWorkspace(null,EventArgs.Empty);
                Application.Run();
                tray.Visible=false;
                if (!runtime.HasExited) runtime.WaitForExit(1000);
                return runtime.HasExited?runtime.ExitCode:0;
            }
        }
    }

    [STAThread]
    public static int Main(string[] args)
    {
        try {
            Application.EnableVisualStyles();
            return Start(args);
        } catch (Exception e) {
            if (inspection) return 2;
            MessageBox.Show(e is ArgumentException?
              "请直接打开 Nexus，或将一个本地 SQLite 数据库或已检查过的 JSON 连接配置拖到 Nexus.exe 上。":
              "无法打开本地工作区。请先完整解压，再运行 Nexus.exe。用 Nexus.cmd 可查看启动提示。",
              "Nexus",MessageBoxButtons.OK,MessageBoxIcon.Warning);
            return 2;
        }
    }
}
