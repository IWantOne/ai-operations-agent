# 摄影生成链路：一步一个文件

日期：2026-11-13。范围：把老系统「ASIN → 九镜脚本 → 九张首帧 → Creative Studio 逐镜生成 → 成片 → 回传」这条链路，按新框架拆成独立的步骤文件。需求以老系统 `skills/amazon-asin-creative-video` 与 `docs/CREATIVE_VIDEO_PIPELINE.md` 为准。

## 总览

```
s1_evidence.py   商品事实与参考图
s2_storyboard.py 全片简报 + 九镜脚本
s3_frames.py     九张首帧
s4_submit.py     上传并提交 Creative Studio
s5_clips.py      逐镜状态与九段下载
s6_package.py    字幕/配乐/渲染或本地拼接
s7_report.py     回传智易飞
```

每一步只做一件事，读上一步落下的产物，写出自己的产物和状态；任何一步失败都停在原地，不回头重做已完成的部分。共享能力单独成文件：`ledger.py`（九镜台账）、`artifacts.py`（文件与哈希）、`rules.py`（阈值、授权、防重）、`repository.py`、`detail.py`、`pipeline.py`（只负责顺序与检查点）。

## 每一步需要什么

### s1_evidence.py 商品事实与参考图

| 项 | 内容 |
| --- | --- |
| 输入 | 需求（ASIN、子 ASIN、站点、店铺、比例、用途、人群）；商品页与参考图 |
| 做什么 | 读真实商品页，锁定变体、颜色、数量、尺寸比例、结构、Logo 依据；区分「观察事实 / 页面宣称 / 未知」 |
| 输出 | `facts.json`：事实清单 + 参考图路径与哈希 |
| 依赖 | 紫鸟窗口（`ctx.window_for(sid)` 申请一次，后续步骤复用 `shop_id`）+ 浏览器工具；商品页地址按站点拼 |
| 判定 | 变体、颜色、数量、结构都有依据才算通过；缺项写明确原因 |
| 失败 | 页面打不开或资料缺项 → 停在 EVIDENCE，不进入脚本 |

### s2_storyboard.py 全片简报与九镜脚本

| 项 | 内容 |
| --- | --- |
| 输入 | `facts.json` |
| 做什么 | 先写全片简报与摄影方向，再排 scene01–scene09；每镜一个职责，不套固定槽位 |
| 输出 | `storyboard.json`：九镜，每镜 `Scene / Start / Action / Camera / End / Preserve`、时长（默认 5 秒）、站点语言 |
| 依赖 | `codex` 工具（老系统这一步是唯一必须 Codex 的步骤） |
| 判定 | 九镜齐全；每镜五项非空；总时长 ≥45 秒；服饰类平铺不超过三镜 |
| 失败 | 缺项或时长不足 → 停在 STORYBOARD，重写该镜，不动其他镜 |

### s3_frames.py 九张首帧

| 项 | 内容 |
| --- | --- |
| 输入 | `storyboard.json` + 参考图 |
| 做什么 | 逐镜生成独立首帧，按 `主体 → 动作状态 → 机位 → 光色材质 → 保持项` 组织提示词；实际查看后登记 PASS |
| 输出 | `scene01–scene09.png` + 每镜 `sha256`、`frameStatus`、`repairCount`、`imagePrompt` |
| 依赖 | 图像生成能力（Codex 内置图像生成，已实测可用） |
| 判定 | 九张互不相同、文件存在且哈希一致、视觉检查 PASS；拼图、重复图、复制原图不算 |
| 失败 | 单镜最多定向修复两次；两次不过停在 FRAMES 并写明原因，不带病提交 |

### s4_submit.py 上传并提交

| 项 | 内容 |
| --- | --- |
| 输入 | 九张首帧 + 九镜脚本 |
| 做什么 | 在绑定的紫鸟窗口里打开 Creative Studio，上传九张首帧，按固定模板拼第一轮消息，提交生成 |
| 输出 | `conversationId`、提交回执、逐镜附件与哈希绑定 |
| 依赖 | 浏览器工具 + Creative Studio 会话接口（老系统 `creative_session_api.py`，需迁移） |
| 判定 | 会话 ID 拿到、九张附件哈希与页面状态逐张对上才算提交成功 |
| 失败 | 结果未知先回查，不重发；页面错误按原文记录，不猜 |

### s5_clips.py 逐镜状态与九段下载

| 项 | 内容 |
| --- | --- |
| 输入 | `conversationId` |
| 做什么 | 先轮询工程状态，逐镜判定「已生成 / 在途 / 缺失 / 失败」，全部有 videoId 后按 videoId 逐段取回 |
| 输出 | `scene01–scene09.mp4` + 每镜状态与哈希 |
| 依赖 | Creative Studio 会话接口 |
| 判定 | 每镜文件真实存在、可解码、时长 ≥5 秒 |
| 失败 | 缺失或失败只补该镜；连续三次无产出停该镜，不整条重来 |

### s6_package.py 包装与成片

| 项 | 内容 |
| --- | --- |
| 输入 | 九段分镜 |
| 做什么 | 走平台渲染（字幕写进渲染模型、配乐尽力绑定）或本地 ffmpeg 直拼；下载或生成成片 |
| 输出 | `final.mp4` + 核验记录（九镜顺序、实际时长、音轨、字幕） |
| 依赖 | 渲染接口 / `ffmpeg`（`deploy/install-ffmpeg.ps1` 安装到 `deploy/bin/ffmpeg`） |
| 判定 | 成片文件存在且可解码，九镜顺序与时长对得上；预览链接、单镜文件不算成片 |
| 失败 | 渲染失败可重试；结果未知写 UNKNOWN，保留九段不删 |

### s7_report.py 回传智易飞

| 项 | 内容 |
| --- | --- |
| 输入 | `final.mp4` |
| 做什么 | 上传成片、回传需求完成状态 |
| 输出 | 回传结果与证据 |
| 依赖 | 智易飞上传（已有 `video.report`） |
| 判定 | 上传返回成功且需求状态更新 |
| 失败 | 结果未知先查需求状态，不重复上传 |

## 共享文件

| 文件 | 职责 |
| --- | --- |
| `pipeline.py` | 只按顺序调用步骤、申请一次窗口、写检查点；失败直接抛出 |
| `preflight.py` | 生成前检查 Codex、紫鸟 CLI、会话脚本和 ffmpeg，缺一项不进入付费步骤 |
| `media.py` | 解析 ffmpeg/ffprobe，读取每段与成片真实时长 |
| `repository.py` | 分镜与首帧落库，供下一次按 ASIN+站点续做 |
| `ledger.py` | 九镜台账：每镜首帧与分镜的 state/path/sha256/attempts；缺哪镜补哪镜 |
| `artifacts.py` | 产物目录、文件命名、哈希、落库 |
| `rules.py` | 每镜时长、总时长、重试上限、平铺比例、授权与防重 |
| `detail.py` | 任务明细：阶段、每镜状态、证据；需求行的“生成视频”动作 |

## 已接能力

1. **Codex 出图**：`s3` 明确要求使用 Codex 内置图像生成，并校验 PNG、尺寸、文件大小、九镜互不重复；纯占位图或脚本画图会被拒绝。
2. **Creative Studio 会话接口**：`scripts/video-platform-direct.py` 承担提交、轮询、催做、取回；`video-platform-clips.py` 负责按字节取回单镜。
3. **ffmpeg**：`deploy/install-ffmpeg.ps1` 下载官方 essentials 包到 `deploy/bin/ffmpeg`，`media.py` 解析并核验每段与成片时长；也可用 `FFMPEG_PATH` 覆盖。
4. **商品资料读取**：`s1` 在统一申请的紫鸟窗口里打开商品页，记录标题、地址和抓取时间；参考图与事实细化仍需按真实页面校准。

## 窗口边界

整条链路只在 `pipeline.py` 入口调用一次 `ctx.window_for(sid)`，得到 `shop_id` 后传给 s1、s4、s5。步骤和外部脚本都不解析 sid、不调用 `store open`、不自己开窗；业务代码里出现第二处开窗即视为缺陷。

## 不做的事

- 不把九镜塞进一个文件，也不让一步做两件事；
- 不重发结果未知的提交，不重复付费生成已完成的镜头；
- 不用预览链接、单镜文件或拼图冒充成片；
- 不把 Agent 自述当视觉/音频验收。
