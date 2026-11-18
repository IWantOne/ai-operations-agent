"""把 2026-11-18 之前创建的 SQLite 库迁到 framework 的明细/窗口结构。

用法：python deploy/sql/2026-11-18-migrate.py <sqlite 文件路径>

- 只接受一个已存在的 SQLite 文件；不会新建库。
- 旧执行引擎表直接删掉；resource_info / resource_lease 的旧列指向 execution_info，整表重建。
- detail_task / detail_run 的列按 PRAGMA table_info 判定：缺的按 framework SCHEMA 补，
  旧队列列只有存在时才删。framework 表结构取各模块的 SCHEMA，不在这里另写一份。
- 业务表（feedback_case、claim_*、fba_*、video_*、erp_video_requirement、store_binding、
  sid_link、amazon_store、store_info、所有 *_log）一个都不动；脚本可重复执行。
"""
import argparse
import sqlite3
import sys
from pathlib import Path

BACKEND = Path(__file__).resolve().parents[2] / "backend"
sys.path.insert(0, str(BACKEND))

from agent_platform.framework import queue as detail_queue           # noqa: E402
from agent_platform.framework import scheduler as pull_scheduler    # noqa: E402
from agent_platform.framework import window as window_pool           # noqa: E402

OLD_TABLES = ("work_attempt", "work_request", "retry_budget", "control_command",
              "execution_info", "work_item", "task_info")
# 旧窗口表的判定列：出现这些列说明还是旧结构，整表重建（顺序要先租约后窗口）。
REBUILT_TABLES = {"resource_lease": "execution_id", "resource_info": "blocked"}
FRAMEWORK_SCHEMA = (detail_queue.SCHEMA, window_pool.SCHEMA, pull_scheduler.SCHEMA)
# 旧队列列：framework 不再使用，存在时删掉（SQLite ≥ 3.35 支持 DROP COLUMN）。
OBSOLETE_COLUMNS = {"detail_task": ("requeue_count",), "detail_run": ()}
# 这两张表的列按 framework 定义补齐；其余新表整张建。
COLUMN_TABLES = {"detail_task": detail_queue.SCHEMA, "detail_run": detail_queue.SCHEMA}


def statements(schema):
    """按分号拆语句，丢掉纯注释块（SCHEMA 里的 -- 说明）。"""
    for chunk in schema.split(";"):
        lines = [line for line in chunk.splitlines() if not line.strip().startswith("--")]
        text = "\n".join(lines).strip()
        if text:
            yield text


def schema_columns(schema, table):
    """从 CREATE TABLE 里取出非主键列：名字 → 可用于 ADD COLUMN 的定义。"""
    text = schema[schema.index(f"CREATE TABLE IF NOT EXISTS {table} ("):]
    body = text[text.index("(") + 1:text.index(");")]
    columns = {}
    for line in body.splitlines():
        definition = line.split("--")[0].strip().rstrip(",").strip()
        if not definition or definition.startswith(("UNIQUE", "PRIMARY KEY", "FOREIGN KEY", "CHECK")):
            continue
        name, rest = definition.split(None, 1)
        if "PRIMARY KEY" in rest.upper():
            continue
        columns[name] = rest
    return columns


def table_columns(connection, table):
    if not exists(connection, table):
        return {}
    return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}


def exists(connection, table):
    return connection.execute(
        "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)).fetchone() is not None


def migrate(connection):
    changes = []
    for table in OLD_TABLES:
        if exists(connection, table):
            connection.execute(f"DROP TABLE {table}")
            changes.append(f"删除旧表 {table}")
    for table, legacy_column in REBUILT_TABLES.items():
        if legacy_column in table_columns(connection, table):
            connection.execute(f"DROP TABLE {table}")
            changes.append(f"重建旧窗口表 {table}")
    for schema in FRAMEWORK_SCHEMA:
        for statement in statements(schema):
            connection.execute(statement)
    for table, schema in COLUMN_TABLES.items():
        wanted = schema_columns(schema, table)
        actual = table_columns(connection, table)
        for name, definition in wanted.items():
            if name not in actual:
                connection.execute(f"ALTER TABLE {table} ADD COLUMN {name} {definition}")
                changes.append(f"{table} 补列 {name}")
        for name in OBSOLETE_COLUMNS[table]:
            if name in actual:
                connection.execute(f"ALTER TABLE {table} DROP COLUMN {name}")
                changes.append(f"{table} 删列 {name}")
    return changes


def main(argv=None):
    parser = argparse.ArgumentParser(description="迁移 SQLite 库到 framework 表结构")
    parser.add_argument("database", help="要迁移的 SQLite 文件路径")
    args = parser.parse_args(argv)
    path = Path(args.database).expanduser().resolve()
    if not path.is_file():
        raise SystemExit(f"数据库文件不存在：{path}")
    print(f"数据库：{path}", flush=True)
    connection = sqlite3.connect(path, isolation_level=None)
    connection.execute("PRAGMA foreign_keys=OFF")
    try:
        before = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        with connection:
            changes = migrate(connection)
        after = {row[0] for row in connection.execute(
            "SELECT name FROM sqlite_master WHERE type='table'")}
        for change in changes:
            print(" -", change, flush=True)
        if not changes:
            print(" - 无变化（已经是 framework 结构）", flush=True)
        print("framework 表：", ", ".join(sorted(after & {"detail_task", "detail_run", "resource_info",
                                                          "resource_lease", "pull_run", "platform_setting"})), flush=True)
        print("旧引擎表：", ", ".join(sorted(after & set(OLD_TABLES))) or "无", flush=True)
        print("明细列：detail_task =", ", ".join(sorted(table_columns(connection, "detail_task"))), flush=True)
        print("        detail_run  =", ", ".join(sorted(table_columns(connection, "detail_run"))), flush=True)
        print(f"完成：新增表 {sorted(after - before)}，共 {len(changes)} 处变更", flush=True)
    finally:
        connection.close()


if __name__ == "__main__":
    main()
