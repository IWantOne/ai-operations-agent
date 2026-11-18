# 任务 03：实现 framework/ctx.py

> 把分隔线之间的内容原样发给 DeepSeek（另开一个会话）。

---

先读 `docs/ai-rules.md`，再读 `docs/framework-spec.md` 第 1、4 节。按 ai-rules 第一节"开工前"四步回复我，等我说"改"再动手。

## 前提
本任务依赖任务 01 提供的 `framework/results.py`（`Transient`、`is_transient`）。
- 它还不存在时：可以先按 spec §1 的接口写代码，但**不许自己创建或修改它**。
- 测试要等任务 01 交付后再跑。

## 要做什么
新建 `backend/agent_platform/framework/ctx.py`，严格按 spec §4 实现 `Ctx`：
- `call(fn, *args, readonly, **kw)`：`readonly` 必须显式传；是临时故障且 `readonly=True` 时，按 2s、5s、15s 重试 3 次，仍失败抛 `Transient`，消息里带上原异常的类型和内容；其他情况原样抛出。
- `browser(action, **params)`：转给 `tool("browser."+action, ..., shop_id=...)`；没有 shop_id 时抛 RuntimeError。
- `log`、`save_progress`、`progress`、`mark_submitted`、`submitted`。
- `for_test(sleep, tool=None, shop_id=None)`：仅测试用，不连库、不开窗。
- 生产环境用的构造函数先只留签名，接收 `tool / log_writer / checkpoint` 这类回调。不实现与 runner 的连接，那是任务 04 的事。
- **ctx 上不能有 `store`、`queue`、`window` 属性。**

## 只允许改这 1 个文件
`backend/agent_platform/framework/ctx.py`

不许动 `executions/context.py`、`results.py`、测试文件，也不许动其他任何文件。这一步不接入现有系统。

## 完成标准
贴出下面这条命令的**原始输出**，C01–C10，以及 T08、T08b、T09、T09b、is_transient 必须全部通过：
```
cd backend
python -m pytest tests/test_ctx.py tests/test_framework.py -q -k "C0 or C10 or T08 or T09 or is_transient"
```
- ctx.py 不超过 150 行。
- 不许修改测试。觉得测试或 spec 有问题，停下来告诉我。

## 禁止
不重启服务，不改数据库，不开紫鸟窗口，不运行业务任务。

## 收尾
在本文件末尾追加 5 行：当前状态 / 改了哪些文件 / 测试输出摘要 / 没做完的 / 需要我决定的。

---
## 交接记录（施工方填写）

- 当前状态：`framework/ctx.py` 已按 spec §4 建成，84 行，只依赖 `framework.results`；C01–C10、T08、T08b、T09、T09b、is_transient 全绿，未接 runner。
- 改了哪些文件：新建 `backend/agent_platform/framework/ctx.py`；本文件末尾追加记录。其余文件未动。
- 测试输出摘要：`cd backend; python -m pytest tests/test_ctx.py tests/test_framework.py -q -k "C0 or C10 or T08 or T09 or is_transient"` → `15 passed, 15 deselected in 0.03s`。
- 没做完的：与 runner 的接线（`item`、`log_writer`、`checkpoint` 的实际注入，`mark_submitted` 落库）、`Item` 类型定义都留给任务 04；`item` 现为 `Any` 注解。
- 需要我决定的：无。`verification/no_swallow_check.py` 仍不存在（ai-rules §10 自己注明），本任务未创建它。

### 03b 补丁（2026-11-18）

- 当前状态：函数构造收 `progress`（续跑初值）、`mark_submitted` 合并 `_submitted` 并走确认点落盘、`submitted` 从 progress 读；`logs` 只在 `for_test` 收集，正式运行只走 `log_writer`。ctx.py 88 行。
- 改了哪些文件：`backend/agent_platform/framework/ctx.py`、`backend/tests/test_ctx.py`（只新增 C11/C12/C13 三个用例）。其余未动。
- 测试输出摘要：`-k "C0 or C10 or C11 or C12 or C13 or T08 or T09 or is_transient"` → `18 passed, 16 deselected in 0.07s`；原命令 → `15 passed, 19 deselected`。
- 没做完的：runner 侧的续跑接线（把 `checkpoint_of` 结果传进 `progress`）仍是任务 04。
- 需要我决定的：正式运行时 `logs is None`；若你希望正式运行也留内存日志副本，说一声我改。

### 03c 补丁（结项，2026-11-18）

- 当前状态：`save_progress` 在已 submitted 时强制合并 `_submitted=True`（传入缺省或 False 都覆盖），`_submitted` 本轮不可撤销；ctx.py 91 行。
- 改了哪些文件：`backend/agent_platform/framework/ctx.py`、`backend/tests/test_ctx.py`（只新增 C14）。其余未动。
- 测试输出摘要：`-k "C0 or C1 or T08 or T09 or is_transient"` → `19 passed, 16 deselected in 0.04s`；原命令 → `15 passed, 20 deselected`；手工验 `save_progress({"_submitted": False})` 后仍 `True`。
- 没做完的：任务 04 的续跑接线（把 `checkpoint_of` 结果作为 `progress` 传入）。
- 需要我决定的：无。任务 03 结项。
