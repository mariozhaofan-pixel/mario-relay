"""Prepare a private Studio workspace without opening WeChat or contacting providers."""
from __future__ import annotations

import argparse
from getpass import getpass
import json
from pathlib import Path
import shutil
import sys

ROOT = Path(__file__).resolve().parent


def initialize(root=ROOT):
    local = root / "local"
    data = root / "knowledge" / "local"
    local.mkdir(exist_ok=True)
    profile = local / "profile.json"
    if not profile.exists():
        shutil.copyfile(root / "examples" / "profile.example.json", profile)
    for path in (data / "assets", data / "skills" / "导演", data / "skills" / "编剧"):
        path.mkdir(parents=True, exist_ok=True)
    cards = data / "cards.json"
    if not cards.exists():
        cards.write_text("[]\n", encoding="utf-8")
    return profile


def save_key(name, value, root=ROOT):
    """Store only nonempty input and keep the previous key on an empty prompt."""
    if not value.strip():
        return False
    import win32crypt
    key = value.strip()
    payload = key.encode("ascii") if name == "xai" else json.dumps(["", 0, key]).encode("utf-8")
    sealed = win32crypt.CryptProtectData(payload, "Mario Studio", None, None, None, 1)
    dest = root / "local" / (name + ".dpapi")
    temporary = dest.with_suffix(".tmp")
    temporary.write_bytes(sealed)
    temporary.replace(dest)
    return True


def check():
    if sys.platform != "win32" or sys.maxsize <= 2**32:
        raise SystemExit("请使用 64 位 Windows 和 64 位 Python 3.12")
    import cv2
    import numpy
    import onnxruntime
    import pypdf
    import rapidocr_onnxruntime
    import requests
    from bs4 import BeautifulSoup
    from jev_reader.ocr import Reader
    from knowledge import rag
    import relay_grok_api
    import studio_app
    import studio_openlux
    import studio_send
    from studio_profile import PROFILE, PROFILE_PATH

    studio_send.primitives()
    relay_grok_api.load_config()
    cards = rag.load_cards()
    binaries = [studio_app.SHELL, ROOT / "build" / "wgc-probe" / "StudioDynamic.exe"]
    binaries.extend(studio_app.SHELL.parent / name for name in (
        "Microsoft.Web.WebView2.Core.dll", "Microsoft.Web.WebView2.WinForms.dll",
        "WebView2Loader.dll", "ReadChatFields.ps1",
    ))
    missing = [str(path.relative_to(ROOT)) for path in binaries if not path.is_file()]
    if missing:
        raise SystemExit("请运行仓库根目录的 build-windows.ps1 补齐 " + ", ".join(missing))
    print("Studio 依赖、原生组件和本地配置格式检查通过")
    print("本机配置", "已创建" if PROFILE_PATH.is_file() else "待初始化")
    print("已填写的窗口标题", sum(bool(v) for k, v in PROFILE.items() if k.endswith("_title")))
    print("本机知识卡", len(cards))
    print("Grok", "已配置" if relay_grok_api.configured() else "待配置")
    print("OpenLux", "已配置" if studio_openlux.configured() else "未配置，可选")
    print("检查未调用外部 API，未读取微信窗口。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    modes = parser.add_mutually_exclusive_group()
    modes.add_argument("--init-only", action="store_true", help="创建本地目录与空白模板")
    modes.add_argument("--check", action="store_true", help="离线检查依赖和配置状态")
    args = parser.parse_args()
    if args.check:
        check()
        return
    initialize()
    print("填写 local/profile.json。知识卡与 Skill 请放在 knowledge/local/。")
    if args.init_only:
        return
    if not sys.stdin.isatty():
        raise SystemExit("请在交互式终端运行，或用环境变量配置密钥")
    print("密钥只保存给当前 Windows 用户。直接回车可保留原值。")
    for name, label in (("xai", "Grok"), ("openlux", "OpenLux（可选）")):
        if save_key(name, getpass(label + " API Key > ")):
            print(label, "已保存")
    print("完成后运行 start.cmd。")


if __name__ == "__main__":
    main()
