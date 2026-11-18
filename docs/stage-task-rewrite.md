# 员工阶段任务模型：重写方案与分步验收

日期：2026-11-18。目标文档：[employee-stage-task-model.md](employee-stage-task-model.md)。
执行方式：我（主控）负责拆步、发指令、逐步验收与提交；实施 agent 不改 git、不提交、不启动/停止正式服务、不碰 `database/sqlite/unified.sqlite3`。

## 0. 判定标准

满足以下全部才算达标：

- 任务列表、定时页、manifest 里只有拉取任务；`task_info` 没有 process 行，没有 30 分钟兜底定时。
- 处理阶段是框架内的一段泵（pump），不是任务，不占任务名额，不产生 process 执行记录。
- 明细队列与运行名单落库；并发 ≤5（可配），同店同时只跑 1 条（不可配）。
- 明细结果只有 `SUCCEEDED / FAILED / NEEDS_REVIEW`；代码里不存在把 `BLOCKED/WAITING/UNKNOWN` 当结果写库的路径。
- 失败/需人工不自动重跑；人工重跑生成新批次、放队尾。
- 窗口/登录失败只回队尾（带原因与连续次数），不产生结果批次。
- 重启与执行体丢失：运行中明细标记中断、放回队首、按确认点续跑；队列继续。
- 页面：员工页两个阶段；拉取只有一张任务卡；处理显示运行名单与待跑队列；只有失败/需人工行有重跑。
- 状态只有一个写入口：`workqueue/repository.py`。

## 1. 不变量（不许违反）

- 窗口只走 `ctx.window_for(sid)` / `ctx.step_window(sid)`；员工不排队、不开窗、不查 `work_request`。`verification/window_boundary_check.py` 必须通过。
- 模块边界不变：`workqueue` 只管明细条目与批次；`queueing` 只管执行队列；`resources` 只管窗口归属。
- 员工不承担队列、窗口、重试、调度；业务 SQL 只在各员工 `repository.py`。
- 运行时限集中在 `settings/timing.py`（新增 `detail_requeue_seconds`），容量在 `settings/queue.py`（新增 `detail_concurrency`），都要有配置页入口。
- 日志事件先登记 `logs/catalog.py`，再写库。
- 读模型：`/api/state` 只放当前活动与每任务最近一条；队列/运行名单走 `/api/process`；批次历史走 `/api/details`。
- 禁止补丁：旧路径、旧表、旧事件、旧 handler 名、旧状态词一律删除，不写别名、迁移分支、兼容显示。
- 一次做完：同一波次的改动一次交付完整，不留 TODO 或后手。

## 2. 目标结构

### 2.1 模块

| 模块 | 职责 |
| --- | --- |
| `employees/*/pull.py` | 拉取：读来源、写业务台账、`workqueue.notify`；不排队、不启动明细 |
| `employees/*/item.py` | 处理单条明细：返回三态结果；窗口/登录未就绪抛 `workqueue.RetryLater`；提交前写确认点 |
| `workqueue/repository.py` | `detail_task` / `detail_run` 唯一 SQL 与状态写入口 |
| `workqueue/pump.py` | 处理阶段泵：按并发/同店规则领取、提交 `detail.run`、处理提交失败与绑定缺失 |
| `queueing/` | 执行队列：`detail.run` 执行器、生命周期、取消、超时；不解释业务结果 |
| `resources/` | `sid → shop_id`、窗口租借回收（不变） |
| `api/` | `/api/state`、`/api/process`、`/api/details`、动作 |
| `frontend/src/views/Employees.vue` | 两个阶段；拉取卡 + 运行名单 + 待跑队列 |

### 2.2 表（sqlite 与 postgres 同步；新建库直接建，旧库一次性迁移）

```sql
-- 明细任务：一条业务明细一行
CREATE TABLE detail_task (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    employee_key TEXT NOT NULL,
    business_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    sid TEXT NOT NULL DEFAULT '',          -- 业务只交 sid；shop 由 resources 解析
    shop_id TEXT NOT NULL DEFAULT '',      -- 领取时解析并写入，用于同店串行
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'QUEUED', -- QUEUED/RUNNING/SUCCEEDED/FAILED/NEEDS_REVIEW
    queue_seq INTEGER NOT NULL,            -- 单位置队列（全局单调），越小越先
    attempts INTEGER NOT NULL DEFAULT 0,   -- 已跑批次次数
    last_result TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    requeue_count INTEGER NOT NULL DEFAULT 0, -- 连续回队尾次数（窗口/登录）
    next_at REAL,                          -- 回队尾后的下次可领时间
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(employee_key, business_key)
);
CREATE INDEX detail_task_queue ON detail_task(status, next_at, queue_seq);
CREATE INDEX detail_task_employee ON detail_task(employee_key, status);

-- 批次：一次运行一行；中断不是结果
CREATE TABLE detail_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    detail_task_id INTEGER NOT NULL REFERENCES detail_task(id),
    status TEXT NOT NULL DEFAULT 'RUNNING', -- RUNNING/SUCCEEDED/FAILED/NEEDS_REVIEW
    started_at REAL NOT NULL,
    finished_at REAL,
    interrupted_at REAL,                    -- 中断标记，不是结果
    result TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    checkpoint TEXT NOT NULL DEFAULT '{}',
    execution_id INTEGER
);
CREATE INDEX detail_run_task ON detail_run(detail_task_id, id);
```

- `execution_info.task_id` 改为可空（明细执行不属于任何任务）；旧库重建该表，新库直接可空。
- 删除 `work_item` 表与全部旧代码。
- `task_info` 不加 stage 列：表里只剩拉取任务。

### 2.3 状态与结果

- 明细状态：`QUEUED / RUNNING / SUCCEEDED / FAILED / NEEDS_REVIEW`。
- 结果（`detail_run.status` 终态与 `detail_task.last_result`）：`SUCCEEDED / FAILED / NEEDS_REVIEW`。
- 中断：`detail_run.interrupted_at` 非空且 `finished_at` 非空，`status` 保持 `RUNNING`（不是结果）；明细回 `QUEUED`。
- 窗口/登录未就绪：不写 `detail_run` 结果；删除该批次行，明细回队尾，`requeue_count+1`，`reason` 记原因，`next_at = now + detail_requeue_seconds`。

### 2.4 生命周期

1. **拉取**：`pull` 任务按定时或手动运行；写完台账后对新增或有变化的明细 `notify`；结束即成功/失败，不等明细。
2. **领取**：`pump.tick()` 每拍执行一次；条件：服务接单中、`counts.RUNNING < detail_concurrency`；按 `queue_seq` 取 `QUEUED` 且 `next_at <= now`；解析 `sid → shop_id`（失败→回队尾+原因，不记结果）；同 `shop_id` 已有 RUNNING 则跳过。
3. **启动**：事务内把明细置 `RUNNING`、`attempts+1`、建 `detail_run`（RUNNING，`checkpoint` 初始 `{}`），然后提交 `detail.run`（`retry_limit=0`），`run_input={detail_id, run_id, employee_key, business_key, label, sid, payload}`。
4. **执行**：`queueing` 建 `execution_info(task_id=NULL)`，调用 `manager.jobs["<employee>.item"]`；上下文暴露 `ctx.progress` / `ctx.save_progress`（落 `detail_run.checkpoint`）。
5. **结算**：handler 返回 `{"result": 三态, "reason", "evidence"}` → `workqueue.finish` 写批次与明细；异常按失败写（`reason` 带异常类型与消息）；`RetryLater` / `WindowUnavailable` → 回队尾（删批次行，不写结果）。
6. **超时**：执行超时按 `TIMEOUT` 取消 → 明细 `FAILED`，原因“运行超时”；人工重跑产生新批次。
7. **重启/执行体丢失**：`workqueue.recover` 把 RUNNING 明细的批次标中断、明细回队首（`queue_seq = min-1`、`next_at=NULL`），保留确认点；执行请求按原恢复逻辑收尾（不重放）。
8. **人工重跑**：`retry(detail_id)` 只接受 FAILED/NEEDS_REVIEW → `QUEUED`、队尾、`reason="人工重跑"`；下次运行新建批次，旧批次保留。
9. **拉取失败**：只影响本次拉取；队列继续。

## 3. 契约

### 3.1 `workqueue` 公开接口（只此一份）

```python
notify(manager, employee_key, business_key, *, label="", sid="", payload=None) -> int
discard(manager, employee_key, business_key) -> None        # 员工重置新单时删明细+批次
retry(manager, detail_id) -> None                           # 人工重跑：放队尾
start(manager, detail_id, shop_id) -> dict                  # 事务内 QUEUED→RUNNING + 建批次
finish(manager, run_id, result, *, reason="", evidence="", checkpoint=None) -> None
interrupt(manager, detail_id, reason) -> None               # 中断：批次打标记，明细回队首
requeue(manager, run_id, reason) -> None                    # 窗口/登录：删批次，明细回队尾
recover(manager) -> None                                    # 重启：RUNNING 明细全部中断回队首
checkpoint(manager, run_id, value) -> None
get(manager, detail_id) / counts(manager) / queued(manager, limit) / running(manager) / batches(manager, detail_id)
class RetryLater(Exception)
```

- `notify` 对已存在明细只更新 `label/sid/payload`，不改状态、不改队列位置；终态明细同样只更新内容。
- 除本模块外，任何地方不得 `UPDATE detail_task` / `INSERT detail_run`。

### 3.2 执行器（`queueing/service.py`）

- 新增 executor `"detail.run"`，lane `"details"`（独立于 `tasks`）；`interruptible=True`。
- `execution_info.task_id` 对 `detail.run` 写 NULL。
- 执行器只做：取 handler → 建上下文 → 调用 → 捕获 `RetryLater`/`WindowUnavailable` → 交 `workqueue` 结算；不在 queueing 里判断业务结果。
- 删除 `work_item.run`、`claim_and_submit`、`settle_category`、`_work_item`、`register_detail`、`register_action`、`DETAIL_KINDS`、`DetailSpec`、`tasks/details.py`。

### 3.3 API

- `GET /api/process?employee_key=<key>`：

```json
{"employee_key":"feedback",
 "counts":{"QUEUED":3,"RUNNING":1,"SUCCEEDED":18,"FAILED":2,"NEEDS_REVIEW":1},
 "running":[{"id":7,"business_key":"1024","label":"订单 111-…","started_at":1.7e9,"run_id":31,"shop_id":"2734…"}],
 "queue":[{"id":9,"business_key":"1025","label":"订单 111-…","status":"QUEUED","queue_seq":42,
           "attempts":0,"requeue_count":2,"reason":"登录未完成","updated_at":1.7e9}]}
```

  `queue` 最多 200 行，按 `queue_seq`；`counts` 覆盖全部状态；`running` 按开始时间。

- `GET /api/details?detail_id=<id>`：明细本身 + 全部批次（倒序），批次含 `status/result/reason/evidence/checkpoint/started_at/finished_at/interrupted_at/execution_id`。
- `POST /api/action` 新增 `retry_detail`（`{id}`，仅 FAILED/NEEDS_REVIEW）；保留 `run/enable/disable/pause/resume/cancel/continue`、员工增删改、`edit_task`；删除 `create_task/delete_task/retry_case/retry_claim/generate_video`。
- `/api/state` 增加 `detail_counts: [{employee_key,status,total}]`；不再有 process 任务。

### 3.4 前端

- 员工页两个阶段；拉取阶段一张卡（名称、定时、上次结果、运行一次、编辑）；处理阶段显示计数、运行名单、待跑队列；行展开看批次；`QUEUED && requeue_count>0` 显示“回队尾 N 次 + 原因”；仅失败/需人工行有“重跑”。
- 员工页不再有“新增任务”“删除任务”“执行函数选择”。
- 定时页只出现拉取任务；日志页容忍执行记录 `task_id = NULL`。

### 3.5 设置

- `settings/queue.py`：`DEFAULTS` 增加 `detail_concurrency: 5`，校验 1–100；配置页“队列”新增输入。
- `settings/timing.py`：增加 `detail_requeue_seconds: 5`（1–3600），用途“回队尾后再次尝试的等待”；增加 `detail_timeout_seconds: 14400`（60–86400），用途“单条明细的运行时限，超时按失败结算”。两项都在配置页“时间与停止策略”提供输入。
- 删除不再使用的 `process_wake_failed` 日志事件与相关时限/文案。

### 3.6 日志事件（`logs/catalog.py` 先登记）

`detail_queued`（明细入队）、`detail_started`（开始运行）、`detail_finished`（结束）、`detail_requeued`（回队尾）、`detail_interrupted`（中断回队首）、`detail_retry_requested`（人工重跑）。

## 4. 删除清单

- `workqueue/dispatch.py`、`workqueue/repository.py` 的旧状态机与 `settle_category`。
- `queueing/lifecycle.py` 的 `.pull → .process` 唤醒。
- 4 个 manifest 的 process 任务段；4 个员工的 `process` handler 与 `register("*.process")`。
- `queueing/service.py` 的 `_work_item`、`DETAIL_KINDS`、`DetailSpec`、`register_detail`、`register_action`、`details`、`actions`。
- `employees/*/detail.py`、`employees/history.py`（如无其他引用）、`feedback/actions.py`、`claims/actions.py`、`erp_video/actions.py`。
- 前端任务卡里的“新增任务/删除任务/执行函数”。
- `docs` 以外所有引用 `work_item`、`settle_category`、`claim_and_submit`、`*.process` 的代码路径。

## 5. 分步计划（波次）

### 第 0 步（主控）
本文档 + 验收断言表；提交文档。

### 第 1 波：后端骨架（1 个 agent，串行）
范围：表结构（sqlite/postgres）、`Store._migrate`（旧库重建 `execution_info`、删 `work_item`、删 process 任务行及其子记录）、`workqueue/**` 重写、`workqueue/pump.py`、`queueing` 执行器与恢复、`executions/context.py`、设置项、日志目录、API 读模型与动作、员工**机械适配**（调用改名、返回三态、process handler 删除）。
验收（主控执行）：
1. `python -m compileall -q backend` 通过；
2. `python verification/stage_model_check.py`（本波新建，覆盖 notify/start/finish/requeue/retry/interrupt/单写入口）；
3. `python verification/window_boundary_check.py` 通过；
4. 旧库副本打开后：无 `work_item` 表、无 process 任务/执行、`execution_info.task_id` 可空、无外键错误；
5. 临时库启动服务：`/api/state` 200 且无 process 任务；`/api/process` 与 `/api/details` 返回约定形状；
6. `grep` 无 `settle_category|claim_and_submit|process_wake_failed`，无 `WAITING/BLOCKED` 作为明细结果。
提交：`重构队列：明细任务与批次落库，处理阶段改为独立泵`。

### 第 2 波：四个员工语义（4 个 agent 并行）
每个 agent 只改 `backend/agent_platform/employees/<key>/**` 与自己的校验脚本：
- 拉取只 `notify`（新增/变化才通知，终态不改）；
- `item` 返回三态；窗口等待失败抛 `RetryLater`；登录未完成抛 `RetryLater`；
- 提交类动作前写 `ctx.save_progress` 确认点；
- 删除 `process`/`detail`/`actions` 旧文件与 handler；
- 更新 `verification/<key>_check.py`（断言只剩拉取任务、三态结果、窗口失败回队尾、确认点）。
验收：逐个跑其校验 + `stage_model_check` + 边界检查；检查四个员工代码无队列/窗口越界。
提交：`四个员工改为拉取+单条明细处理，结果只落三态`。

### 第 3 波：前端（1 个 agent）
范围：`frontend/src/views/Employees.vue`、`components/TaskDetail.vue`（改为批次视图）、`ManagerDialog.vue`、`Schedules.vue`、`Overview.vue`/`ProgressBoard.vue`/`Logs.vue` 的 null 兼容、`api/platform.js`。
验收：`vite build` 通过（本步必须构建一次，用于验证 SFC 编译与产物）；临时库启动服务 + `dist` 可直接访问；`/api/process`、`/api/details`、`retry_detail` 原始返回正确；页面文件无 process/新增任务残留。无浏览器截图时明确写“未取得截图”。
提交：`员工页改为拉取/处理两个阶段，处理显示队列与批次`。

### 第 4 波：验收与端到端（1 个 agent）
- 新 `verification/stage_model_check.py` 完整版：并发 5、同店 1、异店并行、回队尾不记结果、失败不自动重跑、人工重跑新批次、重启中断回队首+续跑、超时失败、执行记录 task_id 为空、单写入口 grep。
- `verification/api_stage_check.py`：临时库启动服务，断言 `/api/state`、`/api/process`、`/api/details`、`retry_detail`、无 process 任务。
- 更新/删除旧校验：`workqueue_check.py`、`claims_check.py`、`erp_video_check.py`、`video_pipeline_check.py`、`video_reset_check.py`、`fba_*`。
- 全量脚本跑通，输出证据摘要。
提交：`补阶段模型验收：并发、同店、重启、回队尾与接口`。

### 第 5 步（主控）：迁移与收尾
- 在 `unified.sqlite3` 副本上执行迁移并核对行数；把结果给你确认后，才在正式库上执行（需服务停止）。
- 前端最终 `vite build` 供 8765 使用；写 `docs/handoff/`；最终验收清单逐项打勾。

## 6. 迁移（sqlite 旧库，一次性，不保留旧结构）

1. `PRAGMA foreign_keys=OFF`（迁移期间）；
2. 重建 `execution_info`（`task_id` 可空），保留历史执行；
3. 删 `handler LIKE '%.process'` 的任务行及其 `work_request`/`work_attempt`/`execution_info`/`resource_lease`/日志引用；
4. 建 `detail_task` / `detail_run`，删 `work_item`；
5. `PRAGMA foreign_key_check` 无输出后 `foreign_keys=ON`。

旧业务台账（差评/索赔/FBA/摄影）保留；明细队列从下一次拉取开始重建（文档第 7 节）。

## 7. 待你确认（不阻塞前 4 波）

- 第 5 步是否授权在正式库执行删除与重建（会移除历史 process 任务与执行，约 41 条 RUNNING 残留）。
- 页面验收是否接受“构建产物 + 接口原始返回 + 代码断言”，没有浏览器截图；若要截图，需要你提供可用的浏览器调试入口。
