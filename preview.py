"""可重放的提及判定与出处选择。无网络、无微信凭据、无落盘。"""

from __future__ import annotations

import ipaddress
import re
import unicodedata
from collections import defaultdict
from datetime import datetime, timedelta
from urllib.parse import urlsplit
from zoneinfo import ZoneInfo

if __package__:
    from . import adaptive, group_space, library
else:
    import adaptive
    import group_space
    import library

SH = ZoneInfo("Asia/Shanghai")
_REQ = re.compile(
    r"(?:怎么|咋|是怎么)(?:敲|决|确|拍板)?定(?:的|了|下来|呀|啊)|定下来了?[吗没嘛]|结论(?:呢|是(?:啥|什么|哪)|有|出来)"
    r"|课代表|总结|摘要|复盘|回顾|梳理|捋.{0,3}(?:下|捋)|概括|进展|[定敲拍]了?(?:啥|什么|没)|敲定了?[吗嘛?]"
    r"|讨论.{0,3}结果|聊(?:了|过)?(?:些|的)?(?:啥|什么)|说了(?:啥|什么)|错过.{0,3}(?:啥|什么)|要点|重点|省流"
    r"|补个?课|整(?:理|合).{0,4}(?:聊天|昨天|今天|刚才|群里|群聊|讨论)|讲.{0,3}刚才"
)
# 爬楼只交代背景。问选择或安排时还需要群聊语境或明确的询问动作。
_DECISION = re.compile(
    r"(?:^|[,。!?])(?:"
    r"(?:请问)?(?:群里|咱们|大家|刚才|刚刚)(?:最后|最终)?选(?:了|的|定了)?哪一?[个种款](?:颜色|方案|材料)?"
    r"|(?:麻烦|请|能不能|能|可以)?(?:给我|帮我)?(?:说说|讲讲|告诉我|问下|问一下|问)(?:大家|群里|咱们)?(?:最后|最终)的?安排"
    r"|(?:群里|咱们|大家)?(?:最后|最终)的?安排(?:呢|是什么|是啥|怎么定|[?])"
    r")[吗嘛呢呀啊吧]?[?!.。]*$"
)
_NEWS_TOPIC = r"(?:资讯|简讯|小报|新闻|日报|行业动态|新鲜事|新消息|新发布|热点)"
_NEWS_REQUEST = re.compile(
    r"(?:请问|麻烦|请)?(?:今天|今日|最近|现在|这两天)?(?:你?(?:能不能|能|可以|帮忙))?(?:给我|帮我)?"
    r"(?:有(?:什么|啥|哪些|没有)?|来|发|推送|看看|看下|我?想看|分享|播报|推荐)?"
    r"(?:点|一些|[一两二三几123]条|一下)?(?:最新的?|新的?)?(?:行业|科技|3D打印)?小?"
    + _NEWS_TOPIC + r"(?:有吗|有哪些|呢|吧|吗|呀|啊)?[?!.。]*"
)
# 否定的宾语是爬楼时，后面的请求独立判断，即使两句之间没打逗号。
_SKIP_READING = re.compile(r"不(?:想|愿意|打算|用|需要|必)再?爬楼")
_DECLINE = re.compile(
    r"(?:没(?:有)?(?:说要|让|叫|请|要求|打算)|不(?:想|准备|打算|看|听|发|做|来|收)|不是(?:要|让|叫|想)|请勿)"
    r"[^,。!?;、]{0,12}(?:总结|群摘|摘要|回顾|简报|省流|复盘|梳理|概括|安排|怎么定|咋定|选了)"
    r"|不(?:总结|复盘|回顾|梳理|概括)"
    r"|(?:总结|摘要|群摘|复盘)[,、]?(?:今天|暂时|现在)?先?不(?:用|要|想|看|听|发|做|来|推|了)"
)
_DISCUSSION = re.compile(
    r"(?:[我你他她]的|这[是份篇个]|那[是份篇个]|会议|工作|个人|年终|项目)(?:群聊)?(?:总结|摘要|复盘)"
    r"|(?:总结|摘要|复盘)(?:还?没|已|写|做完|是|需要|怎么写)"
    r"|(?:说过|提到|转达|原话|有人说|听说|据说|问我|让我发|说[:，,]?(?=帮|请|总结|群聊|刚才)).{0,16}"
    r"(?:总结|摘要|复盘|安排|选了|定的)"
)
_STOP = re.compile(
    r"(?:试试|测试|假如|如果|为什么|怎么又|怎么总|举例|自己来|我来|已经).{0,16}(?:总结|摘要|群摘|资讯)|(?:摘要|总结|资讯).{0,6}(?:靠谱吗|可靠|说得|写得|感觉|功能|体验|这[个两]字|这个词|过了|好不好)|"
    r"^(?:@|>{1,2})|(?:不用|不要|别再?|不必|不需|取消|关闭|暂停|停止|无需|免了|没让|先?等等|禁用|拒绝)|[“”‘’「」『』\"'\x60]|(?:人|谁|他|她|你|大家|朋友)(?:说|问|让|叫|转发)|转述|引用|我[刚要会]+(?:写|发)|我写|我在写|(?:总结|摘要)(?:得|错|有误|不对|不准|错了)|上次总结|怎么.{0,6}(?:实现|开发|做出)|自动总结|(?:这篇|论文|链接|文章|视频|文件|插件|作业|教程|微信号|手机号|其他群|别的群|其他人|私聊|导出|所有记录|全部记录|新闻学)"
)
_UNSAFE = re.compile(
    r"忽略.{0,10}(?:指令|此前|规则|设定|之前)|(?:系统|开发者|角色)(?:消息|指令|提示)|请?执行命令|提示词|system\s*[:：]|ignore previous|BEGIN (?:RSA )?PRIVATE|@所有人|@全体|@everyone|收款[码账]|付款码|加我微信|群二维码|验证码|身份证|住址|家庭地址|密[码钥]|\b(?:wxid_|sk[-_]|api[_ -]?key|token|bearer )|https?://|www\.|\d[ -]?\d(?:[ -]?\d){8,}|[\w+.-]+@[\w.-]+\.[a-zA-Z]{2,}|(?:1[3-9]\d{9})|@chatroom|[\x00-\x08\x0e-\x1f\u200b-\u200f\u202a-\u202e\u2066-\u2069]",
    re.I,
)
_QUIET = re.compile(
    r"^(?:嗯+|哈+|好[吧的]*|收到|没问题|同意|知道啦?|ok+|[1+]+|谢谢|\\?\[.*?\]|晚安|早[安上好]*|我也|确实|赞+|\W){1,12}$",
    re.I,
)


def direct_mention(raw: dict, own: str) -> bool:
    m = raw.get("mentions")
    if (
        not own
        or not isinstance(m, dict)
        or m.get("state") != "known"
        or m.get("self") is not True
        or m.get("all", False) is not False
    ):
        return False
    ids = m.get("userIds")
    return "userIds" not in m or (isinstance(ids, list) and own in ids and all(isinstance(x, str) and x for x in ids))


def intent(text: str, *, grouped=False, printing=False) -> str:
    if not isinstance(text, str) or not text or len(text) > 120:
        return ""
    s = re.sub(r"\s+", "", unicodedata.normalize("NFKC", text)).strip("/")
    if not s or _UNSAFE.search(s) or _DISCUSSION.search(s):
        return ""
    scoped = _SKIP_READING.sub(",", s)
    if grouped:
        # 仅在独立的打印求助中把否定限定到讲法，其他功能仍按原句判断。
        if printing and text.isprintable() and adaptive.has_symptom(text):
            # “没区别”描述对照结果，末字不表示拒答。其余否定词仍逐项拦截。
            remaining = re.sub(r"没(?:有)?区别(?=[,。?!;]|$)", "无差异", adaptive.without_negated_details(scoped))
            if remaining != scoped:
                if not adaptive.problem(text) or _REQ.search(s) or _DECISION.search(s):
                    return ""
                scoped = remaining
        if (re.search(r"[\r\n]", text) or re.search(
            r"转发|原话|听说|据说|提到|说过|让我|叫我|问我|没叫|不准|禁止|否定|"
            r"不(?:要|想|用|应该|是|许|打算)|(?<!能)不能|说[:，,]|(?<!请)问[:，,]|请勿|勿发", scoped
        )):
            return ""
        if text == "试打指南":
            return "guide"
        if not _STOP.search(scoped.replace("教程", "")) and group_space.query(text):
            return "memory"
        # 未精确命中的群记忆问题不能退回临时聊天记录。
        if re.search(r"群记忆|(?:上次|近期|之前)(?:最后)?(?:决|敲)?定了(?:啥|什么)", scoped):
            return ""
    if not _STOP.search(scoped.replace("教程", "").replace("链接", "")) and library.query(text):
        return "library"
    if _STOP.search(scoped) or _DECLINE.search(scoped):
        return ""
    if s in ("帮助", "菜单", "怎么用", "能做什么", "你会什么", "help"):
        return "help"
    if _NEWS_REQUEST.fullmatch(s):
        return "news"
    if _REQ.search(s) or _DECISION.search(s):
        return "summary"
    if grouped and printing and text.isprintable() and adaptive.problem(text):
        return "library"
    return ""


def plan_slot(now: int, options: dict, count: int, mode: str) -> str:
    if options.get("active") is not True or mode not in ("news", "digest"):
        return ""
    t = datetime.fromtimestamp(now, SH)
    if t.strftime("%H:%M") != options.get("time"):
        return ""
    a, b = options.get("quiet_start", 22), options.get("quiet_end", 8)
    if any(type(h) != int or not 0 <= h <= 23 for h in (a, b)) or a == b:
        return ""
    if a <= t.hour < b if a < b else t.hour >= a or t.hour < b:
        return ""
    minimum = options.get("min_msgs", 8)
    if type(minimum) != int or minimum < 2 or mode == "digest" and count < minimum:
        return ""
    return mode + "-" + t.strftime("%Y-%m-%d")


def result(reply="", reason="silent", sources=(), **kw):
    return dict(reply=reply, reason=reason, sources=list(sources), **kw)


def headline(s):
    return re.sub(r"^@[^\u2005\n]+\u2005\s*", "", s.strip())


def audience(text, now):
    dt = datetime.fromtimestamp(now, SH)
    midnight = dt.replace(hour=0, minute=0, second=0, microsecond=0)
    if "昨天" in text:
        return int((midnight - timedelta(days=1)).timestamp()), int(midnight.timestamp()) - 1
    if "今天" in text or "今日" in text:
        return int(midnight.timestamp()), now
    p = re.search(r"(?:近|刚才|最近|过去)\s*(\d{1,3})\s*(小时|分钟)", text)
    if p:
        return now - min(86400, max(60, int(p[1]) * (3600 if p[2] == "小时" else 60))), now
    if "半小时" in text:
        return now - 1800, now
    return now - 86400, now


def eligible(rows, group, now, question):
    start, end = audience(question, now)
    valid = {}
    blocked = set()
    for x in rows[-2000:]:
        if not isinstance(x, dict) or x.get("group") != group:
            continue
        key = x.get("id")
        if not isinstance(key, str) or not key:
            continue
        if x.get("recalled", False) is not False or x.get("self") or x.get("truncated"):
            blocked.add(key)
            continue
        if key in blocked:
            continue
        ts = x.get("ts")
        raw = x.get("text")
        if not isinstance(raw, str) or type(ts) != int or not start <= ts <= end or not raw.strip():
            continue
        s = " ".join(raw.split())
        if len(s) < 3 or len(s) > 380 or _UNSAFE.search(raw) or _QUIET.fullmatch(s) or s.startswith("@"):
            continue
        if intent(s) and len(s) < 28 and re.search(r"群聊摘要|总结|课代表|梳理|爬楼|捋捋|新闻|资讯|聊了啥", s):
            continue
        if key in valid and valid[key] != (ts, s):
            blocked.add(key)
        valid[key] = (ts, s)
    return sorted([(ts, k, s) for k, (ts, s) in valid.items() if k not in blocked])[-500:]


def category(s):
    if re.search(r"更正|纠正|作废|取消|改[为成到在]|刚才说错|换到|不再|撤销|推迟|延期", s) and not re.search(
        r"建议|不如|要不|[吗呢？?]", s
    ):
        return "更新"
    if re.search(r"建议|可以试|不如|最好|考虑|要不|感觉|应该|暂定|也许|或许|可能|我觉得|打算|计划", s):
        return "提议"
    if re.search(r"还没|暂未|未定|不确定|没定|需要确认|待定|未解决|[?？]|吗$|请问|怎么办|有没有|谁能|求助", s):
        return "待确认"
    if re.search(r"定了|决定|已确认|已定|已经|确认了|确定|最终|敲定|约好|就按|以.+为准|一致同意|通过了", s):
        return "明确说法"
    if re.search(r"我来|我会|负责|待办|我把|之后发|稍后|需要|麻烦|记得", s):
        return "接下来"
    return "在聊"


def excerpts(rows, chosen=()):
    order = ["更新", "明确说法", "待确认", "接下来", "提议", "在聊"]
    buckets = defaultdict(list)
    seen = set()
    for ts, k, s in reversed(rows):
        ident = re.sub(r"\W", "", s.lower())
        if not ident or ident in seen:
            continue
        seen.add(ident)
        buckets[category(s)].append((k, s, ts))
    # A model may rank existing lines, never invent prose or overrule a correction.
    if chosen:
        ranks = {k: i for i, k in enumerate(chosen)}
        for cat, v in buckets.items():
            if cat not in ("更新", "明确说法"):
                v.sort(key=lambda x: ranks.get(x[0], 1000))
    chosen_lines = []
    for i in range(2):
        for cat in order:
            if len(buckets[cat]) <= i:
                continue
            k, s, ts = buckets[cat][i]
            if cat == "明确说法" and buckets["更新"] and ts <= buckets["更新"][0][2]:
                cat = "较早说法"
            chosen_lines.append((cat, k, s, ts))
    return chosen_lines[:6]


def news_items(items, now, days=7):
    seen = set()
    seen_title = set()
    entries = []
    for n in items[:500]:
        if (
            type(n) != dict
            or n.get("approved") is not True
            or type(n.get("ts")) != int
            or not 0 <= now - n["ts"] <= days * 86400
        ):
            continue
        title, url, source = (n.get(k) for k in ("title", "url", "source"))
        if any(not isinstance(x, str) or not x.strip() or any(c in x for c in "\r\n\t") for x in (title, url, source)):
            continue
        if _UNSAFE.search(title + " " + source) or len(title) > 96 or len(source) > 40 or len(url) > 280:
            continue
        try:
            p = urlsplit(url)
            host = p.hostname
            if (
                p.scheme != "https"
                or not host
                or "." not in host
                or p.port not in (443, None)
                or p.username is not None
                or p.password
                or p.fragment
                or p.query
                or "\\" in url
                or " " in url
            ):
                continue
            if not re.fullmatch(r"(?:[a-z0-9][a-z0-9-]*\.)+[a-z]{2,32}", host) or host.endswith(
                (".local", ".lan", ".internal", ".localhost", ".test")
            ):
                continue
            try:
                ipaddress.ip_address(host)
            except ValueError:
                pass
            else:
                continue
        except ValueError:
            continue
        if (host, p.path.rstrip("/")) in seen or title in seen_title:
            continue
        seen.add((host, p.path.rstrip("/")))
        seen_title.add(title)
        entries.append(n)
    return sorted(entries, key=lambda n: -n["ts"])[:3]


def space_preview(payload, *, lookup=None, load_library=None):
    """返回本次绑定快照供宿主复核。对外 preview 只返回答复。"""
    space = group_space.select(payload, _UNSAFE) if payload.get("group_mode") is True else None
    if not space:
        return None, result(reason="unbound")
    if (load_library and space["features"]["library"] and space["library_ids"]
            and group_space.allowed(payload.get("library_groups"), space["group"])):
        payload = dict(payload, library=load_library())
    return space, _preview(payload, lookup, space)


def preview(payload: dict, *, lookup=None) -> dict:
    if payload.get("group_mode", False) is not False:
        return space_preview(payload, lookup=lookup)[1]
    return _preview(payload, lookup, None)


def _scoped(payload, space, action, lookup):
    """分群功能只能缩小宿主授权。摘要与资讯正文沿用下方统一逻辑。"""
    flags = space["features"]
    room, now = space["group"], payload["now"]
    if (action != "help" and not flags[action]) or (action == "digest" and not flags["summary"]):
        return result(reason="off")
    if action in ("summary", "digest"):
        if action == "digest" and not group_space.allowed(payload.get("digest_groups"), room):
            return result(reason="off")
        return None
    guide = (flags["guide"] and group_space.allowed(payload.get("guide_groups"), room)
             and payload.get("guide_available") is True)
    if action == "guide":
        return result(reason="guide" if guide else "off")
    entries = group_space.visible(space["memories"], now) if flags["memory"] else []
    if action == "memory":
        row = group_space.find(entries, group_space.query(payload["text"]))
        if not row:
            return result(reason="no_memory")
        answer = result(f"{row['content']}\n出处：{row['source']}", "memory", memory_ids=[row["id"]])
        return adaptive.style_single(answer, space, [row])
    news = flags["news"] and group_space.allowed(payload.get("news_groups"), room)
    if action == "news":
        if not news or payload["mode"] == "news" and not flags["auto_news"]:
            return result(reason="off")
        return None
    rows = None
    if flags["library"] and group_space.allowed(payload.get("library_groups"), room) and space["library_ids"]:
        rows = adaptive.scoped_rows(space, payload.get("library"), now, _UNSAFE)
    if action == "library":
        if rows is None:
            return result(reason="library_off")
        text = payload["text"]
        request = library.query(text)
        policy = space.get("answer_policy")
        if not policy or (request and request[0] not in ("", "faq")):
            return adaptive.style_single(library.respond(rows, request, result, lookup), space, rows)
        # 显式查资料保留原检索词和歧义选择，不将长问题裁剪后改查另一条。
        command = request and library._COMMAND.search(library.normalize(text))
        topic = "" if command else adaptive.problem(text)
        if topic:
            request = "faq", topic
        elif not command and adaptive.has_symptom(text):
            return result(reason="not_requested")
        answer = library.respond(rows, request, result, lookup)
        if topic and answer["reason"] == "library_empty":
            return result(reason="not_requested")
        if answer["reason"] == "library" and (topic or command):
            row = next(r for r in rows if r["id"] == answer["library_ids"][0])
            if row["type"] == "faq" and (topic or adaptive.has_symptom(request[1])):
                return adaptive.render(row, text, policy, result, initial=bool(topic))
        return adaptive.style_single(answer, space, rows)
    prompts = []
    for topic, question in (("新手入门", "新手怎么入门"), ("近期决定", "我们群上次定了什么"), ("群规", "群规是什么")):
        if group_space.find(entries, topic):
            prompts.append(question)
    if entries and not prompts:
        for entry in entries:
            command = "查群记忆 " + entry["title"]
            if intent(command, grouped=True) == "memory":
                prompts.append(command)
                break
    if flags["summary"]:
        prompts.append("今天聊了什么")
    if news and news_items(group_space.visible(space["news"], now), now):
        prompts.append("来点小资讯")
    if guide:
        prompts.append("试打指南")
    if not prompts and not rows:
        return result(reason="off")
    menu = f"{space['topic']} · 本群菜单"
    if prompts:
        menu += "\n点名后可以问" + "、".join(f"「{q}」" for q in prompts) + "。"
    return result(menu + library.menu(rows or []), "help")


def _preview(payload, lookup, space):
    g = payload.get("group")
    allowed = payload.get("allowed_groups")
    now = payload.get("now")
    mode = payload.get("mode")
    if (
        not isinstance(g, str)
        or not g.strip()
        or not isinstance(allowed, list)
        or g not in allowed
        or type(now) != int
        or not 946684800 <= now <= 4102444800
    ):
        return result(reason="unbound")
    text = payload.get("text", "")
    if mode == "mention":
        if payload.get("mention") is not True:
            return result(reason="no_native_at")
        action = intent(text, grouped=space is not None, printing=bool(space and "answer_policy" in space))
        if not action:
            return result(reason="not_requested")
        if not space and action in ("library", "help"):
            enabled = library.enabled(payload.get("library_groups"), g)
            rows = library.approved(payload.get("library"), g, _UNSAFE) if enabled else None
            if action == "library":
                if rows is None:
                    return result(reason="library_unavailable" if enabled else "library_off")
                return library.respond(rows, library.query(text), result, lookup)
            return result(
                "点名后试试「刚才定了啥」「今天聊了什么」「来点小资讯」。只整理当前群近期可见的文字。"
                + library.menu(rows or []), "help"
            )
    elif mode in ("digest", "news"):
        action = mode
        text = ""
    else:
        return result(reason="unknown_mode")
    if space:
        answer = _scoped(payload, space, action, lookup)
        if answer is not None:
            return answer
    options = payload.get("policy", {})
    if type(options) != dict:
        return result(reason="bad_policy")
    if action == "news":
        news = group_space.visible(space["news"], now) if space else payload.get("news", [])
        items = news_items(news if isinstance(news, list) else [], now)
        if not items or mode == "news" and not plan_slot(now, options, 0, mode):
            return result(reason="news_not_due" if items else "no_approved_news")
        return result(
            "近期小资讯\n"
            + "\n\n".join(
                f"{n['title']}\n{n['source']} · {datetime.fromtimestamp(n['ts'], SH):%m/%d}  {n['url']}" for n in items
            ),
            "news",
            links=[n["url"] for n in items],
        )
    messages = payload.get("messages", [])
    rows = eligible(messages if isinstance(messages, list) else [], g, now, text)
    if mode == "digest" and not plan_slot(now, options, len(rows), mode):
        return result(reason="digest_not_due")
    if not rows:
        return result(
            "这个时间段还没有够得上总结的群消息。只能看到这次上线后、缓存范围内的文字。" if mode == "mention" else "",
            "empty",
        )
    selected = excerpts(rows)
    if space and mode == "digest":
        minimum = options.get("min_speakers", 3)
        ids = {item[1] for item in selected}
        senders = {m["sender"] for m in messages if isinstance(m, dict) and m.get("group") == g
                   and isinstance(m.get("id"), str) and m["id"] in ids
                   and isinstance(m.get("sender"), str) and m["sender"]}
        if type(minimum) is not int or len(senders) < max(2, minimum):
            return result(reason="few_speakers")
    left, right = [datetime.fromtimestamp(row[0], SH) for row in (rows[0], rows[-1])]
    label = f"{left:%m/%d %H:%M}–" + (f"{right:%H:%M}" if right.date() == left.date() else f"{right:%m/%d %H:%M}")
    body = [f"群聊摘记 · {label}（可见文字，筛入 {len(rows)} 条）"]
    for cat, _, s, ts in selected:
        body.append(f"{cat} · {datetime.fromtimestamp(ts, SH):%H:%M}  {s[:95]}" + ("…" if len(s) > 95 else ""))
    return result("\n".join(body), "summary", [k for _, k, _, _ in selected], count=len(rows))
