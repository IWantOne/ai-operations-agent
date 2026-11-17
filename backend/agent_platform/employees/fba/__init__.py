"""FBA 成本管控员：拉取（成本核查）+ 处理（提交 → 只读回查）。"""
import json

from .audit import register as register_audit
from .detail import detail
from .process import process_items
from .readback import register as register_readback
from .submit import register as register_submit
from ...workqueue.dispatch import claim_and_submit


def register(manager):
    register_audit(manager)
    register_submit(manager)
    register_readback(manager)

    async def item(ctx):
        payload = ctx.input.get("payload")
        if isinstance(payload, str):
            try:
                payload = json.loads(payload)
            except (TypeError, ValueError):
                payload = {}
        target = str((payload or {}).get("sid") or ctx.input.get("business_key") or "")
        if not target:
            return {"item_state": "FAILED", "step": "", "reason": "条目缺少 business_key"}
        original = ctx.input
        ctx.input = {**original, "sid": target, "allow_submit": True}
        try:
            result = await process_items(ctx)
        finally:
            ctx.input = original
        return {"item_state": "DONE", "step": "DONE", "reason": str(result or "")[:200]}

    async def process(ctx):
        pairs = claim_and_submit(manager, ctx, "fba", int(ctx.input.get("limit", 3)))
        for _item_id, request_id in pairs:
            await ctx.wait(request_id)
        return {"claimed": len(pairs), "done": len(pairs)}

    manager.register("fba.item", item)
    manager.register("fba.process", process)
    manager.register_detail("fba.process", detail, "cases")
    manager.register_detail("fba.pull", detail, "cases")
