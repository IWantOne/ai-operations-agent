"""process 的 claim + submit 桥：只领条目、提交执行请求、关联 request id。"""
import json

from .repository import attach, claim


def claim_and_submit(manager, ctx, employee_key, limit=3):
    items = claim(manager, employee_key, int(limit))
    pairs = []
    for item in items:
        request_id = manager.submit_work(
            "work_item.run",
            {"employee_key": str(item["employee_key"]), "item_id": int(item["id"]),
             "business_key": str(item["business_key"]), "payload": item["payload"]},
            parent_attempt_id=ctx.attempt_id,
            execution_id=ctx.id,
        )
        attach(manager, item["id"], request_id)
        pairs.append((item["id"], request_id))
    return pairs
