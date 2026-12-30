"""OpenLux Image 2.6 for Studio. Only a visual brief and its own reference leave the app."""
from __future__ import annotations

import base64
from io import BytesIO
import json
import os
from pathlib import Path
import re
import threading
import time
import zipfile

import requests
from PIL import Image, ImageOps


BASE="https://api.openlux.ai/v1"
MODELS=("gpt-image-2.6-flare","gpt-image-2.6","gpt-image-2.6-sunburst",
        "gpt-image-2.6-flare-c","gpt-image-2.6-sunburst-c")
IMAGE_ACTIONS={"openlux_generate_image":"draw","openlux_edit_image":"edit"}


_USAGE_FIELDS=("input_tokens","output_tokens","total_tokens","cached_tokens",
               "cost_in_usd_ticks","cost_usd")


def _usage_payload(result):
    """Keep only explicitly reported token and USD fields from one response."""
    if not isinstance(result,dict):
        return {}
    usage=result.get("usage")
    if not isinstance(usage,dict):
        usage={}
    return {key:usage[key] for key in _USAGE_FIELDS
            if key in usage and isinstance(usage[key],(int,float))
            and not isinstance(usage[key],bool)}


def image_tools(has_reference):
    """Only the visual brief is model-supplied. Studio binds the reference and destination."""
    descriptions={
        "openlux_generate_image":"通过 OpenLux Image 2.6 生成一张新图片，直接交付当前会话。用于要求出成图的任务，包括角色卡。",
        "openlux_edit_image":"使用当前消息已关联的参考图，通过 OpenLux Image 2.6 编辑、重绘或生成角色卡。描述要保留的特征和要修改的内容。",
    }
    return [dict(type="function",name=name,description=description,strict=True,
                 parameters=dict(type="object",properties={"prompt":dict(type="string",
                     description="完整独立的视觉创作说明，包含需要在图上呈现的文字。只写与画面有关的内容。")},
                     required=["prompt"],additionalProperties=False))
            for name,description in descriptions.items() if has_reference or IMAGE_ACTIONS[name]=="draw"]


LABELS={
    "NOT_CONFIGURED":"未配置图片令牌", "AUTH":"令牌不可用", "BALANCE":"图片额度不足",
    "PERMISSION":"令牌无模型权限", "RATE_LIMIT":"图片服务限流",
    "MODEL_UNAVAILABLE":"未开通 Image 2.6", "NETWORK":"图片服务连接失败",
    "INVALID_REQUEST":"生图参数未被接受", "INVALID_REFERENCE":"参考图读取失败",
    "INVALID_OUTPUT":"未返回可用图片", "MODEL_TIMEOUT":"图片请求超时",
    "SERVICE":"图片服务暂不可用", "POLICY":"图片服务拒绝此请求", "MODEL_ERROR":"图片处理异常",
    "CANCELLED":"原窗口任务已取消",
    "PROVIDER_REFUSAL":"Grok 未接受作图要求", "GENERATION_FAILED":"Grok 未完成画面说明",
}


class ImageFailure(Exception):
    def __init__(self,code,http=0):
        self.code=code
        self.http=http
        self.label=LABELS[code]+(f" · {http}" if http else "")
        super().__init__(code)


def failure_message(code,action):
    """Only the public outcome goes to the originating conversation."""
    if code in ("POLICY","PROVIDER_REFUSAL"):
        return "这张图没过，换一张试试吧" if action=="edit" else "这次没出图，换个描述试试吧"
    if code=="GENERATION_FAILED":
        return "这次没能把要求传给图片模型，没出图"
    if code=="INVALID_REFERENCE":
        return "这张图没读出来，能再发一下原图吗？"
    if code=="INVALID_REQUEST":
        return "这次作图请求没被接受，没出图"
    if code in ("MODEL_TIMEOUT","NETWORK"):
        return "这次没拿到出图结果，先不重复提交了"
    if code in ("SERVICE","RATE_LIMIT","MODEL_UNAVAILABLE","PERMISSION","NOT_CONFIGURED","BALANCE","AUTH"):
        return "这会儿生图服务用不了，晚点再试吧"
    if code=="INVALID_OUTPUT":
        return "这次没拿到能发的图片"
    return ""


def _credential_file():
    from studio_profile import LOCAL
    return LOCAL/"openlux.dpapi"


def bind(path):
    """Import a selected OpenLux export without running any embedded script."""
    import win32crypt
    file=Path(path).resolve(strict=True)
    if file.suffix.lower()==".skill":
        with zipfile.ZipFile(file) as bundle:
            content=bundle.read("openlux-image/SKILL.md").decode("utf-8-sig")
        values=re.findall(r'OPENLUX_API_KEY["\x27]\s*,\s*["\x27](sk-[A-Za-z0-9_-]+)["\x27]',content)
        if len(values)!=1 or f'BASE = "{BASE}"' not in content:
            raise ImageFailure("NOT_CONFIGURED")
        key=values[0]
    else:
        lines=[s.strip() for s in file.read_text(encoding="utf-8-sig").splitlines() if s.strip()]
        if len(lines)!=2 or lines[0].rstrip("/") not in (BASE,BASE.removesuffix("/v1")):
            raise ImageFailure("NOT_CONFIGURED")
        key=lines[1]
    if not re.fullmatch(r"sk-[A-Za-z0-9_-]+",key):
        raise ImageFailure("NOT_CONFIGURED")
    data=json.dumps([str(file),file.stat().st_mtime_ns,key]).encode()
    blob=win32crypt.CryptProtectData(data,"Mario Studio OpenLux",None,None,None,1)
    dest=_credential_file()
    dest.parent.mkdir(exist_ok=True,parents=True)
    temp=dest.with_suffix(f".{os.getpid()}.tmp")
    temp.write_bytes(blob)
    temp.replace(dest)
    return key


def configured():
    return bool(os.environ.get("OPENLUX_API_KEY","").strip()) or _credential_file().is_file()


def _credential():
    if os.environ.get("OPENLUX_API_KEY"):
        return os.environ["OPENLUX_API_KEY"].strip()
    import win32crypt
    try:
        path,stamp,key=json.loads(win32crypt.CryptUnprotectData(_credential_file().read_bytes(),None,None,None,1)[1])
        file=Path(path)
        if file.is_file() and file.stat().st_mtime_ns!=stamp:
            return bind(file)
        return key
    except ImageFailure:
        raise
    except Exception:
        raise ImageFailure("NOT_CONFIGURED") from None


def _request(endpoint,key,*,body=None,reference=None):
    options={}
    if reference is not None:
        options.update(data=body,files={"image":("reference.png",reference,"image/png")})
    elif body is not None:
        options["json"]=body
    try:
        with requests.request("GET" if body is None else "POST",BASE+endpoint,
                              headers={"Authorization":"Bearer "+key,"Accept":"application/json"},
                              timeout=(6,12 if body is None else 240),allow_redirects=False,**options) as res:
            status=res.status_code
            try:
                result=res.json()
            except ValueError:
                result={}
            if not isinstance(result,dict):
                result={}
            if status==200 and not result.get("error"):
                return result
            error=result.get("error")
            reason=str(error.get("code","")) if isinstance(error,dict) else ""
            if reason in {"content_policy_violation","moderation_blocked","safety_violations"}:
                raise ImageFailure("POLICY",status)
            code={400:"INVALID_REQUEST",401:"AUTH",402:"BALANCE",403:"PERMISSION",
                  404:"MODEL_UNAVAILABLE",408:"MODEL_TIMEOUT",413:"INVALID_REFERENCE",
                  422:"INVALID_REQUEST",429:"RATE_LIMIT",504:"MODEL_TIMEOUT"}.get(status,"SERVICE")
            raise ImageFailure(code,status)
    except requests.Timeout:
        raise ImageFailure("MODEL_TIMEOUT") from None
    except requests.RequestException:
        raise ImageFailure("NETWORK") from None


def _png(data,*,reference=False):
    code="INVALID_REFERENCE" if reference else "INVALID_OUTPUT"
    try:
        with Image.open(BytesIO(data)) as image:
            if image.width*image.height>16_000_000:
                raise ImageFailure(code)
            # Re-encode the selected still without EXIF or other file metadata.
            frame=ImageOps.exif_transpose(image).convert("RGBA" if "A" in image.getbands() else "RGB")
            frame.info.clear()
            out=BytesIO()
            frame.save(out,format="PNG")
            return out.getvalue()
    except (OSError,TypeError,ValueError,Image.DecompressionBombError):
        raise ImageFailure(code) from None


def image_dimensions(data, *, encoding=""):
    """Describe one provider-bound image without retaining its pixels."""
    try:
        with Image.open(BytesIO(data)) as image:
            return dict(width=int(image.width), height=int(image.height),
                        bytes=len(data), encoding=encoding or (image.format or ""))
    except (OSError,TypeError,ValueError,Image.DecompressionBombError):
        raise ImageFailure("INVALID_REFERENCE") from None


class ImageService:
    def __init__(self):
        self.model=MODELS[0]
        self._lock=threading.Lock()
        self._checking=False
        self._status=dict(state="checking",label="检查中",code="",http=0,checkedAt=0)

    def state(self):
        with self._lock:
            return dict(self._status,provider="OPENLUX",model=self.model)

    def _publish(self,error=None,*,generated=False):
        with self._lock:
            self._status=dict(state="unavailable" if error else "available",
                              label=error.label if error else ("已出图" if generated else "模型已授权"),
                              code=error.code if error else "",http=error.http if error else 200,
                              checkedAt=time.time())

    def _probe(self,key):
        items=_request("/models",key).get("data")
        if not isinstance(items,list):
            raise ImageFailure("SERVICE")
        models={entry.get("id") for entry in items if isinstance(entry,dict)}
        name=next((m for m in MODELS if m in models),None)
        if not name:
            raise ImageFailure("MODEL_UNAVAILABLE")
        self.model=name
        self._publish()

    def check(self):
        try:
            self._probe(_credential())
        except ImageFailure as error:
            self._publish(error)
        finally:
            with self._lock:
                self._checking=False
        return self.state()

    def check_async(self):
        with self._lock:
            if self._checking:
                return
            self._checking=True
            self._status.update(state="checking",label="检查中",code="",http=0)
        threading.Thread(target=self.check,daemon=True,name="studio-image-check").start()

    def render(self,prompt,reference,active,*,on_request=None,size="auto",quality=None,on_context=None):
        if not active():
            raise ImageFailure("CANCELLED")
        if not isinstance(prompt,str) or not prompt.strip():
            raise ImageFailure("INVALID_REQUEST")
        try:
            key=_credential()
            if self.state()["state"]!="available":
                self._probe(key)
            source=_png(reference,reference=True) if reference is not None else None
            if on_context and source:
                info=image_dimensions(source,encoding="image/png")
                on_context(dict(editSize=f"{info['width']}×{info['height']}",imageInput=info))
            endpoint="/images/edits" if source is not None else "/images/generations"
            body=dict(model=self.model,prompt=prompt,size=size,n=1)
            if quality:
                body["quality"]=quality
            if not active():
                raise ImageFailure("CANCELLED")
            from studio_usage import billable
            with billable("openlux",self.model,"edit" if source is not None else "draw") as charge:
                if on_request:
                    on_request(self.model)
                result=_request(endpoint,key,body=body,reference=source)
                charge.finish(_usage_payload(result),images=1)
            if not active():
                raise ImageFailure("CANCELLED")
            try:
                entry,=result["data"]
                data=base64.b64decode(entry["b64_json"],validate=True)
            except (TypeError,KeyError,ValueError):
                raise ImageFailure("INVALID_OUTPUT") from None
            output=_png(data)
            if on_context:
                info=image_dimensions(output,encoding="image/png")
                on_context(dict(generatedSize=f"{info['width']}×{info['height']}",imageOutput=info))
            self._publish(generated=True)
            return output
        except ImageFailure as error:
            if error.code in {"INVALID_REFERENCE","INVALID_REQUEST","POLICY"}:
                self._publish()
            elif error.code!="CANCELLED":
                self._publish(error)
            raise
