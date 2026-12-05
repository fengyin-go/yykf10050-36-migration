"""Durable module records; a write transaction holds its snapshot through validation.

The store keeps one JSON document per business module in SQLite.  A transaction can
span more than one module (``edit_many``); this is required by the confidence
migration, which has to update an assessment and its availability receipt in the
same commit.
"""

from contextlib import closing, contextmanager
from contextvars import ContextVar
import json
import os
from pathlib import Path
import sqlite3

from app.seed import SEED_ROWS


class Store:
    def __init__(self):
        self.path = Path(os.environ.get("WORKBENCH_DB", "runtime/workbench.sqlite3"))
        self.active = ContextVar("workbench_transaction", default=None)
        self._initialize()

    def _initialize(self) -> None:
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self.connect()) as db, db:
            db.execute(
                "CREATE TABLE IF NOT EXISTS modules (name TEXT PRIMARY KEY, records TEXT NOT NULL)"
            )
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
    def edit(self, module):
        """Edit a single module (kept for callers that only touch one module)."""
        with self.edit_many(module):
            yield

    @contextmanager
    def edit_many(self, *modules):
        """Open one immediate transaction over one or more modules.

        The loaded records are made visible through ``rows``/``find`` so hooks in a
        service can mutate another module while the transaction is still open.
        Everything is written back on success and rolled back on failure.
        """
        wanted = []
        for module in modules:
            if module not in wanted:
                wanted.append(module)
        with closing(self.connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            records = {module: self.read(db, module) for module in wanted}
            token = self.active.set((db, records))
            try:
                yield records
                for module, rows in records.items():
                    db.execute(
                        "INSERT OR REPLACE INTO modules VALUES (?,?)",
                        (module, json.dumps(rows, ensure_ascii=False)),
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
            db, records = active
            if module in records:
                return records[module]
            return self.read(db, module)
        with closing(self.connect()) as db:
            return self.read(db, module)

    def find(self, module, entry_id):
        return next((row for row in self.rows(module) if row["id"] == entry_id), None)

    def find_by(self, module, field, value):
        """Return the first row whose field equals value (exact match)."""
        return next((row for row in self.rows(module) if row.get(field) == value), None)

    # ------------------------------------------------------------------
    # Migration metadata.  Values are JSON so callers can store counters,
    # timestamps and last-error information without extra tables.
    # ------------------------------------------------------------------
    def get_meta(self, key, default=None):
        active = self.active.get()
        if active:
            db, _ = active
            row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        else:
            with closing(self.connect()) as db:
                row = db.execute("SELECT value FROM meta WHERE key=?", (key,)).fetchone()
        if not row:
            return default
        try:
            return json.loads(row[0])
        except (TypeError, ValueError):
            return row[0]

    def set_meta(self, key, value):
        encoded = json.dumps(value, ensure_ascii=False, sort_keys=True)
        active = self.active.get()
        if active:
            db, _ = active
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, encoded))
            return
        with closing(self.connect()) as db, db:
            db.execute("INSERT OR REPLACE INTO meta VALUES (?,?)", (key, encoded))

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
