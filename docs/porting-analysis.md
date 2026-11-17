# 三个数字员工：旧系统逻辑与当前框架落点

日期：2026-11-12。范围：摄影需求对接员、索赔、FBA 成本管控员。只记录业务逻辑、判定规则和落点，不涉及实现细节以外的编排。

## 0. 移植模板（以差评员工为准）

一个员工由六部分组成，启动时自动装配：

| 部件 | 位置 | 作用 |
| --- | --- | --- |
| 员工清单 | `employees/<key>/manifest.json` | 员工标识、说明、任务（handler、输入、时限、定时） |
| 处理器注册 | `employees/<key>/__init__.py` | `register(manager)` 注册 handler 与明细入口 |
| 业务模块 | 同目录若干 `.py` | 接口、规则、任务、页面脚本、明细 |
| 数据表 | `database/{sqlite,postgresql}/schema.sql` + `database/store.py` | 员工业务台账 |
| 日志事件 | `logs/catalog.py` | 新事件必须先登记，未登记写入直接报错 |
| 明细 | `detail(manager, task)` | 只读查询，供任务详情按需加载 |

启动链路：`load_employee_tasks()` 扫 `employees/*/manifest.json`，按 `manifest_key` 写入或更新 `task_info`；`register_handlers()` 扫 `*/__init__.py` 注册 handler。加员工不改调度和队列。

## 1. 摄影需求对接员

### 旧系统形态

- 角色 `ERP_VIDEO_COORDINATOR`（DE-000028），实现在 `video` 包（`ErpVideoClient`、`ErpVideoTodoService`、`ErpVideoProduction`、`ErpVideoProductionInput`）。
- 本地表 `erp_video_todos`：`origin`、`external_id`、`source_snapshot`、`state`、`video_url`、`last_error`、`store_sid`、`reopen_count`，唯一键 `(origin, external_id)`，状态 `TODO / READY / RETURNED`。
- 接口前缀 `/api/open/erp/system/design/ai-video-requirements`，认证 `X-App-Id` / `X-App-Secret`，不使用额外 Token。

| 接口 | 用途 |
| --- | --- |
| `GET .../page?pageNum&pageSize=200&completionStatus=未开始` | 拉取未开始需求 |
| `GET .../{id}` | 读详情，用于身份核验与回读 |
| `PUT .../{id}` | 回填完成状态、成片地址、存储路径、失败原因 |
| `POST .../upload` | multipart 字段 `file` 上传成片，返回 `data.url`、`data.storageKey` |

### 执行逻辑（旧）

1. 分页拉取，以响应 `total` 判定是否读全；重复编号和拉取期间状态已变的行只丢该条；分页没读全则整批不建任务。
2. 登记本地待办：只存需求编号、身份字段、指纹、成片地址和错误文案，不存需求正文和附件。
3. 制作真正开始时回写「制作中」：读详情 → PUT → 回读确认；已是其他状态不动。
4. 取得完整 MP4 后先落上传声明，再上传，拿到 `url` / `storageKey`，本地置 `READY`。
5. 回填前先读详情；ERP 已完成且成片一致视为成功不再写；已完成但成片不同按冲突处理，不覆盖。
6. 回填后 GET 回读，确认完成状态、成片地址、存储路径三者一致；历史失败原因在同一写入中清空，清不掉保留记录。
7. 无法制作时写 `failReason` + 失败状态（1–500 字），同样回读确认。
8. 重开：同一编号再次以「未开始」出现，且距上次交付超过间隔、重开次数未超上限时回到待处理。

### 判定规则

- 站点归一：美国→US、加拿大→CA、墨西哥→MX、英国/GB→UK、德国→DE、意大利→IT、法国→FR、西班牙→ES；`欧洲`、`EU`、多国一律拒绝（无法确定商品与字幕语言）。
- 视频类型：`主图视频`→商品展示、`SBV`→广告视频；其他类型拒绝。
- 成片地址必须是有效 HTTPS、长度不超过 4000；MP4 不超过 256 MB，文件头含 `ftyp`。
- 业务码 404 表示需求已在 ERP 删除，本地跟着收口；HTTP 404 且 `ERP_ADS_OPERATION_NOT_EXPOSED` 表示网关未开放该路由。
- 回填正文只带交付字段，不重复提交 ASIN、站点、比例等身份字段。

### 当前框架落点

- 目录 `employees/erp_video/`：`manifest.json`、`__init__.py`、`client.py`、`rules.py`、`pull.py`、`report.py`、`detail.py`、`repository.py`、`actions.py`；生成链路在 `employees/video/`（`pipeline.py` + `steps/s1`–`s7`）。
- 任务：`摄影需求拉取`（每 10 分钟）、`摄影生成`（按需求明细行手动提交）、`成片回传`（每 15 分钟）。
- 表 `erp_video_requirement`：需求编号唯一，状态 `PENDING / READY / DELIVERED / FAILED / BLOCKED / GONE`；生成产物落 `video_storyboard` / `video_asset` / `video_shot`。
- 日志事件：`video_pulled`、`video_reported`、`video_delivered`、`video_delivery_failed`、`video_marked_failed`、`video_blocked`、`video_step`、`video_failed`、`video_generated`。
- 成片来源：生成任务目录内 `final.mp4`，回传后同步本地需求状态；`data/video-results/<需求编号>.mp4` 只作为外部制作的收件箱保留。
- 窗口：整条生成链路只在入口 `ctx.window_for(sid)` 申请一次，步骤和脚本只使用 `shop_id`，禁止自行开窗。

### 明确不搬

- `ErpVideoProduction` 全文件（与 `creative_video_tasks`、`VideoService` 深度耦合）。
- `ErpVideoLocalScheduler`、`ErpVideoEmployee`、旧的 `result-url-field` 回传通道。
- 硬编码的 `maker`、固定店铺配置、Mac 凭据路径。

## 2. 索赔数字员工

### 旧系统形态

- 不是 `digital_employees` 的一行，而是 `shipmentclaims` 模块；`operatorName` 只是回填时写死的字符串「索赔数字员工」。
- 本地 10 张表：`shipment_claims`、`shipment_claim_attachments`、`shipment_claim_events`、`shipment_claim_erp_inbox`、`shipment_claim_automation_jobs`、`shipment_claim_sessions`、`shipment_claim_case_deliveries`、`shipment_claim_followup_deliveries`、`shipment_claim_erp_followup_links`、`shipment_claim_erp_sync`。
- ERP 接口前缀 `/api/open/erp/system/claim-difference`：

| 接口 | 用途 |
| --- | --- |
| `GET .../shipment-automation/pending?afterId=0&limit=200` | 待处理来源，游标严格递增 |
| `GET .../shipment-automation/materials?shipmentId=...` | 材料正文、附件清单、申诉文案 |
| `PUT .../shipment-claim` | 回填 `shipmentId`、`caseId`、`operatorName` |
| `GET/POST/PUT .../cases` | 内部跟进记录 |

- 亚马逊页面脚本（同源 JSON 调用，不点页面）：`read-session.js`（身份、inquiry、Case 详情）、`shipment-claim-probe.js`（资格与差异全量分页）、`shipment-claim-draft.js`（原因、文案、附件写入，无最终提交）、`shipment_claim_submit.py`（预览页 + 单次点击 + 回查）。

### 执行逻辑（旧）

1. 收件箱同步：按 `afterId` 分页读待处理，登记本地收件箱；游标必须递增，整轮结束后重置。
2. 处理前重读待处理，核对来源主键、货件、内部货件 ID、两种 SID、国家，全部一致才继续。
3. 店铺/站点身份核验：读取账号切换器的商户、商城、站点、来源域名，前后各核验一次。
4. 资格核验：`eligible`、`hasDiscrepancy`、`wmsrAllowed`、`inquiryStatus=OPEN`、无既有 `caseId`。
5. 差异全量分页：总数恒定、每页满页、累计等于总数；只取短缺行（`totalDiscrepancyQuantity<0`），逐行核对预计、实收、短缺与来源一致，且可调查、无 Case。
6. 材料下载：同源、单份不超过 5 MB、PDF/PNG/JPEG 文件头、字节数与 SHA-256 一致。
7. 写入：逐 SKU 写原因 `UNKNOWN`、写申诉文案（≤1000 字、不含占位符）、上传附件；每步写后回读。
8. 预览页确认地址与提交按钮可用，落提交意图，单次点击，回查 `caseId` 且状态 `SUBMITTED`。
9. 回填：`PUT shipment-claim`，HTTP 200 且 `code=0` 才算已回填；4xx 记被拒，超时/5xx 记未知，未知只用同一 Case 重试。
10. 跟进：`followupMode=ERP_CASES` 时把案件状态、亚马逊回复原文写入内部跟进记录。

### 判定规则

- 不提交：身份不一致、来源字段变化或消失、资格三项任一为假、已有 `caseId`、分页不全、数量不一致、附件不合规、已有提交意图。
- 未知结果只回查 `caseId` 与待处理列表，禁止重开案、重复点击、重复上传。
- 来源退出待处理列表记「来源已变化」，不覆盖他人已写入的 Case。
- 重试节奏：受阻 15 分钟、成功后次日固定时间、回填失败 1 小时（旧实现写死在代码里）。

### 当前框架落点

- 目录 `employees/claims/`：`client.py`、`rules.py`、`sync.py`、`check.py`、`submit.py`、`report.py`、`page.py`、`materials.py`、`bindings.py`、`detail.py`。
- 任务：`索赔收件箱同步`（15 分钟）、`索赔核验`（30 分钟）、`Case 回填`（15 分钟）、`索赔提交`（15 分钟，核验通过后直接提交，不再等人工授权）。
- 受阻重试：来源受阻后按「配置 → 时间与停止策略」的受阻索赔重新核验间隔（默认 900 秒）再次进入核验；映射缺失/歧义、来源本身没有差异等永久原因不自动重试。明细里可对单条「重新排队」，或先整批「重试受阻」处理人工已修好的窗口与登录。
- 表压成三张：`claim_case`（台账与业务状态）、`claim_attachment`（材料与哈希）、`claim_event`（提交意图与回查记录）。
- 状态：业务状态只有契约七态（`NOT_SUBMITTED / SUBMITTED_PENDING / REIMBURSEMENT_INITIATED / REIMBURSED / DENIED / CASE_CLOSED_NO_REPLY / NO_ACTION_REQUIRED`）；`INBOX / VERIFIED / BLOCKED / SUBMISSION_UNKNOWN / SUBMITTED / CLOSED` 是处理阶段，只驱动取数与重试，明细单列显示。批次状态取 `executions/status.py`。
- 日志事件：`claim_synced`、`claim_checked`、`claim_verified`、`claim_submitted`、`claim_writeback`、`claim_writeback_failed`。
- 店铺映射在 `store_mapping`（sid → 紫鸟店铺）和 `store_info`（当前紫鸟店铺）；业务只提交 sid，由紫鸟模块解析账号。

### 明确不搬

- 旧调度器、数据库 advisory lock、发布门禁、租约与 fencing token。
- 固定每日 09:00、`operatorName` 写死、旧 Codex 会话依赖。
- 以 `runtime/` 单机文件作为事实源；10 张表压成 3 张。

## 3. FBA 成本管控员

### 旧系统形态

- 角色 `FBA_COST_SPECIALIST`（DE-000004），实现在 `fba` 包和 `scripts/fba_*`：窗口驱动（PTY/JSONL）、成本执行器、官方模板准备、领星补价、永久防重台账、结果回读。
- 本地台账：预留（reservations）与尝试事件（attempt_events），键为「商户 + 站点 + FNSKU」。

### 现行规则（以 2026-10-07 之后的版本为准）

- 有 Amazon 推荐金额：推荐金额 × 1.3；无推荐金额：同商户同站点售价 × 0.35。
- 计算使用 Decimal，两位小数，`ROUND_HALF_UP`。
- 目标金额必须严格高于现有成本；现有成本证据有时效要求，过期不能提交。
- 候选：页面双筛选 `costValueSource=AMAZON` + `status=NO_UPDATE_REQUESTED`；`rmsCostProvidedBy=AMAZON`、币种一致、状态为 `APPROVED` 或 `NO_UPDATE_REQUESTED`、无争议、非低置信。
- 跳过：`SELLER` 来源、需证明文件、审核中/拒绝/未知、已有申请或争议、台账已有预留。
- 提交：1 条也走当批新导出的官方模板，只改「卖家新成本」单元格；提交前持久预留，提交后回读，成功判据是来源、状态、金额三者一致。
- 文档里 1.5 倍和 10/2 条阈值都是历史残留，已作废。

### 页面与接口契约

| 用途 | 地址 |
| --- | --- |
| 成本页 | `/inventory-reimbursement/cost-management` |
| 市场与商户目录 | `GET /inventory-reimbursement/api/v1/marketplaceMerchants` |
| 成本候选 | `GET .../cost-management/inventoryCostSummary?marketplaceId&merchantCustomerId&pageNumber&pageSize=100&costValueSource=AMAZON&status=NO_UPDATE_REQUESTED` |
| 导出模板 | `.../cost-management/fnskuReportForBulkUpdate` |
| 上传模板 | `.../cost-management/getPresignedS3UrlForBulkUpdate` |

### 当前框架落点

- 目录 `employees/fba/`：`rules.py`（候选筛选、两条公式、只增不减与历史下限、回读判定）、`page.py`（目录、范围核验、候选、导出、上传、跨来源回读）、`audit.py`（逐站点读取并写台账）、`price.py`（领星优先、SP-API 回退）、`workbook.py` + `xlsx.py`（官方模板只改目标格并逐格比对）、`submit.py`（提交）、`readback.py`（未确认结果的只读回查）、`browser.py`（成本页导航与站点切换）、`detail.py`。
- 任务：`FBA 成本核查`（手动，需要 `sid`）、`FBA 成本提交`（手动，`allow_submit` 默认 false）、`FBA 成本回查`（每 60 分钟，只读未确认尝试）。
- 表：`fba_cost_candidate`（候选）、`fba_cost_observation`（历史下限：AMAZON/批准/模板金额）、`fba_cost_batch`（批次）、`fba_cost_attempt`（业务键预留与回读证据，带 `sid`）。
- 日志事件：`fba_audited`、`fba_candidate_prepared`、`fba_candidate_excluded`、`fba_batch_reserved`、`fba_batch_started`、`fba_batch_uploaded`、`fba_batch_verified`、`fba_batch_failed`、`fba_readback_checked`。
- 未落地：真实页面校准；官方模板预估（QY 一次性授权）分支不搬；账号级周期、覆盖率和日报由新框架的任务/日志承担。补价已接领星：OpenAPI 签名与旧实现逐字节对齐，远程 MCP 走 `tools/call` → `action`；未配置/无价时回退 SP-API。

### 明确不搬

- `fba_window_driver`（PTY、Codex、外部守卫）、`fba_readonly_queue`、`fba_account_cycle` 的心跳与督导字段。
- `FbaExecutorService`、`FbaMonitorService`、`FbaStandardReviews`、`FbaAuditStandard`、`FbaRecordReader`、`FbaWorkflowRecords`。
- 旧云表、飞书/邮件通知、Mac 路径、写死的选择器与时限。

## 4. 三个员工的共同骨架

1. **来源 → 本地台账 → 判定 → 外部动作 → 回读**，五步固定。
2. 只保存业务编号、身份、指纹、结果和证据，不保存来源正文。
3. 「未知结果先回读、不重复提交」是硬约束。
4. 「执行成功」不等于「业务完成」；台账状态与执行状态分开记。

## 5. 店铺编号规则（必须分清）

| 编号 | 含义 | 用在哪 |
| --- | --- | --- |
| 正数 `sid`（如 376） | 领星店铺编号 | 差评、索赔来源记录；经 `deploy/store-bindings.json` 映射到紫鸟账号 |
| 负数 `sid`（如 -4） | 亚马逊店铺编号 | 智易飞授权目录（`/api/open/amazon/erp-ads/store/auth/enabled-stores`）；SP-API 透传用它 |
| `amazonSid`（可为负） | 亚马逊店铺编号 | 索赔来源记录里与正数 `sid` 同时出现，是两套编号的桥 |
| `amazonSellerId` | 亚马逊商户号（`A…`） | SP-API 路径里的 `sellerId` |
| `marketplaceId`（字母） | SP-API 市场编号 | SP-API 查询参数 |

同一份索赔来源记录会同时带正数 `sid` 和负数 `amazonSid`；不要把正数 `sid` 传给 SP-API，也不要用负数 `sid` 去店铺绑定里找紫鸟账号。

账号解析归紫鸟模块，数据在两张表：`store_mapping`（紫鸟账号 ↔ 领星店铺：sid、店铺名、站点，来自 ERP 映射表）和 `amazon_store`（智易飞亚马逊店铺目录：负数 sid、店铺名、站点、商户、市场）。业务只提交 sid：正数直接查映射表，负数先经亚马逊目录拿到店铺名再回映射表。映射表用 `python -m agent_platform.resources.import_mapping --file <ERP 导出 sql>` 导入。

绑定关系是「一个紫鸟账号 ↔ 多个领星 sid」：实测 566 行绑定里 37 个账号绑了多个 sid，最多 22 个；反向没有出现一个 sid 绑多个账号。所以按 sid 查账号是唯一方向，站点必须取自来源记录本身（索赔的 `site`、差评的 `marketplace_id`），不能从账号反推。亚马逊侧则相反：553 家授权店铺的「商户 + 市场」组合没有重复。

账号解析归紫鸟模块：`resources/directory.py` 读 `deploy/store-bindings.json`，业务只提交店铺 sid，经 `ctx.window_for(sid)` 申请窗口；需要判断“窗口是否已被人工打开”时用 `ctx.running_windows(sid)`。差评、索赔不再自己读绑定文件。
