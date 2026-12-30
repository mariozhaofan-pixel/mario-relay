"""Grok request and local context formatting."""
import re, hashlib
class GrokFailure(RuntimeError):pass
from knowledge.privacy import (SECRET as _SECRET, MORE_SECRET as _MORE_SECRET,
                               CONTACT as _CONTACT, current_input, redact)
_ID=re.compile(r"[A-Za-z0-9_.:-]{1,128}")
_TOP={"event_id","latest","owner_utterance","last_verified_task","visible_conversation","recent","evidence","question_focus","targeted_mention","direct_identity_question","answer_type","reference_versions","category","local_public_project_facts","needs_public_verification","public_evidence","verification_status","live_group_trend","same_group_visual_evidence","prior_confirmed_ai_replies","request","verified_same_chat_caption","kind","_scope"}
_TOP.update({"accepted_request","different_reference","reference","scene","pose"})
_NESTED={"speaker","sender","nickname","sender_id","text","role","freshness","id","event_id","task_id","action","result","scope","target","kind","url","verified_at","current_paired_image","recent_visual_descriptions","current_verified","message","reason"}
def sensitive_text(value):return bool(_SECRET.search(value) or _MORE_SECRET.search(value))
def safe_text(value,*,current=False):
    t=redact(str(value or ""))
    t=re.sub(r"@[^\s,，。!?！？:：;；]+",lambda x:x.group(0) if x.group(0).lower()=="@mario" else "@participant",t)
    t=re.sub(r"(https?://[^\s?]+)\?[^\s]+",r"\1?[query withheld]",t)
    return t[:1600]
def sanitize_payload(data):
    out={};scope_seed=str(data.get("_scope","local"))[:64]
    # Sensitive local nicknames/entity-history and private evidence are excluded.
    # Relevant public facts/verified links and bounded same-chat recent snippets remain.
    deny={"_scope","group_entity_evidence","entity","group_technical_history","public_owner_profile_evidence","owner_group_style","runtime_capabilities","private_profile","account_id"}
    def clean(v,key="",depth=0):
        if depth>5:return None
        if isinstance(v,str):
            if key in ("speaker","sender","nickname","sender_id"):
                return "speaker-"+hashlib.sha256((scope_seed+":"+v).encode()).hexdigest()[:8]
            if key in ("event_id","target_event_id","task_id","id","action","result","scope","target","kind"):
                if not _ID.fullmatch(v) or sensitive_text(v) or (_CONTACT.search(v) and not re.fullmatch(r"[a-fA-F0-9]{16,64}",v)):
                    if key=="event_id":raise GrokFailure("invalid event identity")
                    return "[identifier withheld]"
                return v
            if key=="latest" and data.get("kind") in ("dm","group"):
                return current_input(v)
            return safe_text(v)
        if type(v) in (int,float,bool) or v is None:return v
        if isinstance(v,list):
            return [clean(x,key,depth+1) for x in v[-8:]]
        if isinstance(v,dict):
            return {str(k):clean(x,str(k),depth+1) for k,x in v.items() if str(k) in _NESTED and str(k) not in deny}
        return None
    for k,v in data.items():
        if k=="assets" and isinstance(v,list):
            # The model selects a scoped output by ID. Never include its file or source chat.
            out[k]=[{name:clean(item[name],name) for name in ("id","scene","pose","width","height","personal")
                     if name in item} for item in v if isinstance(item,dict)]
            continue
        if k=="image_task" and isinstance(v,dict):
            out[k]={name:clean(v[name],name) for name in ("request","status") if name in v}
            continue
        if k in deny or k not in _TOP:continue
        if k=="evidence":
            # Only local/public evidence explicitly marked as public or a real
            # owner task receipt; do not pass arbitrary private profile cards.
            v=[x for x in v if isinstance(x,dict) and ("PUBLIC" in str(x.get("id","")).upper() or x.get("id")=="OWNER-TASK-RECEIPT")][:2]
        if k in ("recent","visible_conversation"):v=list(v)[-5:]
        out[k]=clean(v,k)
    return out
