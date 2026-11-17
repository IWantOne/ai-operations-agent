"""自动任务总开关：停用时只跳过定时触发，手动运行和已有执行不受影响。"""
import json

from ..logs.writer import LogWriter

DEFAULTS = {"auto": True}


class SchedulerSettings:
    def __init__(self, store):
        self.store = store
        self.log = LogWriter(store, "system_log")

    def read(self):
        row = self.store.one("SELECT value FROM platform_setting WHERE key='scheduler.auto'")
        saved = json.loads(row["value"]) if row else {}
        return {**DEFAULTS, **{key: value for key, value in saved.items() if key in DEFAULTS}}

    def save(self, values):
        auto = values.get("auto", self.read()["auto"])
        if type(auto) is not bool:
            raise ValueError("自动任务开关必须是布尔值")
        result = {"auto": auto}
        with self.store.transaction():
            self.store.execute("INSERT INTO platform_setting (key,value) VALUES ('scheduler.auto',?) "
                               "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
                               (json.dumps(result),))
            self.log.write("scheduler_settings_saved", result)
        return result
