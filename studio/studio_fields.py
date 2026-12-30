"""Detached chat fields and exact editor updates over local anonymous pipes."""
import atexit
import hashlib
import json
import os
from pathlib import Path
import queue
import subprocess
import threading

import studio_capture as cap

_clients={}
_lock=threading.Lock()


class Fields:
    def __init__(self,t):
        self.lock=threading.Lock()
        self.replies=queue.Queue()
        script=Path(__file__).parent/"studio_shell"/"ReadChatFields.ps1"
        exe=Path(os.environ["SystemRoot"])/"System32"/"WindowsPowerShell"/"v1.0"/"powershell.exe"
        self.proc=subprocess.Popen([str(exe),"-NoProfile","-NonInteractive","-File",str(script),
            str(t.hwnd),str(t.pid),str((t.born_high<<32)+t.born_low)],stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,stderr=subprocess.DEVNULL,creationflags=subprocess.CREATE_NO_WINDOW)
        threading.Thread(target=self._pump,daemon=True).start()

    def _pump(self):
        for line in self.proc.stdout:
            self.replies.put(line)
        self.replies.put(b"[]")

    def read(self, command=b"read"):
        with self.lock:
            self.proc.stdin.write(command+b"\n")
            self.proc.stdin.flush()
            return json.loads(self.replies.get(timeout=2))


def close(t=None):
    with _lock:
        for key in list(_clients):
            if t is None or key[0]==t.hwnd:
                client=_clients.pop(key)
                if client.proc.poll() is None:
                    client.proc.terminate()


atexit.register(close)


def _query(t, command):
    if not isinstance(t,cap.Target) or not cap.has_binding(t) or not cap.verify(t):
        return []
    key=(t.hwnd,t.pid,t.born_high,t.born_low)
    try:
        with _lock:
            if key not in _clients:
                _clients[key]=Fields(t)
            client=_clients[key]
        data=client.read(command)
        return data if cap.verify(t) else []
    except (OSError,ValueError,queue.Empty):
        close(t)
        return []


def read(t):
    rows=_query(t,b"read")
    return rows if isinstance(rows,list) else []


def photos(t, *, include_stickers=False):
    rows=_query(t,b"media" if include_stickers else b"photos")
    return rows if isinstance(rows,list) else []


def echo_rows(t):
    """Read visible row identities and geometry without copying message text."""
    rows=_query(t,b"echo-rows")
    return sorted(rows,key=lambda row:row["y"]) if isinstance(rows,list) else []


def empty_main(t,hwnd):
    """Recognize the Weixin main shell or photo viewer with no visible editor."""
    result=_query(t,f"empty-main {hwnd}".encode("ascii"))
    return isinstance(result,dict) and result.get("empty") is True


def editor(t):
    """Require exact agreement of the native value and text range."""
    result=_query(t,b"editor")
    if isinstance(result,dict) and isinstance(result.get("text"),str):
        return result["text"]


def occupied(t):
    result=_query(t,b"occupied")
    if isinstance(result,dict) and type(result.get("occupied")) is bool:
        return result["occupied"]


def replace_editor(t,before,after):
    """Change only an exact, freshly re-read value in the same bound editor."""
    command=json.dumps(dict(op="replace",before=before,after=after),ensure_ascii=False).encode("utf8")
    result=_query(t,command)
    return isinstance(result,dict) and result.get("changed") is True


def _sender_band(raw,y,scale):
    import numpy as np
    # Reuse the verified name only for an identical avatar + nickname strip.
    band=raw[y+round(7*scale):y+round(26*scale),round(20*scale):round(280*scale)]
    return hashlib.blake2s(np.ascontiguousarray(band),digest_size=16).digest()


def _sender_band_pixels(raw,y,scale):
    import numpy as np
    top=int(y)+round(7*scale)
    bottom=int(y)+round(26*scale)
    left=round(20*scale)
    right=round(280*scale)
    if (top<0 or bottom>raw.shape[0] or left<0 or right>raw.shape[1]
            or bottom<=top or right<=left):
        return None
    band=raw[top:bottom,left:right]
    if band.size==0 or int(np.ptp(band))==0:
        return None
    return np.ascontiguousarray(band).copy()


def _same_sender_band(raw,first,second,scale):
    import numpy as np
    a=_sender_band_pixels(raw,first,scale)
    b=_sender_band_pixels(raw,second,scale)
    if a is None or b is None:
        if a is not None:
            a.fill(0)
        if b is not None:
            b.fill(0)
        return False
    try:
        return a.shape==b.shape and bool(np.array_equal(a,b))
    finally:
        a.fill(0)
        b.fill(0)


def _native_item_row(item,scale,group=True):
    offset=39 if group else 18
    try:
        return float(item["y"])*scale+(offset-80)*1.25
    except (KeyError,TypeError,ValueError,OverflowError):
        return None


def _native_item_valid(raw,item):
    try:
        y=int(item["y"])
        h=int(item["h"])
    except (KeyError,TypeError,ValueError,OverflowError):
        return False
    return (isinstance(item.get("id"),str) and bool(item["id"]) and h>0
            and 0<=y<raw.shape[0] and y+h<=raw.shape[0]+2)


def _native_items_adjacent(first,second):
    try:
        ay,ah=int(first["y"]),int(first["h"])
        by,bh=int(second["y"]),int(second["h"])
    except (KeyError,TypeError,ValueError,OverflowError):
        return False
    return abs(ay+ah-by)<=3 or abs(by+bh-ay)<=3


def speaker_cache(target,raw,items,rows,ids):
    if target.kind!="group" or not ids:
        return {}
    scale=cap.dpi_scale(target.client_width)
    positions={item["id"]:item["y"] for item in items if item.get("id")}
    cache={}
    for row in rows:
        y=positions.get(ids.get(row[2]))
        if row[0]!="left" or len(row)<4 or not row[3] or y is None or y<80*scale:
            continue
        key=_sender_band(raw,y,scale)
        old=cache.get(key,row[3])
        # OCR can vary Latin letter case for the same rendered pixels.
        cache[key]=row[3] if old and old.casefold()==row[3].casefold() else None
    return cache


def text_append(target,previous,ids,items,frame,raw,speakers,tiles):
    """Append new native text bubbles without recognizing every older line again."""
    if (len(previous)<2 or not ids or not items or
            any(item.get("file") or not item.get("id") or not item.get("h") for item in items)):
        return
    by_id={item["id"]:i for i,item in enumerate(items)}
    last=by_id.get(ids.get(previous[-1][2]))
    if last is None or last==len(items)-1 or len(by_id)!=len(items):
        return
    if any(item["id"] in ids.values() for item in items[last+1:]):
        return
    scale=cap.dpi_scale(target.client_width)
    ratio=1.25/scale
    group=target.kind=="group"
    offsets=[]
    for row in reversed(previous):
        i=by_id.get(ids.get(row[2]))
        if i is None:
            continue
        if items[i]["text"]!=row[1] or i>last:
            return
        offset=39 if group and row[0]=="left" else 18
        offsets.append(row[2]-(items[i]["y"]*ratio+(offset-80)*1.25))
        if len(offsets)==2:
            break
    if len(offsets)!=2 or min(offsets)<-6 or abs(offsets[0]-offsets[1])>6:
        return
    # A timestamp, picture, file, or other intervening item needs the full reader.
    if any(abs(i["y"]+i["h"]-j["y"])>2 for i,j in zip(items[last:],items[last+1:])):
        return
    from studio_visual_inbox import _left_avatar_rows
    from group_1859_once import boxes
    avatar_rows=_left_avatar_rows(frame)
    first=round(911+(items[last+1]["y"]-target.client_height)/scale)+8
    if (any(a>=first-3 for a,_ in tiles) or
            sum(a>=first-3 for a in avatar_rows)!=len(items)-last-1 or
            any(a>=first-3 for a in _left_avatar_rows(frame[:,::-1]))):
        return
    bubbles=boxes(frame,False)
    shift=max(0,round(sum(offsets)/2))
    rows=[]
    new_ids={}
    for row in previous:
        pos=row[2]-shift
        if pos<0:
            continue
        rows.append((*row[:2],pos,*row[3:]))
        key=ids.get(row[2])
        if key in by_id:
            new_ids[pos]=key
    if len(rows)<2:
        return
    for item in items[last+1:]:
        y=item["y"]
        avatar=round(911+(y-target.client_height)/scale)+8
        top=avatar+(21 if group else 0)
        if avatar<82 or sum(abs(a-avatar)<=3 for a in avatar_rows)!=1:
            return
        matches=[b for b in bubbles if abs(b[1]-top)<=3]
        if len(matches)!=1 or abs(matches[0][3]+(41 if group else 20)-item["h"]/scale)>4:
            return
        speaker=None
        if group:
            speaker=speakers.get(_sender_band(raw,y,scale))
            if not speaker:
                return
        pos=y*ratio+((39 if group else 18)-80)*1.25
        if pos<=rows[-1][2]:
            return
        new_ids[pos]=item["id"]
        rows.append(("left",item["text"],pos,speaker,previous[-1][4]))
    return rows,new_ids


def _bubble_sender(item,labels,raw,dpi,ocr):
    """Bind the name printed above this bubble, independent of preceding speakers."""
    y=item["y"]
    line_y=y*1.25/dpi-85
    candidates=[name for top,name in labels if abs(top-line_y)<=8]
    if len(candidates)==1:
        return candidates[0]
    if raw is None or ocr is None or y<80*dpi:
        return None
    import numpy as np
    from relay_view import read_line
    band=raw[y+round(6*dpi):y+round(27*dpi),round(67*dpi):round(270*dpi)]
    if not band.size:
        return None
    # Text detection can miss a short name while the list is scrolling.
    ink=band.max(axis=2).astype(np.int16)
    ys,xs=np.where(np.abs(ink-np.median(ink))>35)
    if not len(xs):
        return None
    line=band[max(0,ys.min()-2):ys.max()+3,max(0,xs.min()-2):xs.max()+3]
    return read_line(ocr,line) or None


def align(t,rows,packet=None,*,frame=None,labels=None,items=None,media_items=None,raw=None,ocr=None):
    # Qt exposes the message body and list rectangle. Direction and speaker
    # remain bound to the matching bubble in this same verified viewport.
    from studio_media import MEDIA
    if items is None:
        items=read(t)
    media_items=tuple(media_items or ())
    scale=1.25/cap.dpi_scale(t.client_width)
    matched=0
    anchors={}
    output=[]
    text_matches={}
    media_matches={}
    right_boxes=None
    for row in rows:
        offset=39 if t.kind=="group" and row[0]=="left" else 18
        candidates=[item for item in items if not item["file"] and
                    abs(item["y"]*scale+(offset-80)*1.25-row[2])<=12]
        # Only reconcile a missing left match. Native rows are full-height,
        # while the coloured bubbles use the bottom 912px viewport.
        if (not candidates and offset==39 and row[1]!=MEDIA and frame is not None):
            outbound=[item for item in items if not item["file"] and item.get("id") and item.get("h")
                      and abs(item["y"]*scale-62*1.25-row[2])<=12]
            if len(outbound)==1:
                from group_1859_once import boxes
                if right_boxes is None:
                    right_boxes=boxes(frame,True)
                item=outbound[0]
                dpi=cap.dpi_scale(t.client_width)
                top=round(911+(item["y"]-t.client_height)/dpi)+8
                if sum(abs(y-top)<=5 and abs(h+20-item["h"]/dpi)<=5
                       for _,y,_,h in right_boxes)==1:
                    candidates=outbound
                    row=("right",row[1],row[2],None,*row[4:])
        if row[1]!=MEDIA and len(candidates)==1:
            row=(row[0],candidates[0]["text"],*row[2:])
            if (t.kind=="group" and row[0]=="left" and labels is not None and ocr is not None
                    and len(row)>3 and (row[3] or candidates[0] is items[-1])):
                name=_bubble_sender(candidates[0],labels,raw,cap.dpi_scale(t.client_width),ocr)
                row=(*row[:3],name,*row[4:])
            if candidates[0].get("id"):
                anchors[row[2]]=candidates[0]["id"]
            text_matches[len(output)]=candidates[0]
            matched+=1
        elif row[:2]==("left",MEDIA) and t.kind=="group":
            candidates=[item for item in media_items
                        if _native_item_row(item,scale)==row[2]
                        or (_native_item_row(item,scale) is not None
                            and abs(_native_item_row(item,scale)-row[2])<=12)]
            if len(candidates)==1:
                media_matches[len(output)]=candidates[0]
        output.append(row)
    if t.kind=="group" and raw is not None and media_matches and text_matches:
        pairs=[]
        for media_index,media_item in media_matches.items():
            for text_index in (media_index-1,media_index+1):
                if text_index not in text_matches:
                    continue
                media_row=output[media_index]
                text_item=text_matches[text_index]
                text_row=output[text_index]
                if (text_row[0]!="left" or not _native_item_valid(raw,media_item)
                        or not _native_item_valid(raw,text_item)
                        or not _native_items_adjacent(media_item,text_item)
                        or not _same_sender_band(raw,media_item["y"],text_item["y"],cap.dpi_scale(t.client_width))):
                    continue
                media_speaker=media_row[3] if len(media_row)>3 else None
                text_speaker=text_row[3] if len(text_row)>3 else None
                if media_speaker and text_speaker and media_speaker!=text_speaker:
                    continue
                pairs.append((media_row[2],text_row[2]))
                speaker=media_speaker or text_speaker
                if speaker and not media_speaker:
                    output[media_index]=(*media_row[:3],speaker,*media_row[4:])
                if speaker and not text_speaker:
                    output[text_index]=(*text_row[:3],speaker,*text_row[4:])
        if packet is not None:
            if pairs:
                packet.meta["native_pairs"]=tuple(dict.fromkeys(pairs))
            else:
                packet.meta.pop("native_pairs",None)
    if packet:
        packet.meta["native_fields"]=matched
        packet.meta["native_ids"]=anchors
    if frame is not None and any(item.get("file") for item in items):
        from studio_file_cards import match_file_rows
        output=match_file_rows(t,output,items,frame,labels)
    return output
