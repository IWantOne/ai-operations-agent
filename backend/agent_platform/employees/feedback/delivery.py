"""差评结果回传：处理出一条可回传结果就写回智易飞。

回传是写操作，由调用方在 mark_submitted 之后执行；失败原样抛出，由 runner 结算。
"""
import time

PATH = "/api/open/erp/system/cs/feedback/low-rating/removal/results"
REPORTABLE = {"SUBMITTED", "REMOVED"}


def _case_id(evidence):
    if not isinstance(evidence, dict):
        return ""
    api = evidence.get("api") if isinstance(evidence.get("api"), dict) else {}
    return str(evidence.get("case_id") or api.get("caseId") or "")


async def deliver(ctx, case, status, reason, evidence):
    """把一条处理结果推给 ERP；接口失败抛出原始异常。"""
    payload = {
        "externalId": case["external_id"],
        "orderId": case["order_id"],
        "marketplaceId": case["marketplace_id"],
        "sid": case["sid"],
        "status": status,
        "caseId": _case_id(evidence),
        "reason": reason,
        "updatedAt": time.time(),
    }
    response = await ctx.tool("api.request", readonly=False, provider="effiseller",
                              method="POST", path=PATH, body={"results": [payload]})
    body = response.get("body")
    if not (isinstance(body, dict) and (str(body.get("code")) == "0" or body.get("success") is True)):
        raise RuntimeError(f"智易飞回传未成功：{str(body)[:300]}")
    ctx.log("feedback_reported", {"order_id": case["order_id"], "status": status})
