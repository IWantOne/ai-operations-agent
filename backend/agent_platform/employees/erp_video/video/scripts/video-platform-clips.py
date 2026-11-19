"""把平台上已经生成的九镜分镜取回本地。

分镜是在亚马逊 Creative Studio 里生成的，产物存在对方 asset store 里。旧流程只在最后
导出一次成片，单镜一个都没落回本地；那次导出没成、或者工作目录被换掉，这一轮的产出
就只剩平台那份，只能靠人去补。回执里的 project.scene_collection.scene_store 逐镜记着
选中的那段视频，按它取回即可——数据一直是齐的，缺的只是取回这一步。

只读：只调 download / download-chunk 取字节，不提交、不渲染、不新建会话。
"""

import argparse
import base64
import importlib.util
import json
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_bridge import run as page_run

POLL_TRIES = 60
POLL_SECONDS = 2


def load_module(name, path):
    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("SKILL_MODULE_MISSING:" + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def chosen_clips(receipts):
    """每一镜在平台上选中的那段视频。本地有没有是另一回事，这里只回答"平台有没有"。"""
    found = {}
    for receipt in receipts:
        project = (receipt or {}).get("project") or {}
        scenes = ((project.get("scene_collection") or {}).get("scene_store")) or {}
        for scene in scenes.values():
            if not isinstance(scene, dict):
                continue
            slot = scene.get("slot_index")
            videos = ((scene.get("chosen_assets") or {}).get("Video")) or []
            picked = videos[0].get("id") if videos and isinstance(videos[0], dict) else ""
            if isinstance(slot, int) and 1 <= slot <= 9 and picked:
                found.setdefault(slot, picked)
    return found


def settled(execute, config, asset_id):
    """download 第一次只是发起取数，之后要反复问到 COMPLETE；只问一次就判未就绪永远取不回来。"""
    for _ in range(POLL_TRIES):
        transfer = execute(config, {"action": "download", "assetId": asset_id}, None)
        state = transfer.get("state")
        if state == "COMPLETE":
            return transfer
        if state == "UNKNOWN":
            raise RuntimeError("TRANSFER_UNKNOWN:" + str(transfer.get("error")))
        time.sleep(POLL_SECONDS)
    raise RuntimeError("TRANSFER_TIMEOUT")


def write_chunks(execute, config, asset_id, size, destination):
    partial = destination.with_suffix(".part")
    with partial.open("wb") as handle:
        offset = 0
        while offset < size:
            chunk = execute(
                config, {"action": "download-chunk", "assetId": asset_id, "offset": offset}, None
            )
            data = base64.b64decode(chunk.get("data") or "", validate=True)
            if chunk.get("offset") != offset or chunk.get("size") != size or not data:
                raise RuntimeError("CHUNK_MISMATCH:%d" % offset)
            handle.write(data)
            offset += len(data)
    # 第 4-8 字节是 ISO 基础媒体的 ftyp；不是 mp4 就不是这一镜。
    with partial.open("rb") as handle:
        box = handle.read(12)
    if box[4:8] != b"ftyp":
        partial.unlink()
        raise RuntimeError("NOT_MP4")
    partial.replace(destination)


def resolve_target(config, skill):
    try:
        sys.path.insert(0, str(skill))
        return load_module("creative_target", skill / "creative_target.py").resolve(
            config["debugPort"]
        )
    except Exception:  # noqa: BLE001
        return {}


def open_agent_page(config, api, skill):
    """新开的窗口停在 about:blank，页面上没有会话状态，直接下载只会失败。

    绑定里的 target 也可能已经随窗口重建作废，所以以当前活动页为准；它不在 Creative
    Studio 上就先导航过去再解析一次。
    """
    target = resolve_target(config, skill)
    if "creative-studio" in str(target.get("url") or ""):
        return target.get("targetId") or config.get("targetId") or ""
    agent = api.agent_url(config)
    if not agent:
        return target.get("targetId") or config.get("targetId") or ""
    try:
        page_run(config, ["page", "visit", "--store-id", config["storeId"], "--url", agent])
    except Exception:  # noqa: BLE001
        pass
    # 会话页是单页应用，等它把聊天气泡和项目状态拉起来再解析。
    time.sleep(8)
    return resolve_target(config, skill).get("targetId") or config.get("targetId") or ""


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--receipt", type=Path, action="append", default=[])
    parser.add_argument("--assets", type=Path, required=True)
    parser.add_argument("--skill", type=Path, required=True)
    parser.add_argument("--scenes", default="")
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()

    outcome = {
        "state": "SKIPPED",
        "available": [],
        "fetched": [],
        "existing": [],
        "failed": {},
        "reason": "",
    }
    try:
        try:
            sys.stdout.reconfigure(encoding="utf-8", errors="replace")
            sys.stderr.reconfigure(encoding="utf-8", errors="replace")
        except Exception:  # noqa: BLE001
            pass

        wanted = {int(n) for n in args.scenes.split(",") if n.strip().isdigit()}
        receipts = []
        for path in args.receipt:
            try:
                receipts.append(json.loads(path.read_text(encoding="utf-8")))
            except (OSError, ValueError):
                continue
        available = chosen_clips(receipts)
        outcome["available"] = sorted(available)
        if not available:
            outcome["reason"] = "PLATFORM_ASSETS_UNREADABLE"
            return outcome

        config = json.loads(args.config.read_text(encoding="utf-8"))
        skill = args.skill
        api = load_module("creative_session_api", skill / "creative_session_api.py")
        config["targetId"] = open_agent_page(config, api, skill)
        if not config["targetId"]:
            outcome["reason"] = "TARGET_UNRESOLVED"
            return outcome

        args.assets.mkdir(parents=True, exist_ok=True)
        for scene in sorted(available):
            if wanted and scene not in wanted:
                continue
            destination = args.assets / ("scene%02d.mp4" % scene)
            if destination.is_file() and destination.stat().st_size > 128:
                outcome["existing"].append(scene)
                continue
            try:
                transfer = settled(api.execute, config, available[scene])
                size = transfer.get("size")
                if not isinstance(size, int) or size < 128:
                    raise RuntimeError("SIZE_INVALID:%r" % size)
                write_chunks(api.execute, config, available[scene], size, destination)
                outcome["fetched"].append(scene)
            except Exception as failure:  # noqa: BLE001
                outcome["failed"][str(scene)] = str(failure)
        outcome["state"] = "DONE"
        return outcome
    except Exception as failure:  # noqa: BLE001
        outcome["state"] = "FAILED"
        outcome["reason"] = str(failure)
        return outcome
    finally:
        args.result.parent.mkdir(parents=True, exist_ok=True)
        args.result.write_text(json.dumps(outcome, ensure_ascii=False, indent=2), encoding="utf-8")


if __name__ == "__main__":
    main()
