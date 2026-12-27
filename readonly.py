"""AstrBot 4.30.5。每次按当前注册表解析，不加载模块，不缓存插件对象。

本阶段只审核了 tests/guide_fixture.py。配置只能缩小群范围，不能指定代码。
宿主插件共享进程，此处的只读接口不能替代安装前的代码审核。
"""

from contextlib import aclosing
from functools import partial
from inspect import iscoroutinefunction, signature

from astrbot.core.message.components import Plain
from astrbot.core.message.message_event_result import MessageEventResult
from astrbot.core.pipeline.context_utils import call_handler
from astrbot.core.star.filter.command import CommandFilter
from astrbot.core.star.filter.command_group import CommandGroupFilter
from astrbot.core.star.star import star_map, star_registry
from astrbot.core.star.star_handler import EventType, star_handlers_registry
from astrbot.core.utils.plugin_scope import plugin_scope

COMMAND = "试打指南"
PLUGIN = "astrbot_plugin_xf_trial_guide"
MODULE = f"data.plugins.{PLUGIN}.main"
FULL_NAME = MODULE + "_guide"


def _claims(handler):
    return any(
        isinstance(f, (CommandFilter, CommandGroupFilter)) and COMMAND in f.get_complete_command_names()
        for f in handler.event_filters
    )


def resolve(context, settings, event, room, *, menu=False):
    """菜单只查公开的裸命令。执行另须真实唤醒结果和空的解析参数。"""
    groups = settings.get("guide_groups")
    if not isinstance(groups, list) or room not in groups or not room.endswith("@chatroom"):
        return None
    active = event.get_extra("activated_handlers")
    if not isinstance(active, list) or not event.is_at_or_wake_command or event.is_stopped():
        return None
    cfg = context.get_config(umo=event.unified_msg_origin)
    allowed = cfg.get("plugin_set", ["*"])
    disabled = cfg.get("disabled_plugins", [])
    if (not isinstance(allowed, list) or (allowed != ["*"] and PLUGIN not in allowed)
            or not isinstance(disabled, list) or PLUGIN in disabled):
        return None

    md = star_map.get(MODULE)
    if (not md or not md.activated or not md.initialized or md.reserved
            or md.name != PLUGIN or md.author != "xf-local" or md.version != "1.0.0"
            or md.module_path != MODULE or md.root_dir_name != PLUGIN
            or md.star_cls is None or type(md.star_cls) is not md.star_cls_type
            or md.star_cls_type.__module__ != MODULE or md.star_cls_type.__name__ != "TrialGuide"
            or md.star_handler_full_names != [FULL_NAME]):
        return None
    owners = [p for p in star_registry if p.name == PLUGIN]
    if len(owners) != 1 or owners[0] is not md:
        return None

    live = star_handlers_registry.get_handlers_by_event_type(
        EventType.AdapterMessageEvent, plugins_name=event.plugins_name
    )
    matches = [h for h in live if _claims(h)]
    if len(matches) != 1:
        return None
    h = matches[0]
    if (h is not star_handlers_registry.get_handler_by_full_name(FULL_NAME)
            or h.handler_module_path != MODULE or h.handler_full_name != FULL_NAME
            or h.handler_name != "guide" or len(h.event_filters) != 1):
        return None
    cmd = h.event_filters[0]
    if (type(cmd) is not CommandFilter or cmd.handler_md is not h
            or cmd.command_name != COMMAND or cmd._original_command_name != COMMAND
            or cmd.alias or cmd.parent_command_names != [""] or cmd.custom_filter_list
            or cmd.handler_params or cmd.get_complete_command_names() != [COMMAND]):
        return None
    fn = h.handler
    if (not isinstance(fn, partial) or len(fn.args) != 1 or fn.args[0] is not md.star_cls
            or fn.keywords or fn.func is not md.star_cls_type.guide
            or fn.func.__module__ != MODULE or not iscoroutinefunction(fn)
            or list(signature(fn).parameters) != ["event"]):
        return None
    if not menu:
        params = event.get_extra("handlers_parsed_params")
        hits = [candidate for candidate in active if _claims(candidate)]
        if (event.get_message_str() != COMMAND or len(hits) != 1 or hits[0] is not h
                or not isinstance(params, dict) or params.get(FULL_NAME) != {}):
            return None
    return fn


class _TextResult:
    """仅支持 return event.plain_result(...)，不传群消息、发送接口或适配器。"""

    result = None

    def plain_result(self, text):
        return MessageEventResult().message(text)

    def set_result(self, result):
        self.result = result


async def execute(fn):
    output = _TextResult()
    with plugin_scope("xf-local/" + PLUGIN):
        async with aclosing(call_handler(output, fn)) as stream:
            async for value in stream:
                if value is not None:  # 包括 ProviderRequest，一律不返回上层管道
                    return ""
    result = output.result
    if type(result) is not MessageEventResult or len(result.chain) != 1 or type(result.chain[0]) is not Plain:
        return ""
    text = result.chain[0].text
    return text if isinstance(text, str) and text.strip() and len(text) <= 500 else ""
