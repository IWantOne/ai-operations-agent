# 任务 07：索赔员工（claims）迁移

> 发给 DeepSeek：本文件 + `task-06-09-common.md`。先读两份文件，按 ai-rules 开工前四步回复，等"改"。

## 现状（设计方已读）
- 拉取：`sync.py` 的 `claims.pull`：从智易飞拉待索赔记录（`client.pending`），写入 `claim_case`，再 `notify`。
- 处理：`item.py` 的 `claims.item` = `run_step("claims.check")` → `run_step("claims.submit")` → `run_step("claims.report")`。
  - `check.py`：借窗，在卖家后台核查货件和数量，下载材料（`materials.py`）。
  - `submit.py`：借窗，上传附件并提交索赔。
  - `report.py`：写回智易飞（`client.writeback / followup`）。
- 员工自己的重试：`repository.retry_candidates`、`rules.retryable / text_blocked`，以及配置里的 `claim_blocked_retry_seconds`、`claim_text_retry_seconds`。

## 迁移
| 新文件 | 来自 | 要点 |
|---|---|---|
| `pull.py` | `sync.py` | 每条返回 `Item(business_key=str(source_id), sid, payload={"claim_id": ...})` |
| `run.py` | `item.py` | 依次调用 `check(item, ctx)` → `submit(item, ctx)` → `report(item, ctx)`，都是普通 async 函数，**同一个窗口**连续用。每步完成后 `save_progress({"stage": ...})`，续跑时跳过已完成的步骤 |
| `check.py` | — | 只读核查。下载材料走 `ctx.call(..., readonly=True)` |
| `submit.py` | — | 点"提交"**之前** `ctx.mark_submitted()` |
| `report.py` | — | 写回 ERP 是写操作，`readonly=False` |
| 删除 | `item.py`、各文件里的 `register`、`retry_candidates`、`requeue`、`by_step`、`rules.retryable / text_blocked` 里**只为重排服务**的部分、两个 `*_retry_seconds` 配置读取 | |

## 结果映射
| 原来的情况 | 新结果 |
|---|---|
| 提交成功并写回 | `Succeeded("Case ID X")` |
| `quantity_problem` / `attachment_problem` / 材料缺失 | `Failed(原因)` |
| 原来标 BLOCKED、要等一段时间再试的（`retryable`） | `Failed(原因 + "，可稍后人工重跑")`。**不再自动重排** |
| 页面文本冲突、需要人判断 | `NeedsReview(原因)` |
| `ORIGIN_MISMATCH` / 未登录 | `WindowNotReady(原因)` |
| 提交后写回失败 | 已 `mark_submitted`，框架会判 `NeedsReview` |

⚠️ 原来"自动等一段时间再试"的行为会消失（用户 2026-11-18 已同意）。施工方迁移时，把 `rules.retryable` 原来覆盖的原因清单原样抄进交接文件，由用户决定其中哪些其实属于临时故障（`Transient`）。

## 测试 `tests/employees/test_claims.py`
pull 返回 Item；run 成功路径（三步依次执行）；`quantity_problem` 判 Failed；续跑时 `progress={"stage":"submitted"}` 只执行 report；submit 之前 `ctx.submitted` 为 True。

---
## 交接记录（施工方填写）

1. **当前状态**：claims 已迁成 manifest + pull.py + run.py；check/submit/report 共用 runner 借好的窗口；员工自查重试已删除；`item.py`、`sync.py` 已删除。测试 5 passed；全量 pytest 3 failed / 104 passed（T16/T17/T18），失败信息只涉及 erp_video，不含 claims；T22 通过；rg 0 命中；window_boundary_check 通过。服务未重启、未开紫鸟窗口、未跑真实业务。
2. **改了哪些文件**：`claims/manifest.json`、`__init__.py`、`pull.py`（新）、`run.py`（新）、`check.py`、`submit.py`、`report.py`、`rules.py`、`repository.py`、`client.py`、`materials.py`；删除 `claims/item.py`、`claims/sync.py`；`backend/tests/employees/test_claims.py`（新）；`backend/tools/list_old_details.py`（共用只读脚本，已存在时未改）；`deploy/sql/2026-11-19-drop-old-claims-details.py`（新）；`application.py`（services 加 timing/integrations）；`tools/effiseller.py`（新增 client_for）；`framework-spec.md` §4；`tests/test_runner.py`（新增 1 条 services 装配用例）。**清单外必要改动**：`backend/agent_platform/employees/__init__.py` 原文件仍在 import 任务 05 已删除的 `settings.load_tasks`，导致任何员工子模块都无法导入；已改成一层 docstring（只删死 loader，无业务逻辑）。
3. **测试输出摘要**：`pytest tests/employees/test_claims.py -q` → `5 passed`；`pytest tests -q` → `3 failed, 104 passed`；失败仅 T16（erp_video pull workqueue）、T17（erp_video 找不到 video 包）、T18（既有其他文件吞异常），三者均不含 claims；T22 通过。`rg` → exit 1（0 命中）。`python verification/window_boundary_check.py` → 通过。
4. **没做完的**：正式库旧明细尚未删除；已用 `deploy/sql/2026-11-19-drop-old-claims-details.py` 在 `trial.sqlite3` 演练：claims 26→0，其他员工 22→22，claim_case 69→69；第二次运行 0 条并输出“无可删除”。`unified.sqlite3` 与 `unified.backup-2026-11-18.sqlite3` 未执行、mtime 未变（均为 2026-11-18 22:49:40）。`verification/claims_check.py`、`stage_model_check.py` 已失效，本任务未改；未做真实业务冒烟。
5. **需要我决定的**：① 两个 `*_retry_seconds` 已无员工读取，但 `settings/timing.py` 与前端入口仍在，建议另开任务清理；② 是否对正式库 `unified.sqlite3` 执行同一个清理脚本；③ `employees/__init__.py` 的清单外改动是否接受。

### ctx.services / client_for 接口（fba、video 按此使用）

- `ctx.services` 由 `application.py` 构造：`SimpleNamespace(store=Store, connections=Connections, timing=TimingSettings(store), integrations=IntegrationSettings(store))`，四个属性都只读。
- `ctx.services.timing.read()`：与 `TimingSettings.read()` 同一份 dict，含 `erp_timeout_seconds`、`login_wait_seconds`、`integration_timeout_seconds` 等；员工不得写。
- `ctx.services.integrations.read(provider)`：与 `IntegrationSettings.read(provider)` 同一份明文配置 dict；智易飞返回 `base_url`、`app_id`、`app_secret`。员工不得调用 `save`。
- `from agent_platform.tools.effiseller import client_for`；`erp = client_for(ctx.services)`：返回与旧 `build_client(manager)` 等价的 `EffisellerClient`，超时取 `services.timing.read()["erp_timeout_seconds"]`。旧 `build_client` 原样保留。
- fba 已按此使用；video 若需要智易飞客户端也走这个入口，不在员工内读配置。

### 最终结果映射

| 情况 | 结果 |
|---|---|
| 提交成功并写回 ERP | `Succeeded("Case ID X")` |
| 数量不合格 / 页面不一致 / 材料缺失或校验失败 / 缺件 / 提交前业务失败 | `Failed(原因 + "，可稍后人工重跑")` |
| `亚马逊没有返回差异` / `亚马逊标记该货件不符合调查资格` | `Failed(原因)`（不加“可重跑”） |
| 亚马逊已有 Case（人工开过） | 沿用 Case，继续写回；最终 `Succeeded("Case ID X")` |
| 页面文本冲突 / 提交控件变化 / 草稿被拒 | `NeedsReview(原因)` |
| 提交后没有读到 Case | `NeedsReview("提交后没有读到 Case 编号")` |
| 未登录 / ORIGIN_MISMATCH / IDENTITY_CHANGED | `WindowNotReady(原因)` |
| 网络/超时（`is_transient` 清单） | 只读调用由框架重试，耗尽抛 `Transient` |
| 提交后写回失败/异常 | 已 `mark_submitted`，框架判 `NeedsReview` |
| 续跑 `progress={"stage":"submitted"}` | 只执行 report |

### 旧明细只读结果（`python backend/tools/list_old_details.py claims`）

- 共 26 条，全部 `SUCCEEDED`；payload 字段均只有 `claim_id`；最近批次 checkpoint 均为空（无 `_submitted`）。
- detail id 1–22 → claim_case 48–69；detail id 45–48 → claim_case 5、10、14、19。
- 建议：**26 条全部丢弃**。理由：旧明细已是终态且不会再次被领取；新 pull 按 `source_claim_id` 生成新明细；业务表 48–69 仍是 BLOCKED/NOT_SUBMITTED，5/10/14/19 已是 CLOSED/NO_ACTION，均不该由旧明细驱动。
- 无需保留项：没有 `_submitted` 确认点；payload 虽可被新 run 识别，但旧明细终态不会重跑。

