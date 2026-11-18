# 任务 04：实现 framework/runner.py + framework/scheduler.py

> 把分隔线之间的内容原样发给 DeepSeek（新开一个会话）。

---

先读 `docs/ai-rules.md`，再读 `docs/framework-spec.md` 的 §1、§2、§4，以及 §6 上方的"§5 任务 04 定稿"和"§5a"。然后读 `framework/` 下已有的 results.py、queue.py、window.py、ctx.py（**这几个文件都已验收，只允许做下面列出的改动**）。按 ai-rules 第一节"开工前"四步回复我，等我说"改"再动手。

## 要做什么
1. `framework/results.py`：只新增 `Item` 这个 dataclass，其他内容不动。
2. `framework/queue.py`：只做两处改动：
   - `Claim` 增加 `employee` 字段；
   - `rerun` 从继承的确认点里去掉 `_submitted`。
3. 新建 `framework/runner.py`：严格按"§5 任务 04 定稿"实现，包括结算表的每一行。
4. 新建 `framework/scheduler.py`：严格按"§5a"实现。
5. `logs/catalog.py`：只**新增**登记 5 个日志动作：`DETAIL_FINISHED`、`DETAIL_REQUEUED`、`WINDOW_GIVE_BACK_FAILED`、`PULL_FINISHED`、`FOREIGN_CLOSED`。已有条目不许改。

## 只允许改这些文件
- `backend/agent_platform/framework/results.py`（只新增 Item）
- `backend/agent_platform/framework/queue.py`（只做上面两处改动，总行数不超过 350）
- `backend/agent_platform/framework/runner.py`（新建，不超过 200 行）
- `backend/agent_platform/framework/scheduler.py`（新建，不超过 120 行）
- `backend/agent_platform/logs/catalog.py`（只新增条目）
- `backend/tests/test_runner.py`（只能新增用例，已有断言不许改）

**这一步不接入现有系统**：不改 application.py、api、queueing、员工目录，不启动服务。

## 完成标准
贴出下面两条命令的**原始输出**：
```
cd backend
python -m pytest tests/test_runner.py -q
python -m pytest tests/test_framework.py tests/test_window.py tests/test_ctx.py -q
```
- 第一条：R01–R17、P01–P03、S01–S03、R99 全部通过。
- 第二条：已验收的用例全部保持通过。只允许 T16、T17、T18 失败（它们是旧代码的问题）。
- runner.py 里只有 `give_back` 失败这一处可以"捕获异常后记日志、不往外抛"，其他地方一律不许。

## 禁止
不重启服务，不改数据库文件，不开紫鸟窗口，不运行业务任务。spec 和测试有冲突时，停下来告诉我，不要自己改设计。

## 收尾
在本文件末尾追加 5 行：当前状态 / 改了哪些文件 / 测试输出摘要 / 没做完的 / 需要我决定的。

---
## 交接记录（施工方填写）

- 当前状态：任务 04 完成。runner/scheduler 按 §5 定稿与 §5a 落地，两处调整（日志落表、claim 按员工过滤）已生效，未接入现有系统、未重启服务、未动库、未开窗。
- 改了哪些文件：`framework/results.py`（只加 Item）、`framework/queue.py`（Claim.employee、claim(employees=)、rerun 去 _submitted，共 335 行）、`framework/runner.py`（新建 196 行）、`framework/scheduler.py`（新建 60 行）、`logs/catalog.py`（只增 5 条：DETAIL_FINISHED/DETAIL_REQUEUED→execution_log.task，PULL_FINISHED→execution_log.schedule，WINDOW_GIVE_BACK_FAILED/FOREIGN_CLOSED→resource_log.window）、`tests/test_runner.py`（只新增 R18）。
- 测试输出：`python -m pytest tests/test_runner.py -q` → `26 passed in 0.26s`（R01–R17、R18、P01–P03、S01–S03、R99）；`python -m pytest tests/test_framework.py tests/test_window.py tests/test_ctx.py -q` → `3 failed, 46 passed in 0.28s`，失败仅 T16/T17/T18（旧代码问题，按任务允许）。
- 没做完的：未接入 application/api/queueing/员工目录（按任务要求本步不接入）；runner 的借窗/拉取改用 `asyncio.timeout` 而非 `wait_for`（`wait_for` 在借窗完成与取消同时发生时会吞掉外部取消，R16 曾因此失败）。
- 需要你决定的：1) `framework/queue.py` 在我动手前磁盘版本已与 18:08 读取版本不同（claim 的 docstring 消失，非本次改动所致），我按现状施工并补了含 employees 参数的新 docstring；如果还有其他会话在改 framework，请确认以谁为准。2) claim 的 `employees=None` 表示不限员工；空集表示一条都不领（runner 永远传 set，所以这条只在测试/调用方显式传空集时生效）。

