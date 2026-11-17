"""The only automatic replay decision and shared budget debit.

失败重试按指数退避排期：base × 2^(已重试次数-1)，不超过 retry_max_delay_seconds。
只有明确声明 restart_safe 的操作才会进入重试，未声明的失败直接终结。
"""
import json


def reserve_retry(store, request, status, *, safe, now):
    if status != "FAILED" or not safe:
        return None
    budget_id = request["budget_id"]
    changed = store.execute("UPDATE retry_budget SET used=used+1 WHERE id=? AND used<retry_limit", (budget_id,))
    if not changed:
        return None
    policy = json.loads(request["policy"])
    used = store.one("SELECT used FROM retry_budget WHERE id=?", (budget_id,))["used"]
    base = float(policy.get("retry_delay_seconds", 1))
    cap = float(policy.get("retry_max_delay_seconds", base))
    return now + min(cap, base * 2 ** (used - 1))
