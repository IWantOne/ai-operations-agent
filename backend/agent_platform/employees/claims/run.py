"""索赔单条明细：核验 → 提交 → 回填；三步共用 runner 借好的同一个窗口。

确认点只记步骤名，续跑时跳过已完成的步骤；结果只返回三种。
"""
from . import repository
from .check import check
from .report import report
from .submit import submit
from ...framework.results import Failed, NeedsReview, Succeeded


async def run(item, ctx):
    """处理一条索赔，返回 Succeeded / Failed / NeedsReview。"""
    store = ctx.services.store
    target = str((item.payload or {}).get("claim_id") or "")
    if not target.isdigit():
        return Failed("条目缺少 claim_id")
    stage = str(ctx.progress.get("stage") or "")
    if stage != "reported":
        if stage != "submitted":
            if stage != "checked":
                result = await check(item, ctx)
                if isinstance(result, (Failed, NeedsReview)):
                    return result
                ctx.save_progress({"stage": "checked"})
            result = await submit(item, ctx)
            if isinstance(result, (Failed, NeedsReview)):
                return result
            ctx.save_progress({"stage": "submitted"})
        result = await report(item, ctx)
        if isinstance(result, (Failed, NeedsReview)):
            return result
        ctx.save_progress({"stage": "reported"})
    claim = repository.by_id(store, int(target))
    if claim is None:
        return Failed("索赔台账不存在或条目缺少 claim_id")
    if claim["case_id"]:
        return Succeeded(f"Case ID {claim['case_id']}")
    return Succeeded("已完成")
