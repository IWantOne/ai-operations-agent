# 任务 07：索赔员工（claims）迁移

> 发给 DeepSeek：本文件 + `task-06-09-common.md`。先读两份文件，按 ai-rules 开工前四步回复，等"改"。

## 现状（设计方已读）
- 拉取：`sync.py` 的 `claims.pull`：从智易飞拉待索赔记录（`client.pending`），写入 `claim_case`，再 `notify`。
- 处理：`item.py` 的 `claims.item` = `run_step("claims.check")` → `run_step("claims.submit")` → `run_step("claims.report")`。
  - `check.py`：借窗，在卖家后台核查货件和数量，下载材料（`materials.py`）。
  - `submit.py`：借窗，上传附件并提交索赔。
  - `report.py`：写回智易飞（`client.writeback / followup`）。
- 员工自己的重试：`repository.retry_candidates`、`rules.retryable / text_blocked`，以及配置里的 `claim_blocked_retry_seconds`、`claim_text_retry_seconds`。

## 迁移
| 新文件 | 来自 | 要点 |
|---|---|---|
| `pull.py` | `sync.py` | 每条返回 `Item(business_key=str(source_id), sid, payload={"claim_id": ...})` |
| `run.py` | `item.py` | 依次调用 `check(item, ctx)` → `submit(item, ctx)` → `report(item, ctx)`，都是普通 async 函数，**同一个窗口**连续用。每步完成后 `save_progress({"stage": ...})`，续跑时跳过已完成的步骤 |
| `check.py` | — | 只读核查。下载材料走 `ctx.call(..., readonly=True)` |
| `submit.py` | — | 点"提交"**之前** `ctx.mark_submitted()` |
| `report.py` | — | 写回 ERP 是写操作，`readonly=False` |
| 删除 | `item.py`、各文件里的 `register`、`retry_candidates`、`requeue`、`by_step`、`rules.retryable / text_blocked` 里**只为重排服务**的部分、两个 `*_retry_seconds` 配置读取 | |

## 结果映射
| 原来的情况 | 新结果 |
|---|---|
| 提交成功并写回 | `Succeeded("Case ID X")` |
| `quantity_problem` / `attachment_problem` / 材料缺失 | `Failed(原因)` |
| 原来标 BLOCKED、要等一段时间再试的（`retryable`） | `Failed(原因 + "，可稍后人工重跑")`。**不再自动重排** |
| 页面文本冲突、需要人判断 | `NeedsReview(原因)` |
| `ORIGIN_MISMATCH` / 未登录 | `WindowNotReady(原因)` |
| 提交后写回失败 | 已 `mark_submitted`，框架会判 `NeedsReview` |

⚠️ 原来"自动等一段时间再试"的行为会消失（用户 2026-11-18 已同意）。施工方迁移时，把 `rules.retryable` 原来覆盖的原因清单原样抄进交接文件，由用户决定其中哪些其实属于临时故障（`Transient`）。

## 测试 `tests/employees/test_claims.py`
pull 返回 Item；run 成功路径（三步依次执行）；`quantity_problem` 判 Failed；续跑时 `progress={"stage":"submitted"}` 只执行 report；submit 之前 `ctx.submitted` 为 True。

---
## 交接记录（施工方填写）
