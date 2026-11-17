"""回填智易飞：已开案的写 Case 编号并回传「已提交待回复」，亚马逊拒赔的回传「无需处理」。

- Case 编号写回成功先记事实（erp_written_at），跟进回传失败下一轮只重试跟进，不重复写回。
- 拒赔没有 Case，按契约回传 NO_ACTION_REQUIRED（情形 B：无 Case、理由必填）。
- 只有 code=0 才算成功；失败只记原因并留待下一轮，不改业务状态。
"""
import time

from . import client, repository, rules

REJECTED_REASONS = ("亚马逊标记该货件不符合调查资格", "亚马逊没有返回差异")


def _followup_no(source_claim_id, status):
    """每次回传用毫秒时间戳做幂等键，重试用新编号；同一编号只允许同一内容。"""
    return f"yezong-{source_claim_id}-{status.lower()}-{int(time.time() * 1000)}"


def _report_status(erp, claim, status, case_id="", reason="", content="", amazon_reply=""):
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
    result = client.followup_status(erp, body)
    latest = str(result.get("latestStatus") or "")
    if latest and latest != status:
        raise RuntimeError(f"智易飞最新状态为 {latest}，与回传的 {status} 不一致")
    return result


def _deliver_rejection(erp, claim):
    """亚马逊明确不受理时按情形 B 回传「无需申诉」，返回回传状态。"""
    reason = str(claim["reason"] or "")
    _report_status(erp, claim, "NO_ACTION_REQUIRED", case_id="", reason=reason,
                   content=f"亚马逊后台显示：{reason}，无法发起调查")
    return "NO_ACTION_REQUIRED"


def register(manager):
    async def report(ctx):
        erp = client.build(manager)
        written = acknowledged = rejected = failed = 0

        def fail(claim, stage, exc):
            ctx.log("claim_writeback_failed", {
                "claim": claim["source_claim_id"], "caseId": claim["case_id"],
                "state": stage, "reason": str(exc)[:300]})

        for claim in repository.writeback_targets(manager):
            operator = rules.operator(claim)
            try:
                client.writeback(erp, claim["shipment_id"], claim["case_id"], operator)
            except Exception as exc:
                failed += 1
                fail(claim, "WRITEBACK", exc)
                continue
            repository.update(manager, claim["id"], erp_written_at=time.time(),
                              operator_name=operator)
            written += 1
            ctx.log("claim_writeback", {"claim": claim["source_claim_id"],
                                         "caseId": claim["case_id"], "operator": operator,
                                         "status": "WRITTEN"})

        for claim in repository.followup_targets(manager):
            try:
                _report_status(erp, claim, "SUBMITTED_PENDING", case_id=claim["case_id"],
                               reason="已提交亚马逊，等待亚马逊回复")
            except Exception as exc:
                failed += 1
                fail(claim, "FOLLOWUP", exc)
                continue
            repository.mark(manager, claim["id"], "SUBMITTED", claim["reason"], ctx.id,
                            status="SUBMITTED_PENDING", erp_status="SUBMITTED_PENDING",
                            operator_name=rules.operator(claim))
            acknowledged += 1
            ctx.log("claim_writeback", {"claim": claim["source_claim_id"],
                                         "caseId": claim["case_id"],
                                         "status": "SUBMITTED_PENDING"})

        for claim in repository.rejected_targets(manager, REJECTED_REASONS):
            try:
                status = _deliver_rejection(erp, claim)
            except Exception as exc:
                failed += 1
                fail(claim, "REJECT", exc)
                continue
            repository.mark(manager, claim["id"], "CLOSED", claim["reason"], ctx.id,
                            status=status, erp_status=status,
                            operator_name=rules.operator(claim))
            rejected += 1
            ctx.log("claim_writeback", {"claim": claim["source_claim_id"],
                                         "shipment": claim["shipment_id"], "status": status})

        ctx.log("claim_writeback", {"written": written, "acknowledged": acknowledged,
                                     "rejected": rejected, "failed": failed})
        return {"written": written, "acknowledged": acknowledged,
                "rejected": rejected, "failed": failed}

    manager.register("claims.report", report)
