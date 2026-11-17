"""窗口显示方式：默认有头；无头由操作者显式开启，亚马逊可能因此要求重新登录。"""
import json

from ..logs.writer import LogWriter

DEFAULTS = {"headless": False}


class WindowSettings:
    def __init__(self, store):
        self.store = store
        self.log = LogWriter(store, "system_log")

    def read(self):
        row = self.store.one("SELECT value FROM platform_setting WHERE key='windows.display'")
        saved = json.loads(row["value"]) if row else {}
        return {**DEFAULTS, **{key: value for key, value in saved.items() if key in DEFAULTS}}

    def save(self, values):
        headless = values.get("headless", self.read()["headless"])
        if type(headless) is not bool:
            raise ValueError("无头模式开关必须是布尔值")
        result = {"headless": headless}
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES ('windows.display',?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (json.dumps(result),))
            self.log.write("window_settings_saved", result)
        return result
