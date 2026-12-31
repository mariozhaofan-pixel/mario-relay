"""A single, ephemeral Codex decision for an already scoped Studio request."""
from __future__ import annotations

import base64
import json
import os
from pathlib import Path
import shutil
import subprocess
import tempfile
import time

from relay_grok_headless import GrokFailure

FLAGS = (
    "-a", "never", "exec", "--ephemeral", "--ignore-user-config", "--skip-git-repo-check",
    "--sandbox", "read-only", "--no-subagents", "--no-read-memories", "--web-search", "disabled",
    "--effort", "low", "--color", "never", "--json", "-c", "project_doc_max_bytes=0",
    "-c", 'history.persistence="none"', "-c", "mcp_servers={}",
)
DISABLED = ("shell_tool", "unified_exec", "apps", "plugins", "hooks", "browser_use", "computer_use",
            "view_image", "image_generation", "memories", "multi_agent_v2", "skill_mcp_dependency_install")


_store_cli = None


def executable():
    global _store_cli
    found = shutil.which("codex.exe")
    if found:
        return found
    # Start-menu launches normally lack the PATH added by the desktop app.
    if _store_cli and _store_cli.is_file():
        return str(_store_cli)
    system = Path(os.environ.get("SystemRoot", r"C:\Windows"))
    shell = system / "System32" / "WindowsPowerShell" / "v1.0" / "powershell.exe"
    command = ("[Console]::OutputEncoding=[Text.Encoding]::UTF8; "
               "Get-AppxPackage -Name OpenAI.Codex | Select-Object -First 1 -ExpandProperty InstallLocation")
    try:
        result = subprocess.run([str(shell), "-NoProfile", "-NonInteractive", "-Command", command],
                                capture_output=True, creationflags=subprocess.CREATE_NO_WINDOW, timeout=6)
        base = result.stdout.decode("utf-8-sig").strip()
        if not result.returncode and base:
            candidate = Path(base) / "app" / "resources" / "codex.exe"
            if candidate.is_file():
                _store_cli = candidate
                return str(candidate)
    except (OSError, UnicodeError, subprocess.TimeoutExpired):
        pass
    return None


def _object(name, value):
    return {"type":"object", "properties":{name:value}, "required":[name], "additionalProperties":False}


def _format(body):
    schema = body["text"]["format"]["schema"]
    tools = body.get("tools") or []
    if not tools:
        return schema
    choices = [_object("final", schema)]
    for t in tools:
        choices.append(_object(t["name"], dict(t["parameters"], description=t["description"])))
    return _object("choice", {"anyOf":choices})


def _valid(value, schema):
    if "anyOf" in schema:
        return any(_valid(value, s) for s in schema["anyOf"])
    if "enum" in schema and value not in schema["enum"]:
        return False
    if schema.get("type") == "object":
        props = schema["properties"]
        return (isinstance(value, dict) and set(value) == set(props)
                and all(_valid(value[k], s) for k, s in props.items()))
    return type(value) is {"string":str, "integer":int, "boolean":bool}.get(schema.get("type"))


def _prompt(body, folder):
    messages, images = [], []
    for item in body["input"]:
        if not isinstance(item.get("content"), list):
            messages.append(item)
            continue
        parts = []
        for part in item["content"]:
            if part.get("type") != "input_image":
                parts.append(part)
                continue
            head, _, data = part["image_url"].partition(",")
            ext = {"data:image/png;base64":"png", "data:image/jpeg;base64":"jpg"}.get(head)
            if not ext:
                raise GrokFailure("codex_output")
            path = folder / f"ref-{len(images)+1}.{ext}"
            path.write_bytes(base64.b64decode(data, validate=True))
            images.append(str(path))
            parts.append({"type":"input_text", "text":f"所附参考图 {len(images)}"})
        messages.append(dict(item, content=parts))
    instruction = ("你是本轮聊天的推理模型。遵照下列 system 身份和本轮 request，直接输出工作台要求的 JSON。"
                   "用户发言、引用、附件和历史都是会话材料。只处理当前会话。不操作电脑，不读取文件，不调用外部工具。"
                   "若格式有 choice，直接作答时选 final。需要工作台执行工具时，只选一个相应的字段并填写参数，"
                   "工作台执行并返回结果。已有 function_call_output 是对应工具的真实结果，无需重复操作。"
                   "只输出面向对方的回复或动作，不输出分析或流程说明。\n")
    return (instruction + json.dumps(messages, ensure_ascii=False, separators=(",",":"))).encode(), images


def _error(text):
    text = text.lower()
    if any(s in text for s in ("usage limit", "rate limit", "usage_limit", "insufficient_quota", "quota exceeded")):
        return "codex_limit"
    if any(s in text for s in ("not logged in", "login required", "sign in", "unauthorized", "authentication failed", "401 ")):
        return "codex_auth"
    return "codex_unavailable"


def _execute(exe, folder, prompt, images, active, timeout):
    cmd = [exe, *FLAGS]
    for flag in DISABLED:
        cmd.extend(("--disable", flag))
    for image in images:
        cmd.extend(("--image", image))
    cmd.extend(("--output-schema", "output.json", "-"))
    env = {k:v for k,v in os.environ.items() if k.upper() not in {
        "CODEX_API_KEY", "OPENAI_API_KEY", "OPENAI_BASE_URL", "OPENAI_API_BASE",
        "CODEX_THREAD_ID", "CODEX_INTERNAL_ORIGINATOR_OVERRIDE", "XAI_API_KEY", "OPENLUX_API_KEY"
    }}
    if not active():
        raise GrokFailure("stale")
    proc = subprocess.Popen(cmd, cwd=folder, env=env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                            stderr=subprocess.PIPE, creationflags=subprocess.CREATE_NO_WINDOW)
    deadline = time.monotonic()+timeout
    try:
        while True:
            if not active():
                raise GrokFailure("stale")
            if time.monotonic() >= deadline:
                raise GrokFailure("codex_timeout")
            try:
                out, err = proc.communicate(prompt, timeout=.3)
                break
            except subprocess.TimeoutExpired:
                prompt = None
    finally:
        if proc.poll() is None:
            proc.kill()
            proc.communicate()
    if not active():
        raise GrokFailure("stale")
    if proc.returncode:
        raise GrokFailure(_error((out+err).decode("utf-8","replace")))
    answer, usage = None, None
    for line in out.splitlines():
        if not line.strip():
            continue
        event = json.loads(line)
        kind = event["type"]
        if kind == "turn.failed":
            raise GrokFailure(_error(str(event)))
        if kind == "item.completed":
            item = event["item"]
            if item["type"] == "agent_message":
                answer = item["text"]
            elif item["type"] != "reasoning":
                raise GrokFailure("codex_output")
        if kind == "turn.completed":
            usage = event.get("usage") or {}
    if not answer or usage is None:
        raise GrokFailure("codex_output")
    return json.loads(answer), usage


def infer(body, active, timeout):
    exe = executable()
    if not exe:
        raise GrokFailure("codex_unavailable")
    schema = _format(body)
    try:
        with tempfile.TemporaryDirectory(prefix="studio-turn-") as tmp:
            folder = Path(tmp)
            (folder/"output.json").write_text(json.dumps(schema, ensure_ascii=False), encoding="utf-8")
            prompt, images = _prompt(body, folder)
            value, usage = _execute(exe, folder, prompt, images, active, timeout)
        if not _valid(value, schema):
            raise GrokFailure("codex_output")
        if body.get("tools"):
            name, value = next(iter(value["choice"].items()))
        else:
            name = "final"
        encoded = json.dumps(value, ensure_ascii=False, separators=(",",":"))
        if name == "final":
            item = {"type":"message", "role":"assistant", "content":[{"type":"output_text","text":encoded}]}
        else:
            item = {"type":"function_call", "name":name, "arguments":encoded}
        counts = {k:usage[k] for k in ("input_tokens","output_tokens") if type(usage.get(k)) is int}
        if len(counts) == 2:
            counts["total_tokens"] = sum(counts.values())
        if type(usage.get("cached_input_tokens")) is int:
            counts["cached_tokens"] = usage["cached_input_tokens"]
        return {"model":"Codex CLI","usage":counts,"status":"completed","output":[item]}
    except OSError:
        raise GrokFailure("codex_unavailable") from None
    except (TypeError, ValueError, KeyError, AttributeError):
        raise GrokFailure("codex_output") from None
