"""独立微信实例上的 AstrBot 插件。没有连接、抓取或登录微信的代码。"""

from __future__ import annotations

import asyncio
import json
import sqlite3
import time
from contextlib import closing, suppress
from datetime import datetime
from pathlib import Path

from astrbot.api.event import AstrMessageEvent, MessageChain, filter
from astrbot.api.star import Context, Star, StarTools
from astrbot.core.knowledge_base.retrieval.tokenizer import build_fts5_or_query

from . import candidates, experience, followup, group_space, library, readonly
from .ledger import QUICK_SECONDS, Ledger, key
from .preview import SH, _UNSAFE, direct_mention, headline, intent, plan_slot, preview

NAME = "astrbot_plugin_xiafei_groups"


def library_lookup(names, topic):
    """复用 AstrBot 的短语转义与 MATCH 构造。汉字按字隔开，保留相邻顺序。"""
    with closing(sqlite3.connect(":memory:")) as db:
        db.execute("PRAGMA temp_store=MEMORY")
        db.execute("CREATE VIRTUAL TABLE names USING fts5(id UNINDEXED, phrase)")
        db.executemany("INSERT INTO names VALUES (?, ?)",
                       ((uid, " ".join(n)) for uid, aliases in names.items() for n in aliases))
        query = build_fts5_or_query([" ".join(topic)])
        return {uid for uid, in db.execute("SELECT id FROM names WHERE names MATCH ?", (query,))}


def library_preview(path, payload):
    return preview(dict(payload, library=library.load(path)), lookup=library_lookup)


def read_space(path, payload, action, previous=None, hint=None, scope=None):
    data = dict(payload, spaces=group_space.load(path))
    loader = (lambda: library.load(path)) if action in ("library", "help", "followup") else None

    def confirmed(row):
        return experience.lookup(path, scope, row, payload["now"])

    return followup.resolve(data, previous, lookup=library_lookup, load_library=loader,
                            hint=hint, confirmed=confirmed)


def scope_of(adapter, room, sender):
    return adapter.meta().id, adapter.native_config.account_id, room, key(sender)


def load_news(path: Path):
    if not path.is_file() or path.is_symlink() or path.stat().st_size > 200000:
        return []
    try:
        news = json.loads(path.read_text(encoding="utf-8"))
        return news if isinstance(news, list) else []
    except (OSError, UnicodeError, ValueError):
        return []


def bound(cfg: dict, adapter, room: str):
    native = adapter.native_config
    allowed = cfg.get("groups")
    return (
        cfg.get("enabled") is True
        and adapter.meta().name == "wechat_native"
        and adapter.meta().id == cfg.get("platform_id")
        and bool(adapter.bot_self_id)
        and native.account_id == cfg.get("account_id")
        and bool(native.account_id)
        and native.group_reply_mode == "mention"
        and native.enable_private_reply is False
        and native.enable_group_summary is True
        and bool(native.allowed_groups)
        and isinstance(allowed, list)
        and isinstance(room, str)
        and room.endswith("@chatroom")
        and room in allowed
        and room in native.allowed_groups
        and not adapter.stopped
    )


def scheduling(cfg, mode):
    return {
        "active": mode != "mention",
        "time": cfg.get(mode + "_time"),
        "quiet_start": cfg.get("quiet_start", 22),
        "quiet_end": cfg.get("quiet_end", 8),
        "min_msgs": cfg.get("min_msgs", 12),
        "min_speakers": cfg.get("min_speakers", 3),
    }


def records(adapter, room: str, omit: str = ""):
    snapshots = tuple(
        r
        for r in adapter.summary_cache.snapshot(room)
        if r.thread == room and r.id != omit and r.sender != adapter.bot_self_id
    )
    lines = [
        {
            "group": room,
            "id": r.id,
            "ts": r.timestamp,
            "text": r.text,
            "truncated": r.truncated,
            "sender": r.sender,
            "recalled": False,
        }
        for r in snapshots
    ]
    return snapshots, lines


class XiafeiGroups(Star):
    def __init__(self, context: Context, config: dict):
        super().__init__(context)
        self.settings = config
        self.task = None
        self.store = None
        self.path = None
        self.recent = followup.Recent()
        self.hints = followup.Recent()
        self.hint_epoch = 0
        self.pending = {}
        self.candidate_loop = None

    def clear_experience(self):
        self.hint_epoch += 1
        self.hints.items.clear()

    def _hint(self, adapter, identity, now):
        turn = self.hints.get(identity, now)
        if turn:
            for source in (turn.source, turn.ref.parent):
                if source and adapter.state.message_status(source) != "replied":
                    self.hints.discard(identity, turn)
                    return None
        return turn

    def _check_group_hints(self, scope, space, policy, reference):
        # 本群任何人触发读配置时，失效的版本都不能在恢复开关后重新生效。
        settings = (space or {}).get("answer_policy", {})
        active = (space and space["features"]["library"] and policy["library_groups"]
                  and settings.get("two_turn") and settings.get("infer_experience"))
        binding = key(*scope[:3])
        for identity, entry in list(self.hints.items.items()):
            if identity[0] == binding and (not active or reference and entry.ref.version != reference.version):
                self.hints.discard(identity, entry)
        for other, turn in list(self.recent.items.items()):
            if (other[:3] == scope[:3] and turn.ref and turn.ref.probe
                    and (not active or reference and turn.ref.version != reference.version)):
                self.recent.discard(other, turn)

    async def initialize(self):
        self.path = StarTools.get_data_dir(NAME)
        self.store = await asyncio.to_thread(Ledger, self.path / "delivery.sqlite")
        if self.settings.get("enabled") is True and (
                candidates.bindings() or any(self.settings.get(k) for k in ("news_groups", "digest_groups"))):
            self.task = asyncio.create_task(self._run())

    async def terminate(self):
        self.pending.clear()
        self.candidate_loop = None
        self.recent.items.clear()
        self.clear_experience()
        if self.task:
            self.task.cancel()
            with suppress(asyncio.CancelledError):
                await self.task
            self.task = None

    @filter.event_message_type(filter.EventMessageType.ALL, priority=100000)
    async def intercept(self, event: AstrMessageEvent):
        """先于内置命令检查本专用实例。引用、私信、其他群和无关请求不回。"""
        if event.get_platform_name() != "wechat_native" or event.get_platform_id() != self.settings.get("platform_id"):
            return
        # 4.30.5 ProcessStage 的默认请求条件是 not event.call_llm。
        event.should_call_llm(True)
        try:
            room = event.get_group_id()
            adapter = event.adapter
            grouped = self.settings.get("group_mode") is True
            if not grouped or self.settings.get("enabled") is not True:
                self.recent.items.clear()
                self.clear_experience()
            if not room or not bound(self.settings, adapter, room):
                binding = adapter.meta().id, adapter.native_config.account_id, room
                for ident in list(self.hints.items):
                    if ident[0] == key(*binding):
                        del self.hints.items[ident]
                for scope in list(self.recent.items):
                    if scope[:3] == binding:
                        del self.recent.items[scope]
                return
            raw = event.message_obj.raw_message
            if not isinstance(raw, dict) or raw.get("direction") != "incoming" or raw.get("threadId") != room:
                return
            if (
                raw.get("accountId") != adapter.native_config.account_id
                or not isinstance(raw.get("senderId"), str)
                or not raw.get("senderId")
                or raw["senderId"] == adapter.bot_self_id
            ):
                return
            if not direct_mention(raw, adapter.bot_self_id) or raw.get("id") != event.message_obj.message_id:
                return
            if raw.get("type") not in (1, 49) or (raw.get("type") == 49 and raw.get("appMessageType") != 57):
                return
            if adapter.state.message_status(raw["id"]) != "queued":
                return
            body = raw.get("body")
            text = headline(body) if isinstance(body, str) else ""
            action = intent(text, grouped=grouped, printing=grouped)
            if not grouped:
                if action or text == readonly.COMMAND:
                    await self._process(adapter, room, int(time.time()), "mention", event=event, text=text)
                return
            if not self._direct_request(event, room, raw["id"], text):
                return
            now = int(time.time())
            scope = scope_of(adapter, room, raw["senderId"])
            turn = self.recent.get(scope, now)
            continuing = bool(followup.question(text, turn.ref if turn else None))
            if continuing:
                if not turn or not turn.ref or turn.claimed:
                    return
                if adapter.state.message_status(turn.source) != "replied":
                    self.recent.discard(scope, turn)
                    return
                turn.claimed = True
            else:
                # 任何另一个真实点名话题均取代旧指代，即使新问题没有答案或正处于冷却期。
                self.recent.discard(scope, turn)
                if not action:
                    return
                turn = self.recent.start(scope, now, raw["id"]) if action == "library" else None
            status = None
            try:
                status = await self._process(adapter, room, now, "mention", event=event, text=text,
                                             scope=scope, turn=turn)
            finally:
                # 冷却中可稍后重问。追问不续期，不从失败或被撤回的发送建立引用。
                if continuing and status == "duplicate_or_cooldown":
                    turn.claimed = False
                elif turn and (continuing or not turn.ref):
                    self.recent.discard(scope, turn)
        except Exception as exc:
            self.logger.warning("群助手已停止本次处理，未转交默认回复。异常类型 %s", type(exc).__name__)
        finally:
            event.should_call_llm(True)
            event.stop_event()

    def _direct_request(self, event, room, source, text):
        adapter = event.adapter
        raw = event.message_obj.raw_message
        if self.settings.get("group_mode") and (
            type(raw.get("type")) is not int or "userIds" not in (raw.get("mentions") or {})
        ):
            return False
        if (
            not bound(self.settings, adapter, room)
            or event.is_private_chat() or event.get_group_id() != room
            or event.get_self_id() != adapter.bot_self_id
            or event.get_platform_id() != adapter.meta().id
            or raw.get("type") != 1 or raw.get("quote") is not None
            or raw.get("direction") != "incoming" or raw.get("threadId") != room
            or raw.get("accountId") != adapter.native_config.account_id
            or not raw.get("senderId") or raw["senderId"] == adapter.bot_self_id
            or raw["senderId"] != event.get_sender_id()
            or not direct_mention(raw, adapter.bot_self_id)
            or raw["mentions"].get("userIds", [adapter.bot_self_id]) != [adapter.bot_self_id]
            or not source or raw.get("id") != source or event.message_obj.message_id != source
            or adapter.state.message_status(source) != "queued"
            or headline(raw["body"]) != text
        ):
            return False
        return True

    def _target(self, event, room, source):
        if not self._direct_request(event, room, source, readonly.COMMAND):
            return None
        return readonly.resolve(self.context, self.settings, event, room)

    def _space_policy(self, room, event, action):
        cfg = self.settings
        policy = dict(group_mode=cfg.get("group_mode"), platform_id=cfg.get("platform_id"),
                      account_id=cfg.get("account_id"), guide_available=False)
        for field in ("groups", "library_groups", "guide_groups", "digest_groups", "news_groups"):
            values = cfg.get(field)
            policy["allowed_groups" if field == "groups" else field] = (
                [room] if group_space.allowed(values, room) else []
            )
        if action in ("help", "guide"):
            with suppress(Exception):
                policy["guide_available"] = bool(readonly.resolve(
                    self.context, cfg, event, room, menu=action == "help"
                ))
        return policy

    async def _process(self, adapter, room, now, mode, *, event=None, text="", scope=None, turn=None):
        if not bound(self.settings, adapter, room) or self.store is None or self.path is None:
            return "unbound"
        cfg = self.settings
        source = event.message_obj.message_id if event else ""
        auto = mode != "mention"
        if (auto and event is not None) or (not auto and not event):
            return "no_event"
        if auto and (mode not in ("digest", "news") or room not in cfg.get(mode + "_groups", [])):
            return "off"
        grouped = cfg.get("group_mode", False)
        if type(grouped) is not bool:
            return "off"
        if grouped and not auto and not self._direct_request(event, room, source, text):
            return "not_allowed"
        action = mode if auto else intent(text, grouped=grouped, printing=grouped)
        previous = turn.ref if turn else None
        if previous:
            action = "followup"
        extension = not auto and text == readonly.COMMAND
        if extension and not self._target(event, room, source):
            return "not_allowed"
        news = await asyncio.to_thread(load_news, self.path / "news.json") if not grouped and action == "news" else []
        cache, lines = records(adapter, room, source) if action in ("summary", "digest") else ((), [])
        opts = scheduling(cfg, mode)
        payload = dict(
            group=room,
            now=now,
            allowed_groups=[room],
            mode=mode,
            mention=not auto,
            text=text,
            messages=lines,
            news=news,
            policy=opts,
        )
        use_library = (not grouped and action in ("library", "help") and library.enabled(cfg.get("library_groups"), room)
                       and self._direct_request(event, room, source, text))
        if grouped:
            started = int(time.time())
            policy = self._space_policy(room, event, action)
            payload.update(policy)
            ident = (key(*scope[:3]), scope[3]) if scope else None
            epoch = self.hint_epoch
            prior = self._hint(adapter, ident, now) if ident else None
            hint = prior.ref if prior else None
            space, answer, reference = await asyncio.to_thread(read_space, self.path, payload, action, previous, hint, scope)
            if turn and self.recent.get(scope, int(time.time())) is not turn:
                return "invalidated"
            if ident:
                self._check_group_hints(scope, space, policy, reference)
            if prior and ((action == "library" and not reference) or (previous and answer["reason"] == "no_reference")):
                self.hints.discard(ident, prior)
            if extension and answer["reason"] != "guide":
                return "not_allowed"
        elif use_library:
            payload["library_groups"] = [room]
            answer = await asyncio.to_thread(library_preview, self.path, payload)
        elif action == "library":
            return "not_allowed"
        else:
            answer = {"sources": []} if extension else preview(payload)
        if not extension and not answer["reply"]:
            return answer["reason"]
        cited = tuple(m for m in cache if m.id in answer["sources"])
        if len(cited) != len(answer["sources"]):
            return "unknown_source"
        if mode == "digest" and len({m.sender for m in cited}) < max(2, cfg.get("min_speakers", 3)):
            return "few_speakers"
        platform = key(adapter.meta().id, adapter.native_config.account_id)
        slot = plan_slot(now, opts, len(lines), mode) if auto else "on-demand:" + source
        if not slot:
            return "off"
        if auto:
            mark = key(mode, *sorted(answer.get("links") or answer["sources"]))
        else:
            mark = key(source, readonly.COMMAND if extension else action)
        delay = 1800 if auto else max(30, int(cfg.get("cooldown", 180)))
        quick = (grouped and previous and answer.get("calibrated") and previous.probe
                 and 0 <= now - turn.at < QUICK_SECONDS)
        exception = ("on-demand:" + turn.source,) if quick else ()
        if not await asyncio.to_thread(self.store.reserve, platform, room, slot, mark, now, delay, *exception):
            if quick:
                return "invalidated"
            return "duplicate_or_cooldown"
        ok = False

        async def still_valid():
            # 不使用启动时缓存。扩展执行前后、主动/点名发送前均重读，并核对宿主权限。
            current = dict(payload, now=now + max(0, int(time.time()) - started))
            fresh = await asyncio.to_thread(read_space, self.path, current, action, previous, hint, scope)
            checked = int(time.time())
            return (fresh == (space, answer, reference) and bound(self.settings, adapter, room)
                    and (not quick or 0 <= checked - turn.at < QUICK_SECONDS)
                    and (not answer.get("confirmed") or experience.enabled() and checked < answer["valid_until"])
                    and (not answer.get("history") or self._hint(adapter, ident, checked) is prior)
                    and policy == self._space_policy(room, event, action)
                    and (not auto or opts == scheduling(self.settings, mode))
                    and (auto or self._direct_request(event, room, source, text))
                    and (not turn or (scope == scope_of(adapter, room, event.get_sender_id())
                                     and self.recent.get(scope, int(time.time())) is turn
                                     and (not previous or adapter.state.message_status(turn.source) == "replied")))
                    and adapter.summary_cache.contains(cited))

        try:
            if not bound(self.settings, adapter, room) or not adapter.summary_cache.contains(cited):
                return "invalidated"
            if auto and room not in cfg.get(mode + "_groups", []):
                return "disabled"
            if grouped and not await still_valid():
                return "invalidated"
            if not grouped and action == "news":
                fresh = await asyncio.to_thread(load_news, self.path / "news.json")
                if preview(dict(payload, news=fresh)) != answer:
                    return "invalidated"
            if use_library:
                fresh = await asyncio.to_thread(library_preview, self.path, payload)
                if (fresh != answer or not library.enabled(self.settings.get("library_groups"), room)
                        or not self._direct_request(event, room, source, text)):
                    return "invalidated"
            if extension:
                # reserve、处理程序都可能让出执行权，停用、重载或撤回后丢弃结果。
                target = self._target(event, room, source)
                if target is None:
                    return "disabled"
                async with asyncio.timeout(3):
                    reply = await readonly.execute(target)
                if grouped and not await still_valid():
                    return "invalidated"
                if not reply or self._target(event, room, source) is not target:
                    return "invalidated"
            else:
                reply = answer["reply"]
                if not grouped and action == "help":
                    # 宿主缺件时仍保留原有菜单，不推测扩展是否可用。
                    with suppress(Exception):
                        if readonly.resolve(self.context, cfg, event, room, menu=True):
                            reply += f"\n本群还可以点名问「{readonly.COMMAND}」。"
            if self.settings.get("group_mode", False) is not grouped:
                return "invalidated"
            msg = MessageChain().message(reply)
            if event is not None:
                if adapter.state.message_status(source) != "queued" or not direct_mention(
                    event.message_obj.raw_message, adapter.bot_self_id
                ):
                    return "invalidated"
                if cited:
                    event.set_extra("wechat_native_summary_records", cited)
                await event.send(msg)
                ok = adapter.state.message_status(source) == "replied"
                delivered = int(time.time())
                if ok and turn and self.recent.get(scope, delivered) is turn:
                    if answer.get("probe") and prior and reference.item == prior.ref.item:
                        # 当前自述有冲突或纠正，不能在下一条无信息的求助里复用旧提示。
                        self.hints.discard(ident, prior)
                    if (answer.get("evidence") and epoch == self.hint_epoch and bound(self.settings, adapter, room)
                            and self.settings.get("group_mode") is True
                            and (not previous or adapter.state.message_status(turn.source) == "replied")
                            and (not quick or 0 <= delivered - turn.at < QUICK_SECONDS)):
                        basis = previous or reference
                        learned = followup.Hint(basis.item, basis.version, answer["evidence"],
                                                turn.source if previous else "")
                        self.hints.start(ident, delivered, source, learned)
                    if reference:
                        turn.ref = reference
                        turn.at = delivered
            else:
                if not adapter.summary_cache.contains(cited):
                    return "invalidated"
                ok = await adapter.send_chain(room, msg)
            return "accepted" if ok is True else "unknown"
        finally:
            await asyncio.to_thread(self.store.finish, platform, room, slot, ok)

    def _collect(self, binding, spaces, now):
        platform, account, room = binding
        cfg = self.settings
        if (cfg.get("group_mode") is not True or platform != cfg.get("platform_id")
                or account != cfg.get("account_id") or binding not in candidates.bindings()):
            return None
        adapter = self.context.get_platform_inst(platform)
        if not adapter or not bound(cfg, adapter, room):
            return None
        space = group_space.select(dict(platform_id=platform, account_id=account, group=room,
                                        spaces=spaces, allowed_groups=cfg.get("groups")), _UNSAFE)
        if not space or not space["features"]["memory"]:
            return None
        # Native 只缓存本群新鲜入站文字。再排除点名处理过的消息、撤回和不可追溯来源。
        cache, lines = records(adapter, room)
        lines = [line for r, line in zip(cache, lines) if r.server_id
                 and adapter.state.message_status(r.id) == "ignored"
                 and not adapter.state.is_recalled(room, r.server_id)]
        return candidates.digest(space), candidates.extract(binding, lines, now, adapter.bot_self_id)

    def _verified_candidates(self, binding):
        # 此处在适配器事件循环执行。审核必须见到与最近扫描相同且仍有效的结论。
        saved = self.pending.get(binding)
        now = int(time.time())
        if saved and 0 <= now - saved[0] < 120:
            current = self._collect(binding, group_space.load(self.path), now)
            if current and current == saved[1]:
                return current
        self.pending.pop(binding, None)
        return None

    def candidate_source(self, binding):
        """仅同进程显式交给 Draft 的只读入口。HTTP 服务线程不能直接使用 Native 的 SQLite。"""
        loop = self.candidate_loop
        if loop is None or not loop.is_running():
            return None
        try:
            caller = asyncio.get_running_loop()
        except RuntimeError:
            caller = None
        if caller is loop:
            return self._verified_candidates(binding)

        async def check():
            return self._verified_candidates(binding)

        task = asyncio.run_coroutine_threadsafe(check(), loop)
        try:
            return task.result(timeout=2)
        except Exception:
            task.cancel()
            return None

    async def tick(self, now):
        cfg = self.settings
        grouped = cfg.get("group_mode", False)
        self.pending.clear()
        if cfg.get("enabled") is not True:
            return {}
        sources = candidates.bindings()
        if sources and grouped is True and self.path:
            self.candidate_loop = asyncio.get_running_loop()
            spaces = await asyncio.to_thread(group_space.load, self.path)
            for binding in sources:
                # 采集失败不影响其他群和原有定时任务。
                with suppress(Exception):
                    batch = self._collect(binding, spaces, now)
                    if batch and batch[1]:
                        self.pending[binding] = (now, batch)
        adapter = self.context.get_platform_inst(cfg.get("platform_id", ""))
        if not adapter or adapter.meta().name != "wechat_native":
            return {}
        out = {}
        for mode in ("digest", "news"):
            if cfg.get(mode + "_time") != datetime.fromtimestamp(now, SH).strftime("%H:%M"):
                continue
            rooms = cfg.get(mode + "_groups", [])
            if not isinstance(rooms, list):
                continue
            for group in tuple(rooms):
                if self.settings.get("group_mode", False) is not grouped:
                    return out
                if isinstance(group, str) and bound(cfg, adapter, group):
                    try:
                        out[(group, mode)] = await self._process(adapter, group, now, mode)
                    except Exception as exc:
                        out[(group, mode)] = "failed"
                        self.logger.warning("单群任务中止，未重发。异常类型 %s", type(exc).__name__)
        return out

    async def _run(self):
        # 仅在用户日后明确配置的实例中工作。跳过启动当分钟，永不回补离线时间。
        while True:
            await asyncio.sleep(60 - time.time() % 60 + 0.1)
            try:
                await self.tick(int(time.time()))
            except Exception as exc:
                self.logger.warning("本时段已跳过。异常类型 %s", type(exc).__name__)
