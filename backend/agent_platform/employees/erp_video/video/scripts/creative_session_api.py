"""Call the observed Creative Studio API through the task-bound ZiNiao session."""

import argparse
import base64
import hashlib
import json
import re
import sys
import time
from pathlib import Path
from urllib.parse import quote

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_bridge import run as page_run

START_ACTIONS = {
    "await-ready",
    "navigate",
    "stage-frame",
    "adopt-frames",
    "frame-status",
    "upload-frame",
    "start-conversation",
    "start-poll",
}
# One plain read of the shell; ensure_ready() owns the retry and navigation policy.
READY_ONCE = "probe-ready"
# The CLI kills a page script after 30 seconds, so a longer wait can only report a transport
# failure instead of a real readiness answer.
READY_WAIT_MS = 15000
READY_ATTEMPTS = 3
AGENT_ROUTE = "https://advertising.amazon.com/creative-studio/creative-agent"


def agent_url(config):
    """The chat bundle loads only on the agent route; the landing page never fetches it."""
    if config.get("conversationId"):
        return AGENT_ROUTE + "?conversationId=" + quote(str(config["conversationId"]), safe="")
    if config.get("expectedEntityId"):
        return AGENT_ROUTE + "?entityId=" + quote(str(config["expectedEntityId"]), safe="")
    return ""


def navigate(config, url, reload):
    """Start a same-origin navigation; it tears down the context that asked for it."""

    try:
        execute(config, {"action": "navigate", "url": url, "reload": reload}, None)
    except Exception as exc:  # noqa: BLE001  # 导航会杀掉发起它的页面上下文，这是预期行为
        print(f"navigate interrupted: {type(exc).__name__}: {exc}", file=sys.stderr)


def ensure_ready(config, request, output):
    """Reach readiness by entering the agent route, because reloading a landing page that never
    loads the chat bundle cannot change the answer; keep the last read as the receipt."""
    wait = min(int(request.get("waitMs") or READY_WAIT_MS), READY_WAIT_MS)
    receipt = execute(config, {"action": READY_ONCE, "waitMs": wait}, output)
    if request.get("navigate") is False:
        return receipt
    target = agent_url(config)
    for _ in range(READY_ATTEMPTS - 1):
        if receipt.get("ready") or not target:
            break
        on_agent = str(receipt.get("url") or "").startswith(AGENT_ROUTE)
        navigate(config, target, on_agent)
        time.sleep(4)
        receipt = execute(config, {"action": READY_ONCE, "waitMs": wait}, output)
    return receipt


def resolve_target(config):
    from creative_target import resolve

    return resolve(config["debugPort"])["targetId"]


def invoke(config, script, target_id):
    return page_run(config, [
        "page",
        "exec",
        "--store-id",
        config["storeId"],
        "--target-id",
        target_id,
        "--script",
        script,
        "--timeout",
        "30000",
    ])


def reconcilable(intent):
    """A reconciled failure is the only earlier outcome that may be written over."""
    return intent.get("state") == "FAILED_NOT_PERSISTED" and bool(
        intent.get("reconciliationEvidence")
    )


def round_key(operation_id):
    """Operation IDs name the round they belong to: round2, round2-retry, frame-scene03."""
    match = re.match(r"[a-z]+\d*", operation_id)
    return match.group(0) if match else operation_id


def unresolved(output, journal_name, operation_id=None):
    """Intents that can still duplicate a submission.

    Only the same round can duplicate work, so an unresolved later round must not stop the
    remaining authorised rounds: a page that dies mid-caption leaves round2 unresolved forever
    while the music round still has to be sent. Creating a second conversation is the one
    irreversible duplicate, so start-conversation counts every unresolved intent.
    """
    found = []
    for path in output.parent.glob("*.intent.json"):
        if path.name == journal_name:
            continue
        name = path.name[: -len(".intent.json")]
        if json.loads(path.read_text(encoding="utf-8")).get("state") in {
            "COMPLETE",
            "FAILED_NOT_PERSISTED",
        }:
            continue
        if operation_id is None or round_key(name) == round_key(operation_id):
            found.append(name)
    return found


def replayable_upload(output, intent, request):
    """A frame upload lost with its page context never reached a conversation, so it may be
    sent once more. The same operation ID, request and approved hash are required, and a
    replay that is lost again stays unresolved instead of retrying in a loop."""
    if (
        not request.get("operationId", "").startswith("frame-")
        or intent.get("request") != request
        or intent.get("reconciliationEvidence")
        or intent.get("state") != "UNKNOWN"
    ):
        return False
    reference = intent.get("lastReceipt")
    if not reference:
        return False
    path = Path(reference)
    if not path.is_absolute():
        path = output.parent / path
    try:
        return json.loads(path.read_text(encoding="utf-8")).get("error") == "SESSION_STATE_LOST"
    except (OSError, ValueError):
        return False


def execute(config, request, output):
    if request["action"] == "start-conversation" and (
        config.get("conversationId") or config.get("projectId")
    ):
        raise ValueError("CREATIVE_NEW_TASK_BINDING_REQUIRED")
    if request["action"] == "await-ready":
        return ensure_ready(config, request, output)
    if request["action"] == READY_ONCE:
        request = {**request, "action": "await-ready", "navigate": False}
    if request["action"] == "stage-file":
        from creative_stage_frame import stage_frame

        return stage_frame(config, request, output, execute)
    if request["action"] == "stage-all-frames":
        from creative_stage_frame import stage_all_frames

        return stage_all_frames(config, request, output, execute)
    payload = {**config, **request}
    # Local file paths and review prose are never sent into the Amazon page.
    payload.pop("approvedFrames", None)
    if request["action"] == "prepare-render":
        import av

        metadata = {}
        for source in config.get("sourceFiles", []):
            path = Path(source["path"])
            if hashlib.sha256(path.read_bytes()).hexdigest() != source["sha256"]:
                raise ValueError("CREATIVE_SOURCE_HASH_MISMATCH")
            with av.open(str(path)) as media:
                stream = media.streams.video[0]
                frames = sum(1 for _ in media.decode(stream))
                if frames < 1:
                    raise ValueError("CREATIVE_SOURCE_EMPTY")
                metadata[source["assetId"]] = {
                    "width": stream.width,
                    "height": stream.height,
                    "duration": float(stream.duration * stream.time_base),
                    "frames": frames,
                }
        payload["verifiedSourceMetadata"] = metadata
    if any(
        payload.get(key) != config.get(key)
        for key in (
            "taskId",
            "storeId",
            "targetId",
            "conversationId",
            "expectedEntityId",
            "projectId",
            "uploadRevisionSha",
        )
    ):
        raise ValueError("CREATIVE_BINDING_OVERRIDE")
    operation_id = request.get("operationId", "")
    if operation_id and not re.fullmatch(r"[a-zA-Z0-9_-]{1,100}", operation_id):
        raise ValueError("CREATIVE_OPERATION_ID_INVALID")
    if request["action"] in {
        "send",
        "render",
        "status-query",
        "upload-frame",
        "start-conversation",
    }:
        if config.get("mode") not in {"GENERATE", "CONTINUE", "MANUAL"}:
            raise ValueError("CREATIVE_READ_ONLY_MODE")
        if output is None or not operation_id:
            raise ValueError("CREATIVE_DURABLE_RECEIPT_REQUIRED")
        journal = output.parent / (request["operationId"] + ".intent.json")
        previous = json.loads(journal.read_text(encoding="utf-8")) if journal.exists() else None
        replay = (
            not config.get("conversationId")
            and not config.get("projectId")
            and previous is not None
            and replayable_upload(output, previous, request)
        )
        # A second conversation, or a second submission of the same round, is the only
        # duplication worth stopping. Other rounds are distinct work and must proceed.
        scope = None if request["action"] == "start-conversation" else operation_id
        others = unresolved(output, journal.name, scope)
        if request["action"] == "start-conversation":
            # 首帧上传意图不会产生第二份工程；开会话只看会话轮的未了结意图。
            others = [name for name in others if not name.startswith("frame-")]
        if request["action"] != "status-query" and (
            others or (previous is not None and not replay and not reconcilable(previous))
        ):
            raise ValueError("CREATIVE_PREVIOUS_SUBMISSION_UNRESOLVED")
        intent = {"state": "UNKNOWN", "request": request}
        if previous is not None:
            if not replay and not reconcilable(previous):
                raise FileExistsError(journal)
            if replay:
                intent["reconciliationEvidence"] = (
                    "Page context was replaced during this frame upload (SESSION_STATE_LOST) "
                    "and no conversation exists yet; the same approved PNG is uploaded once more."
                )
            else:
                intent["previousReconciliation"] = previous["reconciliationEvidence"]
            temporary = journal.with_suffix(".tmp")
            temporary.write_text(json.dumps(intent, ensure_ascii=False), encoding="utf-8")
            temporary.replace(journal)
        else:
            with journal.open("x", encoding="utf-8") as handle:
                json.dump(intent, handle, ensure_ascii=False)
    if request["action"] in START_ACTIONS:
        script = Path(__file__).with_name("creative-start-api.js").read_text(encoding="utf-8")
        script += "\ncreativeStartApi(" + json.dumps(payload, ensure_ascii=False) + ")"
    else:
        script = Path(__file__).with_name("creative-render-state.js").read_text(encoding="utf-8")
        script += "\n" + Path(__file__).with_name("creative-session-api.js").read_text(
            encoding="utf-8"
        )
        script += "\ncreativeSessionApi(" + json.dumps(payload, ensure_ascii=False) + ")"
    script += ".catch(error => JSON.stringify({adapterError: String(error.message)}))"
    target_id = str(config.get("targetId") or "").strip()
    for attempt in (1, 2):
        if not target_id:
            target_id = resolve_target(config)
        completed = invoke(config, script, target_id)
        try:
            envelope = json.loads(completed.stdout)
        except json.JSONDecodeError:
            envelope = None
        data = (envelope or {}).get("data", {})
        if envelope and envelope.get("ok") and data.get("ok"):
            break
        # A transport-level failure means the page script never ran, so refreshing the
        # live target once is safe; a page-level exception is a real result and is
        # reported below instead of being replayed.
        if attempt == 2 or envelope is None:
            detail = (completed.stderr or completed.stdout or "").strip()[:400]
            raise RuntimeError("CREATIVE_CLI_FAILED: " + (detail or "NO_OUTPUT"))
        target_id = ""
    else:
        raise RuntimeError("CREATIVE_CLI_FAILED")
    result = data.get("data", {})
    if not envelope.get("ok") or not data.get("ok") or result.get("exceptionDetails"):
        raise RuntimeError("CREATIVE_CLI_FAILED: " + str(result.get("exceptionDetails", envelope)))
    response = json.loads(result["result"])
    if isinstance(response, dict) and response.get("adapterError"):
        raise RuntimeError("CREATIVE_API_FAILED: " + response["adapterError"])
    if output is not None:
        # 回执追加式：结论变化时先落一份带时间戳的快照，再更新 latest 指针；历史不被覆盖。
        try:
            previous = json.loads(output.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            previous = None
        if previous != response:
            snapshot = output.with_name(f"{output.stem}.{time.time_ns()}{output.suffix}")
            snapshot.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary = output.with_suffix(".tmp")
            temporary.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
            temporary.replace(output)
        if operation_id:
            journal = output.parent / (operation_id + ".intent.json")
            if journal.exists():
                receipt = json.loads(journal.read_text(encoding="utf-8"))
                history = receipt.get("history")
                history = history if isinstance(history, list) else []
                state = response.get("state", "UNKNOWN")
                if receipt.get("state") != state or receipt.get("lastReceipt") != str(output):
                    history.append({
                        "state": receipt.get("state"),
                        "lastReceipt": receipt.get("lastReceipt"),
                        "at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()),
                    })
                receipt["history"] = history[-20:]
                receipt["state"] = state
                receipt["lastReceipt"] = str(output)
                temporary = journal.with_suffix(".tmp")
                temporary.write_text(
                    json.dumps(receipt, ensure_ascii=False, indent=2), encoding="utf-8"
                )
                temporary.replace(journal)
    return response


def normalize_delivery(destination, max_bytes=16 * 1024 * 1024):
    """Keep the original render; encode a bounded MP4 for ERP gateways when needed."""
    if destination.stat().st_size <= max_bytes:
        return {}
    import av

    source_copy = destination.with_suffix(".source.mp4")
    temporary = destination.with_suffix(".delivery.part.mp4")
    if source_copy.exists() or temporary.exists():
        raise FileExistsError("CREATIVE_DELIVERY_RECONCILIATION_REQUIRED")
    original_hash = hashlib.sha256(destination.read_bytes()).hexdigest()
    with av.open(str(destination)) as source:
        video = source.streams.video[0]
        duration = float(video.duration * video.time_base)
        if duration <= 0 or not source.streams.audio:
            raise ValueError("CREATIVE_DELIVERY_STREAMS_INVALID")
        # Reserve space for copied audio, the MP4 index and encoder rate variation.
        bitrate = int(min(4_000_000, max_bytes * 8 * 0.80 / duration - 256_000))
        if bitrate < 500_000:
            raise ValueError("CREATIVE_DELIVERY_QUALITY_BUDGET_TOO_SMALL")
        with av.open(str(temporary), "w", options={"movflags": "+faststart"}) as output:
            encoded = output.add_stream("libx264", rate=video.average_rate)
            encoded.width, encoded.height = video.width, video.height
            encoded.pix_fmt = "yuv420p"
            encoded.bit_rate = bitrate
            encoded.options = {
                "preset": "medium",
                "maxrate": str(bitrate),
                "bufsize": str(bitrate * 2),
            }
            audio = source.streams.audio[0]
            copied_audio = output.add_stream_from_template(audio)
            frames = 0
            for packet in source.demux(video, audio):
                if packet.stream == video:
                    for frame in packet.decode():
                        frames += 1
                        for encoded_packet in encoded.encode(frame):
                            output.mux(encoded_packet)
                elif packet.dts is not None:
                    packet.stream = copied_audio
                    output.mux(packet)
            for encoded_packet in encoded.encode(None):
                output.mux(encoded_packet)
    if temporary.stat().st_size > max_bytes:
        raise ValueError("CREATIVE_DELIVERY_SIZE_EXCEEDED")
    with av.open(str(temporary)) as check:
        stream = check.streams.video[0]
        if (stream.width, stream.height) != (video.width, video.height):
            raise ValueError("CREATIVE_DELIVERY_RESOLUTION_CHANGED")
        if abs(float(stream.duration * stream.time_base) - duration) > 0.1:
            raise ValueError("CREATIVE_DELIVERY_DURATION_CHANGED")
        if sum(1 for _ in check.decode(video=0)) != frames or not check.streams.audio:
            raise ValueError("CREATIVE_DELIVERY_DECODE_FAILED")
    destination.rename(source_copy)
    temporary.rename(destination)
    return {"sourceVideoPath": str(source_copy), "sourceSha256": original_hash}


def download_ready(config, request, destination):
    if request.get("action") != "download" or destination.suffix.lower() != ".mp4":
        raise ValueError("CREATIVE_MP4_DOWNLOAD_REQUIRED")
    if destination.exists():
        raise FileExistsError(destination)
    ready = execute(config, request, None)
    if ready.get("state") != "COMPLETE":
        raise ValueError("CREATIVE_DOWNLOAD_NOT_READY")
    size = ready.get("size", 0)
    if not isinstance(size, int) or not 128 <= size <= 500_000_000:
        raise ValueError("CREATIVE_MEDIA_SIZE_INVALID")
    temporary = destination.with_suffix(".part")
    digest = hashlib.sha256()
    with temporary.open("wb") as handle:
        offset = 0
        while offset < size:
            chunk = execute(config, {**request, "action": "download-chunk", "offset": offset}, None)
            data = base64.b64decode(chunk["data"], validate=True)
            if chunk.get("offset") != offset or chunk.get("size") != size or not data:
                raise ValueError("CREATIVE_DOWNLOAD_CHUNK_MISMATCH")
            if offset + len(data) > size:
                raise ValueError("CREATIVE_DOWNLOAD_SIZE_MISMATCH")
            handle.write(data)
            digest.update(data)
            offset += len(data)
    with temporary.open("rb") as handle:
        if handle.read(12)[4:8] != b"ftyp":
            raise ValueError("CREATIVE_DOWNLOAD_NOT_MP4")
    temporary.replace(destination)
    normalization = normalize_delivery(destination)
    return {
        "videoPath": str(destination),
        "sizeBytes": destination.stat().st_size,
        "sha256": hashlib.sha256(destination.read_bytes()).hexdigest(),
        **normalization,
    }


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--config", type=Path, required=True)
    parser.add_argument("--request", type=Path, required=True)
    parser.add_argument("--output", type=Path, required=True)
    parser.add_argument("--download-to", type=Path)
    args = parser.parse_args()
    config = json.loads(args.config.read_text(encoding="utf-8"))
    request = json.loads(args.request.read_text(encoding="utf-8"))
    if args.download_to:
        response = download_ready(config, request, args.download_to)
        args.output.write_text(json.dumps(response, ensure_ascii=False, indent=2), encoding="utf-8")
    else:
        response = execute(config, request, args.output)
    print(
        json.dumps(
            {
                "action": request["action"],
                "state": response.get("state") if isinstance(response, dict) else None,
                "output": str(args.output),
            },
            ensure_ascii=False,
        )
    )


if __name__ == "__main__":
    main()
