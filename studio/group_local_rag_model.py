"""Product selection for public documentation queries."""
import re
import public_tech_search as web
from group_tech_policy import CURRENT,public_search_plan
TOPAZ_DOMAINS=("topazlabs.com","www.topazlabs.com","docs.topazlabs.com","community.topazlabs.com","help.topazlabs.com")
for key,name,alias in (("topaz-video-modern","Topaz Video (current standalone application, not legacy Topaz Video AI)","TopazVideo"),("topaz-video","Topaz Video AI (legacy application)","TopazVideoAI"),("topaz-photo","Topaz Photo AI","TopazPhotoAI"),("topaz-gigapixel","Topaz Gigapixel","TopazGigapixel")):
    web.PRODUCTS.setdefault(key,(name,TOPAZ_DOMAINS,(alias,)))
TOPAZ=re.compile(r"\bTopaz\b|托帕兹|托帕茲",re.I)
VERSION=re.compile(r"版本|版號|版号|version|更新|发布|發佈|release|latest|最新|现在|現在|目前|current|(\d+\.\d+)",re.I)
QUESTION_TYPE=(("version",VERSION),("price",re.compile(r"价格|價格|收费|收費|pricing|多少钱|多少錢",re.I)),
               ("capability",re.compile(r"支持|支援|功能|能力|限制|能不能|可不可以|支持吗",re.I)),
               ("procedure",re.compile(r"怎么|怎麽|怎麼|如何|步骤|流程|how",re.I)))
def entity(latest,visible):
    txt=latest+" "+ " ".join(r["text"] for r in visible[-4:])
    if TOPAZ.search(txt):
        # Explicit latest entity outweighs conversational references. Modern 1.x Topaz Video is distinct.
        if re.search(r"Topaz\s+Video\s+AI",latest,re.I):return "TopazVideoAI"
        if re.search(r"Topaz\s+Video(?!\s+AI)",latest,re.I) or (re.search(r"\b1\.\d+(?:\.\d+)?\b",latest) and re.search(r"video|视频|視頻",txt,re.I)):return "TopazVideo"
        if re.search(r"Topaz\s+Video\s+AI",txt,re.I):return "TopazVideoAI"
        if re.search(r"Topaz\s+Video(?!\s+AI)",txt,re.I):return "TopazVideo"
        if re.search(r"视频|視頻|video",txt,re.I):return "TopazAmbiguous"
        if re.search(r"Photo\s*AI|照片|photo",txt,re.I):return "TopazPhotoAI"
        if re.search(r"Gigapixel|放大",txt,re.I):return "TopazGigapixel"
        return "TopazAmbiguous"
    return None
def answer_type(latest):
    # Pricing and explicit versions take precedence over generic "currently".
    if QUESTION_TYPE[1][1].search(latest):return "price"
    for kind,p in QUESTION_TYPE:
        if p.search(latest):return kind
    return "direct_answer"
def typed_plan(latest,visible):
    ent=entity(latest,visible);kind=answer_type(latest)
    needs=bool(CURRENT.search(latest) or VERSION.search(latest) or kind=="price")
    if ent and ent!="TopazAmbiguous" and needs:
        intent="pricing" if kind=="price" else ("支持" if kind=="capability" else "latest")
        vs=re.findall(r"(?<![\w.])\d{1,2}\.\d{1,2}(?:\.\d{1,3})?(?![\w.])",latest)
        plan={"query":" ".join([ent,intent]+(vs[:1] if kind=="version" and not re.search(r"最新|现在|現在|目前|current|latest|哪个|哪個|好一点|好一點",latest,re.I) else [])),"send_private_context":False,"prefer":"official vendor release docs"}
        return needs,plan
    plan=public_search_plan(latest) if needs else None
