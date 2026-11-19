"""摄影单条明细：读业务表 → 按步骤生成 → 回传。

失败时先回写 ERP 再返回 Failed；已 mark_submitted 的异常原样抛出，由框架判 NeedsReview。
窗口由每一步的 ctx.window() 借还，这里不申请、不释放窗口。
"""
import asyncio

from ...framework.results import Failed, Succeeded, Transient, WindowNotReady
from . import client, repository, rules
from .video import artifacts, pipeline, reset
from .video.preflight import MissingDependency


def _task(item, row):
    sid = str(item.sid or row["store_sid"] or "")
    asin = str(row["asin"] or "")
    site = str(row["site"] or "US").upper()
    video_type = str(row["video_type"] or "")
    return {
        "sid": sid,
        "asin": asin,
        "site": site,
        "ratio": str(row["video_ratio"] or "16:9"),
        "video_type": video_type,
        "requirement_id": str(row["requirement_id"]),
        "task_id": artifacts.work_id(sid, asin, site, video_type),
    }


async def _report_failure(ctx, requirement_id, reason):
    """把失败原因写回 ERP；回写失败只记日志，不改已定的 Failed 结果。"""
    text = (str(reason or "").strip() or "生成失败")[:500]
    try:
        erp = client.build(ctx.services)
        await ctx.call(asyncio.to_thread, client.fail, erp, requirement_id, text,
                       readonly=False)
    except Exception as exc:  # noqa: BLE001  # 回写是附加动作，失败原因留在明细
        ctx.log("video_delivery_failed", {"requirement_id": requirement_id,
                                          "reason": f"{type(exc).__name__}: {exc}"[:300]})


async def _failed(ctx, requirement_id, reason):
    await _report_failure(ctx, requirement_id, reason)
    return Failed(reason)


async def run(item, ctx):
    store = ctx.services.store
    row = repository.by_requirement(store, item.business_key)
    if row is None:
        return await _failed(ctx, item.business_key, "摄影需求不存在")
    if row["status"] == "REVOKED":
        return Succeeded("需求已撤销，无需生成")

    problem = rules.delivery_problem(row)
    if problem:
        return await _failed(ctx, item.business_key, problem)

    task = _task(item, row)
    if not ctx.progress:
        # 新一轮没有确认点：清掉同一工作目录的旧分镜/首帧/片段，s1 从商品页重新取证。
        reset.reset(store, task["task_id"], task["asin"], task["site"])

    try:
        result = await pipeline.generate(ctx, task)
    except (WindowNotReady, Transient):
        raise
    except MissingDependency as exc:
        return await _failed(ctx, item.business_key, str(exc))
    except Exception as exc:  # noqa: BLE001  # 未提交：回写失败原因并判 Failed
        if ctx.submitted:
            raise
        return await _failed(ctx, item.business_key, f"{type(exc).__name__}: {exc}")

    if not result.get("ok"):
        reason = str(result.get("reason") or "生成失败")
        if ctx.submitted:
            raise RuntimeError(reason)
        return await _failed(ctx, item.business_key, reason)
    return Succeeded(str(result.get("video") or "视频已生成"))
