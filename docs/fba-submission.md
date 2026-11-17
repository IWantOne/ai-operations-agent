# FBA 成本提交链路设计

日期：2026-11-12。结论：FBA 必须能提交。提交是改真实金额的动作，按「一条也走官方模板、只改目标单元格、只提交一次、未知只回查」执行。

## 0. 当前状态

已落地：官方模板导出与下载、只填「卖家新成本」并逐格比对、批次预留与尝试记录、预签名上传一次、跨 `AMAZON`/`SELLER` 两个来源回读判定、未确认结果的独立只读回查任务；`openpyxl==3.1.5` 已引入。

只增不减：候选必须严格高于现有成本、最新批准金额和全部历史下限（`fba_cost_observation` 中的 AMAZON、批准、模板金额），低于任一已知下限都不进上传。官方模板里的「Amazon 预估成本」「最新核准成本」也作为下限，且不修改任何非目标单元格（值、类型、格式、批注、超链接逐个比对）。

日元站目标金额含非零小数时停下记 `NEEDS_PRECISION_DECISION`，不擅自取整；其余站点按两位小数提交。

售价来源已接：无推荐金额分支先按「商户 + 站点」在领星店铺目录定位唯一店铺，再按同店铺、同 MSKU 查 Listing 常规售价 × 0.35；领星两种传输都支持——OpenAPI（App ID／Secret 签名）或远程 MCP（`X-Mcp-Key`，`tools/call` → `action`），在「配置 → 工具 → 领星」按实际权限二选一。领星未配置、无价、匹配不唯一或币种不符时，回退智易飞的店铺授权目录与 SP-API 常规售价（`/listings/2021-08-01/items/{sellerId}/{sku}`）。

未落地：真实页面上的校准（导出、预签名上传、回读、站点切换）。

## 1. 前置条件（按顺序）

| # | 条件 | 现状 |
| --- | --- | --- |
| 1 | 无推荐金额分支的售价来源 | 未接入。旧系统优先领星同商户同站点 `listing.price`，失败回退 SP-API 常规售价。我们已有 `amazon.request` 工具可走 SP-API，领星只有接入配置、没有客户端 |
| 2 | 官方模板导出与下载 | 未接入。页面报告接口返回预签名下载地址 |
| 3 | 本地读写 xlsx | 缺依赖。运行时是 Python 3.11.15，没有 `openpyxl`；本项目目前没有第三方依赖 |
| 4 | 永久账本 | 未建。键为「商户 + 站点 + FNSKU」，预留后同一键不可重复提交 |

依赖这一条需要先定：引入 `openpyxl`，还是自写最小 xlsx 读写。建议引入，自写解析模板风险更高。

## 2. 页面契约

全部在已登录的 Seller Central 标签内用同源请求完成，凭证不离开页面。

| 步骤 | 请求 | 关键返回 |
| --- | --- | --- |
| 导出官方报告 | `GET /inventory-reimbursement/api/v1/cost-management/fnskuReportForBulkUpdate?marketplaceId&merchantCustomerId&language`，头带 `anti-csrftoken-a2z` | `readyToDownload`、`location`（预签名下载地址，有效期很短） |
| 下载模板 | `GET location` | xlsx 字节 |
| 取上传地址 | `GET .../cost-management/getPresignedS3UrlForBulkUpdate?marketplaceId&merchantCustomerId&batchId` | `presignedS3Url` |
| 上传 | `PUT presignedS3Url`，`Content-Type: application/vnd.openxmlformats-officedocument.spreadsheetml.sheet` | HTTP 200，只代表文件已上传 |
| 回读 | `GET .../cost-management/inventoryCostSummary?...&costValueSource=SELLER` | 目标 FNSKU 的来源、状态、金额 |

## 3. 提交流程

1. **复核**：重新读取候选与资格，不沿用上一轮快照；金额、币种、身份任一变化即排除该行并保留原因，其余继续。
2. **导出**：当批新导出官方模板，一条也导出，不复用旧模板。
3. **填表**：只写「卖家新成本」列的空单元格；目标行必须与商户、站点、FNSKU、ASIN、币种同时匹配；非目标单元格一个都不改；只在原 xlsx 包内替换目标格，其余条目按原字节写回。
4. **校验**：重算每行金额与判定结果一致；原件里不得存在未受控的新成本；模板里的 Amazon 预估成本、最新核准成本必须低于目标；非目标格的值、类型、格式、批注、超链接与原件一致。
5. **预留**：按业务键写入账本，记录金额、币种、批次号、工作簿哈希和证据。
6. **开始**：写「尝试已开始、结果未知」事件，先于上传落库。
7. **上传**：取预签名地址，只 PUT 一次，记录状态码与字节哈希。
8. **回读**：等待后跨 `AMAZON`/`SELLER` 两个来源查同一 FNSKU，保存命中页原始响应与观测时间。成功判据是身份一致且来源 `SELLER`、金额等于目标（或争议金额等于目标）；`DOCUMENT_REQUIRED` 单独记并跳过；其余记结果未知。
9. **收口**：成功记已批准；失败或未知保留证据，同一批次不重复上传；结果未知进入 `FBA 成本回查` 任务，按任务定时（默认 60 分钟）只读复查，不重新提交。

## 4. 判定与禁止

- 目标必须严格高于现有成本、最新批准金额和全部历史下限（含官方模板金额）。
- 已有预留或尝试事件的业务键只回查，不再进入提交流程。
- 批次内商户、站点、币种任一不一致，整批拒绝。
- 上传失败或结果不明，记未知；不得换批次重传。
- 回读金额不一致，保留原因交人工核对，不自动重提。
- 日元站目标含非零小数时停人工决定，不擅自取整。

## 5. 框架落点

| 项 | 方案 |
| --- | --- |
| 任务 | `FBA 成本提交`（手动，`allow_submit` 默认 false）、`FBA 成本回查`（每 60 分钟只读复查） |
| 表 | `fba_cost_candidate`（候选）、`fba_cost_observation`（历史下限）、`fba_cost_batch`（批次）、`fba_cost_attempt`（业务键、批次、目标金额、事件、回读证据、`sid`） |
| 日志 | `fba_batch_reserved`、`fba_batch_started`、`fba_batch_uploaded`、`fba_batch_verified`、`fba_batch_failed`、`fba_readback_checked`，全部先登记 |
| 时限 | 导出、下载、上传、回读等待、当前成本时限、来源时限进 `settings/timing.py` |
| 文件 | 工作簿与回执落 `data/fba/`，表里存哈希与路径 |

## 6. 风险与待定

- 预签名上传必须在页面内发起；旧系统也是这么做的，浏览器跨域和凭据边界要先确认。
- 模板列名随页面语言变化（旧代码按「賣家新成本」定位），需要固定语言参数。
- 领星补价优先、SP-API 回退；领星凭据由用户维护，未配置时按具体原因回退。
- 改价不可逆，只能再次提交更高价；提交入口必须人工授权，不做定时自动提交。
