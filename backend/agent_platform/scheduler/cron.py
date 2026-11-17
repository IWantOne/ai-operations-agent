"""5 段定时表达式：分 时 日 月 周（本地时间）。

支持 `*`、单值、`a-b` 区间、`a,b` 列表、`*/n` 与 `a-b/n` 步长；
周字段 0/7 都表示周日。日和周都被限定时，命中其一即可（标准 cron 语义）。
"""
from datetime import datetime, timedelta

FIELDS = (("分", 0, 59), ("时", 0, 23), ("日", 1, 31), ("月", 1, 12), ("周", 0, 7))
SEARCH_DAYS = 366


def parse(expression):
    parts = str(expression or "").split()
    if len(parts) != 5:
        raise ValueError("定时表达式必须是 5 段：分 时 日 月 周，例如 0 9 * * 1-5")
    minute, hour, day, month, weekday = (
        _field(text, low, high, label) for text, (label, low, high) in zip(parts, FIELDS))
    return {
        "minute": minute, "hour": hour, "day": day, "month": month,
        "weekday": {0 if value == 7 else value for value in weekday},
        "day_any": parts[2] == "*", "weekday_any": parts[4] == "*",
    }


def _field(text, low, high, label):
    values = set()
    for chunk in text.split(","):
        if not chunk:
            raise ValueError(f"{label}字段有空项：{text}")
        step = 1
        if "/" in chunk:
            chunk, step_text = chunk.split("/", 1)
            if not step_text.isdigit() or int(step_text) <= 0:
                raise ValueError(f"{label}字段步长无效：{text}")
            step = int(step_text)
        if chunk == "*":
            start, end = low, high
        elif "-" in chunk:
            start_text, end_text = chunk.split("-", 1)
            if not start_text.isdigit() or not end_text.isdigit():
                raise ValueError(f"{label}字段区间无效：{text}")
            start, end = int(start_text), int(end_text)
        elif chunk.isdigit():
            start = int(chunk)
            end = high if step > 1 else start
        else:
            raise ValueError(f"{label}字段无法解析：{text}")
        if start < low or end > high or start > end:
            raise ValueError(f"{label}字段超出范围 {low}–{high}：{text}")
        values.update(range(start, end + 1, step))
    return values


def matches(spec, moment):
    if moment.minute not in spec["minute"] or moment.hour not in spec["hour"]:
        return False
    if moment.month not in spec["month"]:
        return False
    day = moment.day in spec["day"]
    weekday = ((moment.weekday() + 1) % 7) in spec["weekday"]
    if spec["day_any"] and spec["weekday_any"]:
        return True
    if spec["day_any"]:
        return weekday
    if spec["weekday_any"]:
        return day
    return day or weekday


def next_after(spec, start_timestamp):
    """严格晚于给定时间的下一个匹配时刻（本地时间，整分）。"""
    moment = datetime.fromtimestamp(start_timestamp).replace(second=0, microsecond=0) + timedelta(minutes=1)
    limit = moment + timedelta(days=SEARCH_DAYS)
    while moment < limit:
        if matches(spec, moment):
            return moment.timestamp()
        moment += timedelta(minutes=1)
    raise ValueError("定时表达式在一年内没有匹配时间")
