"""process 的 claim + submit 桥：只领条目、提交执行请求、关联 request id。"""
import json

from .repository import attach, claim


def claim_and_submit(manager, ctx, employee_key, limit=3):
    items = claim(manager, employee_key, int(limit))
    pairs = []
    for item in items:
        # 每条业务条目独立一次执行：窗口租约按执行归属，不能挂在 process 执行上。
        request_id = manager.submit_work(
            "work_item.run",
            {"employee_key": str(item["employee_key"]), "item_id": int(item["id"]),
             "business_key": str(item["business_key"]), "payload": item["payload"]},
            task_id=ctx.task_id,
        )
        attach(manager, item["id"], request_id)
        pairs.append((item["id"], request_id))
    return pairs
