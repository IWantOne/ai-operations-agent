"""官方成本模板：只填「卖家新成本」列的空单元格，其余单元格一个都不改。

在原始 xlsx 包内只替换目标单元格，再用 openpyxl 逐格比对：非目标格的值、类型、
格式、批注和超链接必须与原件一致；目标格必须高于模板里的 Amazon 预估成本、
最新批准成本，否则不进入上传。
"""
import hashlib
import os
import tempfile
from decimal import Decimal, InvalidOperation
from pathlib import Path

from . import xlsx

ALIASES = {
    "ASIN": ("ASIN",),
    "FNSKU": ("FNSKU", "Fnsku"),
    "Amazon 預估成本": ("Amazon 預估成本", "亚马逊预估的成本"),
    "最新核准成本": ("最新核准成本", "最新批准的成本"),
    "最新核准成本來源": ("最新核准成本來源", "最新批准成本的来源"),
    "貨幣": ("貨幣", "货币"),
    "上次更新成本的日期": ("上次更新成本的日期",),
    "賣家新成本": ("賣家新成本", "卖家新成本"),
}
SHEET_MARKERS = ("FNSKU", "Fnsku", "賣家新成本", "卖家新成本")
CENT = Decimal("0.01")
JP_MARKETPLACES = frozenset({"A1VC38T7YXB528"})


def _fail(code):
    raise ValueError(code)


def sha256(path):
    digest = hashlib.sha256()
    with Path(path).open("rb") as source:
        for block in iter(lambda: source.read(1024 * 1024), b""):
            digest.update(block)
    return digest.hexdigest()


def _load(path):
    try:
        from openpyxl import load_workbook
    except ImportError as exc:  # 依赖缺失要说清楚，不能让任务停在 import 上
        raise RuntimeError("缺少 openpyxl：请先安装 backend/requirements.txt") from exc
    return load_workbook(path, data_only=False)


def _money(value, code="MONEY_INVALID"):
    try:
        amount = Decimal(str(value))
    except (InvalidOperation, TypeError, ValueError):
        _fail(code)
    if not amount.is_finite() or amount <= 0 or amount != amount.quantize(CENT):
        _fail(code)
    return amount


def _columns(labels):
    resolved = {}
    for slot, accepted in ALIASES.items():
        hits = [index for index, label in enumerate(labels) if label in accepted]
        if len(hits) != 1:
            _fail("MISSING_OR_NONUNIQUE_WORKBOOK_HEADER:" + slot)
        resolved[slot] = hits[0] + 1
    return resolved


def _header(workbook):
    matching = []
    for sheet in workbook:
        labels = [str(cell.value).strip() if cell.value is not None else "" for cell in sheet[1]]
        nonempty = [label for label in labels if label]
        if len(nonempty) != len(set(nonempty)):
            _fail("DUPLICATE_WORKBOOK_HEADER")
        if not any(label in SHEET_MARKERS for label in labels):
            continue
        matching.append((sheet, _columns(labels)))
    if len(matching) != 1:
        _fail("WORKBOOK_HEADER_SHEET_NOT_UNIQUE")
    return matching[0]


def _rows(sheet, columns):
    rows = {}
    for row in range(2, sheet.max_row + 1):
        value = sheet.cell(row, columns["FNSKU"]).value
        if value is None or not str(value).strip():
            continue
        key = str(value).strip()
        if key in rows:
            _fail("DUPLICATE_WORKBOOK_FNSKU:" + key)
        rows[key] = row
    return rows


def _text(cell):
    return "" if cell.value is None else str(cell.value).strip()


def _cell_metadata(cell):
    link = cell.hyperlink.target if cell.hyperlink else None
    comment = (cell.comment.text, cell.comment.author) if cell.comment else None
    style = tuple(cell._style) if cell._style is not None else ()
    return (style, cell.number_format, link, comment)


def _sheet_metadata(sheet):
    row_dims = tuple((key, value.height, value.hidden)
                     for key, value in sheet.row_dimensions.items())
    col_dims = tuple((key, value.width, value.hidden)
                     for key, value in sheet.column_dimensions.items())
    return (sheet.max_row, sheet.max_column, sheet.sheet_state, sheet.freeze_panes,
            sheet.auto_filter.ref, tuple(str(item) for item in sheet.merged_cells.ranges),
            row_dims, col_dims, len(sheet.tables), len(sheet.data_validations.dataValidation),
            len(sheet.conditional_formatting), len(sheet._charts), len(sheet._images))


def prepare(original, prepared, changes, marketplace=""):
    """按候选写「卖家新成本」并另存副本；返回写入明细、模板下限与哈希。"""
    if not changes:
        _fail("NO_CHANGES")
    source = Path(original)
    prepared = Path(prepared)
    book = _load(source)
    floors = []
    planned = []
    try:
        sheet, columns = _header(book)
        rows = _rows(sheet, columns)
        for change in changes:
            fnsku = str(change.get("fnsku") or "").strip()
            target = _money(str(change.get("target") or "").strip(), "INVALID_CHANGE")
            if not fnsku:
                _fail("INVALID_CHANGE:空 FNSKU")
            if str(marketplace) in JP_MARKETPLACES and target != target.to_integral_value():
                _fail("CURRENCY_PRECISION_CHOICE_REQUIRED:" + fnsku)
            if fnsku not in rows:
                _fail("CANDIDATE_FNSKU_NOT_IN_ORIGINAL:" + fnsku)
            row = rows[fnsku]
            if _text(sheet.cell(row, columns["ASIN"])) != str(change.get("asin") or "").strip():
                _fail("ASIN_MISMATCH:" + fnsku)
            if _text(sheet.cell(row, columns["貨幣"])) != str(change.get("currency") or "").strip():
                _fail("CURRENCY_MISMATCH:" + fnsku)
            if _text(sheet.cell(row, columns["最新核准成本來源"])) != "AMAZON":
                _fail("ORIGINAL_COST_SOURCE_NOT_AMAZON:" + fnsku)
            if sheet.cell(row, columns["賣家新成本"]).value not in (None, ""):
                _fail("SELLER_NEW_COST_ALREADY_SET:" + fnsku)
            for slot, kind in (("Amazon 預估成本", "TEMPLATE_AMAZON"),
                               ("最新核准成本", "TEMPLATE_APPROVED")):
                value = sheet.cell(row, columns[slot]).value
                if value in (None, "", "-"):
                    continue
                floor = _money(value, "TEMPLATE_AMOUNT_INVALID:" + fnsku)
                if target <= floor:
                    _fail("TARGET_MUST_INCREASE_TEMPLATE_COST:" + fnsku)
                floors.append({"kind": kind, "amount": str(floor), "fnsku": fnsku})
            cell = sheet.cell(row, columns["賣家新成本"])
            planned.append({"fnsku": fnsku, "sheet": sheet.title, "cell": cell.coordinate,
                            "row": row, "column": columns["賣家新成本"],
                            "newValue": format(target, ".2f"), "asin": change.get("asin"),
                            "currency": change.get("currency"), "target": str(target)})
    finally:
        book.close()

    prepared.parent.mkdir(parents=True, exist_ok=True)
    handle, temp_name = tempfile.mkstemp(dir=prepared.parent, suffix=".xlsx")
    os.close(handle)
    temp = Path(temp_name)
    try:
        xlsx.write_numeric_cells(source, temp, planned)
        verify(source, temp, planned)
        os.replace(temp, prepared)
    finally:
        temp.unlink(missing_ok=True)
    return {"changes": planned, "floors": floors,
            "preparedSha256": sha256(prepared), "originalSha256": sha256(source)}


def verify(original, prepared, written):
    """逐格比对：除目标单元格外，其余值、类型和格式必须完全一致。"""
    before, after = _load(original), _load(prepared)
    try:
        if before.sheetnames != after.sheetnames:
            _fail("WORKBOOK_SHEETS_CHANGED")
        targets = {(item["sheet"], item["cell"]): Decimal(item["newValue"]) for item in written}
        seen = set()
        for name in before.sheetnames:
            left, right = before[name], after[name]
            if _sheet_metadata(left) != _sheet_metadata(right):
                _fail("WORKSHEET_FORMAT_CHANGED:" + name)
            for row in range(1, left.max_row + 1):
                for column in range(1, left.max_column + 1):
                    old_cell = left.cell(row, column)
                    new_cell = right.cell(row, column)
                    key = (name, old_cell.coordinate)
                    if key in targets:
                        if old_cell.value not in (None, ""):
                            _fail("TARGET_ORIGINAL_NOT_BLANK")
                        if new_cell.value is None or Decimal(str(new_cell.value)) != targets[key]:
                            _fail("TARGET_CELL_NOT_WRITTEN")
                        seen.add(key)
                        continue
                    if _cell_metadata(old_cell) != _cell_metadata(new_cell):
                        _fail(f"CELL_FORMAT_CHANGED:{name}:{row}:{column}")
                    if (old_cell.value, old_cell.data_type) != (new_cell.value, new_cell.data_type):
                        _fail(f"UNEXPECTED_CELL_CHANGED:{name}:{row}:{column}")
        if seen != set(targets):
            _fail("TARGET_CELL_MISSING_AFTER_SAVE")
    finally:
        before.close()
        after.close()


def readback(path):
    """按 FNSKU 读出模板里的现有值，供提交前复核。"""
    book = _load(path)
    try:
        sheet, columns = _header(book)
        rows = _rows(sheet, columns)
        return {fnsku: {
            "asin": _text(sheet.cell(row, columns["ASIN"])),
            "currency": _text(sheet.cell(row, columns["貨幣"])),
            "estimate": _text(sheet.cell(row, columns["Amazon 預估成本"])),
            "approved": _text(sheet.cell(row, columns["最新核准成本"])),
            "source": _text(sheet.cell(row, columns["最新核准成本來源"])),
            "new_cost": _text(sheet.cell(row, columns["賣家新成本"])),
        } for fnsku, row in rows.items()}
    finally:
        book.close()
