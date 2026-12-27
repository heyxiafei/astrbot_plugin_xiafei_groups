"""独立的本机合成草稿。只在导出和试问时投影为插件的两个文件。"""
from __future__ import annotations

from copy import deepcopy
import fcntl
import io
import json
import os
import re
import secrets
import stat
import time
import zipfile
from contextlib import contextmanager
from pathlib import Path

if __package__:
    from . import adaptive, candidates, followup, group_space, library, plugin_import
    from .preview import _UNSAFE
else:
    import adaptive
    import candidates
    import followup
    import group_space
    import library
    import plugin_import
    from preview import _UNSAFE

ROOT = Path(__file__).resolve().parent
DEFAULT_DIR = ROOT / ".a4-admin-drafts"
FILE = "draft.json"
LIMIT = group_space.LIMIT + library.LIMIT + 200_000
IDENTITY = ("platform_id", "account_id", "group")
FIELDS = {
    "memories": {"title", "aliases", "content", "source"},
    "library": {"type", "title", "aliases", "content", "url"},
    "news": {"title", "source", "url", "ts"},
}
QUESTIONS = {
    "PLA 拉丝": ("刚拿到第一台机器，PLA 拉丝怎么办，回抽是啥？", "PLA 拉丝怎么办？",
               "我烘过料，做了温度塔和回抽距离对照，PLA 还是拉丝，下一步怎么排查？"),
    "PETG 翘边": ("刚接触打印，PETG 翘边，热床是啥？", "PETG 翘边咋办？",
                "我做过几组床温对照，PETG 依然翘边，怎么解决？"),
}


class Invalid(ValueError):
    pass


class Conflict(Invalid):
    pass


def require(ok, message="请求格式不符，未保存。"):
    if not ok:
        raise Invalid(message)


def encode(value):
    return json.dumps(value, ensure_ascii=False, allow_nan=False, separators=(",", ":")).encode("utf8")


def decode(data):
    try:
        return json.loads(data.decode("utf8"), object_pairs_hook=library._object)
    except (ValueError, RecursionError):
        raise Invalid("无法解析草稿或请求，已停止操作。") from None


def key(space):
    return [space[k] for k in IDENTITY]


def uid():
    return secrets.token_hex(16)


def policy(style="standard", infer_experience=False, two_turn=False):
    return dict(style=style, infer_experience=infer_experience, two_turn=two_turn, scope="all")


def reviewed(space, row, bodies):
    bound = dict(space, library_ids=[r["id"] for r in space["library"] if r is row])
    try:
        return adaptive.review_variants(bound, row, bodies, _UNSAFE)
    except ValueError:
        raise Invalid("分层正文未通过校验，请检查群绑定、来源和审核状态。") from None


def seed(*, legacy=False):
    examples = ROOT / "tests"
    spaces = decode((examples / "spaces.example.json").read_bytes())
    catalog = decode((examples / "library.spaces.example.json").read_bytes())
    for s in spaces:
        ids = s.pop("library_ids")
        s["library"] = [r for r in catalog if r["id"] in ids]
        for r in s["memories"]:
            r["id"] = uid()  # 原样例的短 ID 只在群内唯一
    if legacy:
        return dict(version=uid(), spaces=spaces)
    # 仅新建合成样例时配置，不根据群名识别领域，不重写旧草稿。
    for s in spaces:
        s["answer_policy"] = policy()
    sample = spaces[0]
    faq = next(r for r in sample["library"] if r["id"] == "stringing")
    prepare_example(sample, faq)
    return dict(version=uid(), spaces=spaces)


def prepare_example(sample, faq):
    faq["content"] = "先用当前设置试打一个双柱小模型，拍下两柱间的细丝。把它作为对照，下一次只改一项。"
    faq["variants"] = reviewed(sample, faq, {
        "beginner": "先在切片预览里找喷嘴从一根柱子移到另一根的路线。用当前设置试打，看看两柱间有没有细丝。回抽就是喷嘴空走前把耗材往回拉一点。一次只改一项。",
        "advanced": "先从已有对照中选出细丝最少且表面完整的一组。对照切片预览，检查细丝是否集中在跨空移动处。固定模型、温度和回抽，只改空移路线，观察细丝位置是否随之改变。",
    })


def project(state):
    """同时校验待审、撤回条目，确保任何一次保存都可按 A4 的上限导出。"""
    require(isinstance(state, dict) and set(state) - {"candidate_decisions"} == {"version", "spaces"}
            and isinstance(state["version"], str) and re.fullmatch("[a-f0-9]{32}", state["version"])
            and isinstance(state["spaces"], list) and state["spaces"], "草稿结构错误。")
    decisions = state.get("candidate_decisions", {})
    require(isinstance(decisions, dict) and len(decisions) <= 2000
            and all(isinstance(k, str) and re.fullmatch("[a-f0-9]{64}", k)
                    and type(t) is int and 0 < t <= 4102444800 for k, t in decisions.items()),
            "候选去重记录异常或达到上限。")
    spaces, catalog, bindings, ids = [], [], set(), set()
    for s in state["spaces"]:
        require(isinstance(s, dict) and set(s) - {"answer_policy"} == (group_space._FIELDS - {"library_ids"}) | {"library"}
                and all(isinstance(s[k], list) for k in FIELDS), "群字段不完整。")
        require(all(isinstance(v, str) and re.fullmatch(r"[\w.@:+-]{1,128}", v) for v in key(s)),
                "请填写有效的平台、账号和原生群 ID。")
        binding = tuple(key(s))
        require(binding not in bindings, "该平台、账号和群 ID 已存在，请选择已有群。")
        bindings.add(binding)
        for kind in FIELDS:
            for row in s[kind]:
                require(isinstance(row, dict) and isinstance(row.get("id"), str)
                        and group_space._ID.fullmatch(row["id"]) and row["id"] not in ids, "条目标识无效或重复。")
                ids.add(row["id"])
                if kind != "memories":
                    url = row.get("url")
                    require(library._valid_url(url) and not {"..", "."}.intersection(url.split("/")),
                            "请使用公开域名的 HTTPS 地址，不要带参数、锚点或相对路径。")
                if kind == "library":
                    require(set(row) - {"variants"} == FIELDS[kind] | {"id", "approved", "recalled", "groups"}
                            and row["groups"] == [s["group"]] and type(row["approved"]) is bool
                            and type(row["recalled"]) is bool and library.approved(
                                [dict(row, approved=True, recalled=False)], s["group"], _UNSAFE
                            ), "资料不符合 A3 规则。别名限文字和数字，请检查长度、正文和来源。")
                    if "variants" in row:
                        variants = row["variants"]
                        require(row["type"] == "faq" and isinstance(variants, dict), "只有常见问题可填写分层正文。")
                        if row["approved"]:
                            bodies = {k: v for k, v in variants.items() if k != "version"}
                            require(variants == reviewed(s, row, bodies), "已审正文或来源有变化，请重新审核。")
                        else:
                            require(adaptive.valid_bodies(variants, _UNSAFE),
                                    "入门和进阶正文各限 1 至 180 字，请去除链接、换行或敏感内容。")
                require(not (row.get("approved") and row.get("recalled")), "审核状态冲突。")
        projected = dict(s)
        catalog.extend(projected.pop("library"))
        projected["library_ids"] = [r["id"] for r in s["library"]]
        projected["news"] = [{k: v for k, v in r.items() if k != "id"} for r in s["news"]]
        require(group_space._valid(projected, _UNSAFE),
                "请检查原生群 ID、文本、有效期和开关。群记忆标题或别名不能与另一条重名，资讯地址不能重复。")
        setting = projected.get("answer_policy", {})
        require(not setting.get("two_turn") or setting.get("infer_experience"),
                "启用两轮校准前，请先开启打印经验推测。")
        spaces.append(projected)
    require(len(catalog) <= 500 and len(encode(catalog)) <= library.LIMIT
            and len(encode(spaces)) <= group_space.LIMIT and len(encode(state)) <= LIMIT,
            "已达到插件文件或条目上限，未保存。")
    # 外部导入条目待审或撤回时仅留在草稿。仍对完整草稿执行上方格式和容量检查。
    for s, projected in zip(state["spaces"], spaces):
        for kind in ("memories", "news"):
            projected[kind] = [row for raw, row in zip(s[kind], projected[kind])
                               if not plugin_import.imported(raw["id"]) or raw["approved"]]
        require(not projected["features"]["auto_news"] or not any(
            plugin_import.imported(r["id"]) and r["approved"] for r in s["news"]
        ), "导入资讯仅供点名查询。请先关闭主动资讯，或撤回本群已审导入资讯。")
    return spaces, catalog


def export(files):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w", compression=zipfile.ZIP_DEFLATED) as archive:
        for name, rows in zip(("spaces.json", "library.json"), files):
            archive.writestr(name, encode(rows))
    return stream.getvalue()


def simulation_choice(s, scenario):
    """只接受合成选项。限定 FAQ，不接收成员、指纹、文件名或客户端构造的经验记录。"""
    if scenario == "none":
        return None
    require(isinstance(scenario, str) and re.fullmatch(r"(beginner|advanced):[a-zA-Z0-9_-]{1,64}", scenario),
            "请在本群已审资料中选择模拟记录。")
    level, item = scenario.split(":")
    require(any(r["id"] == item and r["type"] == "faq" for r in s["library"]), "模拟资料不属于本群。")
    return lambda row: (level, None) if row["id"] == item else None


def simulate(s, files, request, recent, hints=None):
    require(type(request["mention"]) is bool and isinstance(request["text"], str)
            and 0 < len(request["text"]) <= 120, "试问内容限 1 到 120 个字。")
    room = s["group"]
    now = int(time.time())
    payload = dict(group_mode=True, platform_id=s["platform_id"], account_id=s["account_id"],
                   group=room, allowed_groups=[room], library_groups=[room], news_groups=[room],
                   guide_available=False, spaces=files[0], library=files[1], mode="mention",
                   mention=request["mention"], text=request["text"], now=now)
    previous = prior = confirmed = None
    interactive = "scenario" in request
    if interactive:
        require("page" in request and "previous" in request and recent is not None and hints is not None)
    if "page" in request:
        page, token = request["page"], request["previous"]
        require(isinstance(page, str) and re.fullmatch("[a-f0-9]{32}", page)
                and (token is None or isinstance(token, str) and re.fullmatch("[a-f0-9]{32}", token)))
        scope = page, request["version"]
        if interactive:
            confirmed = simulation_choice(s, request["scenario"])
            scope += (tuple(key(s)), request["scenario"])
        turn = recent.get(scope, now)
        if interactive:
            # 游标只能消费一次。并行请求中的迟到者不能覆盖已完成的试问。
            if token != (turn.source if turn else None):
                raise Conflict("试问已更新，请清除本页试问后重试。")
            if turn:
                prior = hints.get(scope, now)
            else:
                # 引用缓存可能先于经验缓存达到上限。新会话不能复活被淘汰的提示。
                hints.items.pop(scope, None)
        recent.discard(scope, turn)
        if turn and token == turn.source:
            previous = turn.ref
    _, answer, reference = followup.resolve(payload, previous, hint=prior.ref if prior else None,
                                            confirmed=confirmed)
    if interactive:
        # 本机预览以完成一次试问模拟送达。只在强自述时起算，历史选答不续期。
        if answer.get("evidence"):
            basis = reference or previous
            hint = followup.Hint(basis.item, basis.version, answer["evidence"])
            hints.start(scope, now, "", hint)
        elif prior and ((reference and reference.version != prior.ref.version)
                        or (answer.get("probe") and reference.item == prior.ref.item)
                        or answer["reason"] in ("unbound", "no_reference", "library_off")):
            hints.discard(scope, prior)
        answer["cursor"] = uid()
        recent.start(scope, now, answer["cursor"], reference)
        if reference:
            answer["next"] = answer["cursor"]
    elif "page" in request and reference:
        answer["next"] = uid()
        recent.start(scope, now, answer["next"], reference)
    return answer


def compare(s, files, demo):
    """试问逐条走实际决策。只在内存中的当前绑定模拟开关，不消费本群试问的引用。"""
    spaces, catalog = files
    sample = False
    if demo:
        setting = dict(s.get("answer_policy", {}), infer_experience=True)
        spaces = [dict(x, answer_policy=setting) if key(x) == key(s) else x for x in spaces]
        # 旧草稿仅在原样例绑定且该已审条目逐字段相同时演示预置版本。
        if "answer_policy" not in s and any(r["id"] == "stringing" for r in s["library"]):
            original = seed(legacy=True)["spaces"][0]
            faq = next(r for r in original["library"] if r["id"] == "stringing")
            base = dict(faq)
            if key(s) == key(original) and base in s["library"]:
                prepare_example(original, faq)
                catalog = [faq if r == base else r for r in catalog]
                sample = True
    topics = []
    for topic, questions in QUESTIONS.items():
        if not any(r["type"] == "faq" and any(library.normalize(topic) in library.normalize(name)
                   for name in [r["title"], *r["aliases"]]) for r in s["library"]):
            continue
        trials = []
        for text in questions:
            answer = simulate(s, (spaces, catalog), dict(text=text, mention=True), None)
            if answer["reason"] == "library_empty":
                answer = dict(reply="", reason="no_single", sources=[])
            trials.append(dict(text=text, answer=answer))
        topics.append(dict(topic=topic, trials=trials))
    # 仅按已保存设置列出可校准条目，不能从对照的模拟开关或题名推断。
    eligible = [r["id"] for r in s["library"]
                if s["enabled"] and s["features"]["library"] and r["approved"] and not r["recalled"]
                and adaptive.calibration_topic(r, s.get("answer_policy", {}))]
    return dict(demo=demo, sample=sample, topics=topics, eligible=eligible)


def edit(state, s, req):
    op = req["op"]
    fields = set(req) - {"op", "key", "version"}
    if op == "add":
        require(fields == {"topic"} and not s, "绑定已存在或新增字段有误。")
        flags = {name: name in ("memory", "library") for name in group_space.FEATURES}
        state["spaces"].append(dict(zip(IDENTITY, req["key"]), topic=req["topic"], enabled=False, answer_policy=policy(),
                                    features=flags, memories=[], library=[], news=[]))
        return
    require(s, "找不到该群，请刷新。")
    if op == "policy":
        require(fields - {"two_turn"} == {"style", "infer_experience"})
        setting = policy(req["style"], req["infer_experience"], req.get("two_turn", False))
        require(adaptive.valid_policy(setting), "请选择普通、简短或分步，并检查打印经验开关。")
        require(not setting["two_turn"] or setting["infer_experience"], "启用两轮校准前，请先开启打印经验推测。")
        s["answer_policy"] = setting
        return
    if op == "settings":
        require(fields == {"topic", "enabled", "features"})
        s.update(topic=req["topic"], enabled=req["enabled"], features=req["features"])
        return
    if op == "clear":
        require(fields == {"confirm"} and req["confirm"] == s["group"], "确认的群 ID 不匹配。")
        s["memories"].clear()
        return
    require(op in ("save", "review") and fields == {"kind", "id", "value"})
    kind, ident, value = req["kind"], req["id"], req["value"]
    require(isinstance(kind, str) and kind in FIELDS)
    rows = s[kind]
    row = next((r for r in rows if r["id"] == ident), None)
    require(row is not None or (ident is None and op == "save"), "条目不属于当前群或已被清空。")
    if op == "review":
        require(value in ("approve", "withdraw"))
        if value == "approve" and kind == "news" and plugin_import.imported(ident):
            try:
                plugin_import.check_news(row, int(time.time()))
            except plugin_import.Invalid as exc:
                raise Invalid(str(exc)) from None
        row.update(approved=value == "approve", recalled=value == "withdraw")
        if kind == "library" and "variants" in row:
            bodies = {k: v for k, v in row["variants"].items() if k != "version"}
            row["variants"] = reviewed(s, row, bodies) if row["approved"] else bodies
        return
    require(isinstance(value, dict))
    expected = FIELDS[kind]
    if kind == "library" and "variants" in value:
        require(value.get("type") == "faq" and adaptive.valid_bodies(value["variants"], _UNSAFE),
                "请只为常见问题填写入门或进阶正文，各限 1 至 180 字，不含链接、换行或敏感内容。")
        expected = expected | {"variants"}
        s.setdefault("answer_policy", policy())
    require(set(value) == expected or (kind != "library" and set(value) == expected | {"expires_at"}))
    item = dict(value, id=ident or uid(), approved=False, recalled=False)
    if kind == "library":
        item["groups"] = [s["group"]]
    if row is None:
        rows.append(item)
    else:
        rows[rows.index(row)] = item


class Draft:
    """一个受目录锁保护的快照。只在首次成功创建专属目录时初始化。"""

    def __init__(self, directory=DEFAULT_DIR, *, native=None):
        self.native = native
        self.batch = None
        self.imports = {}
        self.path = Path(directory)
        self.recent = followup.Recent()
        self.hints = followup.Recent()
        require(self.path.is_absolute() and self.path.resolve() == self.path, "草稿路径不可经过软链。")
        try:
            self.path.mkdir(mode=0o700)
        except FileExistsError:
            new = False
        else:
            new = True
        with self.locked() as fd:
            if new:
                state = seed()
                project(state)
                self._write(fd, state, initial=True)
            else:
                project(self._read(fd))

    @contextmanager
    def locked(self):
        require(self.path.resolve(strict=True) == self.path, "草稿目录不可经过软链。")
        fd = os.open(self.path, os.O_DIRECTORY | os.O_NOFOLLOW)
        try:
            fcntl.flock(fd, fcntl.LOCK_EX)
            yield fd
        finally:
            os.close(fd)

    @staticmethod
    def _read(fd):
        with os.fdopen(os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=fd), "rb") as f:
            info = os.fstat(f.fileno())
            require(stat.S_ISREG(info.st_mode) and info.st_nlink == 1 and info.st_size <= LIMIT, "草稿文件不安全。")
            data = f.read(LIMIT + 1)
            require(len(data) == info.st_size)
            return decode(data)

    @staticmethod
    def _write(fd, state, *, initial=False):
        name = ".save-" + uid()
        tmp = os.open(name, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW, 0o600, dir_fd=fd)
        try:
            with os.fdopen(tmp, "wb") as f:
                f.write(encode(state))
                f.flush()
                os.fsync(f.fileno())
            if initial:
                os.link(name, FILE, src_dir_fd=fd, dst_dir_fd=fd)
            else:
                os.replace(name, FILE, src_dir_fd=fd, dst_dir_fd=fd)
            os.fsync(fd)
        finally:
            try:
                os.unlink(name, dir_fd=fd)
            except FileNotFoundError:
                pass

    def _source(self, binding, mode, at):
        if mode == "native":
            snapshot = self.native(binding) if self.native else None
            require(snapshot, "没有可复核的本机缓存。请检查授权、群开关和最近一次扫描。")
            return snapshot
        require(mode in ("demo", "move", "cancel", "recall"))
        rows = candidates.sample(binding, mode, at)
        require(rows is not None, "仅预置的三个合成绑定提供回放。")
        return mode, rows

    def _review(self, state, s, req):
        """批次只驻留内存。所有动作均在草稿锁内复核服务端快照，浏览器只提交选择。"""
        require(s and s["enabled"] and s["features"]["memory"], "请先启用本群和群记忆。")
        page = req.get("page")
        require(isinstance(page, str) and re.fullmatch("[a-f0-9]{32}", page))
        binding, now = tuple(key(s)), int(time.time())
        fields = set(req) - {"op", "page", "version", "key"}
        seen = {k: t for k, t in state.get("candidate_decisions", {}).items() if now < t}
        if req["op"] == "discover":
            require(fields == {"mode"})
            mode = req["mode"]
            snapshot = self._source(binding, mode, now)
            names = {library.normalize(v) for m in s["memories"] for v in [m["title"], *m["aliases"]]}
            rows = [deepcopy(r) for r in snapshot[1] if r["id"] not in seen and
                    not names.intersection(library.normalize(v) for v in [r["title"], *r["aliases"]])]
            return dict(binding=binding, at=now, page=page, mode=mode, basis=candidates.digest(snapshot), rows=rows)
        action = req.get("action")
        require(action in ("approve", "reject", "edit")
                and fields == ({"batch", "id", "action", "value"} if action == "edit" else {"batch", "id", "action"}))
        batch = deepcopy(self.batch)
        if (not batch or batch["binding"] != binding or batch["page"] != page
                or batch["token"] != req["batch"] or batch["version"] != state["version"]
                or not 0 <= now - batch["at"] < candidates.REVIEW_TTL):
            raise Conflict("候选批次已失效，请在本群重新提取。")
        item = next((r for r in batch["rows"] if r["id"] == req["id"]), None)
        require(item and item["id"] not in seen, "该候选已处理或不存在。")
        if action != "reject":
            snapshot = self._source(binding, batch["mode"], batch["at"])
            if candidates.digest(snapshot) != batch["basis"] or not 0 <= now - item["at"] < candidates.TTL:
                raise Conflict("来源已更新或过期，请重新提取。")
        if action == "edit":
            value = req["value"]
            require(isinstance(value, dict) and set(value) == {"title", "aliases", "content"}
                    and isinstance(value["aliases"], list) and 1 <= len(value["aliases"]) <= 6
                    and all(isinstance(v, str) and re.fullmatch(r"[\w-]{2,48}", v) and candidates.safe(v)
                            for v in [value["title"], *value["aliases"]])
                    and candidates.safe(value["content"]), "请保留条件，填写简短结论和可查询的别名，去除敏感信息。")
            item.setdefault("original", item["content"])
            item.update(deepcopy(value))
        if action != "reject":
            memory = {k: item[k] for k in FIELDS["memories"]}
            memory.update(id=uid(), approved=True, recalled=False)
            if item["reason"] in ("明确改期", "明确决定"):
                memory["expires_at"] = item["at"] + candidates.TTL
            s["memories"].append(memory)
            project(state)  # 同名、归属、长度及上限按正式条目验证
            if action == "edit":
                s["memories"].pop()
                return batch
        seen[item["id"]] = now + candidates.TTL
        state["candidate_decisions"] = seen
        batch["rows"].remove(item)
        return batch

    def _import(self, state, s, req, now):
        """只在草稿锁内调用。跨页、跨群、旧版本和旧预览均不能送审。"""
        page = req.get("page")
        require(s and isinstance(page, str) and re.fullmatch("[a-f0-9]{32}", page))
        fields = set(req) - {"op", "page", "version", "key"}
        saved = self.imports.pop(page, None)
        try:
            if req["op"] == "import_preview":
                require(fields == {"mode", "text"})
                kind, rows = plugin_import.parse(req["mode"], req["text"], s, now)
                stamp = candidates.digest(state["version"], s)
                s[kind].extend(rows)
                project(state)
                token = uid()
                if len(self.imports) >= 32:
                    self.imports.pop(next(iter(self.imports)))
                self.imports[page] = (now, token, stamp, kind, rows)
                return dict(token=token, kind=kind, rows=[
                    {k: row[k] for k in FIELDS[kind]} for row in deepcopy(rows)
                ])
            require(fields == {"token"})
            if not saved or saved[1] != req["token"] or saved[2] != candidates.digest(state["version"], s):
                raise Conflict("预览已失效或目标群已变更，请在本群重新预览。")
            kind, rows = saved[3:]
            if kind == "news":
                for row in rows:
                    plugin_import.check_news(row, now)
            s[kind].extend(rows)
        except plugin_import.Invalid as exc:
            raise Invalid(str(exc)) from None

    def handle(self, req):
        require(isinstance(req, dict) and "op" in req)
        with self.locked() as fd:
            state = self._read(fd)
            files = project(state)
            now = int(time.time())
            self.imports = {p: b for p, b in self.imports.items() if 0 <= now - b[0] < plugin_import.TTL}
            if self.batch and (self.batch["version"] != state["version"] or
                               not 0 <= int(time.time()) - self.batch["at"] < candidates.REVIEW_TTL):
                self.batch = None
            if req == {"op": "state"}:
                return state
            if req.get("version") != state["version"]:
                raise Conflict("草稿已在其他页面更新。请先复制未保存内容，再刷新页面。")
            if req["op"] == "export":
                require(set(req) == {"op", "version"})
                return export(files)
            target = req.get("key")
            require(isinstance(target, list) and len(target) == 3 and all(isinstance(k, str) for k in target))
            s = next((x for x in state["spaces"] if key(x) == target), None)
            if req["op"] == "compare":
                require(s and set(req) == {"op", "version", "key", "demo"} and type(req["demo"]) is bool)
                return dict(compare(s, files, req["demo"]), sample_source=candidates.has_sample(tuple(target)),
                            native_source=self.native is not None)
            if req["op"] == "forget_trial":
                require(s and set(req) == {"op", "version", "key", "page"}
                        and isinstance(req["page"], str) and re.fullmatch("[a-f0-9]{32}", req["page"]))
                for cache in (self.recent, self.hints):
                    for scope in list(cache.items):
                        if scope[:3] == (req["page"], req["version"], tuple(target)):
                            del cache.items[scope]
                return {"cleared": True}
            if req["op"] == "preview":
                fields = {"op", "version", "key", "text", "mention"}
                paged = fields | {"page", "previous"}
                require(s and set(req) in (fields, paged, paged | {"scenario"}))
                return simulate(s, files, req, self.recent, self.hints)
            if req["op"] in ("import_preview", "import_pending"):
                result = self._import(state, s, req, now)
                if result is not None:
                    return result
                batch = None
            elif req["op"] in ("discover", "candidate"):
                batch = self._review(state, s, req)
            else:
                edit(state, s, req)
                batch = None
            state["version"] = uid()
            project(state)
            self._write(fd, state)
            self.recent.items.clear()
            self.hints.items.clear()
            self.imports.clear()
            self.batch = batch
            if batch is not None:
                batch.update(version=state["version"], token=uid())
                visible = [{k: v for k, v in r.items() if k not in ("revision", "at")} for r in batch["rows"]]
                return dict(state=state, token=batch["token"], mode=batch["mode"],
                            rows=deepcopy(visible), expires=batch["at"] + candidates.REVIEW_TTL)
            return state
