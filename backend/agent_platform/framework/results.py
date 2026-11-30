"""结果与异常：framework 的唯一词表（spec §1）。

只有三种结果：Succeeded / Failed / NeedsReview。没有 BLOCKED、WAITING、UNKNOWN：
队列不表达"等"，等待由明细状态 QUEUED + wait 原因表达。
"""
from __future__ import annotations

from dataclasses import dataclass
import ssl
import urllib.error

from ..connectors.cdp import (CDPNetworkError, CDPPortUnavailable, CDPSessionUnavailable,
                              CDPTimeout)
from ..connectors.errors import NoRunningWindow
from ..connectors.lingxing import LingxingRateLimited
from .deadline import rate_limit_retry_seconds

__all__ = [
    "Failed",
    "Item",
    "NeedsReview",
    "RateLimited",
    "ResourceUnavailable",
    "Result",
    "Succeeded",
    "Transient",
    "WindowNotReady",
    "classify",
    "is_transient",
]


@dataclass(frozen=True)
class Succeeded:
    """业务已完成；outcome 是业务层结果词（如 REMOVED），状态与重试不随它变。"""

    evidence: str = ""
    outcome: str = ""


@dataclass(frozen=True)
class Failed:
    """业务失败：不需要人判断，重跑也可能再失败，但原因明确。"""

    reason: str
    evidence: str = ""
    outcome: str = ""


@dataclass(frozen=True)
class NeedsReview:
    """业务结果需要人看：例如已提交但状态未知。"""

    reason: str
    evidence: str = ""
    outcome: str = ""


@dataclass(frozen=True)
class Item:
    """拉取得到的一条业务明细；员工只拿这个，不碰队列与批次字段。"""

    business_key: str
    sid: str
    payload: dict


Result = Succeeded | Failed | NeedsReview


class WindowNotReady(Exception):
    """窗口/登录没搞定：员工运行中抛出时计入 8 次自动重试预算；claim 借不到窗口时原地等待，不产生批次。"""


class Transient(Exception):
    """临时故障：由 ctx.call 当场重试 3 次，失败直接结算，不再回队尾；写操作已提交时不重试。"""


class RateLimited(Exception):
    """外部限流：不做秒级重试；runner 回队尾，next_at 用调用方给的 retry_after。"""

    def __init__(self, reason: str, retry_after: float) -> None:
        super().__init__(reason)
        self.reason = reason
        self.retry_after = float(retry_after)


class ResourceUnavailable(BaseException):
    """外部资源（额度、账号）暂时不可用。

    故意不继承 Exception：员工层 `except Exception` 只处理业务失败，不能把
    “额度用完”吞成 Failed；runner 显式捕获它，回队尾（RESOURCE）并暂停员工。
    """

    def __init__(self, resource: str, reason: str) -> None:
        super().__init__(reason)
        self.resource = resource
        self.reason = reason


TRANSIENT_TYPES = (
    TimeoutError,
    ConnectionError,
    ssl.SSLError,
    urllib.error.URLError,
    CDPNetworkError,
    CDPTimeout,
)

# 429 只在“普通限流”时算临时故障；额度类 429 由 tools 层先转成 ResourceUnavailable。
TRANSIENT_STATUSES = (429, 502, 503, 504)


def is_transient(exc: BaseException) -> bool:
    """固定清单之外一律 False：不做前缀猜测，也不看异常文本。"""
    if isinstance(exc, LingxingRateLimited):
        # 领星限流不是当场重试类：classify 会转成 RateLimited，按 retry_after 回队尾。
        return False
    if isinstance(exc, TRANSIENT_TYPES):
        return True
    return getattr(exc, "status", None) in TRANSIENT_STATUSES


WINDOW_TYPES = (NoRunningWindow, CDPPortUnavailable, CDPSessionUnavailable)


def classify(exc: BaseException) -> WindowNotReady | Transient | RateLimited | None:
    """沿 __cause__/__context__ 链按类型分类，窗口/登录优先于网络/超时。

    不按类型名或异常文本猜；调试端口不可用、没有运行中的窗口、页面要求重新登录
    都由连接器抛专门子类。领星限流（LingxingRateLimited）转成 RateLimited，
    等待时长取 runtime.timing 的 429 回队尾间隔。返回 None 表示不是回队尾类异常，
    由调用方按原异常处理。
    """
    if isinstance(exc, WindowNotReady):
        return exc
    if isinstance(exc, Transient):
        return exc
    if isinstance(exc, RateLimited):
        return exc
    pending = [exc]
    seen: set[int] = set()
    transient = None
    while pending:
        current = pending.pop(0)
        if current is None or id(current) in seen:
            continue
        seen.add(id(current))
        if isinstance(current, WINDOW_TYPES):
            return WindowNotReady(str(current))
        if isinstance(current, LingxingRateLimited):
            return RateLimited(str(current), rate_limit_retry_seconds())
        if transient is None and (isinstance(current, TRANSIENT_TYPES) or
                                  getattr(current, "status", None) in TRANSIENT_STATUSES):
            transient = current
        for linked in (current.__cause__, current.__context__):
            if linked is not None:
                pending.append(linked)
    return Transient(str(transient)) if transient is not None else None
