"""任务明细的统一形状。员工只能提供数据，不能自造前端协议。"""


def _text(value, label):
    if not isinstance(value, str):
        raise ValueError(f"任务明细的 {label} 必须是文本")


def _table(columns):
    if not isinstance(columns, list) or not columns:
        raise ValueError("任务明细至少需要一列")
    keys = set()
    for column in columns:
        if not isinstance(column, dict):
            raise ValueError("任务明细的列必须是对象")
        _text(column.get("key"), "列 key")
        _text(column.get("label"), "列 label")
        if not column["key"] or column["key"] in keys:
            raise ValueError("任务明细的列 key 不能为空或重复")
        keys.add(column["key"])
    return keys


def _status(value, keys, label):
    if not isinstance(value, dict):
        raise ValueError(f"任务明细的 {label} 必须是对象")
    if value.get("key") not in keys:
        raise ValueError(f"任务明细的 {label}.key 必须是已声明的列")
    if not isinstance(value.get("labels"), dict) or not isinstance(value.get("tones"), dict):
        raise ValueError(f"任务明细的 {label} 需要 labels 和 tones")


def validate(detail, kind):
    """Return the detail after checking the fields the page relies on."""
    if not isinstance(detail, dict):
        raise ValueError("任务明细必须是对象")
    if detail.get("kind") != kind:
        raise ValueError(f"任务明细类型与登记不一致：{detail.get('kind')!r} != {kind!r}")
    _text(detail.get("title"), "title")
    _text(detail.get("summary"), "summary")
    keys = _table(detail.get("columns"))
    _status(detail.get("status"), keys, "status")
    if not isinstance(detail.get("rows"), list):
        raise ValueError("任务明细的 rows 必须是数组")
    for row in detail["rows"]:
        if not isinstance(row, dict) or "id" not in row:
            raise ValueError("任务明细的每行必须是带 id 的对象")
    completed = detail.get("completed", [])
    if not isinstance(completed, list) or any(not isinstance(item, str) for item in completed):
        raise ValueError("任务明细的 completed 必须是文本数组")
    for key in ("action", "row_action"):
        action = detail.get(key)
        if action is not None and (not isinstance(action, dict)
                                   or not isinstance(action.get("name"), str)
                                   or not isinstance(action.get("label"), str)):
            raise ValueError(f"任务明细的 {key} 需要 name 和 label")
    run_status = detail.get("run_status")
    if run_status is not None:
        _status(run_status, keys, "run_status")
    return detail
