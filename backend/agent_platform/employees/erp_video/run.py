"""摄影单条明细：读业务表 → 按步骤生成 → 回传。

只有需求数据本身的问题（rules.delivery_problem）才回写 ERP；本机/页面/生成失败只判 Failed。
已 mark_submitted 的异常原样抛出，由框架判 NeedsReview。
窗口由每一步的 ctx.window() 借还，这里不申请、不释放窗口。
"""
import asyncio

from ...framework.results import Failed, RateLimited, Succeeded, Transient, WindowNotReady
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


async def _report_problem(ctx, requirement_id, reason):
    """需求数据本身的问题才回写 ERP；回写失败只记日志，不改已定的 Failed 结果。"""
    text = (str(reason or "").strip() or "需求数据有问题")[:500]
    try:
        erp = client.build(ctx.services)
        await ctx.call(asyncio.to_thread, client.fail, erp, requirement_id, text,
                       readonly=False)
    except Exception as exc:  # noqa: BLE001  # 回写是附加动作，失败原因留在明细
        ctx.log("video_delivery_failed", {"requirement_id": requirement_id,
                                          "reason": f"{type(exc).__name__}: {exc}"[:300]})


def _tag(reason, requirement_id):
    """失败原因带上需求号：同一批失败里能直接看出是哪条需求。"""
    text = str(reason or "生成失败").strip() or "生成失败"
    return f"{text}（需求 {requirement_id}）" if requirement_id else text


async def run(item, ctx):
    store = ctx.services.store
    requirement_id = str(item.business_key or "")
    row = repository.by_requirement(store, item.business_key)
    if row is None:
        return Failed(_tag("摄影需求不存在", requirement_id))
    if row["status"] == "REVOKED":
        return Succeeded("需求已撤销，无需生成")

    problem = rules.delivery_problem(row)
    if problem:
        await _report_problem(ctx, item.business_key, problem)
        return Failed(_tag(problem, requirement_id))

    task = _task(item, row)
    if not ctx.progress:
        # 新一轮没有确认点：清掉同一工作目录的旧分镜/首帧/片段，s1 从商品页重新取证。
        reset.reset(store, task["task_id"], task["asin"], task["site"])

    try:
        result = await pipeline.generate(ctx, task)
    except RateLimited as exc:
        raise RateLimited(_tag(str(exc), requirement_id), exc.retry_after) from exc
    except Transient as exc:
        raise Transient(_tag(str(exc), requirement_id)) from exc
    except WindowNotReady:
        raise
    except MissingDependency as exc:
        return Failed(_tag(str(exc), requirement_id))
    except Exception as exc:  # noqa: BLE001  # 未提交：只判 Failed，不回写
        if ctx.submitted:
            raise RuntimeError(_tag(f"{type(exc).__name__}: {exc}", requirement_id)) from exc
        return Failed(_tag(f"{type(exc).__name__}: {exc}", requirement_id))

    if not result.get("ok"):
        reason = str(result.get("reason") or "生成失败")
        if ctx.submitted:
            raise RuntimeError(_tag(reason, requirement_id))
        return Failed(_tag(reason, requirement_id))
    return Succeeded(str(result.get("video") or "视频已生成"))
