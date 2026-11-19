"""删除 claims 名下已确认丢弃的 26 条旧明细（只对副本执行）。

用法：python deploy/sql/2026-11-19-drop-old-claims-details.py <sqlite 文件路径>

- 只处理 employee_key='claims' 且 id 在 1..22、45..48 的 detail_task；
- 逐条校验 status='SUCCEEDED'、所有 detail_run 的 checkpoint 都不含 _submitted；
  任何一条不满足就中止，不删任何东西；
- 同一事务先删 detail_run，再删 detail_task；业务表和其他员工明细不动；
- 可重复执行：目标明细不存在时打印“无可删除”。
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

TARGET_IDS = tuple(range(1, 23)) + (45, 46, 47, 48)
PLACEHOLDERS = ",".join("?" for _ in TARGET_IDS)


def counts(connection):
    return {
        "claims_details": connection.execute(
            "SELECT count(*) FROM detail_task WHERE employee_key='claims'").fetchone()[0],
        "other_details": connection.execute(
            "SELECT count(*) FROM detail_task WHERE employee_key<>'claims'").fetchone()[0],
        "claim_case": connection.execute("SELECT count(*) FROM claim_case").fetchone()[0],
    }


def checkpoints(connection, detail_id):
    return [row[0] for row in connection.execute(
        "SELECT checkpoint FROM detail_run WHERE detail_task_id=? ORDER BY id", (detail_id,))]


def decode(checkpoint):
    if checkpoint is None or str(checkpoint).strip() == "":
        return {}
    value = json.loads(checkpoint)
    if not isinstance(value, dict):
        raise ValueError(f"checkpoint 不是对象：{str(checkpoint)[:200]}")
    return value


def validate(connection, rows):
    found = {row[0] for row in rows}
    missing = sorted(set(TARGET_IDS) - found)
    if missing:
        raise ValueError(f"目标明细不完整，缺少 id：{missing}")
    for detail_id, status in rows:
        if status != "SUCCEEDED":
            raise ValueError(f"detail_task {detail_id} 的 status 是 {status!r}，不是 SUCCEEDED")
        for checkpoint in checkpoints(connection, detail_id):
            try:
                value = decode(checkpoint)
            except (TypeError, ValueError) as exc:
                raise ValueError(f"detail_task {detail_id} 的 checkpoint 无法解析：{exc}") from exc
            if "_submitted" in value:
                raise ValueError(f"detail_task {detail_id} 的 checkpoint 含 _submitted，不能删除")


def main(argv=None):
    parser = argparse.ArgumentParser(description="删除 claims 已确认丢弃的旧明细")
    parser.add_argument("db", help="SQLite 文件路径（只对副本执行）")
    args = parser.parse_args(argv)
    path = Path(args.db).resolve()
    if not path.is_file():
        raise SystemExit(f"数据库不存在：{path}")
    connection = sqlite3.connect(path)
    connection.isolation_level = None
    try:
        before = counts(connection)
        rows = connection.execute(
            f"SELECT id, status FROM detail_task WHERE employee_key='claims' "
            f"AND id IN ({PLACEHOLDERS}) ORDER BY id", TARGET_IDS).fetchall()
        if not rows:
            print(json.dumps({"db": str(path), "before": before, "deleted": {
                "detail_run": 0, "detail_task": 0}, "after": before,
                "message": "无可删除：claims 名下没有目标旧明细"},
                ensure_ascii=False, indent=2))
            return 0
        try:
            validate(connection, rows)
        except (TypeError, ValueError) as exc:
            print(json.dumps({"db": str(path), "before": before, "deleted": None,
                              "after": before, "message": f"中止：{exc}"},
                             ensure_ascii=False, indent=2), file=sys.stderr)
            return 1
        ids = [row[0] for row in rows]
        marks = ",".join("?" for _ in ids)
        connection.execute("BEGIN IMMEDIATE")
        try:
            deleted_runs = connection.execute(
                f"DELETE FROM detail_run WHERE detail_task_id IN ({marks})", ids).rowcount
            deleted_tasks = connection.execute(
                f"DELETE FROM detail_task WHERE employee_key='claims' AND id IN ({marks})",
                ids).rowcount
            connection.execute("COMMIT")
        except BaseException:
            connection.execute("ROLLBACK")
            raise
        after = counts(connection)
        print(json.dumps({"db": str(path), "before": before, "deleted": {
            "detail_run": deleted_runs, "detail_task": deleted_tasks}, "after": after},
            ensure_ascii=False, indent=2))
        return 0
    finally:
        connection.close()


if __name__ == "__main__":
    raise SystemExit(main())
