"""回填智易飞：已开案的写 Case 编号并回传「已提交待回复」。

- Case 编号写回成功先记事实（erp_written_at），跟进回传失败重跑时只重试跟进，不重复写回。
- 只有 code=0 才算成功；写操作 readonly=False，失败由框架结算，不在这里吞异常。
"""
import time

from . import client, repository, rules
from .check import claim_of
from ...framework.results import Failed, Succeeded


def _followup_no(source_claim_id, status):
    """每次回传用毫秒时间戳做幂等键，重试用新编号；同一编号只允许同一内容。"""
    return f"yezong-{source_claim_id}-{status.lower()}-{int(time.time() * 1000)}"


def _request_body(claim, status, case_id, reason, content="", amazon_reply=""):
    body = {
        "sourceClaimId": str(claim["source_claim_id"]),
        "caseId": str(case_id or ""),
        "followUpNo": _followup_no(claim["source_claim_id"], status),
        "followUpTime": time.strftime("%Y-%m-%d %H:%M:%S"),
        "status": status,
        "reason": reason,
    }
    if content:
        body["content"] = content
    if amazon_reply:
        body["amazonReply"] = amazon_reply
    return body


async def report(item, ctx):
    """把一条已提交索赔的 Case 编号和跟进状态写回智易飞。"""
    store = ctx.services.store
    claim = claim_of(store, item)
    if claim is None:
        return Failed("索赔台账不存在或条目缺少 claim_id")
    if claim["status"] != "SUBMITTED_PENDING" or not claim["case_id"]:
        return Failed("没有可回填的 Case")
    # 到这里 Case 已经在亚马逊存在；回填失败属于“已提交、结果未确认”，交框架判待人工。
    ctx.mark_submitted()
    erp = client.build(ctx)
    operator = rules.operator(claim)
    if claim["erp_written_at"] is None:
        await client.writeback(ctx, erp, claim["shipment_id"], claim["case_id"], operator)
        repository.update(store, claim["id"], erp_written_at=time.time(),
                          operator_name=operator)
        ctx.log("claim_writeback", {"claim": claim["source_claim_id"],
                                    "caseId": claim["case_id"], "operator": operator,
                                    "status": "WRITTEN"})
    if not claim["erp_status"]:
        body = _request_body(claim, "SUBMITTED_PENDING", claim["case_id"],
                             "已提交亚马逊，等待亚马逊回复")
        result = await client.followup_status(ctx, erp, body)
        latest = str(result.get("latestStatus") or "")
        if latest and latest != "SUBMITTED_PENDING":
            raise RuntimeError(
                f"智易飞最新状态为 {latest}，与回传的 SUBMITTED_PENDING 不一致")
        repository.mark(store, claim["id"], "SUBMITTED", claim["reason"],
                        status="SUBMITTED_PENDING", erp_status="SUBMITTED_PENDING",
                        operator_name=operator)
        ctx.log("claim_writeback", {"claim": claim["source_claim_id"],
                                    "caseId": claim["case_id"],
                                    "status": "SUBMITTED_PENDING"})
    return Succeeded(f"Case ID {claim['case_id']}")
