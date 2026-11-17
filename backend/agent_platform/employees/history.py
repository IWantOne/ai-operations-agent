"""任务详情：最近几批执行的结论。

同步、回传、提交这类任务的产物是"这一批做成了什么"，明细仍是各自业务台账，
所以这里只列每批的状态、结论、原因和耗时，按执行从新到旧。
"""
import json

from ..executions import timing
from ..executions import status as execution_status

STATUS_LABELS = execution_status.LABELS
STATUS_TONES = execution_status.TONES
RESULT_LABELS = {"total": "共", "checked": "检查", "added": "新增", "kept": "保持",
                 "skipped": "跳过", "removed": "已移除", "submitted": "已提交",
                 "manual": "需人工", "reported": "回传成功", "report_failed": "回传失败",
                 "sent": "回传", "acknowledged": "已确认", "delivered": "已回传",
                 "written": "写回", "rejected": "无需处理",
                 "blocked": "待处理", "failed": "失败", "pages": "页"}
COLUMNS = [
    {"key": "at", "label": "开始", "type": "time", "width": "110px"},
    {"key": "status", "label": "结果", "width": "88px"},
    {"key": "conclusion", "label": "结论"},
    {"key": "reason", "label": "原因", "width": "240px"},
    {"key": "elapsed", "label": "耗时", "width": "64px"},
]


def recent(manager, task, limit=10):
    rows = manager.store.all(
        "SELECT id,status,started_at,timer_started_at,timer_stopped_at,result_data,error_message "
        "FROM execution_info WHERE task_id=? ORDER BY id DESC LIMIT ?", (task["id"], int(limit)))
    items = [_row(row, manager.clock()) for row in rows]
    return {
        "kind": "runs",
        "title": "最近执行",
        "summary": f"最近 {len(items)} 次执行" if items else "还没有执行记录",
        "columns": COLUMNS,
        "status": {"key": "status", "labels": STATUS_LABELS, "tones": STATUS_TONES},
        "run_status": execution_status.run_status(),
        "rows": items,
    }


def _row(row, now):
    result = _json(row["result_data"])
    return {
        "id": row["id"],
        "execution_id": row["id"],
        "status": execution_status.task(row["status"]),
        "raw_status": row["status"],
        "at": row["started_at"],
        "conclusion": _conclusion(result),
        "reason": _reason(result, row["error_message"]),
        "elapsed": f"{timing.elapsed(row['timer_started_at'], row['timer_stopped_at'], now):.1f}s",
    }


def _json(value):
    try:
        data = json.loads(value or "null")
    except (TypeError, ValueError):
        return {}
    return data if isinstance(data, dict) else {}


def _conclusion(result):
    parts = [f"{RESULT_LABELS.get(key, key)} {result[key]}" for key in RESULT_LABELS
             if key in result and isinstance(result[key], (int, str)) and key != "reasons"]
    return " · ".join(parts[:5])


def _reason(result, error):
    reasons = result.get("reasons")
    if isinstance(reasons, list) and reasons:
        return "；".join(str(item) for item in reasons[:2])
    if error:
        return str(error).split("\n")[0][:160]
    return ""
