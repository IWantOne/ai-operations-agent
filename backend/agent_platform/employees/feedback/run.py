"""差评处理：逐条处理一个差评，返回 Succeeded / Failed / NeedsReview。

窗口由 runner 整段借好（needs_window=true），这里不再申请或归还窗口。
登录态未就绪、账号选择页、站点不符抛 WindowNotReady；提交前先 mark_submitted。
"""
import asyncio
import json

from ...framework.results import Failed, NeedsReview, Succeeded, WindowNotReady
from ...tools import sellercentral as market
from . import delivery, fbm, pages, repository
from .bindings import url_for
from .classify import classify

REPORTABLE = {"SUBMITTED", "REMOVED"}
BUSINESS_STATUS = {"SUBMITTED": "SUBMITTED", "REMOVED": "REMOVED", "REJECTED": "REJECTED",
                   "FAILED": "FAILED", "REVIEW": "NEEDS_REVIEW"}


def account_chooser(state):
    """亚马逊的「切换账户 / 选取账户」页：只有账号卡片，点了也不跳转。"""
    text = f"{state.get('title') or ''} {state.get('text') or ''}"
    return any(marker in text for marker in
               ("切换账户", "切換帳戶", "Konten wechseln", "選取帳戶", "添加账户", "Konten hinzufügen"))


def from_removal(removal):
    """亚马逊那边的申请状态 → (结果, 可读结论)；还没申请过时返回 None。"""
    case_id = str(removal.get("caseId") or "")
    state = str(removal.get("outputState") or "")
    # ELIGIBLE / caseId 0 表示“可以申请但还没申请”，要继续走提交。
    if state == "ELIGIBLE" or case_id in {"", "0"}:
        return None
    if "REMOVED" in state:
        return "REMOVED", f"亚马逊已受理并移除此反馈（Case {case_id}）"
    if "RETAINED" in state or "REJECTED" in state:
        return "REJECTED", f"亚马逊审核后保留此反馈（Case {case_id}）"
    return "SUBMITTED", f"移除申请已有记录（Case {case_id}，状态 {state or '处理中'}）"


async def capture(ctx, case, label, evidence):
    """理由已经落库之后才截图；截图是辅助证据，失败写进证据但不影响业务结果。"""
    try:
        shot = await ctx.browser("screenshot", label=label)
    except Exception as exc:
        evidence["screenshot_error"] = f"{type(exc).__name__}: {exc}"
    else:
        path = shot.get("path") if isinstance(shot, dict) else None
        if path:
            evidence["screenshot"] = path
    repository.update_case(ctx.services.store, case["id"],
                           evidence=json.dumps(evidence, ensure_ascii=False))


async def process_case(ctx, case, decisions):
    """处理一条差评，返回 (结果, 原因, 是否回传, 证据)。

    结果：SUBMITTED / REMOVED / REJECTED / FAILED / REVIEW / WINDOW。
    """
    store = ctx.services.store
    login_wait = ctx.services.timing.read()["login_wait_seconds"]
    evidence = {}
    if not url_for(case["marketplace_id"]):
        return "FAILED", f"站点 {case['marketplace_id']} 没有对应的 Seller Central 地址", False, evidence

    site_trace = []
    try:
        state, _code = await market.prepare(ctx, case["marketplace_id"], login_wait, trace=site_trace)
    except ValueError:
        raise
    except Exception as exc:
        if any(marker in str(exc) for marker in ("登录态失效", "切换账户", "站点")):
            return "WINDOW", f"打开店铺站点失败：{exc}", False, {"site_trace": site_trace[:12]}
        raise
    if state.get("gate") != "LOGGED_IN":
        reason = {"BLOCKED": "亚马逊反爬拦截（Robot Check）",
                  "CAPTCHA": "出现验证码"}.get(state.get("gate"), "登录没有完成")
        evidence = {"url": state.get("loginHref"), "gate": state.get("gate"),
                    "emailFilled": state.get("emailFilled"),
                    "passwordFilled": state.get("passwordFilled"),
                    "otpFilled": state.get("otpFilled")}
        await capture(ctx, case, f"feedback-login-{case['order_id']}", evidence)
        return "WINDOW", f"{reason}，{login_wait} 秒内没有等到紫鸟自动登录，需要人工登录", False, evidence

    await pages.open(ctx, case["marketplace_id"])
    target = str(case["marketplace_id"])
    current = ""
    site_trace = []
    for attempt in range(2):
        try:
            current = str((await fbm.context(ctx)).get("marketplaceId") or "")
        except Exception as exc:
            site_trace.append({"step": "context-error",
                               "error": f"{type(exc).__name__}: {exc}"})
            current = ""
        if current == target:
            break
        if attempt == 0:
            code = market.MARKET_CODES.get(target)
            try:
                await market.switch_market(ctx, code, login_wait, trace=site_trace)
                await pages.open(ctx, case["marketplace_id"])
            except Exception as exc:
                site_trace.append({"step": "switch-error", "error": str(exc)[:120]})
    if current != target:
        evidence = {"site": {"target": target, "actual": current},
                    "site_trace": site_trace[:12]}
        await capture(ctx, case, f"feedback-site-{case['order_id']}", evidence)
        return "WINDOW", f"站点没有切到目标：当前 {current or '未知'}，目标 {target}", False, evidence

    state = await ctx.browser("read")
    kind = pages.page_kind(state)
    evidence = {"url": state.get("url"), "title": state.get("title")}
    if kind == "login":
        if account_chooser(state):
            return "WINDOW", "登录态失效：停在亚马逊「切换账户」页，点账号卡片不跳转，需要人工登录", False, evidence
        state = await market.wait_login(ctx, login_wait)
        if state.get("switchAccount"):
            return "WINDOW", "登录态失效：停在亚马逊「切换账户」页，点账号卡片不跳转，需要人工登录", False, evidence
        if state.get("gate") == "LOGGED_IN":
            await pages.open(ctx, case["marketplace_id"])
            state = await ctx.browser("read")
            kind = pages.page_kind(state)
            evidence = {"url": state.get("url"), "title": state.get("title")}
        if kind == "login":
            return "WINDOW", "页面跳到了登录页，紫鸟自动登录没有通过，需要人工登录", False, evidence

    # 页内接口优先：按订单号直接定位，并先看亚马逊那边有没有移除申请记录。
    feedback = await fbm.find(ctx, case["order_id"])
    if feedback is None:
        where = {}
        try:
            where = await fbm.context(ctx)
        except Exception as exc:
            where = {"error": str(exc)}
        evidence.update(api={"lookup": "not_found", "context": where})
        return ("FAILED",
                f"反馈列表里没有订单 {case['order_id']}（接口查了前 500 条；"
                f"当前站点 {where.get('marketplaceId') or '未知'}，"
                f"目标是 {case['marketplace_id']}）", False, evidence)
    removal = await fbm.removal(ctx, feedback["feedbackId"])

    verdict = from_removal(removal) if removal else None
    if verdict:
        result, reason = verdict
        evidence.update(api=removal, feedback=feedback)
        return result, reason, result in REPORTABLE, evidence

    # 提交前再核对一次站点：用亚马逊自己的 marketplaceId，和界面语言无关。
    where = {}
    for _ in range(3):
        try:
            where = await fbm.context(ctx)
        except Exception as exc:
            where = {"error": str(exc)}
        if str(where.get("marketplaceId") or "") == str(case["marketplace_id"]):
            break
        await asyncio.sleep(2)
    if str(where.get("marketplaceId") or "") != str(case["marketplace_id"]):
        evidence["site"] = {"target": case["marketplace_id"], "actual": where}
        return ("WINDOW",
                f"提交前核对站点失败：当前站点 {where.get('marketplaceId') or '未知'}，"
                f"目标是 {case['marketplace_id']}", False, evidence)

    decision = decisions.get(case["id"]) or {}
    ctx.mark_submitted()
    sent = await fbm.submit(ctx, feedback["feedbackId"], decision.get("reason"))
    evidence["submit"] = {key: sent.get(key) for key in ("status", "body")}
    if not 200 <= int(sent.get("status") or 0) < 300:
        return ("REVIEW",
                f"亚马逊拒绝了移除申请（HTTP {sent.get('status')}）："
                f"{str(sent.get('body'))[:160]}", False, evidence)
    verdict = None
    for _ in range(5):
        await asyncio.sleep(2)
        verdict = from_removal(await fbm.removal(ctx, feedback["feedbackId"]))
        if verdict:
            break
    if verdict:
        result, reason = verdict
        return result, reason, result in REPORTABLE, evidence
    return "REVIEW", "移除申请已发出，但亚马逊没有回 Case 编号，请人工核对", False, evidence


async def run(item, ctx):
    store = ctx.services.store
    case_id = str(item.payload.get("case_id") or "")
    if not case_id.isdigit():
        return Failed(f"条目缺少有效 case_id：{case_id or '空'}")
    case = repository.by_id(store, int(case_id))
    if case is None:
        return Failed(f"差评 {case_id} 不存在")
    decisions = await classify(ctx, [case])
    kind, reason, reportable, evidence = await process_case(ctx, case, decisions)
    if kind == "WINDOW":
        raise WindowNotReady(reason)
    repository.mark(store, case["id"], BUSINESS_STATUS[kind], reason, evidence)
    if kind in REPORTABLE and reportable:
        ctx.mark_submitted()
        await delivery.deliver(ctx, repository.by_id(store, case["id"]),
                                BUSINESS_STATUS[kind], reason, evidence)
        repository.set_step(store, case["id"], "DONE")
    ctx.log("feedback_processed", {"case": case["order_id"], "status": kind})
    if kind in REPORTABLE:
        return Succeeded(evidence=reason)
    if kind == "REVIEW":
        return NeedsReview(reason)
    return Failed(reason)
