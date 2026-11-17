# 整体设计（当前唯一依据）

日期：2026-11-16。本文只写已经落地或正在执行的边界；具体窗口规则仍以
[window-lifecycle.md](window-lifecycle.md) 为准，日志以 [logging-spec.md](logging-spec.md) 为准。

## 四条主干

| 主干 | 唯一入口 | 不允许 |
| --- | --- | --- |
| 执行控制 | `queueing` 接单、派发、取消、重试、收尾 | 任务、员工、脚本自己起协程或改生命周期 |
| 窗口资源 | `ctx.window_for(sid)` → `resources` / `queueing` | 员工或脚本自己开窗、关窗、接管窗口 |
| 页面操作 | `ctx.tool("browser.*")` → `tools/browser.py` | 员工直接调 `ziniao-cli page`、WebDriver、CDP |
| 员工明细 | `register_detail(handler, provider, kind)` | 员工自造返回字段、前端按员工标识特判 |

紫鸟连接固定为 WebDriver：`connectors/connections.py` 是唯一的窗口适配器。
摄影脚本通过 `employees/video/scripts/page_bridge.py` 使用执行传入的调试端口执行页面脚本，
不再启动 `ziniao-cli`；`page_bridge` 只在员工目录内做参数到 CDP 的转换。
页面能力只有一套：`tools/browser.py`；登录和切站共用 `tools/sellercentral.py`。

## 读模型：快照只放当前

- `/api/state` 只返回：任务、当前活动请求、每个任务最近一次执行、每个店铺最近一次租约、
  未关闭资源、执行次数。两秒轮询不再搬运历史。
- 历史请求走 `GET /api/work`（分页，可按类型、状态、任务、执行筛选）。
- 业务明细走 `GET /api/details?task_id=`；日志走 `/api/logs/query`。
- 新增页面数据前先问：它是不是“当前状态”？不是就不要放进快照。

## 员工目录契约

每个员工目录只允许承担五件事：

1. `manifest.json`：任务声明（名称、handler、输入、时限、定时）；
2. handler：调用 `ctx` 完成业务，不直接操作生命周期表；
3. `detail.py`：只读展示，只返回 `kind=cases|runs` 的标准字段；
4. `actions.py`：台账行上的业务动作，用 `manager.register_action(name, handler)` 登记；
5. `repository.py`：本员工业务表的唯一 SQL 入口。

每个员工只注册两个任务：`<employee>.pull` 和 `<employee>.process`。
`pull` 只拉来源、写待处理条目；`process` 按条目状态/步骤串行执行核验、提交、回填，
步骤统一用 `ctx.run_step(handler, values)` 调用，`process` 只收 `ctx`；
回填是最后一步，不再单独建“回填任务”。旧的 sync/check/submit/report 多任务拆分不再允许。
`.pull` 结束（成功或失败，排除取消/超时）时由 `queueing/lifecycle.finish` 自动提交同员工的 `.process`，
判重由 queueing 的 `reject_overlap` 负责。`.process` 只保留一个 30 分钟兜底用于 `next_at`/漏唤醒，
不再为每个步骤保留周期任务。

任务明细的标准字段：

```text
kind, title, summary, columns[], status{key,labels,tones},
completed[], action, row_action, rows[], run_status{key,labels,tones}
```

`run_status` 只用于“每次执行”的状态；业务台账状态继续放在 `status`。
执行状态词表只有一份：`executions/status.py`。`run_status` 由 `tasks/details.py` 校验，
缺列、缺 key 或 provider 自造字段会直接被接口拒绝。

## 状态码

对外只保留三组，定义在 `executions/status.py`：

- 任务/请求：`PENDING / RUNNING / SUCCEEDED / FAILED / NEEDS_REVIEW`
- 窗口：`OPENING / ACTIVE / CLOSING / CLOSED`
- 业务台账：`PENDING / DONE / NEEDS_REVIEW`

内部细状态（`QUEUED`、`RETRY_WAIT`、`PAUSED`、`CANCELLED`、`TIMEOUT`、`OPEN`、`RETURNED`、
`SUBMISSION_UNKNOWN` 等）只用于恢复和日志，接口放在 `raw_status` / `stage` / `reason`，
不再作为页面状态码。业务的具体结果（如 `REIMBURSED`、`SOURCE_STALE`）放 `stage_label` 或原因，
不再展开成独立状态码。日志级别只有 `INFO / WARNING / ERROR`。

账本允许“业务状态”和“处理阶段”分开：例如索赔 `status` 只存七个业务状态，
`step` 只驱动取数、自动重试和人工操作；明细同时展示两列，互不覆盖。

## 菜单职责

| 菜单 | 只回答一个问题 |
| --- | --- |
| 工作总览 | 现在哪些任务需要我处理 |
| 员工 | 每位员工有哪些任务，任务明细是什么 |
| 定时 | 哪些任务会按计划自动跑 |
| 进度看板 | 每位员工的任务处在哪个阶段 |
| 紫鸟资源 | 窗口现在被谁占用、谁在排队、店铺与窗口是否正常 |
| 日志 | 某次执行到底发生了什么 |
| 配置 | 连接、工具、容量、时间与停止策略 |

“紫鸟资源”内部再分三块：窗口与队列、浏览器与账户、诊断。执行请求不再默认铺在资源页。

## 自动任务

页面右上角“自动任务：开/停”控制定时触发。停用只跳过定时提交，手动运行、已有执行、
窗口归还和恢复不受影响。重新开启时，停机期间错过的触发记为“错过”，不会集中补跑。
