"""摄影条目处理：只做失败分类，重试/next_at 由 workqueue 统一负责。"""
import json

from . import repository
from ...workqueue.dispatch import claim_and_submit


def _task(row):
    return {
        "sid": str(row["store_sid"]),
        "asin": str(row["asin"]),
        "site": str(row["site"]),
        "ratio": str(row["video_ratio"] or "16:9"),
        "video_type": str(row["video_type"] or ""),
        "requirement_id": str(row["requirement_id"]),
    }


def _failure(exc):
    result = getattr(exc, "result", {}) or {}
    code = str(result.get("code") or "")
    reason = str(result.get("reason") or exc)
    if isinstance(exc, TimeoutError) or code == "TIMEOUT":
        # 生图本身就要十几分钟，超时属于基础设施失败：退避重试，不判终态。
        return "WAITING", f"生成超时：{reason}", {"code": "TIMEOUT",
                                                   "stage": getattr(exc, "stage", "")}
    if code == "ASIN_REDIRECT" or result.get("unrecoverable"):
        requested, landed = result.get("requestedAsin"), result.get("landedAsin")
        return "FAILED", f"ASIN 重定向：请求 {requested or '未知'}，落地 {landed or '未知'}", result
    label = {"PAGE_LOAD_FAILED": "页面打不开", "PAGE_NOT_TARGET": "页面没有打开到目标地址",
             "EVIDENCE_MISSING": "商品页证据缺失"}.get(code)
    if label:
        return "WAITING", f"{label}：{reason}", {"code": code, "stage": getattr(exc, "stage", "")}
    return "BLOCKED", f"页面/业务失败：{reason}", {
        "code": code, "stage": getattr(exc, "stage", "")}


async def process_items(ctx):
    row = await ctx.run_step("erp_video.pick", {"requirement_id": ctx.input.get("requirement_id")})
    if not row:
        return {"item_state": "BLOCKED", "reason": "摄影需求不存在或不在待处理状态"}
    task = _task(row)
    if getattr(ctx, "resumable", False):
        ctx.save_progress({"stage": "EVIDENCE", "task": task})
    try:
        await ctx.run_step("video.generate", {"task": task})
    except Exception as exc:  # noqa: BLE001
        state, reason, evidence = _failure(exc)
        return {"item_state": state, "reason": reason, "evidence": evidence}
    return {"item_state": "DONE", "step": "DONE", "reason": ""}


def register(manager):
    async def pick(ctx):
        target = str(ctx.input.get("requirement_id") or "").strip()
        row = repository.claim(manager, target or None)
        return dict(row) if row else None

    async def item(ctx):
        payload = ctx.input.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = {}
        target = str(ctx.input.get("business_key") or (payload or {}).get("requirement_id") or "")
        if not target:
            return {"item_state": "FAILED", "step": "", "reason": "条目缺少 business_key"}
        original = ctx.input
        ctx.input = {**original, "requirement_id": target}
        try:
            result = await process_items(ctx)
        finally:
            ctx.input = original
        return result

    async def process(ctx):
        pairs = claim_and_submit(manager, ctx, "erp_video", int(ctx.input.get("limit", 3)))
        for _item_id, request_id in pairs:
            await ctx.wait(request_id)
        return {"claimed": len(pairs), "done": len(pairs)}

    manager.register("erp_video.pick", pick)
    manager.register("erp_video.item", item)
    manager.register("erp_video.process", process)
