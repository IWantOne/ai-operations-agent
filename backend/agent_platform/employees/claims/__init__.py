"""索赔数字员工：拉取任务同步收件箱，处理阶段按单条明细运行。"""
from .check import register as register_check
from .item import register as register_item
from .report import register as register_report
from .submit import register as register_submit
from .sync import register as register_sync


def register(manager):
    register_sync(manager)
    register_check(manager)
    register_submit(manager)
    register_report(manager)
    register_item(manager)
