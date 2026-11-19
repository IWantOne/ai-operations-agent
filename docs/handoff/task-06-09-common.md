# 任务 06–09 公共规则：员工迁移成 pull + run

> 前提：任务 05 已验收（旧引擎已删除；ctx 已有 `tool / script / services`）。
> 06 差评、07 索赔、08 FBA、09 摄影，4 路可以并行，**每路只改自己的员工目录**。
> 每个任务的指令 = 本文件 + 对应的 `task-0X-<员工>.md`。两份都发给 DeepSeek。

## 目标形态
```
employees/<key>/
  manifest.json   {"key", "name", "cron", "needs_window"}   # 去掉 handler、tasks 等旧字段
  pull.py         async def pull(ctx) -> list[Item]
  run.py          async def run(item, ctx) -> Succeeded | Failed | NeedsReview
  其余业务模块     保留：rules / client / repository / pages / steps ...（只做下面的机械替换）
```

## 机械替换表（逐条照做，不要发明新写法）
| 旧写法 | 新写法 |
|---|---|
| `def register(manager): ... manager.register("x.y", fn)` | 删掉。入口只剩 `pull.py`、`run.py` |
| 函数参数里的 `manager` | 改成 `ctx`；用 `ctx.services.store` 访问业务库，`ctx.services.connections` 访问外部连接 |
| `ctx.input[...]` | 拉取阶段：没有输入。处理阶段：`item.payload[...]`、`item.sid`、`item.business_key` |
| `ctx.step_window(sid)` / `ctx.window_for(sid)` / `ctx.release(...)` | **全部删掉**。窗口由 runner 借好，用 `ctx.shop_id` |
| `ctx.tool("browser.xxx", shop=shop, ...)` | `ctx.browser("xxx", ...)`（不再传 shop） |
| `ctx.tool("codex", ...)` 及其他工具 | `ctx.tool("codex", readonly=?, ...)`。**只读查询写 `readonly=True`，会改外部状态的写 `False`** |
| `ctx.script(argv, ...)` | 不变 |
| `ctx.run_step("x.y", values)` | 改成直接调用同一员工目录里的函数 |
| `ctx.save_progress` / `ctx.progress` | 不变（进度跟着明细走） |
| 提交类动作（申诉、索赔、写回 ERP、上传） | 动作**之前**调用 `ctx.mark_submitted()` |
| `from ...workqueue import notify` | 删掉；pull 改成**返回** `Item` 列表 |
| `WindowUnavailable` | `WindowNotReady`（来自 `framework.results`） |
| `RetryLater` | 临时故障抛 `Transient`；业务上"还没到时候"返回 `Failed("原因")`，由人重跑 |
| 返回 `{"ok": False, "reason": ...}` 等自定义结构 | 返回 `Failed(reason)` / `NeedsReview(reason)` / `Succeeded(evidence)` |
| 员工自己的重试逻辑（retry_candidates、BLOCKED 重排、`*_retry_seconds`） | **删除**。重试只由框架负责 |
| `from ...executions` / `...queueing` / `...workqueue` / `...resources` / `...database` | 不许出现 |
| `except Exception: pass` 或吞异常 | 不许出现 |

## 业务表
- 员工自己的业务表（feedback_case、claim_case 等）**保留**，继续记录业务事实，比如"申诉编号""已写回"。
- 业务表里的 `status` / `step` 列只作为业务记录，**不再用来决定是否排队或重跑**。排队状态只看框架的 `detail_task`。
- 员工代码不许读写框架表（T22 会检查）。

## 结果判定准则
| 情况 | 返回 |
|---|---|
| 业务完成 | `Succeeded(evidence="一句话 + 关键编号")` |
| 数据本身有问题，重跑也没用（缺字段、找不到订单、不符合规则） | `Failed("具体原因")` |
| 需要人判断（页面出现预期外的选项、文本冲突、金额异常） | `NeedsReview("具体原因")` |
| 页面没登录、跳到账号选择页 | 抛 `WindowNotReady("原因")` |
| 网络或接口临时故障 | 用 `readonly=True` 调用，让框架处理；不要自己 catch |

## 验收（每个员工都一样）
1. 新建 `backend/tests/employees/test_<key>.py`：至少覆盖 pull 返回 Item、run 的成功路径、run 的 1 个 Failed 路径、run 的 1 个 NeedsReview 路径。用 `Ctx.for_test` 加假的 `tool` 和 `services`（内存 SQLite），不连真实外部服务。
2. 贴出这些命令的原始输出：
   ```
   cd backend
   python -m pytest tests -q
   rg -n "manager|step_window|window_for|ctx\.release|run_step|workqueue|executions|RetryLater|WindowUnavailable" agent_platform/employees/<key>
   ```
   - pytest：T17 里本员工那一项通过，T16、T18、T22 对本员工目录没有命中，`test_<key>.py` 全部通过。
   - rg：0 个命中。
3. **不运行真实业务**。真实冒烟由用户在全部迁移完成后统一做。

## 禁止
只改 `employees/<key>/` 和 `tests/employees/test_<key>.py`。不改 framework、connectors、tools、其他员工目录。不重启服务，不改数据库，不开紫鸟窗口。业务规则（rules.py 里的判定逻辑）**原样保留**；看到可疑的业务规则，记进交接文件，不要顺手改。

## 旧明细（2026-11-18 迁移后库里残留 48 条，用户确认的处理方式）
正式库 `detail_task` / `detail_run` 里保留了旧引擎时期的明细，payload 和 checkpoint 是旧格式，新的 `run.py` 不一定认得。
1. 员工迁移和测试都完成后，**只读**查询本员工名下的旧明细，写一个只读脚本 `backend/tools/list_old_details.py <employee_key>`（只允许新建这一个文件，多个员工共用；已存在就直接用，不要改）。列出：id、business_key、status、payload 的字段名、最近一个批次的 checkpoint 字段名。
2. 把输出贴进交接记录，并逐条给出建议：
   - **可直接用**：payload 字段新 `run.py` 都认得 → 保留；
   - **需转换**：写清旧字段到新字段的对应关系；
   - **丢弃**：已经 SUCCEEDED 的、业务表里已无对应记录的、下次拉取会重新生成的。
3. **不许修改或删除这些行**，等用户决定。用户确认后，另写一个转换或清理脚本，先对副本执行，贴输出，再由用户对正式库执行。
4. 带 `_submitted` 的旧确认点一律建议保留并标需人工，不建议丢弃（可能已经提交过）。

## 收尾
在对应的 task 文件末尾追加 5 行：当前状态 / 改了哪些文件 / 测试输出摘要 / 没做完的 / 需要我决定的。
