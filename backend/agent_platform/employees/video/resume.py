"""续做：库里已有该 ASIN+站点的九镜脚本和首帧时，直接从提交开始。

只认已经落库的物证（video_storyboard + video_asset），不重新写脚本、不重新出图。
"""
import json
import re

from . import artifacts, ledger, rules

LABEL = re.compile(r"(Scene|Start|Action|Camera|End|Preserve)\s*:\s*", re.I)


def parse(script):
    fields = {}
    parts = LABEL.split(script)
    for index in range(1, len(parts) - 1, 2):
        fields[parts[index].lower()] = parts[index + 1].strip()
    return fields


def source_task(manager, asin, site):
    row = manager.store.one(
        "SELECT task_id FROM video_asset WHERE asin=? AND site=? AND kind='frame' "
        "GROUP BY task_id ORDER BY count(*) DESC LIMIT 1", (asin, site))
    return row["task_id"] if row else None


def load(manager, task):
    """返回 full（脚本+九帧）、frames（脚本在但帧不全）或 False（没有可复用脚本）。"""
    old = source_task(manager, task["asin"], task["site"])
    if not old:
        return False
    rows = manager.store.all(
        "SELECT scene_no, script, seconds FROM video_storyboard WHERE task_id=? ORDER BY scene_no",
        (old,))
    if len(rows) != rules.SCENES:
        return False
    scenes = []
    for row in rows:
        fields = parse(row["script"])
        if not all(fields.get(key) for key in ("start", "action", "camera", "end")):
            return False
        scenes.append({"scene": int(row["scene_no"]), "start": fields.get("start", ""),
                       "action": fields.get("action", ""), "camera": fields.get("camera", ""),
                       "end": fields.get("end", ""), "preserve": fields.get("preserve", ""),
                       "seconds": int(row["seconds"])})
    story = {"concept": "", "direction": "", "scenes": scenes}
    path = artifacts.task_dir(task["task_id"]) / "storyboard.json"
    path.write_text(json.dumps(story, ensure_ascii=False, indent=2), encoding="utf-8")
    task["storyboard"] = artifacts.relative(task["task_id"], path)
    frames = manager.store.all(
        "SELECT scene_no, content, sha256 FROM video_asset WHERE task_id=? AND kind='frame'",
        (old,))
    for row in frames:
        target = artifacts.frame_path(task["task_id"], int(row["scene_no"]))
        target.write_bytes(row["content"])
        ledger.settle(manager.store, task["task_id"], int(row["scene_no"]), ledger.FRAME, "DONE",
                      artifacts.relative(task["task_id"], target), row["sha256"])
    return "full" if len(frames) == rules.SCENES else "frames"
