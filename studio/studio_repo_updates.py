"""Resolve Mario's public projects locally, then check GitHub by repository name."""
from __future__ import annotations

import re
import unicodedata
from datetime import datetime, timedelta, timezone

import studio_repo_index as index


_REPO = re.compile(r"仓库|倉庫|公开的?库|公開的?庫|开源|開源|github|(?<![a-z])repos?(?![a-z])|skills?|技能|插件|项目|項目", re.I)
_UPDATE = re.compile(r"更新|迭代|最新|新版|版本|改了|变动|變動|改动|改動|有变化|有變化|上新|发版|發版|发布了|發布了|提交|推送|修了|changelog|release|updates?|commits?|what.s new", re.I)
_CHECK = re.compile(r"核[对對查实實]|查|看一?下|看看|翻一?下|去.{0,6}(?:看|翻|瞅|找|瞧|搜|拉)|访问|訪問|最近|近[几幾]天|这两天|這兩天|今天|这周|這週|[几幾]号|什么时候|什麼時候|多久|进展|進展|动态|動態|有新的|动静|動靜|latest|recent", re.I)
_OWNER = re.compile(r"mario|分身|你|咱|自己|作者", re.I)
_CATALOG = re.compile(r"有哪些|哪[几幾]个|多少|全部|所有|列出|清单|清單|目录|目錄|列表|有什么|有什麼|有啥|还有哪些|推薦|推荐|一共|都有什么|都有哪些", re.I)
_REFERENCE = re.compile(r"^(?:那|这个|這個|那个|那個|它|上面|刚才|剛才|有[没沒]有|[几幾]点|[哪几幾]版|什么变化|什麼變化|改了啥).{0,10}$")
_ASK_TO_CHECK = re.compile(r"可以去|能去|去.{0,4}(?:翻|看|拉|瞅|搜|找|确认|確認|瞧)")
_BJ = timezone(timedelta(hours=8))


def _compact(value):
    return "".join(unicodedata.normalize("NFKC", value).lower().split())


def _named(text):
    """Prefer a complete slug and the most specific non-overlapping aliases."""
    key = _compact(text)
    hits = []
    for row in index.catalog()["repos"]:
        name = row["name"]
        for term in (name, row["title"], *row["aliases"]):
            term = _compact(term)
            start = key.find(term)
            if term and start >= 0:
                hits.append((start, start + len(term), name))
    chosen = []
    for start, end, name in sorted(hits, key=lambda x: x[0] - x[1]):
        if not any(start < b and end > a for a, b, _ in chosen):
            chosen.append((start, end, name))
    return tuple(dict.fromkeys(n for _, _, n in sorted(chosen)))[:3]


def _foreign(text):
    return any(owner.casefold() != index.OWNER.casefold() for owner in re.findall(r"github\.com/([\w.-]+)/", text, re.I))


def previous_requests(records, speaker, received_at):
    return [r["text"] for r in reversed(records) if r["direction"]=="left"
            and (speaker is None or r["speaker"]==str(speaker))
            and (received_at is None or received_at-r["at"]<=300)][:3]


def targets(text, *, quote="", previous=(), owner=False, tool=False):
    """A fresh query picks its own topic. Short follow-ups may inherit one."""
    query = _compact(text)
    if not index.OWNER or not query or _foreign(query):
        return ()
    discussion = bool(_REPO.search(query))
    update = bool(_UPDATE.search(query) or re.search(r"有新(?:仓库|倉庫|项目|項目|skill)|新增", query))
    cited = bool(quote and not _foreign(quote) and _REPO.search(quote))
    followup = bool(_ASK_TO_CHECK.search(query) or _REFERENCE.search(query))
    if not (update or _CHECK.search(query) or tool or (cited and followup)):
        return ()
    named = _named(query)
    exact = any(n.lower() in query for n in named)
    if not owner and re.search(r"我(?:的|自己[的]?)?(?:仓库|倉庫|github|skill)", query) and not _OWNER.search(query):
        return ()
    if named and (discussion or exact or (tool and _OWNER.search(query)) or
                  (update and re.search(r"导演|導演|编剧|編劇|可[灵靈]|清理器|维权|拼图", query)
                   and not re.search(r"模型|平台|api|价格|價格|额度|剧本|劇本|分镜稿|設計稿|设计稿",query))):
        return named
    if cited:
        quoted = _named(quote)
        if quoted:
            return quoted
    # Resolve the project locally. Only names from the public index leave the process.
    elliptical = re.fullmatch(r"(?:那|它|这个|這個|那个|那個|之前的|上次的|最近|今天|刚才|剛才|具体|具體|有|又|有没|有没有|有沒有|还|再)*(?:更新|新版|发版|改了|发布|版本|提交|改动|什么变化|最新).{0,10}",query)
    if not named and (cited or elliptical or (followup and not discussion)):
        for earlier in previous:
            if _foreign(earlier):
                break
            if _REPO.search(earlier):
                recent = _named(earlier)
                if recent:
                    return recent
                if not cited:
                    return ("*",) if _OWNER.search(earlier) else ()
            if not cited:
                break
    if cited:
        return ("*",)
    if not discussion:
        return ()
    generic = r"(?:github|仓库|倉庫|公开的?库|公開的?庫|开源项目|開源項目|skills?|技能)"
    profile = (re.search(r"mario|分身",query) or
               re.search(r"(?:你|咱|自己|作者)(?:们|們|自己|的|公开|公開|开源|開源|全部|所有|最近|那个|那個|的那几个|在|去|上|写的|做的)*"+generic,query)
               or (owner and re.search(r"我(?:的|自己|公开|公開|开源|開源|所有)*"+generic,query)))
    if profile or re.fullmatch(generic + r"(?:有|最近|又|的|是否|有没有|有沒有|最新|什么|什麼)*更新.{0,8}",query):
        return ("*",)
    return ()


def local_facts(text, *, tool=False):
    """Supply only relevant public entries. The complete list is opt-in."""
    if not text or _foreign(text):
        return []
    cat = index.catalog()
    query = _compact(text)
    topic = bool(_REPO.search(query))
    if not (topic or tool or re.search(r"地址|链接|鏈接|网址|網址|下载|下載|安装|安裝", query)
            or "-" in query):
        return []
    names = _named(query)
    rows = cat["repos"]
    if not rows:
        return []
    if names and (topic or tool or _OWNER.search(query) or any(n.lower() in query for n in names)):
        return [dict(scope="public", text=f"{r['title']} · {r['name']}。{r['description'][:180]} {r['url']}",
                     freshness="GitHub 项目索引 " + cat["checked_at"][:10])
                for r in rows if r["name"] in names]
    if not (topic and _CATALOG.search(query) and (_OWNER.search(query) or tool or "库" in query or "庫" in query)):
        return []
    titles = "、".join(r["title"] for r in rows)
    return [dict(scope="public", text=f"Mario 公开仓库共 {len(rows)} 个，含工具与 Skill。{titles}。{index.HOME}",
                 freshness="GitHub 目录 " + cat["checked_at"][:10])]


def _stamp(iso):
    return datetime.fromisoformat(iso.replace("Z", "+00:00")).astimezone(_BJ).strftime("%Y-%m-%d %H:%M")


def lookup(names, active):
    """Only a canonical public slug can reach the per-repository feed reader."""
    if not names or not active():
        return []
    overview = tuple(names) == ("*",)
    if overview:
        if not index.refresh_directory() or not active():
            return []
        names = [r["name"] for r in index.catalog()["repos"][:3]]
    updates = index.refresh(names)
    if not active():
        return []
    facts = []
    for name in names:
        hit = updates.get(name, {})
        commit, release = hit.get("commit"), hit.get("release")
        if not (commit or release):
            continue
        stamp = _stamp(hit["verified_at"])
        lines = [f"{name} · 北京时间 {stamp} 核查"]
        if overview:
            lines[0] += f" · 共 {len(index.catalog()['repos'])} 个公开仓库，按推送时间取最近三个"
        if commit:
            lines.append(f"默认分支提交 {_stamp(commit['at'])} {commit['url'].split('/')[-1][:8]} {commit['title'][:140]}")
            if not overview:
                lines.extend(f"{_stamp(c['at'])} {c['title'][:96]}" for c in hit.get("recent", []))
        else:
            lines.append("未核实默认分支提交")
        if release:
            lines.append(f"GitHub Release {_stamp(release['at'])} {release['title']} {release['summary'][:100 if overview else 380]}")
        else:
            lines.append("发布页暂无 Release 条目" if "release" in hit else "未核实 Release")
        facts.append(dict(text="\n".join(lines), url=(release or commit)["url"], verified_at=stamp))
    return facts
