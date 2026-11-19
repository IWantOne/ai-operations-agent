"""只读列出某员工名下的旧明细：payload 字段名与最近批次 checkpoint 字段名。

用法：python backend/tools/list_old_details.py <employee_key>
不修改、不删除任何行；正式库只以 mode=ro 打开。
"""
import argparse
import json
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.settings.platform import DEFAULTS, database_target  # noqa: E402


def _fields(text):
    try:
        value = json.loads(text or "{}")
    except ValueError:
        return ["<无法解析>"]
    return sorted(value) if isinstance(value, dict) else [f"<{type(value).__name__}>"]


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("employee_key")
    args = parser.parse_args()
    target = Path(database_target(DEFAULTS["database"]))
    if not target.is_file():
        raise SystemExit(f"数据库不存在：{target}")
    con = sqlite3.connect(f"{target.as_uri()}?mode=ro", uri=True)
    con.row_factory = sqlite3.Row
    try:
        rows = con.execute(
            "SELECT id,business_key,status,payload FROM detail_task "
            "WHERE employee_key=? ORDER BY id", (args.employee_key,)).fetchall()
        output = []
        for row in rows:
            latest = con.execute(
                "SELECT checkpoint FROM detail_run WHERE detail_task_id=? "
                "ORDER BY id DESC LIMIT 1", (row["id"],)).fetchone()
            output.append({
                "id": row["id"],
                "business_key": row["business_key"],
                "status": row["status"],
                "payload_fields": _fields(row["payload"]),
                "checkpoint_fields": _fields(latest["checkpoint"]) if latest else [],
            })
    finally:
        con.close()
    print(json.dumps(output, ensure_ascii=False, indent=2))
    print(f"共 {len(output)} 条")


if __name__ == "__main__":
    main()
