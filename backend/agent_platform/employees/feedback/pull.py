"""差评拉取：从智易飞拉当月 1–3 星反馈，过滤后按 sid + 站点 + 订单去重入库。

每条可处理差评返回一个 Item；排队、去重和重跑都由 framework 负责。
"""
import time
from collections import Counter

from ...framework.results import Item
from . import repository
from .cases import inspect_row

PAGE_SIZE = 100
QUERY = "/api/open/erp/system/cs/feedback/low-rating/query"


async def pull(ctx):
    store = ctx.services.store
    started = time.time()
    rows, total, page = [], None, 1
    while True:
        result = await ctx.tool("api.request", readonly=True, provider="effiseller",
                                method="POST", path=QUERY,
                                body={"pageNum": page, "pageSize": PAGE_SIZE})
        body = result.get("body")
        if not isinstance(body, dict) or body.get("code") != 0:
            raise RuntimeError(f"智易飞差评接口返回异常：{str(body)[:300]}")
        data = body.get("data") or {}
        count, items = data.get("total"), data.get("list")
        if not isinstance(count, int) or not isinstance(items, list):
            raise RuntimeError(f"智易飞差评接口结构异常：{str(data)[:300]}")
        if total is not None and count != total:
            raise RuntimeError("拉取过程中总数发生变化，本轮中止，下轮重新拉取")
        total = count
        rows.extend(items)
        if len(rows) >= total or not items:
            break
        page += 1

    now = time.time()
    added = kept = 0
    skipped = []
    items = []
    with store.transaction():
        for row in rows:
            record, reason = inspect_row(row)
            if record is None:
                skipped.append(reason)
                continue
            existing = repository.by_order(store, record["sid"],
                                           record["marketplace_id"], record["order_id"])
            if existing:
                case_id = existing["id"]
                repository.touch(store, case_id, record["external_id"], now)
                kept += 1
            else:
                case_id = repository.insert_case(store, record, now)
                added += 1
            items.append(Item(
                business_key=f"{record['sid']}:{record['marketplace_id']}:{record['order_id']}",
                sid=record["sid"], payload={"case_id": str(case_id)}))
    summary = [f"{reason} {count}" for reason, count in Counter(skipped).most_common(3)]
    ctx.log("feedback_synced", {"total": total, "added": added, "kept": kept,
                                "skipped": len(skipped), "reasons": summary,
                                "seconds": time.time() - started})
    return items
