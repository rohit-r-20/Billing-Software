"""
Security-hardened file readers and source software adapters for the
Anti-Matrix Billing V2 Data Import & Migration Centre.

Supported verified formats (zero external parser libraries required in .venv):
- CSV (.csv): UTF-8-BOM / CP1252 / Latin-1 with delimiter sniffing.
- Excel OOXML (.xlsx): Pure stdlib zipfile + hardened XML parser across sheets.
- XML (.xml): Hardened ElementTree pre-scanned to reject DTD/ENTITY (XXE).
- Tally / TallyPrime & BUSY adapters: Inspect verified XML/tabular exports and
  explicitly reject proprietary binary databases or unverified export schemas
  without inventing undocumented fields.
"""

from __future__ import annotations

import csv
import io
import re
import zipfile
import xml.etree.ElementTree as ET
from datetime import datetime, timedelta
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


MAX_IMPORT_FILE_BYTES = 25 * 1024 * 1024       # 25 MB compressed/raw upload limit
MAX_UNCOMPRESSED_XLSX_BYTES = 50 * 1024 * 1024 # 50 MB ZIP-bomb cap
MAX_PARSED_ROWS_PER_FILE = 50000
MAX_XML_DEPTH = 64

ALLOWED_EXTENSIONS = frozenset({".csv", ".xlsx", ".xml"})
BLOCKED_LEGACY_OR_BINARY_EXTENSIONS = frozenset({
    ".xls", ".xlsm", ".xlsb", ".bds", ".mdb", ".accdb", ".900", ".tsf", ".exe", ".dll", ".db", ".sqlite",
})

SUPPORTED_SOURCE_SOFTWARE = frozenset({
    "BUSY",
    "TALLY",
    "TALLYPRIME",
    "EXCEL",
    "CSV",
    "XML",
})

_DTD_OR_ENTITY_RE = re.compile(rb"<!(?:DOCTYPE|ENTITY)\b", re.IGNORECASE)
_CELL_REF_RE = re.compile(r"^([A-Z]+)(\d+)$")


class ImportParserError(ValueError):
    """Raised when an uploaded file fails security, format, or schema validation."""

    def __init__(self, message: str, code: str = "IMPORT_PARSE_ERROR"):
        super().__init__(message)
        self.code = code


def validate_import_file_bytes(filename: str, raw_bytes: bytes) -> Tuple[str, str]:
    """Validate uploaded filename extension and byte bounds cleanly."""
    clean_name = Path(str(filename or "").strip()).name
    if not clean_name or "\x00" in clean_name:
        raise ImportParserError("Invalid upload filename.", code="INVALID_FILENAME")

    ext = Path(clean_name).suffix.lower()
    if ext in BLOCKED_LEGACY_OR_BINARY_EXTENSIONS:
        if ext == ".xls":
            raise ImportParserError(
                f"Legacy binary Excel '{clean_name}' (.xls) is unsupported because xlrd is not bundled. "
                "Export or save the workbook as Excel (.xlsx) or CSV (.csv).",
                code="UNSUPPORTED_LEGACY_XLS",
            )
        if ext in (".bds", ".mdb", ".accdb", ".900", ".tsf"):
            raise ImportParserError(
                f"Proprietary binary database file '{clean_name}' ({ext}) is not supported. "
                "Export anonymised XML, Excel (.xlsx), or CSV (.csv) from the source software.",
                code="UNSUPPORTED_PROPRIETARY_BINARY",
            )
        raise ImportParserError(f"Blocked file extension '{ext}'.", code="BLOCKED_EXTENSION")

    if ext not in ALLOWED_EXTENSIONS:
        raise ImportParserError(
            f"Unsupported file type '{ext}'. Allowed formats: {', '.join(sorted(ALLOWED_EXTENSIONS))}.",
            code="UNSUPPORTED_EXTENSION",
        )

    if not raw_bytes:
        raise ImportParserError(f"Uploaded file '{clean_name}' is empty.", code="EMPTY_FILE")
    if len(raw_bytes) > MAX_IMPORT_FILE_BYTES:
        raise ImportParserError(
            f"Uploaded file '{clean_name}' ({len(raw_bytes)} bytes) exceeds the {MAX_IMPORT_FILE_BYTES // (1024 * 1024)} MB limit.",
            code="FILE_TOO_LARGE",
        )
    return clean_name, ext


def sanitize_csv_export_cell(val: Any) -> str:
    """Prevent CSV formula injection when exporting error/reconciliation reports."""
    s = "" if val is None else str(val)
    if s and s[0] in ("=", "+", "-", "@", "\t", "\r"):
        return "'" + s
    return s


def _safe_parse_xml_bytes(raw_bytes: bytes, context_name: str = "XML") -> ET.Element:
    """Parse XML bytes while blocking DTD/ENTITY XXE vectors and excessive depth."""
    if _DTD_OR_ENTITY_RE.search(raw_bytes[:65536]) or b"<!ENTITY" in raw_bytes:
        raise ImportParserError(
            f"{context_name} rejected: DTD / ENTITY declarations are prohibited for XXE safety.",
            code="XML_XXE_BLOCKED",
        )
    try:
        root = ET.fromstring(raw_bytes)
    except ET.ParseError as exc:
        raise ImportParserError(f"Malformed {context_name}: {exc}", code="MALFORMED_XML") from exc

    # Bounded depth check
    stack: List[Tuple[ET.Element, int]] = [(root, 1)]
    while stack:
        node, depth = stack.pop()
        if depth > MAX_XML_DEPTH:
            raise ImportParserError(
                f"{context_name} exceeds maximum safe nesting depth ({MAX_XML_DEPTH}).",
                code="XML_DEPTH_EXCEEDED",
            )
        for child in node:
            stack.append((child, depth + 1))
    return root


def _decode_text_bytes(raw_bytes: bytes) -> Tuple[str, str]:
    """Decode CSV/text bytes safely, tracking which encoding succeeded."""
    for enc in ("utf-8-sig", "utf-8", "cp1252", "latin-1"):
        try:
            return raw_bytes.decode(enc), enc
        except UnicodeDecodeError:
            continue
    raise ImportParserError("Unable to decode text file encoding.", code="ENCODING_ERROR")


def _normalize_headers(raw_headers: List[Any]) -> List[str]:
    """Produce deterministic, unique, non-empty column headers without positional confusion."""
    seen: Dict[str, int] = {}
    headers: List[str] = []
    for idx, h in enumerate(raw_headers, start=1):
        base = str(h or "").strip()
        if not base:
            base = f"Column_{idx}"
        count = seen.get(base, 0) + 1
        seen[base] = count
        headers.append(base if count == 1 else f"{base}_{count}")
    return headers


def parse_csv_bytes(raw_bytes: bytes, filename: str = "upload.csv") -> Dict[str, Any]:
    """Parse CSV bytes using csv.Sniffer with strict bounds and encoding detection."""
    text, encoding = _decode_text_bytes(raw_bytes)
    sample = text[:8192]
    delimiter = ","
    try:
        dialect = csv.Sniffer().sniff(sample, delimiters=",;\t|")
        delimiter = dialect.delimiter
    except csv.Error:
        delimiter = ","

    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    raw_rows = []
    for row in reader:
        if any(str(c or "").strip() for c in row):
            raw_rows.append(row)
        if len(raw_rows) > MAX_PARSED_ROWS_PER_FILE + 1:
            raise ImportParserError(
                f"CSV '{filename}' exceeds {MAX_PARSED_ROWS_PER_FILE} data rows limit.",
                code="ROW_LIMIT_EXCEEDED",
            )

    if not raw_rows:
        raise ImportParserError(f"CSV '{filename}' contains no header or data rows.", code="NO_ROWS")

    headers = _normalize_headers(raw_rows[0])
    records: List[Dict[str, Any]] = []
    for row_idx, row in enumerate(raw_rows[1:], start=2):
        rec: Dict[str, Any] = {"__row_num__": row_idx}
        for col_idx, col_name in enumerate(headers):
            val = row[col_idx].strip() if col_idx < len(row) and row[col_idx] is not None else ""
            rec[col_name] = val
        records.append(rec)

    return {
        "format": "CSV",
        "filename": filename,
        "encoding": encoding,
        "delimiter": delimiter,
        "sheets": [{"name": "CSV_DATA", "headers": headers, "row_count": len(records)}],
        "selected_sheet": "CSV_DATA",
        "headers": headers,
        "rows": records,
    }


def _col_letters_to_index(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - ord("A") + 1)
    return idx - 1


def _excel_serial_to_iso(serial_str: str) -> Optional[str]:
    """Convert Excel 1900 serial date numbers cleanly when style format indicates a date."""
    try:
        val = float(serial_str)
    except (TypeError, ValueError):
        return None
    if val < 1 or val > 2958465:
        return None
    base = datetime(1899, 12, 30)
    dt = base + timedelta(days=val)
    return dt.strftime("%Y-%m-%d")


def _extract_xlsx_shared_strings(zf: zipfile.ZipFile) -> List[str]:
    if "xl/sharedStrings.xml" not in zf.namelist():
        return []
    root = _safe_parse_xml_bytes(zf.read("xl/sharedStrings.xml"), "xl/sharedStrings.xml")
    strings: List[str] = []
    for si in root:
        parts = [elem.text or "" for elem in si.iter() if elem.tag.endswith("}t") or elem.tag == "t"]
        strings.append("".join(parts))
    return strings


def _extract_xlsx_date_style_ids(zf: zipfile.ZipFile) -> set[int]:
    """Identify numeric cellXfs style indices that represent Excel dates."""
    date_xf_ids: set[int] = set()
    if "xl/styles.xml" not in zf.namelist():
        return date_xf_ids
    root = _safe_parse_xml_bytes(zf.read("xl/styles.xml"), "xl/styles.xml")
    custom_date_numfmts: set[int] = set()
    builtin_date_ids = {14, 15, 16, 17, 18, 19, 20, 21, 22, 45, 46, 47}

    for num_fmt in root.iter():
        if num_fmt.tag.endswith("}numFmt") or num_fmt.tag == "numFmt":
            fmt_id = num_fmt.attrib.get("numFmtId")
            code = str(num_fmt.attrib.get("formatCode") or "").lower()
            if fmt_id and any(tok in code for tok in ("yy", "dd", "mm/")):
                try:
                    custom_date_numfmts.add(int(fmt_id))
                except ValueError:
                    pass

    for child in root:
        if child.tag.endswith("}cellXfs") or child.tag == "cellXfs":
            for xf_idx, xf in enumerate(child):
                nid = xf.attrib.get("numFmtId")
                if nid is not None:
                    try:
                        nid_int = int(nid)
                        if nid_int in builtin_date_ids or nid_int in custom_date_numfmts:
                            date_xf_ids.add(xf_idx)
                    except ValueError:
                        pass
    return date_xf_ids


def parse_xlsx_bytes(raw_bytes: bytes, filename: str = "upload.xlsx", sheet_name: Optional[str] = None) -> Dict[str, Any]:
    """Parse OOXML .xlsx using Python stdlib zipfile + hardened XML parsing."""
    try:
        zf_ctx = zipfile.ZipFile(io.BytesIO(raw_bytes), "r")
    except zipfile.BadZipFile as exc:
        raise ImportParserError(f"Corrupt or encrypted .xlsx file '{filename}': {exc}", code="CORRUPT_XLSX") from exc

    with zf_ctx as zf:
        total_uncompressed = sum(info.file_size for info in zf.infolist())
        if total_uncompressed > MAX_UNCOMPRESSED_XLSX_BYTES:
            raise ImportParserError(
                f"Workbook '{filename}' uncompressed XML size exceeds safety limit ({MAX_UNCOMPRESSED_XLSX_BYTES} bytes).",
                code="ZIP_BOMB_BLOCKED",
            )
        names = set(zf.namelist())
        if "xl/workbook.xml" not in names:
            raise ImportParserError(f"'{filename}' is missing xl/workbook.xml.", code="INVALID_XLSX")

        wb_root = _safe_parse_xml_bytes(zf.read("xl/workbook.xml"), "xl/workbook.xml")
        rel_map: Dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names:
            rels_root = _safe_parse_xml_bytes(zf.read("xl/_rels/workbook.xml.rels"), "workbook.xml.rels")
            for rel in rels_root:
                rid = rel.attrib.get("Id")
                target = rel.attrib.get("Target", "").lstrip("/")
                if rid and target:
                    if not target.startswith("xl/"):
                        target = f"xl/{target}"
                    rel_map[rid] = target

        sheet_entries: List[Tuple[str, str]] = []
        for elem in wb_root.iter():
            if elem.tag.endswith("}sheet") or elem.tag == "sheet":
                s_name = elem.attrib.get("name") or f"Sheet{len(sheet_entries) + 1}"
                rid = None
                for k, v in elem.attrib.items():
                    if k.endswith("}id") or k == "r:id":
                        rid = v
                        break
                target_path = rel_map.get(rid or "")
                if target_path and target_path in names:
                    sheet_entries.append((s_name, target_path))

        if not sheet_entries:
            raise ImportParserError(f"Workbook '{filename}' contains no readable worksheets.", code="NO_WORKSHEETS")

        shared_strings = _extract_xlsx_shared_strings(zf)
        date_styles = _extract_xlsx_date_style_ids(zf)

        def _read_sheet(target_path: str) -> Tuple[List[str], List[Dict[str, Any]]]:
            ws_root = _safe_parse_xml_bytes(zf.read(target_path), target_path)
            grid_rows: List[Tuple[int, Dict[int, str]]] = []
            max_col = 0
            for row_elem in ws_root.iter():
                if not (row_elem.tag.endswith("}row") or row_elem.tag == "row"):
                    continue
                row_num = int(row_elem.attrib.get("r") or (len(grid_rows) + 1))
                row_vals: Dict[int, str] = {}
                for cell in row_elem:
                    if not (cell.tag.endswith("}c") or cell.tag == "c"):
                        continue
                    ref = cell.attrib.get("r", "")
                    m = _CELL_REF_RE.match(ref)
                    col_idx = _col_letters_to_index(m.group(1)) if m else len(row_vals)
                    max_col = max(max_col, col_idx)
                    c_type = cell.attrib.get("t", "")
                    style_idx = cell.attrib.get("s")
                    val_text = ""

                    if c_type == "inlineStr":
                        parts = [t.text or "" for t in cell.iter() if t.tag.endswith("}t") or t.tag == "t"]
                        val_text = "".join(parts)
                    else:
                        v_elem = next((ch for ch in cell if ch.tag.endswith("}v") or ch.tag == "v"), None)
                        if v_elem is not None and v_elem.text is not None:
                            raw_val = v_elem.text
                            if c_type == "s":
                                try:
                                    val_text = shared_strings[int(raw_val)]
                                except (IndexError, ValueError):
                                    val_text = raw_val
                            elif c_type == "b":
                                val_text = "TRUE" if raw_val == "1" else "FALSE"
                            elif c_type in ("str", "e"):
                                val_text = raw_val
                            else:
                                # Numeric or Excel serial date
                                is_date_style = False
                                if style_idx is not None:
                                    try:
                                        is_date_style = int(style_idx) in date_styles
                                    except ValueError:
                                        is_date_style = False
                                if is_date_style:
                                    iso = _excel_serial_to_iso(raw_val)
                                    val_text = iso if iso else raw_val
                                else:
                                    val_text = raw_val
                    if str(val_text).strip():
                        row_vals[col_idx] = str(val_text).strip()
                if row_vals:
                    grid_rows.append((row_num, row_vals))
                if len(grid_rows) > MAX_PARSED_ROWS_PER_FILE + 1:
                    raise ImportParserError(
                        f"Worksheet '{target_path}' exceeds {MAX_PARSED_ROWS_PER_FILE} rows.",
                        code="ROW_LIMIT_EXCEEDED",
                    )

            if not grid_rows:
                return [], []

            hdr_row_vals = grid_rows[0][1]
            col_count = max(max_col + 1, max(hdr_row_vals.keys(), default=-1) + 1)
            raw_headers = [hdr_row_vals.get(i, "") for i in range(col_count)]
            headers = _normalize_headers(raw_headers)
            records: List[Dict[str, Any]] = []
            for r_num, r_map in grid_rows[1:]:
                rec: Dict[str, Any] = {"__row_num__": r_num}
                for c_idx, c_name in enumerate(headers):
                    rec[c_name] = r_map.get(c_idx, "")
                records.append(rec)
            return headers, records

        sheet_meta = []
        selected_headers: List[str] = []
        selected_rows: List[Dict[str, Any]] = []
        target_name = sheet_name or sheet_entries[0][0]
        matched = False
        for s_name, t_path in sheet_entries:
            headers, rows = _read_sheet(t_path)
            sheet_meta.append({"name": s_name, "headers": headers, "row_count": len(rows)})
            if s_name == target_name:
                matched = True
                selected_headers = headers
                selected_rows = rows

        if not matched:
            raise ImportParserError(
                f"Requested worksheet '{target_name}' not found in '{filename}'.",
                code="SHEET_NOT_FOUND",
            )
        if not selected_headers:
            raise ImportParserError(f"Worksheet '{target_name}' in '{filename}' has no data rows.", code="NO_ROWS")

        return {
            "format": "XLSX",
            "filename": filename,
            "sheets": sheet_meta,
            "selected_sheet": target_name,
            "headers": selected_headers,
            "rows": selected_rows,
        }


def _flatten_xml_element(elem: ET.Element, prefix: str = "") -> Dict[str, str]:
    """Flatten simple XML element attributes and leaf text children cleanly."""
    flat: Dict[str, str] = {}
    for k, v in elem.attrib.items():
        key = f"{prefix}{k}" if prefix else k
        if str(v or "").strip():
            flat[key] = str(v).strip()
    children = list(elem)
    if not children:
        txt = (elem.text or "").strip()
        if txt:
            key = prefix.rstrip(".") if prefix else (elem.tag.split("}")[-1])
            flat[key] = txt
        return flat

    child_counts: Dict[str, int] = {}
    for ch in children:
        tag = ch.tag.split("}")[-1]
        child_counts[tag] = child_counts.get(tag, 0) + 1

    for ch in children:
        tag = ch.tag.split("}")[-1]
        if child_counts[tag] > 1:
            # Repeated scalar/sub-elements flattened with 1-based suffix if nested inside a line
            idx = sum(1 for k in flat if k == tag or k.startswith(f"{tag}_")) + 1
            sub = _flatten_xml_element(ch)
            for sk, sv in sub.items():
                flat[f"{tag}_{idx}.{sk}" if idx > 1 or sk != tag else tag] = sv
        else:
            nested = _flatten_xml_element(ch, prefix=f"{tag}.")
            if len(list(ch)) == 0 and (ch.text or "").strip() and not ch.attrib:
                flat[tag] = (ch.text or "").strip()
            else:
                flat.update(nested)
    return flat


_LINE_CONTAINER_TAGS = frozenset({
    "ALLINVENTORYENTRIES.LIST",
    "INVENTORYENTRIES.LIST",
    "ALLLEDGERENTRIES.LIST",
    "LEDGERENTRIES.LIST",
    "LINE",
    "ITEM",
})


def _expand_xml_record(node: ET.Element, is_tally_envelope: bool) -> List[Dict[str, str]]:
    """
    Expands nested XML vouchers (e.g. Tally <VOUCHER> with multiple ALLINVENTORYENTRIES.LIST
    or ALLLEDGERENTRIES.LIST children) into structural tabular line rows inheriting header fields.
    """
    children = list(node)
    child_counts: Dict[str, int] = {}
    for ch in children:
        tag = ch.tag.split("}")[-1]
        child_counts[tag] = child_counts.get(tag, 0) + 1

    header_flat: Dict[str, str] = {}
    for k, v in node.attrib.items():
        if str(v or "").strip():
            header_flat[k] = str(v).strip()
    if is_tally_envelope:
        header_flat["__xml_tag__"] = node.tag.split("}")[-1]

    line_nodes: List[ET.Element] = []
    for ch in children:
        tag = ch.tag.split("}")[-1]
        is_line_list = (tag.upper() in _LINE_CONTAINER_TAGS and len(list(ch)) > 0) or (
            child_counts[tag] > 1 and len(list(ch)) > 0
        )
        if is_line_list:
            line_nodes.append(ch)
        elif len(list(ch)) == 0 and (ch.text or "").strip() and not ch.attrib:
            header_flat[tag] = (ch.text or "").strip()
        else:
            header_flat.update(_flatten_xml_element(ch, prefix=f"{tag}."))

    if not line_nodes:
        return [header_flat]

    expanded: List[Dict[str, str]] = []
    for ln in line_nodes:
        row_dict = dict(header_flat)
        row_dict["__line_tag__"] = ln.tag.split("}")[-1]
        row_dict.update(_flatten_xml_element(ln))
        expanded.append(row_dict)
    return expanded


def parse_xml_bytes(raw_bytes: bytes, filename: str = "upload.xml", source_software: str = "XML") -> Dict[str, Any]:
    """
    Parse hardened XML bytes and extract repeating record elements.
    Detects Tally <ENVELOPE> / <TALLYMESSAGE> envelopes when present, and
    clearly distinguishes verified generic XML vs unverified Tally/BUSY XML.
    """
    root = _safe_parse_xml_bytes(raw_bytes, filename)
    root_tag = root.tag.split("}")[-1].upper()

    is_tally_envelope = root_tag == "ENVELOPE"
    candidate_containers: List[Tuple[str, List[ET.Element]]] = []

    if is_tally_envelope:
        # Tally XML places records inside ENVELOPE/BODY/IMPORTDATA/REQUESTDATA/TALLYMESSAGE/*
        tally_msgs = [
            el for el in root.iter()
            if el.tag.split("}")[-1].upper() == "TALLYMESSAGE"
        ]
        extracted_nodes: List[ET.Element] = []
        for msg in tally_msgs:
            for child in list(msg):
                extracted_nodes.append(child)
        if not extracted_nodes:
            raise ImportParserError(
                "Tally XML <ENVELOPE> contains no <TALLYMESSAGE> records. "
                "Supply a verified anonymised Tally Master or DayBook XML export.",
                code="EMPTY_TALLY_XML",
            )
        candidate_containers.append(("TALLYMESSAGE", extracted_nodes))
    else:
        # Generic XML: inspect immediate children or deepest repeating parent list
        direct_children = list(root)
        if direct_children:
            tag_groups: Dict[str, List[ET.Element]] = {}
            for ch in direct_children:
                t = ch.tag.split("}")[-1]
                tag_groups.setdefault(t, []).append(ch)
            # Choose largest non-metadata repeating sibling group
            best_tag, best_nodes = max(tag_groups.items(), key=lambda kv: len(kv[1]))
            # Handle wrapper like <records><record>...</record></records>
            if len(best_nodes) == 1 and len(list(best_nodes[0])) > 0:
                inner = list(best_nodes[0])
                inner_tag = inner[0].tag.split("}")[-1]
                candidate_containers.append((inner_tag, inner))
            else:
                candidate_containers.append((best_tag, best_nodes))

    if not candidate_containers or not candidate_containers[0][1]:
        raise ImportParserError(f"XML '{filename}' contains no extractable record nodes.", code="NO_ROWS")

    group_name, nodes = candidate_containers[0]
    if len(nodes) > MAX_PARSED_ROWS_PER_FILE:
        raise ImportParserError(
            f"XML '{filename}' exceeds {MAX_PARSED_ROWS_PER_FILE} records limit.",
            code="ROW_LIMIT_EXCEEDED",
        )

    raw_recs: List[Dict[str, Any]] = []
    ordered_cols: List[str] = []
    seen_cols: set[str] = set()
    row_counter = 0
    for node in nodes:
        for flat in _expand_xml_record(node, is_tally_envelope):
            row_counter += 1
            if row_counter > MAX_PARSED_ROWS_PER_FILE:
                raise ImportParserError(
                    f"XML '{filename}' exceeds {MAX_PARSED_ROWS_PER_FILE} expanded line records limit.",
                    code="ROW_LIMIT_EXCEEDED",
                )
            for k in flat.keys():
                if k not in seen_cols:
                    seen_cols.add(k)
                    ordered_cols.append(k)
            raw_recs.append({"__row_num__": row_counter, **flat})

    if not ordered_cols:
        raise ImportParserError(f"XML '{filename}' yielded zero column fields.", code="NO_COLUMNS")

    rows: List[Dict[str, Any]] = []
    for rec in raw_recs:
        out = {"__row_num__": rec["__row_num__"]}
        for col in ordered_cols:
            out[col] = rec.get(col, "")
        rows.append(out)

    return {
        "format": "XML",
        "filename": filename,
        "xml_root_tag": root_tag,
        "tally_envelope_detected": is_tally_envelope,
        "sheets": [{"name": group_name, "headers": ordered_cols, "row_count": len(rows)}],
        "selected_sheet": group_name,
        "headers": ordered_cols,
        "rows": rows,
    }


def analyze_source_file(
    filename: str,
    raw_bytes: bytes,
    source_software: str,
    sheet_name: Optional[str] = None,
) -> Dict[str, Any]:
    """
    Entry point for parsing and structural analysis of an uploaded source file.
    Applies source software verification contracts cleanly without inventing
    undocumented BUSY/Tally export schemas.
    """
    src_up = str(source_software or "").strip().upper()
    if src_up not in SUPPORTED_SOURCE_SOFTWARE:
        raise ImportParserError(f"Unsupported source software '{source_software}'.", code="UNSUPPORTED_SOURCE")

    clean_name, ext = validate_import_file_bytes(filename, raw_bytes)

    if ext == ".csv":
        parsed = parse_csv_bytes(raw_bytes, filename=clean_name)
    elif ext == ".xlsx":
        parsed = parse_xlsx_bytes(raw_bytes, filename=clean_name, sheet_name=sheet_name)
    elif ext == ".xml":
        parsed = parse_xml_bytes(raw_bytes, filename=clean_name, source_software=src_up)
    else:
        raise ImportParserError(f"Unhandled extension '{ext}'.", code="UNSUPPORTED_EXTENSION")

    warnings: List[str] = []
    headers = parsed["headers"]
    rows = parsed["rows"]

    # Source software adapter verification notes
    if src_up in ("TALLY", "TALLYPRIME"):
        if ext == ".xml" and not parsed.get("tally_envelope_detected"):
            warnings.append(
                "Tally XML <ENVELOPE>/<TALLYMESSAGE> structure was not detected; "
                "file parsed as generic XML and requires explicit header verification."
            )
        warnings.append(
            "Note: Live anonymised Tally/TallyPrime sample exports are not bundled in the repository; "
            "verify auto-mapped headers carefully in Step 4 before Dry Run."
        )
    elif src_up == "BUSY":
        warnings.append(
            "Note: Live anonymised BUSY sample exports are not bundled in the repository; "
            "verify BUSY column mappings explicitly in Step 4 before Dry Run."
        )

    # Structural analysis: empty rates, sample values, guessed types
    col_stats: Dict[str, Dict[str, Any]] = {}
    for col in headers:
        non_empty = [str(r.get(col, "")).strip() for r in rows if str(r.get(col, "")).strip() != ""]
        empty_count = len(rows) - len(non_empty)
        unique_count = len(set(non_empty))
        inferred_type = "text"
        if non_empty:
            sample_vals = non_empty[:25]
            if all(re.fullmatch(r"-?\d+(?:\.\d+)?", v.replace(",", "")) for v in sample_vals):
                inferred_type = "number"
            elif all(re.fullmatch(r"\d{4}-\d{2}-\d{2}|\d{1,2}[-/]\d{1,2}[-/]\d{2,4}", v) for v in sample_vals):
                inferred_type = "date"
        col_stats[col] = {
            "inferred_type": inferred_type,
            "non_empty_count": len(non_empty),
            "empty_count": empty_count,
            "distinct_count": unique_count,
            "sample": non_empty[:3],
        }

    # Exact duplicate full-row detection
    seen_sigs: set[Tuple[str, ...]] = set()
    dup_row_nums: List[int] = []
    for r in rows:
        sig = tuple(str(r.get(c, "")).strip() for c in headers)
        if sig in seen_sigs:
            dup_row_nums.append(int(r.get("__row_num__", 0)))
        else:
            seen_sigs.add(sig)

    return {
        **parsed,
        "source_software": src_up,
        "row_count": len(rows),
        "duplicate_row_numbers": dup_row_nums,
        "duplicate_row_count": len(dup_row_nums),
        "column_stats": col_stats,
        "adapter_warnings": warnings,
    }
