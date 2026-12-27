"""宿主专用，只读管理员另行确认的打印经验。本机管理台不导入本模块。

仅当宿主进程设置 XIAFEI_CONFIRMED_EXPERIENCE=1 时，检查插件数据目录的
confirmed-experience.json（当前用户所有，权限 0600）。文件格式见 record 和
tests/test_experience_admin.py 的合成示例。只用同群同人同一已审 FAQ 的版本。
"""
from __future__ import annotations

import json
import os
import re
import stat

from . import library
from .ledger import key

ALLOW = "XIAFEI_CONFIRMED_EXPERIENCE"
FILE = "confirmed-experience.json"
LIMIT = 65536
MAX_AGE = 30 * 86400
_FIELDS = {"member", "faq", "revision", "level", "approved", "recalled", "confirmed_at", "expires_at"}
_HASH = re.compile("[a-f0-9]{64}")


def enabled():
    return os.environ.get(ALLOW) == "1"


def member(scope):
    # scope_of 已先对完整发送人 ID 取指纹。再次限定用途与平台、账号、原生群。
    return key("printing-v1", *scope)


def record(scope, row, level, confirmed_at, expires_at):
    """仅供构造离线合成示例，不写入文件。scope 使用 main.scope_of 的返回值。"""
    return dict(member=member(scope), faq=row["id"], revision=row["variants"]["version"],
                level=level, approved=True, recalled=False, confirmed_at=confirmed_at, expires_at=expires_at)


def _valid(entry):
    if not isinstance(entry, dict) or entry.keys() != _FIELDS:
        return False
    start, end = entry["confirmed_at"], entry["expires_at"]
    return (all(isinstance(entry[k], str) and _HASH.fullmatch(entry[k]) for k in ("member", "revision"))
            and isinstance(entry["faq"], str) and re.fullmatch(r"[a-zA-Z0-9_-]{1,64}", entry["faq"])
            and entry["level"] in ("beginner", "advanced")
            and type(entry["approved"]) is bool and type(entry["recalled"]) is bool
            and type(start) is int and type(end) is int and 0 < start < end <= 4102444800
            and end - start <= MAX_AGE)


def _read(directory):
    if directory.resolve(strict=True) != directory:
        return None
    parent = os.open(directory, os.O_DIRECTORY | os.O_NOFOLLOW)
    try:
        fd = os.open(FILE, os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK, dir_fd=parent)
    finally:
        os.close(parent)
    with os.fdopen(fd, "rb") as stream:
        info = os.fstat(fd)
        if (not stat.S_ISREG(info.st_mode) or info.st_nlink != 1 or info.st_size > LIMIT
                or info.st_uid != os.geteuid() or info.st_mode & 0o077):
            return None
        data = stream.read(LIMIT + 1)
        if len(data) != info.st_size:
            return None
    return json.loads(data.decode("utf8"), object_pairs_hook=library._object)


def lookup(directory, scope, row, now):
    """调用方已核验点名、正文和群绑定。每次重读，任何结构错误或重复键均弃用整份文件。"""
    if not enabled() or not scope:
        return None
    try:
        data = _read(directory)
    except (OSError, ValueError, RuntimeError):
        return None
    if not (isinstance(data, dict) and data.keys() == {"version", "records"}
            and type(data["version"]) is int and data["version"] == 1
            and isinstance(data["records"], list) and len(data["records"]) <= 128):
        return None
    target = member(scope), row["id"]
    seen = set()
    match = None
    for entry in data["records"]:
        if not _valid(entry):
            return None
        identity = entry["member"], entry["faq"]
        if identity in seen:
            return None
        seen.add(identity)
        if (identity == target and entry["revision"] == row["variants"]["version"]
                and entry["approved"] and not entry["recalled"]
                and entry["confirmed_at"] <= now < entry["expires_at"]):
            match = entry["level"], entry["expires_at"]
    return match
