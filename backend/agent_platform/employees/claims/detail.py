"""索赔明细：只读查询，供任务详情面板按需读取。"""
from ...executions import status as execution_status
from . import repository
from .rules import STATUS_LABELS, STEP_LABELS

LIMIT = 200


def detail(manager, task):
    rows = repository.detail_rows(manager, LIMIT)
    runs = repository.case_runs(manager, [row["id"] for row in rows])
    for row in rows:
        row["stage"] = row["step"]
        row["stage_label"] = STEP_LABELS.get(row["step"], row["step"])
        row["status_label"] = STATUS_LABELS.get(row["status"], row["status"])
        row["status"] = execution_status.claim(row["status"], row["step"])
        for run in runs.get(row["id"], []):
            run["raw_status"] = run["status"]
            run["status"] = execution_status.task(run["status"])
            run["stage_label"] = STEP_LABELS.get(run.get("step"), run.get("step") or "")
        row["runs"] = runs.get(row["id"], [])
        row["execution_id"] = row["runs"][0]["execution_id"] if row["runs"] else None
    counts = repository.counts(manager)
    summary = " · ".join(f"{STATUS_LABELS.get(row['status'], row['status'])} {row['total']}"
                         for row in counts) or "暂无索赔记录"
    return {
        "kind": "cases",
        "completed": ["DONE"],
        "title": "收货短缺索赔",
        "summary": summary,
        # 人工处理完窗口/登录后，不必等下一轮定时：整批先重试受阻，单条可重新排队。
        "action": {"name": "run", "label": "重试受阻",
                   "input": {"retry_blocked": True, "limit": 3}},
        "row_action": {"name": "retry_claim", "label": "重新排队",
                       "when": {"key": "stage", "in": ["BLOCKED"]}},
        "columns": [
            {"key": "source_claim_id", "label": "业务编号", "width": "150px"},
            {"key": "shipment_id", "label": "货件", "width": "140px"},
            {"key": "store_name", "label": "店铺", "width": "110px"},
            {"key": "site", "label": "站点", "width": "56px"},
            {"key": "status", "label": "状态", "width": "86px"},
            {"key": "status_label", "label": "业务结果", "width": "120px"},
            {"key": "stage_label", "label": "处理阶段", "width": "96px"},
            {"key": "case_id", "label": "Case", "width": "96px"},
            {"key": "reason", "label": "原因"},
            {"key": "updated_at", "label": "更新时间", "type": "time", "width": "100px"},
        ],
        "status": execution_status.business_status(),
        "run_status": execution_status.run_status(),
        "rows": rows,
    }
