"""结果与异常：framework 的唯一词表（spec §1）。

只有三种结果：Succeeded / Failed / NeedsReview。没有 BLOCKED、WAITING、UNKNOWN：
队列不表达"等"，等待由明细状态 QUEUED + wait 原因表达。
"""
from __future__ import annotations

from dataclasses import dataclass
import ssl

__all__ = [
    "Failed",
    "Item",
    "NeedsReview",
    "Result",
    "Succeeded",
    "Transient",
    "WindowNotReady",
    "is_transient",
]


@dataclass(frozen=True)
class Succeeded:
    """业务已完成。"""

    evidence: str = ""


@dataclass(frozen=True)
class Failed:
    """业务失败：不需要人判断，重跑也可能再失败，但原因明确。"""

    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class NeedsReview:
    """业务结果需要人看：例如已提交但状态未知。"""

    reason: str
    evidence: str = ""


@dataclass(frozen=True)
class Item:
    """拉取得到的一条业务明细；员工只拿这个，不碰队列与批次字段。"""

    business_key: str
    sid: str
    payload: dict


Result = Succeeded | Failed | NeedsReview


class WindowNotReady(Exception):
    """窗口/登录没搞定：回队尾，不限次数，也不扣业务 attempts。"""


class Transient(Exception):
    """临时故障：回队尾，最多 3 轮。"""


TRANSIENT_TYPES = (
    TimeoutError,
    ConnectionRefusedError,
    ConnectionResetError,
    ConnectionAbortedError,
    ssl.SSLError,
)

TRANSIENT_STATUSES = (502, 503, 504)


def is_transient(exc: BaseException) -> bool:
    """固定清单之外一律 False：不做前缀猜测，也不看异常文本。"""
    if isinstance(exc, TRANSIENT_TYPES):
        return True
    return getattr(exc, "status", None) in TRANSIENT_STATUSES
