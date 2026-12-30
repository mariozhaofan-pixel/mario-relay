using System;
using System.Collections.Generic;
using System.Diagnostics;
using System.IO;
using System.Globalization;
using System.Runtime.InteropServices;
using System.Runtime.InteropServices.WindowsRuntime;
using System.Security.Cryptography;
using System.Text;
using System.Threading;
using Windows.Foundation;
using Windows.Graphics.Capture;
using Windows.Graphics.DirectX;
using Windows.Graphics.DirectX.Direct3D11;
using Windows.Graphics.Imaging;

internal static class StudioDynamic {
    static uint EnvUInt(string key){uint value;return UInt32.TryParse(Environment.GetEnvironmentVariable(key),out value)?value:0;}
    static readonly uint Pid=EnvUInt("WGC_TARGET_PID"),BornHigh=EnvUInt("WGC_TARGET_BORN_HIGH"),BornLow=EnvUInt("WGC_TARGET_BORN_LOW");
    const string Exe=@"C:\Program Files\Tencent\Weixin\Weixin.exe";
    const string Cls="Qt51514QWindowIcon";
    sealed class Spec {
        public readonly string Scope,Title;public readonly IntPtr Hwnd;
        public Spec(string scope,string title,int hwnd){Scope=scope;Title=title;Hwnd=(IntPtr)hwnd;}
    }
    [ComImport,Guid("3628E81B-3CAC-4C60-B7F4-23CE0E0C3356"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface CaptureInterop {
        IntPtr CreateForWindow(IntPtr window,ref Guid iid);
        IntPtr CreateForMonitor(IntPtr monitor,ref Guid iid);
    }
    [ComImport,Guid("5B0D3235-4DBA-4D44-865E-8F1D0E4FD04D"),InterfaceType(ComInterfaceType.InterfaceIsIUnknown)]
    interface BufferAccess { void GetBuffer(out IntPtr pointer,out uint capacity); }
    [DllImport("d3d11.dll")]static extern int D3D11CreateDevice(IntPtr adapter,int driver,IntPtr sw,uint flags,IntPtr levels,uint levelCount,uint sdk,out IntPtr dev,out uint feature,out IntPtr ctx);
    [DllImport("d3d11.dll")]static extern int CreateDirect3D11DeviceFromDXGIDevice(IntPtr dxgi,out IntPtr device);
    [DllImport("user32.dll")]static extern uint GetWindowThreadProcessId(IntPtr hwnd,out uint pid);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]static extern int GetWindowText(IntPtr hwnd,StringBuilder text,int max);
    [DllImport("user32.dll",CharSet=CharSet.Unicode)]static extern int GetClassName(IntPtr hwnd,StringBuilder text,int max);
    [DllImport("user32.dll")]static extern bool IsWindow(IntPtr hwnd);    [DllImport("user32.dll")]static extern bool IsWindowVisible(IntPtr hwnd);
    [DllImport("user32.dll")]static extern bool IsIconic(IntPtr hwnd);
    [DllImport("user32.dll")]static extern IntPtr GetForegroundWindow();
    [DllImport("user32.dll")]static extern bool SetProcessDpiAwarenessContext(IntPtr context);
    [DllImport("user32.dll")]static extern bool GetClientRect(IntPtr hwnd,out Rect rect);
    [StructLayout(LayoutKind.Sequential)]struct Rect {public int left,top,right,bottom;}
    [DllImport("kernel32.dll")]static extern IntPtr OpenProcess(uint access,bool inherit,uint pid);
    [DllImport("kernel32.dll")]static extern bool CloseHandle(IntPtr h);
    [DllImport("kernel32.dll",CharSet=CharSet.Unicode)]static extern bool QueryFullProcessImageName(IntPtr process,int flags,StringBuilder text,ref uint size);
    [StructLayout(LayoutKind.Sequential)]struct FileTime{public uint lo,hi;}
    [DllImport("kernel32.dll")]static extern bool GetProcessTimes(IntPtr process,out FileTime creation,out FileTime exit,out FileTime kernel,out FileTime user);

    static bool SameTarget(Spec spec){
        uint pid;GetWindowThreadProcessId(spec.Hwnd,out pid);
        if(pid!=Pid||!IsWindow(spec.Hwnd)||!IsWindowVisible(spec.Hwnd)||IsIconic(spec.Hwnd))return false;
        var title=new StringBuilder(256);var cls=new StringBuilder(256);
        GetWindowText(spec.Hwnd,title,256);GetClassName(spec.Hwnd,cls,256);
        if(title.ToString()!=spec.Title||cls.ToString()!=Cls)return false;
        IntPtr h=OpenProcess(0x1000,false,pid);if(h==IntPtr.Zero)return false;
        try {
            var p=new StringBuilder(512);uint n=512;FileTime born,exit,kernel,user;
            return QueryFullProcessImageName(h,0,p,ref n)&&String.Equals(p.ToString(),Exe,StringComparison.OrdinalIgnoreCase)&&
                GetProcessTimes(h,out born,out exit,out kernel,out user)&&born.hi==BornHigh&&born.lo==BornLow;
        }finally{CloseHandle(h);}
    }
    static IDirect3DDevice Device(){
        IntPtr d=IntPtr.Zero,ctx=IntPtr.Zero,x=IntPtr.Zero,w=IntPtr.Zero;uint level;
        try {
            Marshal.ThrowExceptionForHR(D3D11CreateDevice(IntPtr.Zero,1,IntPtr.Zero,0x20,IntPtr.Zero,0,7,out d,out level,out ctx));
            var iid=new Guid("54ec77fa-1377-44e6-8c32-88fd5f44c84c");
            Marshal.ThrowExceptionForHR(Marshal.QueryInterface(d,ref iid,out x));
            Marshal.ThrowExceptionForHR(CreateDirect3D11DeviceFromDXGIDevice(x,out w));
            return (IDirect3DDevice)Marshal.GetObjectForIUnknown(w);
        }finally{
            if(w!=IntPtr.Zero)Marshal.Release(w);if(x!=IntPtr.Zero)Marshal.Release(x);if(ctx!=IntPtr.Zero)Marshal.Release(ctx);if(d!=IntPtr.Zero)Marshal.Release(d);
        }
    }
    static GraphicsCaptureItem Item(Spec spec){
        if(!SameTarget(spec))throw new InvalidOperationException("target changed");
        var iid=new Guid("79C3F95B-31F7-4EC2-A464-632EF5D30760");
        var factory=WindowsRuntimeMarshal.GetActivationFactory(typeof(GraphicsCaptureItem));
        var p=((CaptureInterop)factory).CreateForWindow(spec.Hwnd,ref iid);
        try{return (GraphicsCaptureItem)Marshal.GetObjectForIUnknown(p);}finally{Marshal.Release(p);}
    }
    static bool Equal(byte[] a,byte[] b){
        if(a==null||b==null||a.Length!=b.Length)return false;
        int diff=0;for(int i=0;i<a.Length;i++)diff|=a[i]^b[i];return diff==0;
    }
    static bool ClientLayout(int width,int height){
        return (width>=360&&width<=368&&height>=680&&height<=1279)
            ||(width>=450&&width<=460&&height>=850&&height<=1599);
    }
    sealed class Sample {
        public byte[] Bgr;public byte[][] Tiles;public int Width,Height;
    }
    static Sample Digest(Direct3D11CaptureFrame frame,int expectedW,int expectedH){
        int w=frame.ContentSize.Width,h=frame.ContentSize.Height;
        if(w!=expectedW||h!=expectedH)
            throw new InvalidOperationException("ROI geometry");
        var op=SoftwareBitmap.CreateCopyFromSurfaceAsync(frame.Surface,BitmapAlphaMode.Ignore);
        try{
            var wait=Stopwatch.StartNew();
            while(op.Status==AsyncStatus.Started&&wait.ElapsedMilliseconds<180)Thread.Sleep(1);
            if(op.Status!=AsyncStatus.Completed){if(op.Status==AsyncStatus.Started)op.Cancel();throw new TimeoutException("bitmap copy");}
            using(var bmp=op.GetResults()){
                if(bmp.BitmapPixelFormat!=BitmapPixelFormat.Bgra8||bmp.PixelWidth<w||bmp.PixelHeight<h)throw new InvalidOperationException("bitmap format");
                using(var buf=bmp.LockBuffer(BitmapBufferAccessMode.Read))
                using(var reference=buf.CreateReference()){
                    IntPtr ptr;uint capacity;((BufferAccess)reference).GetBuffer(out ptr,out capacity);
                    var plane=buf.GetPlaneDescription(0);var row=new byte[w*4];var bgr=new byte[w*h*3];
                    try{
                        for(int y=0;y<h;y++){
                            long off=(long)plane.StartIndex+(long)y*plane.Stride;
                            if(off<0||off+row.Length>capacity)throw new InvalidOperationException("bounds");
                            Marshal.Copy(IntPtr.Add(ptr,(int)off),row,0,row.Length);
                            for(int x=0;x<w;x++)for(int c=0;c<3;c++)bgr[(y*w+x)*3+c]=row[x*4+c];
                        }
                        var tiles=new List<byte[]>();int x0=0,x1=w,y0=0,y1=h-(w<=370?144:180);
                        using(var hash=SHA256.Create()){
                            for(int ty=y0;ty<y1;ty+=32){
                                int bottom=Math.Min(y1,ty+32),k=0;
                                var area=new byte[((bottom-ty+1)/2+1)*((x1-x0+1)/2+1)*3];
                                try{
                                    for(int y=ty;y<bottom;y+=2)for(int x=x0;x<x1;x+=2)
                                        for(int c=0;c<3;c++)area[k++]=(byte)(bgr[(y*w+x)*3+c]>>3);
                                    tiles.Add(hash.ComputeHash(area,0,k));
                                }finally{Array.Clear(area,0,area.Length);}
                            }
                        }
                        return new Sample{Bgr=bgr,Tiles=tiles.ToArray(),Width=w,Height=h};
                    }catch{Array.Clear(bgr,0,bgr.Length);throw;}
                    finally{Array.Clear(row,0,row.Length);}
                }
            }
        }finally{if(op.Status!=AsyncStatus.Started)op.Close();}
    }
    static readonly object pipeLock=new object();
    static Stream output;
    static void Emit(string json,byte[] pixels){
        byte[] meta=Encoding.UTF8.GetBytes(json);
        lock(pipeLock){
            var header=new byte[8];Buffer.BlockCopy(BitConverter.GetBytes(meta.Length),0,header,0,4);
            Buffer.BlockCopy(BitConverter.GetBytes(pixels==null?0:pixels.Length),0,header,4,4);
            output.Write(header,0,8);output.Write(meta,0,meta.Length);
            if(pixels!=null)output.Write(pixels,0,pixels.Length);
            output.Flush();
        }
    }
    static string Number(double n){return n.ToString("F3",CultureInfo.InvariantCulture);}
    static string DigestText(byte[][] tiles){
        var data=new byte[tiles.Length*32];
        for(int i=0;i<tiles.Length;i++)Buffer.BlockCopy(tiles[i],0,data,32*i,32);
        using(var h=SHA256.Create())return BitConverter.ToString(h.ComputeHash(data)).Replace("-","").ToLowerInvariant();
    }
    sealed class Monitor:IDisposable{
        readonly Spec spec; readonly Stopwatch clock;readonly GraphicsCaptureItem item;
        readonly Direct3D11CaptureFramePool pool;readonly GraphicsCaptureSession session;
        readonly object sync=new object();
        readonly int clientW,clientH,expectedW,expectedH;
        readonly List<double> frameTimes=new List<double>(),sampleTimes=new List<double>(),digestMs=new List<double>();
        int frameCount,sampleCount; int callbacks,duplicates,committedChanges,errorCount,replacedFrames;
        long previousStamp=-1;double nextSample=0,nextRefresh=0;
        long requested,afterTicks;
        double requestedAt;
        readonly IDirect3DDevice device;
        Direct3D11CaptureFramePool refreshPool;
        GraphicsCaptureSession refresh;
        byte[][] baseline;
        readonly string generation=Guid.NewGuid().ToString("N");int sequence;
        string firstError="";volatile bool closed,stopping;
        Direct3D11CaptureFrame latest;long latestStamp;double latestAt;
        public Monitor(Spec spec,IDirect3DDevice dev,Stopwatch clock){
            this.spec=spec;this.clock=clock;device=dev;
            Rect r;if(!GetClientRect(spec.Hwnd,out r))throw new InvalidOperationException("client geometry");
            clientW=r.right-r.left;clientH=r.bottom-r.top;
            if(!ClientLayout(clientW,clientH))throw new InvalidOperationException("unsupported client layout");
            expectedW=clientW+2;expectedH=clientH+1;
            item=Item(spec);item.Closed+=(s,e)=>{closed=true;};
            pool=Direct3D11CaptureFramePool.CreateFreeThreaded(dev,DirectXPixelFormat.B8G8R8A8UIntNormalized,3,item.Size);
            session=pool.CreateCaptureSession(item);
            if(!session.IsBorderRequired){session.Dispose();pool.Dispose();throw new InvalidOperationException("default border not required");}
            pool.FrameArrived+=OnFrame;
        }
        public void Start(){
            if(!SameTarget(spec))throw new InvalidOperationException("target changed");
            session.StartCapture();
            Emit("{\"kind\":\"bound\",\"scope\":\""+spec.Scope+"\",\"hwnd\":"+spec.Hwnd.ToInt64()+
                 ",\"pid\":"+Pid+",\"born_high\":"+BornHigh+",\"born_low\":"+BornLow+
                 ",\"generation\":\""+generation+"\",\"fresh\":true,\"elapsed_ms\":"+Number(clock.Elapsed.TotalMilliseconds)+"}",null);
        }
        public void Request(long serial){
            // SystemRelativeTime and the Windows performance counter share the QPC clock.
            EndRefresh();
            afterTicks=(long)(Stopwatch.GetTimestamp()*(10000000.0/Stopwatch.Frequency));
            requestedAt=clock.Elapsed.TotalMilliseconds;
            requested=serial;
        }
        void EndRefresh(){
            if(refresh!=null){refresh.Dispose();refresh=null;}
            if(refreshPool!=null){refreshPool.Dispose();refreshPool=null;}
        }
        void OnFrame(Direct3D11CaptureFramePool sender,object evt){
            if(stopping)return;
            Direct3D11CaptureFrame f=null;
            try{
                f=sender.TryGetNextFrame();if(f==null)return;
                lock(sync){
                    if(stopping)return;
                    callbacks++;long stamp=f.SystemRelativeTime.Ticks;
                    if(stamp<=previousStamp)return;
                    double now=clock.Elapsed.TotalMilliseconds;
                    previousStamp=stamp;frameCount++; AddRecent(frameTimes,now);
                    if(latest!=null){latest.Dispose();replacedFrames++;}
                    latest=f;latestStamp=stamp;latestAt=now;f=null;
                }
            }catch(Exception e){lock(sync){errorCount++;if(firstError=="")firstError=e.GetType().Name+":"+e.HResult.ToString("X8");}}
            finally{if(f!=null)f.Dispose();}
        }
        static void Clear(Sample s){if(s!=null&&s.Bgr!=null)Array.Clear(s.Bgr,0,s.Bgr.Length);}
        void Record(Sample s,long stamp,double at,int changed,int unstable,bool first,string stability,long request=0){
            sequence++;nextRefresh=clock.Elapsed.TotalMilliseconds+1000;
            var json="{\"kind\":\"frame\",\"scope\":\""+spec.Scope+"\",\"hwnd\":"+spec.Hwnd.ToInt64()+
                ",\"pid\":"+Pid+",\"born_high\":"+BornHigh+",\"born_low\":"+BornLow+
                ",\"generation\":\""+generation+"\",\"seq\":"+sequence+",\"frame_ticks\":"+stamp+
                ",\"request\":"+request+
                ",\"elapsed_ms\":"+Number(at)+",\"width\":"+s.Width+",\"height\":"+s.Height+
                ",\"digest\":\""+DigestText(baseline)+"\",\"changed_tiles\":"+changed+",\"unstable_tiles\":"+unstable+
                ",\"visual_stability\":\""+stability+"\",\"baseline\":"+(first?"true":"false")+",\"valid\":true}";
            Emit(json,s.Bgr);
        }
        public void Tick(){
            if(stopping||!Verify())return;
            Direct3D11CaptureFrame frame=null;long stamp=0;double at=0,now=clock.Elapsed.TotalMilliseconds;
            long request=0;
            lock(sync){
                if(requested>0&&latest!=null&&latestStamp>afterTicks&&baseline!=null)request=requested;
                if(latest!=null&&(now>=nextSample||request>0)){
                    frame=latest;stamp=latestStamp;at=latestAt;latest=null;nextSample=now+120;
                }
            }
            if(requested!=0&&request==0){
                // Static windows can cease producing frames. Request an independent
                // first frame on the same device without stopping the listener.
                if(now-requestedAt>=200){
                    requested=0;EndRefresh();
                }else if(refresh==null&&now-requestedAt>=25){
                    try{
                        var still=Item(spec);
                        refreshPool=Direct3D11CaptureFramePool.CreateFreeThreaded(device,DirectXPixelFormat.B8G8R8A8UIntNormalized,2,still.Size);
                        refresh=refreshPool.CreateCaptureSession(still);
                        if(!refresh.IsBorderRequired)throw new InvalidOperationException();
                        refresh.StartCapture();
                    }catch{requested=0;EndRefresh();}
                }else if(refresh!=null&&frame==null){
                    Direct3D11CaptureFrame fresh;
                    try{fresh=refreshPool.TryGetNextFrame();}
                    catch{requested=0;EndRefresh();return;}
                    if(fresh!=null){
                        long t=fresh.SystemRelativeTime.Ticks;
                        lock(sync){
                            if(t>afterTicks&&t>previousStamp){
                                if(latest!=null){latest.Dispose();latest=null;}
                                previousStamp=stamp=t;frame=fresh;at=now;request=requested;
                            }else fresh.Dispose();
                        }
                    }
                }
            }
            if(frame==null)return;
            Sample sample=null;
            try{
                using(frame){
                    if(!SameTarget(spec)){closed=true;return;}
                    var t=Stopwatch.StartNew();sample=Digest(frame,expectedW,expectedH);AddRecent(digestMs,t.Elapsed.TotalMilliseconds);
                }
                sampleCount++; AddRecent(sampleTimes,at);
                if(baseline==null){
                    baseline=sample.Tiles;
                    Record(sample,stamp,at,0,0,true,"baseline");return;
                }
                if(sample.Tiles.Length!=baseline.Length){closed=true;return;}
                int changed=0;
                for(int i=0;i<baseline.Length;i++)if(!Equal(baseline[i],sample.Tiles[i]))changed++;
                if(changed==0){duplicates++;if(now<nextRefresh&&request==0)return;}
                baseline=sample.Tiles;if(changed>0)committedChanges++;
                Record(sample,stamp,at,changed,0,false,"raw_snapshot",request);
                if(request>0){requested=0;EndRefresh();}
            }catch(Exception e){
                errorCount++;if(errorCount>=3)closed=true;
                if(firstError=="")firstError=e.GetType().Name+":"+e.HResult.ToString("X8");
            }finally{Clear(sample);}
        }
        public bool Verify(){
            Rect r;
            return !closed&&!stopping&&SameTarget(spec)&&GetClientRect(spec.Hwnd,out r)&&
                   r.right-r.left==clientW&&r.bottom-r.top==clientH;
        }
        public void Heartbeat(){
            lock(sync){
                Emit("{\"kind\":\"heartbeat\",\"scope\":\""+spec.Scope+"\",\"generation\":\""+generation+
                     "\",\"elapsed_ms\":"+Number(clock.Elapsed.TotalMilliseconds)+",\"frames\":"+frameCount+
                     ",\"samples\":"+sampleCount+",\"records\":"+sequence+"}",null);
            }
        }
        public void Invalidated(){
            Emit("{\"kind\":\"invalidated\",\"scope\":\""+spec.Scope+"\",\"generation\":\""+generation+
                 "\",\"elapsed_ms\":"+Number(clock.Elapsed.TotalMilliseconds)+"}",null);
        }
        static void AddRecent(List<double> list,double value){if(list.Count>=4096)list.RemoveRange(0,2048);list.Add(value);} static string Stats(List<double> list,bool intervals,bool p95){
            var vals=new List<double>();
            if(intervals){for(int i=1;i<list.Count;i++)vals.Add(list[i]-list[i-1]);}
            else vals.AddRange(list);
            vals.Sort();if(vals.Count==0)return "null";
            int at=p95?(int)Math.Floor(.95*(vals.Count-1)):vals.Count/2;
            return Number(vals[at]);
        }
        public void Report(){
            lock(sync){
                Emit("{\"kind\":\"report\",\"scope\":\""+spec.Scope+"\",\"generation\":\""+generation+
                    "\",\"frames\":"+frameCount+",\"callbacks\":"+callbacks+",\"samples\":"+sampleCount+
                    ",\"records\":"+sequence+",\"duplicates\":"+duplicates+",\"raw_changed_snapshots\":"+committedChanges+
                    ",\"replaced_frames\":"+replacedFrames+",\"frame_med_ms\":"+Stats(frameTimes,true,false)+
                    ",\"sample_med_ms\":"+Stats(sampleTimes,true,false)+",\"digest_med_ms\":"+Stats(digestMs,false,false)+
                    ",\"failures\":"+errorCount+",\"first_error\":\""+firstError+"\"}",null);
            }
        }
        public void Dispose(){
            lock(sync){
                if(stopping)return;
                stopping=true;pool.FrameArrived-=OnFrame;
                if(latest!=null){latest.Dispose();latest=null;}
            }
            EndRefresh();session.Dispose();pool.Dispose();baseline=null;
        }
    }
    static void Unavailable(string scope){
        if(System.Text.RegularExpressions.Regex.IsMatch(scope,"^[a-f0-9]{32}$"))
            Emit("{\"kind\":\"unavailable\",\"scope\":\""+scope+"\"}",null);
    }
    [MTAThread]static int Main(string[] args){
        int seconds;
        if(args.Length!=2||args[0]!="--private-dynamic-continuous"||!Int32.TryParse(args[1],out seconds)||seconds<1||seconds>86400||
           !Console.IsInputRedirected||!Console.IsOutputRedirected)return 3;
        var ownerAlive=new ManualResetEvent(true); var selected=new List<Spec>();
        string nonce=Environment.GetEnvironmentVariable("WGC_PRIVATE_NONCE");
        if(nonce==null||nonce.Length!=32||Console.ReadLine()!=nonce)return 3;
        var commands=new Queue<string>();var commandLock=new object();
        var keepalive=new Thread(delegate(){
            try {
                string line;while((line=Console.ReadLine())!=null){
                    if(line.Length>1024)continue;
                    lock(commandLock){if(commands.Count<32)commands.Enqueue(line);}
                }
            }catch{}finally{ownerAlive.Reset();}
        });keepalive.IsBackground=true;keepalive.Start();output=Console.OpenStandardOutput();
        SetProcessDpiAwarenessContext((IntPtr)(-4));
        var stage="metadata";var monitors=new Dictionary<string,Monitor>();IDirect3DDevice dev=null;
        var lastAttempt=new Dictionary<string,double>();var clock=new Stopwatch();
        try{
            if(!GraphicsCaptureSession.IsSupported())return 4;
            var foreground=GetForegroundWindow();stage="device";dev=Device();clock.Start();
            stage="capture";double nextHeartbeat=5000;
            long lastCommand=0;
            while(ownerAlive.WaitOne(0)&&clock.ElapsedMilliseconds<seconds*1000L){
                List<string> batch=new List<string>();
                lock(commandLock){while(commands.Count>0)batch.Add(commands.Dequeue());}
                foreach(string command in batch){
                    string[] fields=command.Split('|');long serial;int hwnd;
                    if(fields.Length<3||!Int64.TryParse(fields[0],out serial)||serial<=lastCommand)continue;
                    lastCommand=serial;
                    string scope=fields[2];
                    if(!System.Text.RegularExpressions.Regex.IsMatch(scope,"^[a-f0-9]{32}$"))continue;
                    if(fields[1]=="fresh"&&fields.Length==3){
                        Monitor current;
                        if(monitors.TryGetValue(scope,out current)&&current.Verify())current.Request(serial);
                        continue;
                    }
                    if(fields[1]=="unbind"&&fields.Length==3){
                        Monitor old;
                        if(monitors.TryGetValue(scope,out old)){old.Dispose();old.Invalidated();old.Report();monitors.Remove(scope);}
                        selected.RemoveAll(delegate(Spec x){return x.Scope==scope;});lastAttempt.Remove(scope);continue;
                    }
                    if(fields[1]!="bind"||fields.Length!=5||!Int32.TryParse(fields[3],out hwnd)||hwnd<=0){Unavailable(scope);continue;}
                    string title;
                    try{title=Encoding.UTF8.GetString(Convert.FromBase64String(fields[4]));}catch{Unavailable(scope);continue;}
                    if(title.Length<1||title.Length>200||title.IndexOfAny(new char[]{'\r','\n','\0'})>=0){Unavailable(scope);continue;}
                    Spec candidate=new Spec(scope,title,hwnd);
                    if(!SameTarget(candidate)){Unavailable(scope);continue;}
                    if(selected.Exists(delegate(Spec x){return x.Scope!=scope&&x.Hwnd==candidate.Hwnd;})){Unavailable(scope);continue;}
                    if(selected.Count>=8&&!selected.Exists(delegate(Spec x){return x.Scope==scope;})){Unavailable(scope);continue;}
                    Monitor previous;
                    if(monitors.TryGetValue(scope,out previous)){previous.Dispose();previous.Invalidated();previous.Report();monitors.Remove(scope);}
                    selected.RemoveAll(delegate(Spec x){return x.Scope==scope;});selected.Add(candidate);lastAttempt.Remove(scope);
                }
                foreach(var s in selected){
                    Monitor m=null;
                    if(monitors.TryGetValue(s.Scope,out m)){
                        if(!m.Verify()){
                            m.Dispose();m.Invalidated();m.Report();monitors.Remove(s.Scope);
                        }else{m.Tick();continue;}
                    }
                    double prev;
                    if(lastAttempt.TryGetValue(s.Scope,out prev)&&clock.Elapsed.TotalMilliseconds-prev<500)continue;
                    lastAttempt[s.Scope]=clock.Elapsed.TotalMilliseconds;
                    try{m=new Monitor(s,dev,clock);m.Start();monitors.Add(s.Scope,m);}
                    catch(Exception){if(m!=null)m.Dispose();Emit("{\"kind\":\"unavailable\",\"scope\":\""+s.Scope+"\"}",null);}
                }
                if(clock.Elapsed.TotalMilliseconds>=nextHeartbeat){foreach(var m in monitors.Values)m.Heartbeat();nextHeartbeat=clock.Elapsed.TotalMilliseconds+5000;}
                Thread.Sleep(15);
            }
            foreach(var m in monitors.Values){m.Dispose();m.Report();}
            Emit("{\"kind\":\"end\",\"elapsed_ms\":"+clock.ElapsedMilliseconds+
                ",\"focus_same_at_end\":"+(foreground==GetForegroundWindow()?"true":"false")+",\"monitor_count\":"+monitors.Count+"}",null);
            return 0;
        }catch(Exception e){Emit("{\"kind\":\"error\",\"stage\":\""+stage+"\",\"type\":\""+e.GetType().Name+"\"}",null);return 8;}
        finally{foreach(var m in monitors.Values)try{m.Dispose();}catch{}if(dev!=null)dev.Dispose();}
    }
}
