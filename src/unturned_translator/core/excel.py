"""Zero-dependency OOXML (.xlsx) Transfer Package codec adapter for Unturned localization."""

from __future__ import annotations

import re
import xml.etree.ElementTree as ET
import zipfile
from dataclasses import dataclass
from pathlib import Path
from xml.sax.saxutils import escape

from . import atomic_write_with_temp_path
from .comparison import FileDifference
from .transfer import (
    ExcelImportPlan,
    FileImportPlan,
    TransferUpdate,
    apply_transfer_plan,
    build_transfer_plan,
    extract_transfer_groups,
)
from .workshop import WorkshopEntry


EXCEL_COLUMNS: tuple[tuple[str, str, bool], ...] = (
    ("relative_path", "相对路径", True),
    ("key", "键名", True),
    ("folder", "所属目录", False),
    ("item_id", "物品ID", False),
    ("english", "英文原文", False),
    ("chinese", "中文译文", False),
    ("entry_status", "条目状态", False),
    ("old_english", "旧版英文", False),
    ("old_chinese", "旧版中文", False),
)

_HEADER_TO_FIELD = {
    "相对路径": "relative_path",
    "relative_path": "relative_path",
    "path": "relative_path",
    "键名": "key",
    "键": "key",
    "key": "key",
    "英文原文": "english",
    "english": "english",
    "中文译文": "chinese",
    "当前中文译文": "chinese",
    "中文": "chinese",
    "chinese": "chinese",
    "translation": "chinese",
}

_CELL_REF = re.compile(r"^([A-Za-z]+)([0-9]+)$")
_XML_ILLEGAL = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f]")


def _clean_xml_text(value: str) -> str:
    return _XML_ILLEGAL.sub("", value)


def _col_letter(index: int) -> str:
    """Convert 0-based column index to Excel letter (0 -> A, 25 -> Z, 26 -> AA)."""
    letters: list[str] = []
    n = index + 1
    while n > 0:
        n, rem = divmod(n - 1, 26)
        letters.append(chr(ord("A") + rem))
    return "".join(reversed(letters))


def _col_index(letters: str) -> int:
    result = 0
    for ch in letters.upper():
        result = result * 26 + (ord(ch) - ord("A") + 1)
    return result - 1


def write_xlsx(path: Path, headers: list[str], rows: list[list[str]], *, sheet_name: str = "汉化导出") -> None:
    """Write a clean, styled OOXML .xlsx workbook with frozen header and auto-filter."""
    path = Path(path)
    if path.suffix.lower() != ".xlsx":
        path = path.with_suffix(".xlsx")

    col_count = max(1, len(headers))
    widths = [max(10, min(60, len(h) * 2 + 4)) for h in headers]
    for row in rows[:500]:
        for idx, val in enumerate(row[:col_count]):
            visual = sum(2 if ord(c) > 127 else 1 for c in val[:80])
            widths[idx] = max(widths[idx], min(60, visual + 3))

    cols_xml = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(widths)
    )

    def _row_xml(row_num: int, values: list[str], style: int) -> str:
        cells = []
        for idx, raw in enumerate(values):
            ref = f"{_col_letter(idx)}{row_num}"
            text = escape(_clean_xml_text(str(raw)))
            cells.append(
                f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{text}</t></is></c>'
            )
        return f'<row r="{row_num}">{"".join(cells)}</row>'

    sheet_rows = [_row_xml(1, headers, style=1)]
    for idx, row in enumerate(rows, start=2):
        sheet_rows.append(_row_xml(idx, row, style=2))

    last_col = _col_letter(col_count - 1)
    last_row = max(1, len(rows) + 1)
    safe_sheet_name = escape(sheet_name[:31])

    sheet_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<sheetViews><sheetView workbookViewId="0">'
        '<pane ySplit="1" topLeftCell="A2" activePane="bottomLeft" state="frozen"/>'
        '</sheetView></sheetViews>'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(sheet_rows)}</sheetData>'
        f'<autoFilter ref="A1:{last_col}{last_row}"/>'
        '</worksheet>'
    )

    styles_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<styleSheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Microsoft YaHei"/></font>'
        '<font><b/><sz val="11"/><color rgb="FF1E293B"/><name val="Microsoft YaHei"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE2E8F0"/><bgColor indexed="64"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border>'
        '<left style="thin"><color rgb="FFCBD5E1"/></left>'
        '<right style="thin"><color rgb="FFCBD5E1"/></right>'
        '<top style="thin"><color rgb="FFCBD5E1"/></top>'
        '<bottom style="thin"><color rgb="FFCBD5E1"/></bottom>'
        '<diagonal/>'
        '</border>'
        '</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="center" wrapText="1"/>'
        '</xf>'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="1" xfId="0" applyBorder="1" applyAlignment="1">'
        '<alignment vertical="top" wrapText="1"/>'
        '</xf>'
        '</cellXfs>'
        '</styleSheet>'
    )

    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
        'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
        f'<sheets><sheet name="{safe_sheet_name}" sheetId="1" r:id="rId1"/></sheets>'
        '</workbook>'
    )

    workbook_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet1.xml"/>'
        '<Relationship Id="rId2" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" Target="styles.xml"/>'
        '</Relationships>'
    )

    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
        '</Relationships>'
    )

    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/worksheets/sheet1.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        '<Override PartName="/xl/styles.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        '</Types>'
    )

    def _write_zip(tmp_path: Path) -> None:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED) as zf:
            zf.writestr("[Content_Types].xml", content_types)
            zf.writestr("_rels/.rels", root_rels)
            zf.writestr("xl/workbook.xml", workbook_xml)
            zf.writestr("xl/_rels/workbook.xml.rels", workbook_rels)
            zf.writestr("xl/styles.xml", styles_xml)
            zf.writestr("xl/worksheets/sheet1.xml", sheet_xml)

    atomic_write_with_temp_path(path, _write_zip, backup=False, overwrite=True)


def _strip_ns(tag: str) -> str:
    return tag.rsplit("}", 1)[-1]


def _extract_text_nodes(element: ET.Element) -> str:
    return "".join(node.text or "" for node in element.iter() if _strip_ns(node.tag) == "t")


def read_xlsx(path: Path) -> tuple[list[str], list[list[str]]]:
    """Read the first worksheet of an OOXML .xlsx file (supports sharedStrings, inlineStr, sparse cells)."""
    path = Path(path)
    if not path.is_file():
        raise ValueError(f"Excel 文件不存在：{path}")
    try:
        with zipfile.ZipFile(path, "r") as zf:
            names = set(zf.namelist())
            shared_strings: list[str] = []
            if "xl/sharedStrings.xml" in names:
                sst_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
                for child in sst_root:
                    if _strip_ns(child.tag) == "si":
                        shared_strings.append(_extract_text_nodes(child))

            sheet_target = "xl/worksheets/sheet1.xml"
            if "xl/workbook.xml" in names and "xl/_rels/workbook.xml.rels" in names:
                wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
                rels_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
                rel_map = {
                    rel.attrib.get("Id", ""): rel.attrib.get("Target", "")
                    for rel in rels_root
                    if _strip_ns(rel.tag) == "Relationship"
                }
                for elem in wb_root.iter():
                    if _strip_ns(elem.tag) == "sheet":
                        rid = next((v for k, v in elem.attrib.items() if k.endswith("}id") or k == "r:id"), "")
                        target = rel_map.get(rid, "").lstrip("/")
                        if target:
                            sheet_target = target if target.startswith("xl/") else f"xl/{target}"
                        break

            if sheet_target not in names:
                candidates = sorted(n for n in names if n.startswith("xl/worksheets/") and n.endswith(".xml"))
                if not candidates:
                    raise ValueError("Excel 文件中未找到工作表。")
                sheet_target = candidates[0]

            sheet_root = ET.fromstring(zf.read(sheet_target))
    except (zipfile.BadZipFile, ET.ParseError, KeyError) as exc:
        raise ValueError(f"无法解析 Excel 文件（请确认是有效的 .xlsx 文件）：{exc}") from exc

    parsed_rows: list[list[str]] = []
    max_cols = 0
    for row_elem in sheet_root.iter():
        if _strip_ns(row_elem.tag) != "row":
            continue
        cells_by_col: dict[int, str] = {}
        fallback_col = 0
        for cell in row_elem:
            if _strip_ns(cell.tag) != "c":
                continue
            ref = cell.attrib.get("r", "")
            match = _CELL_REF.fullmatch(ref)
            col_idx = _col_index(match.group(1)) if match else fallback_col
            fallback_col = col_idx + 1
            cell_type = cell.attrib.get("t", "")
            value = ""
            if cell_type == "inlineStr":
                for sub in cell:
                    if _strip_ns(sub.tag) == "is":
                        value = _extract_text_nodes(sub)
                        break
            elif cell_type == "s":
                v_node = next((sub for sub in cell if _strip_ns(sub.tag) == "v"), None)
                if v_node is not None and v_node.text is not None:
                    try:
                        value = shared_strings[int(v_node.text.strip())]
                    except (ValueError, IndexError):
                        value = ""
            elif cell_type == "b":
                v_node = next((sub for sub in cell if _strip_ns(sub.tag) == "v"), None)
                value = "TRUE" if (v_node is not None and v_node.text == "1") else "FALSE"
            else:
                v_node = next((sub for sub in cell if _strip_ns(sub.tag) == "v"), None)
                value = v_node.text if (v_node is not None and v_node.text is not None) else ""
            cells_by_col[col_idx] = value
        if not cells_by_col:
            continue
        row_width = max(cells_by_col) + 1
        max_cols = max(max_cols, row_width)
        row_values = [cells_by_col.get(i, "") for i in range(row_width)]
        if any(cell.strip() for cell in row_values):
            parsed_rows.append(row_values)

    if not parsed_rows:
        raise ValueError("Excel 工作表为空。")
    headers = [parsed_rows[0][i] if i < len(parsed_rows[0]) else "" for i in range(max_cols)]
    data_rows = [[row[i] if i < len(row) else "" for i in range(max_cols)] for row in parsed_rows[1:]]
    return headers, data_rows


@dataclass(frozen=True, slots=True)
class ExcelExportSummary:
    output_path: Path
    file_count: int
    row_count: int
    skipped_files: tuple[str, ...]


def export_entries_to_xlsx(
    entries: list[WorkshopEntry],
    output_path: Path,
    *,
    columns: list[str],
    row_filter: str = "all",
    review_differences: dict[Path, FileDifference] | None = None,
) -> ExcelExportSummary:
    """Export selected WorkshopEntry items into one .xlsx workbook via Localization Transfer."""
    label_map = {code: label for code, label, _required in EXCEL_COLUMNS}
    chosen = [code for code in columns if code in label_map]
    if not chosen:
        raise ValueError("请至少选择一个要导出的列。")
    headers = [label_map[code] for code in chosen]

    groups, skipped = extract_transfer_groups(
        entries,
        row_filter=row_filter,
        review_differences=review_differences,
        include_item_id="item_id" in chosen,
    )

    rows: list[list[str]] = []
    for group in groups:
        for row in group.rows:
            record = {
                "relative_path": row.relative_path,
                "key": row.key,
                "folder": row.folder,
                "item_id": row.item_id,
                "english": row.english,
                "chinese": row.chinese,
                "entry_status": row.entry_status,
                "old_english": row.old_english,
                "old_chinese": row.old_chinese,
            }
            rows.append([record[code] for code in chosen])

    if not rows:
        raise ValueError("当前筛选条件下没有可导出的条目。")

    write_xlsx(output_path, headers, rows)
    return ExcelExportSummary(Path(output_path), len(groups), len(rows), tuple(skipped))


def plan_xlsx_import(
    root: Path,
    xlsx_path: Path,
    *,
    overwrite_existing_values: bool = True,
) -> ExcelImportPlan:
    """Parse an Excel workbook into TransferUpdates and delegate planning to core.transfer."""
    headers, rows = read_xlsx(xlsx_path)
    col_map: dict[str, int] = {}
    for idx, header in enumerate(headers):
        normalized = header.strip().casefold()
        mapped = _HEADER_TO_FIELD.get(header.strip()) or _HEADER_TO_FIELD.get(normalized)
        if mapped and mapped not in col_map:
            col_map[mapped] = idx

    for req_code, req_label in (("relative_path", "相对路径"), ("key", "键名"), ("chinese", "中文译文")):
        if req_code not in col_map:
            raise ValueError(f"Excel 缺少必需列“{req_label}”，无法导回。")

    updates = [
        TransferUpdate(
            location_label=f"第 {row_no} 行",
            relative_path_raw=row[col_map["relative_path"]],
            key_raw=row[col_map["key"]],
            zh_raw=row[col_map["chinese"]],
        )
        for row_no, row in enumerate(rows, start=2)
    ]
    return build_transfer_plan(
        root,
        Path(xlsx_path),
        updates,
        overwrite_existing_values=overwrite_existing_values,
    )


apply_xlsx_import = apply_transfer_plan

__all__ = [
    "EXCEL_COLUMNS",
    "ExcelExportSummary",
    "ExcelImportPlan",
    "FileImportPlan",
    "apply_xlsx_import",
    "export_entries_to_xlsx",
    "plan_xlsx_import",
    "read_xlsx",
    "write_xlsx",
]
