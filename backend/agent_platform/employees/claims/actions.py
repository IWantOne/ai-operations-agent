"""索赔业务动作：把一条受阻索赔放回队列并立即跑一次核验。"""
from . import repository


def retry(manager, values):
    claim_id = int(values["id"])
    claim = repository.by_id(manager, claim_id)
    if claim is None:
        raise ValueError("索赔记录不存在")
    if claim["step"] != "BLOCKED":
        raise ValueError("只有受阻的索赔可以重新排队")
    task_id = int(values.get("task_id") or 0)
    task = manager.store.one("SELECT id,handler FROM task_info WHERE id=?", (task_id,))
    if task is None or task["handler"] != "claims.process":
        raise ValueError("没有找到索赔处理任务")
    repository.requeue(manager, claim_id)
    return {"request_id": manager.submit(task["id"], operation_key=values["operation_key"],
                                         input_data={"claim_id": claim_id, "limit": 1})}
