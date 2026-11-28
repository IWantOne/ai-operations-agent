"""Operator-controlled durations and the framework's capacity/time limits.

Values are seconds unless the name says otherwise. ``read()`` serves tools and
employees from ``runtime.timing``; ``read_framework()`` serves the single main loop
from ``runtime.framework`` (concurrency + the four timeouts WindowPool/Runner need).
Scheduling loops and process-exit checks are internal and not here.
"""
import json
import math

from ..logs.writer import LogWriter

TIMING_KEY = "runtime.timing"
FRAMEWORK_KEY = "runtime.framework"

DEFAULTS = {
    # 紫鸟连接与页面
    "discovery_scan_seconds": 15,
    "discovery_probe_seconds": 2,
    "webdriver_timeout_seconds": 45,
    "window_open_confirm_seconds": 15,
    "browser_timeout_seconds": 30,
    # 外部接入
    "integration_timeout_seconds": 30,
    # 领星全局节流：同时最多 N 个请求（默认 1），相邻请求至少间隔 N 秒（默认 1.0）。
    "lingxing_max_concurrency": 1,
    "lingxing_min_interval_seconds": 1.0,
    "erp_timeout_seconds": 30,
    "erp_upload_timeout_seconds": 180,
    "llm_text_timeout_seconds": 900,
    "codex_timeout_seconds": 900,
    # 429 不秒级重试：回队尾至少等这么久；实际值由 codex 传给 runner。
    "codex_rate_limit_retry_seconds": 300,
    # 员工业务等待
    "login_wait_seconds": 40,
    "video_generation_wait_seconds": 3600,
    # 明细截止前留给回队尾/收尾的余量：员工把长等待切段，避免撞明细超时被强杀。
    "detail_timeout_reserve_seconds": 120,
    "video_reopen_after_seconds": 600,
    "claim_submit_readback_seconds": 18,
    "claim_blocked_retry_seconds": 900,
    "claim_text_retry_seconds": 21600,
    "fba_readback_wait_seconds": 60,
    "fba_report_download_seconds": 120,
    "fba_current_cost_max_age_seconds": 600,
    "fba_cost_source_max_age_seconds": 86400,
    # 工作台接口
    "api_action_timeout_seconds": 60,
}

# 主循环的五个值：并发上限 + 明细/借窗/租约/拉取时限。
FRAMEWORK = ("concurrency", "detail_timeout_seconds", "borrow_timeout_seconds",
             "window_lease_seconds", "pull_timeout_seconds")
FRAMEWORK_DEFAULTS = {"concurrency": 5, "detail_timeout_seconds": 2400,
                      "borrow_timeout_seconds": 300, "window_lease_seconds": 9000,
                      "pull_timeout_seconds": 1800}

# 明细自动重试总预算：员工运行中抛 WindowNotReady 与 Transient 合计最多 8 次，
# 第 8 次失败转 NEEDS_REVIEW。Transient 自己的 3 轮上限保留，先到先判。
AUTO_RETRY_LIMIT = 8

RANGES = {
    "discovery_scan_seconds": (1, 300), "discovery_probe_seconds": (0.1, 60),
    "webdriver_timeout_seconds": (1, 3600), "window_open_confirm_seconds": (1, 120),
    "browser_timeout_seconds": (1, 600),
    "integration_timeout_seconds": (1, 600), "erp_timeout_seconds": (1, 600),
    "lingxing_max_concurrency": (1, 20), "lingxing_min_interval_seconds": (0, 60),
    "erp_upload_timeout_seconds": (10, 1800),
    "llm_text_timeout_seconds": (1, 86400), "codex_timeout_seconds": (1, 86400),
    "codex_rate_limit_retry_seconds": (300, 86400),
    "login_wait_seconds": (5, 120), "video_generation_wait_seconds": (60, 7200),
    "detail_timeout_reserve_seconds": (30, 1800),
    "video_reopen_after_seconds": (60, 604800),
    "claim_submit_readback_seconds": (3, 300),
    "claim_blocked_retry_seconds": (60, 86400), "claim_text_retry_seconds": (3600, 604800),
    "fba_readback_wait_seconds": (0, 600), "fba_report_download_seconds": (10, 600),
    "fba_current_cost_max_age_seconds": (60, 86400),
    "fba_cost_source_max_age_seconds": (60, 604800),
    "api_action_timeout_seconds": (1, 86400),
    "concurrency": (1, 20), "detail_timeout_seconds": (60, 86400),
    "borrow_timeout_seconds": (10, 3600), "window_lease_seconds": (60, 604800),
    "pull_timeout_seconds": (10, 86400),
}


class TimingSettings:
    def __init__(self, store):
        self.store = store
        self.log = LogWriter(store, "system_log")

    def read(self):
        saved = self._saved(TIMING_KEY)
        return {**DEFAULTS, **{key: value for key, value in saved.items() if key in DEFAULTS}}

    def read_framework(self):
        saved = self._saved(FRAMEWORK_KEY)
        return {**FRAMEWORK_DEFAULTS,
                **{key: value for key, value in saved.items() if key in FRAMEWORK_DEFAULTS}}

    def save_framework(self, values):
        """只改并发与四个时限；明细超时 + 借窗超时必须小于租约，否则窗口会被提前回收。"""
        settings = {key: values.get(key, current) for key, current
                    in self.read_framework().items()}
        _integer(settings, "concurrency")
        for key in FRAMEWORK[1:]:
            _bounded(settings, key)
        if settings["detail_timeout_seconds"] + settings["borrow_timeout_seconds"] >= \
                settings["window_lease_seconds"]:
            raise ValueError("明细超时 + 借窗超时 必须小于租约时长")
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES (?,?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (FRAMEWORK_KEY, json.dumps(settings)))
            self.log.write("framework_settings_saved", settings)
        return settings

    def _saved(self, key):
        row = self.store.one("SELECT value FROM platform_setting WHERE key=?", (key,))
        return json.loads(row["value"]) if row else {}


def _bounded(settings, key):
    value = settings[key]
    if type(value) not in (int, float) or not math.isfinite(value):
        raise ValueError(f"{key} 必须是有限的数字")
    minimum, maximum = RANGES[key]
    if not minimum <= value <= maximum:
        raise ValueError(f"{key} 必须在 {minimum}–{maximum} 之间")


def _integer(settings, key):
    minimum, maximum = RANGES[key]
    if type(settings[key]) is not int or not minimum <= settings[key] <= maximum:
        raise ValueError(f"{key} 必须是 {minimum}–{maximum} 之间的整数")
