"""差评员工：同步与处理两个任务，分别在 sync.py 和 process.py 里实现。

处理出一条结果就立刻写回智易飞（delivery.py），不再有独立的回传任务和定时。
任务详情按任务区分：处理看逐条差评明细，同步只看每批的拉取结论。
"""
from ..history import recent
from .actions import retry
from .detail import detail
from .process import register as register_process
from .sync import register as register_sync


def register(manager):
    register_sync(manager)
    register_process(manager)
    manager.register_action("retry_case", retry)
    manager.register_detail("feedback.process", detail, "cases")
    manager.register_detail("feedback.pull", recent, "runs")
