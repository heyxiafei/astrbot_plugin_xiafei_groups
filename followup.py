"""A4 单轮指代。只保留资料引用，不保留问题、答复、昵称或成员资料。"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

if __package__:
    from . import adaptive, group_space, library
    from .preview import _UNSAFE, result, space_preview
else:
    import adaptive
    import group_space
    import library
    from preview import _UNSAFE, result, space_preview

TTL = 600
LIMIT = 512


def question(text, previous=None):
    if not isinstance(text, str) or len(text) > 80 or not text.isprintable():
        return ""
    if (previous and previous.probe and not _UNSAFE.search(library.normalize(text))
            and adaptive.direct_answer(text, previous.probe)):
        return "calibrate"
    if len(text) > 48:
        return ""
    phrase = library.normalize(text).rstrip("?。!")
    if phrase in ("那怎么装", "那怎么安装", "那怎么组装", "那怎么装配"):
        return "assembly"
    if phrase in ("链接呢", "出处呢", "来源呢"):
        return "source"
    return "retell" if adaptive.retell(text) else ""


@dataclass(frozen=True)
class Reference:
    item: str
    version: bytes
    printing: bool = False
    probe: str = ""


@dataclass(frozen=True)
class Hint:
    item: str
    version: bytes
    level: str
    parent: str = ""


@dataclass
class Turn:
    at: int
    source: str
    ref: Reference | Hint | None = None
    claimed: bool = False


class Recent:
    """宿主在事件循环内操作，管理台在草稿锁内操作。对象身份防止迟到回执复活旧话题。"""

    def __init__(self):
        self.items = {}

    def get(self, scope, now):
        for k, turn in list(self.items.items()):
            if not 0 <= now - turn.at < TTL:
                del self.items[k]
        return self.items.get(scope)

    def start(self, scope, now, source, ref=None):
        self.items.pop(scope, None)
        if len(self.items) >= LIMIT:
            del self.items[next(iter(self.items))]
        turn = self.items[scope] = Turn(now, source, ref)
        return turn

    def discard(self, scope, turn):
        if self.items.get(scope) is turn:
            self.items.pop(scope, None)


def _assembly(work, rows):
    # 以作品的完整题名作关联键。通用别名、模糊命中、多个归属都不推断。
    if work["type"] != "work":
        return None
    title = library.normalize(work["title"])
    if len(title) < 2:
        return None
    matches = []
    for row in rows:
        if row["type"] != "tutorial" or not re.search(r"装配|组装|安装", row["title"]):
            continue
        aliases = {library.normalize(a) for a in row["aliases"]}
        if title in aliases:
            owners = [w for w in rows if w["type"] == "work" and library.normalize(w["title"]) in aliases]
            if len(owners) != 1:
                return None
            matches.append(row)
    return matches[0] if len(matches) == 1 else None


def resolve(payload, previous=None, *, lookup=None, load_library=None, hint=None, confirmed=None):
    """与 A4 同一次读取、同一审批范围。返回绑定快照、答复、可在送达后记录的引用。"""
    catalog = payload.get("library")

    def load():
        nonlocal catalog
        catalog = load_library()
        return catalog

    space, answer = space_preview(payload, lookup=lookup, load_library=load if load_library else None)
    kind = question(payload.get("text"), previous)
    if not space or (not kind and answer["reason"] != "library"):
        return space, answer, None
    if kind and answer["reason"] != "not_requested":
        return space, answer, None  # 非点名、非法时钟等仍沿用原静默结果
    silent = space, result(reason="no_reference"), None
    room = space["group"]
    if (not space["features"]["library"] or not group_space.allowed(payload.get("library_groups"), room)
            or payload.get("mode") != "mention" or payload.get("mention") is not True):
        return silent
    rows = adaptive.scoped_rows(space, catalog, payload["now"], _UNSAFE) or []
    # 版本覆盖本群已审候选集，新增同名作品、换教程或改别名也会失效。
    digest = hashlib.sha256(json.dumps([space, rows], sort_keys=True, allow_nan=False).encode()).digest()
    if not kind:
        item = answer["library_ids"][0]
        # 只有双开关、已审差异正文、本人没有明确要求或相反证据时，才读取历史。
        # confirmed 是宿主或合成预览提供的只读回调，绝不从消息 payload 取值。
        if answer.get("probe") and not adaptive.evidence(payload["text"]):
            row = next(r for r in rows if r["id"] == item)
            recent = (hint and hint.item == item and hint.version == digest
                      and hint.level in ("beginner", "advanced"))
            source = None
            if recent:
                source = (hint.level, None)
            elif confirmed:
                source = confirmed(row)
            if source:
                level, expiry = source
                answer = adaptive.render(row, payload["text"], space["answer_policy"], result, level=level)
                answer["history" if recent else "confirmed"] = True
                if expiry is not None:
                    answer["valid_until"] = expiry
        return space, answer, Reference(item, digest, "used_detail" in answer, answer.get("probe", ""))
    if not previous or previous.version != digest:
        return silent
    row = next((r for r in rows if r["id"] == previous.item), None)
    if row is None:
        return silent
    if kind == "calibrate":
        policy = space.get("answer_policy", {})
        if not previous.printing or adaptive.calibration_topic(row, policy) != previous.probe:
            return silent
        choice = adaptive.direct_reply(payload["text"], previous.probe)
        if not choice:
            return silent
        answer = adaptive.render(row, payload["text"], policy, result, level=choice.level)
        answer["calibrated"] = True
        if choice.evidence:
            answer["evidence"] = choice.evidence
    elif kind == "retell":
        if not previous.printing or "answer_policy" not in space:
            return silent
        answer = adaptive.render(row, payload["text"], space["answer_policy"], result)
    elif kind == "assembly":
        tutorial = _assembly(row, rows)
        if not tutorial:
            return silent
        answer = library.respond([tutorial], ("tutorial", library.normalize(row["title"])), result)
        answer = adaptive.style_single(answer, space, [tutorial])
    else:
        answer = result(f"{row['title']}\n来源 {row['url']}", "source",
                        library_ids=[row["id"]], links=[row["url"]])
    return space, answer, None
