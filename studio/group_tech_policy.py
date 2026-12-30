"""Extract public product and version terms for a source check."""
import re
TECH = re.compile(r"AIGC|(?<![A-Za-z])AI(?![A-Za-z])|GPT|Claude|Gemini|Codex|Astra|Opus|Sonnet|Seedance|Kling|Sora|Midjourney|Qwen|DeepSeek|Blender|Unreal|UE5|Three\.js|GLSL|Python|JavaScript|TypeScript|React|Node\.?js|FFmpeg|MCP|RAG|LLM|API|SDK|CLI|Agent|Skill|prompt|workflow|token|context|diffusion|LoRA|Docker|GitHub|npm|pip|GPU|CUDA|JSON|SQL|WebSocket|OAuth|模型|智能体|工作流|技能包|提示词|上下文|检索增强|向量|编程|代码|脚本|函数|参数|调试|报错|工具调用|接口|部署|架构|并发|训练|推理|算力|开源|镜头|分镜|导演|编剧|剧本|影视|光影|视频|图像|动画|建模|渲染|骨骼|材质|游戏开发|后期|转场|色彩|构图|配音|音效|帧率|幀率|时间线|時間線|一致性|快门|快門|fps|ISO|焦距|光圈",re.I)
CURRENT = re.compile(r"最新|現在|现在|目前|今天|刚刚|剛剛|最近|新版本|更新|发布|發佈|上线|上線|价格|價格|收费|收費|价格|额度|額度|限制|排行|榜单|榜單|可用|支持了|支援了|正式|开放|開放|current|latest|recent|release|pricing|quota|benchmark|SOTA",re.I)
URL = re.compile(r"https?://[^\s<>\]\)\"'，。；]+",re.I)

def public_search_plan(text):
    if not text or URL.search(text) or "@" in text:
        return None
    terms=list(dict.fromkeys(m.group(0) for m in TECH.finditer(text)))
    if not terms:
        return None
    versions=re.findall(r"(?<![\d.])\d{1,2}\.\d{1,2}(?:\.\d{1,3})?(?![\d.])",text)
    intent=list(dict.fromkeys(m.group(0) for m in CURRENT.finditer(text)))
    return {"query":" ".join(terms+versions+intent)[:240],"send_private_context":False}
