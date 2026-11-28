"""本次明细的截止点：工具据此把长调用切成可回队尾的段。"""
from contextvars import ContextVar

DETAIL_DEADLINE = ContextVar("detail_deadline", default=None)
DETAIL_RESERVE = ContextVar("detail_reserve", default=120.0)
RATE_LIMIT_RETRY = ContextVar("rate_limit_retry", default=300.0)


def remaining_seconds(now):
    """剩余可用秒数；已扣掉回队尾/收尾的保留量。"""
    deadline = DETAIL_DEADLINE.get()
    if deadline is None:
        return None
    return max(0.0, deadline - now - DETAIL_RESERVE.get())


def rate_limit_retry_seconds():
    return float(RATE_LIMIT_RETRY.get())
