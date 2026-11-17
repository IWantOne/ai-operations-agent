"""产物：任务目录、文件命名、哈希与落盘。

九镜的文件只放任务自己的目录：sceneNN.png / sceneNN.mp4 / final.mp4。
路径进台账用相对任务目录的写法，换目录也能按哈希找回。
"""
import hashlib
from pathlib import Path

ROOT = Path(__file__).resolve().parents[4]
BASE = ROOT / "data" / "video"


def work_id(sid, asin, site, video_type):
    """同一 ASIN+店铺+视频类型共用一个工作目录；重置时按此 id 清素材。"""
    key = "|".join(str(value or "") for value in (sid, asin, site, video_type))
    return int(hashlib.sha256(key.encode()).hexdigest()[:12], 16)


def task_dir(task_id):
    path = BASE / str(task_id)
    path.mkdir(parents=True, exist_ok=True)
    return path


def frame_path(task_id, scene_no):
    return task_dir(task_id) / f"scene{scene_no:02d}.png"


def clip_path(task_id, scene_no):
    return task_dir(task_id) / f"scene{scene_no:02d}.mp4"


def final_path(task_id):
    return task_dir(task_id) / "final.mp4"


def digest(path):
    hasher = hashlib.sha256()
    with Path(path).open("rb") as handle:
        for chunk in iter(lambda: handle.read(1024 * 1024), b""):
            hasher.update(chunk)
    return hasher.hexdigest()


def relative(task_id, path):
    return str(Path(path).resolve().relative_to(task_dir(task_id).resolve()))


def absolute(task_id, relative_path):
    return task_dir(task_id) / relative_path
