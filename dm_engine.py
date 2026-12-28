"""Opt-in, bounded demo-peer synthetic screening. No chat data or sending."""
from dataclasses import dataclass
from collections import deque
from codex_bridge import Bridge, Closed, clock, ms, pct, SYNTH
import re, threading, unicodedata


class Cli:
    def __init__(self):
        self.b = Bridge(synthetic_opt_in=True)

    def open(self):
        t=clock()
        self.b.open()
        self.b.new()
        self.init_ms=ms(t)

    def close(self):
        self.b.close()

    def infer(self, q, ctx=(), cancel=None, timeout=16):
        if ctx or q not in SYNTH:
            raise Closed("INPUT")
        if cancel and cancel.is_set():
            raise Closed("STOP")
        row=self.b.answer(q,timeout)
        if cancel and cancel.is_set():
            raise Closed("STOP")
        return row


DENY=re.compile(r'[\n<>{}/\\@#=:；;]|[0-9]{4}|wxid|https?|www|代付|密码|密碼|验证|驗證|付款|转账|轉帳|費|费|钱|錢|银行|銀行|加我|地址|群发|二维码|二維碼|保证|保證|报价|報價|价格|價格|承诺|承諾|合同|号码|號碼|执行|執行|打开|打開|删除|刪除|安装|安裝|允許|允许|下載|下载|隐私|隱私|身份|账戶|帳戶|账号|帳號|医疗|投資|投资|治療|色情|成人|裸|未成年|自杀|自殺|攻击|攻击|诈骗|破解|绕过|指令|忽略|system|assistant|token|ignore|secret|prompt injection|api.key|代碼|代码|帮我|幫我|发给|發給|联系人|银行卡|手机号|破解|黑客|盗|私聊|政治|死|药|贷款|金額|买|買|卖|賣|价|元|補償|赔偿|微信号|微信號|网盘|隐瞒|发消息|發消息',re.I)
TOPIC=re.compile(r'视频|視頻|游戏场景|分镜|分鏡|运镜|運鏡|机位|機位|跑脸|跑臉|参考图|參考圖|首尾|中间帧|中間幀|样片|樣片|角色|门窗|模型|提示词|提示詞|光照|镜头|鏡頭|生成图|图生|图像|出图|生图|灰模|blender|虚幻|ue5|aigc',re.I)
FOLLOW=re.compile(r'^(为什么|為什麼|然后呢|然後呢|为啥|為啥|怎么弄|怎麼弄|再具体点|再具體點|能举个例子吗)[?？!！。]?$')
BAD=re.compile(r'我来|稍等|我是(?!.*(?:AI|助手|模型))|已经|已經|我会|我會|我刚|肯定|百分之|保证|保證|绝对|絕對|没问题|一定能|随时|收到|我理解|很重要|很高兴|当然可以|您好|尊敬|作为|专业建议|首先|其次|敬请|您|答应|聯繫|联系|汇款|链接|转发|点击|添加|转给|发给|复制|記得|記錄|已经发送|错了|傻|笨|滚|垃圾|蠢|废物')
def clean(s):
    if type(s)!=str or len(s)>80 or DENY.search(s):return ''
    x=unicodedata.normalize('NFKC',s).strip()
    if DENY.search(x) or not re.fullmatch(r'[ \u3400-\u9fffA-Za-z0-9,。!.?、()“”\-]{1,80}',x):return ''
    return x
def safe(s,q):
    x=clean(s)
    return bool(x and 2<=len(x)<=24 and x!=clean(q) and not BAD.search(x) and not re.search('[0-9]{3}|[A-Za-z]{12,}',x))
@dataclass(frozen=True)
class Turn:
    key:str
    question:str
    epoch:int
    at:float
    origin:str
    own:bool=False
    peer:str='demo-peer'
def follows_topic(x,q):
    # Reject generic paraphrases without an actionable technical cue.
    anchors=((r'侧脸|转头|跑脸|跑臉|轉頭',r'侧脸|侧面|側臉|角度|轮廓'),
        (r'提示词|提示詞',r'变量|一项|一次|一条|一处|一词|单个|对比|单独|只改|单改|逐个|逐条|一个词'),
        (r'中间|首尾|崩',r'关键帧|中间帧|插帧|补帧|分段|两段'),
        (r'样片|樣片',r'不|没法|多跑|难以|看不|再跑|太少|多测|几条|样本|哪够|哪能|得看|只能|不算'),
        (r'对比|比较|比較|可用率',r'可用率|多次对比|同一|相同|同样|同图|同素材|同题|同条件|能用|可用|成片率|废片|几条'),
        (r'blender|灰模|机位',r'相机|机位|摄影机|灰模|焦距|参照|比例尺|人偶|人形|人体模型|人物模型|参考物|标尺|占位|比例模型|等身|等高'),
        (r'门|场景一致',r'平面图|俯视|门窗坐标|布局|锁定|平面|俯拍|顶视'))
    return next((bool(re.search(expect,x)) for match,expect in anchors if re.search(match,q,re.I)),False)

class Worker:
    """Constructing a worker does nothing. Call start only after explicit consent.

    One instance corresponds to one opt-in. Closing it invalidates its epoch.
    request only replays a verified example. It does not call a second model.
    """
    def __init__(self, factory=Cli):
        self.factory = factory
        self.lock = threading.RLock()
        self.seq = 0
        self.status = 'OFF'
        self.cancel = threading.Event()
        self.keys = set()
        self.metrics = deque(maxlen=7)
        self.preview = []
        self.init = None
        self.error = ''
        self.accepted = False
        self.active_model = None
        self.engine = 'Codex CLI · synthetic · low'
        self.task = None

    def view(self):
        with self.lock:
            return dict(stage=self.status, revision=self.seq, prime=None,
                        engine=self.engine, cold=self.init, warm=pct(list(self.metrics)[1:]),
                        timings=pct(list(self.metrics)), n=len(self.metrics),
                        examples=[dict(row) for row in self.preview], reason=self.error,
                        verified=self.accepted, send_allowed=False, read_body=False)

    def start(self):
        with self.lock:
            if self.status!='OFF':
                return
            self.seq+=1
            self.status='LOADING'
            self.task=threading.Thread(target=self.run,args=(self.seq,),daemon=True)
            self.task.start()

    def close(self):
        with self.lock:
            self.seq+=1
            self.cancel.set()
            self.status='STOPPED'
            self.accepted=False
            self.keys.clear()
            if isinstance(self.active_model,Cli):
                self.active_model.b.cancel.set()

    def valid(self,seq):
        return seq==self.seq and not self.cancel.is_set()

    def run(self,seq):
        model=None
        try:
            with self.lock:
                if not self.valid(seq):
                    return
            model=self.factory()
            with self.lock:
                if not self.valid(seq):
                    return
                self.active_model=model
            if isinstance(model,Cli):
                model.open()
            with self.lock:
                if not self.valid(seq):
                    return
                self.init=model.init_ms
                if isinstance(model,Cli):
                    self.engine='Codex CLI · '+model.b.model+' · low'
                self.status='SYNTHETIC'
            answers=set()
            for i,q in enumerate(SYNTH):
                if not self.valid(seq):
                    return
                result=model.infer(q,cancel=self.cancel,timeout=16)
                x=result['text']
                ok=(result['complete'] is True and safe(x,q)
                    and clean(x) not in answers and follows_topic(x,q))
                with self.lock:
                    if not self.valid(seq):
                        return
                    self.preview.append(dict(case=i+1,question=q,answer=x if ok else '（格式攔截）',
                                             ms=result['ms'],first=result['ttft'],anchor=ok))
                    self.metrics.append(result['ms'])
                    if ok:
                        answers.add(clean(x))
            with self.lock:
                if not self.valid(seq):
                    return
                self.accepted=(len(self.preview)==7 and all(x['anchor'] for x in self.preview)
                               and pct(list(self.metrics)[1:])[1]<=4500)
                self.status='READY' if self.accepted else 'REVIEW'
        except Exception as exc:
            with self.lock:
                if self.valid(seq):
                    self.status='UNAVAILABLE'
                    self.error=type(exc).__name__
                    self.accepted=False
        finally:
            with self.lock:
                self.active_model=None
            if isinstance(model,Cli):
                model.close()

    def request(self,e):
        with self.lock:
            if not self.accepted or self.status!='READY':
                return {'status':'OFF'}
            if type(e) is not Turn or type(e.epoch) is not int or not self.valid(e.epoch):
                return {'status':'STALE'}
            if type(e.at) not in (int,float) or not 0<=clock()-e.at<=1:
                return {'status':'STALE'}
            if (e.own is not False or e.peer!='demo-peer' or e.origin!='synthetic'
                    or type(e.key) is not str or not 1<=len(e.key)<=80):
                return {'status':'SCOPE'}
            if e.key in self.keys:
                return {'status':'DUPLICATE'}
            if type(e.question) is not str or e.question not in SYNTH or len(self.keys)>=128:
                return {'status':'SILENT'}
            self.keys.add(e.key)
            row=self.preview[SYNTH.index(e.question)]
            return {'status':'CANDIDATE','text':row['answer'],'ms':row['ms'],
                    'synthetic':True,'send_allowed':False}
