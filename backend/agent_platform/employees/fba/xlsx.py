"""在 xlsx 包内只改目标单元格：其余条目按原字节写回，格式与关系不变。"""
import posixpath
import zipfile
from xml.dom import minidom
from xml.etree import ElementTree

MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
PACKAGE = "http://schemas.openxmlformats.org/package/2006/relationships"


def _cell_tools():
    try:
        from openpyxl.utils.cell import column_index_from_string, coordinate_from_string
    except ImportError as exc:
        raise RuntimeError("缺少 openpyxl：请先安装 backend/requirements.txt") from exc
    return column_index_from_string, coordinate_from_string


def _sheets(original):
    workbook = ElementTree.fromstring(original.read("xl/workbook.xml"))
    relationships = ElementTree.fromstring(original.read("xl/_rels/workbook.xml.rels"))
    targets = {r.attrib["Id"]: r.attrib["Target"]
               for r in relationships.findall(f"{{{PACKAGE}}}Relationship")
               if r.get("TargetMode") != "External"}
    sheets = {}
    for sheet in workbook.findall(f"{{{MAIN}}}sheets/{{{MAIN}}}sheet"):
        path = targets[sheet.attrib[f"{{{REL}}}id"]]
        path = posixpath.normpath(path.lstrip("/") if path.startswith("/") else "xl/" + path)
        if not path.startswith("xl/") or path not in original.namelist():
            raise ValueError("INVALID_WORKSHEET_RELATIONSHIP")
        sheets[sheet.attrib["name"]] = path
    return sheets


def write_numeric_cells(source, target, changes):
    """changes: [{sheet, cell, newValue}]，newValue 为两位小数字符串。"""
    column_index_from_string, coordinate_from_string = _cell_tools()
    with zipfile.ZipFile(source) as original:
        if len(original.namelist()) != len(set(original.namelist())):
            raise ValueError("DUPLICATE_XLSX_ENTRY")
        sheets = _sheets(original)
        grouped = {}
        for change in changes:
            if change["sheet"] not in sheets:
                raise ValueError("WORKSHEET_NOT_FOUND")
            grouped.setdefault(sheets[change["sheet"]], []).append(change)
        updated = {}
        for path, cells in grouped.items():
            document = minidom.parseString(original.read(path))
            try:
                rows = {row.getAttribute("r"): row
                        for row in document.getElementsByTagNameNS(MAIN, "row")}
                for change in cells:
                    column, number = coordinate_from_string(change["cell"])
                    row = rows.get(str(number))
                    if row is None:
                        raise ValueError("TARGET_ROW_NOT_FOUND")
                    existing = [c for c in row.childNodes
                                if c.nodeType == c.ELEMENT_NODE and c.localName == "c"]
                    matches = [c for c in existing if c.getAttribute("r") == change["cell"]]
                    if len(matches) > 1:
                        raise ValueError("DUPLICATE_TARGET_CELL")
                    if matches:
                        cell = matches[0]
                    else:
                        prefix = row.prefix + ":" if row.prefix else ""
                        cell = document.createElementNS(MAIN, prefix + "c")
                        cell.setAttribute("r", change["cell"])
                        following = next((c for c in existing
                                          if column_index_from_string(
                                              coordinate_from_string(c.getAttribute("r"))[0])
                                          > column_index_from_string(column)), None)
                        if following is None:
                            row.appendChild(cell)
                        else:
                            row.insertBefore(cell, following)
                    for child in list(cell.childNodes):
                        cell.removeChild(child)
                        child.unlink()
                    cell.setAttribute("t", "n")
                    prefix = cell.prefix + ":" if cell.prefix else ""
                    value = document.createElementNS(MAIN, prefix + "v")
                    value.appendChild(document.createTextNode(change["newValue"]))
                    cell.appendChild(value)
                updated[path] = document.toxml(encoding="UTF-8")
            finally:
                document.unlink()
        with zipfile.ZipFile(target, "w") as output:
            output.comment = original.comment
            for info in original.infolist():
                output.writestr(info, updated.get(info.filename, original.read(info.filename)))
