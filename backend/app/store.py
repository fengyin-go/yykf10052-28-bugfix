"""Durable module records; a write transaction holds its snapshot through validation.

模块记录以 JSON 大对象存放在 modules 表中；一次业务动作可能同时改写多个模块
（例如签名受理完成时要改 request、limit、settlement、audit），因此事务按
“模块集合”打开，事务内通过 ``store.rows(name)`` 拿到的都是同一份活的列表，
提交时把所有已加载模块的快照一次性写回，避免跨模块改写丢失。
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class _TxState:
    """当前事务的连接与各模块的活记录列表。"""

    __slots__ = ("db", "records")

    def __init__(self, db: sqlite3.Connection, records: dict[str, list[dict]]):
        self.db = db
        self.records = records


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.path.parent.mkdir(parents=True, exist_ok=True)
        self.active = ContextVar("workbench_transaction", default=None)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
            # meta 保存跨模块共享的单调事件序号等小数据，独立于 modules 快照。
            db.execute(
                "CREATE TABLE IF NOT EXISTS meta (key TEXT PRIMARY KEY, value TEXT NOT NULL)"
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
    def transaction(self, *modules: str):
        """打开一个立即写事务，加载给定模块的记录并在提交时全部写回。"""
        names = tuple(dict.fromkeys(modules))
        with closing(self.connect()) as db:
            db.execute("BEGIN IMMEDIATE")
            records = {name: self.read(db, name) for name in names}
            token = self.active.set(_TxState(db, records))
            try:
                yield records
                for name, rows in records.items():
                    # UPSERT：settlement 等运行期新增模块在 modules 表中可能还没有行。
                    db.execute(
                        "INSERT INTO modules(name, records) VALUES (?, ?) "
                        "ON CONFLICT(name) DO UPDATE SET records=excluded.records",
                        (name, json.dumps(rows, ensure_ascii=False)),
                    )
                db.commit()
            except Exception:
                db.rollback()
                raise
            finally:
                self.active.reset(token)

    @contextmanager
    def edit(self, module):
        """单模块事务，保留原有调用方式。"""
        with self.transaction(module):
            yield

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
        if active is not None:
            if module in active.records:
                return active.records[module]
            # 事务内未声明的模块：在同一连接上读已提交/本事务可见的数据，
            # 但对返回列表的修改不会随本事务写回（业务方应把它加入 transaction）。
            return self.read(active.db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def next_seq(self, key: str = "event") -> int:
        """返回指定计数器的下一个单调序号；事务内复用当前连接，保证与业务写入同提交。"""
        meta_key = f"seq:{key}"
        active = self.active.get()
        if active is not None:
            db = active.db
            db.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES (?, '0')", (meta_key,)
            )
            current = int(
                db.execute("SELECT value FROM meta WHERE key=?", (meta_key,)).fetchone()[0]
            )
            nxt = current + 1
            db.execute("UPDATE meta SET value=? WHERE key=?", (str(nxt), meta_key))
            return nxt
        with closing(self.connect()) as db, db:
            db.execute(
                "INSERT OR IGNORE INTO meta(key, value) VALUES (?, '0')", (meta_key,)
            )
            current = int(
                db.execute("SELECT value FROM meta WHERE key=?", (meta_key,)).fetchone()[0]
            )
            nxt = current + 1
            db.execute("UPDATE meta SET value=? WHERE key=?", (str(nxt), meta_key))
            return nxt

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
