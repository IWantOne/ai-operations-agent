"""差评明细：只读查询，供任务详情面板按需读取，不进入状态快照。"""
from ...executions import status as execution_status
from . import repository

STATUS_LABELS = {"NEW": "待处理", "MANUAL": "需人工", "SUBMITTED": "已提交",
                 "REMOVED": "已移除", "REJECTED": "审核后保留"}
STATUS_TONES = {"NEW": "queued", "MANUAL": "failed", "SUBMITTED": "done",
                "REMOVED": "done", "REJECTED": "running"}
STEP_LABELS = {"APPLY": "亚马逊处理", "REPORT": "回传智易飞", "DONE": "完成"}
LIMIT = 200


def detail(manager, task):
    rows = repository.detail_rows(manager, LIMIT)
    runs = repository.case_runs(manager, [row["id"] for row in rows])
    for row in rows:
        row["stage"] = row["status"]
        row["stage_label"] = STATUS_LABELS.get(row["status"], row["status"])
        row["step_label"] = STEP_LABELS.get(row.get("step"), row.get("step") or "")
        row["status"] = execution_status.feedback(row["status"])
        for run in runs.get(row["id"], []):
            run["stage"] = run["status"]
            run["stage_label"] = STATUS_LABELS.get(run["status"], run["status"])
            run["status"] = execution_status.feedback(run["status"])
        row["runs"] = runs.get(row["id"], [])
    counts = repository.counts(manager)
    summary = " · ".join(f"{execution_status.BUSINESS_LABELS.get(execution_status.feedback(row['status']), row['status'])} "
                         f"{row['total']}" for row in counts) or "暂无差评记录"
    pending = next((row["total"] for row in counts if row["status"] == "NEW"), 0)
    return {
        "kind": "cases",
        "completed": ["DONE"],
        "title": "差评明细",
        "summary": summary,
        "action": ({"name": "run", "label": f"处理 {pending} 条待处理", "input": {"limit": pending}}
                   if pending else None),
        "row_action": {"name": "retry_case", "label": "重试", "when": {"key": "stage", "in": ["MANUAL"]}},
        "status": execution_status.business_status(),
        "columns": [
            {"key": "order_id", "label": "订单", "width": "180px"},
            {"key": "store_name", "label": "店铺", "width": "130px"},
            {"key": "rating", "label": "星级", "suffix": "★", "width": "52px"},
            {"key": "status", "label": "状态", "width": "76px"},
            {"key": "step_label", "label": "处理阶段", "width": "96px"},
            {"key": "stage_label", "label": "处理结果", "width": "100px"},
            {"key": "reason", "label": "原因"},
            {"key": "updated_at", "label": "更新时间", "type": "time", "width": "100px"},
        ],
        "rows": rows,
    }
