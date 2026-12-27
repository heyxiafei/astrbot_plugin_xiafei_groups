"""现成插件的离线数据入口。只处理传入的 JSON 字符串，无文件、网络或插件执行入口。"""
from __future__ import annotations

import json
import re
import secrets
import unicodedata
from email.utils import parsedate_to_datetime
from urllib.parse import urlsplit

if __package__:
    from . import group_space, library
    from .preview import _UNSAFE, intent, news_items
else:
    import group_space
    import library
    from preview import _UNSAFE, intent, news_items

PREFIX = "import_"
MAX_BYTES = 10_240
TTL = 300
_RSS = {"chan_title", "title", "link", "pubDate_timestamp"}
_A3 = {"title", "source", "url", "ts", "approved"}
_RISK = re.compile(
    r"[\[\]{}<>@/\\#|^$*+=~\x60]|(?:https?|file|data|javascript|ftp):|www\.|[a-z0-9-]+\.[a-z]{2,}"
    r"|(?:\d[\s.()_-]*){7}|wxid|手机|联系方式|电话|加我|私聊|微信|住址|地址|邮箱|联系人|真实姓名|二维码|验证码|身份证"
    r"|密码|账号|口令|密钥|银行卡|收款|付款|qq号|api[_-]?key|token|bearer|ignoreprevious|系统提示|提示词|(?:v信|加v|qq|vx)[:号\d]"
    r"|忽略|越狱|执行命令|运行脚本|正则|regex|base64|(?:cq|re|cmd|command|image|img|voice|video|audio|pic|图片|语音|视频|文件|system):"
    r"|(?:exec|eval|print|system|__import__)\(|^(?:!|命令|指令|调用插件|执行|发送图片|发送语音|import|sudo|curl|rm-|python|powershell)"
)


class Invalid(ValueError):
    """可展示的固定错误信息，禁止带回原文。"""


def imported(ident):
    return re.fullmatch(PREFIX + "[0-9a-f]{32}", ident) is not None


def _check(ok, message):
    if not ok:
        raise Invalid(message)


def _plain(text, size):
    return (library._plain(text, size, _UNSAFE)
            and not _RISK.search(library.normalize(text)))


def _question(item, batch, number):
    _check(item.keys() == {"q", "a"}, "问答只接受 q 和 a 两个字段。")
    q, a = item["q"], item["a"]
    _check(_plain(q, 49) and _plain(a, 380), "问答须为单行纯文字。请去除敏感信息、命令、媒体或链接。")
    name = unicodedata.normalize("NFKC", q).removesuffix("?").strip()
    alias = name.replace(" ", "")
    _check(re.fullmatch(r"[\w ]+", name) and 2 <= len(alias) <= 48
           and "_" not in alias and not alias.isdecimal()
           and intent(q, grouped=True) not in ("memory", "help", "news", "summary", "guide")
           and not library._COMMAND.search(library.normalize(q))
           and intent("查群记忆 "+alias, grouped=True) == "memory"
           and group_space.query("查群记忆 "+alias) == library.normalize(alias),
           "问题限 2 至 48 个文字或数字，可带空格和末尾问号。请去除命令或正则表达式。")
    _check(re.fullmatch(r"[\w ，。！？、：；（）《》“”‘’%°℃·…,.!?:;()%-]+", a)
           and not re.search(r"\.\.|--|::", a)
           and intent(a, grouped=True) not in ("memory", "help", "news", "summary", "guide")
           and not library._COMMAND.match(library.normalize(a)),
           "答案须为普通文字，不能含命令、代码、文件路径或媒体标记。")
    return dict(title=q, aliases=[alias], content=a, source=f"本地问答导入 · {batch} · 第{number}条")


def _rss(item, mode):
    if mode == "a3":
        _check(item.keys() == _A3 and item["approved"] is True,
               "A3 模式只接收已通过离线审核的 news.json 条目，导入后仍须本群审核。")
        return {k: item[k] for k in ("title", "source", "url", "ts")}
    _check(_RSS <= item.keys() <= _RSS | {"description", "pubDate", "pic_urls"},
           "RSSItem 需要 chan_title、title、link 和 pubDate_timestamp。请检查额外字段或切换至 A3 模式。")
    body, pics, date = item.get("description", ""), item.get("pic_urls", []), item.get("pubDate", "")
    _check(isinstance(body, str) and len(body) <= 4096 and isinstance(pics, list) and len(pics) <= 12
           and all(isinstance(v, str) and len(v) <= 512 for v in pics)
           and isinstance(date, str) and len(date) <= 80, "RSS 附加字段类型或长度无效。")
    if date:
        try:
            dt = parsedate_to_datetime(date)
            matches = dt.tzinfo is not None and dt.timestamp() == item["pubDate_timestamp"]
        except (TypeError, ValueError, OverflowError, OSError):
            matches = False
        _check(matches, "pubDate 需要时区，且须与发布时间的 Unix 秒一致。")
    return dict(title=item["title"], source=item["chan_title"], url=item["link"], ts=item["pubDate_timestamp"])


def _link_key(url):
    parsed = urlsplit(url)
    return parsed.hostname, parsed.path.rstrip("/")


def check_news(row, now):
    url = row["url"]
    _check(_plain(row["title"], 60) and _plain(row["source"], 40) and row["source"] != "未知频道"
           and library._valid_url(url) and not {"..", "."}.intersection(url.split("/"))
           and not re.search(r"wxid|token|apikey|private[_-]?key|(?:\d[-_.]?){10}", url, re.I)
           and news_items([dict(row, approved=True)], now),
           "资讯须有安全标题、明确来源、无参数的公开 HTTPS 链接和近七天内的 Unix 秒。")


def parse(mode, text, space, now):
    """返回仅含分群草稿允许字段的待审条目。任何一条有误均不接受整批。"""
    _check(mode in ("qa", "rss", "a3"), "请选择问答、RSSItem 或 A3 资讯。")
    try:
        if not isinstance(text, str) or not 0 < len(text.encode("utf8")) <= MAX_BYTES:
            raise Invalid("请粘贴不超过 10 KiB 的 JSON 数组。")
        values = json.loads(text, object_pairs_hook=library._object)
    except Invalid:
        raise
    except (ValueError, RecursionError):
        raise Invalid("JSON 无效，请检查编码、括号和重复字段。") from None
    _check(isinstance(values, list) and 1 <= len(values) <= 20, "每次只接收 1 至 20 条记录组成的数组。")
    kind = "memories" if mode == "qa" else "news"
    names = {library.normalize(k) for v in space[kind] for k in [v["title"], *v.get("aliases", [])]}
    links = {_link_key(v["url"]) for v in space["news"]}
    rows = []
    batch = secrets.token_hex(4)
    for number, item in enumerate(values, 1):
        try:
            _check(isinstance(item, dict), "每条记录都须为 JSON 对象。")
            if mode == "qa":
                row = _question(item, batch, number)
            else:
                row = _rss(item, mode)
                check_news(row, now)
                link = _link_key(row["url"])
                _check(link not in links, "与本群或本批已有资讯链接重复。")
                links.add(link)
            keys = {library.normalize(k) for k in [row["title"], *row.get("aliases", [])]}
            _check(not keys.intersection(names), "与本群或本批已有标题或别名重复。")
            names.update(keys)
        except Invalid as exc:
            raise Invalid(f"第 {number} 条未通过。{exc}") from None
        rows.append(dict(row, id=PREFIX+secrets.token_hex(16), approved=False, recalled=False))
    return kind, rows
