"""差评员工：拉取任务同步台账并通知处理阶段；处理阶段按条运行 item。"""
from .item import register as register_item
from .sync import register as register_sync


def register(manager):
    register_sync(manager)
    register_item(manager)
