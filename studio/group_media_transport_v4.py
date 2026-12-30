"""Match a generated image to its editor preview and local echo."""
import cv2,numpy as np
from relay_view import empty,editor_top,added_rows,Halt,row_positions
def locate_image(roi,expected,min_size=64,max_size=260):
    """Multiscale exact decoded-pixel template. One location, color and correlation."""
    if roi.ndim!=3 or expected.ndim!=3 or expected.std()<5:return None
    h,w=expected.shape[:2]
    results=[]
    tested=set()
    def measure(size):
        if size in tested or size<min_size or size>max_size:return
        tested.add(size);scale=size/max(h,w)
        patch=cv2.resize(expected,None,fx=scale,fy=scale,interpolation=cv2.INTER_AREA)
        ph,pw=patch.shape[:2]
        if ph>roi.shape[0] or pw>roi.shape[1] or min(ph,pw)<24:return
        r=cv2.matchTemplate(roi,patch,cv2.TM_CCOEFF_NORMED)
        _,score,_,(x,y)=cv2.minMaxLoc(r)
        if score<.90:return
        if float(np.abs(patch.astype(np.float32)-roi[y:y+ph,x:x+pw].astype(np.float32)).mean())>21:return
        z=r.copy();z[max(0,y-ph//2):min(z.shape[0],y+ph//2+1),max(0,x-pw//2):min(z.shape[1],x+pw//2+1)]=-1
        _,other,_,(x2,y2)=cv2.minMaxLoc(z)
        if other>=.90 and float(np.abs(patch.astype(np.float32)-roi[y2:y2+ph,x2:x2+pw].astype(np.float32)).mean())<=21:
            results.append(("ambiguous",size,score,x,y,pw,ph));return
        results.append(("match",size,score,x,y,pw,ph))
    for size in range(min_size,max_size+1,8):measure(size)
    valid=[r for r in results if r[0]=="match"]
    # Coarse scale grid can miss high-frequency image; test exact nearby scales.
    if valid:
        best=max(valid,key=lambda x:x[2])
        for size in range(best[1]-7,best[1]+8):measure(size)
    else:
        for size in range(min_size+4,max_size+1,8):measure(size)
    if any(r[0]=="ambiguous" for r in results):return None
    valid=[r for r in results if r[0]=="match"]
    if not valid:return None
    best=max(valid,key=lambda x:x[2]);_,size,score,x,y,pw,ph=best
    if any(abs(v[3]+v[5]/2-(x+pw/2))>15 or abs(v[4]+v[6]/2-(y+ph/2))>15 for v in valid):return None
    return {"x":x,"y":y,"w":pw,"h":ph,"scale":size,"score":round(float(score),4)}

def preview_evidence(frame,expected,source=None):
    if frame.shape!=(912,362,3) or frame[873:888,300:336,1].max()<192:return None
    top=editor_top(frame)
    # Measured composer height varies with image/aspect. First search only detected editor.
    starts=[min(770,max(485,top+3))]
    if top>=767:starts.append(590)  # expanded composer border missing; anchor proof below
    for start in dict.fromkeys(starts):
        match=locate_image(frame[start:862,13:344],expected)
        if not match:continue
        match={**match,"x":match["x"]+13,"y":match["y"]+start,"editor_top":top}
        if match["y"]+match["h"]>862 or match["x"]+match["w"]>344:continue
        # Image must be newly in the composer, not a previously visible chat image.
        if source is not None:
            r=source[match["y"]:match["y"]+match["h"],match["x"]:match["x"]+match["w"]]
            # Compare the exact matched rectangle; avoid grid-scale false negative for a stale preview.
            if r.shape[:2]==(match["h"],match["w"]):
                ref=cv2.resize(expected,(match["w"],match["h"]),interpolation=cv2.INTER_AREA)
                if float(np.abs(ref.astype(np.float32)-r.astype(np.float32)).mean())<=21 and cv2.matchTemplate(r,ref,cv2.TM_CCOEFF_NORMED)[0,0]>=.90:continue
        return match
    return None

def anchor_evidence(source,pasted,match):
    from wgc_group_reactor import _text_boxes,_text_signature
    # Match the current source's newest text anchor, uniquely aligned above exact
    # image preview. No fallback to arbitrary older rows or changed transcripts.
    top=min(editor_top(pasted),int(match["y"])-2)
    old=_text_boxes(source);new=[r for r in _text_boxes(pasted) if r[2][1]+r[2][3]<top]
    if not old or not new:return False
    n=min(len(old),len(new));prior=old[-n:];current=new[-n:]
    delta=prior[-1][0]-current[-1][0]
    if delta<0:return False
    return all(abs(a[0]-b[0]-delta)<=3 and _text_signature(source,a,pasted,b) for a,b in zip(prior,current))

def echo_evidence(source,frame,expected):
    if frame.shape!=(912,362,3) or not empty(frame):return "EDITOR_BUSY"
    new=added_rows(source,frame)
    if not new or len(new)!=1 or new[0][1]!="right":return "NO_UNIQUE_NEW_RIGHT_IMAGE"
    y=new[0][0];bottom=min(766,y+252)
    if y<88 or bottom-y<70:return "CLIPPED"
    # Only the new right row, after unique previous anchor; exclude avatar/status.
    next_y=min((yy for yy,_ in row_positions(frame) if yy>y),default=766)
    bottom=min(bottom,next_y-3)
    if bottom-y<55:return "CLIPPED"
    roi=frame[max(81,y-5):bottom,75:298]
    m=locate_image(roi,expected,60,222)
    if not m:return "IMAGE_MISMATCH"
    x=75+m["x"];yy=max(81,y-5)+m["y"]
    # Expected right aligned image; no left/inbound candidate or loading/error icon.
    if abs((x+m["w"])-294)>9:return "RIGHT_ALIGNMENT"
    icon=frame[yy:min(766,yy+m["h"]),max(0,x-34):max(0,x-5)]
    if icon.size and icon.max()>105:return "STATUS_ICON"
    return "MATCH"
