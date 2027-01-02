"""Independent window lifetimes, parallel OCR/reasoning and a single durable click boundary."""
from __future__ import annotations
from studio_profile import WEIXIN_FILES
from collections import Counter, deque
from concurrent.futures import ThreadPoolExecutor
from contextlib import closing
from dataclasses import dataclass, field
from pathlib import Path
import sqlite3
import secrets
import threading
import time
import uuid

import win32gui
import studio_capture as capture
import studio_draft_journal as journal
import studio_send as send
import studio_media as media
import studio_packets as packets
from studio_visual_inbox import VisualInbox
from studio_read_file import FileInbox, read_documents, quoted_manuscript, evidence as file_evidence
from studio_window_writer import WindowWriter, window_ready
from studio_openlux import ImageFailure, failure_message
from studio_harness import GroupCommand
from studio_spool import Spool
from studio_reference_index import ReferenceIndex
from studio_usage import UsageLimit, usage_turn
from studio_brain import reply_body


GROUP_REPLY_INTERVAL = 10.0


def in_foreground(target):
    return win32gui.GetForegroundWindow() == target.hwnd


class Receipts:
    def __init__(self,path):
        self.path=path
        with closing(sqlite3.connect(path)) as db, db:
            db.execute("""CREATE TABLE IF NOT EXISTS studio_receipts(
                ticket TEXT PRIMARY KEY, scope TEXT NOT NULL, phase TEXT NOT NULL, at REAL NOT NULL)""")
            db.execute("""CREATE TABLE IF NOT EXISTS studio_image_failures(
                scope TEXT PRIMARY KEY, notice TEXT NOT NULL, at REAL NOT NULL, stage TEXT NOT NULL,
                code TEXT NOT NULL, http INTEGER NOT NULL, action TEXT NOT NULL, attempts INTEGER NOT NULL)""")
            journal.ensure(db)
            db.execute("UPDATE studio_receipts SET phase='UNKNOWN' WHERE phase='ARMED'")
            db.execute("UPDATE studio_receipts SET phase='CANCELLED' WHERE phase='QUEUED'")
        try:
            self.spool=Spool(Path(path).parent/"studio-spool")
            self.spool.reconcile(Path(path))
            self.spool.prune()
        except (OSError,sqlite3.Error):
            self.spool=None
        self.references=None
        if self.spool:
            try:
                self.references=ReferenceIndex(self.spool)
                self.references.prune()
            except (OSError,sqlite3.Error):
                self.references=None

    def stage_file(self,scope,ticket,data,turn,filename="Mario.png"):
        """Persist the payload before it can wait for a free editor."""
        try:
            if self.spool is None:
                raise OSError("no spool")
            path=self.spool.stage(scope,ticket,data,filename=filename)
        except (OSError,ValueError,sqlite3.Error):
            turn["cacheStatus"]="本地暂存不可用，原稿保留在队列"
            return None
        turn["cacheStatus"]="本地已暂存"
        return path

    def cache_phase(self,scope,ticket,phase):
        if self.spool is not None:
            try:
                return self.spool.finish(scope,ticket,phase)
            except (OSError,ValueError,sqlite3.Error):
                # Reconcile the index from the authoritative receipt at startup.
                return False

    def reserve(self,scope,ticket=None,*,image_failure=None):
        ticket=ticket or uuid.uuid4().hex
        with closing(sqlite3.connect(self.path)) as db, db:
            db.execute("INSERT INTO studio_receipts VALUES (?,?,?,?)",(ticket,scope,"QUEUED",time.time()))
            if image_failure:
                db.execute("""INSERT OR REPLACE INTO studio_image_failures
                    VALUES (:scope,:notice,:at,:stage,:code,:http,:action,:attempts)""",
                    dict(image_failure,scope=scope,notice=ticket))
        return ticket

    def last_image_failure(self,scope):
        """Restore only evidence. A restart never requeues a notice."""
        with closing(sqlite3.connect(self.path)) as db:
            row=db.execute("""SELECT f.at,f.stage,f.code,f.http,f.action,f.attempts,r.phase
                FROM studio_image_failures f JOIN studio_receipts r ON r.ticket=f.notice AND r.scope=f.scope
                WHERE f.scope=?""",(scope,)).fetchone()
        if not row:
            return {}
        at,stage,code,http,action,attempts,phase=row
        feedback={"CONFIRMED":"confirmed","CONFIRMED_LATE":"confirmed","UNKNOWN":"unknown",
                  "ARMED":"pending","QUEUED":"pending"}.get(phase,"held")
        return dict(at=at,stage=stage,code=code,http=http,action=action,attempts=attempts,clicks=0,feedback=feedback)

    def resume_untouched(self,ticket,scope,*,staged_picture=False,delivery=""):
        prefix={"image":"generated-image-","markdown":"markdown-"}.get(delivery,"")
        with closing(sqlite3.connect(self.path)) as db, db:
            return db.execute("""UPDATE studio_receipts SET ticket=?,phase='QUEUED',at=? WHERE ticket=? AND scope=?
                              AND (phase='HELD' OR (? AND phase='CANCELLED' AND ticket LIKE 'local-image-%'))""",
                              (prefix+ticket,time.time(),ticket,scope,staged_picture)).rowcount==1

    def latest_held_reply(self,scope,after):
        with closing(sqlite3.connect(self.path)) as db:
            row=db.execute("SELECT ticket,phase,at FROM studio_receipts WHERE scope=? ORDER BY at DESC,rowid DESC LIMIT 1",
                           (scope,)).fetchone()
        if row and row[1]=="HELD" and row[2]>=after and len(row[0])==32:
            return row[0]

    def advance(self,ticket,old,new):
        if (old,new) not in {("QUEUED","ARMED"),("QUEUED","HELD"),("QUEUED","CANCELLED"),
                             ("ARMED","CONFIRMED"),("ARMED","UNKNOWN")}:
            return False
        with closing(sqlite3.connect(self.path)) as db, db:
            changed=db.execute("UPDATE studio_receipts SET phase=?,at=? WHERE ticket=? AND phase=?",
                               (new,time.time(),ticket,old)).rowcount == 1
            if changed and new=="ARMED":
                journal.drop_armed(db,ticket)
            attachment=changed and new!="ARMED" and ticket.startswith(("local-image-","generated-image-","markdown-"))
            if attachment:
                scope=db.execute("SELECT scope FROM studio_receipts WHERE ticket=?",(ticket,)).fetchone()[0]
                if new in ("CONFIRMED","UNKNOWN") and not ticket.startswith("markdown-"):
                    db.execute("DELETE FROM studio_image_failures WHERE scope=?",(scope,))
        if attachment:
            self.cache_phase(scope,ticket,new)
        return changed

    def recent_image_phases(self,scope,limit):
        with closing(sqlite3.connect(self.path)) as db:
            return [row[0] for row in db.execute("""SELECT phase FROM studio_receipts
                WHERE scope=? AND (ticket LIKE 'local-image-%' OR ticket LIKE 'generated-image-%')
                AND phase IN ('CONFIRMED','UNKNOWN','CONFIRMED_LATE')
                ORDER BY at DESC,rowid DESC LIMIT ?""",(scope,limit))]

    def latest(self,scope,*,image_only=False):
        with closing(sqlite3.connect(self.path)) as db:
            row=db.execute("""SELECT phase,at,ticket LIKE 'local-image-%' OR ticket LIKE 'generated-image-%',
                                     ticket LIKE 'markdown-%'
                              FROM studio_receipts WHERE scope=?
                              AND phase IN ('CONFIRMED','UNKNOWN','CONFIRMED_LATE')
                              AND (NOT ? OR ticket LIKE 'local-image-%' OR ticket LIKE 'generated-image-%')
                              ORDER BY at DESC,rowid DESC LIMIT 1""",(scope,image_only)).fetchone()
        if row:
            phase,at,image,markdown=row
            late=phase=="CONFIRMED_LATE"
            return dict(phase="CONFIRMED" if late else phase,at=at,late=late,image=bool(image),markdown=bool(markdown))


def manuscript(text,turn):
    """Keep conversation inline and deliver finished scripts as complete UTF-8 files."""
    return isinstance(text,str) and (turn.get("isWork") or len(text)>500 or text.count("\n")>=10)


def save_manuscript(text):
    folder=Path(__file__).resolve().parent/"studio_artwork"/"交付"
    folder.mkdir(parents=True,exist_ok=True)
    while True:
        path=folder/("Mario-"+str(secrets.randbelow(900000)+100000)+".md")
        try:
            with path.open("xb") as fp:
                fp.write(text.encode("utf-8"))
            return path
        except FileExistsError:
            continue


@dataclass
class WaitingPhoto:
    request: tuple = field(repr=False)
    remind_at: float
    expires: float
    reply: str = field(default="",repr=False)
    reminded: bool = False
    reference: media.Reference | None = field(default=None,repr=False)
    context_before: int | None = None


@dataclass(eq=False)
class ImageRequest:
    speaker: str
    text: str = field(repr=False)
    turn: dict = field(repr=False)
    started: float
    reference: str = ""

    @property
    def status(self):
        error=self.turn.get("imageError")
        if error:
            message=failure_message(error,self.turn.get("imageAction"))
            if message:
                return message
        return self.turn.get("imagePhase","正在处理")


@dataclass(eq=False)
class GroupJob:
    """A request owned by one selected channel for its entire lifetime."""
    request: tuple = field(repr=False)
    turn: dict
    result: tuple | None = field(default=None,repr=False)
    ticket: str | None = None
    request_native_id: str | None = field(default=None,repr=False)
    combined_input: bool = False
    waiting_source_seq: int | None = None
    waiting_native: bool = False
    held_reply: str | None = field(default=None,repr=False)
    reminder: WaitingPhoto | None = field(default=None,repr=False)
    staged_image: bool = False
    retry_at: float = 0
    reconnect: tuple | None = field(default=None,repr=False)
    route_seq: int | None = None
    bare_reference: object = field(default=None,repr=False)
    visual_reference: object = field(default=None,repr=False)
    pending_caption: tuple | None = field(default=None,repr=False)
    files: tuple = field(default=(),repr=False)
    mention_until: float | None = None
    received_at: float = field(default_factory=time.time)
    context_before: int | None = None
    history: tuple = field(default=(),repr=False)
    prior_reference: media.Reference | None = field(default=None,repr=False)
    order: GroupCommand | None = field(default=None,repr=False)
    owner: object = field(default=None,repr=False)
    owner_turn: dict | None = field(default=None,repr=False)
    frame_at: float | None = field(default=None,repr=False)
    recognized_at: float = field(default_factory=time.perf_counter,repr=False)
    ready_at: float | None = field(default=None,repr=False)
    usage_started: bool = field(default=False,repr=False)
    mentioned: bool = False
    chat_at: float | None = None
    deferred: object = field(default=None,repr=False)
    group_batch: tuple = field(default=(),repr=False)
    feedback: dict | None = field(default=None,repr=False)

    def timing(self,**measurements):
        self.turn["latency"]={**self.turn.get("latency",{}),**measurements}

    def finish_timing(self,now):
        if self.frame_at is not None:
            self.timing(totalMs=round((now-self.frame_at)*1000))

    @property
    def proactive(self):
        return self.feedback is not None or (self.order is not None and self.order.mode!="reply")

    @property
    def picture(self):
        return bool(self.turn.get("imageAction") or self.turn.get("delivery")=="image" or
                    (self.result and isinstance(self.result[0],media.ImageDraft)))

    @property
    def speaker(self):
        return self.request[3] if len(self.request)>3 else None

    @property
    def conversation(self):
        return not (self.feedback is not None or self.order or self.mentioned or self.ticket or self.reminder or self.files
                    or self.picture or self.turn.get("isWork") or self.turn.get("writingTask")
                    or self.turn.get("delivery")=="markdown")


@dataclass
class Channel:
    target: object
    kind: str
    stop: threading.Event = field(default_factory=threading.Event)
    status: str = "建立基线"
    rows: tuple | None = None
    native_ids: dict = field(default_factory=dict,repr=False)
    native_text_cursor: tuple | None = field(default=None,repr=False)
    native_media: dict = field(default_factory=dict,repr=False)
    native_pairs: tuple = field(default=(),repr=False)
    quoted_photos: dict = field(default_factory=dict,repr=False)
    seen_text_ids: deque = field(default_factory=lambda:deque(maxlen=128),repr=False)
    image_runs: deque = field(default_factory=lambda:deque(maxlen=32),repr=False)
    seq: int = 0
    scanning: bool = False
    latest: object = None
    baseline: bool = False
    ready: object = None
    draft_memory: str | None = field(default=None,repr=False)
    last_work: str = field(default="",repr=False)
    projects: dict = field(default_factory=dict,repr=False)
    conversations: dict = field(default_factory=dict,repr=False)
    last_group_text: tuple | None = field(default=None,repr=False)
    group_reply_after: float = 0
    group_answered_through: float = 0
    group_jobs: dict = field(default_factory=dict,repr=False)
    staged_job: GroupJob | None = field(default=None,repr=False)
    writing_job: GroupJob | None = field(default=None,repr=False)
    editor_occupied: bool = False
    waiting_editor: bool = False
    resume_own: bool = False
    check_draft_at: float | None = 0
    context_saved: bool = False
    observed_right: list = field(default_factory=list,repr=False)
    expected_echo: tuple | None = field(default=None,repr=False)
    expected_file: tuple | None = field(default=None,repr=False)
    armed_text: str | None = field(default=None,repr=False)
    echo_candidates: dict = field(default_factory=dict,repr=False)
    cache_key: str = field(default_factory=lambda:str(uuid.uuid4()),repr=False)
    turn: dict = field(default_factory=dict)
    writing_text: bool = False
    continuation: tuple | None = None
    writing: bool = False
    writing_image: bool = False
    read_only: bool = False
    stats: Counter = field(default_factory=Counter)
    generation: str | None = None
    frame_source: object = field(default=None,repr=False)
    frame_at: float | None = field(default=None,repr=False)
    last_seq: int = 0
    last_digest: str | None = None
    reread_source: bool = False
    seen: deque = field(default_factory=lambda:deque(maxlen=96))
    inbox: object = field(init=False,repr=False)
    reference: object = field(default=None,repr=False)
    group_references: dict = field(default_factory=dict,repr=False)
    image_request: tuple | None = field(default=None,repr=False)
    waiting_references: dict = field(default_factory=dict,repr=False)
    media_folder: Path | None = field(default=None,repr=False)
    weixin_folder: object = field(default=None,repr=False)
    files: FileInbox = field(default_factory=FileInbox,repr=False)
    pending_addresses: dict = field(default_factory=dict,repr=False)
    last_mention: tuple | None = field(default=None,repr=False)
    opened_at: float = field(default_factory=time.time)
    header_missing_at: float | None = None
    model_seq: int | None = None
    last_image: dict = field(default_factory=dict)
    last_image_failure: dict = field(default_factory=dict)
    red_packets: packets.Watch = field(default_factory=packets.Watch, repr=False)

    def __post_init__(self):
        self.inbox=VisualInbox(self.kind)

    def clear_media(self):
        self.files.clear()
        if not self.scanning:
            self.inbox.clear()
        self.inbox=VisualInbox(self.kind)
        self.reference=self.image_request=None
        self.native_media.clear()
        self.native_text_cursor=None
        self.native_pairs=()
        self.quoted_photos.clear()
        self.seen_text_ids.clear()
        self.echo_candidates.clear()
        self.expected_file=None
        self.group_references.clear()
        self.waiting_references.clear()
        self.pending_addresses.clear()

    def remember_reference(self,ref):
        self.reference=ref
        if ref.native_id:
            self.native_media[ref.native_id]=ref
        if self.kind=="group" and ref.speaker:
            self.group_references[ref.speaker]=ref

    def previous_image(self,speaker,now):
        if speaker:
            for run in reversed(self.image_runs):
                if run.speaker==speaker and now-run.started<=900:
                    if run.turn.get("imageError") not in ("CANCELLED","WINDOW_LIMIT"):
                        return run
                    break

    def owns_reference(self,ref):
        return (self.reference is ref or (ref.speaker and self.group_references.get(ref.speaker) is ref)
                or (ref.native_id and self.native_media.get(ref.native_id) is ref))

    def can_send_image(self):
        return bool(not self.stop.is_set() and self.baseline and self.header_missing_at is None
                    and not self.read_only and not self.ready and not self.writing
                    and self.model_seq!=self.seq and not self.group_jobs and self.rows and len(self.rows)>=2)

    def reasoning(self):
        return self.model_seq==self.seq or any(job.result is None and not job.deferred for job in self.group_jobs.values())

    def pending_counts(self):
        # The sender takes the active job out of group_jobs before its first attempt.
        extra=int(bool(self.ready) and self.staged_job not in self.group_jobs)
        return len(self.group_jobs)+extra,sum(j.result is not None for j in self.group_jobs)+extra


class Runtime:
    def __init__(self,brain,db_path,*,transport=WindowWriter,clock=time.monotonic):
        self.brain=brain
        self.usage=None
        self.live=Path(brain.db_path).parent if hasattr(brain,"db_path") else None
        self.receipts=Receipts(db_path) if db_path is not None else None
        self.transport=transport
        self.clock=clock
        self.lock=threading.RLock()
        self.native_io=threading.Lock()
        self.channels={}
        self.events=deque(maxlen=48)
        self.readers=threading.local()
        self.ocr_pool=ThreadPoolExecutor(3,thread_name_prefix="studio-ocr")
        self.models=ThreadPoolExecutor(4,thread_name_prefix="studio-model")
        self.private_model=ThreadPoolExecutor(1,thread_name_prefix="studio-dm")
        self.private_task=None
        self.images=ThreadPoolExecutor(2,thread_name_prefix="studio-image")
        self.closed=threading.Event()
        self.send_event=threading.Event()
        self.group_cooldown=getattr(brain,"group_cooldown",False) is True
        self.auto_open_packets=getattr(brain,"auto_open_packets",False) is True
        self.sender=None
        self.original_watcher=None

    def ocr(self):
        if not hasattr(self.readers,"engine"):
            from rapidocr_onnxruntime import RapidOCR
            self.readers.engine=RapidOCR(intra_op_num_threads=2,inter_op_num_threads=1,
                                        det_limit_type="max",det_limit_side_len=4000)
        return self.readers.engine

    def status(self,c,message,event=True):
        with self.lock:
            if c.stop.is_set():
                return
            if event and message != c.status:
                self.events.appendleft(dict(title=c.target.title,status=message,at=time.time()))
            c.status=message
            if c.turn and (c.model_seq==c.seq or c.ready or c.writing):
                c.turn["phase"]=message

    def discard(self,c):
        if c.continuation and c.staged_job and c.staged_job.feedback is not None:
            c.staged_job.feedback["feedback"]="held"
        if c.resume_own:
            c.check_draft_at=0
            c.resume_own=False
        c.waiting_editor=False
        if c.continuation:
            self.transfer_status(c.staged_job,"群聊待发已撤销，未点击")
        c.ready=None
        c.draft_memory=None
        c.staged_job=None
        if c.continuation:
            ticket=c.continuation[0]
            c.continuation=None
            if self.receipts:
                self.receipts.advance(ticket,"QUEUED","CANCELLED")

    def select(self,bindings,switch=False,*,read_only=()):
        with self.lock:
            for sid,c in list(self.channels.items()):
                if sid not in bindings or bindings[sid]!=(c.target,c.kind) or c.read_only!=(sid in read_only):
                    c.stop.set()
                    from studio_fields import close
                    close(c.target)
                    if c.latest is not None:
                        c.latest.clear()
                        c.latest=None
                    self.discard(c)
                    c.clear_media()
                    c.image_runs.clear()
                    c.media_folder=None
                    c.weixin_folder=None
                    c.rows=None
                    c.last_work=""
                    c.projects.clear()
                    c.conversations.clear()
                    for job in c.group_jobs:
                        if job.ticket and self.receipts:
                            self.receipts.advance(job.ticket,"QUEUED","CANCELLED")
                    c.group_jobs.clear()
                    c.seen.clear()
                    del self.channels[sid]
            for sid,(target,kind) in bindings.items():
                if sid in self.channels:
                    continue
                c=self.channels[sid]=Channel(target,kind,read_only=sid in read_only)
                if self.receipts and not c.read_only:
                    c.last_image_failure=self.receipts.last_image_failure(sid)
                    c.red_packets.counts=packets.stats(self.receipts.path,sid)
                if not c.read_only and self.live and capture.has_binding(target):
                    from studio_weixin_folders import bind_folder
                    c.weixin_folder=bind_folder(WEIXIN_FILES,
                                               self.live/"studio-receipts.sqlite3",sid)
                threading.Thread(target=self.capture_loop,args=(c,),daemon=True).start()
            if bindings and self.sender is None:
                self.sender=threading.Thread(target=self.send_loop,daemon=True)
                self.sender.start()
                self.original_watcher=threading.Thread(target=self.watch_originals,name="studio-rwtemp",daemon=True)
                self.original_watcher.start()

    def watch_originals(self):
        """Bind late ordinary photos off the capture, model, and send threads."""
        from studio_weixin_folders import WeixinFolder
        from studio_reference_files import match_rwtemp
        previous={}
        while not self.closed.wait(.2):
            active={}
            tick=self.clock()
            with self.lock:
                if self.receipts is not None:
                    for sid,c in self.channels.items():
                        bound=c.weixin_folder
                        if c.read_only or c.stop.is_set() or not isinstance(bound,WeixinFolder):
                            continue
                        refs=[c.reference,*c.group_references.values(),*c.native_media.values(),
                              *(j.visual_reference for j in c.group_jobs)]
                        for ref in refs:
                            if (ref and ref.kind=="image" and not ref.original and not ref.native_id.startswith("quote:") and
                                    (c.kind=="dm" or ref.speaker or ref.native_id) and tick-ref.at<media.REFERENCE_SECONDS):
                                active[sid,ref.event_id]=(c,bound,ref)
            current={}
            now=time.time()
            due={}
            roots={}
            for key,(c,bound,ref) in active.items():
                last,retry,next_scan=previous.get(key,(None,0,0))
                if tick<next_scan:
                    current[key]=previous[key]
                    continue
                age=tick-ref.at
                since=now-age-15
                # A new photo keeps the 200 ms cadence. Slow down only when
                # Weixin has left the same unsatisfied reference on screen.
                next_scan=tick+(0 if age<8 else .8 if age<30 else 2)
                due[key]=(since,next_scan,last,retry)
                if bound.profile not in roots or since<roots[bound.profile][1]:
                    roots[bound.profile]=(bound,since)
            snapshots={path:b.rwtemp_files(start,now) for path,(b,start) in roots.items()}
            for key,(since,next_scan,last,retry) in due.items():
                c,bound,ref=active[key]
                files=tuple(f for f in snapshots[bound.profile] if f[1]>=since*1_000_000_000)
                current[key]=(files,retry,next_scan)
                if not files:
                    continue
                if last==files and now<retry:
                    continue
                # Retry an initially locked or partially written file after close.
                current[key]=(files,now+.8 if files!=last else float("inf"),next_scan)
                try:
                    original=match_rwtemp(files,ref.thumbnail)
                except (OSError,ValueError):
                    continue
                if not original:
                    continue
                with self.lock:
                    pinned=any(j.visual_reference is ref for j in c.group_jobs)
                    if (self.channels.get(key[0]) is c and c.weixin_folder is bound and
                            not c.read_only and not c.stop.is_set() and not ref.original and
                            ref.kind=="image" and (c.owns_reference(ref) or pinned)):
                        ref.original=original
                        ref.original_source="RWTemp"
                        c.stats["originals"]+=1
                        c.stats["rwtemp_matches"]+=1
                if ref.original is original:
                    self.index_original(c,ref)
            previous=current

    def reset(self,c,message):
        with self.lock:
            c.seq+=1
            self.discard(c)
            for job in list(c.group_jobs):
                if not job.picture and job.feedback is None:
                    if job.ticket and self.receipts:
                        self.receipts.advance(job.ticket,"QUEUED","CANCELLED")
                    del c.group_jobs[job]
            if c.turn and not c.turn.get("imageAction") and c.turn.get("phase") in ("模型推理中","思考中","等待发送","创作中"):
                c.turn["phase"]="采集变化，原任务已撤销"
            c.clear_media()
            c.red_packets.ready=False
            c.rows=None
            c.native_ids.clear()
            c.last_digest=None
            c.header_missing_at=None
            c.baseline=False
            self.status(c,message)

    def capture_loop(self,c):
        while not c.stop.is_set():
            try:
                if not capture.verify(c.target):
                    current=capture.refresh_geometry(c.target)
                    if current is None:
                        name=capture.known_name(c.target)
                        if name:
                            candidate=capture.authorized_target(name)
                            if candidate.available and candidate.id==c.target.id:
                                current=candidate
                    if current is None:
                        if c.baseline or c.status!="等待原窗口恢复":
                            self.reset(c,"等待原窗口恢复")
                        c.stop.wait(1)
                        continue
                    with self.lock:
                        if c.stop.is_set():
                            return
                        moved=current.hwnd!=c.target.hwnd
                        self.reset(c,"正在核对新窗口" if moved else "正在适配窗口尺寸")
                        c.target=current
                        c.stats["window_rebinds" if moved else "geometry_rebinds"]+=1
                with self.lock:
                    c.generation=None
                    c.last_seq=0
                for target,p in capture.stream([c.target],c.stop):
                    if c.stop.is_set() or target!=c.target:
                        p.clear()
                        break
                    if (p.meta.get("width"),p.meta.get("height"))!=(target.client_width+2,target.client_height+1):
                        p.clear()
                        break
                    self.offer(c,p)
                if not c.stop.is_set():
                    self.reset(c,"采集已中断")
            except Exception:
                self.reset(c,"等待捕获恢复")
            finally:
                with self.lock:
                    c.generation=None
                    c.frame_source=None
                    if c.latest is not None:
                        c.latest.clear()
                        c.latest=None
            c.stop.wait(.45)

    def offer(self,c,p):
        with self.lock:
            gen=p.meta["generation"]
            seq=p.meta["seq"]
            if c.stop.is_set() or seq<=c.last_seq or (c.generation is not None and gen!=c.generation):
                p.clear()
                return
            c.generation,c.last_seq=gen,seq
            c.frame_source=getattr(p,"source",None)
            c.stats["frames"]+=1
            if p.meta.get("digest") and p.meta["digest"]==c.last_digest:
                p.clear()
                return
            c.last_digest=p.meta.get("digest")
            if c.scanning:
                if c.latest is not None:
                    c.latest.clear()
                c.latest=p
                return
            c.scanning=True
            self.ocr_pool.submit(self.scan,c,p)

    def set_auto_open_packets(self,enabled):
        with self.lock:
            if self.auto_open_packets==enabled:
                return
            self.auto_open_packets=enabled
            targets=[c for c in self.channels.values() if not c.read_only]
            for c in targets:
                c.red_packets.ready=False
        if enabled:
            for c in targets:
                if not c.stop.is_set() and capture.has_binding(c.target):
                    c.red_packets.prime(c.target)

    def process_packets(self,c,p):
        if not self.auto_open_packets or c.read_only or not capture.has_binding(c.target):
            return False
        target=c.target
        generation=p.meta["generation"]
        def active():
            return (self.auto_open_packets and self.receipts is not None and not c.stop.is_set()
                    and not c.read_only and c.target==target and c.generation==generation
                    and c.baseline and c.header_missing_at is None and not self.closed.is_set())
        handled=False
        try:
            for card in c.red_packets.candidates(target,p,active()):
                with self.native_io:
                    if not active():
                        break
                    source=getattr(p,"source",None)
                    fresh=source.read(target) if source and time.monotonic()-p.received_at>.2 else None
                    try:
                        if fresh:
                            card=next((item for item in packets.cards(target) or ()
                                       if item["id"]==card["id"] and packets.incoming(
                                           target,packets.frame_view(target,fresh),item)),None)
                            if card is None:
                                continue
                        if c.red_packets.run(target,fresh or p,card,self.receipts.path,active):
                            handled=True
                            with self.lock:
                                self.events.appendleft(dict(title=target.title,status="红包 · "+c.red_packets.counts["lastStatus"],at=time.time()))
                    finally:
                        if fresh:
                            fresh.clear()
        except Exception:
            c.stats["packet_errors"]+=1
            c.red_packets.counts=dict(c.red_packets.counts,lastStatus="红包操作未确认",pending=0,at=time.time())
        if handled and active() and getattr(p,"source",None):
            # Replace any frames of the temporary envelope cover with the chat.
            post=p.source.read(target)
            if post:
                post.clear()
        return handled

    def scan(self,c,p):
        while p is not None:
            gen=p.meta["generation"]
            try:
                if not c.stop.is_set():
                    if self.process_packets(c,p):
                        continue
                    p.inbox=c.inbox
                    if c.reread_source:
                        c.reread_source=False
                        p.inbox.text_cache.clear()
                    rows=capture.read(c.target,p,self.ocr())
                    with self.lock:
                        if not c.stop.is_set() and c.generation==gen:
                            if p.meta.get("native_append"):
                                c.stats["native_appends"]+=1
                            else:
                                c.stats["ocr_reused" if p.meta.get("row_cache_hit") else "ocr"]+=1
                            c.stats["native_fields"]+=p.meta.get("native_fields",0)
                            if "editor_occupied" in p.meta:
                                c.editor_occupied=p.meta["editor_occupied"]
                            if c.header_missing_at is not None:
                                if self.clock()-c.header_missing_at>=12:
                                    self.reset(c,"重新建立基线")
                                else:
                                    c.header_missing_at=None
                                    c.stats["header_restored"]+=1
                                    self.status(c,"等待发送" if c.ready else "监测中",False)
                            # The outbox compares the visible transcript at the
                            # native editor height while a document is expanded.
                            if not ((c.writing_image or c.writing_text) and p.meta.get("expanded_edit")):
                                c.frame_at=(p.meta["frame_ticks"]/10_000_000 if getattr(p,"source",None)
                                            else p.received_at)
                                try:
                                    if "quoted_photos" in p.meta:
                                        c.quoted_photos=p.meta["quoted_photos"]
                                    self.observe(c,tuple(rows),p.visual,scroll_added=p.meta.get("scroll_added"),
                                                 native_ids=p.meta.get("native_ids"),native_pairs=p.meta.get("native_pairs",()),
                                                 native_text_window=p.meta.get("native_text_window"))
                                finally:
                                    c.frame_at=None
            except Exception as exc:
                with self.lock:
                    if not c.stop.is_set() and c.generation==gen:
                        if (isinstance(exc,ValueError) and str(exc)=="header"
                                and c.baseline and capture.verify(c.target)):
                            if c.header_missing_at is None:
                                c.header_missing_at=self.clock()
                            if self.clock()-c.header_missing_at<12:
                                c.last_digest=None
                                c.stats["header_waits"]+=1
                                self.status(c,"等待原窗口标题恢复")
                                continue
                        self.reset(c,"等待标题或文字核验")
            finally:
                p.clear()
                with self.lock:
                    p,c.latest=c.latest,None
                    c.scanning=p is not None

    def _expire_media(self,c):
        now=self.clock()
        for key,ref in tuple(c.native_media.items()):
            if now-ref.at>=media.REFERENCE_SECONDS or key not in c.native_ids.values():
                c.native_media.pop(key,None)
        for speaker,until in list(c.pending_addresses.items()):
            if now>=until:
                del c.pending_addresses[speaker]
        if c.reference and now-c.reference.at>=media.REFERENCE_SECONDS:
            c.reference=None
        for speaker,ref in list(c.group_references.items()):
            if now-ref.at>=media.REFERENCE_SECONDS:
                del c.group_references[speaker]
        if c.image_request and now>=c.image_request[2]:
            c.image_request=None
            if c.status=="等待对应参考图":
                self.status(c,"监测中",False)
        for speaker,wait in list(c.waiting_references.items()):
            if wait.reference and now-wait.reference.at>=media.REFERENCE_SECONDS:
                wait.reference=None
            if now>=wait.expires:
                self.end_photo_wait(c,speaker)
        if not c.waiting_references and c.status=="等待微信原图写入":
            self.status(c,"监测中",False)

    def end_photo_wait(self,c,speaker):
        wait=c.waiting_references.pop(speaker,None)
        if wait:
            for job in tuple(c.group_jobs):
                if job.reminder is wait:
                    if c.staged_job is job:
                        self.discard(c)
                    del c.group_jobs[job]

    def photo_followups(self,c):
        """Resume a late original first. Ask at most once for a missing reference."""
        if (not self.receipts or c.read_only or c.stop.is_set() or not c.baseline
                or c.header_missing_at is not None or not c.rows or c.writing):
            return
        now=self.clock()
        for speaker,wait in tuple(c.waiting_references.items()):
            if (wait.reference and wait.reference.original and c.owns_reference(wait.reference)
                    and now<wait.expires and send.queued_visible(c.rows,wait.request)):
                self.end_photo_wait(c,speaker)
                self.start_request(c,c.rows,wait.request,wait.reference,wait.request,
                                   context_before=wait.context_before)
                continue
            if c.ready or wait.reminded or not wait.remind_at<=now<wait.expires:
                continue
            if not send.queued_visible(c.rows,wait.request):
                continue
            wait.reminded=True
            job=GroupJob(wait.request,{"source":"等候参考图","phase":"准备追问图片"},reminder=wait)
            c.group_jobs[job]=job
            self.models.submit(self.prepare_followup,c,speaker,wait,job)

    def prepare_followup(self,c,speaker,wait,job):
        def active():
            return (not c.stop.is_set() and not c.read_only and job in c.group_jobs
                    and not (wait.reference and wait.reference.original)
                    and c.waiting_references.get(speaker) is wait and self.clock()<wait.expires)
        try:
            options={"missing_original":True} if wait.reference else {}
            with usage_turn(self.usage,c.target,job,active=active):
                reply=wait.reply or self.brain.photo_followup(c.kind,wait.request[1],active,**options)
            with self.lock:
                if active() and reply and send.queued_visible(c.rows,job.request):
                    job.turn["providerStatus"]="reply"
                    c.stats["photo_followups"]+=1
                    self.complete_job(c,job,reply,None,min(wait.expires,self.clock()+90))
        except UsageLimit as exc:
            with self.lock:
                if active():
                    self.limit_reached(c,job,exc)
        finally:
            with self.lock:
                if job.result is None:
                    c.group_jobs.pop(job,None)

    def attach_original(self,sid,event_id,data):
        from studio_reference_files import match_bytes
        with self.lock:
            c=self.channels.get(sid)
            if not c or c.stop.is_set() or c.read_only or self.receipts is None:
                return False
            self._expire_media(c)
            ref=c.reference
            if not ref or ref.event_id!=event_id or ref.original:
                return False
        if not match_bytes(data,ref.thumbnail):
            return False
        with self.lock:
            return self._attach_matched(c,ref,data)

    def _attach_matched(self,c,ref,data):
        self._expire_media(c)
        if c.stop.is_set() or not c.owns_reference(ref) or ref.original:
            return False
        ref.original=data
        c.stats["originals"]+=1
        return True

    def index_original(self,c,ref):
        """Index matched photos only. An anonymous author can be resolved by a later caption."""
        index=getattr(self.receipts,"references",None)
        speaker="dm" if c.kind=="dm" else ref.speaker or ""
        if (not index or not ref.original or ref.kind!="image" or c.read_only or c.stop.is_set()
                or ref.indexed_as==speaker):
            return
        try:
            if c.kind=="group" and hasattr(self.brain,"portrait_source"):
                if ref.portrait_asset is None:
                    ref.portrait_asset=self.brain.portrait_source(c.target.id,ref.original,ref.thumbnail) or 0
                if ref.portrait_asset:
                    return
            if ref.indexed_as is None:
                stamp=time.time()-max(0,self.clock()-ref.at)
                saved=index.save(c.target.id,ref.index_key,speaker,ref.original,stamp,ref.original_source or "原图")
            else:
                saved=index.bind(c.target.id,ref.index_key,speaker)
            if saved:
                if speaker and not saved.speaker:
                    saved=index.bind(c.target.id,ref.index_key,speaker)
                if saved:
                    ref.indexed_as=saved.speaker
        except (OSError,ValueError,sqlite3.Error):
            with self.lock:
                c.stats["reference_index_errors"]+=1

    def prior_original(self,c,speaker):
        """Only consult the same conversation and sender when the model needs a reference."""
        index=getattr(self.receipts,"references",None)
        if not index or not speaker or c.read_only or c.stop.is_set():
            return
        try:
            saved=index.latest(c.target.id,speaker,time.time()-1800)
        except (OSError,ValueError,sqlite3.Error):
            with self.lock:
                c.stats["reference_index_errors"]+=1
            return
        if saved:
            return media.Reference("context-"+saved.key,"image",self.clock(),b"",speaker,
                                   original=saved.data,original_source="本会话原图索引",
                                   index_key=saved.key,indexed_as=speaker)

    def viewer_original(self,c,ref,bound,job):
        """Acquire the original before either model runs. Share a single copy with a late caption."""
        from studio_weixin_original import read_original
        target=c.target
        def active():
            return (not c.stop.is_set() and not c.read_only and self.receipts is not None
                    and c.target==target and c.weixin_folder is bound and c.header_missing_at is None
                    and (c.owns_reference(ref) or job in c.group_jobs))
        def progress(label):
            with self.lock:
                job.turn["originalPhase"]=label
        for delay in (0,.6,1.5):
            if c.stop.wait(delay) or not active() or ref.original:
                return
            with self.native_io:
                if ref.original or not active():
                    return
                with self.lock:
                    c.stats["viewer_attempts"]+=1
                    job.turn["originalPhase"]="正在从微信查看器取原图"
                try:
                    options={"source":c.frame_source} if c.frame_source else {}
                    if ref.native_id.startswith("quote:"):
                        from studio_quoted_photo import viewer
                        original=viewer(target,bound,ref,c.frame_source,self.ocr(),
                                        lambda:active() and not ref.original,progress)
                    else:
                        original=read_original(target,bound,ref.thumbnail,self.ocr(),
                                               lambda:active() and not ref.original,progress,**options)
                except Exception as exc:
                    progress(job.turn["originalPhase"]+" · "+type(exc).__name__)
                    original=None
                with self.lock:
                    if not active():
                        return
                    if not original and not ref.original:
                        if job.turn["originalPhase"].startswith("微信剪贴板"):
                            # The same clipboard cannot be leased by reopening the viewer.
                            return
                        continue
                    if not ref.original:
                        ref.original=original
                        c.stats["originals"]+=1
                        c.stats["rwtemp_matches"]+=1
                    if ref.original==original:
                        ref.original_source="微信查看器 · RWTemp"
                        c.stats["viewer_originals"]+=1
                    job.turn["originalPhase"]="已取得微信原图"
                    return

    def visible_reference(self,c,previous,current,*,paired=False):
        if previous[:2]!=("left",media.MEDIA):
            return
        speaker=previous[3] if len(previous)>3 else None
        if c.kind=="group" and not paired and (not speaker or len(current)<4 or current[3]!=speaker):
            return
        height=c.target.client_height+1
        if capture.dpi_scale(c.target.client_width)==1:
            height=round(height*1.25)
        top=(previous[2]+1240-height)/1.25-10
        key=c.native_ids.get(previous[2],"")
        event=c.inbox.take_baseline(top,native_id=key) if paired and key else c.inbox.take_baseline(top)
        if event:
            ref=media.Reference(event.event_id,event.kind,self.clock(),event.data,speaker,row=previous,native_id=key)
            c.remember_reference(ref)
            c.stats["visible_references"]+=1
            return ref

    @staticmethod
    def open_mention(rows,since):
        """Pair a fresh standalone address with its immediate same-person question."""
        if not rows:
            return
        end=len(rows)-1
        while end>=0 and rows[end][:2]==("left",media.MEDIA):
            end-=1
        if end<1:
            return
        mention,question=rows[end-1:end+1]
        if (min(len(mention),len(question))<5 or mention[0]!="left" or question[0]!="left"
                or not mention[3] or mention[3]!=question[3] or not mention[4]
                or mention[4]!=question[4] or not hasattr(mention[4],"timestamp")
                or not since<mention[4].timestamp()<=time.time()
                or not media.addressed(mention[1]) or media.with_address(mention[1])
                or not question[1] or "@" in media.normalized(question[1])):
            return
        return (question[0],mention[1]+" "+question[1],*question[2:]),question

    def group_turn(self,c,added):
        """One pending address per speaker in this group, consumed by their next text."""
        speaker=added[0][3] if len(added)==1 and len(added[0])>3 else None
        if len(added)==1 and speaker not in c.pending_addresses and added[0][1]!=media.MEDIA:
            pair=self.open_mention(c.rows,c.opened_at)
            if pair and pair[1]==added[0] and pair[1][3:]!=c.last_mention:
                c.stats["joined_mentions"]+=1
                return [pair[0]]
        parsed=[]
        for row in added:
            who=row[3] if len(row)>3 and row[0]=="left" else None
            text=row[1]
            if who and text!=media.MEDIA and who in c.pending_addresses:
                # The question replaces an unanswered ping even if its short
                # reply is already waiting in the queue behind another job.
                for job in tuple(c.group_jobs):
                    if (job.speaker==who and job.mention_until==c.pending_addresses[who]
                            and not (job.ticket or job.picture or job.files or job.visual_reference)):
                        if c.staged_job is job:
                            self.discard(c)
                        del c.group_jobs[job]
            if row[0]=="left" and media.addressed(text):
                c.stats["addressed"]+=1
                if who:
                    if media.with_address(text):
                        c.pending_addresses.pop(who,None)
                    else:
                        c.last_mention=row[3:]
                        c.pending_addresses[who]=self.clock()+35
            elif who and text!=media.MEDIA and c.pending_addresses.pop(who,None) is not None:
                if "@" not in media.normalized(text):
                    row=(row[0],"@"+media._ADDRESS_NAMES[0]+" "+text,*row[2:])
                    c.stats["joined_mentions"]+=1
            parsed.append(row)
        return parsed

    def keep_group_jobs(self,c,rows,added):
        """A new speaker or animation does not revoke an accepted group request."""
        if added and c.group_jobs:
            c.stats["retained_group_jobs"]+=sum(j.picture or send.queued_visible(rows,j.request) for j in c.group_jobs)

    def after_group_photo(self,c,prev,rows,visual,height):
        """A newly tracked photo can be the only retained row of a busy group."""
        if (not prev or len(rows)<2 or prev[-1][:2]!=("left",media.MEDIA)
                or len(prev[-1])<4 or not prev[-1][3]):
            return
        who=prev[-1][3]
        ref=c.group_references.get(who)
        if not ref or self.clock()-ref.at>35 or not ref.row or ref.row[:2]!=prev[-1][:2]:
            return
        positions=[i for i,r in enumerate(rows) if r[:2]==("left",media.MEDIA)
                   and len(r)>3 and r[3]==who]
        if len(positions)!=1:
            return
        index=positions[0]
        photo=rows[index]
        if (index+1>=len(rows) or photo[2]>prev[-1][2]+6
                or any(not event.update and abs(y-photo[2])<4 for y,event in visual)):
            return
        top=c.inbox.tracked_top(ref.event_id)
        if top is None or abs(media.row_y(top,height)-photo[2])>=4:
            return
        caption=rows[index+1]
        if (media.related(ref,"group",caption) and media.addressed(caption[1])
                and media.with_address(caption[1]) and send.queued_visible(rows,caption)
                and all(a[2]<b[2] for a,b in zip(rows[index:],rows[index+1:]))):
            return rows[index+1:]

    def owner_group(self,owner):
        if (self.receipts is None or owner.kind!="dm" or owner.read_only or owner.stop.is_set()
                or self.channels.get(owner.target.id) is not owner or capture.known_name(owner.target)!="MARIO"
                or not capture.verify(owner.target)):
            return
        return next((g for g in self.channels.values() if g.kind=="group" and not g.read_only
                     and not g.stop.is_set() and g.baseline and g.header_missing_at is None
                     and g.rows and len(g.rows)>=2 and capture.known_name(g.target)=="FOOTBALL-GROUP"
                     and capture.verify(g.target)),None)

    def transfer_status(self,job,label):
        if job is None or job.order is None:
            return
        job.turn["transferStatus"]=label
        if job.owner_turn is not None:
            job.owner_turn.update(transferStatus=label,phase=label)
            if job.owner and job.owner.turn is job.owner_turn:
                self.status(job.owner,label)

    def delegate_group(self,owner,source,command):
        """Resolve the destination locally. Never use owner history as group context."""
        group=self.owner_group(owner)
        if not group or command.mode not in ("reply","compose","say"):
            source.turn.update(phase="群聊尚未就绪",transferStatus="群聊尚未就绪")
            if owner.turn is source.turn:
                self.status(owner,"群聊尚未就绪")
            return
        rows=group.rows
        anchor=next((r for r in reversed(rows) if r[0]=="left"),None)
        if command.mode=="reply" and not anchor:
            command=GroupCommand("compose",command.instruction)
        if command.mode=="reply" and not command.instruction:
            for existing in (group.writing_job,group.staged_job,*group.group_jobs):
                if (existing and existing.request==anchor and not existing.proactive
                        and not existing.picture):
                    existing.order,existing.owner,existing.owner_turn=existing.order or command,owner,source.turn
                    if existing.deferred:
                        self.dispatch_conversation(group,existing)
                    self.transfer_status(existing,"群聊已有草稿，排队等待" if group.waiting_editor and group.staged_job is existing
                                         else "群聊已在处理同一请求")
                    return
        if command.mode=="reply":
            current=anchor
            speaker=anchor[3] if len(anchor)>3 else None
            ref=group.group_references.get(speaker)
        else:
            anchor=rows[-1]
            current=("left",command.instruction or "在本群自然接话",anchor[2],None,None)
            ref=None
        if command.mode=="say":
            if not command.instruction:
                return
            turn={"source":"主人委派","phase":"等待发送","role":"","providerStatus":"tool"}
            job=GroupJob(anchor,turn,order=command,owner=owner,owner_turn=source.turn)
            group.group_jobs[job]=job
            if manuscript(command.instruction,turn):
                turn["delivery"]="markdown"
                group.last_work=command.instruction
            self.complete_job(group,job,command.instruction,"",self.clock()+155)
        else:
            job=self.start_request(group,rows,current,ref,anchor,order=command,owner=owner,owner_turn=source.turn)
        group.stats["owner_requests"]+=1
        self.transfer_status(job,"群聊任务已接收")

    def set_group_cooldown(self,enabled):
        with self.lock:
            self.group_cooldown=enabled
            if not enabled:
                for c in self.channels.values():
                    if c.kind=="group":
                        c.group_reply_after=0
                # The sender drains each existing batch once, using its original anchors.
                self.send_event.set()

    @staticmethod
    def conversation_busy(c,now,speaker=None):
        # Collect follow-ups while a short reply is being decided or written.
        # Long-running work has its own queue and must not silence the chat.
        return c.writing or any((not speaker or j.speaker==speaker) and j.chat_at is not None and not j.deferred and
            now-j.chat_at < GROUP_REPLY_INTERVAL and not (j.picture or j.turn.get("writingTask")
            or j.turn.get("isWork") or j.reconnect) for j in c.group_jobs)

    def dispatch_conversation(self,c,chosen=None):
        """Use one still-bound message as the target. Keep the others as context."""
        pending=[j for j in c.group_jobs if j.deferred]
        if not pending:
            return
        now=self.clock()
        if chosen is None:
            if self.group_cooldown and (now<c.group_reply_after or self.conversation_busy(c,now)):
                return
            last=c.last_group_text
            def priority(j):
                same=bool(last and j.speaker and j.speaker==last[1] and time.perf_counter()-last[0]<=180)
                body,_,quote=j.request[1].partition("\n")
                quoted=bool(last and last[2] and quote and reply_body(quote).endswith(last[2]))
                return quoted,same,("?" in body or "？" in body)
            def visible(j):
                if now-j.chat_at>=155:
                    return False
                if j.route_seq is not None:
                    return j.route_seq==c.seq
                i=send._request_index(c.rows,j.request,queued=True)
                return i is not None and (not j.request_native_id or
                        c.native_ids.get(c.rows[i][2])==j.request_native_id)
            chosen=max((j for j in reversed(pending) if visible(j)),key=priority,default=None)
        labels={}
        batch=[]
        for j in pending:
            if j is not chosen:
                del c.group_jobs[j]
                j.deferred=None
            if chosen is None:
                continue
            speaker=j.speaker
            label=("本轮发言人" if j is chosen or (speaker and speaker==chosen.speaker)
                   else f"群成员{labels.setdefault(speaker or j,len(labels)+1)}")
            batch.append((label,j.pending_caption[1] if j.pending_caption else j.request[1]))
        if chosen is None:
            c.stats["group_batch_detached"]+=1
            self.status(c,"监测中",False)
            return
        if chosen not in pending:
            batch.append(("本轮发言人",chosen.pending_caption[1] if chosen.pending_caption else chosen.request[1]))
        if len(batch)>1:
            chosen.group_batch=tuple(batch)
            chosen.turn["groupBatchSize"]=len(batch)
            c.stats["group_batches"]+=1
            c.stats["group_combined"]+=len(batch)-1
        if chosen.deferred:
            callback,chosen.deferred=chosen.deferred,None
            chosen.chat_at=now
            c.turn=chosen.turn
            c.turn["phase"]="思考中"
            self.status(c,"思考中")
            callback()

    @staticmethod
    def queued_source(c,job,*,refresh=False):
        """A native group mention stays bound to one incoming item across layout changes."""
        if not (job.mentioned and job.request_native_id and job.speaker and not job.order
                and not job.picture and job.request[1]!=media.MEDIA):
            return send.queued_visible(c.rows,job.request)
        matches=[row for row in c.rows or () if c.native_ids.get(row[2])==job.request_native_id]
        if len(matches)!=1:
            return False
        row=matches[0]
        if (len(row)<5 or row[0]!="left" or row[3]!=job.speaker
                or row[1].strip()!=job.request[1].strip() or not send.queued_visible(c.rows,row)):
            return False
        if refresh and not job.ticket and not job.turn.get("clicks"):
            # The fast native append inherits the preceding clock label. The
            # full reader can supply a different one for this very same item.
            if row[1]!=job.request[1] or row[4:]!=job.request[4:]:
                if job.mention_until is not None and c.last_mention==job.request[3:]:
                    c.last_mention=row[3:]
                job.request=row
                c.stats["mention_reanchors"]+=1
        return send._request_index(c.rows,job.request,queued=True)==c.rows.index(row)

    def promote_group_job(self,c):
        """Pictures take the next free slot, without displacing a staged draft."""
        if c.writing or c.stop.is_set() or c.read_only or not c.baseline or c.header_missing_at is not None:
            return
        now=self.clock()
        if c.kind=="group" and not c.ready:
            self.dispatch_conversation(c)
        if c.ready:
            if (c.continuation or not c.staged_job or c.staged_job.picture or
                    not any((j.picture or (j.mentioned and c.staged_job.conversation)) and j.result
                            and j.retry_at<=now<j.result[2] for j in c.group_jobs)):
                return
            # The unstarted text remains in group_jobs.
            self.discard(c)
        for job in sorted(c.group_jobs,key=lambda j:(not j.picture,not (j.mentioned or j.order))):
            if job.owner and job.owner.stop.is_set():
                del c.group_jobs[job]
                if job.ticket and self.receipts:
                    self.receipts.advance(job.ticket,"QUEUED","CANCELLED")
                continue
            if job.reconnect:
                deadline,resume=job.reconnect
                if now>=deadline or not send.queued_visible(c.rows,job.request):
                    job.reconnect=None
                    del c.group_jobs[job]
                    job.turn["phase"]="连接中断，原请求已过期" if now>=deadline else "连接中断，原请求已不可见"
                    job.finish_timing(time.perf_counter())
                    if c.turn is job.turn:
                        self.status(c,job.turn["phase"])
                elif self.brain.link.state()["state"]=="available":
                    job.reconnect=None
                    job.turn.update(providerStatus="",connectionInterrupted=False,modelReconnects=1)
                    c.stats["model_reconnects"]+=1
                    if c.turn is job.turn:
                        self.status(c,"Grok 已恢复，继续处理")
                    resume()
                continue
            if job.result is None:
                continue
            answer,memory,expires=job.result
            if now>=expires:
                del c.group_jobs[job]
                if job.ticket and self.receipts:
                    self.receipts.advance(job.ticket,"QUEUED","CANCELLED")
                if job.feedback is not None:
                    job.feedback["feedback"]="held"
                job.turn["phase"]="回复已过期"
                job.finish_timing(time.perf_counter())
                if c.turn is job.turn:
                    self.status(c,"监测中",False)
                self.transfer_status(job,"群聊任务已过期")
                c.stats["expired"]+=1
                continue
            if now<job.retry_at and (job.waiting_source_seq is None or job.waiting_source_seq==c.seq):
                continue
            if job.waiting_native and not in_foreground(c.target):
                job.retry_at=now+1.5
                continue
            # A slower aside must not surface after we answered a newer question.
            if (c.kind=="group" and job.chat_at is not None and job.conversation
                    and job.recognized_at<c.group_answered_through and not job.turn.get("toolSteps")):
                del c.group_jobs[job]
                job.turn["phase"]="已接续新话题"
                job.finish_timing(time.perf_counter())
                c.stats["group_superseded"]+=1
                if c.turn is job.turn:
                    self.status(c,"监测中",False)
                continue
            if self.group_cooldown and c.kind=="group" and now<c.group_reply_after and job.conversation:
                continue
            if (job.waiting_source_seq is not None or job.waiting_native) and job.request_native_id:
                index=send._request_index(c.rows,job.request,queued=True)
                if index is None or c.native_ids.get(c.rows[index][2])!=job.request_native_id:
                    continue
            if job.picture or job.proactive:
                if not c.rows or (len(c.rows)<2 and not (job.feedback is not None and c.kind=="dm")):
                    continue
            elif job.route_seq is not None:
                if c.seq!=job.route_seq:
                    del c.group_jobs[job]
                    self.transfer_status(job,"群聊原消息已变化")
                    continue
            elif not self.queued_source(c,job,refresh=True):
                job.turn["phase"]="等待原请求可见"
                if c.turn is job.turn:
                    self.status(c,job.turn["phase"],job.mentioned)
                continue
            c.staged_job=job
            c.turn=job.turn
            c.draft_memory=memory
            c.ready=(c.seq,c.rows,answer,expires)
            self.send_event.set()
            self.status(c,"图片优先发送" if job.picture else "排队发送")
            return

    def record_rows(self,c,rows,*,boundaries=None):
        """Persist actual chat bubbles, never a proposal or a send retry."""
        store=getattr(self.brain,"context",None)
        if not store or self.receipts is None or c.read_only or c.stop.is_set():
            return False
        batch=[]
        positions=[]
        for position,row in enumerate(rows):
            side,text=row[:2]
            if side not in ("left","right") or not isinstance(text,str):
                continue
            if side=="right":
                if c.expected_echo:
                    expected,until=c.expected_echo
                    c.expected_echo=None
                    if text==expected and self.clock()<=until:
                        continue
                if c.writing:
                    c.observed_right.append(text)
            speaker=row[3] if side=="left" and c.kind=="group" and len(row)>3 else ""
            batch.append((side,text,str(speaker or "")))
            positions.append(position)
        try:
            ids=[] if boundaries is not None else None
            count=store.append_many(c.target.id,batch,row_ids=ids)
            if boundaries is not None:
                boundaries.update(zip(positions,ids))
        except (ValueError,sqlite3.Error):
            c.stats["context_errors"]+=1
            return False
        c.stats["transcript_rows"]+=count
        return bool(count)

    @staticmethod
    def retained_group_text(c,job,rows,text):
        """Rebind an unclicked draft only to the same, still unique incoming question."""
        if (c.kind!="group" or not job or job.proactive or job.picture or not job.speaker
                or job.turn.get("delivery")=="markdown" or not isinstance(text,str)
                or job.turn.get("clicks") or job.reminder):
            return False
        index=send._request_index(rows,job.request,queued=True)
        return index is not None and not any(row[:2]==("right",text) for row in rows[index+1:])

    def observe(self,c,rows,visual=(),*,scroll_added=None,native_ids=None,native_pairs=(),native_text_window=None):
        with self.lock:
            if c.stop.is_set():
                return
            prev=c.rows
            previous_ids=c.native_ids
            c.native_pairs=native_pairs
            if native_ids is not None or rows!=prev:
                c.native_ids=dict(native_ids or {})
            # A moving sticker can repaint before the native list has caught up.
            # Carry its anchor only across an unchanged, stationary transcript.
            if (c.kind=="group" and prev and previous_ids and len(prev)==len(rows)
                    and all(a[:2]==b[:2] and abs(a[2]-b[2])<=4 for a,b in zip(prev,rows))):
                for a,b in zip(prev,rows):
                    if a[2] in previous_ids:
                        c.native_ids.setdefault(b[2],previous_ids[a[2]])
            c.rows=rows
            self._expire_media(c)
            native_tail=None
            text_tail=()
            if c.kind=="group" and native_text_window:
                c.native_text_cursor,text_tail=send.group_text_append(
                    c.native_text_cursor if c.baseline else None,native_text_window,rows,c.native_ids)
                if (text_tail and prev and not any(c.native_ids.get(row[2]) in previous_ids.values()
                                                   for row in text_tail)):
                    native_tail=text_tail
            if (prev and c.kind=="group" and c.baseline and previous_ids and c.native_ids and
                    (any(not event.update for _,event in visual) or native_pairs)):
                suffix=send.native_append(prev,rows,previous_ids,c.native_ids)
                if suffix and all(r[0]=="left" and c.native_ids.get(r[2]) for r in suffix):
                    fresh=any(r[1]==media.MEDIA and any(not e.update and abs(y-r[2])<4
                              for y,e in visual) for r in suffix)
                    caption=any((rows[-len(suffix)-1][2],r[2]) in native_pairs for r in suffix)
                    if fresh or caption:
                        native_tail=suffix
            for _,event in visual:
                ref=c.reference
                if event.update and c.kind=="group" and (not ref or ref.event_id!=event.event_id):
                    ref=next((r for r in c.group_references.values() if r.event_id==event.event_id),None)
                if event.update and ref and event.event_id==ref.event_id:
                    if event.kind=="animated" and ref.kind!="animated":
                        c.stats["animated"]+=1
                    ref.kind,ref.thumbnail=event.kind,event.data
            if prev is not None and not native_tail and send.anchors(prev)==send.anchors(rows):
                if (prev!=rows and c.ready and c.continuation and
                        self.retained_group_text(c,c.staged_job,rows,c.ready[2])):
                    c.ready=(c.seq,rows,*c.ready[2:])
                    c.stats["queue_reanchors"]+=1
                return
            if prev is not None and c.writing and not native_tail:
                added=send.delta(prev,rows)
                if added is not None and not added:
                    return
                if (c.writing_image or c.writing_text) and send.image_scroll(prev,rows) is not None:
                    return
            # A clipped top bubble or a cropped time label must not cancel
            # a pending reply whose full lower source is still in place.
            if (not native_tail and prev is not None and min(len(prev),len(rows))>=3 and
                    send.exact_source(prev,rows)):
                return
            # An addressed question and its photograph can arrive one WGC
            # update apart. Match the live request and a new tile directly
            # when a scroll has removed the older transcript from the viewport.
            paired_append=False
            if (c.kind=="group" and prev and len(rows)>=2 and c.image_request
                    and rows[-1][0]=="left" and rows[-1][1]==media.MEDIA
                    and rows[-2][0]=="left" and rows[-1][2]>rows[-2][2]):
                ask=c.image_request[0]
                speaker=ask[3] if len(ask)>3 else None
                if (speaker and len(rows[-1])>3 and len(rows[-2])>3 and
                        speaker==rows[-1][3]==rows[-2][3] and
                        rows[-2][1]==ask[1] and prev[-1][1]==ask[1] and len(prev[-1])>3 and
                        prev[-1][3]==speaker and
                        sum(not e.update and abs(y-rows[-1][2])<4 for y,e in visual)==1):
                    paired_append=True
            tail=send.anchors(rows[-3:])
            revisited=tail in c.seen and not native_tail
            if tail and not revisited:
                c.seen.append(tail)
            c.seq+=1
            appended=send.delta(prev,rows) if prev and (c.waiting_editor or c.resume_own) else None
            if (c.ready and c.continuation and c.staged_job
                    and (c.staged_job.feedback is not None
                         or self.retained_group_text(c,c.staged_job,rows,c.ready[2])
                         or (appended and not c.staged_job.proactive and all(r[0]=="left" for r in appended)
                             and send.queued_visible(rows,c.staged_job.request)))):
                c.ready=(c.seq,rows,*c.ready[2:])
                c.stats["queue_reanchors"]+=1
            else:
                self.discard(c)
            if not c.baseline or prev is None:
                c.baseline=True
                self.status(c,"监测中")
                return
            if c.kind=="dm":
                added=send.private_delta(prev,rows)
            else:
                height=c.target.client_height+1
                if capture.dpi_scale(c.target.client_width)==1:
                    height=round(height*1.25)
                added=send.group_delta(prev,rows,media_top=media.row_y(101,height))
                if native_tail and (not added or len(added)!=len(native_tail)):
                    if native_tail is text_tail:
                        if not added:
                            added=text_tail
                            c.stats["native_text_recovered"]+=len(added)
                    else:
                        added=native_tail
                        c.stats["native_recovered"]+=1
                        c.stats["sticker_recovered"]+=sum(c.native_ids[r[2]].startswith("sticker:") for r in added)
                        if any((prev_y,r[2]) in native_pairs for r in added for prev_y in c.native_ids):
                            c.stats["caption_after_scroll"]+=1
                if added is None and not revisited and previous_ids and c.native_ids:
                    added=send.native_append(prev,rows,previous_ids,c.native_ids)
                    if added:
                        c.stats["native_recovered"]+=1
                if added is None and not revisited:
                    added=self.after_group_photo(c,prev,rows,visual,height)
                    if added:
                        c.stats["caption_after_scroll"]+=1
            if (added is None and not revisited and scroll_added and
                    0<scroll_added<len(rows) and rows[-1][0]=="left" and
                    (scroll_added<=len(rows)-2 or rows[0][0]=="right")):
                added=rows[-scroll_added:]
                c.stats["scroll_recovered"]+=1
            if paired_append and added is None and not revisited:
                added=rows[-1:]
                c.stats["paired_after_scroll"]+=1
            if c.kind=="group":
                self.keep_group_jobs(c,rows,None if revisited else added)
            if added is None or revisited:
                if (c.turn and not c.turn.get("imageAction") and not any(j.turn is c.turn for j in c.group_jobs)
                        and c.turn.get("phase") in ("思考中","模型推理中","创作中","正在读取上下文","等待发送")):
                    c.turn["phase"]="原消息锚点已变化" if not revisited else "已忽略重复帧"
                    c.stats["superseded"]+=1
                c.stats["revisited" if revisited else "alignment_reset"]+=1
                c.image_request=None
                c.reference=None
                self.status(c,"已重建基线")
                return
            if added and c.expected_file:
                filename,until=c.expected_file
                if self.clock()>until:
                    c.expected_file=None
                else:
                    # A grey outgoing document can be read as an anonymous left
                    # label while its native file card is still being inserted.
                    kept=tuple(r for r in added if not (r[:2]==("left",filename)
                               and not (len(r)>3 and r[3]) and not c.native_ids.get(r[2])))
                    c.stats["outgoing_file_labels"]+=len(added)-len(kept)
                    if not kept:
                        return
                    added=kept
            if added and c.native_ids:
                # Repainting the editor can expose the same native text row again.
                fresh=[]
                for row in added:
                    key=c.native_ids.get(row[2])
                    if key and row[1]!=media.MEDIA:
                        identity=(key,row[1])
                        if row[0]=="left" and identity in c.seen_text_ids:
                            c.stats["repeated_native_text"]+=1
                            continue
                        if row[0]=="left" and row[1]==c.armed_text:
                            # The native list may advance before the bubble moves in WGC.
                            c.echo_candidates[key]=row[1]
                            continue
                        c.seen_text_ids.append(identity)
                    fresh.append(row)
                if not fresh:
                    return
                added=tuple(fresh)
            self.ingest(c,rows,added,visual,prev,native_pairs)

    def settle_text_echo(self,c,confirmed_id):
        """Release same-text peer messages once the outgoing native item is known."""
        c.armed_text=None
        pending,c.echo_candidates=c.echo_candidates,{}
        if not pending or c.stop.is_set() or not c.baseline or not c.rows:
            return
        fresh=[]
        for row in c.rows:
            key=c.native_ids.get(row[2])
            if row[0]!="left" or not key or pending.get(key)!=row[1]:
                continue
            if key==confirmed_id or (key,row[1]) in c.seen_text_ids:
                c.stats["repeated_native_text"]+=1
                continue
            c.seen_text_ids.append((key,row[1]))
            if not confirmed_id:
                # Without a distinct outgoing ID this may be our own unconfirmed send.
                c.stats["unverified_echo_candidates"]+=1
                continue
            fresh.append(row)
        if fresh:
            self.ingest(c,c.rows,tuple(fresh),(),None,c.native_pairs)

    def ingest(self,c,rows,added,visual,prev,native_pairs):
        # A single capture may contain multiple requests with the same timestamp.
        boundaries={}
        c.context_saved=self.record_rows(c,added,boundaries=boundaries)
        if not added or (added[-1][0]!="left" and not (c.kind=="group" and
                any(r[0]=="left" and (media.addressed(r[1]) or r[1]==media.MEDIA) for r in added))):
            c.image_request=None
            self.status(c,"监测中",False)
            return
        c.stats["inbound"]+=sum(x[0]=="left" for x in added)
        if self.receipts is None or c.read_only:
            self.status(c,"只读监测")
            return
        videos={i for i,row in enumerate(added) if row[:2]==("left",media.MEDIA)
                and c.native_ids.get(row[2],"").startswith("video:")}
        if videos:
            c.stats["videos"]+=len(videos)
            for i in videos:
                who=added[i][3] if len(added[i])>3 else None
                c.group_references.pop(who,None)
                if c.kind=="dm" or (c.reference and c.reference.speaker==who):
                    c.reference=None
            kept=[i for i in range(len(added)) if i not in videos]
            if not kept:
                self.status(c,"已收到视频",False)
                return
            boundaries={n:boundaries[i] for n,i in enumerate(kept) if i in boundaries}
            added=[added[i] for i in kept]
            if c.kind=="dm" and added[-1][0]!="left":
                return
        if c.kind=="group":
            inherited=added
            added=self.group_turn(c,added)
            # An unknown speaker or an outgoing echo can end the same frame
            # as a named request. Partition only the proven append.
            start=0
            for index,row in enumerate(added):
                last=index==len(added)-1
                who=row[3] if row[0]=="left" and len(row)>3 else None
                if not last and row[0]=="left" and added[index+1][0]=="left":
                    nxt=added[index+1]
                    if ((who and len(nxt)>3 and nxt[3]==who and not row[1]==nxt[1]==media.MEDIA)
                            or (row[2],nxt[2]) in native_pairs or (nxt[2],row[2]) in native_pairs):
                        continue
                part=added[start:index+1]
                source=inherited[index]
                start=index+1
                if row[0]!="left":
                    continue
                addressed=any(media.addressed(r[1]) and media.with_address(r[1]) for r in part)
                if (last or any(r[1]==media.MEDIA for r in part) or (who and ((addressed and send.queued_visible(rows,source))
                        or (added[-1][0]=="left" and send.request_visible(rows,source))))):
                    self.route_turn(c,rows,part,visual,source,prev if last else None,
                                    context_before=boundaries.get(index))
            return
        self.route_turn(c,rows,added,visual,added[-1] if videos else rows[-1],prev,
                        context_before=boundaries.get(len(added)-1))

    def route_turn(self,c,rows,added,visual,source,prev=None,*,context_before=None):
        request,c.image_request=c.image_request,None
        for photo in added:
            if photo[:2]!=("left",media.MEDIA):
                continue
            speaker=photo[3] if len(photo)>3 else None
            c.reference=None
            c.group_references.pop(speaker,None)
            matches=[event for y,event in visual if not event.update and abs(y-photo[2])<4]
            if len(matches)==1:
                e=matches[0]
                c.remember_reference(media.Reference(e.event_id,e.kind,self.clock(),e.data,speaker,row=photo,
                                                       native_id=c.native_ids.get(photo[2],"")))
                c.stats["visual"]+=1
                c.stats["stickers" if e.kind=="sticker" else "images"]+=1
        current=added[-1]
        paired_native=False
        if c.kind=="group" and current[1]!=media.MEDIA:
            # Use the adjacent, same-author native item even if its initial OCR
            # name was absent, or a later frame had to rebuild text alignment.
            preceding=next((p for p in rows if p[2]<current[2] and (p[2],current[2]) in c.native_pairs),None)
            if preceding:
                key=c.native_ids.get(preceding[2])
                found=c.native_media.get(key)
                if not found:
                    found=self.visible_reference(c,preceding,current,paired=True)
                if found and not (found.speaker and current[3] and found.speaker!=current[3]):
                    found.speaker=found.speaker or current[3]
                    found.row=preceding
                    c.remember_reference(found)
                    paired_native=True
        if (not c.reference and len(added)==1 and len(rows)>=2
                and current[1]!=media.MEDIA and prev and prev[-1][1]==media.MEDIA):
            self.visible_reference(c,rows[-2],current)
        ref=c.reference
        if current[1]==media.MEDIA:
            if not ref or ref.row is not current:
                self.status(c,"等待图像定位",False)
                return
            owner="dm" if c.kind=="dm" else ref.speaker
            waiting=c.waiting_references.get(owner)
            paired_native=(len(added)>1 and (current[2],added[-2][2]) in c.native_pairs)
            if (len(added)>1 and added[-2][1]!=media.MEDIA and (paired_native or media.related(ref,c.kind,added[-2]))):
                current=added[-2]
            elif (request and request[1] in ("pending","wait") and len(rows)>1
                  and (current[2],rows[-2][2]) in c.native_pairs and rows[-2][:2]==request[0][:2]
                  and not (ref.speaker and request[0][3] and ref.speaker!=request[0][3])):
                current=request[0]
                paired_native=True
            elif request and request[1]=="pending" and media.related(ref,c.kind,request[0]):
                current=request[0]
            elif waiting and media.related(ref,c.kind,waiting.request):
                current=waiting.request
            elif owner:
                # Another poster may have arrived while Grok was choosing a tool.
                current=next((j.pending_caption for j in reversed(c.group_jobs)
                              if j.pending_caption and media.related(ref,c.kind,j.pending_caption)),current)
            if current[1]!=media.MEDIA:
                if c.kind=="group" and paired_native and not owner and len(current)>3 and current[3]:
                    owner=ref.speaker=current[3]
                    c.remember_reference(ref)
                self.end_photo_wait(c,owner)
        else:
            if c.kind=="group":
                if len(added)>1:
                    current=self.combine_group_text(c,added)
                if len(current)>3 and current[3]:
                    ref=c.group_references.get(current[3])
            owner="dm" if c.kind=="dm" else current[3] if len(current)>3 else None
            wait=c.waiting_references.get(owner)
            # Don't open the same missing original on each unrelated follow-up.
            # Its request keeps the existing watcher and reminder deadline.
            pending=wait and wait.reference is not None and wait.reference is ref and not paired_native
            if ref and (pending or ref.native_id.startswith("quote:")):
                ref=None
            if not pending and not (wait and wait.reference and wait.reference.native_id.startswith("quote:")):
                self.end_photo_wait(c,owner)
            c.image_request=(current,"pending",self.clock()+90)
        key=c.native_ids.get(source[2])
        if (c.kind=="group" and source[0]=="left" and source[1]!=media.MEDIA and
                key and key in c.quoted_photos):
            self.end_photo_wait(c,source[3])
            from studio_quoted_photo import visible_photo
            ref=visible_photo(c,source,c.quoted_photos[key],self.clock())
            if ref:
                c.stats["quoted_bubbles"]+=1
            else:
                ref=media.Reference("quote:"+key,"image",self.clock(),c.quoted_photos[key],
                                    source[3],row=source,native_id="quote:"+key)
            c.remember_reference(ref)
            paired_native=True
            c.stats["quoted_photos"]+=1
        paired=paired_native or media.related(ref,c.kind,current) or (ref and current[1]==media.MEDIA and current is ref.row)
        if (paired and not paired_native and ref.kind in ("sticker","animated") and current[1]!=media.MEDIA
                and all(p is not ref.row for p in added)):
            # A reaction is not a standing reference for every later text.
            paired=any(p[:2]==("left",media.MEDIA) and q is source
                       and (c.kind=="dm" or (len(p)>3 and p[3]==ref.speaker))
                       for p,q in zip(rows,rows[1:]))
        self.start_request(c,rows,current,ref if paired else None,source,context_before=context_before)

    @staticmethod
    def combine_group_text(c,added):
        current=added[-1]
        parts=[current[1]]
        for earlier in reversed(added[:-1]):
            if (earlier[0]!="left" or earlier[1]==media.MEDIA or len(current)<4
                    or len(earlier)<4 or not current[3] or current[3]!=earlier[3]):
                break
            if media.addressed(earlier[1]) and not media.with_address(earlier[1]):
                break
            parts.insert(0,earlier[1])
        if len(parts)>1 and any(media.addressed(part) for part in parts):
            c.stats["addressed_batch"]+=1
            if not media.addressed(parts[0]):
                # Inspect separate bubbles, not quoted lines within a bubble.
                parts=["@"+media._ADDRESS_NAMES[0]+" "+"\n".join(filter(None,(media.with_address(p) for p in parts)))]
                c.pending_addresses.pop(current[3],None)
        return (current[0],"\n".join(parts),*current[2:])

    def resume_dm_reply(self,c,request_id,ticket):
        """Rejoin the exact unanswered DM with its adjacent attachment before routing."""
        from studio_fields import editor
        with self.lock:
            if (not self.receipts or not ticket or c.kind!="dm" or capture.known_name(c.target)!="MARIO"
                    or not capture.verify(c.target) or c.read_only or c.stop.is_set() or not c.baseline
                    or c.header_missing_at is not None or c.writing or c.ready or c.group_jobs or c.reasoning()
                    or c.turn.get("clicks",0)!=0 or c.turn.get("imageAttempts",0)!=0 or not c.rows):
                return False
            recent=self.brain.context.recent(c.target.id,limit=1)
            current=c.rows[-1]
            if (not recent or recent[0]["id"]!=request_id or recent[0]["direction"]!="left" or
                    current[:2]!=("left",recent[0]["text"]) or current[1]==media.MEDIA or
                    not send.queued_visible(c.rows,current) or
                    self.receipts.latest_held_reply(c.target.id,recent[0]["at"])!=ticket or
                    editor(c.target)!="" or editor(c.target)!=""):
                return False
            ref=None
            if len(c.rows)>1 and c.rows[-2][:2]==("left",media.MEDIA):
                ref=self.visible_reference(c,c.rows[-2],current)
                if ref is None:
                    return False
            self.start_request(c,c.rows,current,ref,current,held_reply=ticket)
            return True

    def resume_photo_request(self,c,request_id,photo_id,ticket=None):
        """Rejoin a selected unanswered photo and caption without repeating a click."""
        with self.lock:
            expected={"dm":"MARIO","group":"FOOTBALL-GROUP"}.get(c.kind)
            if (not self.receipts or not expected or capture.known_name(c.target)!=expected
                    or not c.can_send_image() or not capture.verify(c.target) or c.turn.get("imageAttempts")
                    or c.turn.get("clicks") or not c.weixin_folder):
                return False
            pair=self.brain.context.recent(c.target.id,limit=2)
            if (len(pair)!=2 or {p["id"] for p in pair}!={request_id,photo_id}
                    or any(p["direction"]!="left" or row[:2]!=("left",p["text"])
                           for p,row in zip(pair,c.rows[-2:]))):
                return False
            if c.kind=="group" and (ticket or not pair[0]["speaker"] or
                    any(len(row)<4 or str(row[3])!=p["speaker"] or p["speaker"]!=pair[0]["speaker"]
                        for p,row in zip(pair,c.rows[-2:]))):
                return False
            with closing(sqlite3.connect(self.receipts.path)) as db:
                receipts=db.execute("SELECT ticket,phase FROM studio_receipts WHERE scope=? AND at>=?",
                                    (c.target.id,pair[0]["at"])).fetchall()
            if ticket:
                from studio_fields import editor
                if (len(ticket)!=32 or receipts!=[(ticket,"HELD")] or editor(c.target)!=""
                        or editor(c.target)!=""):
                    return False
            elif receipts:
                return False
            req,photo=c.rows[-2:] if pair[0]["id"]==request_id else c.rows[-2:][::-1]
            if c.kind=="group" and not media.addressed(req[1]):
                return False
            if req[1]==media.MEDIA or photo[1]!=media.MEDIA or not send.queued_visible(c.rows,req):
                return False
            ref=self.visible_reference(c,photo,req)
            if not ref or ref.kind!="image":
                return False
            from studio_reference_files import match_rwtemp
            received=next(p["at"] for p in pair if p["id"]==photo_id)
            original=match_rwtemp(c.weixin_folder.rwtemp_files(received-15,time.time()),ref.thumbnail)
            if original:
                ref.original=original
                ref.original_source="RWTemp"
                c.stats["originals"]+=1
                c.stats["rwtemp_matches"]+=1
            self.start_request(c,c.rows,req,ref,req,held_reply=ticket)
            return True

    def pending_manuscript(self,c,rows,current,job):
        """A repost during composition can supply a fresh anchor for the same draft."""
        if (c.kind!="group" or not job.speaker or job.order or job.held_reply
                or current[1]!=job.request[1] or current[1]==media.MEDIA):
            return None
        for prior in (*c.group_jobs,c.writing_job):
            if (not prior or prior.speaker!=job.speaker or prior.order or prior.picture
                    or prior.files!=job.files or prior.held_reply or prior.reminder or prior.combined_input):
                continue
            if (prior.visual_reference is not job.visual_reference and
                    (not prior.visual_reference or not job.visual_reference or
                     prior.visual_reference.event_id!=job.visual_reference.event_id)):
                continue
            if reply_body(prior.request[1])!=reply_body(job.request[1]):
                continue
            if not (prior.turn.get("writingTask") or prior.turn.get("isWork")
                    or prior.turn.get("delivery")=="markdown" or prior.turn.get("role")=="编剧"):
                # The repost can arrive while the first job is still reading its input.
                from studio_roles import screenplay_request
                if not screenplay_request(media.with_address(prior.request[1])):
                    continue
            if (prior is not c.writing_job and not prior.ticket and not prior.turn.get("clicks")
                    and send.queued_visible(rows,job.request)):
                prior.request=job.request
                prior.request_native_id=job.request_native_id
                prior.route_seq=None
            c.stats["joined_manuscripts"]+=1
            if c.image_request and c.image_request[0] is current:
                c.image_request=None
            return prior
        return None

    def start_request(self,c,rows,current,ref,request,*,order=None,owner=None,owner_turn=None,held_reply=None,context_before=None):
        if ref and current[1]!=media.MEDIA:
            # The caption and its just-arrived photo form one request. Never
            # cancel an accepted rendering or a different sender's photo.
            for pending in list(c.group_jobs):
                if ((pending.bare_reference is ref or pending.pending_caption is current)
                        and not pending.picture and not pending.result):
                    del c.group_jobs[pending]
        turn=dict(role="",source="主人委派" if order else "本轮",sourceChars=len(current[1]),ruleFiles=0,
                  knowledge=0,phase="正在读取上下文",contextSaved=c.context_saved)
        anchored=send.request_visible(rows,request) if c.kind=="group" and not order else send.queued_visible(rows,request)
        # Let the model decide the action before expiring an unanchored text
        # reply. A redraw of an animated chat must not revoke a draw decision.
        job=GroupJob(request,turn,route_seq=None if anchored else c.seq,
                     request_native_id=c.native_ids.get(request[2]),
                     combined_input=current[1]!=request[1],
                     context_before=context_before,
                     frame_at=c.frame_at,
                     bare_reference=ref if current[1]==media.MEDIA else None,
                     visual_reference=ref,held_reply=held_reply,
                     pending_caption=current if not order and request[1]!=media.MEDIA else None,
                     order=order,owner=owner,owner_turn=owner_turn,
                     files=() if held_reply or (order and order.mode!="reply") else c.files.select(c.kind,rows,request))
        pending=self.pending_manuscript(c,rows,current,job)
        if pending:
            self.promote_group_job(c)
            return pending
        if job.frame_at is not None:
            job.timing(captureMs=round((job.recognized_at-job.frame_at)*1000))
        if held_reply:
            turn["source"]="续答未发私聊"
        if not ref and not order:
            speaker="dm" if c.kind=="dm" else job.speaker
            wait=c.waiting_references.get(speaker)
            earlier=c.reference if c.kind=="dm" else c.group_references.get(speaker)
            if earlier and (earlier.native_id.startswith("quote:") or (wait and wait.reference is earlier)):
                job.prior_reference=earlier
        if order:
            # The selected group contributes its own recent turns, with ephemeral speaker labels.
            labels={}
            prior=[]
            for row in rows[-7:]:
                if row is request and not job.proactive:
                    break
                if row[1]==media.MEDIA:
                    continue
                text=row[1]
                if row[0]=="left" and len(row)>3 and row[3]:
                    number=labels.setdefault(row[3],len(labels)+1)
                    text=f"群成员{number} "+text
                prior.append((row[0],text))
            job.history=tuple(prior[-5:])
        elif c.kind=="group" and job.speaker:
            recent=c.conversations.setdefault(job.speaker,deque(maxlen=10))
            job.history=tuple(recent)
            entry=("left",current[1][:800])
            bare_mention=media.addressed(current[1]) and not media.with_address(current[1])
            if request[1]==media.MEDIA and recent and recent[-1]==entry:
                job.history=job.history[:-1]
            elif current[1]!=media.MEDIA and not job.files and not bare_mention:
                recent.append(entry)
        if c.kind=="group" and job.speaker and media.addressed(current[1]) and not media.with_address(current[1]):
            job.mention_until=c.pending_addresses.get(job.speaker)
        collect=False
        job.mentioned=c.kind=="group" and media.addressed(current[1])
        if c.kind=="group" and not order and not held_reply and not job.files and not ref:
            now=self.clock()
            if job.mentioned and media.with_address(current[1]):
                self.dispatch_conversation(c,job)
            elif self.group_cooldown and not job.mentioned and current[1]!=media.MEDIA:
                collect=(now<c.group_reply_after or self.conversation_busy(c,now,job.speaker)
                         or any(j.deferred for j in c.group_jobs))
                if collect:
                    from studio_roles import screenplay_request
                    collect=not screenplay_request(current[1])
            if not job.mention_until:
                job.chat_at=now
        c.group_jobs[job]=job
        if not collect:
            c.turn=turn
            c.model_seq=c.seq
            self.status(c,"思考中")
        seq=c.seq
        expires=self.clock()+155
        def finished(_):
            with self.lock:
                if job.result is None and not job.turn.get("imageAction"):
                    if (job in c.group_jobs and turn.get("providerStatus")=="recovering"
                            and not self.closed.is_set() and not c.stop.is_set()):
                        job.reconnect=(expires,submit)
                        self.send_event.set()
                    else:
                        job.finish_timing(time.perf_counter())
                        c.group_jobs.pop(job,None)
                if c.model_seq==seq:
                    c.model_seq=None
        def submit():
            with self.lock:
                if self.closed.is_set() or c.stop.is_set() or job not in c.group_jobs:
                    finished(None)
                    return
                # A saturated group must leave room for the owner's next private turn.
                private=c.kind=="dm" and (not self.private_task or self.private_task.done())
                pool=self.private_model if private else self.models
                task=pool.submit(self.reason,c,seq,rows,expires,current,ref,job)
                if private:
                    self.private_task=task
                task.add_done_callback(finished)
        if collect:
            job.deferred=submit
            c.stats["group_collected"]+=1
            if not (c.ready or c.writing or c.reasoning()):
                self.status(c,"监测中",False)
            self.send_event.set()
            return job
        delay=self.join_delay(c,current[1],ref)
        if delay>=1:
            timer=threading.Timer(delay,submit)
            timer.daemon=True
            timer.start()
        else:
            submit()
        return job

    @staticmethod
    def join_delay(c,latest,ref):
        if latest==media.MEDIA:
            return 1.45
        if ref:
            return 0
        if c.kind=="group" and media.addressed(latest) and not media.with_address(latest):
            return 2.4
        return .12 if c.kind=="group" else .06

    def reason(self,c,seq,rows,expires,current,ref,job):
        pinned_ref=current[1]!=media.MEDIA or bool(ref and ref.kind in ("sticker","animated"))
        def valid():
            return (not c.stop.is_set() and (not job.owner or not job.owner.stop.is_set())
                    and job in c.group_jobs and self.clock()<expires and
                    (pinned_ref or job.turn.get("writingTask") or ref is None or c.owns_reference(ref)))
        turn=job.turn
        def report(message):
            with self.lock:
                if not valid():
                    return
                turn["phase"]=message
                if c.turn is turn:
                    self.status(c,message)
        latest=current[1]
        mode=""
        delay=self.join_delay(c,latest,ref)
        remaining=delay-(time.perf_counter()-job.recognized_at)
        if (remaining>0 and c.stop.wait(remaining)) or not valid():
            return
        if not turn.get("modelReconnects"):
            job.timing(dispatchMs=round((time.perf_counter()-job.recognized_at)*1000))
        def retrieved(count):
            with self.lock:
                if valid():
                    c.stats["retrievals"]+=1
                    c.stats["with_knowledge"]+=int(count>0)
                    turn.update(knowledge=count,phase="模型推理中")
        try:
            manuscript_quote=None
            if self.receipts and not job.order and "\n" in latest:
                manuscript_quote=quoted_manuscript(getattr(self.receipts,"spool",None),c.target.id,latest)
                if manuscript_quote:
                    latest,document=manuscript_quote
                    ref=job.visual_reference=None
                    turn.update(quotedWork=True,sourceChars=len(latest))
            sticker=bool(ref and ref.kind in ("sticker","animated"))
            bare=bool(sticker and latest==media.MEDIA and not (job.files or job.order or job.group_batch))
            # Pin the same sample for matching and recognition. A GIF can repaint
            # while a linked caption or an unrelated window is being processed.
            sample=ref.thumbnail if sticker else None
            remembered=None
            if sticker and not job.order and hasattr(self.brain,"sticker_memory"):
                remembered=self.brain.sticker_memory(c.target.id,sample,ref.sticker_key)
            reuse=bool(bare and remembered and remembered[1])
            if ref and not bare and not ref.original and self.live:
                folder=c.media_folder
                bound=c.weixin_folder
                since=time.time()-(self.clock()-ref.at)-15
                if ref.native_id.startswith("quote:"):
                    from studio_quoted_photo import indexed
                    report("读取引用图片")
                    try:
                        original=indexed(self.live/"studio-spool",c.target.id,ref.thumbnail)
                    except (OSError,sqlite3.Error):
                        original=None
                    if original:
                        ref.original_source="引用图片 · 本会话原图"
                        c.stats["quote_index_hits"]+=1
                elif bound:
                    original=bound.original(ref.thumbnail,since)
                    if not original and ref.kind=="image" and not ref.original and self.live:
                        from studio_reference_index import matched_input
                        try:
                            original=matched_input(self.live/"studio-spool",c.target.id,ref.thumbnail)
                        except (OSError,sqlite3.Error):
                            original=None
                        if original:
                            ref.original_source="本会话已核验原图"
                    # The Weixin file writer can finish after WGC shows the
                    # preview. Wait only on this job and only for a fresh photo.
                    for pause in (.12,.18,.24):
                        if (original or ref.original or ref.kind!="image" or
                                self.clock()-ref.at>=2.5 or not valid() or c.weixin_folder is not bound):
                            break
                        if c.stop.wait(pause) or not valid():
                            return
                        if ref.original:
                            break
                        original=bound.original(ref.thumbnail,since)
                else:
                    original=media.local_original(self.live,c.target.id,ref,since,directory=folder)
                if original:
                    with self.lock:
                        if c.media_folder==folder and c.weixin_folder is bound and valid():
                            if pinned_ref and c.reference is not ref and not ref.original:
                                ref.original=original
                                c.stats["originals"]+=1
                            else:
                                self._attach_matched(c,ref,original)
                if (not ref.original and ref.kind=="image" and valid()
                        and (bound or (not folder and getattr(c.target,"selected",False)))
                        and isinstance(c.target,capture.Target) and capture.has_binding(c.target)):
                    report("正在从微信取原图")
                    self.viewer_original(c,ref,bound,job)
                    if (not ref.original and valid() and current[1]!=media.MEDIA
                            and ref.native_id.startswith("photo:") and not job.held_reply and not job.order):
                        turn["previewOnly"]=True
                        turn["originalPhase"]="原图暂不可用，使用本条图片理解文字需求"
                    elif not ref.original and valid():
                        with self.lock:
                            if not ref.original and valid():
                                owner="dm" if c.kind=="dm" else ref.speaker
                                if (owner and current[1]!=media.MEDIA and c.owns_reference(ref)
                                        and not job.order and not job.held_reply):
                                    self.end_photo_wait(c,owner)
                                    now=self.clock()
                                    c.waiting_references[owner]=WaitingPhoto(current,now+60,now+600,reference=ref,
                                                                            context_before=job.context_before)
                                    report("等待微信原图写入")
                                else:
                                    report("微信原图未就绪")
                                return
            if not valid():
                return
            if ref and ref.original:
                self.index_original(c,ref)
            data=None
            if ref and not reuse:
                data=(ref.original or sample) if sticker else ref.data
            if data and c.kind=="group" and not media.group_visual_allowed(data,self.ocr()):
                data=None
                with self.lock:
                    if valid():
                        c.stats["local_only_images"]+=1
            if not valid():
                return
            inputs={}
            if sticker and (data or reuse or bare):
                inputs["visual_kind"]=turn["visionKind"]=ref.kind
                if remembered is not None and (data or reuse):
                    inputs["sticker_memory"]=remembered
            if reuse:
                report("已匹配本地表情")
            if data:
                with self.lock:
                    if not sticker:
                        c.stats["original_inputs" if ref.original else "preview_inputs"]+=1
                    turn["visionKind"]=ref.kind
                    turn["visionSource"]=(ref.original_source or "原图") if ref.original else "窗口预览"
                    if ref.original:
                        turn["originalPhase"]="已取得微信原图" if ref.original_source else "已匹配原图"
                report("识别图片与表情")
                inputs.update(image=data,visual_kind=ref.kind)
                if turn.get("previewOnly") and not ref.original:
                    inputs["preview_only"]=True
                if ref.portrait_asset is not None:
                    inputs["portrait_reference"]=ref.portrait_asset
            if manuscript_quote or job.files:
                report("读取微信附件")
                documents=[document] if manuscript_quote else read_documents(c.weixin_folder,job.files,valid)
                with self.lock:
                    if not valid():
                        return
                    inputs["attachments"]=documents
                    turn.update(file_evidence(documents))
                    c.stats["attachments_read"]+=turn["attachmentsRead"]
                    c.stats["attachments_missing"]+=len(documents)-turn["attachmentsRead"]
            history=[(s,t) for s,t in send.content(rows[:-1]) if t!=media.MEDIA][-5:] if c.kind=="dm" else []
            memories=[]
            roles=[]
            speaker="dm" if c.kind=="dm" else (current[3] if len(current)>3 else None)
            with self.lock:
                image_owner=None if job.order else speaker
                preceding=c.previous_image(image_owner,self.clock())
                overlap=preceding if preceding and (not preceding.turn.get("imageClicks")
                         or preceding.turn.get("imageError")=="ECHO_UNCONFIRMED") else None
                if overlap:
                    inputs["image_task"]=dict(request=preceding.text,status=preceding.status)
                project=c.projects.get(speaker,{}) if speaker else {}
                inputs["received_at"]=job.received_at
                if job.context_before is not None:
                    inputs["context_before"]=job.context_before
                if c.kind=="dm":
                    inputs["can_delegate"]=not job.held_reply and self.owner_group(c) is not None
                if (job.speaker or job.order) and c.kind=="group":
                    history=list(job.history)
                    inputs["same_speaker"]=True
                    if job.speaker and not job.proactive:
                        inputs["speaker"]=job.speaker
                if job.order:
                    inputs["group_order"]=job.order
                if job.group_batch:
                    inputs["group_batch"]=job.group_batch
            def accept_work():
                nonlocal expires
                expires=max(expires,self.clock()+285)
                # A later sticker belongs to its own turn. Only an undecided
                # caption can be paired again when new media arrives.
                job.pending_caption=job.bare_reference=None
                if c.image_request and c.image_request[0] is current and c.image_request[1]=="pending":
                    c.image_request=None
                if not job.picture:
                    turn["writingTask"]=True
            def context(details):
                with self.lock:
                    if valid():
                        if details.get("delivery")=="image":
                            turn["delivery"]="image"
                            accept_work()
                        if details.get("writingTask"):
                            accept_work()
                            report("正在写稿")
                        if "ragMs" in details or "modelMs" in details:
                            details=dict(details)
                            for key in ("ragMs","modelMs"):
                                if key in details:
                                    job.timing(**{key:turn.get("latency",{}).get(key,0)+details.pop(key)})
                        memory=details.get("stickerMemory")
                        if memory and memory!=turn.get("stickerMemory"):
                            if remembered and memory in ("hit","learned"):
                                ref.sticker_key=remembered[0]
                            if memory=="hit":
                                c.stats["sticker_hits"]+=1
                                turn.pop("visionSource",None)
                            elif memory=="learned":
                                c.stats["sticker_learned"]+=1
                        if details.get("modelRoute")=="codex":
                            report("Codex CLI 接管中")
                        for field in ("codexMs","codexTokens"):
                            if field in details:
                                details[field]+=turn.get(field,0)
                        turn.update(details)
            def usage(model,counts):
                with self.lock:
                    if not valid():
                        return
                    if turn.get("modelRoute")!="codex":
                        turn["model"]=model
                    for name,key in (("inputTokens","input_tokens"),("outputTokens","output_tokens"),("cachedTokens","cached_tokens")):
                        if key in counts:
                            turn[name]=turn.get(name,0)+counts[key]
            def use_role(role):
                with self.lock:
                    if valid():
                        accept_work()
                        roles.append(role)
                        turn.update(role=role,phase="创作中")
                        c.stats["director_uses" if role=="导演" else "writer_uses"]+=1
                        report(role+" · 正在创作")
            def ask():
                with usage_turn(self.usage,c.target,job,active=valid):
                    return self.brain.reply(c.target.id,c.kind,latest,history,valid,on_retrieval=retrieved,
                                            on_memory=memories.append,on_role=use_role,project=project,
                                            on_context=context,on_usage=usage,cache_key=c.cache_key,**inputs)
            answer=ask()
            if sticker and data and turn.get("stickerMemory")!="hit":
                with self.lock:
                    c.stats["sticker_inputs"]+=1
                    c.stats["original_inputs" if ref.original else "preview_inputs"]+=1
            if (isinstance(answer,media.ModelAction) and answer.action in ("wait","edit")
                    and answer.portrait is None and not ref and not job.order and not job.held_reply and current[1]!=media.MEDIA
                    and speaker and valid()):
                with self.lock:
                    wait=c.waiting_references.get(speaker)
                    pending=job.prior_reference
                prior=pending if pending else self.prior_original(c,speaker)
                if pending and not pending.original:
                    if wait and wait.reference is pending:
                        report("等待引用原图" if pending.native_id.startswith("quote:") else "等待微信原图写入")
                        return
                    prior=None
                if (prior and valid() and (c.kind!="group" or media.group_visual_allowed(prior.original,self.ocr()))):
                    with self.lock:
                        if not valid():
                            return
                        ref=job.visual_reference=prior
                        data=prior.original
                        c.stats["original_inputs"]+=1
                        c.stats["reference_index_hits"]+=1
                        turn.update(visionKind="image",visionSource=prior.original_source,
                                    originalPhase="已读取同一发言人的上下文原图")
                    inputs.update(image=data,visual_kind="image",context_photo=True)
                    if prior.portrait_asset is not None:
                        inputs["portrait_reference"]=prior.portrait_asset
                    report("读取上下文原图")
                    answer=ask()
            if (isinstance(answer,media.ModelAction) and answer.action=="skip" and job.order
                    and "group_order" not in inputs and valid()):
                inputs["group_order"]=job.order
                answer=ask()
            if isinstance(answer,media.ModelAction) and answer.portrait is not None:
                # A portrait belongs to the identity library, never to the speaker's photo history.
                data=answer.portrait.data if answer.action=="edit" else None
                ref=job.visual_reference=None
            with self.lock:
                if not valid():
                    return
                job.pending_caption=None
                if job.held_reply and c.seq!=seq and isinstance(answer,str):
                    report("最新私聊已变化")
                    return
                if c.seq==seq and c.turn is turn:
                    c.image_request=None
                if answer:
                    c.stats["model_decisions"]+=1
                    if data and turn.get("stickerMemory")!="hit":
                        c.stats["vision"]+=1
                    if turn.get("visionKind") in ("sticker","animated"):
                        c.stats["sticker_decisions"]+=1
                if isinstance(answer,GroupCommand):
                    if c.kind=="dm" and inputs.get("can_delegate"):
                        self.delegate_group(c,job,answer)
                    else:
                        report("此窗口不能委派群聊")
                    return
                if isinstance(answer,media.ModelAction):
                    mode=answer.action
                    if (mode=="edit" and inputs.get("preview_only") and ref and not answer.portrait):
                        if not ref.original:
                            if speaker and valid():
                                self.end_photo_wait(c,speaker)
                                now=self.clock()
                                c.waiting_references[speaker]=WaitingPhoto(current,now+60,now+600,reference=ref,
                                                                          context_before=job.context_before)
                            report("等待微信原图写入")
                            return
                        data=ref.original
                    if mode=="skip":
                        c.stats["ambient"]+=1
                        if turn.get("visionKind") in ("sticker","animated"):
                            c.stats["sticker_skips"]+=1
                        report("已合并重复回复" if turn.get("repeatedBody") else "模型选择不接话")
                        self.transfer_status(job,"群聊模型选择不接话")
                        return
                    if mode=="wait" or (mode=="edit" and not data):
                        if speaker and current[1]!=media.MEDIA:
                            self.end_photo_wait(c,speaker)
                            now=self.clock()
                            c.waiting_references[speaker]=WaitingPhoto(current,now+60,now+600,answer.reply)
                        if c.seq==seq and c.turn is turn:
                            c.image_request=(current,"wait",self.clock()+600)
                        report("等待对应参考图")
                        self.transfer_status(job,"群聊等待对应参考图")
                        return
                if job.route_seq is not None and not job.order and c.seq!=seq and mode not in ("draw","edit","reuse"):
                    return
            if roles and isinstance(answer,str) and answer:
                from studio_roles import remember,validate_director
                if roles[-1]=="导演" and turn.get("isWork"):
                    context(validate_director(answer))
                with self.lock:
                    if not valid():
                        return
                    if turn.get("isWork"):
                        c.last_work=answer
                        if speaker:
                            c.projects[speaker]=remember(project,roles[-1],answer,turn)
                            if roles[-1]=="编剧" and c.kind=="group":
                                c.projects[speaker]["writerRequest"]=media.with_address(latest)
                        c.stats["works"]+=1
            if mode in ("draw","edit","reuse"):
                reference_id="MARIO-PORTRAIT" if answer.portrait is not None else ref.event_id if ref and mode=="edit" else ""
                # A first render may have finished while the follow-up was being
                # classified, or started while the two turns were reasoning in parallel.
                with self.lock:
                    if not valid():
                        return
                    newest=c.previous_image(image_owner,self.clock())
                    if newest is not preceding:
                        overlap=newest
                    if not overlap and image_owner:
                        c.image_runs.append(ImageRequest(image_owner,latest,turn,self.clock(),reference_id))
                if overlap:
                    report("核对同一发言人的作图进度")
                    with usage_turn(self.usage,c.target,job,active=valid):
                        relation=self.brain.image_relation(c.kind,overlap.text,latest,valid,
                            new_reference=bool(reference_id and reference_id!=overlap.reference),
                            previous_status=overlap.status,
                            cache_key=c.cache_key,on_usage=usage,on_context=context)
                    with self.lock:
                        if not valid():
                            return
                        if relation!="new":
                            turn.pop("delivery",None)
                            turn.pop("imageTool",None)
                            if relation=="same":
                                c.stats["image_followups"]+=1
                                turn["providerStatus"]="image_followup"
                                report("沿用上次作图结果，未重复提交" if overlap.turn.get("imageError") else "已关联原作图任务")
                            else:
                                report("模型未确认新增作图需求")
                            return
                        c.image_runs.append(ImageRequest(image_owner,latest,turn,self.clock(),reference_id))
                with self.lock:
                    if not valid():
                        return
                    info=getattr(self.brain,"image_service",None)
                    turn.update(imageAction=mode,imageModel="" if mode=="reuse" else getattr(info,"model",""),
                                imagePhase="等待图片模型",imageAttempts=0,imageClicks=0,
                                imageEchoes=0,imagePreviews=0)
                    if turn.get("imageTool"):
                        c.stats["image_tools"]+=1
                    c.last_image=turn
                    report("图片排队中")
                    source=answer.portrait or (data if mode=="edit" else None)
                    self.images.submit(self.render_image,c,job,answer.prompt,source)
                return
        except UsageLimit as exc:
            with self.lock:
                if valid():
                    self.limit_reached(c,job,exc)
            return
        except Exception as exc:
            if valid():
                import traceback
                site=traceback.extract_tb(exc.__traceback__)[-1]
                turn["localErrorSite"]=f"{type(exc).__name__} · {Path(site.filename).name}:{site.lineno}"
                turn.setdefault("providerStatus","local_error")
                report("模型暂不可用")
                self.transfer_status(job,"群聊任务未完成")
                with self.lock:
                    if valid():
                        self.failed_image_plan(c,job)
            return
        with self.lock:
            if not valid():
                return
            if not answer:
                if (turn.get("connectionInterrupted") and not turn.get("modelReconnects")
                        and not turn.get("inputTokens") and not turn.get("toolSteps") and not roles
                        and not job.order and not job.ticket and not job.held_reply
                        and not job.picture and send.queued_visible(c.rows,job.request)):
                    turn["providerStatus"]="recovering"
                    report("Grok 连接中断，等待恢复")
                    return
                label={"provider_refusal":"Grok API 明确拒答","output_limit":"Grok 输出已达上限",
                       "empty_reply":"模型未返回文字",
                       "tls":"Grok TLS 连接异常",
                       "network":"Grok 网络异常","timeout":"Grok 请求超时","auth":"Grok 凭据不可用",
                       "quota_rate":"Grok 额度或频率受限","billing_required":"Grok 余额不足或本月消费已达上限",
                       "codex_unavailable":"Codex CLI 不可用","codex_auth":"Codex CLI 需要登录",
                       "codex_limit":"Codex 用量已达上限","codex_timeout":"Codex CLI 响应超时",
                       "codex_output":"Codex CLI 未返回有效结果",
                       "permission_denied":"Grok API 权限不足","provider_error":"Grok API 返回异常",
                       "tool_call_limit":"本轮工具调用已达上限","local_error":"本地请求处理异常"}.get(
                       turn.get("providerStatus"),"本次未生成回复")
                report(label)
                self.transfer_status(job,"群聊 · "+label)
                self.failed_image_plan(c,job)
                return
            memory=memories[0] if memories else None
            if manuscript(answer,turn):
                c.last_work=answer
                turn.update(delivery="markdown",fileBytes=len(answer.encode("utf-8")))
            self.complete_job(c,job,answer,memory,max(expires,self.clock()+90))

    def limit_reached(self,c,job,exc):
        """End just this request without a retry, a send ticket or a chat message."""
        turn=job.turn
        turn.update(phase=exc.label,providerStatus="window_limit")
        if turn.get("imageAction"):
            turn.update(imagePhase=exc.label,imageError="WINDOW_LIMIT")
        job.finish_timing(time.perf_counter())
        c.group_jobs.pop(job,None)
        self.transfer_status(job,"群聊 · "+exc.label)
        if c.turn is turn:
            self.status(c,exc.label)

    def complete_job(self,c,job,answer,memory,expires):
        c.stats["drafts"]+=1
        job.turn["phase"]="等待发送"
        job.result=(answer,memory,expires)
        job.ready_at=time.perf_counter()
        c.group_jobs.pop(job,None)
        c.group_jobs[job]=job
        self.promote_group_job(c)

    def failed_image_plan(self,c,job):
        turn=job.turn
        route=turn.get("assetRoute","").removeprefix("director_")
        if route not in ("draw","edit") or not job.picture or turn.get("imageAction") or turn.get("imageError"):
            return
        code="PROVIDER_REFUSAL" if turn.get("providerStatus")=="provider_refusal" else "GENERATION_FAILED"
        error=ImageFailure(code)
        turn.update(imageError=code,imagePhase=error.label)
        c.last_image=turn
        c.stats["image_failed"]+=1
        self.image_failure(c,error,turn,job.held_reply or uuid.uuid4().hex,stage="grok")

    def image_failure(self,c,error,turn,ticket,*,at=None,stage="openlux"):
        """Complete a failed render with one local text ticket, never a second render."""
        action=turn.get("imageAction") or turn.get("assetRoute","").removeprefix("director_")
        message=failure_message(error.code,action)
        info=dict(at=at or time.time(),stage=stage,code=error.code,http=error.http,action=action,
                  attempts=turn.get("imageAttempts",0),clicks=turn.get("imageClicks",0),feedback="none")
        if error.code=="CANCELLED":
            return False
        if c.stop.is_set() or c.read_only:
            return False
        if not message or not self.receipts:
            c.last_image_failure=info
            return False
        try:
            reference=self.receipts.reserve(c.target.id,"notice-"+ticket,image_failure=info)
        except sqlite3.IntegrityError:
            return False
        except sqlite3.Error:
            info["feedback"]="held"
            c.last_image_failure=info
            return False
        info["feedback"]="pending"
        c.last_image_failure=info
        notice=GroupJob(c.rows[-1] if c.rows else (),dict(source="图片任务反馈",role="",delivery="text"),
                        ticket=reference,feedback=info,mentioned=True)
        self.complete_job(c,notice,message,None,self.clock()+155)
        return True

    def render_image(self,c,job,prompt,reference):
        """An accepted picture owns its input and render slot until completion."""
        turn=job.turn
        mode=turn["imageAction"]
        portrait=reference if isinstance(reference,media.Portrait) else None
        if portrait:
            reference=portrait.data
        ticket="generated-image-"+(job.held_reply or uuid.uuid4().hex)
        sid=c.target.id
        started=time.perf_counter()
        def active():
            return (not c.stop.is_set() and not c.read_only and job in c.group_jobs
                    and (not job.owner or not job.owner.stop.is_set()))
        def submitted(model):
            with self.lock:
                if active():
                    turn.update(imageModel=model,imageAttempts=1,imagePhase="已提交图片模型")
                    c.stats["image_requests"]+=1
        def dimensions(details):
            with self.lock:
                if active():
                    turn.update(details)
        with self.lock:
            if not active():
                return
            if mode=="reuse":
                turn.update(phase="取回已有肖像",imagePhase="复用成图")
            else:
                turn.update(phase="Image 2.6 · 参考图编辑中" if mode=="edit" else "Image 2.6 · 生图中",
                            imagePhase="核对图片服务")
            if c.turn is turn:
                self.status(c,turn["phase"])
        try:
            if mode=="edit" and reference:
                ref=job.visual_reference
                if ref and ref.original and ref.original is not reference:
                    # A full-resolution match may finish during Grok's skill pass.
                    if c.kind!="group" or media.group_visual_allowed(ref.original,self.ocr()):
                        reference=ref.original
                turn["editSource"]=("知识库 · 本人角色板" if turn.get("portraitUsed") else
                                    (ref.original_source or "原图") if ref and reference is ref.original else "窗口预览")
                if ref and ref.original and reference is ref.original and self.receipts and active():
                    from PIL import Image
                    from io import BytesIO
                    with Image.open(BytesIO(reference)) as original:
                        ext=(original.format or "jpg").lower()
                    key="reference-"+ticket
                    path=self.receipts.stage_file(sid,key,reference,turn,"参考图."+ext)
                    if path:
                        self.receipts.cache_phase(sid,key,"DONE")
            job.visual_reference=None
            source=media.still_image(reference) if mode=="edit" else None
            options={"size":turn["imageSize"]} if turn.get("imageSize") else {}
            if mode=="reuse" and portrait:
                answer=media.ImageDraft(portrait.data,"reuse")
            else:
                with usage_turn(self.usage,c.target,job,active=active):
                    answer=self.brain.render(c.kind,prompt,mode,active,source,on_request=submitted,on_context=dimensions,**options)
            if not isinstance(answer,media.ImageDraft):
                raise ImageFailure("INVALID_OUTPUT")
        except UsageLimit as exc:
            with self.lock:
                if active():
                    self.limit_reached(c,job,exc)
            return
        except Exception as exc:
            error=exc if isinstance(exc,ImageFailure) else ImageFailure("MODEL_ERROR")
            with self.lock:
                if active():
                    turn.update(phase=error.label,imagePhase=error.label,imageError=error.code,
                                imageMs=round((time.perf_counter()-started)*1000))
                    job.timing(imageMs=turn["imageMs"])
                    job.finish_timing(time.perf_counter())
                    c.stats["image_failed"]+=1
                    c.group_jobs.pop(job,None)
                    self.transfer_status(job,"群聊 · "+error.label)
                    if c.turn is turn:
                        self.status(c,error.label)
                    self.image_failure(c,error,turn,ticket)
            return
        if not active() or not self.receipts:
            return
        self.receipts.stage_file(sid,ticket,answer.data,turn)
        if portrait and mode=="edit" and active():
            try:
                asset=self.brain.save_portrait(sid,portrait.data,portrait.scene,portrait.pose,answer.data)
                if asset:
                    dimensions(dict(portraitAsset=asset,portraitScope="本窗口"))
            except (sqlite3.Error,ImageFailure):
                dimensions(dict(portraitIndexError=True))
        with self.lock:
            if not active():
                self.receipts.cache_phase(sid,ticket,"CANCELLED")
                return
            try:
                if job.held_reply:
                    if not self.receipts.resume_untouched(job.held_reply,sid,delivery="image"):
                        c.group_jobs.pop(job,None)
                        self.receipts.cache_phase(sid,ticket,"CANCELLED")
                        self.status(c,"此私聊票据已处理")
                        return
                else:
                    self.receipts.reserve(sid,ticket)
            except sqlite3.Error:
                c.group_jobs.pop(job,None)
                self.receipts.cache_phase(sid,ticket,"HELD")
                turn.update(imagePhase="图片已生成，发送票据不可用",imageError="RECEIPT_FAILED")
                self.status(c,turn["imagePhase"])
                self.transfer_status(job,turn["imagePhase"])
                return
            job.ticket=ticket
            turn.update(imagePhase="已复用成图" if mode=="reuse" else "已出图",imageBytes=len(answer.data),
                        imageMs=round((time.perf_counter()-started)*1000))
            job.timing(imageMs=turn["imageMs"])
            c.stats["portrait_reused" if mode=="reuse" else "generated"]+=1
            c.stats["edits"]+=int(mode=="edit")
            self.complete_job(c,job,answer,None,self.clock()+900)

    def direct(self,sid,text,reference,*,prefix=0,input_tick=None,kind="dm",work=None,staged=False):
        """One explicit message to an already writable binding, with a unique receipt."""
        with self.lock:
            c=self.channels.get(sid)
            if (not c or self.receipts is None or c.read_only or c.kind!=kind
                    or kind not in ("dm","group") or (kind=="group" and (prefix or len(c.rows or ())<2))
                    or c.group_jobs or c.reasoning()
                    or c.stop.is_set() or not c.baseline or c.header_missing_at is not None or c.writing or c.ready
                    or not c.rows or not reference or not text.strip()):
                return False
            if work:
                if (kind!="dm" or prefix or not c.can_send_image() or not capture.verify(c.target)
                        or not reference.startswith("markdown-")):
                    return False
                if staged:
                    if not self.receipts.resume_untouched(reference,sid):
                        return False
                    c.continuation=(reference,0,None,0)
                c.last_work=text
                c.projects["dm"]={key:work[key] for key in ("编剧","导演","style") if work.get(key)}
                c.turn=dict(work.get("turn",{}),phase="文件待核验",delivery="markdown",fileBytes=len(text.encode("utf-8")))
            elif c.rows[-1][0]!="left" or reference.startswith(("mario-work-","markdown-")):
                return False
            elif staged:
                if kind!="dm" or prefix or not self.receipts.resume_untouched(reference,sid):
                    return False
                c.continuation=(reference,0,None,0)
                c.turn=dict(phase="核对原草稿",delivery="text")
            c.seq+=1
            c.ready=(c.seq,c.rows,text,self.clock()+90,reference,prefix,input_tick,staged)
            self.send_event.set()
            self.status(c,"主动私聊待核验" if kind=="dm" else "群聊消息待核验")
            return True

    def send_local_image(self,sid,ticket,data,*,resume_untouched=False,staged=False):
        """Reserve before acknowledging the explicit per-window confirmation."""
        with self.lock:
            c=self.channels.get(sid)
            if not c or self.receipts is None or not c.can_send_image() or not capture.verify(c.target):
                return False
            if resume_untouched:
                if self.receipts.spool:
                    prior=self.receipts.spool.get(sid,ticket)
                    if prior and prior.read_bytes()!=data:
                        return False
                if not self.receipts.resume_untouched(ticket,sid,staged_picture=staged):
                    return False
                self.receipts.cache_phase(sid,ticket,"QUEUED")
            else:
                try:
                    self.receipts.reserve(sid,ticket)
                except sqlite3.IntegrityError:
                    return False
            c.seq+=1
            mode="staged" if resume_untouched and staged else "local"
            turn=dict(imageAction="local",imagePhase="本地图片待核验",imageBytes=len(data),
                      imagePreviews=0,imageClicks=0,imageEchoes=0)
            self.receipts.stage_file(sid,ticket,data,turn)
            job=GroupJob(c.rows[-1],turn,(media.ImageDraft(data,mode),None,self.clock()+900),
                         ticket=ticket,staged_image=mode=="staged")
            c.group_jobs[job]=job
            c.last_image=turn
            if not resume_untouched:
                c.stats["local_images"]+=1
            self.promote_group_job(c)
            return True

    def send_loop(self):
        while not self.closed.is_set():
            self.send_event.wait(.12)
            self.send_event.clear()
            if self.closed.is_set():
                break
            with self.lock:
                for channel in self.channels.values():
                    self._expire_media(channel)
                    self.photo_followups(channel)
                    if channel.header_missing_at is not None and self.clock()-channel.header_missing_at>=12:
                        self.reset(channel,"等待标题或文字核验")
                    if channel.group_jobs:
                        self.promote_group_job(channel)
                waiting=sorted((c for c in self.channels.values() if c.ready),
                               key=lambda c:(not c.resume_own,not isinstance(c.ready[2],media.ImageDraft)))
                recovery=[c for c in self.channels.values() if c.check_draft_at is not None
                          and self.clock()>=c.check_draft_at and c.baseline and not c.read_only and
                          self.receipts is not None and not c.writing and not c.resume_own]
            for c in recovery:
                try:
                    with self.native_io:
                        self.recover_editor(c)
                except (OSError,sqlite3.Error,send.Hold):
                    c.check_draft_at=self.clock()+2
            for c in waiting:
                try:
                    with self.native_io:
                        self.attempt(c)
                except Exception:
                    self.status(c,"已停止本次发送")

    def recover_editor(self,c):
        """Retire an unclicked draft when its request expired or was superseded."""
        from studio_text_outbox import remove_recorded_text
        with self.lock:
            if c.stop.is_set() or c.read_only or not self.receipts or c.writing or c.resume_own:
                return
            target=c.target
            c.check_draft_at=None
            if not isinstance(target,capture.Target) or not capture.has_binding(target):
                return
            path=self.receipts.path
        entry=journal.lookup(path,target)
        if not entry or entry[1]=="QUEUED":
            return
        ticket,phase,value=entry
        def valid():
            return (not c.stop.is_set() and not c.read_only and c.target==target and c.baseline
                    and not c.writing and c.header_missing_at is None and capture.verify(target))
        result=remove_recorded_text(target,value,valid)
        if result is None:
            c.check_draft_at=self.clock()+1.5
            return
        journal.forget(path,ticket)
        if result:
            with self.lock:
                c.stats["retired_drafts"]+=1
                c.editor_occupied=False
                if not c.ready and not c.reasoning():
                    self.status(c,"已移出本轮过期草稿，未发送")

    def attempt(self,c):
        with self.lock:
            pending=c.continuation
            check=bool(pending and c.waiting_editor and c.ready and not c.stop.is_set()
                       and not c.read_only and c.header_missing_at is None
                       and pending[3]<=self.clock()<c.ready[3])
        if check:
            from studio_fields import occupied
            busy=occupied(c.target)
            with self.lock:
                if c.continuation is not pending or c.stop.is_set():
                    return
                if busy is not None:
                    c.editor_occupied=busy
                if busy:
                    c.continuation=(*pending[:3],self.clock()+1.5)
                    return
                c.waiting_editor=False
        with self.lock:
            if not c.ready or c.stop.is_set() or c.header_missing_at is not None:
                return
            work=c.ready
            memory=c.draft_memory
            job=c.staged_job
            timed_job=job
            seq,rows,text,deadline,*direct=work
            if self.clock()>=deadline or c.seq!=seq:
                expired_label="回复已过期"
                if c.waiting_editor:
                    expired_label="已有草稿，回复已过期，未点击"
                    c.stats["expired"]+=1
                self.discard(c)
                if job:
                    job.turn["phase"]=expired_label
                self.status(c,expired_label)
                self.transfer_status(job,"群聊 · "+expired_label)
                return
            if self.receipts is None or c.read_only:
                self.discard(c)
                return
            continuation=c.continuation
            if continuation and self.clock()<continuation[3]:
                return
            directed=getattr(self.transport,"background",False)
            peer=None
            if directed and c.target.id in self.channels:
                foreground=win32gui.GetForegroundWindow()
                peer=next((p for p in self.channels.values() if p is not c and p.target.hwnd==foreground
                           and not p.read_only and p.baseline and not p.stop.is_set() and not p.writing
                           and p.header_missing_at is None and p.target.pid==c.target.pid),None)
            picture=isinstance(text,media.ImageDraft)
            turn=job.turn if job else c.turn
            markdown=not picture and turn.get("delivery")=="markdown" and (not direct or direct[0].startswith("markdown-"))
            if (c.kind=="group" and job and job.speaker and not (continuation or direct or job.ticket
                    or job.order or picture or markdown or job.held_reply) and c.last_group_text):
                at,speaker,body=c.last_group_text
                if job.recognized_at<=at and speaker==job.speaker and body and reply_body(text)==body:
                    self.discard(c)
                    c.group_jobs.pop(job,None)
                    c.stats["joined_text_replies"]+=1
                    turn.update(phase="已合并重复回复",repeatedBody=True)
                    self.status(c,"已合并重复回复")
                    return
            from studio_text_outbox import needs_full_check, needs_native_editor
            direct_text=not (picture or markdown)
            ready=window_ready(c.target,peer.target if peer else None,direct_text=direct_text) if directed else in_foreground(c.target)
            document=not (picture or markdown) and (needs_full_check(text) or c.kind=="group")
            if not ready or not send.idle(background=directed and not picture and not markdown and peer is None and not in_foreground(c.target)):
                self.status(c,"等待窗口空闲" if directed else "等待前台空闲",False)
                return
            if job:
                if job.held_reply and not picture and (not c.rows or c.rows[-1][:2]!=job.request[:2]):
                    self.discard(c)
                    c.group_jobs.pop(job,None)
                    self.status(c,"最新私聊已变化")
                    return
                if job.owner and self.owner_group(job.owner) is not c:
                    self.discard(c)
                    c.group_jobs.pop(job,None)
                    self.transfer_status(job,"群聊授权或窗口已变化")
                    return
                if not picture and not job.proactive and job.route_seq is None and not self.queued_source(c,job):
                    self.discard(c)
                    self.status(c,"原请求已变化")
                    return
                c.group_jobs.pop(job,None)
                if not picture and not job.order and job.route_seq is not None:
                    job=None
            resume_own=c.resume_own
            c.resume_own=False
            c.ready=c.continuation=None
            c.waiting_editor=False
            c.staged_job=None
            try:
                if job and job.ticket and (picture or (job.feedback is not None and not continuation)
                        or job.waiting_source_seq is not None or job.waiting_native):
                    ticket,prefix,tick=job.ticket,0,None
                    job.waiting_source_seq=None
                    job.waiting_native=False
                elif continuation:
                    ticket,prefix,tick,_=continuation
                elif job and job.held_reply:
                    ticket,prefix,tick=job.held_reply,0,None
                    delivery="image" if picture else "markdown" if markdown else ""
                    if not self.receipts.resume_untouched(ticket,c.target.id,delivery=delivery):
                        self.status(c,"此私聊票据已处理")
                        return
                    if delivery:
                        ticket=("generated-image-" if picture else "markdown-")+ticket
                elif direct and direct[1]:
                    ticket=direct[0]
                    prefix,tick=direct[1:3]
                    if not self.receipts.resume_untouched(ticket,c.target.id):
                        self.status(c,"本次消息不可继续，保留草稿")
                        return
                else:
                    prefix,tick=0,None
                    reference=direct[0] if direct else ("generated-image-"+uuid.uuid4().hex if picture else
                                                        "markdown-"+uuid.uuid4().hex if markdown else None)
                    ticket=self.receipts.reserve(c.target.id,reference)
            except sqlite3.IntegrityError:
                self.status(c,"本次主动消息已有票据，不重发")
                return
            c.observed_right.clear()
            send_started=time.perf_counter()
            if timed_job and timed_job.ready_at is not None:
                elapsed=round((send_started-timed_job.ready_at)*1000)
                timed_job.timing(queueMs=max(0,elapsed-turn.get("latency",{}).get("sendMs",0)))
            c.writing=True
            c.writing_job=job
            c.writing_image=picture or markdown
            c.writing_text=document
            c.turn=turn
            source_ids=dict(c.native_ids) if job and job.request_native_id else {}
            if turn:
                turn["phase"]="核对文件" if markdown else "核对草稿"
            self.status(c,"核对文件" if markdown else "核对草稿")
        armed=False
        confirmed_id=None
        def valid():
            pinned=job and c.baseline and (picture or job.feedback is not None or self.queued_source(c,job))
            if not armed and job and job.mentioned and job.request_native_id and not job.proactive and not pinned:
                return False
            if job and job.reminder and not armed:
                if (not any(w is job.reminder for w in c.waiting_references.values()) or
                        (job.reminder.reference and job.reminder.reference.original)):
                    return False
            return not c.stop.is_set() and (armed or (c.header_missing_at is None and (c.seq==seq or pinned)
                and (not job or not job.owner or not job.owner.stop.is_set())
                and self.clock()<deadline and (peer is None or (not peer.stop.is_set() and peer.baseline
                and peer.header_missing_at is None and not peer.read_only))))
        def arm():
            nonlocal armed
            with self.lock:
                if armed or not valid():
                    return False
                armed=self.receipts.advance(ticket,"QUEUED","ARMED")
                if armed and c.kind=="group" and not (picture or markdown):
                    c.armed_text=getattr(desktop,"final_text",text)
                return armed
        try:
            desktop=self.transport(c.target,valid,self.ocr())
            if isinstance(desktop,WindowWriter):
                desktop.direct_text=direct_text
                desktop.frame_source=c.frame_source
                desktop.peer_source=peer.frame_source if peer else None
            if job and job.proactive and not picture:
                desktop.local_work=True
            elif job and not picture:
                desktop.request_row=job.request
                desktop.request_native_id=job.request_native_id
                desktop.source_ids=source_ids
                if not (markdown or picture or job.order):
                    def collect(value):
                        with self.lock:
                            if not valid() or armed:
                                return ""
                            parts=[]
                            for other in list(c.group_jobs):
                                if not other.result or other.order or other.ticket:
                                    continue
                                reply,_,expires=other.result
                                if (other.speaker!=job.speaker or not isinstance(reply,str)
                                        or other.turn.get("delivery")=="markdown" or self.clock()>=expires
                                        or not self.queued_source(c,other)):
                                    continue
                                if (needs_native_editor(reply) and (not getattr(desktop,"active_at_start",False)
                                        or getattr(desktop,"editor_source",None)=="visual")):
                                    continue
                                if len(value)+sum(map(len,parts))+len(reply)>460:
                                    break
                                del c.group_jobs[other]
                                if reply_body(reply) not in {reply_body(p) for p in (value,*parts)}:
                                    parts.append(reply)
                            if not parts:
                                return ""
                            c.stats["merged"]+=len(parts)
                            turn["merged"]=turn.get("merged",0)+len(parts)
                            return "\n"+"\n".join(parts)
                    desktop.collect=collect
            if peer is not None:
                desktop.peer=peer.target
            if prefix:
                desktop.resume_prefix=prefix
                desktop.resume_tick=tick
            if markdown:
                from studio_markdown_outbox import deliver_markdown
                desktop.local_work=bool(direct or (job and job.proactive))
                staged=bool(direct and len(direct)>3 and direct[3])
                try:
                    if staged or (continuation and turn.get("fileName")):
                        name=turn.get("fileName","")
                        if not name or Path(name).name!=name or not name.endswith(".md"):
                            raise OSError("invalid_document")
                        path=Path(__file__).resolve().parent/"studio_artwork"/"交付"/name
                    else:
                        path=save_manuscript(text)
                    if path.read_bytes()!=text.encode("utf-8"):
                        raise OSError("document_changed")
                    turn.update(fileBytes=path.stat().st_size,fileName=path.name)
                    path=self.receipts.stage_file(c.target.id,ticket,text.encode("utf-8"),turn,path.name) or path
                    with self.lock:
                        c.expected_file=(path.name,self.clock()+25)
                    phase,label=deliver_markdown(desktop,rows,path,arm,staged=staged)
                except OSError:
                    phase,label="HELD","文件未就绪，原稿可下载"
            elif picture:
                from studio_image_outbox import deliver_image
                # A bound picture checks the current transcript afresh, even after
                # its original bubble has scrolled out of this exact window.
                desktop.local_image=bool(job) or text.mode in ("local","staged")
                desktop.bound_picture=bool(job)
                desktop.resume_image_preview=bool(job and job.staged_image) or text.mode=="staged"
                data=text.data
                try:
                    path=self.receipts.spool.get(c.target.id,ticket) if self.receipts.spool else None
                    if path:
                        stored=path.read_bytes()
                        if stored==data:
                            data=stored
                            turn["cacheStatus"]="已从本地暂存读取"
                        else:
                            turn["cacheStatus"]="暂存文件已变化，使用本轮原稿"
                except (OSError,ValueError,sqlite3.Error):
                    turn["cacheStatus"]="暂存读取失败，使用本轮原稿"
                phase,label=deliver_image(desktop,rows,data,arm)
            else:
                desktop.resume_document=bool(direct and len(direct)>3 and direct[3])
                desktop.empty_writes=turn.get("emptyWrites",0) if continuation else 0
                desktop.after_viewer=bool(turn.get("visionSource")=="微信查看器 · RWTemp" or
                                          (job and job.reminder and job.reminder.reference))
                if isinstance(desktop,WindowWriter) and isinstance(c.target,capture.Target):
                    desktop.remember_text=lambda value:journal.remember(
                        self.receipts.path,desktop.target,ticket,value,
                        verified_empty=getattr(desktop,"verified_empty",False))
                    if resume_own:
                        record=journal.lookup(self.receipts.path,desktop.target)
                        if record and record[:2]==(ticket,"QUEUED") and record[2] and text.startswith(record[2]):
                            desktop.resume_owned=desktop.owned_text=record[2]
                            desktop.persisted_text=True
                            if direct and c.kind=="group" and turn.get("source")=="主人委派":
                                desktop.local_work=True
                        else:
                            self.receipts.advance(ticket,"QUEUED","HELD")
                            if job and job.feedback is not None:
                                job.feedback["feedback"]="held"
                            c.check_draft_at=0
                            self.status(c,"未发原稿已变化，未重写")
                            return
                phase,label=send.deliver(desktop,rows,text,False,arm)
                text=getattr(desktop,"final_text",text)
                document=bool(document or getattr(desktop,"text_mode",False))
                if getattr(desktop,"released_text",False):
                    label="发送前内容变化，已撤回本轮未发草稿"
            if not armed and phase=="CONFIRMED":
                phase,label="HELD","无有效发送票据"
            if armed and phase!="CONFIRMED":
                phase,label="UNKNOWN","回显未确认，不重发"
                if document and getattr(desktop,"partial_frames",0)>=2:
                    label="本机已见部分正文，全文回显未确认，不重发"
            with self.lock:
                if timed_job and timed_job.ready_at is not None:
                    elapsed=round((time.perf_counter()-send_started)*1000)
                    timed_job.timing(sendMs=turn.get("latency",{}).get("sendMs",0)+elapsed)
                if turn:
                    turn.update(phase=label,clicks=turn.get("clicks",0)+getattr(desktop,"click_count",0),
                                fullCopies=getattr(desktop,"full_copies",0),
                                visibleEchoChars=getattr(desktop,"visible_echo_chars",0))
                    if getattr(desktop,"editor_source",None):
                        turn.update(editorSource=desktop.editor_source)
                    if getattr(desktop,"recovered_text",False):
                        turn["draftRecovered"]=True
                    if getattr(desktop,"native_text_echo",False):
                        turn["textEchoSource"]="微信原生文字项与双帧画面"
                        c.stats["native_text_echoes"]+=1
                    if getattr(desktop,"native_reanchored",False):
                        turn["nativeReanchored"]=True
                        c.stats["native_reanchored"]+=1
                    if getattr(desktop,"empty_write",False):
                        turn["emptyWrites"]=desktop.empty_writes+1
                if markdown:
                    turn["fileEchoes"]=getattr(desktop,"echo_count",0)
                    c.stats["file_actions"]+=getattr(desktop,"click_count",0)
                    c.stats["file_previews"]+=getattr(desktop,"preview_count",0)
                    c.stats["file_echoes"]+=turn["fileEchoes"]
                    if (not armed and phase=="HELD" and not c.stop.is_set() and self.clock()<deadline
                            and c.seq==seq and not c.ready and not getattr(desktop,"click_count",0)
                            and label in ("保留另一窗口的草稿","等待窗口恢复空闲","检测到人工操作","前台变化，已中止输入")):
                        pasted=bool(staged or getattr(desktop,"markdown_paste_attempted",False))
                        c.ready=(seq,rows,text,deadline,ticket,0,None,pasted)
                        c.staged_job=job
                        c.continuation=(ticket,0,None,self.clock()+1.5)
                        c.stats["rechecks"]+=1
                        self.status(c,"等待原窗口复核文件")
                        return
                if document:
                    c.stats["full_copies"]+=getattr(desktop,"full_copies",0)
                    c.stats["visible_echo_chars"]+=getattr(desktop,"visible_echo_chars",0)
                    c.stats["partial_echo_frames"]+=getattr(desktop,"partial_frames",0)
                if getattr(desktop,"background",False):
                    c.stats["input_units"]+=desktop.sent_units
                    c.stats["preview_frames"]+=desktop.preview_count
                    c.stats["button_actions"]+=desktop.click_count
                    c.stats["echo_frames"]+=desktop.echo_count
                    c.stats["background"]+=int(not desktop.active_at_start and desktop.unchanged and phase=="CONFIRMED")
                    c.stats["focus_changed"]+=int(not desktop.unchanged)
                    if peer is not None and phase=="CONFIRMED":
                        c.stats["peer_confirmed"]+=1
                if picture:
                    if turn.get("imageAction"):
                        c.last_image=turn
                        turn.update(imageClicks=getattr(desktop,"click_count",0),
                                    imagePreviews=getattr(desktop,"preview_count",0),
                                    imageEchoes=getattr(desktop,"echo_count",0))
                        turn["imagePhase"]=label
                        if getattr(desktop,"native_image_echo",False):
                            turn["imageEchoSource"]="微信原生图片项与双帧画面"
                        if phase!="CONFIRMED":
                            turn["imageError"]="ECHO_UNCONFIRMED" if armed else "SEND_FAILED"
                    c.stats["image_actions"]+=getattr(desktop,"click_count",0)
                    c.stats["image_previews"]+=getattr(desktop,"preview_count",0)
                    c.stats["image_echoes"]+=getattr(desktop,"echo_count",0)
                    if (job and not armed and phase=="HELD" and not c.stop.is_set()
                            and self.clock()<deadline and not getattr(desktop,"click_count",0)):
                        job.ticket=ticket
                        job.staged_image |= bool(getattr(desktop,"image_paste_attempted",False))
                        job.retry_at=self.clock()+2
                        turn.pop("imageError",None)
                        turn["imagePhase"]="复核已粘贴图片" if job.staged_image else "等待原窗口可用"
                        c.group_jobs[job]=job
                        c.stats["image_rechecks"]+=1
                        self.status(c,label)
                        return
                if (not (picture or markdown) and not armed and phase=="HELD" and not c.stop.is_set()
                        and (c.seq==seq or self.retained_group_text(c,job,c.rows,text))
                        and self.clock()<deadline and not c.ready
                        and hasattr(desktop,"continuation")):
                    own=bool(not getattr(desktop,"recheck_chars",0)
                             and getattr(desktop,"persisted_text",False) and desktop.owned_text
                             and text.startswith(desktop.owned_text) and not desktop.input_pending)
                    retry=(0,None) if own else desktop.continuation(text)
                    if retry is not None:
                        if (job and job.result and getattr(desktop,"waiting_native",False)
                                and not own and not desktop.sent_units and not job.held_reply):
                            job.ticket=ticket
                            job.waiting_native=True
                            job.retry_at=self.clock()+1.5
                            c.group_jobs[job]=job
                            self.status(c,label)
                            return
                        mismatch=(label=="对话已变化" and job and c.kind=="group" and not own
                                  and not retry[0] and not job.proactive and job.result
                                  and not getattr(desktop,"typed",False))
                        if mismatch:
                            turn["sourceRechecks"]=turn.get("sourceRechecks",0)+1
                            c.reread_source=True
                            c.last_digest=None
                            if turn["sourceRechecks"]>=2:
                                # A fresh read can correct the anchors without changing
                                # the sequence. Yield the writer between full rechecks.
                                job.ticket=ticket
                                job.waiting_source_seq=c.seq
                                waits=(1.,3.,8.,20.)
                                job.retry_at=self.clock()+waits[min(turn["sourceRechecks"]-2,len(waits)-1)]
                                c.group_jobs[job]=job
                                c.stats["source_waits"]+=1
                                self.status(c,"原消息待重新定位")
                                return
                        c.ready=(c.seq,c.rows if c.seq!=seq else rows,text,deadline,*direct)
                        c.resume_own=own
                        c.staged_job=job
                        empty_write=getattr(desktop,"empty_write",False)
                        c.continuation=(ticket,*retry,self.clock()+(.12 if empty_write else .35 if mismatch else 1.5))
                        c.waiting_editor=not retry[0] and label=="保留现有草稿"
                        if c.waiting_editor:
                            c.editor_occupied=True
                            self.transfer_status(job,"群聊已有草稿，排队等待")
                        c.stats["rechecks"]+=1
                        if c.header_missing_at is not None:
                            self.status(c,"等待原窗口标题恢复")
                        elif getattr(desktop,"waiting_native",False):
                            self.status(c,label)
                        elif empty_write:
                            self.status(c,"微信输入框仍为空，正在重新定位")
                        elif retry[0] or own:
                            self.status(c,"正在复核原草稿")
                        else:
                            self.status(c,label if label in ("保留现有草稿","保留另一窗口的草稿","对话已变化","检测到人工操作","等待窗口恢复空闲") else "等待输入框空闲")
                        return
                if not self.receipts.advance(ticket,"ARMED" if armed else "QUEUED",phase):
                    if timed_job and timed_job.feedback is not None:
                        timed_job.feedback["feedback"]="unknown" if armed else "held"
                    return
                if timed_job and timed_job.feedback is not None:
                    timed_job.feedback["feedback"]=phase.lower() if phase in ("CONFIRMED","UNKNOWN") else "held"
                if picture:
                    if phase=="CONFIRMED":
                        c.last_image_failure={}
                    elif phase=="UNKNOWN":
                        c.last_image_failure=dict(at=time.time(),stage="send",code="ECHO_UNCONFIRMED",http=0,
                            action=turn.get("imageAction",""),attempts=turn.get("imageAttempts",0),
                            clicks=turn.get("imageClicks",0),feedback="none")
                    c.stats["image_confirmed"]+=int(phase=="CONFIRMED")
                    c.stats["image_unknown"]+=int(phase=="UNKNOWN")
                if markdown:
                    c.stats["file_confirmed"]+=int(phase=="CONFIRMED")
                if timed_job:
                    timed_job.finish_timing(time.perf_counter())
                if not armed and (resume_own or getattr(desktop,"persisted_text",False)):
                    c.check_draft_at=0
                c.stats[phase.lower()]+=1
                if c.kind=="group" and armed and phase in ("CONFIRMED","UNKNOWN"):
                    if (timed_job and timed_job.mention_until is not None
                            and c.pending_addresses.get(timed_job.speaker)==timed_job.mention_until):
                        del c.pending_addresses[timed_job.speaker]
                    c.group_reply_after=self.clock()+GROUP_REPLY_INTERVAL if self.group_cooldown else 0
                    if job and not (picture or markdown or job.order or job.proactive or turn.get("isWork")):
                        c.group_answered_through=max(c.group_answered_through,job.recognized_at)
                echo_id=getattr(desktop,"native_echo_id",None)
                if phase=="CONFIRMED" and echo_id and not picture and not markdown:
                    # UIA can advance before the old left bubble moves in WGC.
                    # A peer repeating our words has their own native item.
                    confirmed_id=echo_id
                    c.seen_text_ids.append((echo_id,text))
                    c.stats["bound_text_echoes"]+=1
                if phase=="CONFIRMED" and not picture and text not in c.observed_right:
                    if self.record_rows(c,[("right",text)]):
                        c.expected_echo=(text,self.clock()+12)
                outcome={"CONFIRMED":"群聊已确认回显","UNKNOWN":"群聊回显未确认，不重发"}.get(phase,"群聊 · "+label)
                if c.kind=="group" and turn.get("source")=="主人委派":
                    turn["transferStatus"]=outcome
                self.transfer_status(job,outcome)
                if (phase=="CONFIRMED" and not picture and job and job.speaker and not job.proactive
                        and c.kind=="group" and not c.stop.is_set() and not turn.get("isWork")):
                    c.conversations.setdefault(job.speaker,deque(maxlen=10)).append(("right",text[:800]))
                    if not markdown:
                        c.last_group_text=(time.perf_counter(),job.speaker,reply_body(text))
                if c.seq==seq or (armed and c.turn is turn):
                    self.status(c,label)
            if phase=="CONFIRMED" and memory and not picture and not direct and not c.stop.is_set():
                self.brain.confirmed(c.target.id,c.kind,job.request[1] if job else rows[-1][1],text,memory=memory)
        finally:
            with self.lock:
                c.writing=False
                c.writing_job=None
                c.writing_image=False
                c.writing_text=False
                if c.armed_text is not None:
                    self.settle_text_echo(c,confirmed_id)

    def close(self):
        self.closed.set()
        self.send_event.set()
        self.select({},False)
        if self.sender:
            self.sender.join(10)
        if self.original_watcher:
            self.original_watcher.join(2)
        self.ocr_pool.shutdown(wait=True,cancel_futures=True)
        self.private_model.shutdown(wait=False,cancel_futures=True)
        self.models.shutdown(wait=False,cancel_futures=True)
        self.images.shutdown(wait=False,cancel_futures=True)
