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
