import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "backend"))

from openpyxl import Workbook, load_workbook
from agent_platform.employees.fba import workbook

folder = ROOT / ".tmp-probe" / "fba-workbook"
folder.mkdir(parents=True, exist_ok=True)
original = folder / "original.xlsx"
prepared = folder / "prepared.xlsx"

book = Workbook()
sheet = book.active
sheet.title = "Part_1"
sheet.append(["FNSKU", "ASIN", "貨幣", "最新核准成本來源", "Amazon 預估成本", "最新核准成本", "賣家新成本", "上次更新成本的日期"])
sheet.append(["F1", "B0TEST0001", "USD", "AMAZON", "10.00", "9.00", None, "2026-10-01"])
sheet.append(["F2", "B0TEST0002", "USD", "AMAZON", "20.00", "18.00", None, "2026-10-01"])
book.save(original)
book.close()

result = workbook.prepare(original, prepared,
                          [{"fnsku": "F1", "asin": "B0TEST0001", "currency": "USD", "target": "13.00"}])
assert result["changes"][0]["newValue"] == "13.00", result

after = load_workbook(prepared)
cell = after["Part_1"]["G2"].value
assert abs(cell - 13.0) < 1e-9, cell
assert after["Part_1"]["G3"].value is None
assert after["Part_1"]["B2"].value == "B0TEST0001"
after.close()

rows = workbook.readback(prepared)
assert rows["F1"]["new_cost"] in ("13", "13.0"), rows["F1"]
assert rows["F2"]["new_cost"] == "", rows["F2"]

for bad in ([{"fnsku": "F1", "asin": "WRONG", "currency": "USD", "target": "13.00"}],
            [{"fnsku": "F1", "asin": "B0TEST0001", "currency": "EUR", "target": "13.00"}],
            [{"fnsku": "F9", "asin": "B0TEST0009", "currency": "USD", "target": "13.00"}]):
    try:
        workbook.prepare(original, folder / "bad.xlsx", bad)
    except ValueError:
        continue
    raise AssertionError(f"应拒绝：{bad}")

print("模板写入与逐格比对通过")
