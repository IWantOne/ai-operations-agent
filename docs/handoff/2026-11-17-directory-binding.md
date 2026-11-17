# 差评 sid 解析：同店铺各站点一个账号（2026-11-17）

## 当前状态

- 根因：`store_mapping` 里 YIHANG 18 个 sid 都指向紫鸟账号「YIHANG主账号」（26880904166607），该账号已不在紫鸟（最新 getBrowserList 75 个店铺里没有）；旧逻辑按账号前缀找到 US/UK 两个子账号后按站点后缀收敛，DE 没有 `-de`，于是报歧义、差评 case #23 判 MANUAL。
- 现状：YIHANG 全部 sid（含 556）统一解析到 `yihang子账号-US`（27346594397085）。
- 全量 623 个 sid：599 可解析，24 个没有固定绑定仍报歧义（列表见“未完成”）。
- 代码与离线校验完成；**服务未重启，改动尚未生效**。

## 已改文件

- `backend/agent_platform/resources/directory.py`：删掉 `REGION_SUFFIX` / `EU_SITES` 的站点后缀收敛；解析顺序改为“映射账号在世 → 账号名前缀 → 固定绑定 → 报歧义”；固定绑定读 `deploy/store-bindings.json`（按 mtime 缓存）；报错里带出“固定绑定已不在紫鸟列表”。
- `deploy/store-bindings.json`：补 `637`（YIHANG-JP）→ `yihang子账号-US`，与同品牌其他 sid 一致。
- `verification/claims_check.py`：目录段改成新规则（后缀不参与归属；多候选取固定绑定；无绑定报歧义）。
- `AGENTS.md`：新增「店铺与账号：同店铺各站点只走一个账号」。

## 未完成

- 服务重启后新解析才生效；差评 `feedback_case` #23 仍是 MANUAL，需重试。
- 24 个 sid 在 `deploy/store-bindings.json` 里没有绑定行，仍报歧义（其中只有 140/195/321/453 在旧逻辑下能返回，返回的还是已失效的映射账号）：
  `-4800 -4801 137 140 141 143 144 145 195 225 226 278 321 401 402 453 466 598 599 624 699 776 858 859`
- 数据库里的 `store_binding` 表已没有代码引用（固定绑定改读 JSON），与 JSON 会逐渐不一致。

## 下一步

1. 重启服务（`deploy/start.ps1` 走 `/api/action` shutdown 收尾再起）。
2. 重试差评 #23，确认 US 账号里能切到 DE 的 feedback 页并完成移除申请。
3. 确认 556 处理后，再跑一轮差评处理验证其他站点。

## 待你决定

- 现在重启，还是等当前执行空闲后你自己重启。
- 上面 24 个 sid 各绑哪个紫鸟账号（尤其 `-4800/-4801` 这种负数 sid 是否也要固定绑定）。
- `store_binding` 表是否直接删掉（不再有代码读写）。
