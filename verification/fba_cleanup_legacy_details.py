"""一次性清理 FBA 旧格式明细：business_key 带核价日期的那批孤儿行。

旧格式 ``audit:{账号}:{站点}:{YYYY-MM-DD}``（以及更早的 ``audit:{账号}:{YYYY-MM-DD}``）
是“每天一行”的产物；改成稳定键 ``audit:{账号}:{站点}`` 后，新 pull 不会再命中它们，
属于孤儿数据。清理范围是 ``employee_key='fba'`` 且 business_key 以日期结尾的全部明细
（FAILED / NEEDS_REVIEW / SUCCEEDED / QUEUED / RUNNING 都算），并同时删掉对应的
detail_run 批次行。

默认只统计（dry-run）；确认清单后加 ``--apply`` 才真正删除。不需要停服：删除在同一事务里完成，
事务内先把这批里仍是 RUNNING 的明细转 INTERRUPTED，再删批次、删明细；正在跑的批次会随旧行一起清掉。

用法（仓库根目录）：
    python verification/fba_cleanup_legacy_details.py            # 只统计
    python verification/fba_cleanup_legacy_details.py --apply    # 真正删除
    python verification/fba_cleanup_legacy_details.py --db <sqlite 路径>
"""
import argparse
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.settings.platform import database_target, read_settings  # noqa: E402

# 旧 business_key 的结尾：日期 2026-12-02。GLOB 的 ? 是单字符、* 可跨冒号，
# 因此同时覆盖 audit:{账号}:{站点}:{日期} 和更早的 audit:{账号}:{日期}。
LEGACY = "audit:*:????-??-??"
SELECT_LEGACY = "employee_key='fba' AND business_key GLOB ?"


def _connect(path, readonly):
    if readonly:
        con = sqlite3.connect(f"file:{Path(path).as_posix()}?mode=ro", uri=True)
    else:
        con = sqlite3.connect(str(path))
    con.row_factory = sqlite3.Row
    con.execute("PRAGMA busy_timeout=10000")   # 不停服执行：和主循环的写入排队，不打断它
    return con


def summary(con):
    """返回 (按状态计数, 明细行数, 批次行数, 样例)。"""
    statuses = {row["status"]: int(row["n"]) for row in con.execute(
        f"SELECT status, count(*) AS n FROM detail_task WHERE {SELECT_LEGACY} "
        "GROUP BY status ORDER BY n DESC", (LEGACY,))}
    details = sum(statuses.values())
    runs = int(con.execute(
        "SELECT count(*) AS n FROM detail_run WHERE detail_task_id IN "
        f"(SELECT id FROM detail_task WHERE {SELECT_LEGACY})", (LEGACY,)).fetchone()["n"])
    samples = [row["business_key"] for row in con.execute(
        f"SELECT business_key FROM detail_task WHERE {SELECT_LEGACY} ORDER BY id LIMIT 3",
        (LEGACY,))]
    return statuses, details, runs, samples


def cleanup(con, now):
    """同一事务里处理在跑的旧明细并删除；返回 (转中断数, 删批次, 删明细)。

    删除前先把这批里仍是 RUNNING 的明细转 INTERRUPTED：即使正好被领走，
    事务里也先落中断状态，再整行删除，不留半路状态。
    """
    with con:
        interrupted = con.execute(
            "UPDATE detail_task SET status='INTERRUPTED', shop_id='', updated_at=? "
            f"WHERE {SELECT_LEGACY} AND status='RUNNING'", (now, LEGACY)).rowcount
        runs = con.execute(
            "DELETE FROM detail_run WHERE detail_task_id IN "
            f"(SELECT id FROM detail_task WHERE {SELECT_LEGACY})", (LEGACY,)).rowcount
        details = con.execute(
            f"DELETE FROM detail_task WHERE {SELECT_LEGACY}", (LEGACY,)).rowcount
    return interrupted, runs, details


def main(argv=None):
    parser = argparse.ArgumentParser(description="清理 FBA 旧格式（business_key 带日期）明细")
    parser.add_argument("--apply", action="store_true", help="真正删除；默认只统计")
    parser.add_argument("--db", default="", help="SQLite 路径；默认取平台配置")
    args = parser.parse_args(argv)
    path = args.db or database_target(read_settings()["database"])
    if str(path).startswith(("postgresql://", "postgres://")):
        print("这个脚本只处理 SQLite；PostgreSQL 请用等价 DELETE 语句。")
        return 2

    con = _connect(path, readonly=not args.apply)
    try:
        statuses, details, runs, samples = summary(con)
        action = "删除" if args.apply else "dry-run"
        print(f"{action}：旧格式明细 {details} 条、批次 {runs} 条（{path}）")
        for status, count in statuses.items():
            print(f"  {status}: {count}")
        for key in samples:
            print(f"  样例：{key}")
        if not details:
            print("没有旧格式 FBA 明细，无需清理。")
            return 0
        if not args.apply:
            print("未改动数据库；确认后加 --apply 删除（不停服，事务内直接删）。")
            return 0
        interrupted, deleted_runs, deleted_details = cleanup(con, time.time())
        print(f"已删除明细 {deleted_details} 条、批次 {deleted_runs} 条；"
              f"其中 RUNNING 先转 INTERRUPTED {interrupted} 条。")
        return 0
    finally:
        con.close()


if __name__ == "__main__":
    raise SystemExit(main())
