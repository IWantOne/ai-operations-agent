# 任务 09：摄影员工（erp_video + video）迁移

> 发给 DeepSeek：本文件 + `task-06-09-common.md`。先读两份文件，按 ai-rules 开工前四步回复，等"改"。

## 现状（设计方已读）
- **两个目录**：`erp_video/`（对接智易飞需求：pull、pick、item、report）和 `video/`（生成流水线：`pipeline.py` + `steps/s1–s7` + `scripts/`）。
- 拉取：`erp_video/pull.py`：拉智易飞的摄影需求，写 `erp_video_requirement`，`notify` / `discard`。
- 处理：`erp_video/item.py` → `run_step("erp_video.pick")` → `run_step("video.generate")`。`pipeline.generate` 先 `window_for`，跑完 s1–s7 后 `release`。中途 s3、s5 会 `release` 再重新借窗。
- s1 读商品页（browser）；s2 分镜（codex）；s3 出图（codex）；s4 提交平台（script + 窗口）；s5 收视频（script + 窗口）；s6 用 ffmpeg 拼接（script）；s7 回传（`erp_video/report.py`，写智易飞）。
- `pipeline.py` 有乱码，有一行 `if` 被吞进了注释（见现状地图）。

## 迁移
| 新文件 | 来自 | 要点 |
|---|---|---|
| **合并成一个员工** `erp_video/` | `video/` 整个目录移进 `erp_video/video/` | 只保留一个 manifest：`key="erp_video"`、**`needs_window=false`**（按步骤借窗，见下） |
| `pull.py` | `erp_video/pull.py` | 每条需求返回 `Item(business_key=str(requirement_id), sid, payload={"asin","site","video_type","requirement_id"})`。原来的 `discard`（需求撤销）改为：不返回该条，并在业务表里标撤销 |
| `run.py` | `item.py` + `pipeline.generate` | 按 `STEPS` 依次执行，每步完成后 `save_progress({"stage": 下一步, "task": task})`，续跑时从 `progress["stage"]` 继续。**删掉所有 window_for / release**；只有需要窗口的步骤用 `async with ctx.window():` 包起来 |
| `steps/s1` | — | `ctx.browser("goto"/"read")` |
| `steps/s2、s3` | — | `ctx.tool("codex", readonly=False, ...)`（生成有成本，不自动重试） |
| `steps/s4` | — | 提交平台**之前** `ctx.mark_submitted()` |
| `steps/s5、s6` | — | `ctx.script` 不变 |
| `steps/s7` | `report.py` | 写回智易飞，`readonly=False` |
| `preflight.py` | — | 依赖缺失（codex、ffmpeg）→ `Failed("缺少依赖：X")` |
| `pipeline.py` | — | **修复乱码**：注释和报错信息重写成正常中文，恢复被吞进注释的那行 `if` |
| 删除 | `pick`、`item.py`、所有 `register`、`reset.py`（如果只为旧引擎服务）、`resume.py` 里和执行级 `resume_data` 相关的部分 | |

## 结果映射
| 情况 | 结果 |
|---|---|
| s7 回传成功 | `Succeeded("视频 URL")` |
| 某一步 `result.ok=False`（原来抛 `RuntimeError(stage + 失败)`） | 提交前 → `Failed("阶段 X：原因")`；提交后 → 框架判 NeedsReview |
| s1 商品页没打开到目标地址 | `Failed(原因)` |
| codex 失败 | 原样抛出（框架判 Failed） |

## 按步骤借窗（2026-11-18 用户确认）
| 步骤 | 窗口 | 说明 |
|---|---|---|
| s1 商品页证据 | **借** | `async with ctx.window(): 读商品页`，读完立即归还 |
| s2 分镜、s3 出图 | 不借 | codex，可能几十分钟，不占窗口 |
| s4 提交平台、s5 收视频 | **借** | 放在**同一个** `async with ctx.window():` 块里，`ctx.debug_port()` 取端口传给脚本；s4 提交前 `mark_submitted` |
| s6 拼接、s7 回传 | 不借 | ffmpeg 和智易飞接口 |

- s4/s5 借不到窗口 → 抛 `WindowNotReady` → 明细回队尾。因为 s1–s3 的确认点已存，下次直接从 s4 开始，**不会重新出图**。
- 注意：s4 之后已 `mark_submitted`，如果 s5 中途借不到窗口或出错，框架判需人工（不会重复提交）。

## 测试 `tests/employees/test_erp_video.py`
pull 返回 Item；从 `progress={"stage":"CLIPS"}` 续跑时只执行 s5–s7；s4 提交前 `ctx.submitted` 为 True；preflight 缺依赖判 Failed；**s2、s3 执行期间没有借窗**（假 borrow 回调记录调用时机）；s4 借不到窗口时抛 WindowNotReady，且 s3 的确认点保留；`pipeline.py` 能 import，`rg "鐢|锛|銆"` 0 个命中。

---
## 交接记录（施工方填写）

1. **当前状态**：任务 09 完成。`erp_video` 已是单一 pull+run 员工，`video/` 合并在 `erp_video/video/`；manifest `needs_window=false`；s1 单独借窗，s4+s5 共用一个 `ctx.window()`，s2/s3/s6/s7 不借。未重启服务、未开紫鸟窗口、未跑真实业务、未调用 codex。
2. **改了哪些文件**：新增 `erp_video/run.py`、`backend/tests/employees/test_erp_video.py`；改写 `erp_video/{manifest,pull,repository,client,__init__}.py`；移动 `employees/video/` → `erp_video/video/`，改写 `pipeline/preflight/reset/repository/steps/s1–s7`，并修掉 `scripts/creative_session_api.py` 一处 `except: pass`（改为 stderr 记录）；删除 `erp_video/{item,report,process,actions,detail}.py`、`video/{manifest,resume}.py`、`verification/{erp_video_check,video_pipeline_check,video_reset_check}.py`；`verification/window_boundary_check.py` 的路径改为 `employees/erp_video/video`。
3. **测试输出**：`tests/employees/test_erp_video.py` 10 passed；全量 pytest 117 passed、仅 T18 失败（命中 `__main__.py`、`connectors/*`、`runtime/posix.py`、`tools/codex.py`，**不含 employees/erp_video**）；rg 旧关键字 0 命中；window_boundary_check 通过。
4. **没做完的**：① `ctx.services` 没有只读工具配置，preflight 未预检 codex，首次 codex 调用失败由框架判 Failed；② 框架默认 `detail_timeout_seconds=2400` 小于 `video_generation_wait_seconds=3600`，s5 长轮询会被明细超时打断，需在「配置 → 时间与停止策略」把明细超时调到大于生成等待 + 取回余量；③ ERP 撤销后重新出现且 detail 已 SUCCEEDED 时，四字段 payload 不变，`notify` 不会开新一轮；④ `verification/stage_model_check.py` 按指令未动；⑤ T18 全量仍因非本员工文件失败。
5. **需要我决定的**：① 是否给 `ctx.services` 增加只读工具配置（或在 tools 增加 codex 探测）以恢复 codex 预检；② 明细超时的正式值（建议 ≥ 生成等待 + 600 秒）；③ 撤销后重做是否允许在 payload 增加稳定版本字段，否则该场景不会自动重跑。

### `list_old_details.py erp_video` 原始输出

```json
[
  {"id": 41, "business_key": "48", "status": "FAILED", "payload_fields": ["requirement_id"], "checkpoint_fields": ["stage", "task"]},
  {"id": 42, "business_key": "41", "status": "FAILED", "payload_fields": ["requirement_id"], "checkpoint_fields": ["stage", "task"]},
  {"id": 43, "business_key": "40", "status": "NEEDS_REVIEW", "payload_fields": ["requirement_id"], "checkpoint_fields": ["stage", "task"]},
  {"id": 44, "business_key": "39", "status": "NEEDS_REVIEW", "payload_fields": ["requirement_id"], "checkpoint_fields": ["stage", "task"]}
]
共 4 条
```

逐条建议（另只读核对：`erp_video_requirement` 里 39/40/41/48 四条业务行都在，状态均为 PENDING）：
- **id 41（需求 48）**：payload 兼容，最新 checkpoint `stage=EVIDENCE`；**可直接用**，人工重跑会从 s1 开始。
- **id 42（需求 41）**：同上，**可直接用**，从 s1 开始。
- **id 43（需求 40）**：checkpoint `stage=SUBMITTED`，旧确认点没有 `_submitted`，无法确认 s4 是否已提交；**保留并标需人工**，先核对平台会话/ERP 成片再决定是否重跑，不建议直接重跑。
- **id 44（需求 39）**：checkpoint `stage=CLIPS`，说明 s4 已提交；**可直接用**，人工重跑从 s5 续跑，不会重复提交。
- **丢弃**：无。四条业务行都还在 PENDING，且没有 `_submitted` 之外需要丢弃的旧确认点。

