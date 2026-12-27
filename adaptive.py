"""编排已审正文。打印经验判断仅针对当次问法，不建立成员等级或保存原话。"""
from __future__ import annotations

import hashlib
import json
import re
from dataclasses import dataclass

if __package__:
    from . import library
else:
    import library


def valid_policy(policy):
    return (isinstance(policy, dict) and bool(policy)
            and policy.keys() <= {"style", "infer_experience", "scope", "two_turn"}
            and type(policy.get("two_turn", False)) is bool
            and policy.get("scope", "printing") in ("printing", "all")
            and policy.get("style", "standard") in ("standard", "brief", "steps")
            and type(policy.get("infer_experience", False)) is bool)


def valid_bodies(bodies, unsafe):
    return (isinstance(bodies, dict) and bool(bodies) and bodies.keys() <= {"beginner", "advanced"}
            and all(library._plain(s, 180, unsafe)
                    and not re.search(r"[@<>]|://|ignoreprevious|begin(?:rsa)?private",
                                      library.normalize(s)) for s in bodies.values()))


def review_variants(space, row, bodies, unsafe):
    """在人工通过整条资料后调用。版本只防误用旧审核结果，不代替管理员权限。

    返回值写入 row["variants"]。编辑正文、来源、归属或别名后需要整条重新审核。
    """
    base = {k: v for k, v in row.items() if k != "variants"}
    if not (valid_bodies(bodies, unsafe)
            and base.get("type") == "faq" and base.get("groups") == [space["group"]]
            and base.get("recalled") is False and library.approved([base], space["group"], unsafe)
            and base["id"] in space["library_ids"]):
        raise ValueError("分层正文、资料审核或群绑定无效")
    binding = [space[k] for k in ("platform_id", "account_id", "group")]
    data = json.dumps([binding, base, bodies], sort_keys=True, allow_nan=False).encode()
    return dict(bodies, version=hashlib.sha256(data).hexdigest())


def _valid_row(space, row, now, unsafe):
    if "answer_policy" not in space and "variants" not in row:
        return True
    if "expires_at" in row:
        expiry = row["expires_at"]
        if type(expiry) is not int or not now < expiry <= 4102444800:
            return False
    if "variants" not in row:
        return True
    variants = row["variants"]
    if not isinstance(variants, dict):
        return False
    bodies = {k: v for k, v in variants.items() if k != "version"}
    try:
        return variants == review_variants(space, row, bodies, unsafe)
    except ValueError:
        return False


def scoped_rows(space, catalog, now, unsafe):
    # 先由 A3 检查重复 ID、公开出处和审核，再缩小范围，预览与追问共用。
    approved = library.approved(catalog, space["group"], unsafe)
    if approved is None:
        return None
    ids = set(space["library_ids"])
    return [row for row in approved if row["id"] in ids
            and _valid_row(space, row, now, unsafe)]


_SYMPTOM = re.compile(r"拉丝|翘边|堵头|断料|堵喷嘴|喷嘴堵(?:塞|了)?|边角翘(?:起来|起|了)?")
_MATERIAL = re.compile(r"(?<![a-z])(?:pla|petg|abs|tpu)(?![a-z])")
_TERM = r"(?:回抽(?:距离|速度)?|温度塔|热床|首层|调平|裙边|底边|brim|流量|切片|喷嘴)"
_FIRST_MACHINE = re.compile(
    r"(?:买|拿|收到|用|开箱|到手|装好|入手|拥有)(?:到|了|的){0,2}(?:人生)?第[一1]台(?:3d)?(?:打印机|机器|机子)"
)
_BASICS = re.compile(
    rf"{_FIRST_MACHINE.pattern}|(?:我(?:是|也是|还是|算是)?个?|^)(?:新手|小白|萌新)|(?:刚|才)(?:入门|入坑)"
    r"|(?:刚|才)(?:开始)?(?:接触|上手|学[会习]?)(?:3d打印|打印|切片|建模|机器|打印机)"
    r"|(?:刚|才)打印了?第[一1]件"
    r"|(?:刚|才)(?:拆箱|开箱|拆封)(?:了|的)?"
    rf"|(?:完全|根本|还)?(?:看|弄|听)不懂{_TERM}"
    rf"|{_TERM}(?:这个词|这项|这个设置)?(?:从来|还)?没(?:听过|听懂|弄懂)"
    r"|(?:第[一1]次|头一回|首次)(?:接触|使用|用|玩|学|打印|打|切片|上手|操作)"
    rf"|(?P<definition>{_TERM}(?:到底|具体)?(?:是(?:个)?(?:什么|啥)|啥意思|什么意思|怎么理解|指什么)"
    rf"|(?:什么是|啥是){_TERM})"
    rf"|(?:不(?:太|大|怎么)?(?:懂|明白|了解|知道)|没(?:听过|弄懂)){_TERM}"
)
_VARIABLE = r"(?:回抽(?:距离|速度)?|温度|热床|首层(?:高度|速度)?|风扇|风量|速度|流量|层高|床温|喷嘴温度|冷却|线宽)"
_GROUPS = r"(?:几|多|[两二三四五六七八九十]|[2-9])(?:组|次|档|种)"
_FIXED = re.compile(rf"({_VARIABLE})(?:一直|都)?没(?:有)?(?:动|改|变)(?=[,。;?!]|$)")
_UNCHANGED = re.compile(rf"(?:{_GROUPS}|结果)(?:结果)?(?:都)?没(?:有)?(?:区别|变化|改善|差别)")
_EXPERIMENT = re.compile(
    rf"(?:做|打|跑|测|试|完成|进行)(?:过|了|完).{{0,16}}{_VARIABLE}.{{0,10}}(?:对照|对比|单变量实验)"
    rf"|(?:对照|对比|比较)(?:过|了).{{0,10}}{_VARIABLE}"
    rf"|(?:固定|保持|控制).{{1,14}}(?:只|单独)(?:改|调|变|测|换).{{0,4}}{_VARIABLE}"
    rf"|(?:只|单独)(?:改|调|变|测|换).{{0,4}}{_VARIABLE}.{{0,12}}(?:对照|对比|测试|不变)"
    rf"|(?:只|单独)(?:改|调|变|测|换)了?{_VARIABLE},?(?:试|测|打|跑)(?:过|了){_GROUPS}"
)
_UNCERTAIN = re.compile(
    r"没(?!听过|听懂|弄懂)|未|不曾|不算|并非|不确定|不清楚自己|也许|可能|好像|如果|假如|要是|假设|准备|计划|打算|"
    r"要不要|有没有|是不是|算不算|能否|能不能|需要|要做|想做|请教怎么|怎么做|如何做|会不会"
)
_SIMPLE = r"从头(?:开始)?讲|讲简单(?:一)?点|简单(?:点)?讲|按新手(?:来)?讲|通俗(?:一)?点"
_DEEP = r"按进阶(?:来)?讲|直接(?:说|给)(?:我)?参数|讲深入(?:一)?点|进阶讲法"
_PREFERENCE = re.compile(rf"({_SIMPLE})|({_DEEP})")
# 只屏蔽完整分句中明确被否定的讲法或自称。保留分隔符，不能把两侧拼成新的请求。
_LOCAL_NEGATION = re.compile(
    rf"(^|[,。?!;])(?:(?:请|麻烦)?(?:先)?(?:别|不要|不用|不必)(?:{_SIMPLE}|{_DEEP}|(?:直接)?(?:讲|说|给我?)参数)"
    r"|(?:我|本人)(?:其实|并)?(?:不是|并非|不算)个?(?:新手|小白|萌新|高手|老手|老玩家))"
    r"(?:了|呀|啊|吧)?(?=$|[,。?!;])"
)
_HELP = re.compile(
    r"(?:^|(?<=[,。?!;]))(?:请问)?"
    rf"(?:(?:{_MATERIAL.pattern})?(?:还是|依然|老是|一直)?(?:{_SYMPTOM.pattern})了?)?"
    r"还?有(?:没有|什么|啥|哪些)(?:其他|别的|更好的)?(?:排查|解决|处理)?(?:思路|办法|方法)"
    r"(?:吗|呢|呀|啊)?(?=$|[,。?!;])"
)
_REQUEST = re.compile(
    r"(?:怎么|咋|如何)(?:办|整|弄|改|调|处理|解决|排|查|看|判断|定位|去掉|消除|减少|改善|避免|修|测|做|回事)"
    r"|为啥|为什么|哪[里项个步儿]|什么原因|求助|求解|"
    r"帮我(?:看看|排查)|有办法吗|查什么|从哪|能解决吗|下一步呢|接下来呢|有啥办法|咋排查"
)
# 对转述、旁人经历、取消、跨领域及多意图宁可不扩展匹配。
_INDIRECT = re.compile(
    r"[<>@:【】]|转达|代问|替.{0,6}问|转贴|复述|描述|别人|人家|某人|有人|(?<!其)他|她|同事|朋友|群友|"
    r"同学|邻居|老师|我哥|我弟|我姐|我妹|队友|有个新手|大家|群里|"
    r"(?<!直接)说|提问|发来|问道|原文|举例|例子|比如|如果|假如|假设|假装|测试一下|翻译|文案|写作|"
    r"(?<!请)(?<!想)问[我你]|不必|不需|不问|不用|不讲|不回|先别|别讲|不要|别给|没问|无须|"
    r"(?:不再?|没(?:有)?|无)(?:拉丝|翘边|堵头|断料)|(?:拉丝|翘边|堵头|断料)(?:没了|好了)|已经解决|开玩笑|总结|群规|新闻|资讯|菜单|查资料|"
    r"(?<![a-z])ai(?![a-z])|配网|家居|路由器|灯泡|智能灯|奶酪|芝士|糖浆|烤箱|拔丝"
)


def retell(text):
    """单轮改口须整句匹配，并由宿主复核上一条打印答复。"""
    if not isinstance(text, str) or len(text) > 48 or not text.isprintable():
        return False
    return bool(re.fullmatch(rf"(?:请|麻烦)?(?:改成|换成|还是)?(?:{_SIMPLE}|{_DEEP})[吧呀啊]?[?!。]*",
                             library.normalize(text)))


def has_symptom(text):
    return bool(_SYMPTOM.search(library.normalize(text)))


def without_negated_details(s):
    return _LOCAL_NEGATION.sub(r"\1", s)


_PREFIX_WORD = re.compile(
    r"请问|想问问?|一下|我|自己|本人|目前|现在|最近|昨天|今天|刚才|刚刚?|已经|也|之前|还|"
    r"才刚?|先|又|试着|分别|只|都|这次|第[一1]次|用|3d打印|打印|入手|开始|已|其实|"
    r"有没有|没(?:有)?|未|不曾|不确定|但(?:是)?|需要|准备|打算|计划|想|要|从来|并|单独|烘(?:完|过)?料后"
)


def _own_statement(s, match):
    # 未知主语（包括人名）不作为本人经历。允许省略“我”的独立分句。
    prefix = re.split(r"[,。?!;]", s[:match.start()])[-1]
    if len(prefix) > 24:
        return False
    # Python 3.10 逐词向前扫描，不回溯重排已读前缀。
    pos = 0
    while pos < len(prefix):
        word = _PREFIX_WORD.match(prefix, pos)
        if not word:
            return False
        pos = word.end()
    return True


def problem(text):
    """只抽取明确的单一现象。材料和现象最终须在同一条已审标题或别名中命中。"""
    s = without_negated_details(library.normalize(text))
    symptoms = {"堵头" if "喷嘴" in v else "翘边" if "边角" in v else v for v in _SYMPTOM.findall(s)}
    materials = set(_MATERIAL.findall(s))
    if len(symptoms) != 1 or len(materials) > 1 or _INDIRECT.search(s):
        return ""
    if not (materials or re.search(r"3d打印|打印机|耗材|喷嘴|热床|首层|回抽|切片|温度塔|烘料", s)
            or re.fullmatch(r"(?:拉丝|翘边|堵头|断料)(?:怎么办|咋办|怎么处理|如何解决)?[?。!]*", s)):
        return ""
    if any(not _own_statement(s, m) for m in _EXPERIMENT.finditer(s)):
        return ""
    if any(not _own_statement(s, m) for m in _FIRST_MACHINE.finditer(s)):
        return ""
    if not (_REQUEST.search(s) or _HELP.search(s) or _PREFERENCE.search(s)
            or _BASICS.search(s) and (s.endswith("?") or s.startswith("请问"))
            or re.fullmatch(r"(?:pla|petg|abs|tpu)?(?:拉丝|翘边|堵头|断料)[?。!]*", s)):
        return ""
    return next(iter(materials), "") + symptoms.pop()


def preference(text):
    """只表达本轮讲法。冲突时明确选择普通版，不再套用经验。"""
    preferences = {m.lastindex for m in _PREFERENCE.finditer(without_negated_details(library.normalize(text)))}
    if len(preferences) > 1:
        return "standard"
    if preferences:
        return "beginner" if 1 in preferences else "advanced"
    return ""


def evidence(text, *, for_history=False):
    """返回当次实际线索。空串表示无证据，standard 表示不能采用历史判断。"""
    raw = library.normalize(text)
    s = without_negated_details(raw)
    if (s != raw or re.search(r"老手|老玩家|高手|有经验|资深", s)
            or ("翘边" in s and "回抽" in s) or ("拉丝" in s and re.search(r"床温|热床", s))):
        return "standard"
    simple = advanced = uncertain = False
    # “有没有排查思路”问的是下一步，保留“有没有做过对照”等针对实验本身的疑问。
    s = _UNCHANGED.sub(lambda m: m[0].split("没")[0] + "相同", _FIXED.sub(r"\1不变", _HELP.sub(",", s)))
    for clause in re.findall(r"[^。?!;]+[?]?", s):
        if _UNCERTAIN.search(clause) or re.search(r"你|谁|建议|推荐|可以先|试试|想要", clause):
            uncertain = True
            continue
        # 术语提问足以选解释版，仅凭这一问不能建立经验提示。
        simple |= any(_own_statement(clause, m) for m in _BASICS.finditer(clause)
                      if not for_history or not m["definition"])
        # 判断实验陈述本身是否是疑问，后面的求助问句不推翻已完成的操作。
        for match in _EXPERIMENT.finditer(clause):
            tail = clause[match.end():].split(",", 1)[0]
            if _own_statement(clause, match) and not re.search(r"怎么|如何|要不要|能否", match[0]) and not re.search(
                r"吗|是否|^(?:了|过|的|呢|吧|嘛)?[?]|有用|行不行|对不对", tail
            ):
                advanced = True
            else:
                uncertain = True
    if (simple and advanced) or (uncertain and not (simple or advanced)):
        return "standard"
    return "beginner" if simple else "advanced" if advanced else ""


def detail(text, policy):
    return preference(text) or (evidence(text) if policy.get("infer_experience") else "") or "standard"


_PROBES = {
    "拉丝": ("回抽这项还没动过，还是已经对比过几组设置？", r"回抽(?:距离|速度)?", r"温度|喷嘴温度|速度"),
    "翘边": ("热床温度这项还不熟悉，还是已经对比过几组床温？", r"热床(?:温度)?|床温", r"模型|首层速度|速度"),
}


def calibration_topic(row, policy):
    """追问只能落在本条资料已有的排查项，且两种不同答法均已审核。"""
    variants = row.get("variants", {})
    if not (policy.get("two_turn") and policy.get("infer_experience")
            and {"beginner", "advanced"} <= variants.keys()):
        return ""
    bodies = [row["content"], variants["beginner"], variants["advanced"]]
    if len({library.normalize(s) for s in bodies}) != 3:
        return ""
    names = " ".join([row["title"], *row["aliases"]])
    topics = set(_SYMPTOM.findall(names))
    if len(topics) != 1:
        return ""
    topic = topics.pop()
    return topic if topic in _PROBES and re.search(_PROBES[topic][1], " ".join(bodies)) else ""


@dataclass(frozen=True)
class DirectReply:
    level: str
    evidence: str = ""


def direct_answer(text, topic):
    """保留只取讲法的接口，供单轮票据识别使用。"""
    reply = direct_reply(text, topic)
    return reply.level if reply else ""


def _asks_basics(part, var):
    # 只问当前排查项的含义或入口，或尚未改动它，都不足以说明经验。
    where = r"(?:在|到)?哪[里儿]?"
    term = rf"{var}(?:这(?:个(?:词|设置)?|项))?"
    question = (
        rf"(?:什么|啥)是{term}|{term}(?:到底|具体)?(?:是个?(?:什么|啥)(?:意思|东西)?|(?:什么|啥)意思)"
        rf"|{term}(?:要|应该)?(?:{where}(?:设置|调|改|找|看)?|(?:的)?(?:设置|选项){where}|怎么设置)"
        rf"|{where}(?:设置|调|改|找){term}"
    )
    defaults = r"(?:一直|还是)(?:用(?:的|着)?|是)?默认(?:设置|配置|参数|值)?的?"
    untouched = r"(?:还|一直|从来|都)?没(?:有)?(?:动|改|调)"
    item = rf"(?:{term}(?:设置)?|这项)"
    return (re.fullmatch(rf"(?:(?:请问|想问问?)(?:一下)?)?(?:{question})的?", part)
            or re.fullmatch(rf"(?:{defaults})?(?:{item}我?{untouched}过?|{untouched}过?{item}|{untouched}过)", part)
            or re.fullmatch(rf"{defaults}|还?不熟悉", part))


def _independent_tests(part, topic):
    # “距离和速度都测过”没有说明分开测试，不能据此认定做过独立对照。
    if topic != "拉丝":
        return False
    pair = r"回抽(?:距离(?:和|跟|、)(?:回抽)?速度|速度(?:和|跟|、)(?:回抽)?距离)"
    return re.fullmatch(
        rf"(?:把)?{pair}我?(?:都|也)?(?:单独|分别|分开)(?:测试|试|测|对比|对照)(?:过了?|了|完了?)", part
    )


def direct_reply(text, topic):
    """只接受回答上条具体问题的自述。各分句都须可解释，拒绝借题切换和转述。"""
    if topic not in _PROBES or not isinstance(text, str) or not 0 < len(text) <= 80 or not text.isprintable():
        return None
    _, variable, fixed = _PROBES[topic]
    var = f"(?:{variable})"
    beginner = (
        rf"(?:刚|才)(?:拆箱|开箱|入门|上手)|(?:第一次|头一回)(?:打印|用打印机)"
        rf"|(?:还|完全)?(?:不(?:知道|懂|明白|熟悉)|没听过|找不到){var}(?:在?哪[里儿]?|怎么调|是啥)?"
        rf"|{var}(?:这个词|这项)?(?:还)?(?:没听过|没弄懂|看不懂|不熟悉|找不到)"
    )
    compare = rf"(?:单独)?(?:对比|对照|比较)(?:过了?|了){_GROUPS}"
    advanced = (
        rf"(?:只|单独)(?:改|调|换|测)了?{var}(?:试|打|测|跑|对比|对照)(?:了|过){_GROUPS}"
        rf"|{compare}的?{var}(?:设置|参数)?"
        rf"|(?:做|跑|试)(?:过|了|完){_GROUPS}{var}(?:的)?(?:对比|对照)"
        rf"|{var}(?:已经)?{compare}"
    )
    controls = rf"(?:{fixed})(?:没动|没改|不变|保持不变)|(?:保持|固定)(?:{fixed})(?:不变)?"
    signals = set()
    wishes = set()
    learned = ""
    statement = re.sub(rf",(?=(?:试|打|测|跑)(?:了|过){_GROUPS})", "", library.normalize(text))
    statement = re.sub(r"^((?:请问|想问问?)(?:一下)?),", r"\1", statement)
    for clause, ending in re.findall(r"([^,。;.?!]+)([,。;.?!]*)", statement):
        part = re.sub(r"^我?(?:其实|已经|已|之前|刚才)?", "", clause)
        part = re.sub(r"[呀啊呢啦哦哇哈]$", "", part)
        if retell(part):
            wishes.add(preference(part))
        elif re.fullmatch(beginner, part):
            signals.add("beginner")
            if "?" not in ending:
                learned = "beginner"
        elif _asks_basics(part, var):
            signals.add("beginner")
        elif re.fullmatch(rf"(?:{advanced})了?", part) or _independent_tests(part, topic):
            signals.add("advanced")
            if "?" not in ending:
                learned = "advanced"
        elif re.fullmatch(rf"{compare}(?:的?(?:设置|参数))?了?", part):
            signals.add("advanced")
        elif "advanced" in signals and (_UNCHANGED.fullmatch(part) or re.fullmatch(
            rf"(?:还是{topic}|{topic}(?:少了|变少了|更明显了|没改善|依旧)|(?:下一步|接下来)(?:怎么(?:查|排查|办)|查什么)?)", part
        )):
            continue
        elif not re.fullmatch(controls, part):
            return None
    if wishes:
        return DirectReply(next(iter(wishes))) if len(wishes) == 1 else None
    return DirectReply(next(iter(signals)), learned) if len(signals) == 1 else None


def organize(body, style, title=""):
    # 整句保留条件、单位和限制。只在句末和明确的先后顺序处拆分。
    parts = re.split(r"(?<=[。！？；])\s*(?=.)|(?<=，)(?=再|然后|最后|对照|用同一|记录)", body)
    if style == "brief":
        return " · ".join(p.rstrip("。，") or p for p in parts)
    if style == "steps":
        body = "\n".join(f"{i}. {v.removesuffix('，')}" for i, v in enumerate(parts, 1))
    return f"{title}\n{body}" if title else body


def style_single(answer, space, rows):
    """初版策略只覆盖打印；管理台新保存的 all 策略还编排单条资料和群记忆。"""
    policy = space.get("answer_policy", {})
    style = policy.get("style", "standard")
    if policy.get("scope") != "all" or style == "standard":
        return answer
    if answer["reason"] == "memory":
        row = rows[0]
        body = organize(row["content"], style)
        return dict(answer, reply=f"{body}\n出处：{row['source']}")
    if answer["reason"] == "library":
        row = next(r for r in rows if r["id"] == answer["library_ids"][0])
        body = organize(row["content"], style, row["title"])
        return dict(answer, reply=f"{body}\n来源 {row['url']}")
    return answer


def render(row, text, policy, result, *, initial=False, level=None):
    requested = level or detail(text, policy)
    variants = row.get("variants", {})
    used = requested if requested in variants else "standard"
    message = organize(variants.get(used, row["content"]), policy.get("style", "standard"), row["title"])
    extra = {}
    if initial and (topic := calibration_topic(row, policy)) and not preference(text):
        if requested == "standard":
            extra["probe"] = topic
            message += "\n" + _PROBES[topic][0]
        elif evidence(text, for_history=True) == requested:
            extra["evidence"] = requested
    return result(f"{message}\n来源 {row['url']}", "library", library_ids=[row["id"]],
                  links=[row["url"]], requested_detail=requested, used_detail=used, **extra)
