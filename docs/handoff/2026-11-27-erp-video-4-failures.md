# erp_video 4 条失败核对（#44/#43/#2402/#2403）

- 当前状态：只读核对完成；未改代码/配置/库、未重启、未开窗、未跑任务。运行库按配置为 `database/sqlite/unified.sqlite3`；明细=`detail_task`，执行=`detail_run`，需求=`erp_video_requirement`，日志=`execution_log/runtime_log/tool_call_log`。
- 结论：#44 的 UNRESOLVED 被 s5 当终态（binding 未失效；poll 13.0s，含 `open_agent_page` 8s settle，疑重载会话页打断首轮）；#43 是本地 UNKNOWN intent + `SESSION_STATE_LOST` 死锁，平台上是否有会话无证据；#2402=1800s 超时后重试遇 429（rc=1）；#2403=rc=1/1793s，stderr 前 20k 截断、尾部丢失，无法归类；2848/2883 分钟=now−`step_started_at`(s3)。
- 已改文件：无（仅新增本交接）。
- 未完成：#43 的 Creative Studio 会话列表、#44 的会话现状、#2403 的 stderr 尾部；都需要你授权只读开窗/读 codex 日志。
- 下一步/待你决定：见对话末尾 4 个问题（只读开窗、codex 日志、需求 id 口径、#43 列表不可读时是否等待）。

证据路径：`data/video/33063809267658/{direct-poll.json,api-start/binding.json,api-start/round1.receipt.json}`、`data/video/150444302802674/api-start/{round1.intent.json,round1.receipt.json,binding.json}`、`data/_probe/{cx_errors.txt,cx_scan.txt,cx_more.txt}`；接口只读了 `127.0.0.1:8765` 的 `/api/details`、`/api/logs/query`、`/api/state`、`/api/settings`。
