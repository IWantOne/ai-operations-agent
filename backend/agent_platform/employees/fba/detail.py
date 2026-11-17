"""FBA 成本候选明细：只读查询，供任务详情面板按需读取。"""
from ...executions import status as execution_status
from . import repository

STATE_LABELS = {"PREPARED_NOT_SUBMITTED": "可提交（未提交）", "EXCLUDED_BY_SKILL": "不符合条件",
                "READBACK_ONLY": "只回查", "NEEDS_IDENTITY": "身份不全",
                "NEEDS_CURRENCY": "缺币种", "NEEDS_MISSING_RECOMMENDATION": "缺推荐证据",
                "NEEDS_PRICE_SOURCE": "待补价来源", "NEEDS_AMAZON_COST_VERIFICATION": "待核验现有成本",
                "SOURCE_STALE": "证据过期", "AMAZON_ESTIMATE_MISMATCH": "推荐与现有成本不一致",
                "IDENTITY_MISMATCH": "身份不一致", "INVALID_COST_SOURCE": "金额无效",
                "INVALID_LISTING_PRICE": "售价无效", "NEEDS_VERIFIED_FX": "需汇率核验",
                "SKIPPED_DOCUMENT_REQUIRED": "需证明文件（跳过）",
                "NEEDS_AMAZON_ELIGIBILITY_EVIDENCE": "缺资格证据",
                "NEEDS_PRECISION_DECISION": "日元精度待决定",
                "DOCUMENT_REQUIRED": "需证明文件",
                "APPROVED": "已批准", "UNKNOWN": "结果未知", "REJECTED": "已拒绝"}
STATE_TONES = {"PREPARED_NOT_SUBMITTED": "done", "EXCLUDED_BY_SKILL": "failed",
               "READBACK_ONLY": "queued", "SKIPPED_DOCUMENT_REQUIRED": "queued",
               "APPROVED": "done", "UNKNOWN": "failed", "REJECTED": "failed",
               "DOCUMENT_REQUIRED": "queued", "NEEDS_PRECISION_DECISION": "queued"}
LIMIT = 200


def detail(manager, task):
    rows = repository.detail_rows(manager, LIMIT)
    for row in rows:
        row["stage"] = row["state"]
        row["stage_label"] = STATE_LABELS.get(row["state"], row["state"])
        row["status"] = execution_status.fba(row["state"])
    counts = repository.counts(manager)
    summary = " · ".join(f"{STATE_LABELS.get(row['state'], row['state'])} {row['total']}"
                         for row in counts) or "暂无成本候选"
    return {
        "kind": "cases",
        "completed": ["DONE"],
        "title": "FBA 成本候选",
        "summary": summary,
        "columns": [
            {"key": "marketplace", "label": "站点", "width": "56px"},
            {"key": "fnsku", "label": "FNSKU", "width": "110px"},
            {"key": "asin", "label": "ASIN", "width": "104px"},
            {"key": "before_cost", "label": "现有成本", "width": "72px"},
            {"key": "candidate", "label": "目标金额", "width": "72px"},
            {"key": "currency", "label": "币种", "width": "48px"},
            {"key": "status", "label": "状态", "width": "86px"},
            {"key": "stage_label", "label": "判定", "width": "120px"},
            {"key": "reason", "label": "原因"},
            {"key": "updated_at", "label": "更新时间", "type": "time", "width": "100px"},
        ],
        "status": execution_status.business_status(),
        "rows": rows,
    }
