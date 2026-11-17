"""ERP 把需求放回未开始时，清掉该工作目录的全部旧物证。"""
import shutil

from . import artifacts, repository


def reset(manager, values):
    task_id = artifacts.work_id(values.get("store_sid") or values.get("sid"),
                                values["asin"], values["site"], values.get("video_type"))
    task_ids = repository.clear_work(manager, task_id, values["asin"], values["site"])
    for old in task_ids:
        shutil.rmtree(artifacts.BASE / str(old), ignore_errors=True)
    return task_id
