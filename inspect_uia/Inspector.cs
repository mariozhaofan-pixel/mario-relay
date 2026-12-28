// Explicitly scoped, passive UI Automation metadata probe. No account or send API.
using System;
using System.Diagnostics;
using System.Linq;
using System.Runtime.InteropServices;
using System.Threading;
using System.Windows.Automation;
using A = System.Windows.Automation.AutomationElement;

namespace RelayInspection {
    // Public COM interface and class identifiers, not user desktop identifiers.
    [ComImport, InterfaceType(ComInterfaceType.InterfaceIsIUnknown), Guid("A5CD92FF-29BE-454C-8D04-D82879FB3F1B")]
    interface Desktops {
        [PreserveSig] int IsWindowOnCurrentVirtualDesktop(IntPtr w, [MarshalAs(UnmanagedType.Bool)] out bool active);
        [PreserveSig] int GetWindowDesktopId(IntPtr w, out Guid desktop);
    }
    [ComImport, Guid("AA509086-5CA9-4C25-8F95-589D3C07B48A")] class DesktopService {}

    public static class Inspector {
        [DllImport("user32.dll")] static extern IntPtr GetForegroundWindow();
        [DllImport("user32.dll")] static extern uint GetWindowThreadProcessId(IntPtr w, out uint id);
        [DllImport("user32.dll")] static extern bool IsWindowVisible(IntPtr w);
        [DllImport("user32.dll")] static extern bool IsIconic(IntPtr w);
        [DllImport("user32.dll")] static extern IntPtr GetAncestor(IntPtr w,uint kind);
        [DllImport("dwmapi.dll")] static extern int DwmGetWindowAttribute(IntPtr w, int key, out int value, int bytes);

        static void Check(bool valid) {
            if (!valid) throw new InvalidOperationException();
        }
        static Guid Verify(int pid,IntPtr w,Desktops service,IntPtr front) {
            uint owner;
            int cloak;
            bool active;
            Guid desk;
            Check(GetWindowThreadProcessId(w,out owner)!=0 && owner==pid && GetAncestor(w,2)==w);
            Check(front!=IntPtr.Zero && front==GetForegroundWindow() && IsWindowVisible(w) && !IsIconic(w));
            Check(DwmGetWindowAttribute(w,14,out cloak,4)==0 && cloak==0);
            Check(service.IsWindowOnCurrentVirtualDesktop(w,out active)==0 && active);
            Check(service.GetWindowDesktopId(w,out desk)==0 && desk!=Guid.Empty);
            return desk;
        }
        static string Runtime(A e) {
            int[] ids=e.GetRuntimeId();
            Check(ids!=null && ids.Length>0);
            return String.Join(".",ids);
        }
        static string Sample(int pid,IntPtr w,string control,Desktops service,IntPtr front) {
            Guid desk=Verify(pid,w,service,front);
            string key;
            using(var p=Process.GetProcessById(pid)) {
                A root=A.FromHandle(w);
                Check(root.Current.ProcessId==pid && !root.Current.IsOffscreen);
                key=p.StartTime.ToUniversalTime().Ticks+"|"+desk+"|"+Runtime(root);
                // The filter is only the exact user-specified automation ID, never a name.
                var nodes=root.FindAll(TreeScope.Descendants,new PropertyCondition(A.AutomationIdProperty,control));
                Check(nodes.Count==1);
                var node=nodes[0];
                Check(node.Current.ProcessId==pid && !node.Current.IsOffscreen);
                key+="|"+Runtime(node)+"|"+node.Current.ControlType.Id+"|"+node.Current.IsEnabled;
                Check(!p.HasExited && desk==Verify(pid,w,service,front));
            }
            return key;
        }
        public static bool Stable(Func<string> read) {
            string first=read();
            if (String.IsNullOrEmpty(first)) return false;
            for (int i=1;i<3;i++) {
                Thread.Sleep(150);
                if(first!=read()) return false;
            }
            return true;
        }
        static int Finish(string status,int code) {
            Console.WriteLine(status+" STOPPED read_body=false send_allowed=false");
            return code;
        }
        [MTAThread] public static int Main(string[] args) {
            int pid;
            long h;
            if (args.Length==0) return Finish("UNBOUND",0);
            if (args.Length!=3 || !Int32.TryParse(args[0],out pid) || pid<=0 ||
                !Int64.TryParse(args[1],out h) || h<=0 || String.IsNullOrWhiteSpace(args[2]) ||
                args[2].Length>256 || args[2].Any(Char.IsControl))
                return Finish("INVALID_ARGUMENT",2);
            string status="UNAVAILABLE";
            var worker=new Thread(delegate() {
                try {
                    var service=(Desktops)new DesktopService();
                    IntPtr front=GetForegroundWindow(),w=new IntPtr(h);
                    bool ok=Stable(()=>Sample(pid,w,args[2],service,front));
                    status=ok?(front==w?"STABLE_FOREGROUND":"STABLE_BACKGROUND"):"CHANGED";
                } catch(Exception) { status="UNAVAILABLE"; }
            });
            worker.IsBackground=true;
            worker.SetApartmentState(ApartmentState.MTA);
            worker.Start();
            if (!worker.Join(7000)) return Finish("TIMEOUT",3);
            return Finish(status,status.StartsWith("STABLE_",StringComparison.Ordinal)?0:3);
        }
    }
}
