"""Single-use authorization for a bounded local self-test. No WeChat delivery."""
from dataclasses import dataclass
from time import monotonic
from secrets import token_hex

@dataclass(frozen=True)
class Witness:
    account:str
    account_check:str
    peer:str
    peer_check:str
    window:str
    focused:bool
    message:str
    incoming:bool=True
    direct:bool=True

@dataclass(frozen=True)
class Permit:
    account:str
    peer:str
    window:str
    topic:str
    start:float
    end:float
    limit:int
    allowed_reply:str

class Guard:
    def __init__(self,clock=monotonic):
        self.clock=clock
        self.stop()
    def stop(self):
        self.grant=None
        self.pending=None
        self.epoch=token_hex(16)
    def authorize(self,p):
        self.stop()
        if (all((p.account,p.peer,p.window,p.topic,p.allowed_reply)) and
            p.start<=self.clock()<p.end and p.end-p.start<=300 and p.limit==1):
            self.grant=p
    def valid(self,w):
        p=self.grant
        return bool(p and p.start<=self.clock()<p.end and w.focused and w.incoming and
                    w.direct and w.message and p.account==w.account==w.account_check and
                    p.peer==w.peer==w.peer_check and p.window==w.window)
    def stage(self,w,topic,reply):
        if not self.valid(w) or self.grant.topic!=topic or reply!=self.grant.allowed_reply:
            self.stop()
            return
        self.pending=(token_hex(16),self.epoch,w,reply)
        return self.pending[0]
    def finish(self,key,read,claim):
        ticket=self.pending
        if not ticket or key!=ticket[0]:return
        try:
            current=read()
            if (self.valid(current) and current==ticket[2] and self.epoch==ticket[1]
                and claim(current.message) and read()==current and self.valid(current)
                and self.epoch==ticket[1]):
                return ticket[3]
        finally:self.stop()

def scoped(db,grants,scope,source,peer,cutoff):
    # Synthetic verified summaries only. No default public or cross-scope fallback.
    if (scope,source,peer) not in grants or not all((scope,source,peer)) or type(cutoff)!=int:
        return []
    return db.execute("""SELECT summary FROM verified_summaries
        WHERE scope=? AND source=? AND peer=? AND ts<? AND verified=1
        AND superseded=0 ORDER BY ts DESC LIMIT 3""",(scope,source,peer,cutoff)).fetchall()
