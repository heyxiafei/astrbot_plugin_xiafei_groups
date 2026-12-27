"""本群资料。只匹配标题和审核过的别名，不从答案正文推断主题。"""

from __future__ import annotations

import json
import os
import re
import stat
import unicodedata
from collections import Counter

LIMIT = 200_000
LABEL = {"work": "作品", "tutorial": "教程", "faq": "常见问题"}
_KIND = {"作品": "work", "模型": "work", "教程": "tutorial", "常见问题": "faq", "faq": "faq", "资料": ""}
_TOPIC = r"\w{0,48}?"
_COMMAND = re.compile(rf"(?:查找?|搜一下|搜索|找)(?:一下)?(作品|模型|教程|常见问题|faq|资料)[:：]?({_TOPIC})")
_DOWNLOAD = re.compile(rf"({_TOPIC})的?(?:模型|作品)(?:下载链接|链接|地址|在哪(?:里|儿)?(?:下载|找)?|哪里下载|怎么下载|怎么下|下载)")
_GUIDE = re.compile(rf"(?:有没有|有)?({_TOPIC})教程(?:在哪(?:里)?|怎么找|有没有)?")
_FAQ = re.compile(rf"({_TOPIC})(?:怎么办|怎么处理|怎么解决|如何解决|咋办)")
_DECLINE = re.compile(r"不想|不要|不用|不必|不需要|不是|别|没让|没叫|拒绝|取消|暂停|无需|停止|请勿|"
                      r"转述|转发|原话|引用|听说|说|提到|问|让我|叫我|举例|假如|如果|测试一下|"
                      r"总结|摘要|资讯|私聊|其他群|所有记录|发文件")
_URL = re.compile(
    r"https://(?:[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?\.)+[a-z]{2,32}"
    r"(?::443)?(?:/[a-z0-9._~/-]*)?", re.ASCII | re.I
)


def normalize(s):
    return "".join(unicodedata.normalize("NFKC", s).casefold().split())


def query(text):
    """返回类型、完整检索词。对非指令式的日常求助，仅接受打印相关问题。"""
    raw = normalize(text)
    s = raw.rstrip("?!。")
    s = re.sub(r"^(?:请问|麻烦|请)?(?:帮我|帮忙|想问下|我想找)?[，,]?", "", s)
    s = re.sub(r"[呢吗呀啊吧]$", "", s)
    if _DECLINE.search(s.replace("常见问题", "")):
        return None
    if m := _COMMAND.fullmatch(s):
        kind, topic = _KIND[m[1]], m[2]
    elif (m := _GUIDE.fullmatch(s)) and (
        s.startswith("有没有") or not s.endswith("教程") or raw.rstrip("!。").endswith(("吗", "呢", "?"))
    ):
        kind, topic = "tutorial", m[1].removesuffix("的")
    elif m := _DOWNLOAD.fullmatch(s):
        kind, topic = "work", m[1]
    elif m := _FAQ.fullmatch(s):
        kind, topic = "faq", m[1]
        if not re.search(r"拉丝|翘边|堵头|喷嘴|打印|耗材|切片|断料|pla|petg|abs|tpu", topic):
            return None
    elif re.fullmatch(r"(?:pla|petg|abs|tpu)?(?:拉丝|翘边|堵头|断料)", s):
        kind, topic = "faq", s
    else:
        return None
    if kind == "tutorial":
        topic = topic.replace("的装配", "装配").removesuffix("的教程")
    if topic and (len(topic) < 2 or not topic.isalnum()):
        return None
    return kind, topic


def enabled(groups, room):
    return (isinstance(groups, list) and room in groups
            and all(isinstance(g, str) and g.strip() == g and g and "*" not in g for g in groups))


def _object(pairs):
    row = dict(pairs)
    if len(row) != len(pairs):
        raise ValueError("重复字段")
    return row


def load(directory):
    """拒绝目录或文件软链接、非常规文件、超长和歧义 JSON。无效文件不作空库。"""
    try:
        if directory.resolve(strict=True) != directory:
            return None
        parent = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open("library.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(fd, "rb") as f:
            info = os.fstat(f.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT or info.st_nlink != 1:
                return None
            data = f.read(LIMIT + 1)
        if len(data) == info.st_size:
            return json.loads(data.decode("utf-8"), object_pairs_hook=_object)
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _valid_url(url):
    if not isinstance(url, str) or len(url) > 280 or not _URL.fullmatch(url):
        return False
    host = url.split("/")[2].split(":")[0].lower()
    return len(host) <= 253 and not host.endswith((".local", ".localhost", ".internal", ".lan", ".test", ".invalid"))


def _plain(s, limit, unsafe):
    return (isinstance(s, str) and 0 < len(s) <= limit and s.strip() == s and s.isprintable()
            and not unsafe.search(normalize(s)) and not re.search(r"[@<>]|://", s))


def approved(rows, room, unsafe):
    if not isinstance(rows, list) or len(rows) > 500:
        return None
    scoped = [r for r in rows if isinstance(r, dict) and enabled(r.get("groups"), room)
              and isinstance(r.get("id"), str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", r["id"])]
    # 同群重复 ID 可能含撤销记录，不能采用先到或后到的一条。
    counts = Counter(r["id"] for r in scoped)
    valid = []
    for r in scoped:
        names = r.get("aliases")
        if (counts[r["id"]] == 1 and r.get("approved") is True and r.get("recalled", False) is False
                and isinstance(r.get("type"), str) and r["type"] in LABEL and _valid_url(r.get("url"))
                and _plain(r.get("content"), 180, unsafe) and _plain(r.get("title"), 60, unsafe)
                and isinstance(names, list) and 1 <= len(names) <= 12
                and all(_plain(a, 48, unsafe) and normalize(a).isalnum() for a in names)):
            valid.append(r)
    return valid


def respond(rows, request, result, lookup=None):
    if request is None:
        return result(reason="not_requested")
    kind, topic = request
    candidates = [r for r in rows if not kind or r["type"] == kind]
    names = {r["id"]: [normalize(n) for n in [r["title"], *r["aliases"]]] for r in candidates}
    if topic:
        # 宿主先用本地 FTS5 召回。两种入口都核对完整短语，拒绝单字或局部重叠猜测。
        hits = lookup(names, topic) if lookup and names else names
        candidates = [r for r in candidates if r["id"] in hits and any(topic in n for n in names[r["id"]])]
        exact = [r for r in candidates if topic in names[r["id"]]]
        candidates = exact or candidates
    if not candidates:
        return result("本群暂时没有匹配的已审核资料。", "library_empty")
    if len(candidates) > 1 or not topic:
        choices = candidates[:3]
        titles = "\n".join(f"· {LABEL[r['type']]}  {r['title']}" for r in choices)
        return result(f"想查哪一条？请带上名称再问。\n{titles}", "library_choices",
                      library_ids=[r["id"] for r in choices])
    row = candidates[0]
    return result(f"{row['title']}\n{row['content']}\n来源 {row['url']}", "library",
                  library_ids=[row["id"]], links=[row["url"]])


def menu(rows):
    kinds = {r["type"] for r in rows}
    commands = [f"「查{label} 关键词」" for kind, label in LABEL.items() if kind in kinds]
    return "\n本群可用" + "、".join(commands) + "。" if commands else ""
