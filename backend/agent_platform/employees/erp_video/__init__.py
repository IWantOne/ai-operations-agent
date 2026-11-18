"""摄影员工：拉取任务同步需求，处理阶段按单条明细生成成片。"""
from ..video import pipeline as video_pipeline
from .item import register as register_item
from .pull import register as register_pull
from .report import register as register_report


def register(manager):
    register_pull(manager)
    register_report(manager)
    register_item(manager)
    video_pipeline.register(manager)
