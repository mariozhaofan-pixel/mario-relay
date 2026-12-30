"""Bind a Weixin inline picture quote to its incoming native text row."""
from contextlib import closing
from pathlib import Path
import sqlite3

import cv2
import numpy as np

import studio_capture as cap
import studio_fields as fields


def locate(target,raw,item):
    """Return the thumbnail and client point below the message, beside the quote bar."""
    scale=cap.dpi_scale(target.client_width)
    px=lambda n:round(n*scale)
    bottom=item["y"]+item["h"]-px(12)
    if (item.get("file") or not item.get("id") or item["h"]<px(91)
            or bottom>target.client_height-px(120) or bottom-px(40)<px(80)):
        return
    # The native text rectangle includes the inline quote. Its side bar
    # ends with the picture, and its colour differs from the chat background.
    left=px(71)
    bg=raw[bottom-px(40):bottom,px(63):px(68)].astype(np.int16)
    if not bg.size or np.ptp(bg,axis=(0,1)).max()>9:
        return
    bg=bg[0,0]
    strip=raw[bottom-px(40):bottom,left-1:left+px(3)].astype(np.int16)
    bar=np.max(np.abs(strip-bg),axis=2)
    lengths=np.sum((bar>=12)&(bar<65),axis=0)
    h=int(lengths.max())
    if h<px(40)-2:
        return
    top=bottom-px(40)
    x0=px(87)
    area=raw[top:bottom,x0:px(300)]
    ink=np.max(np.abs(area.astype(np.int16)-bg),axis=2)>5
    # Landscape pictures are vertically centred in the same 40 px quote band.
    # Use the tile's own edges rather than treating the padding as image pixels.
    boxes=[]
    for x,y,w,height,count in cv2.connectedComponentsWithStats(ink.astype(np.uint8))[2][1:]:
        x,y,w,height,count=map(int,(x,y,w,height,count))
        if (min(w,height)>=px(10) and abs(max(w,height)-px(40))<=2
                and abs(2*y+height-len(area))<=px(3) and count>=w*height*.76):
            boxes.append((x,y,w,height))
    if len(boxes)!=1:
        return
    x,y,w,height=boxes[0]
    if (x<3 or x+w>area.shape[1]-3 or ink[:,x-3:x].any()
            or ink[:,x+w:x+w+3].any()):
        return
    tile=area[y:y+height,x:x+w]
    if tile.std()<5:
        return
    ok,encoded=cv2.imencode(".png",tile)
    if ok:
        return encoded.tobytes(),(x0+x+w//2-1,top+y+height//2)


def collect(target,raw,items):
    if target.kind!="group":
        return {}
    quotes={}
    for item in items or ():
        if not item.get("id") or item.get("h",0)<91:
            continue
        found=locate(target,raw,item)
        if found:
            quotes[item["id"]]=found[0]
    return quotes


def matches(original,thumb):
    sample=cv2.imdecode(np.frombuffer(thumb,np.uint8),cv2.IMREAD_COLOR)
    image=cv2.imdecode(np.frombuffer(original,np.uint8),cv2.IMREAD_COLOR)
    if sample is None or image is None:
        return False
    try:
        h,w=sample.shape[:2]
        ih,iw=image.shape[:2]
        if max(iw,ih)<=max(w,h) or abs(iw*h/ih-w)>max(1.2,w*.04) or sample.std()<5:
            return False
        small=cv2.resize(image,(w,h),interpolation=cv2.INTER_AREA)
        try:
            return bool(cv2.absdiff(sample,small).mean()<=18 and
                        cv2.matchTemplate(sample,small,cv2.TM_CCOEFF_NORMED)[0,0]>=.94)
        finally:
            small.fill(0)
    finally:
        sample.fill(0)
        image.fill(0)


def indexed(root,scope,thumb):
    path=Path(root)/"studio-spool.sqlite3"
    if not path.is_file():
        return
    with closing(sqlite3.connect(path.resolve().as_uri()+"?mode=ro",uri=True)) as db:
        files=db.execute("""SELECT path FROM studio_spool WHERE scope=? AND
            ((phase IN ('CONFIRMED','CONFIRMED_LATE') AND
             (ticket LIKE 'generated-image-%' OR ticket LIKE 'local-image-%'))
             OR (ticket LIKE 'reference-generated-image-%' AND phase='DONE'))
             ORDER BY at DESC LIMIT 16""",(scope,)).fetchall()
        if db.execute("SELECT 1 FROM sqlite_master WHERE name='studio_reference_index'").fetchone():
            files+=db.execute("""SELECT path FROM studio_reference_index WHERE scope=?
                                 AND phase='DONE' ORDER BY at DESC LIMIT 12""",(scope,)).fetchall()
    found=None
    for (name,) in files:
        try:
            data=Path(name).read_bytes()
        except OSError:
            continue
        if matches(data,thumb):
            if found is not None and found!=data:
                # Weixin may re-encode a sent PNG without changing any pixels.
                a=cv2.imdecode(np.frombuffer(found,np.uint8),cv2.IMREAD_COLOR)
                b=cv2.imdecode(np.frombuffer(data,np.uint8),cv2.IMREAD_COLOR)
                try:
                    if not np.array_equal(a,b):
                        return
                finally:
                    a.fill(0)
                    b.fill(0)
                continue
            found=data
    return found


def visible_photo(channel,request,thumbnail,now):
    """A quote can point to a full photo bubble still visible in this group."""
    from studio_media import MEDIA, Reference
    photos={channel.native_ids.get(row[2]):row for row in channel.rows or ()
            if row[:2]==("left",MEDIA) and row[2]<request[2]}
    if not photos:
        return
    found=channel.inbox.quoted_tile(photos,thumbnail)
    if not found:
        return
    key,event_id,data=found
    return Reference(event_id,"image",now,data,request[3],row=photos[key],native_id=key)


def viewer(target,bound,ref,source,ocr,active,report):
    from studio_weixin_original import export_at
    if not source or not active():
        return
    key=ref.native_id.removeprefix("quote:")
    item=next((r for r in fields.read(target) if r.get("id")==key and r.get("text")==ref.row[1]),None)
    if not item:
        return
    packet=source.read(target,1.2)
    if not packet:
        return
    try:
        raw=np.frombuffer(packet.pixels,np.uint8).reshape(packet.meta["height"],packet.meta["width"],3)
        frame,_=cap.inspect_frame(target,raw,ocr,client=False,with_rows=False)
        frame.fill(0)
        found=locate(target,raw,item)
        if not found or found[0]!=ref.thumbnail or item not in fields.read(target) or not active():
            return
    finally:
        packet.clear()
    return export_at(target,bound,ref.thumbnail,found[1],active,report,quoted=True)
