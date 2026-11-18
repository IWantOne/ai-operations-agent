"""FBA 成本管控员：拉取任务核查候选，处理阶段按单条明细运行。"""
from .audit import register as register_audit
from .item import register as register_item
from .readback import register as register_readback
from .submit import register as register_submit


def register(manager):
    register_audit(manager)
    register_submit(manager)
    register_readback(manager)
    register_item(manager)
