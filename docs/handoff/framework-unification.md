# 框架统一交接（2026-11-16）

## 2026-11-17 队列重写收尾

### 当前状态

- 8765 已重启，PID **11096**；`/api/state` 正常，连接 `webdriver:33496`，任务数 **8**。
- `workqueue` 已落地：`work_item` 表、`enqueue/claim/attach/settle/dispatch`、`work_item.run` 执行器。
- 四个 `pull` 已入队；四个 `process` 已改成 claim + submit + `ctx.wait`；四个员工已注册 `*.item`。
- 五项校验全部通过：`workqueue_check`、`window_boundary_check`、`erp_video_check`、`claims_check`、`video_pipeline_check`。
- 真实拉取冒烟：`claims.pull` 请求 11601 成功；`claims.process` 由 pull 唤醒为请求 11602，领到条目并完成 1 条（work_item 2 DONE / 1 QUEUED）。

### 已改文件

- `workqueue/{__init__,repository,dispatch}.py`、`database/{sqlite,postgresql}/schema.sql`、`database/store.py`
- `queueing/{service,dispatcher}.py`、`resources/pool.py`、`connectors/errors.py`、`executions/context.py`
- `employees/{feedback,claims,fba,erp_video}/` 的 `pull`、`process`、`item`、`repository`、`actions`
- `employees/catalog.py`
- `verification/{workqueue,erp_video,claims,video_pipeline}_check.py`

### 未完成

- `workqueue.settle` 还没有按失败四类自动算 `next_at`；现在只是写状态，`WAITING` 没有统一退避时间。
- `feedback_case` 的 `attempts/next_at` 列还在，代码已不写不判；`claims`/`fba` 的旧批次查询还在，但不再按次数截断。
- FBA 的 `fba.item` 目前仍调整批 `process_items`，不是严格单条执行。
- 四个 `process` 仍有 30 分钟兜底计划，`next_at` 自排未做。
- step 级 `needs_window` / window session 还没落地；窗口仍是任务执行内申请。
- `erp_video/generate_runs` 的 `execution_id` 是 process 执行 ID，不是每个 item 的独立执行。

### 下一步

- 补 `workqueue.settle` 的退避/次数策略；补 `next_at` 自排后删 30 分钟兜底。
- 把 FBA 条目处理拆成真正单条提交/回查。
- 按 step 元数据借还窗口，删掉员工内窗口等待分支。

### 待决定

- `WAITING` 的基础退避和上限放在 `settings/timing.py` 还是 `workqueue` 常量。
- 是否保留 `feedback_case.attempts/next_at` 列，还是下次迁移直接删列。

## 当前状态

- 8765 已恢复：后端 PID 18788（WebDriver 唯一连接），自动任务=开、无头=开，任务数 8。
- 队列/窗口规则已落 [queue-window-model.md](../queue-window-model.md) 和 `AGENTS.md`：workqueue / queueing / resources 三层边界、窗口是 step 资源、领不到就等待。
- 硬规则已写死：**禁止兜底，禁止补丁。**
- `workqueue` 已可用：`work_item` 表 + `enqueue/claim/attach/settle` + `dispatch`；四个 `process` 已改成 `claim_and_submit` → `await ctx.wait(request_id)`，逐条逻辑在 `*.item`，条目终态由 `work_item.run` 执行器 settle。
- 窗口等待已拆掉 `WindowWait` 异常回填：派发器在 `resources` 无容量/互斥未清时保持 `QUEUED + wait_reason=WINDOW`，跳过继续派发；释放窗口后重新派发。
- 摄影条目不再自己管重试：`video.item` 只做四类失败分类，`video.repository` 不再写 `attempts/next_at`，明细读 `work_item.state`；`erp_video/actions.py` 只 `workqueue.enqueue`。
- 员工任务已收成“拉取 + 处理”两个：差评、索赔、FBA、摄影各 2 个，共 8 个；旧核验/提交/回填/回查任务已归档。
- 索赔处理 = 核验 → 提交 → 回填；FBA 处理 = 提交（受 allow_submit 控制）→ 只读回查；摄影生成最后一步直接回传。
- 连接方式固定 WebDriver；`connectors/ziniao.py`（CLI 适配器）和 `amazon_creative_cdp.cjs` 已删除。
- 摄影脚本不再调 `ziniao-cli`：统一通过 `page_bridge.py` 使用执行传入的调试端口执行页面脚本；`ziniao_cli` 配置已删除。
- `/api/state` 约 29 KB（原 62 MB）；`/api/work` 分页、`/api/details` 标准校验均通过。
- 状态码已收口：任务 5 个、窗口 4 个、业务 3 个；细状态只放 `raw_status` / `stage` / `reason`。
- 日志级别已收口为 `INFO / WARNING / ERROR`；日志事件已补齐 `execution_orphaned`、FBA 9 个事件。
- 11 个可见任务明细全部 200；索赔已迁到“业务 status + 处理 step”，旧 `state`/批次 `status` 已迁移。
- 离线校验四项全部通过：窗口边界（含 `.cjs/.js` 扫描）、摄影员工、索赔员工、摄影生成链路。

## 已改文件（按职责）

- 读模型：`queueing/service.py`、`queueing/history.py`、`api/server.py`、`api/state.py`、`frontend/WorkRequests.vue`。
- 状态码：`executions/status.py`、`employees/{feedback,claims,fba,erp_video}/detail.py`、`employees/history.py`、`frontend/src/api/platform.js`、`frontend/TaskDetail.vue`、`Resources.vue`、`Overview.vue`。
- 窗口/紫鸟：`connectors/connections.py`（唯一适配器）、`resources/pool.py`、`settings/windows.py`；删除 `connectors/ziniao.py`。
- 摄影页面：`employees/video/scripts/page_bridge.py`（新增）、`video-platform-direct.py`、`creative_session_api.py`、`creative_target.py`、`video-platform-clips.py`；`video/steps/s4_submit.py`、`s5_clips.py` 改传 `--debug-port`；删除 `amazon_creative_cdp.cjs`。
- 员工任务：`claims/process.py`、`fba/process.py`；`claims`/`fba`/`erp_video` manifest 只留 pull/process；旧任务由清单同步归档。步骤统一用 `ExecutionContext.run_step(handler, values)` 串联，`process` 只收 `ctx`，不再包 handler。
- 差评步骤：`feedback_case` 增加 `step/attempts/next_at`；`APPLY`（亚马逊处理）→ `REPORT`（回传智易飞）→ `DONE`；回传失败只重试回传，按退避写入 `next_at`。迁移时旧的非 NEW 行置 DONE。
- 触发模型：`pull` 完成由 `lifecycle.finish` 唤醒同员工 `.process`；`.process` 只保留一个 30 分钟兜底，等 `next_at` 自排后再删。
- 窗口等待：`Foreign` 转 `CLOSING` 并等残留窗口清掉；派发器用 `QUEUED + wait_reason=WINDOW` 等待，不再用异常回填 `ready_at`。
- 摄影员工：`video.pull` + `video.process`；`video.item` 只做失败分类，返回 `item_state/reason/evidence`；`video.generate` 仍是内部步骤。
- 摄影失败语义：`ASIN_REDIRECT` → `FAILED`；页面/证据类 → `WAITING`；未知 → `BLOCKED`；重试/次数由 `workqueue.settle` 负责。
- 连接/工具 UI：`frontend/ZiniaoConnection.vue` 去掉 CLI 选择；`ToolSettings.vue` 删除 CLI 路径面板；`settings/tools.py` 删除 `ziniao_cli`。
- 明细：状态收口后保留 `raw_status` / `stage` / `stage_label`；差评、索赔每次执行的业务结果仍显示原文。
- 验收脚本：删除 `verification/live_acceptance.py`（旧 CLI 真实开窗脚本）；`verification/window_boundary_check.py` 扩展 `.cjs/.js` 扫描。
- 员工契约：`tasks/details.py`、`claims/*`、`feedback/actions.py`、`erp_video/actions.py`。
- 迁移：`database/store.py` 的 `_migrate_claims`、`database/sqlite/schema.sql`。
- 日志：`logs/catalog.py`、`logs/writer.py`、`logs/__init__.py`、`frontend/Logs.vue`。
- 文档/规则：`docs/architecture.md`、`AGENTS.md`、`README.md`。

## 未完成

- 队列目标模型还没全部落地：`workqueue` 已建，但四个 `pull` 还没把业务行 `enqueue` 成 `work_item`，所以 `process` 现在会领到 0 条；这是下一步必须先补的闭环。
- 差评 `feedback_case` 仍有 `attempts/next_at`；索赔 `blocked_attempts`、FBA 批次 `pending_attempts` 仍是员工侧重试/状态逻辑，未迁 `workqueue.settle`。
- `erp_video/repository.generate_runs` 仍读 `work_request` 拼摄影明细；`employees/catalog.py` 删除任务前仍查 `work_request` 活跃状态。
- 步骤元数据 `needs_window` 和 window session 仍是员工各自实现，没有按 step 声明统一。
- `video.process` 的 ASIN 重定向/页面失败根因未修，但现在会分类并交给 workqueue 决定重试/终态。
- `video.process` 曾因 ASIN 重定向/商品页打不开失败；现在会分类、退避、到 `MAX_ATTEMPTS=3` 置 `BLOCKED`，`ASIN_REDIRECT` 直接 `FAILED`，不再无限 `PENDING`。页面/ASIN 根因本身未修。
- 索赔处理现在串行跑核验→提交→回填；一条卡住会占住本轮的处理名额，下一轮再试。
- 摄影脚本只做了编译、桥接和离线链路校验，未在真实店铺跑完整九镜上传/取回。
- 页面桥不校验 `store-id` 与租约窗口的绑定；调试端口来自执行持有的窗口，但脚本参数仍带 `store-id`。
- 无头只验证了配置和代码路径，未真实开窗验证；亚马逊可能要求重新登录。
- 索赔/FBA 的新业务路径只做了离线与接口校验，未跑真实店铺全链路。
- 工作区仍有早前临时文件和未提交改动；`0.94 GB` SQLite 无归档/保留策略。

## 下一步

1. 真实开一次无头窗口，跑一轮摄影提交/轮询/取回，确认不弹窗且不触发登录墙。
2. 给页面桥补租约校验（调试端口对应的窗口必须等于本次 `shop_id`）。
3. 清理工作区零字节文件、`.tmp-*` DOM 快照、`.tmp-probe` 和旧临时脚本。

## 待你决定

- 真实开窗/摄影全链路验收是否现在做（会开一个店铺窗口）。
- 是否把 `unified.sqlite3` 纳入历史归档/清理计划。
