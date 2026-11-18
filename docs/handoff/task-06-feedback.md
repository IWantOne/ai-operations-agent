# 任务 06：差评员工（feedback）迁移

> 发给 DeepSeek：本文件 + `task-06-09-common.md`。先读两份文件，按 ai-rules 开工前四步回复，等"改"。

## 现状（设计方已读）
- 拉取：`sync.py` 的 `feedback.pull`：从智易飞同步差评，写入 `feedback_case`，再调 `workqueue.notify`。
- 处理：`item.py` 的 `feedback.item`：`ctx.step_window` → 打开反馈页（`pages.py`）→ 找订单、读行状态（`cases.py`）→ 用 codex 分类（`classify.py`）→ 申请移除（`apply.py`）→ 回传（`delivery.py`）→ `ctx.release`。
- 已有业务模块：`pages / cases / classify / apply / delivery / bindings / repository`。

## 迁移
| 新文件 | 来自 | 要点 |
|---|---|---|
| `pull.py` | `sync.py` | 同步并写 `feedback_case` 的逻辑保留。每条差评返回 `Item(business_key=f"{sid}:{marketplace_id}:{order_id}", sid, payload={"case_id": ...})` |
| `run.py` | `item.py` | 按 case_id 读 `feedback_case`，执行原来的流程。删掉开窗和关窗；`account_chooser` 等未登录页面抛 `WindowNotReady` |
| `classify.py` | — | `ctx.tool("codex", readonly=True, ...)`（分类不改外部状态） |
| `apply.py` | — | 点"提交申请"**之前**调用 `ctx.mark_submitted()` |
| `delivery.py` | — | 回传智易飞是写操作：`readonly=False`，放在 `mark_submitted` 之后 |
| 删除 | `sync.py`、`item.py`、`__init__.py` 里的 `register`、`repository.requeue`、`new_cases` / `report_cases` 这类按状态挑数据的查询（改由框架排队） | |

## 结果映射（参照原来 item.py 的分支）
| 原来的分支 | 新结果 |
|---|---|
| 申请成功并回传 | `Succeeded("申请编号 X")` |
| 订单不在列表 / 不符合移除条件 | `Failed(原因)` |
| `EXISTING_TEXT_CONFLICT` / 页面出现预期外选项 | `NeedsReview(原因)` |
| `ORIGIN_MISMATCH` / 跳到账号选择页 | `WindowNotReady(原因)` |

## 测试 `tests/employees/test_feedback.py`
pull 返回 Item；run 的 4 种结果各 1 条；`apply` 提交前 `ctx.submitted` 为 True。

---
## 交接记录（施工方填写）
