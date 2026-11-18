# 员工／阶段／任务模型：现状差距

日期：2026-11-18。对象：[employee-stage-task-model.md](employee-stage-task-model.md)（定稿，待实施）。
范围：只读核对，未改代码、未重启、未动数据。运行数据来自 `database/sqlite/unified.sqlite3` 的只读快照（无 `-wal/-shm`，服务当前未在运行）。

## 结论

- §4 的 14 条硬约束：**3 条满足、1 条部分、10 条不满足**。
- §7「必须删掉」的 8 项：**一项都没删**；4 个员工的 `process` 任务在库里全部 `enabled=1`，各带 30 分钟兜底定时，仍在跑。
- §5 的数据模型缺批次表和 `queue_seq`/`last_result`，状态词表是另一套；§6 的页面（两个阶段、待跑队列、运行名单、重跑）没有实现。
- 这不是补几处的距离：**缺「阶段 + 明细任务 + 批次」这一层，且 process 还占着任务位置**，属于结构性重写。

## 一、§4 硬约束对照

| 文档约束 | 现状 | 证据 |
| --- | --- | --- |
| 1 定时只属于拉取任务 | ✗ 4 个 process 任务各带 30 分钟兜底定时，调度器照常触发 | [claims/manifest.json](../backend/agent_platform/employees/claims/manifest.json#L20-L25)、[fba](../backend/agent_platform/employees/fba/manifest.json#L18-L23)、[feedback](../backend/agent_platform/employees/feedback/manifest.json#L20-L25)、[erp_video](../backend/agent_platform/employees/erp_video/manifest.json#L26-L34) |
| 2 拉取只通知、不等待 | ✓ 拉取只 `enqueue`，不等明细 | [feedback/sync.py](../backend/agent_platform/employees/feedback/sync.py#L50-L69) |
| 3 process 不是任务 | ✗ process 是 `task_info` 一行，有定时、执行记录，占 `tasks` 名额 | [queueing/service.py](../backend/agent_platform/queueing/service.py#L73-L82) |
| 4 通知只带业务键 | ✗ 拉取顺带决定 `limit`，process 按它领几条 | [workqueue/dispatch.py](../backend/agent_platform/workqueue/dispatch.py#L7-L19) |
| 5 已在队列/运行的跳过 | ✓ `enqueue` 不重建，`claim` 只取 `PENDING/WAITING` | [workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L9-L25) |
| 6 并发 5、同店 1 | ✗ `tasks` 通道默认 4 且与 process 共用；同店串行只在窗口层（一店一窗），明细队列不判同店 | [settings/queue.py](../backend/agent_platform/settings/queue.py#L6)、[resources/pool.py](../backend/agent_platform/resources/pool.py#L63-L84) |
| 7 窗口/登录失败不算结果 | ✗ 登录没完成直接 `MANUAL → BLOCKED` 终态，无连续次数 | [feedback/process.py](../backend/agent_platform/employees/feedback/process.py#L76-L84)、[service.py](../backend/agent_platform/queueing/service.py#L286-L298) |
| 8 只落三种结果 | ✗ 七态词表 `PENDING/QUEUED/RUNNING/WAITING/BLOCKED/DONE/FAILED`；库里 6 条 BLOCKED、4 条 FAILED、0 条 NEEDS_REVIEW | [workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L5) |
| 9 失败/需人工不自动重跑 | ✗ `settle_category` 自动退避重试；业务类 3 次后转 BLOCKED | [workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L72-L98) |
| 10 重启继续 | ✗ 恢复把 RUNNING 请求写成 NEEDS_REVIEW（当成结果）；`work_item` 完全不重置，RUNNING 条永不被 `claim` | [queueing/recovery.py](../backend/agent_platform/queueing/recovery.py#L6-L22) |
| 11 队列必须落库 | △ 有 `work_item` 表，但无 `queue_seq`、按 id 顺，且只有 process 任务被触发时才消费 | [database/sqlite/schema.sql](../database/sqlite/schema.sql#L457-L476) |
| 12 状态只有一个写入口 | ✗ 拉取 `enqueue/discard`、`_work_item` 结算、员工 action 都写条目 | [workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L9-L38)、[service.py](../backend/agent_platform/queueing/service.py#L275-L299)、[feedback/actions.py](../backend/agent_platform/employees/feedback/actions.py#L16-L18) |
| 13 拉取失败不影响处理 | ✓ 失败也唤醒 process，只排除取消/超时 | [queueing/lifecycle.py](../backend/agent_platform/queueing/lifecycle.py#L48-L63) |
| 14 没有父任务 | ✗ `work_item.run` 的 `task_id` 就是 process 任务，执行记录挂在 process 卡下 | [workqueue/dispatch.py](../backend/agent_platform/workqueue/dispatch.py#L12-L17)、[dispatcher.py](../backend/agent_platform/queueing/dispatcher.py#L85-L100) |

## 二、最关键的六处

1. **process 仍是任务，且是「拉取唤醒 + 30 分钟兜底」的驱动式。** [queueing/lifecycle.py](../backend/agent_platform/queueing/lifecycle.py#L45-L63) 在 `.pull` 结束后按 handler 后缀自动提交 `.process`，正是 §7 第一条要求删除的逻辑。后果：明细只在被唤醒的那一刻成批跑 1–3 条，其余时间队列不动；process 在 `ctx.wait` 期间占着 `tasks` 名额（[feedback/process.py](../backend/agent_platform/employees/feedback/process.py#L236-L241)），与 `work_item.run` 同通道、默认容量 4，四家 process 同时跑就会互相等死（[framework-diagnosis-2026-11-18.md](framework-diagnosis-2026-11-18.md) P0-1 已用内存库复现）。
2. **明细任务表不是文档那张表。** `work_item` 没有 `queue_seq`、`last_result`；`RUNNING` 这个状态从来没代码写入（`claim` 只写 `QUEUED`），所以文档的「运行名单 = `status='RUNNING'`」在这张表上永远为空；「一条明细最多一个活动运行」也无从校验。
3. **结果词表与重试规则直接冲突。** 文档要求 `SUCCEEDED/FAILED/NEEDS_REVIEW`，实现是 `DONE/FAILED/BLOCKED/WAITING`；`WAITING` 会按指数退避自动再跑，业务类 3 次后转 `BLOCKED`。§4.9、§5.4、§8 明确禁止的「自动重跑」「把看不懂写成需人工」都在代码里。
4. **重启继续没有实现。** 恢复流程只处理 `work_request`，`work_item` 不动；若进程死在明细中途，条目停在 `QUEUED`（且不会被 `claim` 第二次的只有 `RUNNING` 情形）或永远无人推进。文档要求「标记中断、放回队首、从确认点继续」三者都没有。
5. **批次模型缺位。** 没有 `detail_task` 的批次表；批次信息散在 `feedback_case_run`、`claim_case_run`、`execution_info.resume_data`，且只有摄影有确认点（[erp_video/process.py](../backend/agent_platform/employees/erp_video/process.py#L43-L45)）。文档要求的「明细必须可重入、可续跑，没有续跑点不许进队列」没有落地。
6. **员工处理结果是「假完成」。** 索赔、FBA 的 `item` handler 无论内部步骤结果如何都返回 `DONE`（[claims/__init__.py](../backend/agent_platform/employees/claims/__init__.py#L21-L37)、[fba/__init__.py](../backend/agent_platform/employees/fba/__init__.py#L17-L33)）；差评的人工重跑把 `case_id` 提交给 process，process 却忽略它、改领队首（[feedback/actions.py](../backend/agent_platform/employees/feedback/actions.py#L16-L18) 对 [process.py](../backend/agent_platform/employees/feedback/process.py#L236-L241)）。这既是 §8「队列空了就把明细标成功」的反例，也让「重跑」按钮和队列脱节。

## 三、§5／§6／§9 的缺口

- §5.1：`task_info` 同时存拉取和处理任务（启用 8 条：4 拉取 + 4 处理），没有 `stage` 列或阶段容器。
- §5.3：无批次表、无 `checkpoint` 列；历史批次只能按员工各自表拼。
- §6：员工页是平铺任务卡，每张卡都有「运行一次／编辑／删除」（[Employees.vue](../frontend/src/views/Employees.vue#L155-L193)）；没有两个阶段、没有队列/运行名单、没有按行「重跑」（只有明细里的 `row_action`，且条件各员工不同）；定时页遍历所有任务，process 也在列（[Schedules.vue](../frontend/src/views/Schedules.vue#L23-L39)）。
- §9：验收脚本反而固化了旧模型——[verification/erp_video_check.py](../verification/erp_video_check.py#L62) 与 [verification/claims_check.py](../verification/claims_check.py#L99-L101) 断言每个员工恰好是 `{*.pull, *.process}`。按文档验收，这些检查要一起改。

## 四、运行数据旁证（unified.sqlite3 快照）

| 事实 | 数值 |
| --- | --- |
| `task_info` 行数 / 启用中 | 20 / 8（4 拉取 + 4 处理，处理均带 30 分钟兜底） |
| `work_item` 行数 | 32：feedback 18 DONE + 4 BLOCKED；claims 6 DONE；erp_video 2 BLOCKED + 2 FAILED |
| `work_item` 中 `RUNNING` / `NEEDS_REVIEW` / `SUCCEEDED` | 0 / 0 / 0 |
| `work_item` 中 `BLOCKED` / `FAILED` | 6 / 4 |
| process 执行残留 `RUNNING` | 41（erp_video 37 + feedback 4） |

旁证解释：队列里已经出现文档禁止的结果词；「运行名单」在数据上不存在；41 条 process 执行卡在 RUNNING，说明中断只被当时进程当孤儿收尾，重启后既没有「中断」态也没有续跑。

## 五、要收口需要动的地方（供决策，不是实施）

- 删：4 个 `*.process` 任务行与 manifest 段；`lifecycle` 的 `.pull→.process` 唤醒；30 分钟兜底定时；`work_item` 的 `WAITING/BLOCKED`；`settle_category` 的自动重试；claims/fba `item` 恒 `DONE`；`workqueue/dispatch.py` 把 process 的 `task_id` 传给明细。
- 建：`detail_task`（`queue_seq`、五态、`attempts`、`last_result`）+ `detail_run`（批次、`checkpoint`、理由、证据）；独立于任务队列的 process 泵（或调度器直接驱动明细队列）；拉取只 `enqueue`；员工页两阶段与队列/运行名单。
- 不动：窗口只走 `ctx.window_for/step_window`、`resources/queueing` 的边界（AGENTS.md 硬约束）；明细执行仍由 `queueing` 提交，员工不自己排队开窗。

## 六、三个方案（一行一个取舍）

- A 只把 process 从任务里拿掉、改成常驻泵：改动最小，先解死锁，但 `work_item` 词表、批次表、页面仍不合模型。
- B 按文档整体重写 workqueue → `detail_task/detail_run`，同时改 manifest／lifecycle／scheduler／api／页面／验收脚本：一次到位，面最大，需要一次停机迁移。
- C 先做数据与状态机（表、五态、重启继续、禁止自动重跑），页面和 process 删除放到第二步：队列能按 §9 先验收，但页面还要再做一轮。

待你决定选哪个（或只指定其中一项先做）。
