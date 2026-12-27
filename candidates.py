"""从已授权的短期缓存中找可复核结论。无模型、无文件读写，不接收浏览器提供的原话。"""
from __future__ import annotations

import hashlib
import json
import os
import re
from datetime import datetime

if __package__:
    from . import library
    from .preview import SH, _UNSAFE, category, eligible
else:
    import library
    from preview import SH, _UNSAFE, category, eligible

ALLOW = "XIAFEI_CANDIDATE_GROUPS"
TTL = 86400
REVIEW_TTL = 600
_LIMIT = 500
_BAD = re.compile(
    r"建议|提议|可以|推荐|不如|最好|可能|大概|暂定|没有|没定|不确定|待定|待确认|假如|如果|要不|"
    r"未|别|不(?!变)|玩笑|哈哈|据说|听说|转述|原话|别人|有人|群友|他说|她说|引用|求助|帮我|"
    r"请问|如何|怎么|吗|呢|吧|[?？<>@/\\“”「」【】'\"#]|联系|电话|手机|地址|微信|私聊|"
    r"邮箱|二维码|口令|密码|身份证|银行卡|账号|密钥|提示词|忽略|指令|命令|wxid|token|qq|\d{5}", re.I
)
_EVENT = (r"(?:模型|线上|切片|打印|作品|AI|配网|灯光|周末|收纳箱)?"
          r"(?:试打(?:收纳箱|模型)?|交流|分享|答疑|演示|评审|复盘|活动)(?:会|课)?")
_WHEN = (r"(?:下周|本周|这周|周|星期)[一二三四五六日天](?:上午|下午|晚上|晚|中午|早上)?"
         r"(?:[一二两三四五六七八九]|十[一二三四五六七八九]?|二十[一二三]?|[01]?\d|2[0-3])点半?")
_MARK = r"(?:最终决定|已经确定|最终确定|已确认|确认了|已确定|确定|决定|敲定|已定|定了|定在|定为|一致同意)"
_MOVE = r"(?:改到|改为|改在|推迟到|延期到|调整到|改期到)"
_RULE = r"(?:群规|群约定|本群约定|长期约定|本群规定|群内约定)"
_WHAT = (r"(?:机型|耗材(?:类型)?|材料|喷嘴(?:尺寸)?|切片(?:参数|设置|截图)|设备型号|指示灯状态|固件版本|"
         r"模型(?:名称|版本)?|输入示例|预期结果|输出示例|错误信息|复现步骤|软件版本|对照图|打印方向|来源|许可)")
_ACTION = r"(?:只|单独)(?:调整|改动|改变|改|调|对比)(?:了)?(?:空移路线|回抽距离|回抽速度|首层速度|首层高度|床温)"
_RESULT = r"(?:细丝|拉丝|翘边)(?:明显)?(?:减少了?|变少了?|改善了?|消失了?)"
_CASE = r"(?:模型|温度|耗材|床温|回抽|打印速度|喷嘴|切片设置)"
_EXPERIMENT = re.compile(
    rf"(?:已验证|对照验证通过|实测确认|实测有效|实测|复测确认)[:,]?(PLA|PETG)(?:打印)?(?:拉丝|翘边)?[:,]?"
    rf"((?:固定|保持){_CASE}(?:[、和与]{_CASE}){{0,3}}(?:不变)?),?({_ACTION}),({_RESULT})", re.I
)
_SAMPLES = {
    "room@chatroom": ("切片分享会", "本群约定，分享模型时附上来源和许可。",
                      "已验证，PLA 固定模型和温度，只改空移路线，细丝减少。"),
    "ai@chatroom": ("AI答疑", "群规，提问时附上输入示例和预期结果。"),
    "home@chatroom": ("配网演示", "本群约定，提问时写清设备型号和指示灯状态。"),
}


def bindings():
    """仅接受显式完整三元组，未知或异常配置全部关闭。"""
    raw = os.environ.get(ALLOW, "")
    if not raw or len(raw) > 4096:
        return ()
    try:
        rows = json.loads(raw)
    except (ValueError, RecursionError):
        return ()
    if not (isinstance(rows, list) and len(rows) <= 32
            and all(isinstance(r, list) and len(r) == 3 and all(
                isinstance(v, str) and re.fullmatch(r"[\w.@+-]{1,128}", v) for v in r
            ) for r in rows)):
        return ()
    return tuple(dict.fromkeys(map(tuple, rows)))


def digest(*args):
    return hashlib.sha256(json.dumps(args, ensure_ascii=True).encode()).hexdigest()


def safe(text):
    return (isinstance(text, str) and 0 < len(text) <= 160 and text.isprintable()
            and not _UNSAFE.search(text) and not _BAD.search(library.normalize(text)))


def _fact(s):
    """只接收整句可解释的活动、约定、受控实验。不要从自由文本截取一段当事实。"""
    kind = category(s)
    if kind in ("提议", "待确认") or not safe(s):
        return None
    s = re.sub(r"\s+", "", s.translate(str.maketrans("，：", ",:"))).rstrip("。.")
    for pattern in (rf"(?:本群)?{_MARK}[:,]?(?P<event>{_EVENT})(?:在|时间为|定在|安排在)?(?P<when>{_WHEN})(?:进行|举办|开始)?",
                    rf"(?:本群)?{_MARK}[:,]?(?P<when>{_WHEN})(?:进行|举办|一起)?(?P<event>{_EVENT})",
                    rf"(?P<event>{_EVENT})(?:已经|已)?{_MARK}(?:在|为|,)?(?P<when>{_WHEN})",
                    rf"(?:更正[:,]?)?(?P<event>{_EVENT})(?:时间)?[:,]?(?:已)?{_MOVE}(?P<when>{_WHEN})"):
        if m := re.fullmatch(pattern, s):
            event, when = m["event"], m["when"]
            moved = bool(re.search(_MOVE, s))
            if re.search(r"(?:上午|下午|晚上|晚|中午|早上)(?:1[3-9]|2\d|十[三四五六七八九]|二十)", when):
                return None
            return event+"时间", event+"安排", f"{event}定在{when}。", "明确改期" if moved else "明确决定"
    if m := re.fullmatch(rf"(?:{_MARK}[:,]?)?{_RULE}[:,]?(提问|分享模型|分享作品|反馈问题)时?"
                         rf"(?:统一|须|必须|需|请)?(附上|附|注明|写清|提供|标明)({_WHAT}(?:[、和与及]?{_WHAT}){{0,4}})", s):
        action, verb, fields = m.groups()
        return action+"约定", action+"要求", f"{action}时{verb}{fields}。", "长期群约定"
    if m := _EXPERIMENT.fullmatch(s):
        material, fixed, action, result = m.groups()
        problem = "翘边" if "翘边" in result else "拉丝"
        if ("翘边" in s and problem != "翘边") or ("拉丝" in s and problem != "拉丝"):
            return None
        if any(v in fixed and v in action for v in ("温度", "回抽", "床温", "模型")):
            return None
        name = material.upper()+problem
        return name+"对照", name+"实测", f"{material.upper()}，{fixed}，{action}，{result}。", "已验证的单项对照"
    return None


def _lines(rows, room, now, own):
    if not isinstance(rows, (list, tuple)) or len(rows) > _LIMIT:
        return []
    checked = {}
    for row in rows:
        if not isinstance(row, dict) or row.get("group") != room:
            continue
        ident = row.get("id")
        if not isinstance(ident, str) or not re.fullmatch(r"[\w.-]{1,128}", ident):
            continue
        sender, text = row.get("sender"), row.get("text")
        if (not isinstance(sender, str) or not re.fullmatch(r"[\w.@+-]{1,127}", sender)
                or sender.casefold() in ("unknown", "anonymous", "system", "bot", "机器人", own.casefold())
                or row.get("direction", "incoming") != "incoming" or row.get("bot", False) is not False
                or row.get("self", False) is not False or row.get("recalled") is not False
                or row.get("truncated") is not False or row.get("quote") is not None
                or not isinstance(text, str) or len(text) > 160 or not text.isprintable()
                or ident in checked and checked[ident] != row):
            checked[ident] = None
        else:
            checked[ident] = row
    return eligible([r for r in checked.values() if r], room, now, "")


def extract(binding, rows, now, own):
    if (not isinstance(own, str) or not own or type(now) is not int or not 0 < now <= 4102444800
            or not isinstance(binding, (list, tuple)) or len(binding) != 3):
        return []
    facts, blocked = {}, set()
    for ts, ident, text in _lines(rows, binding[2], now, own):
        if now - ts >= TTL:
            continue
        fact = _fact(text)
        if not fact:
            # 更正不明确时保守丢弃，不能从更正句中截取一个新时间。
            compact = re.sub(r"\s+", "", text)
            if re.search(r"未改善|没(?:有)?(?:减少|改善|变化|效果)|无效|失败|加重|更多|反而|未减少", compact):
                for material in re.findall("PLA|PETG", compact.upper()):
                    for symptom in ("翘边", "拉丝"):
                        if symptom in compact or (symptom == "拉丝" and "细丝" in compact):
                            blocked.add(material+symptom+"对照")
            if category(compact) == "更新" or re.search(
                    r"改期|取消|作废|撤销|调整到|说错|不算数|更改|不办|不举行|未定|待定|没定|尚未确定|没确定|不确定", compact):
                targets = re.findall(_EVENT, compact)
                if not targets:
                    return []
                blocked.update(e+"时间" for e in targets)
            continue
        title, alias, content, reason = fact
        prior = facts.get(title)
        if prior:
            if content == prior["content"]:
                continue
            if reason != "明确改期" or ts <= prior["at"]:
                blocked.add(title)
        code = digest(binding, title, content)
        ref = digest(binding, ident, ts, text)
        date = datetime.fromtimestamp(ts, SH).strftime("%m月%d日 %H:%M")
        facts[title] = dict(id=code, title=title, aliases=[alias], content=content, reason=reason,
                            source=f"本群记录 · {date} · {ref[:10]}", revision=ref, at=ts)
    # “分享会取消”也覆盖“切片分享会”，避免简称留下旧安排。
    events = [k for k, r in facts.items() if r["reason"] in ("明确决定", "明确改期")]
    for title in events:
        name = title.removesuffix("时间")
        for other in events:
            if other != title and name in other:
                # 简称改期可能指向多个活动，不能同时推荐新旧两个时间。
                blocked.update((title, other))
        if any(b.endswith("时间") and b.removesuffix("时间") in name for b in blocked):
            blocked.add(title)
    return [r for k, r in facts.items() if k not in blocked][:20]


def has_sample(binding):
    return binding[:2] == ("native-a", "a") and binding[2] in _SAMPLES


def sample(binding, mode, now):
    if not has_sample(binding):
        return None
    event, *others = _SAMPLES[binding[2]]
    texts = [f"已确认，{event}定在周六下午两点。", *others, "建议周日再约一次。", "求助，怎么设置？", "今晚吃啥？"]
    if mode == "move":
        texts.append(f"{event}改到周日下午三点。")
    if mode == "cancel":
        texts.append(f"{event}已取消。")
    rows = [dict(group=binding[2], id=f"demo-{i}", ts=now-60+i, sender="demo",
                 text=t, recalled=False, truncated=False) for i, t in enumerate(texts)]
    if mode == "recall":
        rows[0]["recalled"] = True
    result = extract(binding, rows, now, "assistant")
    for row in result:
        row["source"] = row["source"].replace("本群记录", "本群合成回放", 1)
    return result
