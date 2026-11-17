"""索赔数字员工：拉取（收件箱同步）+ 处理（核验 → 提交 → 回填）。"""
import json

from ..history import recent
from .actions import retry
from .check import register as register_check
from .detail import detail
from .process import process_items
from .report import register as register_report
from .submit import register as register_submit
from .sync import register as register_sync
from ...workqueue.dispatch import claim_and_submit


def register(manager):
    register_sync(manager)
    register_check(manager)
    register_submit(manager)
    register_report(manager)

    async def item(ctx):
        payload = ctx.input.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = {}
        target = str(ctx.input.get("business_key") or (payload or {}).get("claim_id") or "")
        if not target:
            return {"item_state": "FAILED", "step": "", "reason": "条目缺少 business_key"}
        original = ctx.input
        ctx.input = {**original, "claim_id": target}
        try:
            result = await process_items(ctx)
        finally:
            ctx.input = original
        return {"item_state": "DONE", "step": "DONE", "reason": str(result or "")[:200]}

    async def process(ctx):
        pairs = claim_and_submit(manager, ctx, "claims", int(ctx.input.get("limit", 3)))
        for _item_id, request_id in pairs:
            await ctx.wait(request_id)
        return {"claimed": len(pairs), "done": len(pairs)}

    manager.register("claims.item", item)
    manager.register("claims.process", process)
    manager.register_action("retry_claim", retry)
    manager.register_detail("claims.process", detail, "cases")
    manager.register_detail("claims.pull", recent, "runs")
