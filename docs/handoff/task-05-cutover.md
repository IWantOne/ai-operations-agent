# 任务 05：删除旧执行引擎，主程序改接 framework

> 前提：任务 04 已验收。把分隔线之间的内容原样发给 DeepSeek（新开一个会话）。
> 用户决定（2026-11-18）：不考虑兼容，能删就删，接受停机。员工迁移（任务 06–09）完成前，系统不跑任何业务。

---

先读 `docs/ai-rules.md`、`docs/framework-spec.md` 全文、`docs/map-ideal.html`。按 ai-rules 第一节"开工前"四步回复我，等我说"改"再动手。

## 一、删除（整目录或整文件，直接删，不留兼容）
- `agent_platform/queueing/`
- `agent_platform/workqueue/`
- `agent_platform/executions/`
- `agent_platform/tasks/`
- `agent_platform/skills/`
- `agent_platform/resources/pool.py`（`resources/directory.py` **保留**）
- `agent_platform/scheduler/scheduler.py`（`scheduler/cron.py` **保留**）
- `agent_platform/api/state.py`
- `agent_platform/settings/` 下：`queue.py`、`retry.py`、`timing.py`、`scheduler.py`、`manifests.py`、`tools.py`（删前先搜引用，引用方一并改掉或删掉）
- 全仓库 0 行的 `.py` 空文件
- 员工目录里**不碰**（任务 06–09 处理）。员工代码因此暂时无法 import，这是预期的。

## 二、保留不动
`connectors/`、`tools/`、`database/`、`logs/`、`runtime/`、`resources/directory.py`、`scheduler/cron.py`、`settings/` 的其余文件、`framework/`、所有业务表的读写代码。

## 三、重写
1. `application.py`：只组装 `Store` → `DetailQueue` → `WindowPool(resolve=directory.account_for 的包装, log=...)` → `Runner` → `Scheduler`。
   - 员工从 `employees/*/manifest.json` 加载：`key、name、cron、needs_window`；`pull`、`run` 从 `employees/<key>/pull.py`、`run.py` 导入。
   - **导入失败的员工跳过并写一条 `EMPLOYEE_LOAD_FAILED` 日志**（原因写清），不影响其他员工和服务启动。迁移期间靠它保证服务能起来。
   - 主循环：每拍依次执行 `runner.tick()`、`scheduler.tick()`、`windows.reclaim()`。启动时先调用 `queue.recover()`。
   - 配置只保留：并发上限、明细超时、借窗超时、租约时长、拉取超时、紫鸟连接。
2. `__main__.py`：去掉 `load_tasks`、`load_employee_tasks` 这类旧调用，`serve` 改为启动新主循环。
3. `api/server.py`：路由只保留下面这些，其余全部删除：
   | 路由 | 内容 |
   |---|---|
   | `GET /api/state` | `{employees: [...], queue: queue.snapshot(), windows: [当前租约], pulls: 每个员工最近一次 pull_run, auto: scheduler.enabled}` |
   | `GET /api/details?employee=&id=` | 单条明细和它的全部批次 |
   | `POST /api/action` | 新框架动作：`pull`（手动拉取一次）、`rerun`（人工重跑）、`auto`（自动任务开/停）、`inspect_window`（核验窗口）、`save_framework_settings`（并发与 4 个时限）。<br>**保留的配置动作**（原样保留，只改依赖）：`detect_webdriver`、`verify_connection`、`save_connection`、`save_window_settings`、`account_overview`、`save_tool_settings`、`save_integration`、`test_integration`。<br>**删除**：`edit_task`、`save_timing_settings`、`save_retry_settings`、`save_queue_settings`、`save_scheduler_settings` 及其他旧任务/队列动作。 |
   | `GET /api/settings` | 新增：返回并发与 4 个时限的当前值（前端配置页用） |
   | `GET /api/logs`、`/api/logs/query` | 原样保留 |
   | `GET /api/session`、静态文件 | 原样保留 |
4. `framework/ctx.py`：新增 `async def script(self, argv, **options)`，通过注入的 `script` 回调调用 `runtime` 执行（runner 构造 ctx 时传入）。另新增测试 C15（只能新增）：`for_test(script=...)` 时调用会转发，没注入时抛 RuntimeError。
   同时新增（员工迁移需要，必须在本任务完成，避免 06–09 并行时抢改 ctx.py）：
   - `async def tool(self, name, *, readonly: bool, **params)`：调用 `tools/` 注册的任意工具（如 `codex`、`lingxing.*`）。`browser.*` 自动带上 `shop_id`。`readonly=True` 时走与 `call` 相同的临时故障重试。
   - `services`：只读属性，`SimpleNamespace(store=业务库, connections=Connections)`，由 runner 构造时注入。员工用它读写**自己的业务表**和外部连接配置。
   - 新增测试 C16（`tool` 转发 + `browser.*` 带 shop_id + readonly 重试）、C17（`services` 注入后可读）。
   - **按步骤借窗（2026-11-18 用户确认，摄影需要）**：`async with ctx.window() as shop_id:` —— 只在需要窗口的步骤里借，块结束立即归还。
     - runner 注入 `borrow / give_back` 回调；借不到或借窗超时抛 `WindowNotReady`（runner 照常回队尾，已存的确认点保留，下次从该步继续）。
     - 块内 `ctx.shop_id` 可用，`ctx.browser` 可用；块外 `ctx.shop_id` 为 None。
     - 块内再嵌套 `ctx.window()` 抛 RuntimeError；`needs_window=true` 的员工（runner 已整段借好）调用它时直接返回现有 shop_id，不重复借。
     - 新增 `async def debug_port(self) -> int`（块内可用，由 runner 注入回调，摄影脚本要用）。
     - 新增测试 C18（块内借、块后还）、C19（借不到抛 WindowNotReady）、C20（needs_window 员工不重复借）、C21（debug_port 块外抛错）。
     - runner 新增测试 R19：`needs_window=false` 的员工，前几步不借窗，进入 `ctx.window()` 时才借；借不到回队尾，确认点保留。
   - spec §4 同步更新。
5a. `tests/test_framework.py` 新增 T22（只能新增）：静态扫描 `employees/`，不许出现框架表名 `detail_task`、`detail_run`、`resource_lease`、`resource_info`、`pull_run`。
5. `framework/runner.py`：构造 Ctx 时传入 `script` 回调；runner 的行数上限放宽到 220。
   同时传入 `tool` 回调和 `services`。
   - `pull()` 里 `notify` 循环目前在 try 之外：返回值不是 `list[Item]` 时会直接抛出、不记 `PULL_FINISHED`。挪进 try，按 `Failed("pull 返回值不是 Item 列表：…")` 结算。新增测试 P04。
6. `framework/scheduler.py`：新增 `async def run_now(self, key) -> Result`，手动拉取也写一行 `pull_run`。API 的 `action: pull` 只调它，不直接调 `runner.pull`。新增测试 S04。

## 四、数据库（AI 不执行，只写脚本）
写 `deploy/sql/2026-11-18-drop-old-engine.sql`，内容为：
- `DROP TABLE IF EXISTS` 以下表：`work_request`、`work_attempt`、`retry_budget`、`control_command`、`execution_info`、`work_item`、`task_info`（**`execution_log` 等所有 `*_log` 日志表保留**，runner 的日志写在这里）；
- 用 queue / window / scheduler 的 `SCHEMA` 建新表（`detail_task`、`detail_run` 已存在时，用 `ALTER TABLE ADD COLUMN` 补缺失的列）。

**不许执行这个脚本**，由用户备份数据库后自己执行。业务表（feedback_case、claim_case、fba_*、video_*、erp_video_requirement、store_binding、sid_link、amazon_store 等）一个都不许动。

## 允许改的文件
上面第一节要删的，第三节要重写的，第四节要新建的 SQL；`tests/test_ctx.py` 只能新增 C15。其余文件不许动。

## 完成标准
贴出下面这些命令的**原始输出**：
```
cd backend
python -m pytest tests -q
python -c "import agent_platform.application, agent_platform.api.server"
rg -n "queueing|workqueue|executions|resources\.pool|from \.\.tasks|skills" agent_platform --glob "!employees/**"
```
- pytest：framework、window、ctx、runner 的用例全部通过；只允许 T16、T17、T18 失败（员工还没迁移）。
- 两个模块能正常 import。
- rg 在员工目录以外没有任何命中。

## 禁止
不重启服务，不执行 SQL，不开紫鸟窗口，不运行业务任务。spec 和现实有冲突时，停下来告诉我。

## 收尾
在本文件末尾追加 5 行：当前状态 / 删了哪些、改了哪些 / 测试输出摘要 / 没做完的 / 需要我决定的。

---
## 交接记录（施工方填写）
