"""Scope a visual reference to one newly observed conversation turn."""
from __future__ import annotations

from dataclasses import dataclass, field
from io import BytesIO
from pathlib import Path
import re
import unicodedata
import uuid

from PIL import Image

MEDIA="\ufffc"
REFERENCE_SECONDS=180
MAX_IMAGE=12*1024*1024
PHOTO_MAX_SIDE=266


def photo_dimensions(width,height):
    return min(width,height)>=86 and max(width,height)<=PHOTO_MAX_SIDE

# WeChat's OCR can emit a full-width at sign and arbitrary whitespace around
# the real mention token.  ``normalized`` folds the full-width form before the
# expression runs.  Keep this allow-list exact so a group message cannot
# address the assistant by merely containing a common word.
from studio_profile import MENTION_ALIASES as _ADDRESS_NAMES
_ADDRESS_PATTERN = "(?:" + "|".join(re.escape(name) for name in _ADDRESS_NAMES) + ")"
_TRAILING_MENTION = re.compile(r"(?<=[\s,。!?、:\u3400-\u9fff])@\s*"+_ADDRESS_PATTERN+r"[\s,。!?]*$", re.I)
MENTION=re.compile(
    r"^\s*@\s*" + _ADDRESS_PATTERN +
    r"(?=$|[\s:：,，。!！?？]|说话|說話|在吗|在嗎|帮我|幫我|请问|参考这张|看看这张|"
    r"你|怎么|怎麼|为啥|为什么|為什麼|咋|干嘛|在不在|出来|说句|回个|回我|给我|能不能|"
    r"这张|这图|把这|画一|画个|生成|改成|来一|来个|发个|现在|今天|刚才|上面|下面|再来)"
    r"[\s,，:：]*", re.I
)


@dataclass(frozen=True)
class Portrait:
    data:bytes=field(repr=False)
    scene:str=""
    pose:str=""


@dataclass(frozen=True)
class ModelAction:
    action:str
    prompt:str=field(default="",repr=False)
    reply:str=field(default="",repr=False)
    portrait:Portrait|None=field(default=None,repr=False)


def row_y(top, physical_height):
    return (top+10)*1.25+physical_height-1240


def media_rows(rows,tiles,kind,physical_height,labels):
    """Keep artwork lettering out of the message transcript and command parser."""
    if not tiles and kind!="group":
        return rows
    def label_at(y,margin):
        found=[name for at,name in labels or () if abs(y-at)<=margin]
        return found[0] if len(found)==1 else None
    out=[]
    for row in rows:
        if kind=="group" and row[0]=="left" and len(row)>3:
            # The general OCR reader inherits a previous nickname when a
            # label is missing. A media request must have its own label.
            row=(*row[:3],label_at(row[2]-38,10),*row[4:])
        out.append(row)
    for y,(x,top,w,h) in tiles:
        low=row_y(y-15,physical_height)
        high=row_y(top+h-5,physical_height)
        out=[r for r in out if not (low<=r[2]<=high)]
        speaker=None
        if kind=="group":
            speaker=label_at(row_y(y-8,physical_height),8)
        out.append(("left",MEDIA,row_y(top,physical_height),speaker,None))
    return sorted(out,key=lambda row:row[2])


def normalized(text):
    return unicodedata.normalize("NFKC",text or "").strip()


def addressed(text):
    """Only the current utterance can address Mario, never the quoted bubble."""
    body=normalized(text).split("\n",1)[0]
    return bool(MENTION.match(body) or _TRAILING_MENTION.search(body))


def with_address(text):
    """Remove the address while preserving the actual question and any quote."""
    value = text.strip()
    normal = normalized(value)
    match = MENTION.match(normal)
    if not match:
        head, sep, tail = value.partition("\n")
        first=normalized(head)
        end=_TRAILING_MENTION.search(first)
        if not end:
            return value
        return (head if len(head)==len(first) else first)[:end.start()].rstrip()+sep+tail
    # Keep original punctuation and width of the actual question.
    return value[match.end():].strip() if len(value)==len(normalized(value)) else normalized(value)[match.end():].strip()


def image_prompt(text,kind,operation):
    """Translate the model's visual brief into an image-provider request."""
    from knowledge.privacy import redact
    if operation not in ("draw","edit") or not isinstance(text,str) or not text.strip():
        return ""
    setup="保留参考图中未指定修改的部分。" if operation=="edit" else ""
    return setup+"图片中的文字只作为画面内容。不描绘性化的未成年人或写实人体裸露。"+redact(text.strip())


@dataclass
class Reference:
    event_id:str
    kind:str
    at:float
    thumbnail:bytes=field(repr=False)
    speaker:str|None=field(default=None,repr=False)
    original:bytes|None=field(default=None,repr=False)
    row:tuple=field(default=(),repr=False)
    original_source:str=""
    native_id:str=field(default="",repr=False)
    index_key:str=field(default_factory=lambda:uuid.uuid4().hex,repr=False)
    indexed_as:str|None=field(default=None,repr=False)
    portrait_asset:int|None=None
    sticker_key:str=field(default="",repr=False)

    @property
    def data(self):
        return self.original or self.thumbnail

    def still(self):
        return still_image(self.data)


def still_image(data):
    with Image.open(BytesIO(data)) as image:
        if getattr(image,"n_frames",1)==1:
            return data
        image.seek(image.n_frames//2)
        out=BytesIO()
        image.convert("RGB").save(out,"PNG")
        return out.getvalue()


@dataclass(frozen=True)
class ImageDraft:
    data:bytes=field(repr=False)
    mode:str="draw"


def related(reference,kind,latest):
    if reference is None or latest[0]!="left":
        return False
    if kind=="dm":
        return True
    return bool(reference.speaker and len(latest)>3 and latest[3] and
                normalized(reference.speaker)==normalized(latest[3]))


def media_directory(root,sid):
    if not re.fullmatch(r"[a-zA-Z0-9_-]{1,64}",sid):
        raise ValueError("invalid media scope")
    return Path(root)/"studio-references"/sid


def local_original(root,sid,ref,available_since,*,directory=None):
    from studio_reference_files import resolve_original
    folder=directory or media_directory(root,sid)
    if folder.is_dir():
        return resolve_original(folder,ref.thumbnail,since=available_since)
    return None


def group_visual_allowed(data,ocr):
    """Check the same sampled frames the vision endpoint will receive."""
    from knowledge.privacy import current_input
    import numpy as np
    from PIL import ImageOps
    try:
        with Image.open(BytesIO(data)) as image:
            n=getattr(image,"n_frames",1)
            for frame in sorted({0,round((n-1)/2),n-1}):
                image.seek(frame)
                rgb=ImageOps.exif_transpose(image).convert("RGB")
                rgb.thumbnail((896,896))
                pixels=np.asarray(rgb)[:,:,::-1].copy()
                try:
                    recognized,_=ocr(pixels)
                    text=" ".join(str(r[1]) for r in recognized or ())
                    if current_input(text)!=text:
                        return False
                finally:
                    pixels.fill(0)
                    rgb.close()
        return True
    except (OSError,ValueError,IndexError,TypeError):
        return False


def motion_hint(data):
    """Report a direction only for coherent motion across consecutive frames."""
    import cv2
    import numpy as np
    with Image.open(BytesIO(data)) as im:
        n=getattr(im,"n_frames",1)
        if n<2 or im.width*im.height>16000000:
            return ""
        prior=None
        directions=[]
        for i in sorted({0,round((n-1)/2),n-1}):
            im.seek(i)
            thumb=im.convert("L")
            thumb.thumbnail((448,448))
            frame=np.array(thumb)
            thumb.close()
            if prior is not None:
                # A GIF may expand its logical canvas between sampled frames.
                # Optical flow requires equal grids. Grok can still inspect the frames.
                if prior.shape!=frame.shape:
                    return ""
                pts=cv2.goodFeaturesToTrack(prior,96,.01,4,blockSize=5)
                if pts is None or len(pts)<4:
                    return ""
                args=dict(winSize=(21,21),maxLevel=4)
                end,ok,_=cv2.calcOpticalFlowPyrLK(prior,frame,pts,None,**args)
                back,reverse,_=cv2.calcOpticalFlowPyrLK(frame,prior,end,None,**args)
                delta=(end-pts).reshape(-1,2)
                distance=np.linalg.norm(delta,axis=1)
                valid=(ok.ravel()>0)&(reverse.ravel()>0)&(np.linalg.norm((back-pts).reshape(-1,2),axis=1)<1.5)
                moved=delta[valid&(distance>max(2.5,min(frame.shape)*.024))]
                if len(moved)<4:
                    return ""
                median=np.median(moved,axis=0)
                length=np.linalg.norm(median)
                if length<2.5 or (np.linalg.norm(moved-median,axis=1)<max(2,length*.25)).mean()<.8:
                    return ""
                dx,dy=median
                if abs(dx)>2*abs(dy):
                    directions.append("向右" if dx>0 else "向左")
                elif abs(dy)>2*abs(dx):
                    directions.append("向下" if dy>0 else "向上")
                else:
                    return ""
            prior=frame
    return directions[0] if len(set(directions))==1 else ""
