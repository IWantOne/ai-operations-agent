"""摄影需求拉取：ERP 是状态源；未开始就是新单，本地旧状态不能留。"""
import asyncio

from . import client, repository, rules
from ..video.reset import reset as reset_video
from ...workqueue import discard, find, notify


def _stale(existing, item, values):
    """本地这条是否还是上一轮留下的旧单。

    ERP 再次出现「未开始」只有在两种情况下才算新单：本地已收口（已交付），
    或需求内容指纹变了。本地条目已判失败/待人工的，保留原记录，不重开重跑。
    """
    if values.get("fingerprint") and values["fingerprint"] != existing.get("fingerprint"):
        return True
    if existing["status"] != "PENDING":
        return True
    if item is None:
        return bool(int(existing["attempts"] or 0) or existing["reason"] or existing["evidence"])
    return item["status"] == "SUCCEEDED"


def register(manager):
    async def pull(ctx):
        max_pages = int(ctx.input.get("max_pages", 100))
        rows = await asyncio.to_thread(client.pending, client.build(manager), max_pages)
        added = kept = reset = skipped = 0
        with manager.store.transaction():
            for row in rows:
                values = rules.normalize(row)
                if not values["requirement_id"] or values["status"] != "PENDING":
                    skipped += 1
                    continue
                values["fingerprint"] = client.fingerprint(row)
                existing = repository.by_requirement(manager, values["requirement_id"])
                item = find(manager, "erp_video", values["requirement_id"])
                if existing is None:
                    repository.insert(manager, values)
                    notify(manager, "erp_video", values["requirement_id"],
                           label=f"需求 {values['requirement_id']}", sid=values["store_sid"],
                           payload={"requirement_id": values["requirement_id"]})
                    added += 1
                    continue
                if _stale(existing, item, values):
                    reset_video(manager, values)
                    discard(manager, "erp_video", values["requirement_id"])
                    repository.delete(manager, existing["id"])
                    repository.insert(manager, values)
                    notify(manager, "erp_video", values["requirement_id"],
                           label=f"需求 {values['requirement_id']}", sid=values["store_sid"],
                           payload={"requirement_id": values["requirement_id"]})
                    reset += 1
                    continue
                repository.update(manager, existing["id"], **values)
                notify(manager, "erp_video", values["requirement_id"],
                       label=f"需求 {values['requirement_id']}", sid=values["store_sid"],
                       payload={"requirement_id": values["requirement_id"]})
                kept += 1
        ctx.log("video_pulled", {"total": len(rows), "added": added, "kept": kept,
                                 "reset": reset, "skipped": skipped})
        return {"total": len(rows), "added": added, "kept": kept,
                "reset": reset, "skipped": skipped}

    manager.register("erp_video.pull", pull, restart_safe=True)
