"""摄影需求拉取：ERP 是状态源；未开始就是新单，本地旧状态不能留。

拉取只读 ERP、写本地业务表并返回 Item；排队、重试和窗口都由框架负责。
ERP 未开始列表不再返回的本地 PENDING 需求标为 REVOKED，不再返回 Item。
"""
import asyncio

from ...framework.results import Item
from . import client, repository, rules


def _payload(values):
    return {"asin": values["asin"], "site": values["site"],
            "video_type": values["video_type"],
            "requirement_id": values["requirement_id"]}


def _stale(existing, values):
    """本地这条是否还是上一轮留下的旧单。

    ERP 再次出现「未开始」只有在两种情况下才算新单：本地已收口（已交付/已撤销），
    或需求内容指纹变了。本地条目已判失败/待人工的，保留原记录，不重开重跑。
    """
    if values.get("fingerprint") and values["fingerprint"] != existing.get("fingerprint"):
        return True
    return existing["status"] != "PENDING"


async def pull(ctx):
    store = ctx.services.store
    erp = client.build(ctx.services)
    rows = await ctx.call(asyncio.to_thread, client.pending, erp, readonly=True)

    parsed, seen, skipped = [], set(), 0
    for row in rows:
        values = rules.normalize(row)
        if not values["requirement_id"] or values["status"] != "PENDING":
            skipped += 1
            continue
        values["fingerprint"] = client.fingerprint(row)
        seen.add(values["requirement_id"])
        parsed.append(values)

    added = kept = reset = revoked = 0
    items = []
    with store.transaction():
        for row in repository.pending(store):
            if row["requirement_id"] not in seen:
                repository.update(store, row["id"], status="REVOKED",
                                  reason="ERP 未开始列表已不再返回该需求")
                revoked += 1
        for values in parsed:
            existing = repository.by_requirement(store, values["requirement_id"])
            if existing is None:
                repository.insert(store, values)
                added += 1
            elif _stale(existing, values):
                repository.delete(store, existing["id"])
                repository.insert(store, values)
                reset += 1
            else:
                repository.update(store, existing["id"], **values)
                kept += 1
            items.append(Item(business_key=values["requirement_id"],
                              sid=values["store_sid"],
                              payload=_payload(values)))

    ctx.log("video_pulled", {"total": len(rows), "added": added, "kept": kept,
                             "reset": reset, "skipped": skipped, "revoked": revoked})
    return items
