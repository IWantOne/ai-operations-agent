"""Paged request history for diagnostics; the live snapshot only carries active work."""
import json

from ..executions import status as execution_status

KINDS = {"task.run", "detail.run", "ziniao.acquire", "ziniao.release", "ziniao.inspect",
         "ziniao.accounts", "ziniao.verify", "ziniao.configure", "ziniao.detect",
         "script.run", "tool.call", "control.cancel"}
STATUSES = {"PENDING", "RUNNING", "SUCCEEDED", "FAILED", "NEEDS_REVIEW"}
_STATUS_SQL = {
    "PENDING": "r.status IN ('QUEUED','RETRY_WAIT')",
    "RUNNING": "r.status='RUNNING'",
    "SUCCEEDED": "r.status='SUCCEEDED'",
    "FAILED": "r.status IN ('FAILED','CANCELLED','TIMEOUT')",
    "NEEDS_REVIEW": "r.status='NEEDS_REVIEW'",
}


def _int(value, default, minimum, maximum):
    if value in (None, ""):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError):
        raise ValueError("分页参数必须是整数") from None
    return max(minimum, min(maximum, number))


def work_page(store, *, page=1, page_size=20, kind=None, status=None, task_id=None, execution_id=None):
    """Return one page of work requests with the attempts that explain each result."""
    page, page_size = _int(page, 1, 1, 10_000), _int(page_size, 20, 1, 100)
    where, params = [], []
    if kind:
        if kind not in KINDS:
            raise ValueError("未知的请求类型")
        where.append("r.kind=?")
        params.append(kind)
    if status:
        if status not in STATUSES:
            raise ValueError("未知的请求状态")
        where.append(_STATUS_SQL[status])
    if task_id not in (None, ""):
        where.append("r.task_id=?")
        params.append(_int(task_id, 0, 0, 2**62))
    if execution_id not in (None, ""):
        where.append("(r.execution_id=? OR r.id IN (SELECT request_id FROM work_attempt WHERE execution_id=?))")
        params.extend([_int(execution_id, 0, 0, 2**62)] * 2)
    clause = ("WHERE " + " AND ".join(where)) if where else ""
    total = store.one(f"SELECT COUNT(*) AS n FROM work_request r {clause}", params)["n"]
    rows = store.all(
        f"SELECT r.*,b.used AS retry_count,b.retry_limit FROM work_request r "
        f"JOIN retry_budget b ON b.id=r.budget_id {clause} ORDER BY r.id DESC LIMIT ? OFFSET ?",
        (*params, page_size, (page - 1) * page_size))
    for row in rows:
        if "_sealed" in row["run_input"]:
            row["run_input"] = json.dumps({"mode": json.loads(row["run_input"]).get("mode")})
    attempts = {}
    ids = [row["id"] for row in rows]
    if ids:
        marks = ",".join("?" * len(ids))
        for attempt in store.all(
                f"SELECT * FROM work_attempt WHERE request_id IN ({marks}) ORDER BY id", ids):
            attempt["raw_status"] = attempt["status"]
            attempt["status"] = execution_status.task(attempt["status"])
            attempts.setdefault(attempt["request_id"], []).append(attempt)
    for row in rows:
        row["raw_status"] = row["status"]
        row["status"] = execution_status.task(row["status"])
        row["attempts"] = attempts.get(row["id"], [])
    return {"items": rows, "total": total, "page": page, "page_size": page_size}
