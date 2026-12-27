"""只读的分群资料。spaces.json 为绑定列表，字段见 tests/spaces.example.json。

时间均为 Unix 秒，expires_at 为开区间上限。library_ids 只引用 A3 的
library.json，须同时满足原有分群与审核条件。资讯只来自本绑定的 news。
"""
from __future__ import annotations

import json
import os
import re
import stat

if __package__:
    from . import adaptive, library
else:
    import adaptive
    import library

LIMIT = 2_000_000
FEATURES = {"summary", "digest", "news", "auto_news", "memory", "library", "guide"}
_FIELDS = {"platform_id", "account_id", "group", "enabled", "topic", "features",
           "memories", "library_ids", "news"}
_MEMORY = {"id", "title", "aliases", "content", "source", "approved", "recalled"}
_NEWS = {"title", "source", "ts", "url", "approved", "recalled"}
_ID = re.compile(r"[a-zA-Z0-9_-]{1,64}")
_ROOM = re.compile(r"[\w-]{1,128}@chatroom")


def load(directory):
    """只打开固定文件。拒绝软链、硬链、设备、重复键及超限输入。"""
    try:
        if directory.resolve(strict=True) != directory:
            return None
        parent = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fd = os.open("spaces.json", os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
        finally:
            os.close(parent)
        with os.fdopen(fd, "rb") as stream:
            info = os.fstat(stream.fileno())
            if not stat.S_ISREG(info.st_mode) or info.st_size > LIMIT or info.st_nlink != 1:
                return None
            data = stream.read(LIMIT + 1)
        if len(data) == info.st_size:
            rows = json.loads(data.decode("utf8"), object_pairs_hook=library._object)
            if isinstance(rows, list) and all(isinstance(row, dict) for row in rows):
                return rows
    except (OSError, ValueError, RuntimeError):
        pass
    return None


def _unique(values, pattern):
    return (isinstance(values, list) and all(isinstance(x, str) and pattern.fullmatch(x) for x in values)
            and len(set(values)) == len(values))


def allowed(groups, room):
    return _unique(groups, _ROOM) and room in groups


def _id(value):
    return (isinstance(value, str) and 0 < len(value) <= 128 and value.isprintable()
            and not re.search(r"[\s*/\\]|[.]{2}", value))


def _reviewed(row, fields, unsafe):
    return (isinstance(row, dict) and set(row) in (fields, fields | {"expires_at"})
            and type(row["approved"]) is bool and type(row["recalled"]) is bool
            and ("expires_at" not in row or type(row["expires_at"]) is int
                 and 0 < row["expires_at"] <= 4102444800)
            and library._plain(row["title"], 60, unsafe) and library._plain(row["source"], 40, unsafe))


def _valid(space, unsafe):
    if not isinstance(space, dict) or set(space) not in (_FIELDS, _FIELDS | {"answer_policy"}):
        return False
    if "answer_policy" in space and not adaptive.valid_policy(space["answer_policy"]):
        return False
    flags, entries, news = space["features"], space["memories"], space["news"]
    if not (_id(space["platform_id"]) and _id(space["account_id"]) and _unique([space["group"]], _ROOM)
            and type(space["enabled"]) is bool and library._plain(space["topic"], 60, unsafe)
            and isinstance(flags, dict) and set(flags) == FEATURES and all(type(v) is bool for v in flags.values())
            and _unique(space["library_ids"], _ID) and isinstance(entries, list) and isinstance(news, list)):
        return False
    names = set()
    for entry in entries:
        if not (_reviewed(entry, _MEMORY, unsafe) and library._plain(entry["content"], 380, unsafe)
                and isinstance(entry["aliases"], list) and len(entry["aliases"]) <= 12
                and all(library._plain(a, 48, unsafe) for a in entry["aliases"])):
            return False
        keys = {library.normalize(s) for s in [entry["title"], *entry["aliases"]]}
        if names & keys:
            return False
        names.update(keys)
    if not _unique([e["id"] for e in entries], _ID):
        return False
    urls = set()
    for item in news:
        if not (_reviewed(item, _NEWS, unsafe) and type(item["ts"]) is int
                and 0 < item["ts"] <= 4102444800 and library._valid_url(item["url"])
                and ".." not in item["url"].split("/") and item["url"] not in urls):
            return False
        urls.add(item["url"])
    return True


def select(payload, unsafe):
    """不按主题推断绑定。任一歧义或格式错误使整份配置失效。"""
    spaces = payload.get("spaces")
    if not isinstance(spaces, list) or not allowed(payload.get("allowed_groups"), payload.get("group")):
        return None
    index = {}
    for space in spaces:
        if not _valid(space, unsafe):
            return None
        identity = (space["platform_id"], space["account_id"], space["group"])
        if identity in index:
            return None
        index[identity] = space
    target = tuple(payload.get(k) for k in ("platform_id", "account_id", "group"))
    if not all(isinstance(v, str) for v in target):
        return None
    found = index.get(target)
    return found if found and found["enabled"] else None


def visible(entries, now):
    return [e for e in entries if e["approved"] and not e["recalled"]
            and ("expires_at" not in e or now < e["expires_at"])]


# 显式问群决定优先于群聊摘要；“刚才定了啥”仍由原摘要规则处理。
_QUESTIONS = {
    "新手入门": r"(?:新手|新人|小白|刚进群)(?:该|要|应该)?(?:怎么|如何|咋)入门|新手入门",
    "近期决定": r"(?:我们群|咱们群|咱群|本群|群里)(?:上次|最近|之前|近期)(?:最后)?"
                r"(?:决|敲)?定了(?:什么|啥)|(?:本群|群里)?近期决定",
    "群规": r"(?:我们群|咱们群|咱群|本群|群里)?(?:的)?(?:群规|群约定|群里约定)(?:是什么|是啥|有哪些|是什么样的)?",
}


def query(text):
    s = library.normalize(text).rstrip("?!。")
    s = re.sub(r"^(?:请问|请|麻烦)?(?:告诉我|说说|介绍一下)?[,]?", "", s)
    s = re.sub(r"[呢呀啊吧]$", "", s)
    for name, pattern in _QUESTIONS.items():
        if re.fullmatch(pattern, s):
            return name
    match = re.fullmatch(r"查群记忆:?([\w-]{2,48})", s)
    return match[1] if match else ""


def find(entries, topic):
    return next((e for e in entries if topic in {library.normalize(v) for v in [e["title"], *e["aliases"]]}), None)
