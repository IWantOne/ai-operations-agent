"""摄影员工：拉取需求 + 生成（生成链路最后一步直接回传）。"""
from ..video import pipeline as video_pipeline
from .actions import dispatch
from .detail import detail
from .process import register as register_process
from .pull import register as register_pull
from .report import register as register_report


def register(manager):
    register_pull(manager)
    register_process(manager)
    register_report(manager)
    video_pipeline.register(manager)
    manager.register_action("generate_video", dispatch)
    manager.register_detail("erp_video.pull", detail, "cases")
    manager.register_detail("erp_video.process", detail, "cases")
