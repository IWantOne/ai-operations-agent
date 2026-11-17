"""差评结果回传：处理出一条结果立刻写回智易飞；失败只记日志，不影响处理结果。"""
import asyncio
import json

from ...tools.effiseller import build_client

PATH = "/api/open/erp/system/cs/feedback/low-rating/removal/results"
REPORTABLE = {"SUBMITTED", "REMOVED"}


def _case_id(evidence):
    try:
        return json.loads(evidence or "{}").get("case_id") or ""
    except (TypeError, ValueError):
        return ""


async def deliver(manager, ctx, case, status, reason, evidence):
    """把一条处理结果推给 ERP，返回是否成功；失败写 feedback_report_failed 后继续。"""
    payload = {
        "externalId": case["external_id"],
        "orderId": case["order_id"],
        "marketplaceId": case["marketplace_id"],
        "sid": case["sid"],
        "status": status,
        "caseId": _case_id(json.dumps(evidence, ensure_ascii=False)),
        "reason": reason,
        "updatedAt": manager.clock(),
    }
    try:
        client = build_client(manager)
        response = await asyncio.to_thread(client.api, "POST", PATH, {"results": [payload]})
        body = response.get("body")
        if not (isinstance(body, dict) and (str(body.get("code")) == "0" or body.get("success") is True)):
            raise RuntimeError(f"智易飞回传未成功：{str(body)[:300]}")
    except Exception as exc:
        ctx.log("feedback_report_failed", {"order_id": case["order_id"], "status": status,
                                           "reason": str(exc)})
        return False
    ctx.log("feedback_reported", {"order_id": case["order_id"], "status": status})
    return True
