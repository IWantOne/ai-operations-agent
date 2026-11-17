"""摄影需求的业务动作：只把需求放进业务条目队列。"""
from ...workqueue import enqueue


def submit_generation(manager, row_id):
    row = manager.store.one("SELECT * FROM erp_video_requirement WHERE id=?", (row_id,))
    if row is None:
        raise ValueError("摄影需求不存在")
    if row["status"] != "PENDING":
        raise ValueError("只有待生成的摄影需求可以生成")
    if not str(row["store_sid"] or "").strip():
        raise ValueError("该需求没有店铺 sid，不能申请窗口")
    identity = str(row["requirement_id"])
    return enqueue(manager, "erp_video", business_key=identity,
                   payload={"requirement_id": identity})


def dispatch(manager, values):
    """台账行动作入口：按需求编号入队。"""
    return {"item_id": submit_generation(manager, int(values["id"]))}
