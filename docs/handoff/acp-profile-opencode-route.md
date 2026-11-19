# 交接：ACP profile 改用 opencode-go 路由

- 当前状态：`dsh --profile acp` 已可用，ACP v1 握手 + session/new + session/prompt 全部通过，模型走了 opencode-go/deepseek-v4.1-flash。
- 已改文件：`C:\Users\WN2\.dsh\profiles\acp\cordis.patch.yml`（原文件备份为同目录 `cordis.patch.yml.bak-20261118-233246`）。
- 权限：acp patch 追加 `- id: permission`（dsh-permission-presets），三个预设 + `defaultPreset: danger-full-access`，新会话即“全部自动批准”；备份 `cordis.patch.yml.bak-20261119-091727`。
- 未完成：acp profile 的 opencode-go 只挂了 deepseek-v4.1-flash 一个模型，与 desktop profile 的 24 个模型列表不一致。
- 下一步：若要在 Quick 里换模型，把 desktop patch 中 opencode-go 的 models 列表整段复制进 acp patch；或改为由设置在两个 profile 间共享。
- 待你决定：是否保留单模型最小配置（避免两份列表漂移），还是补全列表。

备注：凭据来自 `C:\Users\WN2\.dsh\.credentials.yaml` 的 `OPENCODE_GO_API_KEY` 引用，环境变量未设置；本文件不含任何密钥。
