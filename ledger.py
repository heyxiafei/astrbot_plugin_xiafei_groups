"""仅保存不可逆目标指纹、窗口和投递状态，不落聊天或群成员信息。"""

import hashlib
import sqlite3
from contextlib import closing
from pathlib import Path

QUICK_SECONDS = 30


def key(*parts):
    return hashlib.sha256(b"\0".join(str(i).encode() for i in parts)).hexdigest()


class Ledger:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        with closing(sqlite3.connect(self.path)) as db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS sends(target TEXT, window TEXT, evidence TEXT, at INTEGER, status TEXT, PRIMARY KEY(target,window))"
            )
            db.commit()

    def reserve(self, platform, group, slot, evidence, now, cooldown, parent_slot=None):
        target = key(platform, group)
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute("BEGIN IMMEDIATE")
            db.execute("DELETE FROM sends WHERE at<?", (now - 32 * 86400,))
            # 唯一例外只排除已送达的那条首答。另一条占位（包括失败）仍阻止并发或重用。
            parent = ""
            if parent_slot is not None:
                parent = key(parent_slot)
                if not db.execute(
                    "SELECT 1 FROM sends WHERE target=? AND window=? AND status='accepted' AND at>? AND at<=?",
                    (target, parent, now - QUICK_SECONDS, now),
                ).fetchone():
                    return False
            if db.execute(
                "SELECT 1 FROM sends WHERE target=? AND (window=? OR evidence=? OR (at>? AND window<>?)) LIMIT 1",
                (target, key(slot), key(evidence), now - cooldown, parent),
            ).fetchone():
                return False
            db.execute("INSERT INTO sends VALUES(?,?,?,?,?)", (target, key(slot), key(evidence), now, "reserved"))
            return True

    def finish(self, platform, group, slot, ack):
        with closing(sqlite3.connect(self.path, timeout=5)) as db, db:
            db.execute(
                "UPDATE sends SET status=? WHERE target=? AND window=? AND status='reserved'",
                ("accepted" if ack is True else "unknown", key(platform, group), key(slot)),
            )
