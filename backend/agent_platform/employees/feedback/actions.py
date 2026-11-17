"""差评业务动作：把需人工或待处理的差评重新排队，并立即处理一条。"""
from . import repository


def retry(manager, values):
    case_id = int(values["id"])
    case = repository.by_id(manager, case_id)
    if case is None:
        raise ValueError("差评记录不存在")
    if case["status"] not in {"MANUAL", "NEW"}:
        raise ValueError("只有需人工或待处理的差评可以重试")
    task_id = int(values.get("task_id") or 0)
    task = manager.store.one("SELECT id,handler FROM task_info WHERE id=?", (task_id,))
    if task is None or task["handler"] != "feedback.process":
        raise ValueError("没有找到差评处理任务")
    repository.requeue(manager, case_id)
    return {"request_id": manager.submit(task["id"], operation_key=values["operation_key"],
                                         input_data={"case_id": case_id, "limit": 1})}
