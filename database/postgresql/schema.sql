CREATE TABLE IF NOT EXISTS platform_setting (
    key TEXT PRIMARY KEY,
    value TEXT NOT NULL
);

CREATE TABLE IF NOT EXISTS task_info (
    id BIGSERIAL PRIMARY KEY,
    name TEXT NOT NULL,
    employee_key TEXT NOT NULL DEFAULT '',
    input_data TEXT NOT NULL DEFAULT '{}',
    enabled INTEGER NOT NULL DEFAULT 1,
    timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 3600,
    resume_enabled INTEGER NOT NULL DEFAULT 0,
    manifest_ref TEXT,
    handler TEXT NOT NULL,
    sync_data TEXT,
    created_at DOUBLE PRECISION NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS retry_budget (
    id BIGSERIAL PRIMARY KEY, retry_limit INTEGER NOT NULL, used INTEGER NOT NULL DEFAULT 0
);
CREATE TABLE IF NOT EXISTS work_request (
    id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL,
    task_id BIGINT REFERENCES task_info(id), execution_id BIGINT,
    root_id BIGINT, previous_request_id BIGINT, parent_attempt_id BIGINT, budget_id BIGINT NOT NULL REFERENCES retry_budget(id),
    source TEXT NOT NULL DEFAULT 'manual', operation_key TEXT UNIQUE,
    input_hash TEXT NOT NULL, run_input TEXT NOT NULL DEFAULT '{}', policy TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'QUEUED', wait_reason TEXT, ready_at DOUBLE PRECISION,
    created_at DOUBLE PRECISION NOT NULL, dispatched_at DOUBLE PRECISION, last_execution_id BIGINT, last_attempt_id BIGINT,
    version INTEGER NOT NULL DEFAULT 0, control INTEGER NOT NULL DEFAULT 0,
    result_data TEXT, error_data TEXT
);
CREATE TABLE IF NOT EXISTS work_attempt (
    id BIGSERIAL PRIMARY KEY, request_id BIGINT NOT NULL REFERENCES work_request(id),
    executor TEXT NOT NULL, status TEXT NOT NULL, execution_id BIGINT,
    started_at DOUBLE PRECISION NOT NULL, finished_at DOUBLE PRECISION, stop_confirmed_at DOUBLE PRECISION,
    result_data TEXT, error_data TEXT
);
CREATE TABLE IF NOT EXISTS control_command (
    id BIGSERIAL PRIMARY KEY, kind TEXT NOT NULL, target_id BIGINT, status TEXT NOT NULL,
    created_at DOUBLE PRECISION NOT NULL, finished_at DOUBLE PRECISION, error_data TEXT
);

CREATE TABLE IF NOT EXISTS execution_info (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT REFERENCES task_info(id),
    request_id BIGINT NOT NULL REFERENCES work_request(id),
    status TEXT NOT NULL DEFAULT 'STARTING',
    wait_reason TEXT,
    waiting_since DOUBLE PRECISION,
    run_input TEXT NOT NULL DEFAULT '{}',
    runtime_data TEXT NOT NULL DEFAULT '{}',
    result_data TEXT,
    resume_data TEXT,
    skill_content TEXT,
    timer_started_at DOUBLE PRECISION,
    timer_stopped_at DOUBLE PRECISION,
    started_at DOUBLE PRECISION,
    finished_at DOUBLE PRECISION,
    pause_reason TEXT,
    stop_requested_at DOUBLE PRECISION,
    stop_confirmed_at DOUBLE PRECISION,
    error_message TEXT,
    timeout_seconds DOUBLE PRECISION NOT NULL DEFAULT 3600,
    resume_enabled INTEGER NOT NULL DEFAULT 0
);

CREATE TABLE IF NOT EXISTS resource_info (
    id BIGSERIAL PRIMARY KEY,
    shop_id TEXT NOT NULL UNIQUE,
    status TEXT NOT NULL DEFAULT 'CLOSED',
    window_ref TEXT,
    blocked INTEGER NOT NULL DEFAULT 0,
    last_checked_at DOUBLE PRECISION,
    error_message TEXT
);

CREATE TABLE IF NOT EXISTS resource_lease (
    id BIGSERIAL PRIMARY KEY,
    execution_id BIGINT NOT NULL REFERENCES execution_info(id),
    resource_id BIGINT REFERENCES resource_info(id),
    shop_id TEXT NOT NULL,
    status TEXT NOT NULL DEFAULT 'OPENING',
    requested_at DOUBLE PRECISION NOT NULL DEFAULT 0,
    acquired_at DOUBLE PRECISION,
    expires_at DOUBLE PRECISION,
    released_at DOUBLE PRECISION,
    error_message TEXT,
    window_ref TEXT
);

CREATE TABLE IF NOT EXISTS execution_log (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT,
    execution_id BIGINT,
    borrow_id BIGINT,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS resource_log (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT,
    execution_id BIGINT,
    borrow_id BIGINT,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS runtime_log (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT,
    execution_id BIGINT,
    borrow_id BIGINT,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS system_log (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT,
    execution_id BIGINT,
    borrow_id BIGINT,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS tool_call_log (
    id BIGSERIAL PRIMARY KEY,
    task_id BIGINT,
    execution_id BIGINT,
    borrow_id BIGINT,
    call_id TEXT,
    level TEXT NOT NULL DEFAULT 'INFO',
    action TEXT NOT NULL,
    content TEXT NOT NULL DEFAULT '',
    occurred_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS request_queue ON work_request(status, ready_at, created_at, id);

CREATE INDEX IF NOT EXISTS execution_task ON execution_info(task_id, status);

CREATE INDEX IF NOT EXISTS lease_queue ON resource_lease(status, requested_at, id);

CREATE UNIQUE INDEX IF NOT EXISTS lease_shop_owner ON resource_lease(shop_id) WHERE status IN ('OPENING','ACTIVE','CLOSING','UNKNOWN');

CREATE UNIQUE INDEX IF NOT EXISTS lease_execution_owner ON resource_lease(execution_id) WHERE status IN ('OPENING','ACTIVE','CLOSING','UNKNOWN');

CREATE INDEX IF NOT EXISTS execution_log_execution_time ON execution_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS resource_log_execution_time ON resource_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS runtime_log_execution_time ON runtime_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS system_log_execution_time ON system_log(execution_id, occurred_at, id);

CREATE INDEX IF NOT EXISTS tool_call_log_execution_time ON tool_call_log(execution_id, occurred_at, id);

CREATE TABLE IF NOT EXISTS feedback_case (
    id BIGSERIAL PRIMARY KEY,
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
    next_at DOUBLE PRECISION,
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    case_ref TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    checked_at DOUBLE PRECISION,
    UNIQUE(sid, marketplace_id, order_id)
);

CREATE INDEX IF NOT EXISTS feedback_case_status ON feedback_case(status, updated_at);

CREATE TABLE IF NOT EXISTS erp_video_requirement (
    id BIGSERIAL PRIMARY KEY,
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
    next_at DOUBLE PRECISION,
    reason TEXT NOT NULL DEFAULT '',
    video_url TEXT NOT NULL DEFAULT '',
    storage_key TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    reopen_count INTEGER NOT NULL DEFAULT 0,
    pulled_at DOUBLE PRECISION NOT NULL,
    delivered_at DOUBLE PRECISION,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS erp_video_requirement_status ON erp_video_requirement(status, updated_at);

CREATE TABLE IF NOT EXISTS claim_case (
    id BIGSERIAL PRIMARY KEY,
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
    erp_written_at DOUBLE PRECISION,
    shipment_db_id TEXT NOT NULL DEFAULT '',
    erp_followup_id TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_case_status ON claim_case(status, updated_at);
CREATE INDEX IF NOT EXISTS claim_case_step ON claim_case(step, updated_at);

CREATE TABLE IF NOT EXISTS claim_attachment (
    id BIGSERIAL PRIMARY KEY,
    claim_id BIGINT NOT NULL REFERENCES claim_case(id),
    name TEXT NOT NULL,
    proof_type TEXT NOT NULL DEFAULT '',
    media_type TEXT NOT NULL DEFAULT '',
    size INTEGER NOT NULL DEFAULT 0,
    sha256 TEXT NOT NULL DEFAULT '',
    path TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_attachment_claim ON claim_attachment(claim_id);

CREATE TABLE IF NOT EXISTS claim_event (
    id BIGSERIAL PRIMARY KEY,
    claim_id BIGINT NOT NULL REFERENCES claim_case(id),
    kind TEXT NOT NULL,
    payload TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_event_claim ON claim_event(claim_id, created_at);

-- 每条索赔的处理批次：一次处理写一行，状态取执行状态，日志跟着 execution_id 走。
CREATE TABLE IF NOT EXISTS claim_case_run (
    id BIGSERIAL PRIMARY KEY,
    claim_id BIGINT NOT NULL REFERENCES claim_case(id),
    execution_id BIGINT,
    step TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS claim_case_run_claim ON claim_case_run(claim_id, at);

CREATE TABLE IF NOT EXISTS fba_cost_candidate (
    id BIGSERIAL PRIMARY KEY,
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
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS fba_cost_candidate_state ON fba_cost_candidate(state);

CREATE TABLE IF NOT EXISTS fba_cost_observation (
    id BIGSERIAL PRIMARY KEY,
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
    created_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS fba_cost_observation_key ON fba_cost_observation(business_key);

CREATE TABLE IF NOT EXISTS fba_cost_batch (
    id BIGSERIAL PRIMARY KEY,
    batch_id TEXT NOT NULL UNIQUE,
    merchant TEXT NOT NULL,
    marketplace TEXT NOT NULL,
    currency TEXT NOT NULL,
    workbook_sha256 TEXT NOT NULL DEFAULT '',
    original_sha256 TEXT NOT NULL DEFAULT '',
    workbook_path TEXT NOT NULL DEFAULT '',
    status TEXT NOT NULL DEFAULT 'RESERVED',
    reason TEXT NOT NULL DEFAULT '',
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE TABLE IF NOT EXISTS fba_cost_attempt (
    id BIGSERIAL PRIMARY KEY,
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
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    UNIQUE(merchant, marketplace, fnsku)
);

CREATE INDEX IF NOT EXISTS fba_cost_attempt_batch ON fba_cost_attempt(batch_id);

CREATE TABLE IF NOT EXISTS store_binding (
    sid TEXT PRIMARY KEY,
    brand TEXT NOT NULL DEFAULT '',
    browser_id TEXT NOT NULL,
    account_name TEXT NOT NULL DEFAULT '',
    updated_at DOUBLE PRECISION NOT NULL
);

CREATE INDEX IF NOT EXISTS store_binding_browser ON store_binding(browser_id);

CREATE TABLE IF NOT EXISTS sid_link (
    id BIGSERIAL PRIMARY KEY,
    positive_sid TEXT NOT NULL,
    negative_sid TEXT NOT NULL,
    store_name TEXT NOT NULL DEFAULT '',
    country TEXT NOT NULL DEFAULT '',
    updated_at DOUBLE PRECISION NOT NULL,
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
    updated_at DOUBLE PRECISION NOT NULL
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
    id BIGSERIAL PRIMARY KEY,
    task_id TEXT NOT NULL,
    requirement_id TEXT NOT NULL DEFAULT '',
    asin TEXT NOT NULL DEFAULT '',
    site TEXT NOT NULL DEFAULT '',
    kind TEXT NOT NULL,
    scene_no INTEGER NOT NULL DEFAULT 0,
    mime_type TEXT NOT NULL DEFAULT '',
    sha256 TEXT NOT NULL,
    byte_count BIGINT NOT NULL,
    content BYTEA NOT NULL,
    created_at DOUBLE PRECISION NOT NULL,
    UNIQUE(task_id, kind, scene_no)
);

CREATE TABLE IF NOT EXISTS store_info (
    id BIGSERIAL PRIMARY KEY,
    shop_id TEXT NOT NULL UNIQUE,
    name TEXT NOT NULL DEFAULT '',
    platform TEXT NOT NULL DEFAULT '',
    account TEXT NOT NULL DEFAULT '',
    expired INTEGER NOT NULL DEFAULT 0,
    oauth TEXT NOT NULL DEFAULT '',
    seen_at DOUBLE PRECISION NOT NULL
);

-- 明细任务：一条业务明细一行。队列与状态只由 workqueue/repository.py 写。
CREATE TABLE IF NOT EXISTS detail_task (
    id BIGSERIAL PRIMARY KEY,
    employee_key TEXT NOT NULL,
    business_key TEXT NOT NULL,
    label TEXT NOT NULL DEFAULT '',
    sid TEXT NOT NULL DEFAULT '',
    shop_id TEXT NOT NULL DEFAULT '',
    payload TEXT NOT NULL DEFAULT '{}',
    status TEXT NOT NULL DEFAULT 'QUEUED',
    queue_seq INTEGER NOT NULL,
    attempts INTEGER NOT NULL DEFAULT 0,
    last_result TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    requeue_count INTEGER NOT NULL DEFAULT 0,
    next_at DOUBLE PRECISION,
    created_at DOUBLE PRECISION NOT NULL,
    updated_at DOUBLE PRECISION NOT NULL,
    UNIQUE(employee_key, business_key)
);
CREATE INDEX IF NOT EXISTS detail_task_queue ON detail_task(status, next_at, queue_seq);
CREATE INDEX IF NOT EXISTS detail_task_employee ON detail_task(employee_key, status);

-- 批次：一次运行一行；中断只打标记，不是结果。
CREATE TABLE IF NOT EXISTS detail_run (
    id BIGSERIAL PRIMARY KEY,
    detail_task_id BIGINT NOT NULL REFERENCES detail_task(id),
    status TEXT NOT NULL DEFAULT 'RUNNING',
    started_at DOUBLE PRECISION NOT NULL,
    finished_at DOUBLE PRECISION,
    interrupted_at DOUBLE PRECISION,
    result TEXT NOT NULL DEFAULT '',
    reason TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    checkpoint TEXT NOT NULL DEFAULT '{}',
    execution_id BIGINT
);
CREATE INDEX IF NOT EXISTS detail_run_task ON detail_run(detail_task_id, id);
