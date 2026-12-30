"""Operator-controlled parking of an existing plain group draft. Never sends."""
from pathlib import Path

import studio_capture as capture
import studio_fields as fields


def location(live,scope):
    return Path(live)/("group-draft-"+scope+".txt")


def change(live,target,*,restore=False,expected=None):
    if (not capture.verify(target) or capture.known_name(target)!="FOOTBALL-GROUP"
            or target.kind!="group"):
        raise ValueError("群聊窗口已变化")
    path=location(live,target.id)
    def read_saved():
        return path.read_bytes().decode("utf8")
    current=fields.editor(target)
    if current is None or current!=fields.editor(target) or (expected is not None and current!=expected):
        raise ValueError("原稿未能逐字核对，已保留")
    if restore:
        text=read_saved()
        if current and current!=text:
            raise ValueError("输入框有新草稿，未覆盖")
        if not current and not fields.replace_editor(target,"",text):
            raise ValueError("恢复未确认，本机副本仍在")
        if fields.editor(target)!=text or fields.editor(target)!=text:
            raise ValueError("恢复未确认，本机副本仍在")
        path.unlink()
        return len(text)
    if not current.strip() or "\ufffc" in current or "@" in current:
        raise ValueError("仅支持无附件和提及的纯文字草稿")
    if path.exists():
        if read_saved()!=current:
            raise ValueError("已有另一份暂存稿，未覆盖")
    else:
        with path.open("xb") as stream:
            stream.write(current.encode("utf8"))
    if read_saved()!=current:
        raise ValueError("未核实本机副本，原稿保留")
    if not fields.replace_editor(target,current,"") or fields.editor(target)!="":
        raise ValueError("输入框发生变化，未确认移出，已保留本机副本")
    return len(current)
