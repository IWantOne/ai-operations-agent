# 框架现状梳理与问题清单

日期：2026-11-18。范围：`backend/agent_platform` 的当前代码，以及 `docs/architecture.md`、`docs/queue-window-model.md`、`AGENTS.md` 的口径。只做梳理，不改代码。

## 结论先行

1. **任务层本身清楚，员工层不清**：`task_info` 只存“名称 + handler + 输入 + 定时”，员工目录注册的却是一组全局 handler；任务、员工、步骤三者没有运行时边界。
2. **最危险的是队列结构**：`process` 任务和它派生的 `work_item.run` 子请求共用同一条 `tasks` 容量，子请求等父请求让位，父请求等子请求完成，容量打满时会互相等死（已用内存库复现）。
3. **第二危险的是业务条目会“领了不还”**：执行器抛异常、被取消、服务重启时，`work_item` 没有结算也没有恢复，会永远停在 `QUEUED`；而 `QUEUED` 又是“已被领取”的唯一状态。
4. **员工模式目前是约定，不是契约**：`pull`→`process` 靠 handler 后缀字符串，内部步骤也能被配成任务；FBA 的 `allow_submit=false` 还会被条目处理器改成 `true`。
5. 其余问题集中在：三套重试并存、窗口等待会卡住取消/停机、看板看不到业务条目、数据库结构与迁移不统一。

## 一、模块现在怎么连

| 模块 | 现在实际负责 | 谁在调用 | 问题点 |
| --- | --- | --- | --- |
| `tasks` | 任务定义、handler 注册、明细形状 | `load_tasks`、管理接口 | handler 是全局命名空间，不区分“任务入口”和“内部步骤” |
| `employees` | 员工目录、manifest、业务步骤、明细、行动作 | `register_handlers` 直接注册到 manager | 员工不是运行时身份，只是目录名 + `employee_key` 字符串 |
| `queueing` | 唯一执行队列：提交、派发、取消、重试预算、终态 | API、调度器、`ctx` | 还要承担 `pull`→`process` 的生产者唤醒 |
| `workqueue` | 业务条目：入队、领取、结算、`next_at` | `pull` 入队、`process` 领取 | 状态机不完整，没有独立执行记录，也不会恢复 |
| `resources` | sid→紫鸟账号、窗口租约、开/关/回收 | `ctx.window_for` / `ctx.step_window` | 没有 step 声明；foreign 窗口等待是执行器内硬循环 |
| `executions` | 受限上下文、统一状态映射 | 所有 handler | `status.py` 里还放着员工业务状态映射 |
| `scheduler` | 定时提交 | 主循环 | 坏计划会直接停用任务 |
| `api/frontend` | 快照、历史、明细、日志 | 浏览器 | 快照只反映执行，不反映业务条目 |
| `database/logs` | 持久化、日志与证据 | 所有模块 | 无 schema 版本；SQLite/PG 结构不一致 |

一条差评现在是这样走的：

```text
scheduler / 手动
  → task.run（feedback.pull）同步到 feedback_case，同时 enqueue work_item
  → lifecycle 发现 handler 以 .pull 结尾，自动提交同员工 feedback.process
  → task.run（feedback.process）claim work_item
  → 为每条条目提交 work_item.run 子请求（与父请求同在 tasks 通道）
  → work_item.run 执行 feedback.item
  → item 里 ctx.step_window → 开窗 → 页面/接口操作 → ctx.release
  → 回写 work_item 状态
```

这条链能跑通，是因为默认 `tasks=4`，四个员工恰好四个 `process`；一旦四个 `process` 同时占住名额，各自的 `work_item.run` 就永远排不上。

## 二、按严重程度列问题

### P0-1 父任务和子条目共用一条容量，会互相等死

**现象**：`process` 是任务，`work_item.run` 是子请求，两者都登记在 `tasks` 通道（[service.py](../backend/agent_platform/queueing/service.py#L73-L82)）。派发器只按 `occupied[lane] < capacity[lane]` 放行（[dispatcher.py](../backend/agent_platform/queueing/dispatcher.py#L24-L54)）。`process` 提交子请求后原地 `ctx.wait`（[feedback/process.py](../backend/agent_platform/employees/feedback/process.py#L236-L241)），子请求又要等 `tasks` 名额。

**复现**：用内存库把 `tasks` 设为 1，跑一个“提交子条目后等待”的 `process`；30 拍后仍是 `task.run=RUNNING`、`work_item.run=QUEUED`，没有超时也没有进展。

**后果**：默认 `tasks=4`、四个员工各一个 `process`，很容易在四个 `process` 同时运行时把所有名额占满；之后所有条目都排队到父任务超时。超时取消又会把条目留成 `QUEUED`（见 P0-2）。

**收口方向（三选一）**：
- 给 `work_item.run` 单独一条 lane，和 `task.run` 分开计容量；
- `process` 只负责“领取 + 提交”，提交完立即结束，不 `ctx.wait`，结果由条目自己结算；
- 不再让 `process` 作为任务占名额，改成队列内部的协调器。

短期最稳的是“单独 lane”，彻底干净的是“process 不阻塞”。

### P0-2 条目领了不还：异常、取消、重启都会永久停在 QUEUED

**现象**：`claim` 把 `PENDING/WAITING` 改成 `QUEUED`（[workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L41-L59)），`RUNNING` 这个状态从来没有代码写入。`_work_item` 只有在 handler 正常返回后才 `settle` 或 `settle_category`（[service.py](../backend/agent_platform/queueing/service.py#L275-L299)）；handler 抛异常、请求被取消、进程退出时都没有兜底结算。启动恢复只处理 `work_request`，完全不看 `work_item`（[recovery.py](../backend/agent_platform/queueing/recovery.py#L6-L32)）。

**后果**：
- 任何一次异常/取消/重启，相关条目永远不再被 `claim`（它只领 `PENDING/WAITING`）；
- 页面也分不清“在排队”和“正在跑”，因为两者都是 `QUEUED`；
- 只能人工改库，而 `AGENTS.md` 明确不把“需人工处理”当终点。

**收口方向**：
- 给条目增加真正的 `RUNNING` 和租约/`claimed_at` 超时；
- 条目状态跟随子请求终态结算（子请求失败/取消就结算），或者恢复时把所有 `QUEUED` 按“父请求不在跑”重新放回 `PENDING`；
- 只保留一个所有者：同一员工同时只允许一个 `process`，恢复时由它接手。

### P0-3 窗口等待会卡住取消和停机

**现象一**：`ctx.step_window` 切换店铺时先 `release` 旧租约，失败被 `except Exception: pass` 吞掉（[context.py](../backend/agent_platform/executions/context.py#L90-L103)）。随后申请新店铺会撞上“执行仍持有窗口”，任务报一个和真实原因无关的错，旧租约留在账上。

**现象二**：遇到“别人开的窗口”时，`acquire_once` 在 executor 里 `while await running_windows(...): await asyncio.sleep(1)`，没有超时、没有取消检查（[pool.py](../backend/agent_platform/resources/pool.py#L136-L146)）。`ziniao.acquire` 不是可中断执行器，取消父任务时 `_cancel_once` 只能等这个循环结束；窗口一直不关，停止服务就一起卡住。

**现象三**：文档要求窗口是 step 的资源、step 声明 `needs_window`、按 window session 借还（[queue-window-model.md](queue-window-model.md#L46-L61)），实际没有 step 元数据；摄影链路在第一步前借窗，一直持有到打包、回传结束（[pipeline.py](../backend/agent_platform/employees/video/pipeline.py#L57-L82)），中间不需要窗口的步骤也占着容量。

**收口方向**：先实现 step 声明和 window session，把“切店铺先还旧窗”做成显式状态；foreign 窗口等待改成 `QUEUED + wait_reason=WINDOW`，由派发器等待，不要在 executor 里睡循环。

### P1-1 “员工模式”没有运行时契约

**现象**：
- `register_handlers` 把每个员工目录里的所有 handler 注册进全局 `manager.jobs`（[employees/__init__.py](../backend/agent_platform/employees/__init__.py#L11-L15)）；
- 管理接口只校验 handler 在 `manager.jobs` 里，不校验它属于该员工、也不是内部步骤（[catalog.py](../backend/agent_platform/employees/catalog.py#L156-L162)）；
- 清单没有“只能有 pull/process”的约束（[manifests.py](../backend/agent_platform/settings/manifests.py#L31-L84)）；
- `pull` 完成后的 `process` 唤醒靠 handler 字符串是否以 `.pull` 结尾（[lifecycle.py](../backend/agent_platform/queueing/lifecycle.py#L49-L63)）。

**后果**：可以把 `claims.check`、`video.generate` 这类内部步骤直接配成任务；员工目录改名/改 handler 后，唤醒静默失效；员工和任务的归属只用于展示，不约束行为。员工注册时直接拿到 `manager`，能写库、读配置、提交请求，`ctx` 的受限只是运行时约定。

**收口方向**：在注册层区分“任务入口”和“步骤 handler”，员工只能登记自己的步骤；清单显式声明 `wake`/`process` 关系，不靠后缀；员工只拿 `ctx`，仓储作为受限能力传入。

### P1-2 三套重试、四类失败、两套状态词表

**现象**：
- `queueing.retry_budget` 按根请求共享预算，子请求失败也扣父任务预算（[repository.py](../backend/agent_platform/queueing/repository.py#L40-L49)）；
- `workqueue` 自己维护 `attempts/next_at`（[repository.py](../backend/agent_platform/workqueue/repository.py#L72-L98)）；
- 员工又自己维护重试：索赔按 `claim_blocked_retry_seconds`/`claim_text_retry_seconds` 从台账里挑 `BLOCKED`（[claims/check.py](../backend/agent_platform/employees/claims/check.py#L39-L49)）。

`settle_category` 定义了基础设施/业务可重试/未知/不可恢复四类，但 `_work_item` 只映射 `WAITING→infra、FAILED→fatal、BLOCKED→unknown`（[service.py](../backend/agent_platform/queueing/service.py#L286-L298)），**“业务可重试”这一类实际没有任何入口**，`attempts` 基本一直是 0。`RUNNING` 状态也只存在于常量里。

**后果**：同一类失败由谁重试、重试几次、下一次什么时候，取决于员工实现，不取决于队列；“重试”在页面上看不出统一语义。索赔/摄影/差评各自不同，问题无法用一套规则排查。

**收口方向**：二选一——要么把员工重试全部收进 `workqueue`，员工只返回失败类别；要么承认 `workqueue` 只是条目分发账本，把重试明确放回员工并在文档里写死。不要继续“两边都能重试”。

### P1-3 FBA 的 `allow_submit=false` 安全闸被绕过

**现象**：FBA 处理任务输入默认 `allow_submit: false`（[fba/manifest.json](../backend/agent_platform/employees/fba/manifest.json)），`fba.submit` 也会拒绝未授权（[submit.py](../backend/agent_platform/employees/fba/submit.py#L88-L90)）。但 `fba.item` 在调用前直接把 `allow_submit` 改成 `True`（[fba/__init__.py](../backend/agent_platform/employees/fba/__init__.py#L17-L34)）。`fba.process` 还带着 30 分钟兜底定时。

**后果**：只要存在 `fba` 条目，定时 `fba.process` 就会以“已授权”状态提交，不需要人把任务输入改成 `true`。`allow_submit` 只对直接手动运行 `fba.process` 生效，对真正的条目链路不生效。

**收口方向**：删除 item 里的强制改写；授权从任务输入显式传给条目，或把“提交”做成单独的人工动作，不要让定时路径自动获得授权。

### P1-4 重试按钮和条目队列脱节

**现象**：
- 差评重试：`repository.requeue` 只把 `feedback_case` 改回 `NEW`，然后提交 `feedback.process` 并传 `case_id`（[actions.py](../backend/agent_platform/employees/feedback/actions.py#L5-L18)）；但 `process` 只按 `limit` 领取 `work_item`，不读 `case_id`（[process.py](../backend/agent_platform/employees/feedback/process.py#L236-L241)）。
- 索赔重试同理（[claims/actions.py](../backend/agent_platform/employees/claims/actions.py#L5-L18)、[claims/__init__.py](../backend/agent_platform/employees/claims/__init__.py#L39-L43)）。
- 摄影“生成视频”只调用 `enqueue`（[erp_video/actions.py](../backend/agent_platform/employees/erp_video/actions.py#L5-L15)）；而 `enqueue` 对已存在的 `DONE/BLOCKED` 条目只返回原 id，不重置状态（[workqueue/repository.py](../backend/agent_platform/workqueue/repository.py#L22-L25)）。

**后果**：页面上点“重试/重新排队/生成视频”，很可能什么都不会发生；尤其是 `BLOCKED` 的摄影条目，没有任何通用路径能把它放回 `PENDING`。

**收口方向**：新增明确的 `requeue(item_id)` 语义（校验、清 `next_at`、重置 attempts、留下重排证据），动作只调它；`process` 要么消费 `case_id`，要么动作不再传它。

### P1-5 断点续跑按“执行”存，但一个执行处理多条条目

**现象**：`erp_video.process` 开启 `resume_enabled`，续跑数据写在 `execution_info.resume_data`；一个 `process` 执行会顺序处理最多 3 个条目，每个条目的 `video.generate` 都会写同一份 `resume_data`。续跑时 `pipeline.generate` 把 `_resume_data.task` 合并进当前 task（[pipeline.py](../backend/agent_platform/employees/video/pipeline.py#L23-L33)）。

**后果**：续跑可能带着上一条目的 `sid/asin/site` 去处理下一条；最后一条会把前面条目的进度覆盖掉。条目越多，续跑越不可信。

**收口方向**：续跑数据按条目存（`work_item` 或独立 execution），或者 `process` 不开启执行级续跑，只在单条目内部做幂等重试。

### P1-6 事务里 `await` 外部接口

**现象**：`claims/sync` 在 `with manager.store.transaction():` 里面循环 `await asyncio.to_thread(client.pending, ...)`（[claims/sync.py](../backend/agent_platform/employees/claims/sync.py#L21-L25)）。`store.py` 自己写着“事务必须同步、绝不跨 await”（[store.py](../backend/agent_platform/database/store.py#L1-L5)）。

**后果**：拉取期间持有数据库锁和未提交事务；API 线程查状态会被挡住，其他协程的事务会变成嵌套 savepoint，外层回滚时会把别人的写入一起回滚。拉取越慢，页面越卡。

**收口方向**：先把分页数据全部读到内存，再用一个短事务写库；事务内不允许任何 `await`。

### P2-1 看板看的是“执行”，不是“业务条目”

**现象**：`/api/state` 只带任务、当前请求、最近执行和窗口，不带 `work_item`（[service.py](../backend/agent_platform/queueing/service.py#L634-L668)）；员工卡片的“正在执行/待跟进”数的是任务执行状态（[Employees.vue](../frontend/src/views/Employees.vue#L98-L118)）。`work_item.run` 不在请求类型枚举里（[history.py](../backend/agent_platform/queueing/history.py#L6-L8)、[WorkRequests.vue](../frontend/src/components/WorkRequests.vue#L8-L13)），条目也没有独立的 `execution_id`（用的是父 `process` 的执行 id）。

**后果**：10 条业务里 9 条卡在 `BLOCKED`，任务执行仍可能是“成功”；总览看不到积压，只能逐个员工点明细。条目失败也没有执行记录，只能翻日志。

**收口方向**：给条目一条独立的执行投影（至少包含状态、尝试次数、最后原因），总览加“业务积压”一栏；`/api/work` 支持 `work_item.run`，前端补类型。

### P2-2 框架文件里还留着员工业务

`executions/status.py` 里有 `feedback()`、`claim()`、`fba()`、`video()` 四个员工专属映射（[status.py](../backend/agent_platform/executions/status.py#L67-L91)），员工的 detail 直接调用它们。新加一个员工要改框架文件，和“展示词表由明细声明”的目标不一致。

**收口方向**：把业务状态映射放回员工目录，框架只保留任务/窗口/业务三套对外状态和校验函数。

### P2-3 表结构和迁移不统一

- SQLite 和 PostgreSQL 的 schema 表数不一样：PostgreSQL 缺 `feedback_case_run`（反馈每次处理的批次表），但代码会写它；
- `video_shot` 不在任何 schema 里，由员工 `ledger.ensure` 在运行时 `CREATE TABLE`（[ledger.py](../backend/agent_platform/employees/video/ledger.py#L11-L19)），也不在 `Store.TABLES` 白名单；
- `Store._migrate` 只对 SQLite 补列，没有 schema 版本，也没有可回滚的迁移（[store.py](../backend/agent_platform/database/store.py#L38-L59)）。

**后果**：换 PostgreSQL 部署会缺表；新机器/旧库的结构靠启动时“补一补”，无法知道当前库对应哪一版。

**收口方向**：补 schema 版本与迁移文件；把 `video_shot` 纳入 schema；PG/SQLite 用同一份表定义生成或至少做一致性校验。

### P2-4 快照和明细会互相拖慢

`/api/state` 在事件循环线程里同步查库（[server.py](../backend/agent_platform/api/server.py#L208-L209)），`snapshot()` 本身是一串同步 SQL；`/api/details` 在 HTTP 线程里同步跑员工明细。再叠加 P1-6 的长事务，页面轮询可能反过来拖住派发和超时检查。

**收口方向**：把只读查询放到独立线程/连接，或者给快照设固定的短查询；明细按需分页，不一次拉全量。

## 三、当前运行数据的旁证

2026-11-18 00:20 只读查询 `unified.sqlite3`：

- `work_item`：`erp_video` 3 条 `BLOCKED`、1 条 `PENDING`；`feedback` 18 条 `DONE`；`claims` 6 条 `DONE`；
- 当时没有 `QUEUED/RUNNING` 的条目，但 `BLOCKED` 的 3 条摄影条目没有任何通用入口能重新排队；
- 最近的 `feedback.process`、`claims.process` 执行在 1–3 ms 内结束，说明它们没有领到条目；`erp_video.process` 约 5 秒，确实在等子请求。

这不是“现在坏了”，而是说明：**同样的结构在条目多、并发高或服务重启时就会坏，而且坏在业务条目上，任务页面上看不出来。**

## 四、建议顺序（待你决定，不实施）

1. **先止血**：`work_item.run` 独立 lane（或让 `process` 不阻塞），同时补条目在异常/取消/重启后的恢复。这两项不改业务逻辑，先把“卡住”变成“能继续”。
2. **再统一条目生命周期**：`RUNNING` + 租约/超时、失败四类真正接通、`requeue` 语义；把员工侧重试按 P1-2 的选择收口。
3. **再修安全与窗口**：FBA `allow_submit`、step/window session、foreign 窗口等待。
4. **最后修可观测和结构**：条目执行投影、状态映射下放、schema 版本、长事务/快照。

## 待你决定

- P0-1 选“独立 lane”还是“process 不阻塞”？前者改动小，后者结构干净。
- 业务重试归 `workqueue` 还是归员工？这决定 P1-2 和 P1-4 的改法。
- 是否现在补 PostgreSQL 的表和迁移，还是明确只支持 SQLite。
