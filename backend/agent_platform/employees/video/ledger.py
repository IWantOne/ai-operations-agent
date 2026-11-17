"""九镜台账：每镜单独记首帧与分镜，缺哪镜补哪镜。

一镜算不算做完只看落盘物证（文件存在 + 哈希与台账一致），不看回执自述。
"""
import time

FRAME = "frame"
CLIP = "clip"


def ensure(store):
    store.execute(
        "CREATE TABLE IF NOT EXISTS video_shot ("
        "task_id INTEGER NOT NULL, scene_no INTEGER NOT NULL, "
        "frame_state TEXT NOT NULL DEFAULT 'MISSING', frame_path TEXT NOT NULL DEFAULT '', "
        "frame_sha256 TEXT NOT NULL DEFAULT '', clip_state TEXT NOT NULL DEFAULT 'MISSING', "
        "clip_path TEXT NOT NULL DEFAULT '', clip_sha256 TEXT NOT NULL DEFAULT '', "
        "attempts INTEGER NOT NULL DEFAULT 0, last_error TEXT NOT NULL DEFAULT '', "
        "updated_at DOUBLE PRECISION NOT NULL, PRIMARY KEY (task_id, scene_no))")


def rows(store, task_id):
    return {int(row["scene_no"]): row
            for row in store.all("SELECT * FROM video_shot WHERE task_id=? ORDER BY scene_no", (task_id,))}


def settle(store, task_id, scene_no, kind, state, path="", sha256="", error=""):
    ensure(store)
    now = time.time()
    column = "frame" if kind == FRAME else "clip"
    store.execute(
        f"INSERT INTO video_shot (task_id,scene_no,{column}_state,{column}_path,{column}_sha256,updated_at) "
        f"VALUES (?,?,?,?,?,?) ON CONFLICT(task_id,scene_no) DO UPDATE SET "
        f"{column}_state=excluded.{column}_state,{column}_path=excluded.{column}_path,"
        f"{column}_sha256=excluded.{column}_sha256,last_error=?,updated_at=excluded.updated_at",
        (task_id, scene_no, state, path, sha256, now, error))


def fail(store, task_id, scene_no, kind, error):
    ensure(store)
    column = "frame" if kind == FRAME else "clip"
    store.execute(
        f"INSERT INTO video_shot (task_id,scene_no,{column}_state,attempts,last_error,updated_at) "
        f"VALUES (?,?,'FAILED',1,?,?) ON CONFLICT(task_id,scene_no) DO UPDATE SET "
        f"{column}_state='FAILED',attempts=video_shot.attempts+1,last_error=excluded.last_error,"
        f"updated_at=excluded.updated_at",
        (task_id, scene_no, error, time.time()))


def missing(store, task_id, kind, total=9):
    column = "frame" if kind == FRAME else "clip"
    done = {no for no, row in rows(store, task_id).items()
            if row[f"{column}_state"] == "DONE" and row[f"{column}_path"]}
    return [no for no in range(1, total + 1) if no not in done]


def complete(store, task_id, kind, total=9):
    return not missing(store, task_id, kind, total)
