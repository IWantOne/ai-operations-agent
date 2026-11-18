"""处理阶段泵：按全局并发与同店串行领取待跑明细，提交 detail.run。

它不是任务、没有定时、不写明细结果；领取失败只把明细放回队尾。
"""
from ..logs.errors import exception_details
from . import repository


def tick(manager):
    """一拍领取；返回本次提交的明细数量。"""
    if not getattr(manager, "recovered", True) or not manager.accepting or manager.draining:
        return 0
    capacity = int(manager.queue_settings.read()["detail_concurrency"])
    running = repository.running(manager)
    free = capacity - len(running)
    if free <= 0:
        return 0
    busy_shops = {row["shop_id"] for row in running if row["shop_id"]}
    started = 0
    for detail in repository.due(manager):
        if free <= 0:
            break
        try:
            shop_id = manager.pool.shop_for(detail["sid"])
        except Exception as exc:
            repository.requeue_detail(
                manager, detail["id"], f"店铺 sid 解析失败：{exception_details(exc)['error']}")
            continue
        if shop_id in busy_shops:
            continue
        claim = None
        try:
            claim = repository.start(manager, detail["id"], shop_id)
            manager.submit_work("detail.run", {
                "detail_id": claim["detail_id"], "run_id": claim["run_id"],
                "employee_key": claim["employee_key"], "business_key": claim["business_key"],
                "label": claim["label"], "sid": claim["sid"], "payload": claim["payload"],
            }, task_id=None, retry_limit=0, policy=manager.timing_settings.read())
        except Exception as exc:
            reason = f"提交处理执行失败：{exception_details(exc)['error']}"
            if claim is None:
                repository.requeue_detail(manager, detail["id"], reason)
            else:
                repository.abort(manager, claim["run_id"], reason)
            continue
        busy_shops.add(shop_id)
        free -= 1
        started += 1
    return started
