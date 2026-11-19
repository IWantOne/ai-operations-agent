"""ERP 重新打开需求或新一轮开始时，清掉该工作目录的旧物证。"""
import shutil

from . import artifacts, repository


def reset(store, task_id, asin, site):
    task_ids = repository.clear_work(store, task_id, asin, site)
    for old in task_ids:
        shutil.rmtree(artifacts.BASE / str(old), ignore_errors=True)
    return task_id
