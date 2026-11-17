"""摄影需求台账：本员工业务表的唯一读写入口，handler 不直接写 SQL。"""
import json
import time


def by_requirement(manager, requirement_id):
    return manager.store.one(
        "SELECT * FROM erp_video_requirement WHERE requirement_id=?", (requirement_id,))


def insert(manager, values):
    now = time.time()
    return manager.store.insert("erp_video_requirement", {
        **values, "status": "PENDING", "reason": "", "evidence": "",
        "pulled_at": now, "updated_at": now})


def delete(manager, row_id):
    manager.store.execute("DELETE FROM erp_video_requirement WHERE id=?", (row_id,))


def update(manager, row_id, **changes):
    changes.setdefault("updated_at", time.time())
    manager.store.update("erp_video_requirement", row_id, **changes)


def pending(manager):
    return manager.store.all(
        "SELECT * FROM erp_video_requirement WHERE status IN ('PENDING','READY') ORDER BY id")


def claim(manager, requirement_id=None):
    """取一条待处理需求；重试/next_at 不在这里管。"""
    if requirement_id:
        row = manager.store.one(
            "SELECT * FROM erp_video_requirement WHERE requirement_id=? AND status='PENDING'",
            (str(requirement_id),))
    else:
        row = manager.store.one(
            "SELECT * FROM erp_video_requirement WHERE status='PENDING' ORDER BY id LIMIT 1")
    return dict(row) if row else None


def detail_rows(manager, limit):
    return manager.store.all(
        "SELECT r.id,r.requirement_id,r.asin,r.site,r.store_sid,r.video_type,r.status,r.reason,"
        "r.video_url,r.updated_at,w.state AS item_state "
        "FROM erp_video_requirement r LEFT JOIN work_item w "
        "ON w.employee_key='erp_video' AND w.business_key=r.requirement_id "
        "ORDER BY r.id DESC LIMIT ?", (limit,))


def counts(manager):
    return manager.store.all(
        "SELECT status,count(*) AS total FROM erp_video_requirement GROUP BY status")


def generate_runs(manager):
    """从 work_item 及其执行构造 runs；只读条目和执行业务投影。"""
    status = {"PENDING": "QUEUED", "QUEUED": "QUEUED", "RUNNING": "RUNNING",
              "WAITING": "RETRY_WAIT", "BLOCKED": "NEEDS_REVIEW",
              "DONE": "SUCCEEDED", "FAILED": "FAILED"}
    result = []
    for item in manager.store.all(
            "SELECT id,state,execution_id,payload,business_key FROM work_item "
            "WHERE employee_key='erp_video' ORDER BY id DESC"):
        try:
            payload = json.loads(item["payload"] or "{}")
        except (TypeError, ValueError):
            payload = {}
        requirement_id = str(payload.get("requirement_id") or item["business_key"] or "")
        task = {}
        if item["execution_id"]:
            execution = manager.store.one(
                "SELECT resume_data FROM execution_info WHERE id=?", (item["execution_id"],))
            try:
                progress = json.loads((execution or {}).get("resume_data") or "{}")
            except (TypeError, ValueError):
                progress = {}
            task = progress.get("task") if isinstance(progress.get("task"), dict) else {}
        if requirement_id and not task:
            row = manager.store.one(
                "SELECT requirement_id,asin,site,store_sid,video_type,video_ratio "
                "FROM erp_video_requirement WHERE requirement_id=?", (requirement_id,))
            if row is not None:
                task = {
                    "requirement_id": str(row["requirement_id"]), "asin": str(row["asin"]),
                    "site": str(row["site"]), "sid": str(row["store_sid"] or ""),
                    "video_type": str(row["video_type"] or ""),
                }
        if task:
            run = {"id": item["id"], "status": status.get(item["state"], "QUEUED"),
                   "last_execution_id": item["execution_id"]}
            result.append((run, task))
    return result


def execution(manager, execution_id):
    if not execution_id:
        return None
    return manager.store.one(
        "SELECT status,resume_data,error_message,started_at FROM execution_info WHERE id=?",
        (execution_id,))


def shot_counts(manager, task_id):
    """首帧与分镜完成数；台账表可能尚未创建，读不到就是 0。"""
    try:
        row = manager.store.one(
            "SELECT SUM(CASE WHEN frame_state='DONE' THEN 1 ELSE 0 END) AS frames,"
            " SUM(CASE WHEN clip_state='DONE' THEN 1 ELSE 0 END) AS clips "
            "FROM video_shot WHERE task_id=?", (task_id,))
    except Exception:  # noqa: BLE001 - a missing ledger table means no evidence yet
        return 0, 0
    return int((row or {}).get("frames") or 0), int((row or {}).get("clips") or 0)
