"""摄影需求台账：本员工业务表的唯一读写入口，handler 不直接写 SQL。"""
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


def counts(manager):
    return manager.store.all(
        "SELECT status,count(*) AS total FROM erp_video_requirement GROUP BY status")
