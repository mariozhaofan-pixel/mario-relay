"""Mario Studio local control plane. Opening a view never grants chat access."""
from __future__ import annotations
import ctypes
from collections import Counter
from dataclasses import replace
import json
import math
import msvcrt
import os
from pathlib import Path
import secrets
import subprocess
import sys
import threading
import time
import uuid
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import urlsplit, parse_qs

ctypes.windll.user32.SetProcessDpiAwarenessContext(ctypes.c_void_p(-4))
import studio_capture as capture
import studio_drafts
import studio_catalog
import studio_codex
from studio_profile import GROUP_AUDIENCES, MODEL
from studio_brain import Brain
from studio_harness import TOOL_NAMES
from studio_runtime import Runtime
from studio_usage import UsageLedger, usage_turn
import relay_watchdog

ROOT=Path(__file__).resolve().parent
LIVE=ROOT/"live"
UI=ROOT/"studio_ui"
SHELL=ROOT/"build"/"studio_shell"/"MarioStudio.exe"


class Problem(Exception):
    pass


def choose_reference_folder():
    """Show a native folder picker only after a deliberate Studio button click."""
    import tkinter
    from tkinter.filedialog import askdirectory
    root=tkinter.Tk()
    root.withdraw()
    try:
        folder=askdirectory(parent=root,title="选择仅属于本会话的原图文件夹",mustexist=True)
        return Path(folder) if folder else None
    finally:
        root.destroy()


def qualify(targets,ocr):
    """Read one selected frame per target before relinquishing a working listener."""
    from contextlib import closing
    for t in targets:
        stop=threading.Event()
        timeout=threading.Timer(10,stop.set)
        timeout.start()
        try:
            with closing(capture.stream([t],stop)) as frames:
                actual,packet=next(frames)
                try:
                    if actual!=t:
                        raise ValueError("binding")
                    capture.read(t,packet,ocr)
                finally:
                    packet.clear()
        except Exception:
            raise Problem("所选窗口未通过采集或标题核验，旧监听保持原状") from None
        finally:
            stop.set()
            timeout.cancel()


def read_json(path):
    try:
        return json.loads(path.read_text(encoding="utf-8-sig"))
    except (ValueError,OSError):
        return {}


def known(target):
    return capture.known_name(target)


class Legacy:
    def __init__(self,root):
        self.root=root
        self.live=root/"live"
        self.pause_flag=self.live/"SEND_PAUSED.visible"
        self.stop_flag=root/"STOP.visible"
        self.fp=None

    def status(self):
        return read_json(self.live/"multiwindow-unified-status.json")

    def healthy(self,d):
        return relay_watchdog.good_status(d,time.time(),relay_watchdog.alive(d.get("pid")))

    def pause(self,paused):
        if paused:
            self.pause_flag.touch()
        else:
            self.pause_flag.unlink(missing_ok=True)

    def acquire(self):
        """Only manual Apply may transfer the same physical-writer lock."""
        if self.fp:
            return
        old=self.status()
        if relay_watchdog.alive(old.get("pid")):
            if not self.healthy(old):
                raise Problem("旧服务正在切换，监听保持原状")
            was_paused=self.pause_flag.exists()
            self.pause(True)
            try:
                until=time.monotonic()+9
                while time.monotonic()<until:
                    s=self.status()
                    if s.get("pid")!=old["pid"] or s.get("grant")!=old["grant"]:
                        raise Problem("旧服务已更换，未执行接管")
                    busy=any(s.get(k) for k in ("private_sending","owner_send_pending",
                        "owner_group_tasks_pending","owner_plan_pending","owner_receipt_pending"))
                    if s.get("send_paused") and not busy and not s["scopes"]["FOOTBALL-GROUP"].get("ingress",{}).get("send_claimed"):
                        break
                    time.sleep(.15)
                else:
                    raise Problem("旧服务仍有任务在处理，未中断当前任务")
                self.stop_flag.touch()
            finally:
                if not was_paused and not self.stop_flag.exists():
                    self.pause(False)
            limit=time.monotonic()+15
            while relay_watchdog.alive(old["pid"]) and time.monotonic()<limit:
                time.sleep(.15)
            if relay_watchdog.alive(old["pid"]):
                raise Problem("旧发送器尚未退出，新发送器未启用")
            if not was_paused:
                self.pause(False)
        fp=(self.root/"drill.lock").open("a+b")
        fp.seek(0)
        try:
            msvcrt.locking(fp.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            fp.close()
            raise Problem("发送权限仍在其他进程中")
        self.fp=fp
        # STOP remains visible to legacy watchdogs. Studio has its own revocation event.

    def close(self):
        if self.fp:
            self.fp.close()
            self.fp=None


class Studio:
    def __init__(self,root=ROOT,*,discover=capture.discover,legacy=None,standby=False):
        self.root=root
        self.discover=discover
        self.legacy=legacy or Legacy(root)
        self.live=root/"live"
        self.live.mkdir(exist_ok=True)
        capture.restore_bindings(read_json(self.live/"studio-selection.json"))
        from knowledge.role_index import catalog as role_catalog
        self.skills=role_catalog()
        self.rag_counts=Counter(card["scope"] for card in studio_catalog.catalog()["cards"])
        from studio_openlux import ImageService
        self.images=ImageService()
        self.brain=Brain(self.live/"studio-knowledge.sqlite3",image_service=self.images)
        self.codex_installed=bool(studio_codex.executable())
        self.runtime=Runtime(self.brain,None if standby else self.live/"studio-receipts.sqlite3")
        self.usage=UsageLedger(self.live)
        self.runtime.usage=self.usage
        self._usage_windows=[]
        self.mutex=threading.RLock()
        self.bindings={}
        self.read_only=set()
        self.paused=False
        self.switch=False
        self.own=False
        # Refresh on real activity. Periodically pick up edits from other local tools.
        self._state_metadata_cache=None
        self._state_metadata_at=0.0
        self._state_metadata_ttl=5.
        self.model=MODEL
        if root==ROOT:
            from studio_grok_link import GrokLink
            self.brain.link=GrokLink(self.model,self.images)
            from relay_grok_api import configured
            from studio_openlux import configured as image_configured
            if configured():
                self.brain.link.start()
            else:
                self.brain.link.record("credential_unavailable")
            if image_configured():
                self.images.check_async()
            else:
                from studio_openlux import ImageFailure
                self.images._publish(ImageFailure("NOT_CONFIGURED"))

    def save_selection(self):
        """Remember existing grants by local scope only, never drafts or chat text."""
        rows=[{"id":sid,"kind":kind,"read_only":sid in self.read_only,
               "anchor":[target.hwnd,target.pid,target.born_high,target.born_low]}
              for sid,(target,kind) in self.bindings.items() if capture.has_binding(target)]
        path=self.live/"studio-selection.json"
        temp=path.with_suffix(".tmp")
        temp.write_text(json.dumps(dict(paused=self.paused,windows=rows)),encoding="utf-8")
        temp.replace(path)

    def resolve_selection(self,records):
        requested={row["id"]:row for row in records
                   if isinstance(row,dict) and isinstance(row.get("id"),str)}
        bindings={}
        for name,binding in capture.AUTHORIZED.items():
            sid=capture._opaque_id(*binding)
            if sid not in requested or name not in studio_catalog.AUDIENCES:
                continue
            target=capture.authorized_target(name)
            bindings[sid]=(target,target.kind)
        if requested.keys()-bindings.keys():
            for target in self.discover():
                sid=target.id
                if sid in bindings or sid not in requested:
                    continue
                record=requested[sid]
                kind=record.get("kind")
                anchor=[target.hwnd,target.pid,target.born_high,target.born_low]
                if (record.get("anchor")!=anchor or kind not in ("dm","group")
                        or target.kind not in (kind,"unknown")):
                    continue
                selected=replace(target,kind=kind,selected=True)
                if capture.has_binding(selected) and capture.verify(selected):
                    bindings[sid]=(selected,kind)
        return bindings,{sid for sid in bindings if requested[sid].get("read_only") is not False}

    def bind_knowledge(self,bindings):
        scopes={}
        for sid,(target,kind) in bindings.items():
            audience=studio_catalog.AUDIENCES.get(known(target))
            if not audience and kind=="group" and target.title in GROUP_AUDIENCES and capture.has_binding(target):
                row=capture._unique_chat((target.hwnd,target.pid,target.born_high,target.born_low,target.title,kind))
                if row and row[0]==target.hwnd:
                    audience=GROUP_AUDIENCES[target.title]
            if audience:
                self.brain.bind(sid,audience)
                scopes[audience]=sid
        self.rag_directory=studio_catalog.catalog(scopes=scopes)
        self.rag_counts=Counter(card["scope"] for card in self.rag_directory["cards"])

    def restore_selection(self):
        saved=read_json(self.live/"studio-selection.json")
        if not saved.get("windows") or relay_watchdog.alive(self.legacy.status().get("pid")):
            return
        bindings,read_only=self.resolve_selection(saved["windows"])
        if not bindings:
            return
        self.legacy.acquire()
        self.own=True
        self.paused=saved.get("paused") is True
        self.bindings=bindings
        self.bind_knowledge(bindings)
        self.read_only=read_only
        if not self.paused:
            self.runtime.select(bindings,read_only=self.read_only)

    def renew_pair(self):
        """Qualify both windows read-only before transferring the saved grants."""
        expected={capture._opaque_id(*b) for b in capture.AUTHORIZED.values()}
        if not expected.issubset(self.bindings) or all(capture.verify(self.bindings[s][0]) for s in expected):
            return
        pair=capture.replacement_pair()
        if not pair:
            return
        qualify(pair.values(),self.runtime.ocr())
        if pair!=capture.replacement_pair():
            raise Problem("微信窗口已更换，等待核对原会话")
        updated=dict(self.bindings)
        for name,t in pair.items():
            sid=capture._opaque_id(*capture.AUTHORIZED[name])
            updated[sid]=(replace(t,id=sid),t.kind)
        capture.SESSION.update({name:(t.hwnd,t.pid,t.born_high,t.born_low,t.title,t.kind)
                                for name,t in pair.items()})
        self.bindings=updated

    def routing(self):
        return dict(mode=self.brain.route_mode,main=self.model,fast="grok-4.3")

    @staticmethod
    def media_state(channel):
        if not channel:
            return None
        counters=channel.stats
        ref=channel.reference if not channel.read_only else None
        rendering=[j for j in channel.group_jobs if j.picture and j.result is None]
        pending=sum(j.turn.get("imagePhase")=="等待图片模型" for j in rendering)
        return dict(folderBound=bool(channel.media_folder or channel.weixin_folder),
                    autoFolder=bool(channel.weixin_folder),canSend=channel.can_send_image(),
                    rwTemp=bool(channel.weixin_folder and not channel.read_only and not channel.stop.is_set()),
                    rwTempMatches=counters.get("rwtemp_matches",0),
                    rendering=len(rendering)-pending,pendingImages=pending,
                    waitingImages=sum(j.picture and j.result is not None for j in channel.group_jobs),
                    imageStatus=channel.last_image.get("imagePhase",""),
                    lastImageFailure=dict(getattr(channel,"last_image_failure",{}) or {}) or None,
                    imageTools=counters.get("image_tools",0),lateImages=counters.get("image_late",0),
                    imageRequests=counters.get("image_requests",0),imageFailed=counters.get("image_failed",0),
                    imageRechecks=counters.get("image_rechecks",0),
                    originalInputs=counters.get("original_inputs",0),previewInputs=counters.get("preview_inputs",0),
                    localImages=counters.get("local_images",0),
                    received=counters.get("visual",0), images=counters.get("images",0),
                    stickers=counters.get("stickers",0), animated=counters.get("animated",0),
                    stickerInputs=counters.get("sticker_inputs",0),
                    stickerDecisions=counters.get("sticker_decisions",0),
                    stickerSkips=counters.get("sticker_skips",0),
                    stickerRecovered=counters.get("sticker_recovered",0),
                    stickerLearned=counters.get("sticker_learned",0),
                    stickerHits=counters.get("sticker_hits",0),
                    indexedReferences=counters.get("reference_index_hits",0),
                    activeImagePhase=next((j.turn.get("imagePhase") for j in rendering
                                           if j.turn.get("imagePhase")),""),
                    originals=counters.get("originals",0), vision=counters.get("vision",0),
                    viewerOriginals=counters.get("viewer_originals",0),
                    viewerAttempts=counters.get("viewer_attempts",0),
                    waitingPhotos=len(channel.waiting_references),
                    photoFollowups=counters.get("photo_followups",0),
                    generated=counters.get("generated",0), edits=counters.get("edits",0),
                    previews=counters.get("image_previews",0), actions=counters.get("image_actions",0),
                    echoes=counters.get("image_echoes",0),confirmed=counters.get("image_confirmed",0),
                    unknown=counters.get("image_unknown",0),visibleReferences=counters.get("visible_references",0),
                    reference=dict(id=ref.event_id,kind=ref.kind,original=bool(ref.original)) if ref else None)

    def usage_windows(self):
        # Reuse the workbench's window list. Reading a bill never starts capture.
        with self.mutex:
            current={w["id"]:dict(w,selected=w["id"] in self.bindings)
                     for w in self._usage_windows}
            for sid,(t,kind) in self.bindings.items():
                current[sid]=dict(id=sid,title=t.title,kind=kind,selected=True)
            return list(current.values())

    def state(self):
        with self.mutex:
            seen={t.id:t for t in self.discover()}
            s=self.legacy.status() if not self.own else {}
            healthy=bool(self.bindings and not self.paused) if self.own else self.legacy.healthy(s)
            paused=self.paused if self.own else self.legacy.pause_flag.exists()
            events=[]
            windows=[]
            # Read the independent SQLite and draft metadata before taking
            # Runtime.lock.  State is polled by the workbench every 250 ms,
            # and these reads never need to serialize capture or send work.
            receipt_cache={}
            context_cache={}
            draft_cache={}
            if self.own:
                with self.runtime.lock:
                    metadata_key=tuple(
                        (sid,c.stats.get("transcript_rows",0),c.stats.get("confirmed",0),
                         c.stats.get("unknown",0),c.stats.get("held",0)) if c else (sid,)
                        for sid in self.bindings for c in (self.runtime.channels.get(sid),))
                now=time.monotonic()
                cached=self._state_metadata_cache
                if (cached and cached["key"]==metadata_key and
                        now-self._state_metadata_at<self._state_metadata_ttl):
                    receipt_cache,context_cache,draft_cache,settings=cached["value"]
                else:
                    receipts=self.runtime.receipts
                    for sid,(target,_) in self.bindings.items():
                        receipt_cache[sid]=receipts.latest(sid) if receipts else None
                        context_cache[sid]=self.brain.context.stats(sid)
                        draft_cache[sid]=(known(target)=="FOOTBALL-GROUP" and
                                         studio_drafts.location(self.live,sid).exists())
                    settings=self.brain.settings()
                    self._state_metadata_cache={"key":metadata_key,
                                                "value":(receipt_cache,context_cache,draft_cache,settings)}
                    self._state_metadata_at=now
            else:
                settings=self.brain.settings()
            with self.runtime.lock:
                for sid,(t,kind) in self.bindings.items():
                    running=self.runtime.channels.get(sid)
                    if running and running.target!=t and running.target.id==sid and running.kind==kind:
                        t=running.target
                        self.bindings[sid]=(t,kind)
                    seen.setdefault(sid,t)
                for sid,t in seen.items():
                    src=known(t)
                    c=self.runtime.channels.get(sid)
                    selected=(sid in self.bindings if self.own else
                              bool(healthy and src and src in s.get("scopes",{})))
                    kind=self.bindings[sid][1] if sid in self.bindings else t.kind
                    available=t.available and (not selected or capture.verify(self.bindings[sid][0] if self.own else t))
                    status="未选择" if available else "等待窗口恢复"
                    counters={}
                    if selected:
                        if not self.own:
                            v=s["scopes"][src]
                            counters=v.get("counts",v)
                            status="原服务监听中" if available else status
                        elif c:
                            counters=c.stats
                            status=c.status if available else status
                        if paused:
                            status="已暂停" if self.own else "发送已暂停"
                    connected=bool(available and selected and self.own and not paused and c and c.baseline
                                   and c.header_missing_at is None and not c.stop.is_set())
                    if self.own and selected and not connected:
                        healthy=False
                    pending,queued=c.pending_counts() if c else (0,0)
                    windows.append(dict(id=sid,title=t.title,kind=kind,available=available,media=self.media_state(c),
                        captureReady=connected,
                        redPackets=dict(c.red_packets.counts) if c and not c.read_only else {},
                        lastReceipt=(receipt_cache.get(sid)
                                     if self.own and selected else None),
                        selected=selected,readOnly=(sid in self.read_only or (not selected and kind=="group")),
                        indexedCards=self.rag_counts[sid] if selected else 0,
                        context=context_cache.get(sid) if self.own and selected else None,
                        editorOccupied=bool(c and c.editor_occupied and not c.writing),
                        savedGroupDraft=bool(c and src=="FOOTBALL-GROUP" and draft_cache.get(sid,False)),
                        groupConsent=(kind=="group"),canManageDraft=(src=="FOOTBALL-GROUP"),status=status,inbound=counters.get("inbound",counters.get("left_candidates",0)),
                        confirmed=counters.get("confirmed",counters.get("send_confirmed",0)),
                        unknown=counters.get("unknown",counters.get("uncertain",counters.get("send_uncertain_no_retry",0))),
                        frames=counters.get("frames",0 if self.own else None),
                        held=counters.get("held",0 if self.own else None),
                        rechecks=counters.get("rechecks",0 if self.own else None),
                        inputUnits=counters.get("input_units",0 if self.own else None),
                        previewFrames=counters.get("preview_frames",0 if self.own else None),
                        buttonActions=counters.get("button_actions",0 if self.own else None),
                        echoFrames=counters.get("echo_frames",0 if self.own else None),
                        backgroundConfirmed=counters.get("background",0 if self.own else None),
                        retrievals=counters.get("retrievals",0 if self.own else None),
                        withKnowledge=counters.get("with_knowledge",0 if self.own else None),
                        directorUses=counters.get("director_uses",0),writerUses=counters.get("writer_uses",0),
                        groupRequests=pending,nativeFields=counters.get("native_fields",0),queuedReplies=queued,
                        groupCooldown=(max(0,math.ceil(c.group_reply_after-self.runtime.clock()))
                                       if connected and kind=="group" and c.group_reply_after else 0),
                        groupCollected=(sum(j.deferred is not None for j in c.group_jobs)
                                        if connected and kind=="group" else 0),
                        retainedRequests=counters.get("retained_group_jobs",0),
                        hasWork=bool(c and c.last_work),turn=dict(c.turn) if c and c.turn else None,
                        modelDecisions=counters.get("model_decisions",0 if self.own else None),
                        scrollRecovered=counters.get("scroll_recovered",0 if self.own else None),
                        drafts=counters.get("drafts",counters.get("model_ready",0)),
                        ocrReused=counters.get("ocr_reused",0 if self.own else None),
                        mentions=counters.get("addressed",0),joinedMentions=counters.get("joined_mentions",0),
                        ambient=counters.get("ambient",0),alignmentResets=counters.get("alignment_reset",0),
                        nativeRecovered=counters.get("native_text_recovered",0),
                        nativeReanchored=counters.get("native_reanchored",0),
                        ocr=counters.get("ocr",counters.get("ocr_gate_full",0))))
                events=list(self.runtime.events)
            if not self.own and healthy:
                for src,name in (("MARIO","mario"),("FOOTBALL-GROUP","football-group")):
                    t=next((x for x in seen.values() if known(x)==src),None)
                    if t is None:
                        continue
                    receipt=read_json(self.live/("owned-draft-"+name+".json"))
                    phase=receipt.get("phase")
                    label={"confirmed":"原服务 · 本机回显已确认","uncertain":"原服务 · 回显不确定，禁止重发"}.get(phase)
                    if label and receipt.get("updated_at"):
                        events.append(dict(at=receipt["updated_at"],title=t.title,status=label))
                events.sort(key=lambda x:x["at"],reverse=True)
            link=getattr(self.brain,"link",None)
            usage=getattr(self,"usage",None)
            usage_day,usage_version,quotas=usage.state() if usage else (None,0,{})
            self._usage_windows=[{key:w[key] for key in ("id","title","kind","selected")} for w in windows]
            for w in windows:
                if w["id"] in quotas:
                    w["quota"]=quotas[w["id"]]
                turn=w.get("turn") or {}
                if (w["captureReady"] and turn.get("providerStatus")=="window_limit"
                        and w["status"]==turn.get("phase")
                        and w["status"] not in w.get("quota",{}).get("blocked",())):
                    w["status"]="监测中"
            return dict(engine="studio" if self.own else "legacy",healthy=healthy,paused=paused,
                        usageDay=usage_day,usageVersion=usage_version,
                        grokService=link.state() if link else None,
                        idleSwitch=self.switch,directedInput=True,model=self.model,imageModel=self.images.model,
                        imageService=self.images.state(),routing=self.routing(),
                        groupCooldown=self.runtime.group_cooldown,
                        autoOpenPackets=self.runtime.auto_open_packets,
                        codexFallback=getattr(self.brain,"codex_fallback",False),
                        codexInstalled=getattr(self,"codex_installed",False),
                        harness=dict(enabled=self.own,tools=list(TOOL_NAMES) if self.own else [],model=self.model),
                        windows=windows,events=events,skills=self.skills,indexed=sum(self.rag_counts.values()),
                        **settings)

    def apply(self,body):
        ids=body.get("selected")
        kinds=body.get("kinds",{})
        switch=body.get("idleSwitch",False)
        if (not isinstance(ids,list) or not all(isinstance(i,str) for i in ids)
                or len(set(ids))!=len(ids) or type(switch) is not bool or not isinstance(kinds,dict)):
            raise Problem("窗口选择无效")
        seen={t.id:t for t in self.discover()}
        new={}
        for sid in ids:
            t=seen.get(sid)
            if not t or not t.available or not capture.verify(t):
                if self.own and sid in self.bindings and known(self.bindings[sid][0]):
                    new[sid]=self.bindings[sid]
                    continue
                raise Problem("窗口已变化，请按当前列表选择")
            kind=t.kind if t.kind!="unknown" else kinds.get(sid)
            if kind not in ("dm","group"):
                raise Problem("请指定该窗口为私聊或群聊")
            new[sid]=(replace(t,kind=kind,selected=True),kind)
        if new:
            if not (self.root/"build"/"wgc-probe"/"StudioDynamic.exe").is_file():
                raise Problem("本机采集组件不可用")
            # Load native dependencies before requesting any handoff.
            from studio_send import primitives
            primitives()
            from relay_grok_api import configured, load_config
            if self.root == ROOT and not configured():
                raise Problem("请运行 configure.py 配置 Grok 密钥，重启工作台后再应用选择")
            load_config()
            if not self.own:
                qualify([t for t,_ in new.values()],self.runtime.ocr())
        allow_groups=body.get("allowGroupReplies",[])
        if not isinstance(allow_groups,list) or not all(isinstance(x,str) for x in allow_groups):
            raise Problem("群回复设置无效")
        read_only={sid for sid,(_,kind) in new.items() if kind=="group" and sid not in allow_groups}
        self.legacy.acquire()
        self.own=True
        self.bind_knowledge(new)
        self.bindings=new
        self.read_only=read_only
        self.switch=False
        self.paused=False
        self._state_metadata_cache=None
        self._state_metadata_at=0.0
        self.runtime.select(new,False,read_only=self.read_only)
        self.save_selection()

    def post(self,action,b):
        if action=="limits":
            try:
                values=self.usage.set_limits(b.get("scope"),b.get("limits"),self.usage_windows())
            except ValueError as exc:
                raise Problem(str(exc)) from None
            except OSError:
                raise Problem("未能保存本机限额，原设置仍有效") from None
            return dict(ok=True,limits=values)
        if action=="image-check":
            self.images.check_async()
            return dict(ok=True,imageService=self.images.state())
        if action=="reference-folder":
            sid=b.get("scope")
            enabled=b.get("enabled")
            if not isinstance(sid,str) or type(enabled) is not bool:
                raise Problem("请选择当前会话")
            with self.runtime.lock:
                channel=self.runtime.channels.get(sid)
                if not self.own or self.paused or not channel or channel.read_only or channel.stop.is_set():
                    raise Problem("该会话未开启回复")
            path=choose_reference_folder() if enabled else None
            with self.runtime.lock:
                if (self.runtime.channels.get(sid) is not channel or channel.stop.is_set() or
                        channel.read_only or not capture.verify(channel.target)):
                    raise Problem("当前窗口已变化")
                if path:
                    from studio_reference_files import _safe_directory
                    path=_safe_directory(path)
                    if (not path or path.parent==path or
                            any(c is not channel and c.media_folder==path for c in self.runtime.channels.values())):
                        raise Problem("请为这个会话单独选择一个原图目录")
                    channel.media_folder=path
                    channel.weixin_folder=None
                elif not enabled:
                    channel.media_folder=None
                    channel.weixin_folder=None
                return dict(ok=True,bound=bool(channel.media_folder or channel.weixin_folder))
        if action=="preview":
            with usage_turn(self.usage):
                reply=self.brain.reply("studio-preview","dm","开源项目跑不起来，怎么排查？",[])
            reply=getattr(reply,"reply",reply)
            if not reply:
                raise Problem("模型暂时没有返回预览")
            return dict(reply=reply)
        with self.mutex:
            self._state_metadata_cache=None
            if action=="apply":
                self.apply(b)
                return dict(ok=True,ragCatalog=self.rag_directory)
            elif action=="pause":
                if type(b.get("paused")) is not bool:
                    raise Problem("暂停参数无效")
                if self.own:
                    if self.paused and not b["paused"]:
                        self.renew_pair()
                    self.paused=b["paused"]
                    self.runtime.select({} if self.paused else self.bindings,self.switch,read_only=self.read_only)
                    self.save_selection()
                elif self.legacy.healthy(self.legacy.status()):
                    self.legacy.pause(b["paused"])
                else:
                    raise Problem("没有运行中的监听服务")
            elif action=="codex-fallback":
                enabled=b.get("enabled")
                if type(enabled) is not bool:
                    raise Problem("请选择是否启用 Codex CLI 备用")
                self.codex_installed=bool(studio_codex.executable())
                if enabled and not self.codex_installed:
                    raise Problem("未找到 Codex CLI，请先安装并登录")
                self.brain.set_codex_fallback(enabled)
                return dict(ok=True,codexFallback=self.brain.codex_fallback)
            elif action=="auto-open-packets":
                enabled=b.get("enabled")
                if type(enabled) is not bool:
                    raise Problem("请选择是否自动拆红包")
                self.brain.set_auto_open_packets(enabled)
                self.runtime.set_auto_open_packets(enabled)
                return dict(ok=True,autoOpenPackets=self.runtime.auto_open_packets)
            elif action=="group-cooldown":
                enabled=b.get("enabled")
                if type(enabled) is not bool:
                    raise Problem("请选择群聊回复模式")
                self.brain.set_group_cooldown(enabled)
                self.runtime.set_group_cooldown(enabled)
                return dict(ok=True,groupCooldown=self.runtime.group_cooldown)
            elif action=="router":
                if b.get("mode") not in ("auto","main"):
                    raise Problem("请选择自动路由或仅用主模型")
                self.brain.set_route(b["mode"])
                return dict(ok=True,routing=self.routing())
            elif action=="persona":
                if type(b.get("adaptive")) is not bool or not isinstance(b.get("persona"),str):
                    raise Problem("请填写身份设定")
                self.brain.configure(b["persona"],b["adaptive"])
            elif action=="knowledge":
                scope=b.get("scope","*")
                if scope!="*" and scope not in {t.id for t in self.discover()}:
                    raise Problem("请重新选择知识范围")
                self.brain.add(b["text"],scope)
            elif action=="delete":
                if not self.brain.delete(b["id"]):
                    raise Problem("条目已不存在")
            elif action in ("park-group-draft","restore-group-draft"):
                sid=b.get("scope")
                with self.runtime.lock:
                    c=self.runtime.channels.get(sid)
                    if (not self.own or self.paused or sid not in self.bindings or not c
                            or c.kind!="group" or c.read_only or not c.baseline or c.stop.is_set()
                            or c.header_missing_at is not None or c.writing
                            or (c.continuation and not c.waiting_editor)):
                        raise Problem("请等待已授权的群聊窗口空闲")
                    restore=action=="restore-group-draft"
                    try:
                        count=studio_drafts.change(self.live,c.target,restore=restore)
                    except ValueError as error:
                        raise Problem(str(error)) from None
                    except Exception:
                        raise Problem("未能验证本机暂存稿，未发送") from None
                    c.editor_occupied=restore
                    self.runtime.status(c,"已恢复群草稿，未发送" if restore else "群草稿已在本机暂存")
                    return dict(ok=True,characters=count)
            elif action=="delete-context":
                sid=b.get("scope")
                if not self.own or sid not in self.bindings:
                    raise Problem("请选择已授权的窗口")
                if not self.brain.context.delete(sid,b.get("id")):
                    raise Problem("该窗口没有这条记录")
            elif action=="forget":
                self.brain.forget(b["scope"])
                with self.runtime.lock:
                    channel=self.runtime.channels.get(b["scope"])
                    if channel:
                        channel.projects.clear()
                        channel.conversations.clear()
                        channel.files.clear()
                        channel.reference=channel.image_request=None
                        channel.group_references.clear()
                        channel.native_media.clear()
                        channel.waiting_references.clear()
                        channel.last_work=""
                references=getattr(self.runtime.receipts,"references",None)
                if references and b["scope"]!="*":
                    references.prune(scope=b["scope"],retention_seconds=0)
            else:
                raise Problem("未知操作")
        return {"ok":True}

    def close(self):
        self.runtime.close()
        self.brain.close()
        self.legacy.close()


class API(BaseHTTPRequestHandler):
    def log_message(self,*args):
        pass

    def respond(self,value,code=200,mime="application/json"):
        data=value if isinstance(value,bytes) else json.dumps(value,ensure_ascii=False).encode()
        self.send_response(code)
        self.send_header("Content-Type",mime+"; charset=utf-8")
        self.send_header("Content-Length",str(len(data)))
        self.send_header("Cache-Control","no-store")
        self.send_header("Referrer-Policy","no-referrer")
        self.send_header("Content-Security-Policy","default-src 'self'; style-src 'self' 'unsafe-inline'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'")
        self.end_headers()
        self.wfile.write(data)

    def handle_api(self):
        url=urlsplit(self.path)
        root=self.server.prefix
        if self.headers.get("Host")!=self.server.host or not url.path.startswith(root):
            return self.respond({},404)
        path=url.path[len(root):]
        app=self.server.app
        if self.command=="GET":
            if path=="api/usage":
                day=parse_qs(url.query).get("date",[None])[0]
                return self.respond(app.usage.report(day,app.usage_windows()))
            if path=="api/state":
                state=app.state()
                self.respond(state)
                self.server.last_state=(time.time(),state["engine"],len(state["windows"]),
                                        sum(int(w["selected"]) for w in state["windows"]),state["healthy"])
                return
            if path=="api/spool":
                query=parse_qs(url.query)
                sid=query.get("scope",[""])[0]
                with app.mutex:
                    ledger=app.runtime.receipts
                    if not app.own or not ledger or sid not in app.bindings or sid in app.read_only:
                        return self.respond({},404)
                    if not ledger.spool:
                        raise Problem("本地文件暂存区不可用")
                    ticket=query.get("ticket",[""])[0]
                    if ticket:
                        file=ledger.spool.get(sid,ticket)
                        if not file:
                            return self.respond({},404)
                        data=file.read_bytes()
                    else:
                        rows=ledger.spool.items(sid)
                        data={"items":[{key:row[key] for key in ("ticket","filename","bytes","at","phase")}
                                       for row in rows]}
                return self.respond(data,mime="application/octet-stream" if ticket else "application/json")
            if path=="api/work":
                sid=parse_qs(url.query).get("scope",[""])[0]
                with app.runtime.lock:
                    channel=app.runtime.channels.get(sid)
                    if not app.own or app.paused or not channel or channel.read_only:
                        return self.respond({},404)
                    return self.respond(dict(text=channel.last_work))
            if path=="api/context":
                query=parse_qs(url.query)
                sid=query.get("scope",[""])[0]
                with app.mutex:
                    if not app.own or sid not in app.bindings:
                        raise Problem("请选择已授权的窗口")
                    cursor=query.get("before",[""])[0]
                    if cursor and (not cursor.isdecimal() or len(cursor)>18 or not int(cursor)):
                        raise Problem("无效的聊天记录位置")
                    items=app.brain.context.search(sid,query.get("q",[""])[0],limit=41,
                                                   before=int(cursor) if cursor else None)
                return self.respond(dict(items=items[:40],hasMore=len(items)>40))
            if path=="api/repositories":
                from studio_repo_index import catalog
                return self.respond(catalog())
            if path=="api/library":
                query=parse_qs(url.query)
                return self.respond(dict(items=app.brain.library(query.get("q",[""])[0],query.get("scope",["*"])[0] or "*")))
            assets={"":("index.html","text/html"),"index.html":("index.html","text/html"),
                    "app.js":("app.js","application/javascript"),"style.css":("style.css","text/css")}
            if path in assets:
                name,mime=assets[path]
                if name=="index.html":
                    page=(UI/name).read_text(encoding="utf-8")
                    catalog=getattr(app,"rag_directory",None) or studio_catalog.catalog()
                    return self.respond(studio_catalog.render_html(page,catalog).encode("utf-8"),mime=mime)
                return self.respond((UI/name).read_bytes(),mime=mime)
        if self.command=="POST" and path.startswith("api/"):
            if path in ("api/reference","api/send-image","api/portrait"):
                from studio_media import MAX_IMAGE
                if (self.headers.get("Origin")!="http://"+self.server.host or
                        self.headers.get_content_type()!="application/octet-stream"):
                    return self.respond({"error":"仅限本机工作台"},403)
                size=int(self.headers.get("Content-Length",0))
                if not 0<size<=MAX_IMAGE:
                    raise Problem("请选择不超过 12 MB 的原图")
                if path=="api/portrait":
                    data=self.rfile.read(size)
                    try:
                        if len(data)!=size:
                            raise ValueError()
                        portrait=app.brain.bind_portrait(data)
                    except ValueError:
                        raise Problem("请选择完整的静态 PNG、JPEG 或 WebP 角色板") from None
                    return self.respond({"ok":True,"portrait":portrait})
                query=parse_qs(url.query)
                sid,=query["scope"]
                if not app.own or app.paused or sid not in app.bindings:
                    raise Problem("当前窗口未在监听")
                if path=="api/send-image":
                    from studio_image_outbox import local_picture
                    token,=query.get("ticket",[""])
                    try:
                        ticket=uuid.UUID(token)
                        if ticket.version!=4 or str(ticket)!=token:
                            raise ValueError()
                    except ValueError:
                        raise Problem("发送票据无效")
                    with app.runtime.lock:
                        channel=app.runtime.channels.get(sid)
                        if not channel or not channel.can_send_image():
                            raise Problem("当前窗口未就绪")
                        seq=channel.seq
                    data=self.rfile.read(size)
                    try:
                        if len(data)!=size:
                            raise ValueError()
                        picture=local_picture(data)
                    except Exception:
                        raise Problem("请选择有效的静态 PNG、JPEG 或 WebP 图片") from None
                    with app.runtime.lock:
                        if (app.runtime.channels.get(sid) is not channel or channel.seq!=seq or
                                not app.runtime.send_local_image(sid,"local-image-"+ticket.hex,picture)):
                            raise Problem("会话已变化或本次图片已有票据，未重复提交")
                    return self.respond({"ok":True,"queued":True})
                event,=query["event"]
                data=self.rfile.read(size)
                if (len(data)!=size or
                        not app.runtime.attach_original(sid,event,data)):
                    raise Problem("原图与当前图片不匹配，或该条引用已失效")
                return self.respond({"ok":True})
            if (self.headers.get("Origin")!="http://"+self.server.host or
                    self.headers.get_content_type()!="application/json"):
                return self.respond({"error":"仅限本机工作台"},403)
            size=int(self.headers.get("Content-Length",0))
            if not 0<size<=100000:
                raise Problem("内容长度无效")
            b=json.loads(self.rfile.read(size))
            if not isinstance(b,dict):
                raise Problem("格式错误")
            return self.respond(app.post(path[4:],b))
        self.respond({},404)

    def do_GET(self):
        try:
            self.handle_api()
        except Problem as e:
            self.respond({"error":str(e)},409)
        except (ValueError,TypeError,KeyError):
            self.respond({"error":"请检查内容与选择范围"},400)
        except (ConnectionResetError,BrokenPipeError):
            pass
        except Exception:
            self.respond({"error":"本机服务暂不可用，请检查窗口或模型配置"},500)
    do_POST=do_GET


def server(app):
    http=ThreadingHTTPServer(("127.0.0.1",0),API)
    http.app=app
    http.last_state=None
    http.host="127.0.0.1:"+str(http.server_port)
    http.prefix="/"+secrets.token_urlsafe(24)+"/"
    return http


def show(http):
    p=subprocess.Popen([str(SHELL)],cwd=ROOT,stdin=subprocess.PIPE,stdout=subprocess.DEVNULL,
                       stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
    p.stdin.write(f"http://{http.host}{http.prefix}\n{os.getpid()}\n".encode("ascii"))
    p.stdin.close()
    return p


def serve(app):
    wake=LIVE/"studio.show"
    http=server(app)
    http.timeout=.3
    wake.unlink(missing_ok=True)
    shell=show(http)
    health=LIVE/"studio-health.json"
    last_write=0
    try:
        while True:
            http.handle_request()
            if time.monotonic()-last_write>3:
                at,engine,count,selected,healthy=http.last_state or (0,"legacy",0,0,False)
                with app.mutex,app.runtime.lock:
                    channels=[dict(scope=c.target.id,kind=c.kind,read_only=c.read_only,
                                           baseline=c.baseline and c.header_missing_at is None and not c.stop.is_set() and capture.verify(c.target),
                                           state=c.status,writing=c.writing,queued=bool(c.ready),reasoning=c.reasoning(),
                                           group_requests=c.pending_counts()[0],
                                           image_queue=app.media_state(c)["waitingImages"],
                                           image_status=c.last_image.get("imagePhase",""),
                                           image_failure=dict(c.last_image_failure),
                                           red_packets=dict(c.red_packets.counts),
                                           packet_ready=c.red_packets.ready,packet_busy=c.red_packets.active,
                                           packet_errors=c.stats.get("packet_errors",0),
                                           turn=dict(c.turn),
                                           weixin_folder=bool(c.weixin_folder),
                                           read_file=bool(c.weixin_folder and not c.read_only and c.files),
                                           stats=dict(c.stats))
                                      for c in app.runtime.channels.values()]
                    if app.own:
                        engine="studio"
                        selected=len(app.bindings)
                        healthy=bool(selected and not app.paused and len(channels)==selected and
                                     all(c["baseline"] for c in channels))
                    info=dict(pid=os.getpid(),shell=shell.pid if shell.poll() is None else None,
                              ui_at=at,updated_at=time.time(),engine=engine,windows=count,selected=selected,
                              healthy=healthy,model=app.model,routing=app.routing(),imageService=app.images.state(),
                              groupCooldown=app.runtime.group_cooldown,
                              autoOpenPackets=app.runtime.auto_open_packets,
                              codexFallback=app.brain.codex_fallback,codexInstalled=app.codex_installed,
                              grokService=app.brain.link.state() if app.brain.link else None,
                              paused=app.paused,channels=channels)
                try:
                    tmp=health.with_suffix(".tmp")
                    tmp.write_text(json.dumps(info),encoding="utf8")
                    tmp.replace(health)
                except OSError:
                    pass
                last_write=time.monotonic()
            if wake.exists():
                wake.unlink(missing_ok=True)
                if shell.poll() is not None:
                    shell=show(http)
                else:
                    import win32gui,win32process
                    def reveal(h,_):
                        if win32process.GetWindowThreadProcessId(h)[1]==shell.pid and win32gui.IsWindowVisible(h):
                            win32gui.ShowWindow(h,4)
                            win32gui.FlashWindow(h,True)
                    win32gui.EnumWindows(reveal,None)
            if shell.poll() is not None and not (app.own and app.bindings):
                break
    finally:
        http.server_close()
        app.close()


def main():
    LIVE.mkdir(exist_ok=True)
    wake=LIVE/"studio.show"
    with (LIVE/"studio.lock").open("a+b") as lock:
        lock.seek(0)
        try:
            msvcrt.locking(lock.fileno(),msvcrt.LK_NBLCK,1)
        except OSError:
            wake.touch()
            return
        app=Studio()
        app.restore_selection()
        if sys.argv[1:]==["--resume"] and app.own and app.paused:
            app.post("pause",{"paused":False})
        serve(app)


if __name__=="__main__":
    main()
