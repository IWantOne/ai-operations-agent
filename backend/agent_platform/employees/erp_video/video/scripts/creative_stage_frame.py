"""Transfer an approved PNG through bounded CLI chunks, without page controls."""

import base64
import hashlib
from pathlib import Path

CHUNK_RETRIES = 5


def ready(config, execute, wait_ms=15000):
    """The studio shell must be past its own reloads before minutes of chunks are pushed
    into it; a reload mid-transfer drops the whole frame buffer. One wait stays below the CLI
    script timeout, and the adapter retries the reads that follow a navigation."""
    return bool(
        execute(config, {"action": "await-ready", "waitMs": wait_ms}, None).get("ready")
    )


def stage_frame(config, request, output, execute):
    scene = request["scene"]
    approved = next(
        (item for item in config.get("approvedFrames", []) if item["scene"] == scene), None
    )
    if not approved or approved.get("frameStatus") != "PASS":
        raise ValueError("CREATIVE_APPROVED_FRAME_REQUIRED")
    data = Path(approved["path"]).read_bytes()
    if (
        not 128 <= len(data) <= 15 * 1024 * 1024
        or data[:8] != b"\x89PNG\r\n\x1a\n"
        or hashlib.sha256(data).hexdigest() != approved["sha256"]
    ):
        raise ValueError("CREATIVE_FRAME_HASH_OR_TYPE_INVALID")
    status = execute(config, {"action": "frame-status", "scene": scene}, None)
    offset = status.get("size", 0)
    if not offset and request.get("probe", True) and not ready(config, execute):
        raise ValueError("CREATIVE_SDK_NOT_READY")
    if (
        status.get("assetId")
        or offset > len(data)
        or (offset and status.get("sha256") != approved["sha256"])
    ):
        raise ValueError("CREATIVE_FRAME_STAGE_CONFLICT")
    total = len(data)
    failures = 0
    while offset < total:
        chunk = data[offset : offset + 12288]
        expected = offset + len(chunk)
        try:
            response = execute(
                config,
                {
                    "action": "stage-frame",
                    "scene": scene,
                    "sha256": approved["sha256"],
                    "offset": offset,
                    "data": base64.b64encode(chunk).decode("ascii"),
                },
                output,
            )
        except Exception as dropped:
            # Nine frames cost thousands of CLI round trips; one dropped call used to
            # discard every chunk already staged for this frame. The page keeps its own
            # buffer, so ask it where it stopped and continue from there.
            failures += 1
            if failures > CHUNK_RETRIES:
                raise
            offset = _resume_offset(config, execute, scene, approved["sha256"], total, dropped)
            continue
        if response.get("size") != expected:
            raise ValueError("CREATIVE_FRAME_STAGE_SIZE_MISMATCH")
        offset = expected
        failures = 0
    return {"state": "STAGED", "scene": scene, "size": offset, "sha256": approved["sha256"]}


def _resume_offset(config, execute, scene, approved_sha256, total, dropped):
    """Read the page's own staged offset after a dropped call; never guess it."""
    try:
        status = execute(config, {"action": "frame-status", "scene": scene}, None)
        offset = int(status.get("size") or 0)
    except Exception:
        raise dropped
    if status.get("assetId") or offset > total:
        raise ValueError("CREATIVE_FRAME_STAGE_CONFLICT")
    if offset and status.get("sha256") != approved_sha256:
        raise ValueError("CREATIVE_FRAME_STAGE_CONFLICT")
    return offset


def stage_all_frames(config, request, output, execute):
    """Stage every approved frame, several scenes at once. One 3 MB frame costs about two
    hundred twelve-kilobyte CLI round trips, so the transfer time is the round trips, not the
    bytes; overlapping distinct scenes removes most of that wait. Each scene keeps its own
    buffer and offset, so a scene never waits on another scene's receipt."""
    from concurrent.futures import ThreadPoolExecutor

    scenes = [frame["scene"] for frame in config.get("approvedFrames", [])]
    if len(scenes) != 9 or len(set(scenes)) != 9:
        raise ValueError("CREATIVE_APPROVED_FRAME_REQUIRED")
    if not ready(config, execute):
        raise ValueError("CREATIVE_SDK_NOT_READY")
    workers = max(1, min(int(request.get("workers", 4)), 9))
    with ThreadPoolExecutor(max_workers=workers) as pool:
        staged = list(
            pool.map(
                lambda scene: stage_frame(
                    config,
                    {"action": "stage-file", "scene": scene, "probe": False},
                    # One shared receipt path would let parallel scenes overwrite each other's
                    # checkpoint; the batch itself reports every scene once all nine staged.
                    None,
                    execute,
                ),
                scenes,
            )
        )
    return {"state": "STAGED", "frames": staged}
