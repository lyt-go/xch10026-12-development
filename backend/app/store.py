"""Durable module records; a write transaction holds its snapshot through validation.

同一事务里可以同时改动多个模块（例如确认归档后联动代领与封签记录）：
事务对象缓存已读取的模块数据，退出时统一写回，避免在 SQLite 写锁上再开
第二个写连接。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class _Transaction:
    __slots__ = ("db", "records", "dirty")

    def __init__(self, db):
        self.db = db
        self.records: dict[str, list] = {}
        self.dirty: set[str] = set()

    def load(self, module):
        if module not in self.records:
            self.records[module] = Store.read(self.db, module)
        return self.records[module]


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            db.executemany(
                "INSERT OR IGNORE INTO modules VALUES (?,?)",
                [
                    (name, json.dumps(rows, ensure_ascii=False))
                    for name, rows in SEED_ROWS.items()
                ],
            )

    def connect(self):
        return sqlite3.connect(self.path, timeout=10)

    @contextmanager
    def edit(self, module):
        existing = self.active.get()
        if existing is not None:
            # 已经在事务里：复用同一个连接，退出时由最外层统一提交。
            existing.load(module)
            try:
                yield
            finally:
                existing.dirty.add(module)
            return

        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            tx = _Transaction(db)
            token = self.active.set(tx)
            try:
                tx.load(module)
                yield
                tx.dirty.add(module)
                for name in sorted(tx.dirty):
                    db.execute(
                        "UPDATE modules SET records=? WHERE name=?",
                        (json.dumps(tx.records[name], ensure_ascii=False), name),
                    )
            finally:
                self.active.reset(token)

    @staticmethod
    def read(db, module):
        row = db.execute(
            "SELECT records FROM modules WHERE name=?", (module,)
        ).fetchone()
        return json.loads(row[0]) if row else []

    def module_names(self):
        return sorted(SEED_ROWS)

    def rows(self, module):
        active = self.active.get()
        if active:
            return active.load(module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def overview(self):
        with closing(self.connect()) as db:
            modules = []
            for key, encoded in db.execute(
                "SELECT name, records FROM modules ORDER BY name"
            ):
                rows = json.loads(encoded)
                modules.append(
                    dict(
                        name=key,
                        created=len(rows),
                        pending=sum(bool(r.get("pending")) for r in rows),
                        abnormal=sum(bool(r.get("abnormal")) for r in rows),
                    )
                )
        cards = [{"label": "业务模块", "value": len(modules)}]
        for field, label in [
            ("created", "记录总数"),
            ("pending", "待处理"),
            ("abnormal", "异常量"),
        ]:
            cards.append({"label": label, "value": sum(row[field] for row in modules)})
        return {"cards": cards, "modules": modules}


store = Store()
