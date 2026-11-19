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

- **当前状态**：feedback 已迁成 `pull.py` / `run.py` 并接入 framework；`tests/employees/test_feedback.py` 5 条全绿；全量 pytest 3 个失败均为其他员工/共享文件，失败信息不含 `employees/feedback`。
- **改了哪些文件**：`feedback/{manifest.json,__init__.py,repository.py,pull.py,run.py,pages.py,fbm.py,classify.py,delivery.py,bindings.py}`；`tools/sellercentral.py`；`tests/employees/test_feedback.py`；`tools/list_old_details.py`。旧 `sync.py/item.py/apply.py` 已从磁盘删除。
- **测试输出**：`python -m pytest tests/employees/test_feedback.py -q` → `5 passed in 2.08s`；`python -m pytest tests -q` → `2 failed, 105 passed in 3.00s`，失败为 T17（erp_video 缺 run.py）、T18（其他共享/摄影文件），均无 feedback 命中；T16、T22 通过；`rg manager|step_window|... feedback` → 0 命中。
- **没做完的**：旧明细 18 条只读盘点完成，未改/未删任何行；等待你决定是否按“保留并人工重跑”处理。
- **需要用户决定的**：旧明细 18 条是否按“保留并人工重跑”处理；无其他阻塞。

### sellercentral 公开签名（本任务唯一修改方）
```python
read(ctx)
wait_login(ctx, timeout)
switch_market(ctx, code, timeout, trace=None)
prepare(ctx, marketplace_id, timeout, trace=None)
feedback_url(host, mcid=None)          # 新增：反馈页地址
is_feedback_page(url)                  # 新增：页面判定
host_for(marketplace_id)               # 未改
```
内部函数 `_click(ctx, selector)`、`_click_text(ctx, labels)`、`_wait_market_row(ctx, code, seconds)`、`_wait_row_state(ctx, code)`、`_home_url(ctx)`。页面读取一律 `readonly=True`，点击/切站/跳转一律 `readonly=False`；`ctx.sleep` 已全部改为 `asyncio.sleep`。

### 旧明细盘点（只读，2026-11-19 查询正式库）
`python backend/tools/list_old_details.py feedback`：共 **18 条**，全部 `status=NEEDS_REVIEW`，`payload` 均为 `{"case_id"}`，最近批次 `checkpoint` 均为空；业务表 `feedback_case` 对应记录均为 `MANUAL/DONE`、无 `case_id`、无 evidence，因此都不含 `_submitted`，没有已提交风险。

| detail id | business_key | 建议 |
|---|---|---|
| 23 | 26 | 可直接用：保留，人工 rerun |
| 24 | 25 | 可直接用：保留，人工 rerun |
| 25 | 27 | 可直接用：保留，人工 rerun |
| 26 | 24 | 可直接用：保留，人工 rerun |
| 27 | 21 | 可直接用：保留，人工 rerun |
| 28 | 23 | 可直接用：保留，人工 rerun |
| 29 | 16 | 可直接用：保留，人工 rerun |
| 30 | 22 | 可直接用：保留，人工 rerun（重跑可能仍 Failed：订单不在反馈列表） |
| 31 | 15 | 可直接用：保留，人工 rerun |
| 32 | 10 | 可直接用：保留，人工 rerun |
| 33 | 1 | 可直接用：保留，人工 rerun |
| 34 | 2 | 可直接用：保留，人工 rerun |
| 35 | 4 | 可直接用：保留，人工 rerun（重跑可能仍 Failed：订单不在反馈列表） |
| 36 | 5 | 可直接用：保留，人工 rerun |
| 37 | 6 | 可直接用：保留，人工 rerun |
| 38 | 7 | 可直接用：保留，人工 rerun |
| 39 | 8 | 可直接用：保留，人工 rerun |
| 40 | 9 | 可直接用：保留，人工 rerun（重跑可能仍 Failed：订单不在反馈列表） |

无“需转换”或“丢弃”条目：payload 字段新 `run.py` 全部认得，且不是 SUCCEEDED、业务表仍有记录、下次拉取不会重新生成。