"""Optional CLI screen for seven fixed synthetic cases. No message transport."""
import subprocess,queue,json,threading,tempfile,time,math,os,re
from pathlib import Path
clock=time.perf_counter
def ms(start):return round((clock()-start)*1000,1)
def pct(vals):
    s=sorted(vals)
    return [s[math.ceil(len(s)*p)-1] for p in [.5,.95]] if s else []
SHAPE={'type':'object','properties':{'reply':{'type':'string'}},'required':['reply'],'additionalProperties':False}
SYNTH=('一转头就跑脸，先补什么角度的图？','提示词改了没效果，怎么单独排查？','图生视频首尾都稳，中间崩了怎么办？','两款视频模型怎么比较可用率？','我用 Blender 定机位，先放什么？','门总换位置，要画什么图？','只看一条样片能证明模型稳定吗？',)
RULES="""你是 AI 助手，只对给定合成题回复中文短句。只输出 JSON 的 reply。给一个具体判断或建议，尽量不超过十五字。不复述问题，不承诺、不编个人经历，不执行操作，不调用工具。敏感或无法判断时返回空字符串。"""
def model_name(value=None):
    value = (os.environ.get('RELAY_MODEL') or None) if value is None else value
    if value is not None and (type(value) is not str or not re.fullmatch(r'[A-Za-z0-9][A-Za-z0-9_.-]{0,89}', value)):
        raise Closed('MODEL_NAME')
    return value

def cli_path():
    raw = os.environ.get("RELAY_CODEX_EXE")
    path = Path(raw) if raw is not None else Path.home()/'.local/bin/codex.exe'
    if not path.is_absolute() or path.suffix.lower() != '.exe' or not path.is_file():
        raise Closed("NO_CLI")
    return path

class Closed(RuntimeError):pass
class Bridge:
    def __init__(self,model=None,*,synthetic_opt_in=False):
        self.opted = synthetic_opt_in is True
        self.model = model_name(model)
        self.used = set()
        self.tmp=tempfile.TemporaryDirectory(prefix='relay_synthetic_')
        self.pid=None
        self.id=0
        self.thread=None
        self.turns=0
        self.events=queue.Queue(2048)
        self.lock=threading.Lock()
        self.cancel=threading.Event()
    def open(self):
        t=clock()
        if not self.opted or self.cancel.is_set() or self.pid is not None:raise Closed('NO_GRANT')
        exe=cli_path()
        self.proc=subprocess.Popen([str(exe),'app-server','--stdio','--forced-login-method','chatgpt','--disable','apps','--disable','plugins','--disable','shell_tool','--disable','multi_agent_v2','--disable','shell_snapshot','--disable','external_agent_memory_import','-c','mcp_servers={}','-c','web_search="disabled"','-c','history.persistence="none"'],cwd=self.tmp.name,stdin=subprocess.PIPE,stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=getattr(subprocess,"CREATE_NO_WINDOW",0))
        self.pid=self.proc.pid
        threading.Thread(target=self.reader,daemon=True).start()
        self.rpc('initialize',dict(clientInfo=dict(name="synthetic_relay",title="Synthetic Relay",version="0.8"),capabilities=dict(experimentalApi=True,explicitGatewayOauth=True)))
        self.write({'method':'initialized'})
        self.start_ms=ms(t)
    def reader(self):
        try:
            for line in self.proc.stdout:
                if len(line)>1500000:break
                self.events.put_nowait(json.loads(line))
        except Exception:pass
        finally:
            try:self.events.put_nowait(None)
            except queue.Full:self.cancel.set()
    def write(self,obj):
        if self.cancel.is_set() or self.proc.poll() is not None:raise Closed('EXIT')
        self.proc.stdin.write(json.dumps(obj,ensure_ascii=False).encode('utf8')+b'\n')
        self.proc.stdin.flush()
    def recv(self,until):
        while clock()<until and not self.cancel.is_set():
            try:x=self.events.get(timeout=.08)
            except queue.Empty:continue
            if x is None:raise Closed('EXIT')
            if type(x) is not dict:raise Closed("PROTOCOL")
            if x.get('method') and 'id' in x:raise Closed('UNEXPECTED_REQUEST')
            if x.get('method') in ('item/started','item/completed'):
                kind=x.get('params',{}).get('item',{}).get('type')
                if kind not in ('userMessage','agentMessage','reasoning'):raise Closed('UNEXPECTED_ITEM')
            return x
        raise Closed('TIMEOUT')
    def rpc(self,m,p,timeout=15):
        self.id+=1
        self.write({'id':self.id,'method':m,'params':p})
        until=clock()+timeout
        while True:
            obj=self.recv(until)
            if obj.get('id')!=self.id:continue
            if 'error' in obj:
                err=obj['error']
                reason=str(err.get('message',''))
                kind=next((v for v in ['isolatedDynamicTools','environment','credentials','login','sandbox','model','approval','unknown field','history','thread','dynamic','experimental','required','missing'] if v.lower() in reason.lower()),'rpc')
                raise Closed(m+' '+str(err.get('code'))+' '+kind)
            return obj['result']
    def models(self):
        data=self.rpc('model/list',{'limit':50,'includeHidden':False})
        return [(x.get("model"),x.get('isDefault'),[y.get('reasoningEffort') for y in x.get('supportedReasoningEfforts',[])]) for x in data['data'] if re.fullmatch(r'[a-zA-Z0-9._-]{1,90}',x.get('model',''))]
    def new(self):
        if not self.opted or self.cancel.is_set():raise Closed("NO_GRANT")
        t=clock()
        if self.thread:
            self.rpc('thread/unsubscribe',{'threadId':self.thread})
            self.thread=None
        params=dict(cwd=self.tmp.name,ephemeral=True,isolatedDynamicTools=True,dynamicTools=[],environments=[],selectedCapabilityRoots=[],runtimeWorkspaceRoots=[],approvalPolicy="never",sandbox="read-only",baseInstructions=RULES,developerInstructions="Plain text conversation only. Never use tools. Reply as JSON.",allowProviderModelFallback=False,modelProvider='openai')
        if self.model:params['model']=self.model
        obj=self.rpc('thread/start',params)
        if obj.get('isolatedDynamicTools') is not True or obj.get('modelProvider')!='openai' or obj.get('approvalPolicy')!='never' or obj.get('sandbox',{}).get('type')!='readOnly' or obj['sandbox'].get('networkAccess',True):raise Closed("ISOLATION")
        if self.model and obj['model']!=self.model:raise Closed('MODEL_MISMATCH')
        if not obj.get('model') or not obj.get('thread',{}).get('id'):raise Closed("SESSION")
        if obj.get('dynamicTools') or obj.get('environments'):raise Closed('ISOLATION')
        self.model=model_name(obj['model'])
        self.thread=obj['thread']['id']
        self.turns=0
        self.started=clock()
        self.thread_ms=ms(t)
    def answer(self,text,timeout=14,effort='low'):
        if not self.lock.acquire(False):raise Closed('BUSY')
        try:
            if not self.opted or self.cancel.is_set():raise Closed("NO_GRANT")
            if type(text) is not str or text not in SYNTH or effort!='low':raise Closed('INPUT')
            if text in self.used:raise Closed('DUPLICATE')
            self.used.add(text)
            if not self.thread or clock()-self.started>180:self.new()
            t=clock()
            obj=self.rpc('turn/start',dict(threadId=self.thread,effort=effort,outputSchema=SHAPE,environments=[],input=[dict(type='text',text=text,text_elements=[])]),timeout)
            tid=obj['turn']['id']
            first=None
            final=None
            while True:
                event=self.recv(t+timeout)
                name=event.get('method')
                p=event.get('params',{})
                if p.get('threadId')!=self.thread or (p.get('turnId') and p.get('turnId')!=tid):continue
                if name=='item/agentMessage/delta':
                    if first is None:first=ms(t)
                elif name in ('item/started','item/completed'):
                    item=p.get('item',{})
                    kind=item.get('type')
                    if kind not in ('userMessage','agentMessage','reasoning'):raise Closed('UNEXPECTED_ITEM')
                    if name=='item/completed' and kind=='agentMessage':final=item.get('text')
                elif name=='turn/completed' and p['turn']['id']==tid:
                    if p['turn']['status']!='completed' or not final:raise Closed('TURN_FAILED')
                    v=json.loads(final)
                    if set(v)!={'reply'} or type(v['reply'])!=str:raise Closed('SCHEMA')
                    if self.cancel.is_set():raise Closed('STOP')
                    self.turns+=1
                    return dict(text=v['reply'],ttft=first,ms=ms(t),complete=True)
        except Exception:
            self.close()
            raise
        finally:self.lock.release()
    def close(self):
        self.cancel.set()
        proc=getattr(self,'proc',None)
        if proc is not None:
            try:proc.stdin.close()
            except Exception:pass
            try:proc.wait(.6)
            except subprocess.TimeoutExpired:proc.kill();proc.wait(timeout=3)
            proc.stdout.close()
        self.tmp.cleanup()
    def __enter__(self):
        try:self.open();return self
        except Exception:self.close();raise
    def __exit__(self,*a):self.close()
