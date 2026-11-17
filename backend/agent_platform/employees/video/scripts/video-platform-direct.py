"""后端自己把九镜交给亚马逊 Creative Studio，并盯到出片。

执行器只该做两件真正需要判断的事：写九镜脚本、生成九张首帧。提交、盯进度、取回
这三步的动作和参数都是固定的，所以放在这里——执行器登录失效时，素材已经备好的任务
照样能自己跑完，不用等人恢复账号。

三个动作：

- submit：打开会话页、上传九张首帧、开会话（新任务）或续做（已有会话）
- poll：只读工程快照，逐镜回答平台上到底有没有视频
- fetch：把平台上已有、本地还缺的镜按字节取回资产目录

防重沿用技能脚本自己的意图日志：同一 operationId 只要有过 COMPLETE 就不重发，
已上传的首帧不重传，开会话前先确认没有未解决的提交。
"""

import argparse
import json
import re
import subprocess
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent))
from page_bridge import run as page_run

AGENT_ROUTE = "https://advertising.amazon.com/creative-studio/creative-agent"
# 只读页面身份：expectedEntityId 必须等于 meta entityId，先读出来才知道该期望什么。
PROBE = (
    "(() => JSON.stringify({"
    "url: location.href,"
    "entityId: (document.querySelector('meta[name=\"entityId\"]') || {}).content || ''"
    "}))()"
)
PAGE_SETTLE_SECONDS = 8
# 会话列表：只读每个会话的 id 与标题，提交后页面被换掉时用它把会话认回来。
LIST_CONVERSATIONS = (
    "(() => {"
    "const seen = new Set(); const items = [];"
    "for (const node of document.querySelectorAll("
    "'a[href*=\"conversationId=\"], [data-conversation-id]')) {"
    "const href = node.getAttribute('href') || '';"
    "const raw = node.getAttribute('data-conversation-id') || href;"
    "const match = String(raw).match(/conversationId=([^&#]+)/);"
    "let id = match ? match[1] : (node.getAttribute('data-conversation-id') || '');"
    "try { id = decodeURIComponent(id); } catch (ignored) {}"
    "if (!id || seen.has(id)) continue; seen.add(id);"
    "items.push({id: id, text: (node.textContent || '').trim().slice(0, 240)});"
    "}"
    "return JSON.stringify(items);"
    "})()"
)
# 单张首帧上传要两百多次 CLI 往返，回问结果的窗口按它自己的耗时给。
UPLOAD_SECONDS = 300
# 开会话的消息发出去后，平台要一轮对话才落工程快照；会话 id 一出现就不再等。
SEND_SECONDS = 600


def load_module(name, path):
    import importlib.util

    spec = importlib.util.spec_from_file_location(name, path)
    if spec is None or spec.loader is None:
        raise RuntimeError("SKILL_MODULE_MISSING:" + str(path))
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def cli(config, arguments):
    """兼容旧调用点：参数仍是 page visit/exec，执行改成 CDP。"""
    return page_run(config, arguments)


def probe_page(config, target_id):
    """读当前活动页的地址和 entityId；页面还没加载起来就返回空。"""
    try:
        completed = cli(
            config,
            [
                "page",
                "exec",
                "--store-id",
                config["storeId"],
                *(["--target-id", target_id] if target_id else []),
                "--script",
                PROBE,
                "--timeout",
                "30000",
            ],
        )
    except subprocess.TimeoutExpired:
        # 目标窗口正在加载或已经不在，读身份超时和读不到身份是一回事。
        return {}, "CREATIVE_PAGE_PROBE_TIMEOUT"
    try:
        envelope = json.loads(completed.stdout)
    except json.JSONDecodeError:
        return {}, (completed.stderr or completed.stdout or "").strip()[:300]
    data = envelope.get("data") or {}
    result = data.get("data") or {}
    if not envelope.get("ok") or not data.get("ok"):
        return {}, str(result.get("exceptionDetails") or envelope.get("error"))[:300]
    try:
        return json.loads(result.get("result") or "{}"), ""
    except (TypeError, ValueError):
        return {}, "CREATIVE_PAGE_PROBE_UNREADABLE"


def open_agent_page(config, api, conversation_id, target_id):
    """把店铺窗口带到会话页，并解出可用的 target。

    新开的窗口停在 about:blank，上面既没有会话状态也没有账号 meta，直接上传只会失败；
    所以先让它自己走一次 visit 把页面打开，再解析 target。工作室是单页应用，加载要几秒，
    所以身份读不到时再等几轮，不把"还没画完"当成"账号不对"。
    """
    route = AGENT_ROUTE
    if conversation_id:
        from urllib.parse import quote

        route += "?conversationId=" + quote(str(conversation_id), safe="")
    cli(config, ["page", "visit", "--store-id", config["storeId"], "--url", route])
    time.sleep(PAGE_SETTLE_SECONDS)
    page, detail = {}, ""
    target = ""
    for _ in range(3):
        try:
            target = api.resolve_target(config)
        except Exception as unresolved:  # noqa: BLE001
            detail = str(unresolved)
            time.sleep(PAGE_SETTLE_SECONDS)
            continue
        page, detail = probe_page(config, target)
        if page.get("entityId") and "/creative-studio" in str(page.get("url") or ""):
            break
        time.sleep(PAGE_SETTLE_SECONDS)
    if not target:
        target = target_id
    return target, page, detail


def locate_skill(binding, task_dir):
    """技能脚本目录：绑定里记了就用它，没记就取任务下最新的一份拷贝。"""
    recorded = str(binding.get("skill") or "").strip()
    if recorded and (Path(recorded) / "creative_session_api.py").is_file():
        return Path(recorded)
    best, best_at = None, None
    for child in task_dir.iterdir() if task_dir.is_dir() else []:
        scripts = child / "skill" / "scripts"
        if not (scripts / "creative_session_api.py").is_file():
            continue
        at = child.stat().st_mtime
        if best_at is None or at > best_at:
            best, best_at = scripts, at
    if best is None:
        raise RuntimeError("CREATIVE_SKILL_MISSING")
    return best


def normalize_frames(approved):
    """把回执里的首帧清单收成九条，顺序固定；缺一条就是缺一条，不补齐不猜。"""
    out = []
    for scene in range(1, 10):
        found = next(
            (item for item in approved if str(item.get("scene")) == f"scene{scene:02d}"), None
        )
        if not found or found.get("frameStatus") != "PASS":
            raise RuntimeError(f"CREATIVE_APPROVED_FRAME_REQUIRED:scene{scene:02d}")
        out.append(
            {
                "scene": f"scene{scene:02d}",
                "path": str(found["path"]),
                "sha256": str(found["sha256"]),
                "frameStatus": "PASS",
            }
        )
    return out


def scanned_api_start(api_start):
    """开会话前的自证：这之前到底有没有一次成功的提交。

    两个证据都要看——绑定里的会话 id，和意图日志里状态为 COMPLETE 的提交。只看其一
    会在换目录、清缓存之后把已经存在的会话判成"从没提交过"，那正是重复开会话的来源。
    """
    complete = []
    unresolved = []
    for path in sorted(api_start.glob("*.intent.json")):
        try:
            state = json.loads(path.read_text(encoding="utf-8")).get("state")
        except (OSError, ValueError):
            continue
        name = path.name[: -len(".intent.json")]
        if state == "COMPLETE":
            complete.append(name)
        elif state not in {"FAILED_NOT_PERSISTED"}:
            unresolved.append(name)
    return complete, unresolved


def read_binding(api_start):
    path = api_start / "binding.json"
    if not path.is_file():
        return {}
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError):
        return {}


def write_json(path, payload):
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(path.suffix + ".tmp")
    temporary.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
    temporary.replace(path)


def reconcile(api, config, operation, receipt_path):
    """问一句平台：这个动作到底有没有结论。

    页面还开着的时候，页面自己记着每个动作走到哪：已完成的直接拿回结果，正在跑的接着
    等。页面换过了就只剩 SESSION_STATE_LOST——那也是一条结论，不能当成"从没发生过"，
    否则重启之后会把已经传过的首帧再传一遍、把已经开好的会话再开一个。
    """
    return api.execute(config, {"action": "start-poll", "operationId": operation}, receipt_path)


def await_operation(api, config, operation, output, timeout, receipt=None):
    """按同一个 operationId 一直问到有结论为止。

    回问的结果写回同一份回执，意图日志才会跟着落到 COMPLETE；否则下一次启动会被
    "上一次提交没有结论"挡住。会话 id 一出现就返回，不等 agent 把话说完——后面盯的是
    页面上的工程快照，不是这段回复流。
    """
    if receipt is None:
        receipt = reconcile(api, config, operation, output)
    deadline = time.time() + timeout
    while receipt.get("state") == "RUNNING" and time.time() < deadline:
        if receipt.get("conversationId"):
            return receipt
        time.sleep(2)
        polled = reconcile(api, config, operation, output)
        if polled.get("state") == "UNKNOWN" and polled.get("error"):
            # 页面状态表丢了不等于提交失败；把最后看到的那份交回上层判断。
            break
        receipt = polled
    return receipt


def settled_start(config, api, request, output, timeout):
    """把动作交给页面，然后问到有结论为止：页面只把活登记下来就返回 RUNNING。"""
    receipt = api.execute(config, request, output)
    return await_operation(api, config, request["operationId"], output, timeout, receipt)


def exec_page(config, target_id, script):
    """在店铺页面里跑一段只读脚本，拿它返回的 JSON 数组。"""
    try:
        completed = cli(
            config,
            [
                "page",
                "exec",
                "--store-id",
                config["storeId"],
                *(["--target-id", target_id] if target_id else []),
                "--script",
                script,
                "--timeout",
                "30000",
            ],
        )
        envelope = json.loads(completed.stdout)
    except (subprocess.TimeoutExpired, json.JSONDecodeError):
        return []
    data = envelope.get("data") or {}
    if not envelope.get("ok") or not data.get("ok"):
        return []
    result = data.get("data") or {}
    try:
        parsed = json.loads(result.get("result") or "[]")
    except (TypeError, ValueError):
        return []
    return parsed if isinstance(parsed, list) else []


def recover_conversation(config, asin, attempts=3):
    """提交被接受、页面却换掉时，回会话列表把这一条认回来。

    开会话的请求已经 accepted，说明平台那边有这一轮；只是页面丢了，没把
    conversationId 带回来。在这里重开会话页、读一次会话列表：

    - 列表里唯一一条，或者唯一一条摘要里带着本任务的 ASIN —— 认它；
    - 多条候选 —— 不认，返回空，上层继续按“结果未知”处理，绝不把别人的会话当成我们的。

    返回 (conversationId, 依据)。
    """
    evidence = ""
    for _ in range(attempts):
        try:
            cli(config, ["page", "visit", "--store-id", config["storeId"], "--url", AGENT_ROUTE])
        except subprocess.TimeoutExpired:
            time.sleep(PAGE_SETTLE_SECONDS)
            continue
        time.sleep(PAGE_SETTLE_SECONDS)
        items = exec_page(config, "", LIST_CONVERSATIONS)
        if not items:
            time.sleep(3)
            continue
        if asin:
            matches = [item for item in items if asin.lower() in str(item.get("text") or "").lower()]
            if len(matches) == 1:
                return str(matches[0].get("id") or ""), "LIST_ASIN_MATCH"
        if len(items) == 1:
            return str(items[0].get("id") or ""), "LIST_ONLY_ENTRY"
        return "", "LIST_AMBIGUOUS:" + str(len(items))
    return "", evidence or "LIST_UNREADABLE"


def submit(args, api, config, outcome):
    """新会话：上传九张已核验的首帧，再把这一轮的话发出去。

    这个方法只负责开新会话。会话已经有的续做走 resume——那边的页面脚本一进来就要求
    绑定里没有会话 id，拿着旧会话调这里，第一步的上传就会被拒。
    """
    api_start = args.api_start
    if str(config.get("conversationId") or "").strip():
        raise RuntimeError("CREATIVE_SUBMIT_REQUIRES_NEW_CONVERSATION")
    approved = normalize_frames(json.loads(Path(args.frames).read_text(encoding="utf-8")))
    target, page, detail = open_agent_page(config, api, None, config.get("targetId"))
    if not target:
        raise RuntimeError("TARGET_UNRESOLVED " + detail)
    entity_id = str(page.get("entityId") or "")
    if not entity_id:
        raise RuntimeError("CREATIVE_ACCOUNT_UNREADABLE " + detail)
    recorded = str(config.get("expectedEntityId") or "")
    if recorded and recorded != entity_id:
        # 账号换了就不能在这上面提交：产物会落到另一个 entity 的库里。
        raise RuntimeError("CREATIVE_ACCOUNT_MISMATCH")
    config = {
        **config,
        "expectedEntityId": entity_id,
        "targetId": target,
        "approvedFrames": approved,
    }
    outcome["entityId"] = entity_id
    outcome["targetId"] = target
    write_json(
        api_start / "binding.json",
        {k: v for k, v in config.items() if k != "approvedFrames"}
        | {
            "approvedFrames": [
                {
                    "scene": item["scene"],
                    "path": item["path"],
                    "sha256": item["sha256"],
                    "frameStatus": "PASS",
                }
                for item in approved
            ],
        },
    )

    # 后端重启过、店铺窗口还开着：上一次开会话可能已经发出去了，页面自己记着结论。
    # 认回来就直接接着盯工程，既不再传九张首帧，也不再开第二个会话。
    conversation_receipt = await_operation(
        api,
        config,
        args.operation_id,
        api_start / (args.operation_id + ".receipt.json"),
        SEND_SECONDS,
    )
    recovered_result = conversation_receipt.get("result") or {}
    recovered = str(
        conversation_receipt.get("conversationId") or recovered_result.get("conversationId") or ""
    )
    if recovered:
        outcome["conversationId"] = recovered
        outcome["projectId"] = str(
            recovered_result.get("projectId") or conversation_receipt.get("projectId") or ""
        )
        outcome["state"] = "SUBMITTED"
        outcome["recovered"] = True
        write_json(
            api_start / "binding.json",
            {k: v for k, v in read_binding(api_start).items() if k != "approvedFrames"}
            | {"conversationId": recovered, "projectId": outcome["projectId"]},
        )
        return outcome

    # 会话这一路如果留着没有结论的意图，就到此为止：说不清上一轮到底开没开成，再开一次
    # 就是第二份工程。首帧的意图不在这里判——页面自己会在上传时挡，重开页面时也允许
    # 按原 operationId 再传一次。
    complete, unresolved = scanned_api_start(api_start)
    stale = [name for name in unresolved if not name.startswith("frame-")]
    if stale:
        raise RuntimeError("CREATIVE_PREVIOUS_SUBMISSION_UNRESOLVED:" + ",".join(stale[:3]))

    # 已经传上去的镜不用再传：页面还开着的时候，它自己就记着每一镜的 asset id。
    known = {}
    for item in approved:
        operation = "frame-" + item["scene"]
        current = reconcile(api, config, operation, api_start / (operation + ".receipt.json"))
        asset = str((current.get("result") or {}).get("assetId") or "")
        if current.get("state") == "COMPLETE" and asset:
            known[item["scene"]] = asset
    pending = [item for item in approved if item["scene"] not in known]
    if pending:
        if known:
            # 一半已经传过：整批重切会撞上"这一镜已有资产"，只能把缺的单独切上去。
            for item in pending:
                staged_one = api.execute(
                    config, {"action": "stage-file", "scene": item["scene"], "probe": False}, None
                )
                if staged_one.get("state") != "STAGED":
                    raise RuntimeError("CREATIVE_FRAMES_NOT_STAGED:" + item["scene"])
        else:
            staged = api.execute(config, {"action": "stage-all-frames"}, None)
            if staged.get("state") != "STAGED":
                raise RuntimeError("CREATIVE_FRAMES_NOT_STAGED")

    uploaded = []
    for item in approved:
        scene = item["scene"]
        if scene in known:
            uploaded.append(
                {
                    "scene": scene,
                    "sha256": item["sha256"],
                    "assetId": known[scene],
                    "frameStatus": "PASS",
                }
            )
            continue
        operation = "frame-" + scene
        receipt = settled_start(
            config,
            api,
            {
                "action": "upload-frame",
                "scene": scene,
                "sha256": item["sha256"],
                "operationId": operation,
            },
            api_start / (operation + ".receipt.json"),
            UPLOAD_SECONDS,
        )
        asset_id = str((receipt.get("result") or {}).get("assetId") or receipt.get("assetId") or "")
        if receipt.get("state") != "COMPLETE" or not asset_id:
            raise RuntimeError(
                f"CREATIVE_FRAME_UPLOAD_UNRESOLVED:{scene}:"
                f"{receipt.get('error') or receipt.get('state')}"
            )
        uploaded.append(
            {"scene": scene, "sha256": item["sha256"], "assetId": asset_id, "frameStatus": "PASS"}
        )
    outcome["uploaded"] = uploaded

    evidence = (
        "服务器自己核对了 api-start："
        + (
            "已有完成的提交 " + ",".join(complete[:3]) + "；"
            if complete
            else "没有任何完成的提交意图；"
        )
        + "绑定里没有会话 id，本轮只做九张首帧的上传与一次新会话。"
    )
    operation = args.operation_id
    asin_match = re.search(r"\bB0[A-Z0-9]{8}\b", args.message_text or "")
    asin = asin_match.group(0) if asin_match else ""
    # 九张首帧上传是两百多次 CLI 往返，页面可能在中途重载；开会话前重新确认页面就绪，
    # 否则页面脚本会拿不到自己的会话状态（SESSION_STATE_LOST）。
    api.execute(config, {"action": "await-ready", "navigate": True}, None)
    try:
        receipt = settled_start(
            config,
            api,
            {
                "action": "start-conversation",
                "operationId": operation,
                "message": args.message_text,
                "noSubmissionVerified": True,
                "noSubmissionEvidence": evidence,
                "frames": uploaded,
            },
            api_start / (operation + ".receipt.json"),
            SEND_SECONDS,
        )
    except Exception:
        # 开会话的请求已经发出去了，页面却被换掉（会话页没了、target 失效）。
        # 先回列表把这一条认回来，认不到才把异常往上抛。
        recovered, how = recover_conversation(config, asin)
        outcome["recovery"] = how
        if not recovered:
            raise
        outcome["conversationId"] = recovered
        outcome["state"] = "SUBMITTED"
        outcome["recovered"] = True
        write_json(
            api_start / "binding.json",
            {k: v for k, v in read_binding(api_start).items() if k != "approvedFrames"}
            | {"conversationId": recovered, "projectId": outcome.get("projectId", "")},
        )
        return outcome
    result = receipt.get("result") or {}
    outcome["conversationId"] = str(
        receipt.get("conversationId") or result.get("conversationId") or ""
    )
    if not outcome["conversationId"] and receipt.get("acceptedAt"):
        # 平台接了这次提交，但回执里没有会话 id：多半是页面在提交后被换掉。
        # 回列表认一次；只认唯一的一条，认不到就继续按“结果未知”上报。
        recovered, how = recover_conversation(config, asin)
        outcome["recovery"] = how
        if recovered:
            outcome["conversationId"] = recovered
    outcome["projectId"] = str(result.get("projectId") or "")
    outcome["confirmed"] = receipt.get("state") == "COMPLETE"
    # 会话 id 回来了就说明这一轮已经发出去。回复流什么时候讲完是平台的事：后面盯的是
    # 页面上的工程快照，不是那段话。所以这里按"已提交"记，不按"未确认"记。
    outcome["state"] = "SUBMITTED" if outcome["conversationId"] else "SUBMIT_UNRESOLVED"
    # 会话 id 立刻写回绑定：后端重启后靠它续上同一个工程，不必再问一次平台。
    if outcome["conversationId"]:
        write_json(
            api_start / "binding.json",
            {k: v for k, v in read_binding(api_start).items() if k != "approvedFrames"}
            | {"conversationId": outcome["conversationId"], "projectId": outcome["projectId"]},
        )
    return outcome


def scene_report(project):
    """逐镜回答：这一镜平台上有没有视频、时长是不是已知。"""
    store = ((project.get("scene_collection") or {}).get("scene_store")) or {}
    scenes = []
    for scene in store.values():
        if not isinstance(scene, dict):
            continue
        slot = scene.get("slot_index")
        if not isinstance(slot, int) or not 1 <= slot <= 9:
            continue
        videos = ((scene.get("chosen_assets") or {}).get("Video")) or []
        picked = videos[0].get("id") if videos and isinstance(videos[0], dict) else ""
        scenes.append(
            {
                "scene": slot,
                "title": str(scene.get("title") or ""),
                "videoId": str(picked or ""),
                "duration": scene.get("duration"),
                "animated": bool(scene.get("is_animated")),
            }
        )
    scenes.sort(key=lambda item: item["scene"])
    return scenes


def platform_questions(current):
    """Questions the platform asked instead of finishing the work.

    Creative Studio sometimes ends its turn with a question about a detail it was unsure
    about instead of continuing. The question is still the platform's own turn ending, so it
    is not a failure, but it is also not progress: the answer has to reach the platform or
    the conversation stays exactly where it stopped.
    """
    if not current:
        return []
    last = current[-1]
    if last.get("type") != "ai":
        return []
    if (last.get("metadata") or {}).get("stopReason") != "end_turn":
        return []
    parts = last.get("text") or []
    if isinstance(parts, str):
        text = parts
    else:
        text = "\n".join(part for part in parts if isinstance(part, str))
    if not text.strip():
        return []
    # A finished turn that only reports what it did is not asking anything.
    asked = re.search(r"[\?？]", text)
    if not asked:
        return []
    markers = (
        "please confirm",
        "please let me know",
        "pending your direction",
        "would you like",
        "how would you like",
        "please provide",
        "awaiting your",
        "before i create",
        "before i animate",
        "confirm how",
    )
    lowered = text.lower()
    if not any(marker in lowered for marker in markers):
        return []
    sentences = [part.strip() for part in re.split(r"(?<=[.!?])\s+", text) if part.strip()]
    relevant = [
        part
        for part in sentences
        if any(marker in part.lower() for marker in markers) or part.rstrip().endswith(("?", "？"))
    ]
    if not relevant:
        return []
    return [
        {
            "text": part[:600],
            "askedAt": str((last.get("metadata") or {}).get("timestamp") or ""),
        }
        for part in relevant[:5]
    ]


def generation_observation(receipt, scenes):
    """Only a finished current turn can prove a failed scene; old errors are not a retry order."""
    messages = receipt.get("messages") or []
    current = []
    for message in messages:
        if message.get("type") in ("human", "user"):
            current = []
        # Creative Studio appends tips and project_artifacts after end_turn. They are
        # snapshots, not another running generation (verified against stored receipts).
        metadata = message.get("metadata") or {}
        if message.get("type") != "ai" or metadata.get("stopReason"):
            current.append(message)
    if not current:
        return {"state": "UNRESOLVED", "failures": []}
    last = current[-1]
    finished = (
        last.get("type") == "ai" and (last.get("metadata") or {}).get("stopReason") == "end_turn"
    )
    if not finished:
        return {"state": "IN_PROGRESS", "failures": []}
    store = ((receipt.get("project") or {}).get("scene_collection") or {}).get("scene_store") or {}
    missing = {s["scene"] for s in scenes if not s["videoId"]}
    failures = {}
    for message in current:
        if message.get("type") != "tool" or message.get("name") != "animate_scene":
            continue
        parts = message.get("text") or []
        text = (
            parts
            if isinstance(parts, str)
            else "\n".join(part for part in parts if isinstance(part, str))
        )
        for scene_id, scene in store.items():
            no = scene.get("slot_index")
            if no not in missing or scene_id not in text:
                continue
            if message.get("status") == "error" and re.search(r"status_code\s*=\s*422\b", text):
                failures[no] = {
                    "scene": no,
                    "code": "GENERATION_422",
                    "evidenceId": str(message.get("id") or ""),
                    "reason": "对应镜头的视频生成返回 422，退回 Codex 定向修订",
                }
            else:
                failures.pop(no, None)
    questions = platform_questions(current)
    if failures:
        return {
            "state": "REPAIR_REQUIRED",
            "failures": list(failures.values()),
            "questions": questions,
        }
    if questions:
        # The platform stopped to ask instead of continuing. Reporting this as a plain
        # continuation hides the fact that nothing moves until the question is answered.
        return {
            "state": "AWAITING_ANSWER",
            "failures": [],
            "questions": questions,
        }
    return {
        "state": "NEEDS_CONTINUATION",
        "failures": [],
        "questions": [],
    }


def session_page(config, api):
    """把页面带到这次任务的会话上。

    会话接口第一件事就是拿地址里的 conversationId 认人，所以页面停在首页、别的会话、
    甚至空白页时，读快照和取字节都会直接失败。这里先导航一次，再按当前活动页解析。
    """
    conversation = str(config.get("conversationId") or "")
    if not conversation:
        raise RuntimeError("CREATIVE_CONVERSATION_REQUIRED")
    # 页面已经停在这场会话上，就不要再导航一遍。盯进度是每 45 秒一次，每次都重新加载
    # 会把页面里正在跑的那段回复流一起打断；读快照本来也不需要重新加载。
    target = str(config.get("targetId") or "")
    if target:
        page, _ = probe_page(config, target)
        if conversation in str(page.get("url") or "") and page.get("entityId"):
            return {**config, "targetId": target}
    target, page, detail = open_agent_page(config, api, conversation, target)
    if not target:
        raise RuntimeError("TARGET_UNRESOLVED " + detail)
    return {**config, "targetId": target}


def api_config(config):
    """没有会话时把这两个值传 null。

    页面脚本用 `地址参数 !== input.conversationId` 判断是不是同一场会话，而地址里没有这个
    参数时读到的是 null；传空字符串会被判成"打开的不是这场会话"，于是谁都读不了。
    """
    return {
        **config,
        "conversationId": config.get("conversationId") or None,
        "projectId": config.get("projectId") or None,
    }


def poll(args, api, config, outcome):
    """只读快照。不调用会话接口，不产生任何提交，也不改平台上的东西。"""
    conversation = str(config.get("conversationId") or "").strip()
    if not conversation:
        outcome["state"] = "NO_CONVERSATION"
        return outcome
    project_id = str(config.get("projectId") or "").strip()
    config = session_page(config, api)
    outcome["targetId"] = config["targetId"]
    receipt = api.execute(
        api_config(config),
        {"action": "read-conversation", "conversationId": conversation},
        None,
    )
    project = receipt.get("project") or {}
    actual = str((project.get("metadata") or {}).get("project_id") or "")
    if project_id and actual and actual != project_id:
        raise RuntimeError("CREATIVE_PROJECT_MISMATCH")
    scenes = scene_report(project)
    outcome["scenes"] = scenes
    ready = [item["scene"] for item in scenes if item["videoId"] and item.get("duration")]
    outcome["ready"] = ready
    outcome["missing"] = [no for no in range(1, 10) if no not in ready]
    observation = generation_observation(receipt, scenes)
    outcome["state"] = "COMPLETE" if not outcome["missing"] else observation["state"]
    outcome["failures"] = observation["failures"]
    outcome["questions"] = observation.get("questions") or []
    outcome["conversationId"] = conversation
    outcome["projectPresent"] = bool(project)
    # Keep the actual last response when no project exists; absence alone is not a running turn.
    responses = [
        m
        for m in receipt.get("messages", [])
        if m.get("type") == "ai" and (m.get("metadata") or {}).get("stopReason")
    ]
    if responses:
        response = responses[-1].get("text") or []
        outcome["lastResponse"] = (
            response if isinstance(response, str) else "\n".join(str(p) for p in response)
        )[:2000]
    # 工程快照里的 project id 才是权威值，写回绑定供下一轮直接用。
    if actual and actual != project_id:
        outcome["projectId"] = actual
        write_json(
            args.api_start / "binding.json",
            {**read_binding(args.api_start), "projectId": actual},
        )
    return outcome


def resume(args, api, config, outcome):
    """会话已经有了，只把还缺的镜催一遍：不重传首帧，也不动已有的镜。

    续做如果走 submit，九张首帧要再传一遍（八分钟），而其中大多早就传过了。所以续做
    单独一个动作，只发一条消息。operationId 由缺镜集合决定，同一组缺镜只催一次——
    催过了还没出，是平台还在做，不是没收到。
    """
    api_start = args.api_start
    conversation = str(config.get("conversationId") or "").strip()
    if not conversation:
        raise RuntimeError("CREATIVE_CONVERSATION_REQUIRED")
    config = session_page(config, api)
    outcome["targetId"] = config["targetId"]
    outcome["conversationId"] = conversation
    receipt_path = api_start / (args.operation_id + ".receipt.json")
    try:
        receipt = api.execute(
            api_config(config),
            {"action": "send", "operationId": args.operation_id, "message": args.message_text},
            receipt_path,
        )
    except FileExistsError:
        # 这组缺镜已经催过。再发一次就是重复提交，沿用上次的结论。
        outcome["state"] = "ALREADY_SENT"
        return outcome
    # send 同样是登记完就返回 RUNNING。照同一个 operationId 回问，意图日志才会落到
    # COMPLETE，否则下一轮会被"上次催了没结论"挡住，缺的镜再也催不出去。
    deadline = time.time() + SEND_SECONDS
    while receipt.get("state") == "RUNNING" and time.time() < deadline:
        time.sleep(2)
        polled = api.execute(
            api_config(config),
            {"action": "poll", "operationId": args.operation_id},
            receipt_path,
        )
        if polled.get("state") == "UNKNOWN" and polled.get("error"):
            break
        receipt = polled
    outcome["state"] = "SENT" if receipt.get("state") == "COMPLETE" else "SENT_UNCONFIRMED"
    return outcome


def fetch(args, api, config, outcome):
    """把平台上已有、本地还缺的镜取回资产目录。"""
    missing = {int(n) for n in args.scenes.split(",") if n.strip().isdigit()}
    videos = {}
    for item in args.video_ids.split(","):
        if "=" not in item:
            continue
        key, value = item.split("=", 1)
        if key.strip().isdigit() and value.strip():
            videos[int(key)] = value.strip()
    if not missing or not videos:
        outcome["state"] = "NOTHING_TO_FETCH"
        return outcome
    config = session_page(config, api)
    outcome["targetId"] = config["targetId"]
    clips = load_module("video_platform_clips", Path(__file__).with_name("video-platform-clips.py"))
    transfer_config = api_config(config)
    args.assets.mkdir(parents=True, exist_ok=True)
    for scene in sorted(missing):
        asset_id = videos.get(scene)
        if not asset_id:
            outcome["failed"][str(scene)] = "PLATFORM_HAS_NO_VIDEO"
            continue
        destination = args.assets / (f"scene{scene:02d}.mp4")
        if destination.is_file() and destination.stat().st_size > 128:
            outcome["existing"].append(scene)
            continue
        try:
            transfer = clips.settled(api.execute, transfer_config, asset_id)
            size = transfer.get("size")
            if not isinstance(size, int) or size < 128:
                raise RuntimeError(f"SIZE_INVALID:{size!r}")
            clips.write_chunks(api.execute, transfer_config, asset_id, size, destination)
            outcome["fetched"].append(scene)
        except Exception as failure:  # noqa: BLE001
            outcome["failed"][str(scene)] = str(failure)
    outcome["state"] = "DONE"
    return outcome


def main():
    parser = argparse.ArgumentParser()
    parser.add_argument("--action", required=True, choices=["submit", "resume", "poll", "fetch"])
    parser.add_argument("--task-id", required=True)
    parser.add_argument("--store-id", required=True)
    parser.add_argument("--debug-port", required=True, type=int)
    parser.add_argument("--api-start", type=Path, required=True)
    parser.add_argument("--assets", type=Path)
    parser.add_argument("--frames")
    parser.add_argument("--message")
    parser.add_argument("--operation-id", default="round1")
    parser.add_argument("--conversation-id", default="")
    parser.add_argument("--project-id", default="")
    parser.add_argument("--scenes", default="")
    parser.add_argument("--video-ids", default="")
    parser.add_argument("--skill", type=Path)
    parser.add_argument("--result", type=Path, required=True)
    args = parser.parse_args()

    outcome = {
        "state": "FAILED",
        "action": args.action,
        "conversationId": "",
        "projectId": "",
        "entityId": "",
        "targetId": "",
        "uploaded": [],
        "scenes": [],
        "ready": [],
        "missing": [],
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

        args.api_start.mkdir(parents=True, exist_ok=True)
        task_dir = args.api_start.parent
        skill = (
            args.skill if args.skill and Path(args.skill).is_dir() else locate_skill({}, task_dir)
        )
        args.skill = skill
        sys.path.insert(0, str(skill))
        api = load_module("creative_session_api", skill / "creative_session_api.py")

        binding = read_binding(args.api_start)
        config = {
            "taskId": args.task_id,
            "storeId": args.store_id,
            "debugPort": args.debug_port,
            "targetId": str(binding.get("targetId") or ""),
            "conversationId": args.conversation_id or str(binding.get("conversationId") or ""),
            "projectId": args.project_id or str(binding.get("projectId") or ""),
            "expectedEntityId": str(binding.get("expectedEntityId") or ""),
            "mode": "GENERATE",
        }
        if args.message:
            args.message_text = Path(args.message).read_text(encoding="utf-8")
        if args.action == "submit":
            outcome = submit(args, api, config, outcome)
        elif args.action == "resume":
            outcome = resume(args, api, config, outcome)
        elif args.action == "poll":
            outcome = poll(args, api, config, outcome)
        else:
            outcome = fetch(args, api, config, outcome)
        return outcome
    except Exception as failure:  # noqa: BLE001
        outcome["state"] = "FAILED"
        outcome["reason"] = str(failure)[:600]
        return outcome
    finally:
        write_json(args.result, outcome)


if __name__ == "__main__":
    main()
