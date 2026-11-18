"""差评处理：逐条处理一个差评，返回成功、失败或需人工。

窗口/登录未就绪时抛 RetryLater 或让 WindowUnavailable 透传，由处理阶段泵回队尾。
原则：先写原因，再截图。截图只是辅助证据，失败就跳过，不能影响原因落库。
"""
import json

from . import delivery, fbm, pages, repository
from .bindings import url_for
from .classify import classify
from ...executions.context import WindowUnavailable
from ...tools import sellercentral as market
from ...workqueue import RetryLater

REPORT_STATUSES = {"SUBMITTED", "REMOVED"}


def account_chooser(state):
    """亚马逊的「切换账户 / 选取账户」页：只有账号卡片，点了也不跳转。"""
    text = f"{state.get('title') or ''} {state.get('text') or ''}"
    return any(marker in text for marker in
               ("切换账户", "切換帳戶", "Konten wechseln", "選取帳戶", "添加账户", "Konten hinzufügen"))


def from_removal(removal):
    """亚马逊那边的申请状态 → 本地状态与可读结论；还没申请过时返回 None。"""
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


def register(manager):
    async def capture(ctx, shop, case, label, evidence):
        """理由已经落库之后才截图；失败直接跳过。"""
        try:
            shot = await pages.screenshot(ctx, shop, label)
        except Exception:
            return
        path = shot.get("path") if isinstance(shot, dict) else None
        if path:
            evidence["screenshot"] = path
            repository.update_case(manager, case["id"],
                                   evidence=json.dumps(evidence, ensure_ascii=False))

    async def process_case(ctx, case, decisions):
        """处理一条差评，返回 (状态, 原因, 是否可回传)。"""
        login_wait = manager.timing_settings.read()["login_wait_seconds"]
        evidence = {}
        repository.set_execution(manager, case["id"], ctx.id)
        if not url_for(case["marketplace_id"]):
            return "MANUAL", f"站点 {case['marketplace_id']} 没有对应的 Seller Central 地址", False
        try:
            running = await ctx.running_windows(case["sid"])
        except WindowUnavailable:
            raise
        except Exception as exc:
            return "MANUAL", str(exc), False
        if running:
            return "MANUAL", "该店铺的窗口已在运行（不是工作台开的），请先在紫鸟里关闭它再处理", False
        lease = await ctx.step_window(case["sid"])
        shop = lease["shop_id"]
        try:
            site_trace = []
            try:
                state, _code = await market.prepare(ctx, shop, case["marketplace_id"], login_wait,
                                                    trace=site_trace)
            except Exception as exc:
                evidence = {"site_trace": site_trace[:12]}
                await capture(ctx, shop, case, f"feedback-prepare-{case['order_id']}", evidence)
                return "MANUAL", f"打开店铺站点失败：{exc}", False

            if state.get("gate") != "LOGGED_IN":
                reason = {"BLOCKED": "亚马逊反爬拦截（Robot Check）",
                          "CAPTCHA": "出现验证码"}.get(state.get("gate"), "登录没有完成")
                evidence = {"url": state.get("loginHref"), "gate": state.get("gate"),
                            "emailFilled": state.get("emailFilled"),
                            "passwordFilled": state.get("passwordFilled"),
                            "otpFilled": state.get("otpFilled")}
                await capture(ctx, shop, case, f"feedback-login-{case['order_id']}", evidence)
                return "MANUAL", f"{reason}，{login_wait} 秒内没有等到紫鸟自动登录，需要人工登录", False

            try:
                await pages.open(ctx, shop, case["marketplace_id"])
                target = str(case["marketplace_id"])
                current = ""
                site_trace = []
                for attempt in range(2):
                    try:
                        current = str((await fbm.context(ctx, shop)).get("marketplaceId") or "")
                    except Exception:
                        current = ""
                    if current == target:
                        break
                    if attempt == 0:
                        code = market.MARKET_CODES.get(target)
                        try:
                            await market.switch_market(ctx, shop, code, login_wait, trace=site_trace)
                            await pages.open(ctx, shop, case["marketplace_id"])
                        except Exception as exc:
                            site_trace.append({"step": "switch-error", "error": str(exc)[:120]})
                if current != target:
                    evidence = {"site": {"target": target, "actual": current},
                                "site_trace": site_trace[:12]}
                    await capture(ctx, shop, case, f"feedback-site-{case['order_id']}", evidence)
                    return "MANUAL", f"站点没有切到目标：当前 {current or '未知'}，目标 {target}", False
                state = await ctx.tool("browser.read", shop=shop)
            except Exception as exc:
                await capture(ctx, shop, case, f"feedback-{case['order_id']}", evidence)
                return "MANUAL", f"打开反馈页失败：{exc}", False

            kind = pages.page_kind(state)
            evidence = {"url": state.get("url"), "title": state.get("title")}
            if kind == "login":
                if account_chooser(state):
                    return "MANUAL", "登录态失效：停在亚马逊「切换账户」页，点账号卡片不跳转，需要人工登录", False
                state = await market.wait_login(ctx, shop, login_wait)
                if state.get("switchAccount"):
                    return "MANUAL", "登录态失效：停在亚马逊「切换账户」页，点账号卡片不跳转，需要人工登录", False
                if state.get("gate") == "LOGGED_IN":
                    try:
                        await pages.open(ctx, shop, case["marketplace_id"])
                        state = await ctx.tool("browser.read", shop=shop)
                        kind = pages.page_kind(state)
                        evidence = {"url": state.get("url"), "title": state.get("title")}
                    except Exception as exc:
                        return "MANUAL", f"登录后打开反馈页失败：{exc}", False
                if kind == "login":
                    return "MANUAL", "页面跳到了登录页，紫鸟自动登录没有通过，需要人工登录", False

            # 页内接口优先：按订单号直接定位，并先看亚马逊那边有没有移除申请记录。
            try:
                feedback = await fbm.find(ctx, shop, case["order_id"])
                if feedback is None:
                    where = {}
                    try:
                        where = await fbm.context(ctx, shop)
                    except Exception:
                        pass
                    evidence.update(api={"lookup": "not_found", "context": where})
                    return ("MANUAL",
                            f"反馈列表里没有订单 {case['order_id']}（接口查了前 500 条；"
                            f"当前站点 {where.get('marketplaceId') or '未知'}，"
                            f"目标是 {case['marketplace_id']}）", False)
                removal = await fbm.removal(ctx, shop, feedback["feedbackId"])
            except Exception as exc:
                evidence.update(api={"error": str(exc)})
                return "MANUAL", f"反馈接口查询失败：{exc}", False

            verdict = from_removal(removal) if removal else None
            if verdict:
                status, reason = verdict
                evidence.update(api=removal, feedback=feedback)
                return status, reason, True

            # 提交前再核对一次站点：用亚马逊自己的 marketplaceId，和界面语言无关。
            where = {}
            for _ in range(3):
                try:
                    where = await fbm.context(ctx, shop)
                except Exception as exc:
                    where = {"error": str(exc)}
                if str(where.get("marketplaceId") or "") == str(case["marketplace_id"]):
                    break
                await ctx.sleep(2)
            if str(where.get("marketplaceId") or "") != str(case["marketplace_id"]):
                evidence["site"] = {"target": case["marketplace_id"], "actual": where}
                return ("MANUAL",
                        f"提交前核对站点失败：当前站点 {where.get('marketplaceId') or '未知'}，"
                        f"目标是 {case['marketplace_id']}", False)
            decision = decisions.get(case["id"]) or {}
            try:
                sent = await fbm.submit(ctx, shop, feedback["feedbackId"], decision.get("reason"))
            except Exception as exc:
                return "MANUAL", f"提交移除申请失败：{exc}", False
            evidence["submit"] = {k: sent.get(k) for k in ("status", "body")}
            if not 200 <= int(sent.get("status") or 0) < 300:
                return ("MANUAL",
                        f"亚马逊拒绝了移除申请（HTTP {sent.get('status')}）："
                        f"{str(sent.get('body'))[:160]}", False)
            for _ in range(5):
                await ctx.sleep(2)
                verdict = from_removal(await fbm.removal(ctx, shop, feedback["feedbackId"]))
                if verdict:
                    break
            if verdict:
                status, reason = verdict
                return status, reason, True
            return "MANUAL", "移除申请已发出，但亚马逊没有回 Case 编号，请人工核对", False
        finally:
            try:
                await ctx.release(lease["id"])
            except Exception:
                pass

    async def deliver(ctx, case):
        try:
            evidence = json.loads(case["evidence"] or "{}")
        except (TypeError, ValueError):
            evidence = {}
        ok = await delivery.deliver(manager, ctx, case, case["status"], case["reason"], evidence)
        if ok:
            repository.set_step(manager, case["id"], "DONE")
        return ok

    async def item(ctx):
        case_id = str(ctx.input.get("case_id") or ctx.input.get("business_key") or "")
        if not case_id:
            return {"result": "FAILED", "reason": "条目缺少 case_id", "evidence": {}}
        case = repository.by_id(manager, int(case_id))
        if case is None:
            return {"result": "FAILED", "reason": f"差评 {case_id} 不存在", "evidence": {}}
        decisions = await classify(ctx, [case])
        try:
            status, reason, reportable = await process_case(ctx, case, decisions)
        except (RetryLater, WindowUnavailable):
            raise
        except Exception as exc:
            # 窗口/页面异常交给处理阶段回队尾，不在这里判业务失败。
            raise RetryLater(f"{type(exc).__name__}: {exc}"[:300]) from exc
        repository.mark(manager, case["id"], status, reason, {})
        if status in REPORT_STATUSES and reportable:
            if await deliver(ctx, repository.by_id(manager, case["id"])):
                ctx.log("feedback_processed", {"case": case["order_id"], "status": status})
                return {"result": "SUCCEEDED", "reason": reason, "evidence": {}}
            raise RetryLater("回传失败，等待重试")
        if status == "MANUAL":
            ctx.log("feedback_processed", {"case": case["order_id"], "status": status,
                                            "reason": reason})
            return {"result": "NEEDS_REVIEW", "reason": reason, "evidence": {}}
        ctx.log("feedback_processed", {"case": case["order_id"], "status": status})
        return {"result": "SUCCEEDED", "reason": reason, "evidence": {}}

    manager.register("feedback.item", item)
