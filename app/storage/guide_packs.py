"""个人道具包的持久化，复用现有键值表，避免改变旧库结构。"""

from __future__ import annotations

import json

from .db import Database


class GuidePackRepository:
    def __init__(self, db: Database) -> None:
        self.db = db

    def save(self, pack: dict) -> None:
        self.db.execute(
            "INSERT INTO ui_state(key,value) VALUES(?,?) "
            "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
            ("guide.pack." + pack["id"], json.dumps(pack, ensure_ascii=False)),
        )

    def list_all(self) -> list[dict]:
        rows = self.db.query("SELECT value FROM ui_state WHERE key LIKE 'guide.pack.%' ORDER BY key")
        return [json.loads(row["value"]) for row in rows]
