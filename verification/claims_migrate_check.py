"""校验旧索赔台账升级：七态 + 处理阶段，保留业务数据。"""
import sqlite3
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from agent_platform.database import Store  # noqa: E402

OLD = """
CREATE TABLE claim_case (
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
    state TEXT NOT NULL DEFAULT 'INBOX',
    reason TEXT NOT NULL DEFAULT '',
    case_id TEXT NOT NULL DEFAULT '',
    inquiry_status TEXT NOT NULL DEFAULT '',
    operator_name TEXT NOT NULL DEFAULT '',
    writeback_state TEXT NOT NULL DEFAULT '',
    writeback_reason TEXT NOT NULL DEFAULT '',
    shipment_db_id TEXT NOT NULL DEFAULT '',
    erp_followup_id TEXT NOT NULL DEFAULT '',
    erp_status TEXT NOT NULL DEFAULT '',
    evidence TEXT NOT NULL DEFAULT '',
    created_at REAL NOT NULL,
    updated_at REAL NOT NULL
);
CREATE TABLE claim_case_run (
    id INTEGER PRIMARY KEY AUTOINCREMENT,
    claim_id INTEGER NOT NULL,
    execution_id INTEGER,
    status TEXT NOT NULL,
    reason TEXT NOT NULL DEFAULT '',
    at REAL NOT NULL
);
CREATE INDEX claim_case_run_claim ON claim_case_run(claim_id, at);
"""

ROWS = [
    # 已开案并已写回，但跟进状态未回传成功。
    ("1", "ACKNOWLEDGED", "111111", "", "", ""),
    # 拒赔已收口。
    ("2", "ACKNOWLEDGED", "", "NO_ACTION_REQUIRED", "", "亚马逊标记该货件不符合调查资格"),
    # 拒赔但跟进回传失败：应判为无需处理，不能当成已开案。
    ("5", "ACKNOWLEDGED", "", "", "", "亚马逊没有返回差异"),
    # 受阻待处理。
    ("3", "BLOCKED", "", "", "", "店铺没有完成登录"),
    # 新来源。
    ("4", "INBOX", "", "", "", ""),
]

path = ROOT / ".tmp" / "claims-migrate.sqlite3"
path.unlink(missing_ok=True)
connection = sqlite3.connect(path)
connection.executescript(OLD)
for source, state, case_id, erp_status, writeback, reason in ROWS:
    connection.execute(
        "INSERT INTO claim_case (source_claim_id,shipment_id,state,case_id,erp_status,"
        "writeback_state,reason,created_at,updated_at) VALUES (?,?,?,?,?,?,?,?,?)",
        (source, "FBA15M55WHHZ", state, case_id, erp_status, writeback, reason, 10.0, 100.0))
connection.execute(
    "INSERT INTO claim_case_run (claim_id,execution_id,status,reason,at) VALUES (1,7,'BLOCKED','x',1.0)")
connection.execute(
    "INSERT INTO claim_case_run (claim_id,execution_id,status,reason,at) VALUES (1,8,'ACKNOWLEDGED','',2.0)")
connection.commit()
connection.close()

store = Store(path)
rows = {row["source_claim_id"]: row for row in store.all(
    "SELECT source_claim_id,status,step,erp_written_at FROM claim_case")}
assert rows["1"] == {"source_claim_id": "1", "status": "SUBMITTED_PENDING",
                     "step": "SUBMITTED", "erp_written_at": 100.0}, rows["1"]
assert rows["2"] == {"source_claim_id": "2", "status": "NO_ACTION_REQUIRED",
                     "step": "CLOSED", "erp_written_at": None}, rows["2"]
assert rows["5"] == {"source_claim_id": "5", "status": "NO_ACTION_REQUIRED",
                     "step": "CLOSED", "erp_written_at": None}, rows["5"]
assert rows["3"] == {"source_claim_id": "3", "status": "NOT_SUBMITTED",
                     "step": "BLOCKED", "erp_written_at": None}, rows["3"]
assert rows["4"] == {"source_claim_id": "4", "status": "NOT_SUBMITTED",
                     "step": "INBOX", "erp_written_at": None}, rows["4"]
runs = store.all("SELECT claim_id,step FROM claim_case_run ORDER BY id")
assert [run["step"] for run in runs] == ["BLOCKED", "SUBMITTED"], runs
# 新批次不再需要旧 status 列：重建后可以只写 step。
store.insert("claim_case_run", {"claim_id": 1, "execution_id": None, "step": "INBOX",
                                "reason": "", "at": 3.0})
assert store.one("SELECT COUNT(*) AS n FROM claim_case_run")["n"] == 3
store.close()
path.unlink(missing_ok=True)
print("旧索赔台账升级校验通过：七态、处理阶段、批次与数据保留")
