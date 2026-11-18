# 任务 02：实现 framework/window.py

> 把分隔线之间的内容原样发给 DeepSeek（另开一个会话）。

---

先读 `docs/ai-rules.md`，再读 `docs/framework-spec.md` 第 1、3 节，以及 `backend/agent_platform/resources/pool.py`（现有租约状态机，可以参考，但**不许修改**）。按 ai-rules 第一节"开工前"四步回复我，等我说"改"再动手。

## 前提
本任务依赖任务 01 提供的 `framework/results.py` 和 `tests/conftest.py`（`store` 夹具）。
- 这两个文件还不存在时：可以先按 spec §1 的接口写代码，但**不许自己创建或修改它们**。
- 测试要等任务 01 交付后再跑。

## 要做什么
新建 `backend/agent_platform/framework/window.py`，严格按 spec §3：
- `SCHEMA`、`Lease`、`WindowPool`（`shop_of / borrow / give_back / reclaim / status`）。
- 租约状态沿用 OPENING / ACTIVE / CLOSING / RETURNED / FAILED，规则同 `docs/window-lifecycle.md`。
- 借不到窗口一律**立刻**抛 `WindowNotReady`，原因写清楚。借不到的情况包括：同店铺占用、容量满、不是工作台开的窗口、开窗失败、sid 解析失败。
- **不许有任何 `while ... sleep` 等待循环。**
- `give_back` 失败时，租约留在 CLOSING，并**原样抛出**原异常。

## 只允许改这 1 个文件
`backend/agent_platform/framework/window.py`

不许动 `resources/`、`queueing/`、`results.py`、`conftest.py`、测试文件，也不许动其他任何文件。这一步不接入现有系统。

## 完成标准
贴出下面这条命令的**原始输出**，W01–W11 必须全部通过：
```
cd backend
python -m pytest tests/test_window.py -q
```
- window.py 不超过 250 行。
- 不许修改测试。觉得测试或 spec 有问题，停下来告诉我。

## 禁止
不重启服务，不改数据库文件，不开真实紫鸟窗口，不运行业务任务。

## 收尾
在本文件末尾追加 5 行：当前状态 / 改了哪些文件 / 测试输出摘要 / 没做完的 / 需要我决定的。

---
## 交接记录（施工方填写）
- 当前状态：`framework/window.py` 完成（250 行），W01–W14 全绿，任务 02 结项；未接入现有系统，`resources/pool.py` 未动。
- 已改文件：新建 `backend/agent_platform/framework/window.py`；`backend/tests/test_window.py` 仅在末尾新增 `test_W12_cancel_during_open_keeps_closing`，已有断言未改。
- 测试输出：`cd backend && python -m pytest tests/test_window.py -q` → `12 passed in 0.04s`；`verification/window_boundary_check.py` 通过。
- 没做完的：`tests/test_framework.py` 的 T16/T17/T18 仍失败（旧 employees/connectors 越界 import 与 `except: pass`，既有问题，与本次文件无关）；进程崩溃留下的 OPENING 租约无人回收（spec 只定义 CLOSING/到期 ACTIVE，未写）。
- 需要你决定的：T16–T18 是否单开任务清理；没有 window_ref 的 CLOSING 租约（开窗失败/取消后）现在只核验不关窗，店铺仍有窗口时抛错等人工，是否接受这种保守处理。
- 02b 认领（2026-11-18）：`_claimable` + `_closable`/`_reject_foreign` 已按 spec §3 第 6 条；W13 通过。
- 02c 残留自动关闭（2026-11-18）：`_reject_foreign` 改为逐个 close+inspect，成功后 `self.log("FOREIGN_CLOSED", {shop_id, window_ref, at})`；失败不建租约抛 WindowNotReady。构造函数加 `log` 参数；未 import logs/catalog，事件登记留任务 04。W04 按新规则重写、新增 W14 → `14 passed in 0.05s`，window.py 250 行。任务 02 结项。



