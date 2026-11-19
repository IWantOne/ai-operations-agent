"""s7 回传：同一 ASIN+店铺+视频类型共用一个成片，上传一次后回填所有同组需求。

上传回执先落 READY；后续重试只回填已完成的上传，不重复上传同一个成片。
写 ERP 用 ctx.call(..., readonly=False)，由框架决定是否重试。
"""
import asyncio
import time

from ... import client as video_client
from ... import repository
from .. import artifacts


def _same_group(store, task, primary):
    video_type = str(task.get("video_type") or (primary["video_type"] if primary else ""))
    asin = str(task.get("asin") or (primary["asin"] if primary else ""))
    site = str(task.get("site") or (primary["site"] if primary else ""))
    store_sid = str(task.get("sid") or (primary["store_sid"] if primary else ""))
    return store.all(
        "SELECT * FROM erp_video_requirement WHERE asin=? AND site=? AND store_sid=? "
        "AND video_type=? AND requirement_id<>? AND status IN ('PENDING','READY','DELIVERED')",
        (asin, site, store_sid, video_type, str(task["requirement_id"])))


async def run(ctx, task):
    store = ctx.services.store
    path = artifacts.final_path(task["task_id"])
    if not path.is_file():
        return {"ok": False, "reason": "没有成片可回传"}
    erp = video_client.build(ctx.services)
    timeout = ctx.services.timing.read()["erp_upload_timeout_seconds"]
    row = repository.by_requirement(store, task["requirement_id"])
    reuse = row is not None and row["status"] in {"READY", "DELIVERED"} and row["video_url"] and row["storage_key"]
    if reuse:
        url, key = row["video_url"], row["storage_key"]
    else:
        url, key = await ctx.call(asyncio.to_thread, video_client.upload, erp, str(path), timeout,
                                  readonly=False)
        if row is not None:
            repository.update(store, row["id"], status="READY", video_url=url,
                              storage_key=key, reason="")
    delivered = []
    targets = [row] if row is not None else []
    targets += _same_group(store, task, row)
    for target in targets:
        if (target["status"] == "DELIVERED" and target["video_url"] == url
                and target["storage_key"] == key):
            delivered.append(target["requirement_id"])
            continue
        result = await ctx.call(asyncio.to_thread, video_client.complete, erp,
                                target["requirement_id"], url, key, readonly=False)
        repository.update(store, target["id"], status="DELIVERED", video_url=url,
                          storage_key=key, delivered_at=time.time(), reason="")
        delivered.append(target["requirement_id"])
        if not result.get("applied"):
            ctx.log("video_delivered", {"requirement_id": target["requirement_id"], "url": url,
                                        "note": result.get("reason", "")})
    return {"ok": True, "task": {"videoUrl": url, "delivered": delivered}}
