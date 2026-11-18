"""Operator-controlled durations. Values are seconds; scheduling loops are internal."""
import json
import math

from ..logs.writer import LogWriter


DEFAULTS = {
    "discovery_scan_seconds": 15,
    "discovery_probe_seconds": 2,
    "shutdown_wait_seconds": 60,
    "shutdown_timeout_action": "wait",
    "task_timeout_seconds": 3600,
    "window_lease_seconds": 3600,
    "retry_delay_seconds": 1,
    "retry_max_delay_seconds": 60,
    "cli_timeout_seconds": 60,
    "webdriver_timeout_seconds": 45,
    "codex_timeout_seconds": 900,
    "erp_timeout_seconds": 30,
    "erp_upload_timeout_seconds": 180,
    "video_reopen_after_seconds": 600,
    "claim_submit_readback_seconds": 18,
    "claim_blocked_retry_seconds": 900,
    "claim_text_retry_seconds": 21600,
    "fba_readback_wait_seconds": 60,
    "fba_report_download_seconds": 120,
    "fba_current_cost_max_age_seconds": 600,
    "fba_cost_source_max_age_seconds": 86400,
    "video_generation_wait_seconds": 3600,
    "integration_timeout_seconds": 30,
    "browser_timeout_seconds": 30,
    "window_open_confirm_seconds": 15,
    "login_wait_seconds": 40,
    "api_action_timeout_seconds": 60,
    # 明细回队尾后的再次尝试等待；明细单次运行时限，超时按失败结算。
    "detail_requeue_seconds": 5,
    "detail_timeout_seconds": 14400,
}
RANGES = {
    "discovery_scan_seconds": (1, 300), "discovery_probe_seconds": (0.1, 60),
    "shutdown_wait_seconds": (1, 86400), "task_timeout_seconds": (1, 604800),
    "window_lease_seconds": (1, 604800), "retry_delay_seconds": (0.1, 86400),
    "retry_max_delay_seconds": (0.1, 86400),
    "api_action_timeout_seconds": (1, 86400),
    "cli_timeout_seconds": (1, 3600), "webdriver_timeout_seconds": (1, 3600),
    "codex_timeout_seconds": (1, 86400),
    "erp_timeout_seconds": (1, 600),
    "erp_upload_timeout_seconds": (10, 1800),
    "video_reopen_after_seconds": (60, 604800),
    "claim_submit_readback_seconds": (3, 300),
    "claim_blocked_retry_seconds": (60, 86400),
    "claim_text_retry_seconds": (3600, 604800),
    "fba_readback_wait_seconds": (0, 600),
    "fba_report_download_seconds": (10, 600),
    "fba_current_cost_max_age_seconds": (60, 86400),
    "fba_cost_source_max_age_seconds": (60, 604800),
    "video_generation_wait_seconds": (60, 7200),
    "integration_timeout_seconds": (1, 600),
    "browser_timeout_seconds": (1, 600),
    "window_open_confirm_seconds": (1, 120),
    "login_wait_seconds": (5, 120),
    "detail_requeue_seconds": (1, 3600),
    "detail_timeout_seconds": (60, 86400),
}


class TimingSettings:
    def __init__(self, store):
        self.store = store
        self.log = LogWriter(store, "system_log")

    def read(self):
        row = self.store.one("SELECT value FROM platform_setting WHERE key='runtime.timing'")
        return {**DEFAULTS, **(json.loads(row["value"]) if row else {})}

    def save(self, values):
        settings = {key: values.get(key) for key in DEFAULTS}
        for key, (minimum, maximum) in RANGES.items():
            value = settings[key]
            if type(value) not in (int, float) or not math.isfinite(value) or not minimum <= value <= maximum:
                raise ValueError(f"{key} 必须为 {minimum}–{maximum} 秒之间的有限数值")
        if settings["shutdown_timeout_action"] not in ("wait", "cancel"):
            raise ValueError("等待到期后仅可选择继续等待或取消运行中的任务")
        if settings["retry_max_delay_seconds"] < settings["retry_delay_seconds"]:
            raise ValueError("失败重试最长间隔不能小于基础间隔")
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES ('runtime.timing',?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value", (json.dumps(settings),))
            self.log.write("timing_settings_saved", settings)
        return settings
