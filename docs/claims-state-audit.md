# 索赔状态审计：PRD 七态与框架执行状态的偏离清单

日期：2026-11-16。范围：`employees/claims/`、`api/server.py`、`schema`、`detail`、验收脚本。
> 2026-11-16 已按方案 A 实施：台账只存七态，处理阶段单列，批次取执行状态。本文保留为改造前审计记录。

结论：索赔员工不是"少改一处"，而是把**业务状态、流程阶段、执行结果**压进了同一套词表；按 PRD 七态衡量，共 10 处偏离，其中 2 处越出了员工边界。

## 1. PRD 七态的实际落地

| PRD 状态 | 有写入路径 | 写在哪 |
| --- | --- | --- |
| NOT_SUBMITTED | 无 | 台账默认是 `INBOX`，不是它 |
| SUBMITTED_PENDING | 有 | `erp_status`（report.py:68,110），不在 `claim_case.state` |
| NO_ACTION_REQUIRED | 有 | `erp_status`（report.py:43,45,110） |
| REIMBURSEMENT_INITIATED | 无 | — |
| REIMBURSED | 无 | — |
| DENIED | 无 | — |
| CASE_CLOSED_NO_REPLY | 无 | — |

七态定义只在 `claims/client.py:15-16` 存在，用途仅是该接口出参校验（client.py:128）；全系统没有任何亚马逊 Case 状态回查，所以后四态没有事实来源。

## 2. 索赔员工的 10 处偏离

### 状态模型

1. **台账状态自造 9 态**：`rules.py:14-21` 定义 `INBOX / VERIFIED / BLOCKED / SUBMITTED_VERIFIED / SUBMISSION_UNKNOWN / ACKNOWLEDGED / UNKNOWN / REJECTED / SOURCE_CHANGED`；PRD 七态一个都没进台账。`schema.sql:249` 默认值也是 `INBOX`。
2. **一个字段兼作排队指令**：`state` 同时决定"下个任务取谁"——`check.py:41,48` 取 `INBOX/BLOCKED`，`submit.py:60,62` 取 `VERIFIED`，`report.py:53,106` 取 `SUBMITTED_VERIFIED`，`repository.py:45,106,115` 按状态筛重试和回填。业务状态一旦改为七态，这四个 handler 全部失去取数条件。
3. **同一行还有三套状态**：`state` 之外有 `writeback_state`（`ACKNOWLEDGED/REJECTED/UNKNOWN`，report.py:59-61,77,104）、`erp_status`（`SUBMITTED_PENDING/NO_ACTION_REQUIRED`）、`inquiry_status`（页面原值）。`rules.py:14-21` 把前两套词表合并成一个 labels 映射，`UNKNOWN/REJECTED` 在台账里永远不会出现，只出现在 writeback_state。
4. **死状态**：`SOURCE_CHANGED`（rules.py:17,21）和 `SourceChanged` 异常（client.py:22-23）从未被写入或抛出，是旧设计残留。

### 执行状态混淆

5. **批次状态用了业务态**：`repository.mark` 把同一个业务状态写进 `claim_case_run.status`（repository.py:64-66），`detail.py` 又没有声明 `run_status`；前端 `TaskDetail.vue:26` 于是回退到业务 labels（`TaskDetail.vue:187-188`），批次执行显示成"待核验/核验通过/已回填"，而不是 `executions/status.py` 的结果。
6. **"完成"定义错位**：`detail.py:19` 用 `completed: ["ACKNOWLEDGED"]`，把"Case 已回填 ERP"当成业务完成；PRD 的 `REIMBURSED / DENIED / CASE_CLOSED_NO_REPLY` 没有落点，明细永远看不到赔付结局。

### 边界越界

7. **api 层按员工特判**：`api/server.py:149-162` 为索赔写死 `retry_claim`，直接 `manager.store.one` 读 `claim_case`，再调 `repository.requeue`；`:133-145` 的差评 `retry_case` 更直接 `store.update("feedback_case", ...)`。业务 SQL 出了员工 `repository.py`，动作名也进了 `ACTIONS`（server.py:24）。
8. **两个日志事件未登记**：`claim_adopted`（check.py:159）、`claim_failed_writeback`（report.py:111,118）不在 `logs/catalog.py:42-45`，按 `catalog` 规则落成"未登记事件"，筛查看不到。
9. **文档与验收把自造状态写成规范**：`docs/porting-analysis.md:111-112` 把 `INBOX → … → ACKNOWLEDGED` 写成"当前框架落点"；`verification/claims_check.py:105-126,245-264` 用断言锁定 `INBOX/BLOCKED/SUBMITTED_VERIFIED`，改状态会先挂脚本。
10. **同一事件三种形状**：`claim_submitted` 在 submit.py:64（批次无活）、:172（单条成功）、:187（批次汇总）载荷不同，日志按事件聚合时无法判断是单条还是批次。

## 3. 其他员工的同类问题

| 员工 | 状态 | 结论 |
| --- | --- | --- |
| 索赔 | `claim_case.state` 9 态 + `claim_case_run.status` 同值 | 本次偏离主体 |
| 差评 | `feedback_case.status` 5 态（NEW/MANUAL/SUBMITTED/REMOVED/REJECTED），`feedback_case_run.status` 同值（feedback/repository.py:40-48），`detail.py` 未声明 `run_status` | 与索赔同病：批次用业务词表 |
| 摄影 | `erp_video_requirement.status` 6 态（文档已定义），但批次正确声明 `run_status: execution_status.run_status()`（erp_video/detail.py:123） | **正确样板**，可作为改法参考 |
| FBA | 候选 `state` 20+ 判定词，批次另有 `STARTED/UPLOADED/VERIFIED/UNKNOWN`（fba/submit.py:230-310） | 状态多但未进明细，风险低于索赔/差评 |

## 4. 改法（未动代码，等你选）

- **A（推荐）台账只存七态**：`status` 改为 PRD 七态；流程阶段另立 `step`（`INBOX/VERIFIED/BLOCKED/SUBMISSION_UNKNOWN`），只用于排队和内部流转、不冒充业务状态；`claim_case_run.status` 改存执行状态；删 `writeback_state`，`erp_status` 只保留最后一次回传的七态。影响：schema、4 个 handler、detail、api 的 retry 分支、verification 脚本。
- **B 折中**：保留现字段但改名为 `step`，新增 `status` 七态并行写；改动比 A 小，但两列并存，容易再次混用。
- **C 只修显示**：批次改用执行状态、明细把流程态映射成七态展示；不动库，成本最低，但七态仍无事实来源，等于承认台账继续偏离 PRD。

## 5. 交接（5 行）

- 当前状态：审计完成；2026-11-16 已按方案 A 实施，离线校验通过。
- 已改文件：详见 `docs/handoff/2026-11-16-claims-state.md`。
- 未完成：8765 服务尚未重启，旧代码仍在运行。
- 下一步：重启后核对明细「状态 / 处理阶段」两列与七态汇总。
- 待你决定：是否补亚马逊 Case 状态回查；是否同步改差评的批次状态。
