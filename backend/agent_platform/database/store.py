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

LOG_TABLES = frozenset({"system_log", "execution_log", "runtime_log", "tool_call_log", "resource_log"})
TABLES = LOG_TABLES | {"task_info", "work_request", "work_attempt", "retry_budget", "control_command", "execution_info", "resource_info", "resource_lease", "feedback_case", "feedback_case_run", "erp_video_requirement", "claim_case", "claim_attachment", "claim_event", "claim_case_run", "fba_cost_candidate", "fba_cost_observation", "fba_cost_batch", "fba_cost_attempt", "store_binding", "sid_link", "amazon_store", "video_asset", "video_storyboard", "store_info", "detail_task", "detail_run"}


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
            self._migrate()
        except BaseException:
            self.connection.close()
            raise

    def _migrate(self) -> None:
        """为已存在的库补列；新建库由 schema.sql 直接建全。"""
        if self.adapter.NAME != "sqlite":
            return
        self._migrate_stage_model()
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

    def _migrate_stage_model(self) -> None:
        """旧库一次性迁到「明细任务 + 批次」模型；可重复执行，完成后不留旧结构。

        1. 重建 execution_info，让 task_id 可空（明细执行不属于任何任务）；
        2. 删除 handler LIKE '%.process' 的任务行及其请求、尝试、执行、租约和日志引用；
        3. 删除 work_item 表。
        """
        self.connection.execute("PRAGMA foreign_keys=OFF")
        changed = False
        try:
            self.connection.execute("BEGIN IMMEDIATE")
            try:
                changed |= self._rebuild_executions()
                changed |= self._drop_process_tasks()
                exists = self.connection.execute(
                    "SELECT count(1) FROM sqlite_master WHERE type='table' AND name='work_item'").fetchone()[0]
                if exists:
                    self.connection.execute("DROP TABLE work_item")
                    changed = True
                self.connection.execute("COMMIT")
            except BaseException:
                self.connection.execute("ROLLBACK")
                raise
            if changed:
                broken = self.connection.execute("PRAGMA foreign_key_check").fetchall()
                if broken:
                    raise ValueError(f"旧库迁移后外键校验失败：{broken[:5]}")
        finally:
            self.connection.execute("PRAGMA foreign_keys=ON")

    def _rebuild_executions(self) -> bool:
        columns = {row[1]: row for row in self.connection.execute("PRAGMA table_info(execution_info)")}
        if not columns or not columns.get("task_id") or not columns["task_id"][3]:
            return False
        names = ("id,task_id,request_id,status,wait_reason,waiting_since,run_input,runtime_data,"
                 "result_data,resume_data,skill_content,timer_started_at,timer_stopped_at,started_at,"
                 "finished_at,pause_reason,stop_requested_at,stop_confirmed_at,error_message,"
                 "timeout_seconds,resume_enabled")
        self.connection.execute("DROP TABLE IF EXISTS execution_info_new")
        self.connection.execute(
            "CREATE TABLE execution_info_new ("
            " id INTEGER PRIMARY KEY AUTOINCREMENT,"
            " task_id INTEGER REFERENCES task_info(id),"
            " request_id INTEGER NOT NULL REFERENCES work_request(id),"
            " status TEXT NOT NULL DEFAULT 'STARTING',"
            " wait_reason TEXT, waiting_since REAL,"
            " run_input TEXT NOT NULL DEFAULT '{}',"
            " runtime_data TEXT NOT NULL DEFAULT '{}',"
            " result_data TEXT, resume_data TEXT, skill_content TEXT,"
            " timer_started_at REAL, timer_stopped_at REAL, started_at REAL, finished_at REAL,"
            " pause_reason TEXT, stop_requested_at REAL, stop_confirmed_at REAL,"
            " error_message TEXT, timeout_seconds REAL NOT NULL DEFAULT 3600,"
            " resume_enabled INTEGER NOT NULL DEFAULT 0)")
        self.connection.execute(
            f"INSERT INTO execution_info_new ({names}) SELECT {names} FROM execution_info")
        self.connection.execute("DROP TABLE execution_info")
        self.connection.execute("ALTER TABLE execution_info_new RENAME TO execution_info")
        self.connection.execute(
            "CREATE INDEX IF NOT EXISTS execution_task ON execution_info(task_id, status)")
        return True

    def _drop_process_tasks(self) -> bool:
        tasks = [row[0] for row in self.connection.execute(
            "SELECT id FROM task_info WHERE handler LIKE '%.process'")]
        if not tasks:
            return False
        marks = ",".join("?" * len(tasks))
        requests = {row[0] for row in self.connection.execute(
            f"SELECT id FROM work_request WHERE task_id IN ({marks})", tasks)}
        executions = {row[0] for row in self.connection.execute(
            f"SELECT id FROM execution_info WHERE task_id IN ({marks}) OR request_id IN "
            f"(SELECT id FROM work_request WHERE task_id IN ({marks}))", (*tasks, *tasks))}
        # 明细条目是 process 执行的子请求：按执行体与父尝试继续收拢。
        attempts = {row[0] for row in self.connection.execute(
            f"SELECT id FROM work_attempt WHERE request_id IN (SELECT id FROM work_request WHERE task_id IN ({marks})) "
            f"OR execution_id IN ({','.join('?' * len(executions)) or 'NULL'})",
            (*tasks, *executions))}
        if attempts:
            request_marks = ",".join("?" * len(attempts))
            requests |= {row[0] for row in self.connection.execute(
                f"SELECT id FROM work_request WHERE parent_attempt_id IN ({request_marks})", tuple(attempts))}
        if requests:
            request_marks = ",".join("?" * len(requests))
            executions |= {row[0] for row in self.connection.execute(
                f"SELECT execution_id FROM work_request WHERE id IN ({request_marks}) "
                f"AND execution_id IS NOT NULL", tuple(requests))}
            executions |= {row[0] for row in self.connection.execute(
                f"SELECT id FROM execution_info WHERE request_id IN ({request_marks})", tuple(requests))}
        if executions:
            execution_marks = ",".join("?" * len(executions))
            requests |= {row[0] for row in self.connection.execute(
                f"SELECT id FROM work_request WHERE execution_id IN ({execution_marks})", tuple(executions))}
        execution_ids = tuple(executions)
        execution_marks = ",".join("?" * len(execution_ids)) or "NULL"
        attempt_marks = ",".join("?" * len(attempts)) or "NULL"
        request_marks = ",".join("?" * len(requests)) or "NULL"
        self.connection.execute(
            f"DELETE FROM resource_lease WHERE execution_id IN ({execution_marks}) "
            f"OR execution_id IN (SELECT execution_id FROM work_request WHERE id IN ({request_marks}) "
            f"AND execution_id IS NOT NULL)", (*execution_ids, *requests))
        for table in ("execution_log", "resource_log", "runtime_log", "tool_call_log", "system_log"):
            self.connection.execute(
                f"DELETE FROM {table} WHERE task_id IN ({marks}) OR execution_id IN ({execution_marks})",
                (*tasks, *execution_ids))
        self.connection.execute(
            f"DELETE FROM work_attempt WHERE id IN ({attempt_marks}) "
            f"OR request_id IN ({request_marks}) OR execution_id IN ({execution_marks})",
            (*attempts, *requests, *execution_ids))
        self.connection.execute(
            f"DELETE FROM execution_info WHERE id IN ({execution_marks}) OR request_id IN ({request_marks})",
            (*execution_ids, *requests))
        self.connection.execute(f"DELETE FROM work_request WHERE id IN ({request_marks})", tuple(requests))
        self.connection.execute(f"DELETE FROM task_info WHERE id IN ({marks})", tasks)
        self.connection.execute(
            "DELETE FROM retry_budget WHERE id NOT IN (SELECT budget_id FROM work_request)")
        return True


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
