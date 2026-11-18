# 任务 01：实现 framework/results.py + framework/queue.py

> 把下面整段原样发给 DeepSeek。

---

先读 `docs/ai-rules.md`，再读 `docs/framework-spec.md` 第 1、2、7 节。按 ai-rules 第一节"开工前"四步回复我，等我说"改"再动手。

## 要做什么
在 `backend/agent_platform/framework/` 下新建：
1. `__init__.py`（空）
2. `results.py`：严格按 spec §1。
3. `queue.py`：严格按 spec §2 实现 `DetailQueue`。
4. `backend/tests/conftest.py`：提供 `store` 夹具。用内存 SQLite 建 `detail_task`、`detail_run` 两张表，加上 spec 要求补的列。表结构写在 `framework/queue.py` 的 `SCHEMA` 常量里，conftest 只调用它。

## 只允许改这 4 个文件
其他任何文件都不许动，包括 `workqueue/`、`queueing/`、`database/`、员工目录。**这一步不接入现有系统，不改现有运行逻辑。**

补充（2026-11-18 修订）：
- 不建 `ctx.py`；测试已改为只在 ctx 相关用例里 import 它。`Ctx.for_test` 属于任务 03。
- `detail_task` 增加 `dirty` 列，见 spec §2。
- 允许在当前 venv 执行 `pip install pytest`，并新建 `backend/requirements-dev.txt`（内容仅 `pytest`）。这是第 5 个允许的文件。

## 完成标准
贴出下面这条命令的**原始输出**，要求这些测试全部通过：
```
cd backend
python -m pytest tests/test_framework.py -q -k "T01 or T02 or T03 or T04 or T05 or T06 or T07 or T12 or T13 or T14"
```
- 不许修改 `tests/test_framework.py`。
- 其余测试（T08、T09、T16–T18 等）这一步会失败，属于正常，不用管。
- 不许出现 `except ...: pass`。
- queue.py 不超过 300 行。

## 禁止
- 不重启服务，不改数据库文件，不开紫鸟窗口，不运行任何业务任务。
- 不新增 spec 里没有的公开方法、状态或参数。觉得 spec 有问题，停下来告诉我，不要自己改设计。

## 收尾
在本文件末尾追加 5 行：当前状态 / 改了哪些文件 / 测试输出摘要 / 没做完的 / 需要我决定的。

---
## 交接记录（施工方填写）

- 当前状态：任务 01 完成。`framework/results.py`、`framework/queue.py`（276 行，含 `SCHEMA`）、`framework/__init__.py`（空）、`tests/conftest.py`（内存 SQLite 的 `MemoryStore`，接口名同 `database/store.py`）已建；`backend/requirements-dev.txt` 只有 `pytest`（已装入当前 venv，pytest 9.2.0）。
- 改了哪些文件：以上 5 个（全部新建），另加本文件的交接记录；`workqueue/`、`queueing/`、`database/`、员工目录、`tests/test_framework.py` 一律没动。
- 测试输出摘要：`python -m pytest tests/test_framework.py -q -k "T01 or T02 or T03 or T04 or T05 or T06 or T07 or T12 or T13 or T14"` → `10 passed, 8 deselected in 0.02s`，exit 0。全量 `test_framework.py` 为 11 passed / 7 failed，失败的 7 条全是本步范围外：T08/T08b/T09/T09b 缺 `framework/ctx.py`（任务 03），T16/T17/T18 是既有员工代码与既有 `except: pass`（`queueing/service.py`、`runtime/posix.py`、`tools/codex.py` 等），新增的 4 个 py 文件不在 T18 命中列表里（已单独验过）。
- 没做完的：`ctx.py`、`window.py`、`runner.py`、`scheduler.py` 未建（按任务 02/03 走）；`finish`/`requeue` 的多语句写入没包事务（`store.transaction` 在夹具里已提供，等接入真实 Store 时再定）。
- 需要你决定的：① 新增跑批时沙箱拒绝在 `backend/` 写 `.pytest_cache`，pytest 会在用例全过后挂住；当前用的是全权限跑通并已删掉该缓存目录，要不要在 `pyproject.toml` 里固定 `cache_dir` 到 workspace 内可写路径（本步文件清单外，未改）。② 新批次 `_start` 会继承上一条批次的 `checkpoint`（T14 要求 `checkpoint_of` 在 recover 后仍返回 `{"stage": 3}`），spec §2 没写这条语义，请确认是否按“进度跟明细走”写进 spec。

### 任务 01b（2026-11-18）

- 当前状态：已完成。`requeue` 不再删除批次，改为 `status='REQUEUED'` 并保留 `checkpoint`；`_start` 改为继承“最近一个有 checkpoint 的批次”；`claim` 里 `shop_of` 抛异常时该条不建批次、留在 QUEUED 移到队尾、`reason` 写异常原文、`window_waits+1`，并继续领后面的明细。
- 改了哪些文件：`backend/agent_platform/framework/queue.py`（290 行）、`backend/tests/test_framework.py`（只在末尾追加 `test_T19`、`test_T20`，未改任何已有断言）、新增 `backend/pytest.ini`（`addopts = -p no:cacheprovider`），另加本记录。
- 测试输出摘要：`python -m pytest tests/test_framework.py -q -k "T01 or T02 or T03 or T04 or T05 or T06 or T07 or T12 or T13 or T14 or T19 or T20"` → `12 passed, 8 deselected in 0.04s`，exit 0；全量 `test_framework.py` 为 17 passed / 3 failed，3 条失败是既有问题（T16/T17/T18，`executions/context.py`、`queueing/service.py`、`runtime/posix.py`、`tools/codex.py` 等既有文件），新增/改动的 py 文件单独扫描无 `except: pass`。
- 没做完的：无（01b 范围内）。
- 需要你决定的：`employees/video/pipeline.py` 的改动不是本会话产生的——文件 mtime 为 `2026-11-18 16:30:11`，早于本会话开工时间（16:59），且开工时的 `git status` 已列出它为 modified；本会话只写过 framework 下 2 个 py、conftest、requirements-dev.txt、pytest.ini 和本记录。

### 任务 01c（2026-11-18）

- 当前状态：已完成。`SUCCEEDED` 且 payload 变化导致的重新入队视为新一轮：新增 `detail_task.round_start_run_id`（记本轮起点批次 id），`_start` 只继承 `id > round_start_run_id` 且有 checkpoint 的批次；`requeue`/`recover` 不改这个边界，所以中断续跑、临时故障回队尾仍继承确认点。
- 改了哪些文件：`backend/agent_platform/framework/queue.py`（297 行）、`backend/tests/test_framework.py`（只在末尾追加 `test_T21`），另加本记录；没有其他改动。
- 测试输出摘要：`-k "T01 or T02 or T03 or T04 or T05 or T06 or T07 or T12 or T13 or T14 or T19 or T20 or T21"` → `13 passed, 8 deselected in 0.04s`，exit 0；全量 `test_framework.py` 为 18 passed / 3 failed（仍是既有 T16/T17/T18）。
- 没做完的：无（01c 范围内）。`queue.py` 已 297 行；用户 2026-11-18 结项时把上限放宽到 350 行，同时要求后续新增行为优先放 `runner.py`，不放 `queue.py`。
- 需要你决定的：spec §2 “确认点继承”还需补上“新一轮起点用 `round_start_run_id` 划界”这条实现语义（由你写）。
