"""Persistence; SQLite locally and optional PostgreSQL via psycopg.

All public SQL uses ``?`` value placeholders. Transactions are synchronous and
must never span an await. Business JSON values remain TEXT at this boundary.
"""
from __future__ import annotations

from contextlib import contextmanager
import json
from pathlib import Path
import re
from . import postgresql, sqlite
import threading
import time
from typing import Any, Iterator, Sequence

from ..framework import queue as detail_queue
from ..framework import scheduler as pull_scheduler
from ..framework import window as window_pool

LOG_TABLES = frozenset({"system_log", "execution_log", "runtime_log", "tool_call_log", "resource_log"})
TABLES = LOG_TABLES | {"store_info", "feedback_case", "feedback_case_run", "erp_video_requirement",
                       "claim_case", "claim_attachment", "claim_event", "claim_case_run",
                       "fba_cost_candidate", "fba_cost_observation", "fba_cost_batch",
                       "fba_cost_attempt", "fba_cost_audit_day", "store_binding", "sid_link", "amazon_store",
                       "video_asset", "video_storyboard", "resource_info", "resource_lease",
                       "detail_task", "detail_run", "pull_run"}

# framework 的表结构只在各模块的 SCHEMA 里定义；SQLite 启动时在这里执行。
# PostgreSQL 的同类 DDL 在 database/postgresql/schema.sql（SQLite 方言不能直接执行）。
FRAMEWORK_SCHEMA = (detail_queue.SCHEMA, window_pool.SCHEMA, pull_scheduler.SCHEMA)


class Store:
    def __init__(self, path_or_dsn: str | Path = ":memory:") -> None:
        source = str(path_or_dsn)
        self.postgres = source.startswith(("postgresql://", "postgres://"))
        self.adapter = postgresql.PostgresAdapter() if self.postgres else sqlite.SQLiteAdapter()
        self._lock = threading.RLock()
        self._depth = 0
        schema_path = Path(__file__).resolve().parents[3] / "database" / self.adapter.NAME / "schema.sql"
        schema = schema_path.read_text(encoding="utf-8")
        self.connection = self.adapter.connect(source)
        try:
            self.adapter.initialize(self.connection, schema)
            self._initialize_framework()
            self._migrate()
        except BaseException:
            self.connection.close()
            raise

    def _initialize_framework(self) -> None:
        """framework 表由各模块 SCHEMA 建；PostgreSQL 的同名 DDL 在 schema.sql 里。"""
        if self.adapter.NAME != "sqlite":
            return
        for schema in FRAMEWORK_SCHEMA:
            self.adapter.initialize(self.connection, schema)

    def _migrate(self) -> None:
        """为已存在的库补列；新建库由 schema.sql 直接建全。"""
        if self.adapter.NAME != "sqlite":
            return
        self._add_column("store_info", "oauth", "TEXT NOT NULL DEFAULT ''")
        self._add_column("feedback_case", "execution_id", "INTEGER")
        self._add_column("feedback_case", "step", "TEXT NOT NULL DEFAULT 'APPLY'")
        self._add_column("feedback_case", "attempts", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("feedback_case", "next_at", "REAL")
        self.connection.execute(
            "UPDATE feedback_case SET step='DONE' WHERE step='APPLY' "
            "AND status IN ('MANUAL','SUBMITTED','REMOVED','REJECTED')")
        self.connection.commit()
        self._add_column("erp_video_requirement", "attempts", "INTEGER NOT NULL DEFAULT 0")
        self._add_column("erp_video_requirement", "next_at", "REAL")
        self._add_column("fba_cost_attempt", "sid", "TEXT NOT NULL DEFAULT ''")
        self._add_column("fba_cost_attempt", "msku", "TEXT NOT NULL DEFAULT ''")
        self._add_column("claim_case", "shipment_db_id", "TEXT NOT NULL DEFAULT ''")
        self._add_column("claim_case", "erp_followup_id", "TEXT NOT NULL DEFAULT ''")
        self._add_column("claim_case", "erp_status", "TEXT NOT NULL DEFAULT ''")
        self._migrate_claims()

    def _migrate_claims(self) -> None:
        """把旧索赔台账的 state 与批次 status 迁到「七态 + 处理阶段」，保留已有业务数据。

        旧字段只在升级已有库时出现；新建库由 schema.sql 直接建全，不做兼容分支。
        """
        columns = {row[1] for row in self.connection.execute("PRAGMA table_info(claim_case)")}
        self._add_column("claim_case", "status", "TEXT NOT NULL DEFAULT 'NOT_SUBMITTED'")
        self._add_column("claim_case", "step", "TEXT NOT NULL DEFAULT 'INBOX'")
        self._add_column("claim_case", "erp_written_at", "REAL")
        self.connection.executescript(
            "CREATE INDEX IF NOT EXISTS claim_case_status ON claim_case(status, updated_at);"
            "CREATE INDEX IF NOT EXISTS claim_case_step ON claim_case(step, updated_at);")
        self.connection.commit()
        if "state" in columns:
            self.connection.execute(
                "UPDATE claim_case SET "
                "step=CASE "
                " WHEN state='INBOX' THEN 'INBOX'"
                " WHEN state='VERIFIED' THEN 'VERIFIED'"
                " WHEN state='BLOCKED' THEN 'BLOCKED'"
                " WHEN state='SUBMISSION_UNKNOWN' THEN 'SUBMISSION_UNKNOWN'"
                " WHEN state='SUBMITTED_VERIFIED' THEN 'SUBMITTED'"
                " WHEN state='ACKNOWLEDGED' AND (erp_status='NO_ACTION_REQUIRED' "
                "   OR (case_id='' AND reason IN ('亚马逊标记该货件不符合调查资格','亚马逊没有返回差异')))"
                "   THEN 'CLOSED'"
                " WHEN state='ACKNOWLEDGED' THEN 'SUBMITTED'"
                " ELSE 'BLOCKED' END, "
                "status=CASE "
                " WHEN erp_status='NO_ACTION_REQUIRED' OR (state='ACKNOWLEDGED' AND case_id='' "
                "   AND reason IN ('亚马逊标记该货件不符合调查资格','亚马逊没有返回差异')) "
                "   THEN 'NO_ACTION_REQUIRED'"
                " WHEN case_id<>'' THEN 'SUBMITTED_PENDING'"
                " ELSE 'NOT_SUBMITTED' END, "
                "erp_written_at=CASE WHEN state='ACKNOWLEDGED' AND case_id<>'' "
                "   THEN updated_at ELSE erp_written_at END "
                "WHERE step='INBOX' AND status='NOT_SUBMITTED' AND state<>'INBOX'")
            self.connection.commit()
        runs = {row[1] for row in self.connection.execute("PRAGMA table_info(claim_case_run)")}
        if "status" in runs:
            self._rebuild_claim_runs()

    def _rebuild_claim_runs(self) -> None:
        """旧批次表的 status 列没有默认值；重建表并把业务值迁成 step。"""
        self.connection.executescript(
            "DROP INDEX IF EXISTS claim_case_run_claim;"
            "ALTER TABLE claim_case_run RENAME TO claim_case_run_legacy;"
            "CREATE TABLE claim_case_run ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " claim_id INTEGER NOT NULL REFERENCES claim_case(id),"
            " execution_id INTEGER,"
            " step TEXT NOT NULL,"
            " reason TEXT NOT NULL DEFAULT '',"
            " at REAL NOT NULL);"
            "INSERT INTO claim_case_run (id,claim_id,execution_id,step,reason,at) "
            " SELECT id,claim_id,execution_id,"
            " CASE status WHEN 'SUBMITTED_VERIFIED' THEN 'SUBMITTED'"
            " WHEN 'ACKNOWLEDGED' THEN 'SUBMITTED' ELSE status END,"
            " reason,at FROM claim_case_run_legacy;"
            "DROP TABLE claim_case_run_legacy;"
            "CREATE INDEX IF NOT EXISTS claim_case_run_claim ON claim_case_run(claim_id, at);")
        self.connection.commit()

    def _add_column(self, table: str, column: str, definition: str) -> None:
        columns = {row[1] for row in self.connection.execute(f"PRAGMA table_info({table})")}
        if columns and column not in columns:
            self.connection.execute(f"ALTER TABLE {table} ADD COLUMN {column} {definition}")
            self.connection.commit()

    def _sql(self, sql: str) -> str:
        return self.adapter.placeholders(sql)

    def execute(self, sql: str, params: Sequence[Any] = ()) -> int:
        with self._lock:
            cursor = self.connection.execute(self._sql(sql), tuple(params))
            try:
                return cursor.rowcount
            finally:
                cursor.close()

    def one(self, sql: str, params: Sequence[Any] = ()) -> dict[str, Any] | None:
        with self._lock:
            cursor = self.connection.execute(self._sql(sql), tuple(params))
            try:
                row = cursor.fetchone()
                return dict(row) if row is not None else None
            finally:
                cursor.close()

    def all(self, sql: str, params: Sequence[Any] = ()) -> list[dict[str, Any]]:
        with self._lock:
            cursor = self.connection.execute(self._sql(sql), tuple(params))
            try:
                return [dict(row) for row in cursor.fetchall()]
            finally:
                cursor.close()

    @staticmethod
    def _validate(table: str, fields: dict[str, Any]) -> None:
        if table not in TABLES or any(not re.fullmatch(r"[a-z_][a-z0-9_]*", field) for field in fields):
            raise ValueError("Invalid table or field name")

    def insert(self, table: str, data: dict[str, Any]) -> int:
        self._validate(table, data)
        if not data:
            row = self.one(f"INSERT INTO {table} DEFAULT VALUES RETURNING id")
        else:
            row = self.one(f"INSERT INTO {table} ({','.join(data)}) VALUES ({','.join('?' for _ in data)}) RETURNING id", tuple(data.values()))
        assert row is not None
        return int(row["id"])

    def update(self, table: str, id: int, **fields: Any) -> int:
        self._validate(table, fields)
        if not fields:
            return 0
        return self.execute(f"UPDATE {table} SET {','.join(key + '=?' for key in fields)} WHERE id=?", (*fields.values(), id))

    @contextmanager
    def transaction(self) -> Iterator["Store"]:
        with self._lock:
            depth = self._depth
            savepoint = f"nested_{depth}"
            self.execute(f"SAVEPOINT {savepoint}" if depth else self.adapter.begin())
            self._depth += 1
            try:
                yield self
            except BaseException:
                self.execute(f"ROLLBACK TO SAVEPOINT {savepoint}" if depth else "ROLLBACK")
                if depth:
                    self.execute(f"RELEASE SAVEPOINT {savepoint}")
                raise
            else:
                self.execute(f"RELEASE SAVEPOINT {savepoint}" if depth else "COMMIT")
            finally:
                self._depth -= 1

    def log(self, table: str, action: str, content: Any, task_id: int | None = None,
            execution_id: int | None = None, borrow_id: int | None = None,
            level: str = "INFO", call_id: str | None = None) -> int:
        if table not in LOG_TABLES:
            raise ValueError("Logs must use a domain log table")
        return self.insert(table, {"task_id": task_id, "execution_id": execution_id,
            "borrow_id": borrow_id, "call_id": call_id, "level": level, "action": action,
            "content": content if isinstance(content, str) else json.dumps(content, ensure_ascii=False),
            "occurred_at": time.time()})

    def close(self) -> None:
        with self._lock:
            self.connection.close()

    def __enter__(self) -> "Store":
        return self

    def __exit__(self, *args: Any) -> None:
        self.close()
