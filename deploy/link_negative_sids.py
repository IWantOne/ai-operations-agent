"""按店铺名补齐 sid_link：正数 sid 的店铺名 == 亚马逊目录的 seller_name 时，接上负数 sid。

用法：
    python deploy/link_negative_sids.py            # 只列可补的，不写库
    python deploy/link_negative_sids.py --apply    # 写入 sid_link

店铺名来源：反馈 case、索赔 case、摄影需求、sid_link 自身（这些表里有 sid 也有店铺名）。
亚马逊目录 amazon_store 由启动时的智易飞刷新维护。名字必须唯一对上，多个或零个都不写。
领星 MCP 的店铺目录（get_my_sids）能给出全量 sid → 店铺名，Key 有效时优先用它。
"""
import argparse
import collections
import sqlite3
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.settings.platform import DEFAULTS, database_target  # noqa: E402

NAME_SOURCES = (
    "SELECT sid, store_name FROM feedback_case",
    "SELECT sid, store_name FROM claim_case",
    "SELECT store_sid AS sid, store_name FROM erp_video_requirement",
    "SELECT positive_sid AS sid, store_name FROM sid_link",
)


def candidates(con):
    names = collections.defaultdict(set)
    for sql in NAME_SOURCES:
        for row in con.execute(sql):
            sid, name = str(row[0] or "").strip(), str(row[1] or "").strip()
            if sid and name:
                names[sid].add(name)
    amazon = {str(r[1]).lower(): (str(r[0]), str(r[2] or "")) for r in con.execute(
        "SELECT sid, seller_name, marketplace FROM amazon_store WHERE seller_name<>''")}
    bound = {r[0] for r in con.execute("SELECT sid FROM store_binding")}
    linked = {r[0] for r in con.execute("SELECT negative_sid FROM sid_link")}
    out = []
    for sid, values in names.items():
        hits = {amazon[v.lower()] for v in values if v.lower() in amazon}
        if len(hits) != 1 or sid not in bound:
            continue
        negative, country = hits.pop()
        if negative in linked:
            continue
        out.append((sid, negative, sorted(values)[0], country))
    return sorted(out, key=lambda item: item[1])


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--apply", action="store_true", help="写入 sid_link；不带只预览")
    args = parser.parse_args()
    con = sqlite3.connect(database_target(DEFAULTS["database"]), timeout=15)
    rows = candidates(con)
    for sid, negative, name, country in rows:
        print(f"{sid:<6} {name:<16} -> {negative}")
    if not args.apply or not rows:
        print(f"可补 {len(rows)} 条（未写库，加 --apply 写入）")
        return
    now = time.time()
    with con:
        for sid, negative, name, country in rows:
            con.execute("INSERT INTO sid_link (positive_sid, negative_sid, store_name, country, updated_at) "
                        "VALUES (?,?,?,?,?)", (sid, negative, name, country, now))
    print(f"写入 {len(rows)} 条；sid_link 共 {con.execute('SELECT COUNT(*) FROM sid_link').fetchone()[0]} 条")


if __name__ == "__main__":
    main()
