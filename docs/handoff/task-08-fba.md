# 任务 08：FBA 成本员工（fba）迁移

> 发给 DeepSeek：本文件 + `task-06-09-common.md`。先读两份文件，按 ai-rules 开工前四步回复，等"改"。

## 现状（设计方已读）
- 拉取：`audit.py` 的 `fba.pull`：**拉取阶段就借窗**（`ctx.step_window(sid)`），在卖家后台读 FBA 成本页面，用领星和 SP-API 查价（`price.py`），按 `rules.plan` 生成候选，`notify` 入队。
- 处理：`item.py` 的 `fba.item` = `run_step("fba.submit")` → `run_step("fba.readback")`。
  - `submit.py`：借窗、生成 Excel（`workbook.py` / `xlsx.py`）并上传。
  - `readback.py`：借窗、回读确认结果。
- 安全闸：manifest 里 `allow_submit: false`，但旧的 `fba.item` 把它强制改成了 True（见诊断文档 P1-3）。

## ✅ 用户已决定：方案 A（2026-11-18）
原因：FBA 库存成本（rmsCost 等）只能从卖家后台网页内部接口读，SP-API 和领星均未找到公开接口。以后若找到接口，再把读成本挪回拉取。原拉取要借窗口，和框架"拉取不借窗"冲突，两种做法如下（按 A 执行）：
- **A（推荐）**：拉取只按店铺**列出要核查的店铺**，每个店铺返回一个 `Item(business_key=f"audit:{sid}:{date}", payload={"kind": "audit"})`。`run` 判断 `kind`：`audit` 就借窗读页面、查价、生成候选，然后把候选**写进 `fba_cost_candidate` 业务表**；同一个 run 接着处理这些候选的提交和回读。缺点：一个店铺一条明细，粒度比较粗。
- **B**：拉取改成只用接口（领星 / SP-API），不读页面。需要先确认页面上的数据能不能从接口拿到。

## 迁移（按 A）
| 新文件 | 来自 | 要点 |
|---|---|---|
| `pull.py` | `audit.py` 前半段 | 列出启用的店铺 → 每个店铺返回 1 个 audit Item |
| `run.py` | `audit.py` 后半段 + `item.py` | 读页面 → 查价 → `rules.plan` → 写候选 → 对每个候选执行 submit → readback。每完成一个候选 `save_progress` |
| `submit.py` | — | 上传**之前** `ctx.mark_submitted()`。**删除强制 `allow_submit=True` 的代码**：`allow_submit` 从 manifest 读，为 False 时只生成 Excel，返回 `NeedsReview("allow_submit=false，Excel 已生成待人工提交：路径")` |
| `price.py` | — | 领星和 SP-API 查价都是 `readonly=True` |
| 删除 | `item.py`、所有 `register`、`notify` 调用 | |

## 结果映射
| 情况 | 结果 |
|---|---|
| 全部候选提交并回读一致 | `Succeeded("提交 N 条，回读一致")` |
| 没有候选 | `Succeeded("无需调整")` |
| `allow_submit=false` | `NeedsReview(Excel 路径)` |
| 回读不一致（`rules.verdict`） | `NeedsReview(差异)` |
| 价格来源缺失（`_fail`） | 该候选记为失败写进业务表；全部失败时返回 `Failed` |

## 测试 `tests/employees/test_fba.py`
pull 每个店铺 1 个 Item；`allow_submit=false` 判 NeedsReview 且没有调用上传；回读一致判 Succeeded；回读不一致判 NeedsReview。

---
## 交接记录（施工方填写）
