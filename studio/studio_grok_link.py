"""Check the configured Grok service without submitting conversation data."""
import threading

import requests

import relay_grok_api as api


LABELS={
    "credential_unavailable":"未配置 Grok，请运行 configure.py",
    "tls":"Grok TLS 连接异常", "network":"Grok 网络异常", "timeout":"Grok 连接超时",
    "auth":"Grok 凭据不可用", "permission_denied":"Grok 权限不足",
    "quota_rate":"Grok 频率受限", "billing_required":"Grok 余额不足或本月消费已达上限",
    "missing":"未列出配置的模型", "provider_error":"Grok 接口异常",
}


class GrokLink:
    def __init__(self,model,images):
        self.model=model
        self.images=images
        self.lock=threading.Lock()
        self.changed=threading.Event()
        self.closed=threading.Event()
        self.status=dict(state="checking",label="检查 Grok 连接",code="")

    def start(self):
        threading.Thread(target=self._watch,daemon=True,name="studio-grok-link").start()

    def close(self):
        self.closed.set()
        self.changed.set()

    def state(self):
        with self.lock:
            return self.status.copy()

    def record(self,code="",*,observed=None):
        with self.lock:
            if self.closed.is_set() or (observed is not None and observed is not self.status):
                return
            if code and code not in LABELS:
                code="provider_error"
            online=self.status["state"]=="available"
            if not code:
                self.status=dict(state="available",label="Grok 已连接",code="")
            else:
                self.status=dict(state="unavailable",label=LABELS[code],code=code)
            if online != (not code):
                self.changed.set()
        if not code and not online and self.images.state().get("code")=="NETWORK":
            self.images.check_async()

    def _watch(self):
        delay=0
        while not self.closed.is_set():
            with self.lock:
                if self.closed.is_set():
                    return
                self.changed.clear()
                observed=self.status
            if observed["state"]=="available":
                self.changed.wait()
                delay=0
                continue
            if self.changed.wait(delay) or self.closed.is_set():
                continue
            try:
                with requests.Session() as client:
                    code="" if self.model in api.list_models(client) else "missing"
            except api.GrokFailure as error:
                code=str(error)
            self.record(code,observed=observed)
            delay=min(30,delay*2 or 2) if code in ("tls","network","timeout") else 60
