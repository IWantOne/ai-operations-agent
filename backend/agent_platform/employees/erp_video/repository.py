"""摄影需求台账：本员工业务表的唯一读写入口，run/pull 不直接写 SQL。"""
import time


def by_requirement(store, requirement_id):
    return store.one(
        "SELECT * FROM erp_video_requirement WHERE requirement_id=?", (requirement_id,))


def insert(store, values):
    now = time.time()
    return store.insert("erp_video_requirement", {
        **values, "status": "PENDING", "reason": "", "evidence": "",
        "pulled_at": now, "updated_at": now})


def delete(store, row_id):
    store.execute("DELETE FROM erp_video_requirement WHERE id=?", (row_id,))


def update(store, row_id, **changes):
    changes.setdefault("updated_at", time.time())
    store.update("erp_video_requirement", row_id, **changes)


def pending(store):
    return store.all(
        "SELECT * FROM erp_video_requirement WHERE status='PENDING' ORDER BY id")


def counts(store):
    return store.all(
        "SELECT status,count(*) AS total FROM erp_video_requirement GROUP BY status")
