CREATE TABLE IF NOT EXISTS platform_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS execution_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    execution_id INTEGER,
    borrow_id INTEGER,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    execution_id INTEGER,
    borrow_id INTEGER,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    execution_id INTEGER,
    borrow_id INTEGER,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS system_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    execution_id INTEGER,
    borrow_id INTEGER,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_call_log (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id INTEGER,
    execution_id INTEGER,
    borrow_id INTEGER,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS execution_log_execution_time ON execution_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS resource_log_execution_time ON resource_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS runtime_log_execution_time ON runtime_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS system_log_execution_time ON system_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS tool_call_log_execution_time ON tool_call_log(execution_id, occurred_at, id);

CREATE TABLE IF NOT EXISTS feedback_case (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    sid TEXT NOT NULL,
    store_name TEXT NOT NULL DEFAULT '',
    marketplace_id TEXT NOT NULL,
    order_id TEXT NOT NULL,
    feedback_date TEXT NOT NULL,
    rating INTEGER NOT NULL,
    comment TEXT NOT NULL,
    external_id TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'NEW',
    step TEXT NOT NULL DEFAULT 'APPLY',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL,
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    execution_id INTEGER,
    case_ref TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    checked_at REAL,
    UNIQUE(sid, marketplace_id, order_id)
);

CREATE INDEX IF NOT EXISTS feedback_case_status ON feedback_case(status, updated_at);

-- 每条明细的处理批次：一次处理一行，日志跟着 execution_id 走。
CREATE TABLE IF NOT EXISTS feedback_case_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    case_id INTEGER NOT NULL REFERENCES feedback_case(id),
    execution_id INTEGER,
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE INDEX IF NOT EXISTS feedback_case_run_case ON feedback_case_run(case_id, at);

CREATE TABLE IF NOT EXISTS erp_video_requirement (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    requirement_id TEXT NOT NULL UNIQUE,
    asin TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    video_type TEXT NOT NULL DEFAULT '',
    video_ratio TEXT NOT NULL DEFAULT '',
    store_sid TEXT NOT NULL DEFAULT '',
    store_name TEXT NOT NULL DEFAULT '',
    fingerprint TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'PENDING',
    attempts INTEGER NOT NULL DEFAULT 0,
    next_at REAL,
    reason TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    storage_key TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    reopen_count INTEGER NOT NULL DEFAULT 0,
    pulled_at REAL NOT NULL,
    delivered_at REAL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS erp_video_requirement_status ON erp_video_requirement(status, updated_at);

CREATE TABLE IF NOT EXISTS claim_case (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    source_claim_id TEXT NOT NULL UNIQUE,
    shipment_id TEXT NOT NULL,
    sid TEXT NOT NULL DEFAULT '',
    amazon_sid TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    store_name TEXT NOT NULL DEFAULT '',
    quantity_source TEXT NOT NULL DEFAULT '',
    shipped_quantity INTEGER,
    received_quantity INTEGER,
    shortage_quantity INTEGER,
    materials_url TEXT NOT NULL DEFAULT '',
    material_files TEXT NOT NULL DEFAULT '[]',
    merchant_id TEXT NOT NULL DEFAULT '',
    marketplace_id TEXT NOT NULL DEFAULT '',
    claim_text TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'NOT_SUBMITTED',
    step TEXT NOT NULL DEFAULT 'INBOX',
    reason TEXT NOT NULL DEFAULT '',
    case_id TEXT NOT NULL DEFAULT '',
    inquiry_status TEXT NOT NULL DEFAULT '',
    operator_name TEXT NOT NULL DEFAULT '',
    erp_status TEXT NOT NULL DEFAULT '',
    erp_written_at REAL,
    shipment_db_id TEXT NOT NULL DEFAULT '',
    erp_followup_id TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

-- 台账的两条索引在 _migrate 里建：旧库要先补 status/step 列，再建索引。

CREATE TABLE IF NOT EXISTS claim_attachment (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL REFERENCES claim_case(id),
    name TEXT NOT NULL,
    proof_type TEXT NOT NULL DEFAULT '',
    media_type TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_attachment_claim ON claim_attachment(claim_id);

CREATE TABLE IF NOT EXISTS claim_event (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL REFERENCES claim_case(id),
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_event_claim ON claim_event(claim_id, created_at);

-- 每条索赔的处理批次：一次处理写一行，状态取执行状态，日志跟着 execution_id 走。
CREATE TABLE IF NOT EXISTS claim_case_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL REFERENCES claim_case(id),
    execution_id INTEGER,
    step TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_case_run_claim ON claim_case_run(claim_id, at);

CREATE TABLE IF NOT EXISTS fba_cost_candidate (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_key TEXT NOT NULL UNIQUE,
    merchant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    fnsku TEXT NOT NULL,
    asin TEXT NOT NULL DEFAULT '',
    msku TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    before_cost TEXT NOT NULL DEFAULT '',
    baseline TEXT NOT NULL DEFAULT '',
    candidate TEXT NOT NULL DEFAULT '',
    baseline_source TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    policy_version TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS fba_cost_candidate_state ON fba_cost_candidate(state);

-- 只增不减的历史下限：同一业务键观察到的 AMAZON 成本、批准成本和模板金额。
-- 同一（键、类型、金额）只留一行，金额是下限比较的唯一依据。
CREATE TABLE IF NOT EXISTS fba_cost_observation (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    business_key TEXT NOT NULL,
    merchant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    fnsku TEXT NOT NULL,
    currency TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    amount TEXT NOT NULL,
    evidence TEXT NOT NULL DEFAULT '',
    observed_at TEXT NOT NULL DEFAULT '',
    digest TEXT NOT NULL UNIQUE,
    created_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS fba_cost_observation_key ON fba_cost_observation(business_key);

CREATE TABLE IF NOT EXISTS fba_cost_batch (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL UNIQUE,
    merchant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    currency TEXT NOT NULL,
    workbook_sha256 TEXT NOT NULL DEFAULT '',
    original_sha256 TEXT NOT NULL DEFAULT '',
    workbook_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'RESERVED',
    reason TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);

CREATE TABLE IF NOT EXISTS fba_cost_attempt (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    batch_id TEXT NOT NULL,
    sid TEXT NOT NULL DEFAULT '',
    merchant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    fnsku TEXT NOT NULL,
    asin TEXT NOT NULL DEFAULT '',
    msku TEXT NOT NULL DEFAULT '',
    target TEXT NOT NULL DEFAULT '',
    before_cost TEXT NOT NULL DEFAULT '',
    currency TEXT NOT NULL DEFAULT '',
    state TEXT NOT NULL DEFAULT 'RESERVED',
    evidence TEXT NOT NULL DEFAULT '',
    readback TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL,
    UNIQUE(merchant, marketplace, fnsku)
);

CREATE INDEX IF NOT EXISTS fba_cost_attempt_batch ON fba_cost_attempt(batch_id);

-- 每个（紫鸟账号, 站点）最近一次核价的日期与结果：拉取只为“今天还没核过”的站点生成明细，
-- 上次失败的等人工重跑（框架：失败/需人工是终态，不自动重跑）。
CREATE TABLE IF NOT EXISTS fba_cost_audit_day (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    account TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    audited_on TEXT NOT NULL DEFAULT '',
    result TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    UNIQUE(account, marketplace)
);

CREATE TABLE IF NOT EXISTS store_binding (
    sid TEXT PRIMARY KEY,
    brand TEXT NOT NULL DEFAULT '',
    browser_id TEXT NOT NULL,
    account_name TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS store_binding_browser ON store_binding(browser_id);

CREATE TABLE IF NOT EXISTS sid_link (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    positive_sid TEXT NOT NULL,
    negative_sid TEXT NOT NULL,
    store_name TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL,
    UNIQUE(positive_sid, negative_sid)
);

CREATE TABLE IF NOT EXISTS amazon_store (
    store_id TEXT PRIMARY KEY,
    sid TEXT NOT NULL,
    account_id TEXT NOT NULL DEFAULT '',
    seller_name TEXT NOT NULL DEFAULT '',
    amazon_seller_id TEXT NOT NULL DEFAULT '',
    marketplace_id TEXT NOT NULL DEFAULT '',
    marketplace TEXT NOT NULL DEFAULT '',
    currency_code TEXT NOT NULL DEFAULT '',
    region TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    updated_at REAL NOT NULL
);

CREATE INDEX IF NOT EXISTS amazon_store_sid ON amazon_store(sid);

CREATE TABLE IF NOT EXISTS video_storyboard (
    task_id TEXT NOT NULL,
    scene_no INTEGER NOT NULL,
    script TEXT NOT NULL DEFAULT '',
    seconds INTEGER NOT NULL DEFAULT 5,
    PRIMARY KEY (task_id, scene_no)
);

CREATE TABLE IF NOT EXISTS video_asset (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    task_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL DEFAULT '',
    asin TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    scene_no INTEGER NOT NULL DEFAULT 0,
    mime_type TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL,
    byte_count INTEGER NOT NULL,
    content BLOB NOT NULL,
    created_at REAL NOT NULL,
    UNIQUE(task_id, kind, scene_no)
);

CREATE TABLE IF NOT EXISTS store_info (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    shop_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    expired INTEGER NOT NULL DEFAULT 0,
    oauth TEXT NOT NULL DEFAULT '',
    seen_at REAL NOT NULL
);
