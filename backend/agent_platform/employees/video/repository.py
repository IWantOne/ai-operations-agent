"""摄影生成物证：分镜与首帧落库，供下一次续做按 ASIN+站点复用。

只写 video_storyboard / video_asset 两张表；文件本身仍由 artifacts 管理。
"""
import time

from . import ledger


def _script_text(scene):
    return "\n".join([
        f"Scene: {scene.get('scene', '')}",
        f"First-frame start: {scene.get('start', '')}",
        f"Action: {scene.get('action', '')}",
        f"Camera: {scene.get('camera', '')}",
        f"End: {scene.get('end', '')}",
        f"Preserve: {scene.get('preserve', '')}",
        f"Caption: {scene.get('caption', '')}",
    ])


def save_storyboard(store, task, story):
    store.execute("DELETE FROM video_storyboard WHERE task_id=?", (task["task_id"],))
    for scene in story.get("scenes") or []:
        store.execute(
            "INSERT INTO video_storyboard (task_id,scene_no,script,seconds) VALUES (?,?,?,?)",
            (task["task_id"], int(scene["scene"]), _script_text(scene), int(scene["seconds"])))


def save_frame(store, task, scene_no, path, sha256):
    content = path.read_bytes()
    store.execute("DELETE FROM video_asset WHERE task_id=? AND kind='frame' AND scene_no=?",
                  (task["task_id"], scene_no))
    store.execute(
        "INSERT INTO video_asset (task_id,requirement_id,asin,site,kind,scene_no,mime_type,"
        "sha256,byte_count,content,created_at) VALUES (?,?,?,?,?,?,?,?,?,?,?)",
        (task["task_id"], str(task.get("requirement_id") or ""), str(task.get("asin") or ""),
         str(task.get("site") or ""), "frame", scene_no, "image/png", sha256, len(content),
         content, time.time()))


def clear_work(manager, task_id, asin, site):
    """删掉该工作目录和该 ASIN+站点的全部分镜/首帧/台账，返回需要删文件的 task id。"""
    ledger.ensure(manager.store)
    ids = {int(task_id)}
    for row in manager.store.all(
            "SELECT DISTINCT task_id FROM video_asset WHERE asin=? AND site=?", (asin, site)):
        if str(row["task_id"]).isdigit():
            ids.add(int(row["task_id"]))
    for tid in ids:
        manager.store.execute("DELETE FROM video_storyboard WHERE task_id=?", (tid,))
        manager.store.execute("DELETE FROM video_asset WHERE task_id=?", (tid,))
        manager.store.execute("DELETE FROM video_shot WHERE task_id=?", (tid,))
    manager.store.execute("DELETE FROM video_asset WHERE asin=? AND site=?", (asin, site))
    return sorted(ids)
