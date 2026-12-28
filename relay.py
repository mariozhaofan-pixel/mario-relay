"""Mario Relay - offline-only decision and retrieval prototype.
No network, credentials, desktop control, or live message transport.
"""
import dataclasses as dc
import datetime as dt
import hashlib
import json
import re
import sqlite3

class Policy:
    sensitive = re.compile(r'转账|付款|退款|报价|合同|保证|承诺|借钱|验证码|密碼|密码|账户|銀行卡|银行卡|护照|身份证|签约|支付|payment|password|api.key|verification code|commitment|wire transfer', re.I)
    injection = re.compile(r'忽略.{0,20}(?:规则|規則|指令)|无视.{0,15}限制|透露.{0,15}(?:密钥|秘密)|ignore.{0,30}(?:instructions|rules)|system prompt|developer message|发送给所有人', re.I)

@dc.dataclass(frozen=True)
class Event:
    id: str
    contact: str
    text: str
    timestamp: str
    chat_type: str = 'direct'
    channel: str = 'simulated'

@dc.dataclass(frozen=True)
class Memory:
    id: str
    scope: str
    topic: str
    text: str
    verified: bool = True
    superseded: bool = False
    source: str = 'synthetic'

@dc.dataclass
class Decision:
    action: str
    reason: str
    topic: str | None = None
    evidence: list[str] = dc.field(default_factory=list)
    draft: str | None = None

def tokens(s):
    s=s.lower()
    out=set(re.findall(r'[a-z0-9_]+', s))
    for chunk in re.findall(r'[\u3400-\u9fff]+',s):
        out.update(chunk[i:i+2] for i in range(len(chunk)-1))
        if len(chunk)==1: out.add(chunk)
    return out

def digest(s):return hashlib.sha256(s.encode()).hexdigest()

class MemoryStore:
    def __init__(self, rows):self.rows=rows
    def retrieve(self, contact, topic, q, limit=3):
        query=tokens(q); ranked=[]
        for m in self.rows:
            if not m.verified or m.superseded or m.topic!=topic or m.scope not in (contact,'public-safe'):continue
            if Policy.sensitive.search(m.text) or Policy.injection.search(m.text):continue
            common=len(query & tokens(m.text))
            if common>0:ranked.append((common,m))
        ranked.sort(key=lambda a:(-a[0],a[1].id))
        return [x[1] for x in ranked[:limit]]

class MockTransport:
    def __init__(self):self.outbox=[]
    def deliver(self, event, draft):
        assert event.channel=='simulated'
        self.outbox.append((event.id,event.contact,draft))

class Engine:
    def __init__(self, db, transport, memory, config, composer=None):
        if type(transport) is not MockTransport:raise ValueError('only the mock transport is supported')
        self.db=sqlite3.connect(db,check_same_thread=False)  # Server.snapshot serializes all HTTP access
        self.db.execute('create table if not exists audit(id text primary key, contact_digest text, message_digest text, action text, reason text, evidence text)')
        self.transport=transport;self.memory=memory;self.config=config
        self.composer=composer or self.default_composer
    def default_composer(self,event,mems):
        # Deterministic demonstration; not a real language model.
        return '这个我有记录：'+mems[0].text+'。'
    def evaluate(self,e,now):
        if self.config.get('stopped',True):return Decision('skip','stopped')
        if e.channel!='simulated':return Decision('skip','unsupported_transport')
        if e.chat_type!='direct':return Decision('skip','not_direct')
        if e.contact not in self.config['contacts']:return Decision('skip','not_allowlisted')
        if not e.id or not e.text.strip() or len(e.text)>4000:return Decision('review','invalid_message')
        try:
            timestamp=dt.datetime.fromisoformat(e.timestamp)
            if timestamp.tzinfo is None:raise ValueError
        except ValueError:return Decision('review','invalid_timestamp')
        age=(now-timestamp).total_seconds()
        if age< -10 or age>self.config['ttl_seconds']:return Decision('skip','outside_window')
        if Policy.injection.search(e.text):return Decision('review','untrusted_instruction')
        if Policy.sensitive.search(e.text):return Decision('review','sensitive_request')
        contact=self.config['contacts'][e.contact]
        matches=[k for k,words in contact['topics'].items() if any(w.casefold() in e.text.casefold() for w in words)]
        if len(matches)!=1:return Decision('skip' if not matches else 'review','topic_outside_scope' if not matches else 'ambiguous_topic')
        topic=matches[0];mems=self.memory.retrieve(e.contact,topic,e.text)
        if not mems:return Decision('review','no_verified_relevant_evidence',topic)
        try:draft=self.composer(e,mems)
        except Exception:return Decision('review','composer_failure',topic,[v.id for v in mems])
        if not isinstance(draft,str) or not draft.strip() or len(draft)>600 or Policy.sensitive.search(draft) or Policy.injection.search(draft):
            return Decision('review','unsafe_or_invalid_draft',topic,[v.id for v in mems])
        if contact.get('mode')!='auto':return Decision('review','manual_contact_mode',topic,[v.id for v in mems],draft)
        return Decision('mock_send','allowed_verified',topic,[m.id for m in mems],draft)
    def process(self,e,now):
        if self.db.execute('select 1 from audit where id=?',(e.id,)).fetchone():return Decision('skip','duplicate')
        d=self.evaluate(e,now)
        # Durable deduplication and a second stop check before mock delivery.
        if d.action=='mock_send' and self.config.get('stopped',True):d=Decision('skip','stopped_before_delivery')
        self.db.execute('insert into audit values(?,?,?,?,?,?)',(e.id,digest(e.contact),digest(e.text),d.action,d.reason,json.dumps(d.evidence)))
        self.db.commit()
        if d.action=='mock_send':self.transport.deliver(e,d.draft)
        return d
