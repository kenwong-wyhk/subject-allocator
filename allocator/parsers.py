"""Unified pure-Python parsers for .numbers, .xlsx, and .csv/.tsv files.

Supports:
1. Student subject preferences (multi-sheet, single-sheet, and native Google Form CSVs).
2. Per-subject student allocation order in four formats:
   - Format A: Rank or Mark Matrix (Student x Subject, with optional Overall fallback)
   - Format B: Ordered Student Lists per Subject (each column is a subject header)
   - Format C: Blank / Mock Mode (omitted)
   - Format D: Master Marksheet (auto-calculates school composite priority formulas)
3. F3 repeater exclusion and F4 repeater / priority entrant ordering (ranks 1..R ahead of F3).
"""

from __future__ import annotations

import csv
from datetime import datetime
import io
import math
import re
import struct
import xml.etree.ElementTree as ET
import zipfile
from pathlib import Path
from typing import Any

# ---------------------------------------------------------------------------
# Ordinal & numeric helpers
# ---------------------------------------------------------------------------

ORDINAL_RE = re.compile(r"^\s*(\d+)\s*(?:st|nd|rd|th)?\s*$", re.IGNORECASE)
CELL_REF_RE = re.compile(r"^([A-Za-z]+)(\d+)$")


def rank_ordinal(n: int) -> str:
    """Format a positive integer rank as '1st', '2nd', '3rd', '4th', ..."""
    if 11 <= (n % 100) <= 13:
        suffix = "th"
    else:
        suffix = {1: "st", 2: "nd", 3: "rd"}.get(n % 10, "th")
    return f"{n}{suffix}"


def parse_rank_value(val: Any) -> int | None:
    """Parse an ordinal string ('1st', '2nd') or integer/float ('1', 1, 1.0) into a positive int."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, int):
        return val if val >= 1 else None
    if isinstance(val, float):
        if math.isnan(val) or math.isinf(val):
            return None
        iv = int(round(val))
        if abs(val - iv) < 1e-6 and iv >= 1:
            return iv
        return None
    s = str(val).strip()
    if not s:
        return None
    m = ORDINAL_RE.match(s)
    if m:
        iv = int(m.group(1))
        return iv if iv >= 1 else None
    try:
        fv = float(s)
        iv = int(round(fv))
        if abs(fv - iv) < 1e-6 and iv >= 1:
            return iv
    except ValueError:
        pass
    return None


MISSING_NUMERIC_TOKENS = {
    "null", "n/a", "na", "-", "--", "—", "–", "nil", "none", "abs", "ex", "exempt", "#n/a", "#value!", "#ref!",
}


def parse_float_value(val: Any) -> float | None:
    """Parse a numeric value (int, float, '*' adjusted mark, numeric string, or ordinal) into float."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    s = str(val).strip()
    if not s:
        return None
    # Strip leading '*' adjustment markers (e.g. '*138.816', '*80.689') and trailing '%'
    s_clean = re.sub(r"^\*+\s*", "", s).rstrip("%").strip()
    if not s_clean or s_clean.lower() in MISSING_NUMERIC_TOKENS:
        return None
    try:
        fv = float(s_clean)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    except ValueError:
        m = ORDINAL_RE.match(s_clean)
        if m:
            return float(int(m.group(1)))
        return None


def _clean_str(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, float) and val.is_integer():
        return str(int(val))
    return str(val).strip()


def _clean_id(val: Any) -> str:
    if val is None:
        return ""
    if isinstance(val, bool):
        return str(val)
    if isinstance(val, int):
        return str(val)
    if isinstance(val, float):
        return str(int(val)) if val.is_integer() else str(val).strip()
    s = str(val).strip()
    if s.endswith(".0") and s[:-2].isdigit():
        return s[:-2]
    return s


def _trim_trailing_empty_rows(grid: list[list[Any]]) -> list[list[Any]]:
    """Drop completely empty trailing rows from a parsed sheet grid."""
    end = len(grid)
    while end > 0 and all(c is None or _clean_str(c) == "" for c in grid[end - 1]):
        end -= 1
    return grid[:end]


def student_required_electives(student: dict[str, Any], n_blocks: int) -> int:
    """Return required number of in-school electives k_i for a student (1 <= k_i <= n_blocks)."""
    explicit = student.get("in_school_electives")
    if explicit is not None:
        return max(1, min(n_blocks, int(explicit)))
    ext_3rd = student.get("external_3rd") or []
    return max(1, n_blocks - len(ext_3rd))


# ---------------------------------------------------------------------------
# Apple Numbers (.numbers) pure-Python Snappy + Protobuf .iwa reader
# ---------------------------------------------------------------------------


def snappy_decompress_raw(data: bytes) -> bytes:
    """Decompress a raw Snappy block without framing."""
    pos = 0
    n = len(data)
    ulen = 0
    shift = 0
    while True:
        b = data[pos]
        pos += 1
        ulen |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    out = bytearray()
    while pos < n:
        tag = data[pos]
        pos += 1
        ttype = tag & 0x03
        if ttype == 0:
            length = (tag >> 2) + 1
            if length > 60:
                extra = length - 60
                length = int.from_bytes(data[pos : pos + extra], "little") + 1
                pos += extra
            out.extend(data[pos : pos + length])
            pos += length
        elif ttype == 1:
            length = ((tag >> 2) & 0x07) + 4
            offset = ((tag & 0xE0) << 3) | data[pos]
            pos += 1
            for _ in range(length):
                out.append(out[-offset])
        elif ttype == 2:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 2], "little")
            pos += 2
            for _ in range(length):
                out.append(out[-offset])
        else:
            length = (tag >> 2) + 1
            offset = int.from_bytes(data[pos : pos + 4], "little")
            pos += 4
            for _ in range(length):
                out.append(out[-offset])
    if len(out) != ulen:
        raise ValueError(f"Snappy size mismatch: {len(out)} != {ulen}")
    return bytes(out)


def iwa_decompress(raw: bytes) -> bytes:
    """Decompress an Apple iWork .iwa stream."""
    pos = 0
    out = bytearray()
    while pos < len(raw):
        ctype = raw[pos]
        clen = int.from_bytes(raw[pos + 1 : pos + 4], "little")
        chunk = raw[pos + 4 : pos + 4 + clen]
        pos += 4 + clen
        out.extend(snappy_decompress_raw(chunk) if ctype == 0 else chunk)
    return bytes(out)


def _read_varint(buf: bytes, pos: int) -> tuple[int, int]:
    val = 0
    shift = 0
    while True:
        b = buf[pos]
        pos += 1
        val |= (b & 0x7F) << shift
        if not (b & 0x80):
            break
        shift += 7
    return val, pos


def _parse_proto(buf: bytes) -> list[tuple[int, int, Any]]:
    pos = 0
    fields: list[tuple[int, int, Any]] = []
    n = len(buf)
    while pos < n:
        tag, pos = _read_varint(buf, pos)
        fnum = tag >> 3
        wtype = tag & 7
        if wtype == 0:
            val, pos = _read_varint(buf, pos)
        elif wtype == 1:
            val = buf[pos : pos + 8]
            pos += 8
        elif wtype == 2:
            ln, pos = _read_varint(buf, pos)
            val = buf[pos : pos + ln]
            pos += ln
        elif wtype == 5:
            val = buf[pos : pos + 4]
            pos += 4
        else:
            raise ValueError(f"Unsupported protobuf wire type {wtype}")
        fields.append((fnum, wtype, val))
    return fields


def _parse_iwa_archives(raw: bytes) -> list[tuple[int | None, list[tuple[int | None, bytes]]]]:
    buf = iwa_decompress(raw)
    pos = 0
    archives = []
    n = len(buf)
    while pos < n:
        info_len, pos = _read_varint(buf, pos)
        info_fields = _parse_proto(buf[pos : pos + info_len])
        pos += info_len
        arch_id = next((v for f, _, v in info_fields if f == 1), None)
        msg_infos = [_parse_proto(v) for f, _, v in info_fields if f == 2]
        msgs = []
        for mi in msg_infos:
            mtype = next((v for f, _, v in mi if f == 1), None)
            mlen = next((v for f, _, v in mi if f == 3), 0)
            msgs.append((mtype, buf[pos : pos + mlen]))
            pos += mlen
        archives.append((arch_id, msgs))
    return archives


def _ref_id(val: bytes) -> int | None:
    return next((v for f, _, v in _parse_proto(val) if f == 1), None)


def _decode_decimal128(low: int, high: int) -> int | float:
    sign = -1 if (high >> 63) else 1
    exp = ((high >> 49) & 0x3FFF) - 6176
    sig = ((high & ((1 << 49) - 1)) << 64) | low
    if exp == 0:
        return sign * int(sig)
    val = sig * (10**exp) if exp > 0 else sig / (10 ** (-exp))
    val = sign * val
    if isinstance(val, float) and val.is_integer() and abs(val) < 1e15:
        return int(val)
    return val


def _decode_numbers_cell(rec: bytes, str_map: dict[int, str], rich_map: dict[int, str]) -> Any:
    if len(rec) < 2:
        return None
    ver = rec[0]
    ctype = rec[1]
    if ctype == 0:
        return None
    if ver == 5:
        if ctype == 3 and len(rec) >= 16:
            return str_map.get(struct.unpack_from("<I", rec, 12)[0])
        if ctype == 2 and len(rec) >= 28:
            low, high = struct.unpack_from("<QQ", rec, 12)
            return _decode_decimal128(low, high)
        if ctype == 6 and len(rec) >= 20:
            # Boolean stored as double 0.0 / 1.0 or int
            return bool(struct.unpack_from("<d", rec, 12)[0])
        if ctype == 9 and len(rec) >= 16:
            key = struct.unpack_from("<I", rec, 12)[0]
            return rich_map.get(key) or str_map.get(key)
        if ctype == 5:
            return None
    elif ver == 4:
        if ctype == 3 and len(rec) >= 20:
            return str_map.get(struct.unpack_from("<I", rec, 16)[0])
        if ctype == 2 and len(rec) >= 24:
            val = struct.unpack_from("<d", rec, 16)[0]
            return int(val) if val.is_integer() else val
    return None


def _extract_rich_text(all_objs: dict[int, Any], rich_table_id: int | None) -> dict[int, str]:
    rich_map: dict[int, str] = {}
    if rich_table_id is None or rich_table_id not in all_objs:
        return rich_map
    try:
        for f, _, v in _parse_proto(all_objs[rich_table_id][0][1]):
            if f == 3:
                ef = _parse_proto(v)
                k = next((vv for ff, _, vv in ef if ff == 1), None)
                wp_ref = next((_ref_id(vv) for ff, _, vv in ef if ff == 9), None)
                if k is not None and wp_ref in all_objs:
                    wp_fields = _parse_proto(all_objs[wp_ref][0][1])
                    texts = [vv.decode("utf-8", errors="replace") for ff, _, vv in wp_fields if ff == 3]
                    if texts:
                        rich_map[k] = "".join(texts).strip()
    except Exception:
        pass
    return rich_map


def read_numbers_sheets(data: bytes) -> list[tuple[str, list[list[Any]]]]:
    """Read all sheets/tables from an Apple .numbers archive."""
    all_objs: dict[int, list[tuple[int | None, bytes]]] = {}
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        for name in zf.namelist():
            if name.endswith(".iwa"):
                for aid, msgs in _parse_iwa_archives(zf.read(name)):
                    if aid is not None:
                        all_objs[aid] = msgs

    if 1 not in all_objs:
        raise ValueError("Invalid .numbers file: missing root document archive.")

    sheets: list[tuple[str, list[list[Any]]]] = []
    doc_fields = _parse_proto(all_objs[1][0][1])
    for sid in [_ref_id(v) for f, _, v in doc_fields if f == 1]:
        if sid is None or sid not in all_objs:
            continue
        sfields = _parse_proto(all_objs[sid][0][1])
        sheet_name = next((v.decode("utf-8", errors="replace") for f, _, v in sfields if f == 1), "Sheet")
        drawable_ids = [_ref_id(v) for f, _, v in sfields if f == 2]
        sheet_tables: list[tuple[str, list[list[Any]]]] = []
        for did in drawable_ids:
            if did is None or did not in all_objs:
                continue
            dfields = _parse_proto(all_objs[did][0][1])
            tmodel_id = next((_ref_id(v) for f, _, v in dfields if f == 2), None)
            if tmodel_id is None or tmodel_id not in all_objs:
                continue
            tm_fields = _parse_proto(all_objs[tmodel_id][0][1])
            table_name = next(
                (v.decode("utf-8", errors="replace").strip() for f, wt, v in tm_fields if f == 8 and wt == 2),
                "",
            )
            nrows = next((v for f, _, v in tm_fields if f == 6), 0)
            ncols = next((v for f, _, v in tm_fields if f == 7), 0)
            if not nrows or not ncols:
                continue
            bs_raw = next((v for f, _, v in tm_fields if f == 4), b"")
            if not bs_raw:
                continue
            bs_fields = _parse_proto(bs_raw)
            str_id = next((_ref_id(v) for f, _, v in bs_fields if f == 4), None)
            rich_id = next((_ref_id(v) for f, _, v in bs_fields if f == 17), None)
            tile_wrap = next((v for f, _, v in bs_fields if f == 3), b"")
            tile_entries = [v for f, _, v in _parse_proto(tile_wrap) if f == 1]

            str_map: dict[int, str] = {}
            if str_id is not None and str_id in all_objs:
                for f, _, v in _parse_proto(all_objs[str_id][0][1]):
                    if f == 3:
                        ef = _parse_proto(v)
                        k = next((vv for ff, _, vv in ef if ff == 1), None)
                        s = next((vv.decode("utf-8", errors="replace") for ff, _, vv in ef if ff == 3), "")
                        if k is not None:
                            str_map[k] = s
            rich_map = _extract_rich_text(all_objs, rich_id)

            grid: list[list[Any]] = [[None] * ncols for _ in range(nrows)]
            for te in tile_entries:
                te_fields = _parse_proto(te)
                tile_id = next((_ref_id(v) for f, _, v in te_fields if f == 2), None)
                row_offset = next((v for f, _, v in te_fields if f == 3), 0)
                if tile_id is None or tile_id not in all_objs:
                    continue
                for f, _, v in _parse_proto(all_objs[tile_id][0][1]):
                    if f == 5:
                        rf = dict((ff, vv) for ff, _, vv in _parse_proto(v))
                        r_idx = row_offset + rf.get(1, 0)
                        if r_idx >= nrows:
                            continue
                        use_wide = rf.get(6) is not None
                        buf = rf[6] if use_wide else rf.get(3, b"")
                        offs_b = rf[7] if use_wide else rf.get(4, b"")
                        if not offs_b:
                            continue
                        offs = struct.unpack_from(f"<{len(offs_b) // 2}H", offs_b)
                        max_c = min(ncols, len(offs))
                        valid_cols = sorted(
                            [(c, offs[c]) for c in range(max_c) if offs[c] != 0xFFFF],
                            key=lambda x: x[1],
                        )
                        for idx, (c, start) in enumerate(valid_cols):
                            end = valid_cols[idx + 1][1] if idx + 1 < len(valid_cols) else len(buf)
                            grid[r_idx][c] = _decode_numbers_cell(buf[start:end], str_map, rich_map)

            sheet_tables.append((table_name, _trim_trailing_empty_rows(grid)))

        if len(sheet_tables) == 1:
            sheets.append((sheet_name, sheet_tables[0][1]))
        elif len(sheet_tables) > 1:
            substantial = [
                (tn, g)
                for tn, g in sheet_tables
                if len(g) >= 2 and max((len(r) for r in g), default=0) >= 3
            ]
            if not substantial:
                sheets.append((sheet_name, sheet_tables[0][1]))
            elif len(substantial) == 1:
                sheets.append((sheet_name, substantial[0][1]))
            else:
                generic_sheet = bool(re.match(r"^sheet\s*\d*$", sheet_name.strip(), re.IGNORECASE))
                non_generic_tnames = [
                    tn for tn, _ in substantial if tn and not re.match(r"^table\s*\d*$", tn.strip(), re.IGNORECASE)
                ]
                use_all_tnames = generic_sheet and len(non_generic_tnames) == len(substantial) and len(set(non_generic_tnames)) == len(substantial)
                primary_idx = max(
                    range(len(substantial)),
                    key=lambda i: len(substantial[i][1]) * max((len(r) for r in substantial[i][1]), default=0),
                )
                used_labels: set[str] = set()
                for t_idx, (tname, tgrid) in enumerate(substantial):
                    if use_all_tnames:
                        label = tname
                    elif t_idx == primary_idx and sheet_name not in used_labels:
                        label = sheet_name
                    elif tname and tname not in used_labels and not re.match(r"^table\s*\d*$", tname.strip(), re.IGNORECASE):
                        label = tname
                    else:
                        label = f"{sheet_name} (Table {t_idx + 1})"
                    used_labels.add(label)
                    sheets.append((label, tgrid))
    return sheets


# ---------------------------------------------------------------------------
# OpenXML (.xlsx) pure-Python reader (supports sharedStrings and inlineStr)
# ---------------------------------------------------------------------------

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"
NS_PKG_REL = "http://schemas.openxmlformats.org/package/2006/relationships"


def _col_letters_to_idx(letters: str) -> int:
    idx = 0
    for ch in letters.upper():
        idx = idx * 26 + (ord(ch) - 64)
    return idx - 1


def read_xlsx_sheets(data: bytes) -> list[tuple[str, list[list[Any]]]]:
    """Read all worksheets from an .xlsx workbook using Python stdlib only."""
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        names_set = set(zf.namelist())

        # Shared strings
        shared_strings: list[str] = []
        if "xl/sharedStrings.xml" in names_set:
            ss_root = ET.fromstring(zf.read("xl/sharedStrings.xml"))
            for si in ss_root.findall(f"{{{NS_MAIN}}}si"):
                parts = [t.text or "" for t in si.iter(f"{{{NS_MAIN}}}t")]
                shared_strings.append("".join(parts))

        # Workbook relationships
        rel_map: dict[str, str] = {}
        if "xl/_rels/workbook.xml.rels" in names_set:
            rel_root = ET.fromstring(zf.read("xl/_rels/workbook.xml.rels"))
            for rel in rel_root.findall(f"{{{NS_PKG_REL}}}Relationship"):
                rid = rel.attrib.get("Id", "")
                target = rel.attrib.get("Target", "")
                if target.startswith("/"):
                    target = target.lstrip("/")
                elif not target.startswith("xl/"):
                    target = f"xl/{target}"
                rel_map[rid] = target

        # Sheet order & names
        wb_root = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_specs: list[tuple[str, str]] = []
        for idx, sh in enumerate(wb_root.findall(f".//{{{NS_MAIN}}}sheet"), start=1):
            sname = sh.attrib.get("name", f"Sheet{idx}")
            rid = sh.attrib.get(f"{{{NS_REL}}}id", "")
            target = rel_map.get(rid, f"xl/worksheets/sheet{idx}.xml")
            sheet_specs.append((sname, target))

        sheets: list[tuple[str, list[list[Any]]]] = []
        for sname, target in sheet_specs:
            if target not in names_set:
                continue
            ws_root = ET.fromstring(zf.read(target))
            rows_dict: dict[int, dict[int, Any]] = {}
            max_row = 0
            max_col = 0
            for row_el in ws_root.findall(f".//{{{NS_MAIN}}}sheetData/{{{NS_MAIN}}}row"):
                r_attr = row_el.attrib.get("r")
                r_num = int(r_attr) if r_attr and r_attr.isdigit() else (max_row + 1)
                row_cells: dict[int, Any] = rows_dict.setdefault(r_num, {})
                fallback_col = 0
                for c_el in row_el.findall(f"{{{NS_MAIN}}}c"):
                    ref = c_el.attrib.get("r", "")
                    m = CELL_REF_RE.match(ref)
                    if m:
                        c_idx = _col_letters_to_idx(m.group(1))
                        fallback_col = c_idx + 1
                    else:
                        c_idx = fallback_col
                        fallback_col += 1

                    ctype = c_el.attrib.get("t", "")
                    val: Any = None
                    if ctype == "s":
                        v_el = c_el.find(f"{{{NS_MAIN}}}v")
                        if v_el is not None and v_el.text is not None:
                            s_idx = int(v_el.text)
                            val = shared_strings[s_idx] if 0 <= s_idx < len(shared_strings) else ""
                    elif ctype == "inlineStr":
                        is_el = c_el.find(f"{{{NS_MAIN}}}is")
                        if is_el is not None:
                            val = "".join(t.text or "" for t in is_el.iter(f"{{{NS_MAIN}}}t"))
                    elif ctype == "str":
                        v_el = c_el.find(f"{{{NS_MAIN}}}v")
                        val = v_el.text if v_el is not None else ""
                    elif ctype == "b":
                        v_el = c_el.find(f"{{{NS_MAIN}}}v")
                        val = (v_el.text == "1") if v_el is not None else False
                    elif ctype == "e":
                        val = None
                    else:
                        v_el = c_el.find(f"{{{NS_MAIN}}}v")
                        if v_el is not None and v_el.text is not None:
                            raw_t = v_el.text.strip()
                            try:
                                fv = float(raw_t)
                                val = int(fv) if fv.is_integer() and abs(fv) < 1e15 else fv
                            except ValueError:
                                val = raw_t

                    if val is not None and val != "":
                        row_cells[c_idx] = val
                        max_col = max(max_col, c_idx + 1)
                if row_cells:
                    max_row = max(max_row, r_num)

            grid: list[list[Any]] = []
            for r_num in range(1, max_row + 1):
                rc = rows_dict.get(r_num, {})
                grid.append([rc.get(c) for c in range(max_col)])
            sheets.append((sname, _trim_trailing_empty_rows(grid)))
    return sheets


# ---------------------------------------------------------------------------
# CSV / TSV reader
# ---------------------------------------------------------------------------


def _decode_text(data: bytes) -> str:
    for enc in ("utf-8-sig", "utf-8", "gb18030", "big5", "latin-1"):
        try:
            return data.decode(enc)
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="replace")


def read_csv_sheets(data: bytes, sheet_name: str = "Sheet1") -> list[tuple[str, list[list[Any]]]]:
    """Read a CSV or TSV byte buffer into a single-sheet table."""
    text = _decode_text(data)
    # Auto-detect delimiter (tab vs comma)
    sample_lines = [ln for ln in text.splitlines() if ln.strip()][:5]
    sample = "\n".join(sample_lines)
    delimiter = "\t" if sample.count("\t") > sample.count(",") else ","
    reader = csv.reader(io.StringIO(text), delimiter=delimiter)
    rows: list[list[Any]] = []
    for raw_row in reader:
        rows.append([cell.strip() if cell.strip() != "" else None for cell in raw_row])
    return [(sheet_name, _trim_trailing_empty_rows(rows))]


def read_spreadsheet_sheets(data: bytes, filename: str) -> list[tuple[str, list[list[Any]]]]:
    """Dispatch .numbers, .xlsx, .csv, or .tsv files to the appropriate pure-Python reader."""
    ext = Path(filename).suffix.lower()
    if ext == ".numbers":
        return read_numbers_sheets(data)
    if ext == ".xlsx":
        return read_xlsx_sheets(data)
    if ext in (".csv", ".tsv", ".txt", ""):
        stem = Path(filename).stem or "Sheet1"
        return read_csv_sheets(data, sheet_name=stem)
    # Sniff zip magic bytes as fallback
    if data[:4] == b"PK\x03\x04":
        with zipfile.ZipFile(io.BytesIO(data)) as zf:
            names = zf.namelist()
            if any(n.endswith(".iwa") for n in names):
                return read_numbers_sheets(data)
            if "xl/workbook.xml" in names:
                return read_xlsx_sheets(data)
    return read_csv_sheets(data, sheet_name=Path(filename).stem or "Sheet1")


# ---------------------------------------------------------------------------
# Student Subject Choices Auto-Detection & Validation
# ---------------------------------------------------------------------------

CLASS_HEADERS = {"class", "cls", "form", "homeroom", "班", "班別", "class_name"}
NUM_HEADERS = {"#", "no", "no.", "num", "number", "class no", "class no.", "class_no", "class number", "班號", "學號"}
ID_HEADERS = {
    "id", "student id", "student_id", "regno", "reg no", "reg_no", "strn", "學生編號", "studentid",
    "adm no", "adm no.", "adm_no", "admission no", "admission no.", "admission_no",
    "student no", "student no.", "student_no", "student number", "student_number",
}
EMAIL_HEADERS = {"email", "email address", "email_address", "e-mail", "student email", "student_email"}
TIMESTAMP_HEADERS = {"timestamp", "time", "submitted", "submitted at", "submission time", "submission_time"}
STATUS_HEADERS = {
    "status", "student_status", "student status", "repeater", "repeater_status", "repeater status",
    "exclude", "excluded", "allocation_status", "allocation status", "student_type", "student type", "cohort_role",
}
PRIORITY_TIER_HEADERS = {
    "priority_tier", "priority tier", "tier", "priority", "priority_group", "priority group",
    "priority_rank", "priority rank",
}
NAME_HEADERS = {"name", "eng name", "english name", "student name", "full name", "eng_name", "英文姓名"}
CHI_NAME_HEADERS = {"姓名", "中文姓名", "chi name", "chi_name", "chinese name", "cname"}
ELECTIVE_COUNT_HEADERS = {
    "in_school_electives", "in-school electives", "in school electives",
    "in_school_count", "in-school count", "in school count",
    "electives_count", "electives count", "elective_count", "elective count",
    "required_electives", "required electives", "num_electives", "num electives",
}
DEFAULT_MATH_MODULE_CAP = 36
VALID_MATH_MODULE_CHOICES: tuple[str, ...] = ("", "M1", "M2", "M1>M2", "M2>M1")
VALID_ASSIGNED_MATH_MODULES: tuple[str, ...] = ("", "M1", "M2")
VALID_MATH_APPEALS: tuple[str, ...] = (
    "",
    "add_m1",
    "add_m2",
    "add_m1_b2",
    "add_m2_b1",
    "drop",
    "switch_m1_m2",
    "switch_m2_m1",
)
MATH_ORDER_KEY = "Math"

MATH_MODULE_HEADERS = {
    "math module", "math_module", "math-module", "mathmodule",
    "assigned_math_module", "assigned math module", "assigned math",
    "mathematics module", "mathematics_module", "maths module", "maths_module",
    "math ext", "math ext part", "math extended", "math extended module", "math extended part",
    "maths ext", "maths ext part", "maths extended", "maths extended module", "maths extended part",
    "mathematics ext", "mathematics ext part", "mathematics extended", "mathematics extended module", "mathematics extended part",
    "extended math", "extended mathematics", "extended part", "extended module",
    "m1/m2", "m1 / m2", "m1 or m2", "m1 & m2", "m1 and m2", "m1/m2/none",
    "數學延伸部分", "延伸部分", "數學延伸單元", "延伸單元",
}
MATH_CHOICE_HEADERS = {
    "math_choice", "math choice", "math-choice", "mathchoice",
    "math_module_choice", "math module choice", "math requested", "math_requested",
    "mathematics choice", "maths choice", "m1/m2 choice", "m1 / m2 choice",
    "m1/m2 preference", "m1 / m2 preference", "m1/m2 pref", "m1 / m2 pref",
    "extended part choice", "extended part preference",
    "math extended choice", "math extended preference",
    "math extended part choice", "mathematics extended part choice",
    "math preference", "math_preference", "math pref", "math_pref",
}
MATH_1ST_HEADERS = {
    "math 1st", "math_1st", "math-1st", "math 1st choice", "math_1st_choice",
    "math first", "math first choice", "math choice 1", "math_choice_1",
    "math preference 1", "math_preference_1", "math module 1st", "math_module_1st",
    "m1/m2 1st", "m1/m2 first", "m1 / m2 1st",
    "m1/m2 1st choice", "m1 / m2 1st choice", "m1/m2 first choice", "m1/m2 choice 1",
    "extended part 1st", "extended part 1st choice", "math extended 1st", "math extended 1st choice",
    "數學延伸第一志願", "數學延伸首選",
}
MATH_BACKUP_HEADERS = {
    "math backup", "math_backup", "math-backup", "math backup choice", "math_backup_choice",
    "math 2nd", "math_2nd", "math-2nd", "math 2nd choice", "math_2nd_choice",
    "math second", "math second choice", "math choice 2", "math_choice_2",
    "math preference 2", "math_preference_2", "math module backup", "math_module_backup",
    "math module 2nd", "math_module_2nd", "m1/m2 backup", "m1/m2 2nd", "m1 / m2 backup",
    "m1/m2 2nd choice", "m1 / m2 2nd choice", "m1/m2 second choice", "m1/m2 choice 2",
    "m1/m2 backup choice", "m1 / m2 backup choice",
    "extended part 2nd", "extended part 2nd choice", "extended part backup",
    "math extended 2nd", "math extended backup",
    "數學延伸第二志願", "數學延伸次選", "數學延伸後備",
}
MATH_STATUS_HEADERS = {
    "math_status", "math status", "math-status", "math_hit", "math hit",
    "math_choice_hit", "math choice hit", "math outcome", "math_outcome",
}
MATH_ORDER_COL_HEADERS = {
    "math_order", "math order", "math-order", "math_rank", "math rank",
    "math_priority", "math priority",
}
GENERIC_EXTERNAL_HEADERS = {
    "external", "external_elective", "external elective",
    "external_electives", "external electives",
    "external_subject", "external subject",
    "external_subjects", "external subjects",
    "other", "other_elective", "other elective", "other_electives", "other electives",
    "apl", "other learning",
}
EXTERNAL_SUBJECT_HINTS = GENERIC_EXTERNAL_HEADERS | {
    "music", "ers", "pe", "p.e.", "physical education",
    "ethics and religious studies", "ethics & religious studies",
    "japanese", "french", "german", "spanish", "korean", "hindi", "urdu",
}
IGNORED_HEADERS = {
    "timestamp", "time", "email", "email address", "remarks", "remark", "notes", "note",
    "status", "total", "rank_sum", "rank sum", "top3_hits", "top3 hits", "assigned_ranks",
    "assigned ranks", "primary_hits", "primary hits", "miss_count", "miss count",
    "max_miss_depth", "max miss depth", "x1", "x2", "x3", "x4", "x5",
    "x1_subject", "x2_subject", "x3_subject", "x1_rank", "x2_rank", "x3_rank", "gender", "sex",
}

BRACKET_SUBJ_RE = re.compile(r"\[([^\[\]]+)\]\s*$")
ORDER_SUFFIX_RE = re.compile(r"\s*(?:\(?\s*(?:order|rank|score|marks?|priority)\s*\)?)\s*$", re.IGNORECASE)
WEIGHT_TAG_RE = re.compile(r"\s*\[[^\]]*\]\s*$")
EMAIL_ID_RE = re.compile(r"^[sS]?(\d{4,6})@")
F4_CLASS_RE = re.compile(r"^(?:[FS]?4)[A-Za-z0-9]*$", re.IGNORECASE)

CANONICAL_SUBJECT_ALIASES: dict[str, str] = {
    "phy": "Phy",
    "physics": "Phy",
    "chem": "Chem",
    "chemistry": "Chem",
    "bio": "Bio",
    "biology": "Bio",
    "econ": "Econ",
    "economics": "Econ",
    "bafs": "BAFS",
    "bads": "BAFS",
    "business accounting and financial studies": "BAFS",
    "business, accounting and financial studies": "BAFS",
    "geog": "Geog",
    "geo": "Geog",
    "geography": "Geog",
    "hist": "Hist",
    "history": "Hist",
    "c.hist": "C.Hist",
    "chist": "C.Hist",
    "chis": "C.Hist",
    "chinese history": "C.Hist",
    "chin hist": "C.Hist",
    "chin. hist": "C.Hist",
    "chi hist": "C.Hist",
    "ict": "ICT",
    "information and communication technology": "ICT",
    "information & communication technology": "ICT",
    "va": "VA",
    "visual arts": "VA",
    "visual art": "VA",
}

DEFAULT_ZERO_CLASS_SUBJECTS: frozenset[str] = frozenset({"VA"})

EXT_3RD_RE = re.compile(r"\b(?:3rd|third|replace|replacing|replacement)\b", re.IGNORECASE)
EXT_4TH_RE = re.compile(r"\b(?:4th|5th|fourth|fifth|extra|additional)\b", re.IGNORECASE)
EXT_GENERIC_SUBJ_RE = re.compile(
    r"^([A-Za-z0-9.&/\-\u4e00-\u9fff]+(?:\s+[A-Za-z0-9.&/\-\u4e00-\u9fff]+){0,3}?)"
    r"\s*(?:as\s+(?:a\s+|an\s+)?)?(?:\(?\s*(?:3rd|4th|5th|third|fourth|fifth|replace|extra)\b)",
    re.IGNORECASE,
)

EXCLUDED_STATUS_TOKENS = {
    "exclude", "excluded", "f3 repeater", "s3 repeater", "f3 repeat", "s3 repeat",
    "repeating f3", "repeat f3", "repeater (f3)", "repeater f3",
    "leaving", "leave", "left", "withdrawn", "withdraw", "not joining", "drop", "dropped",
}
F4_STATUS_TOKENS = {
    "f4 repeater", "s4 repeater", "f4 repeat", "s4 repeat", "repeating f4", "repeat f4",
    "repeater (f4)", "repeater f4", "f4", "s4", "priority", "priority entrant",
    "top priority", "tier 1", "tier1", "1",
}


def _norm_header(val: Any) -> str:
    return re.sub(r"\s+", " ", _clean_str(val)).strip().lower()


_MATH_MOD_NONE_EXACT = frozenset({
    "", "none", "neither", "no", "n", "nil", "n/a", "na", "null", "false", "0",
    "-", "—", "–", "core", "core only", "core part", "core part only",
    "core math", "core maths", "core mathematics",
    "core math only", "core maths only", "core mathematics only",
    "compulsory", "compulsory only", "compulsory part", "compulsory part only",
    "compulsory math", "compulsory maths", "compulsory mathematics",
    "compulsory math only", "compulsory maths only", "compulsory mathematics only",
    "do not join", "don't join", "dont join", "do not take", "don't take", "dont take",
    "not joining", "not taking", "not interested", "not specified",
    "no module", "no extended", "no extended part", "no extended module",
    "no m1/m2", "no m1 / m2", "no m1 or m2", "no m1 nor m2",
    "neither m1 nor m2", "neither m2 nor m1",
    "not taking m1 or m2", "not taking m1/m2", "not taking m1 / m2",
    "unassigned", "unsuccessful",
    "無", "沒有", "否", "不選", "不選修", "不修", "不修讀", "不參加", "不報讀",
    "核心", "核心數學", "必修", "必修部分", "只修必修", "只修讀必修", "只修讀必修部分",
    "兩者皆不", "兩者均不", "兩者都不",
})
_MATH_OPT_PREFIX_RE = re.compile(
    r"^\s*(?:(?:option|choice)\s+[1-9a-f]\s*(?:[.):、．\-]\s*|\s+)|\(\s*[1-9a-f]\s*\)\s*|[1-9a-f]\s*[.)、．](?!\d)\s*)",
    re.IGNORECASE,
)
_MATH_M1_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|calculus\s*(?:&|and)\s*stat|單元\s*[一1](?!\d)|微積分與統計)",
    re.IGNORECASE,
)
_MATH_M2_TOKEN_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|algebra\s*(?:&|and)\s*calc|單元\s*[二2](?!\d)|代數與微積分)",
    re.IGNORECASE,
)
_MATH_MOD_NEG_LEAD_RE = re.compile(
    r"^\s*(?:"
    r"do\s+not\s+(?:join|take|enrol|enroll|select|choose|study|apply)\b"
    r"|don'?t\s+(?:join|take|enrol|enroll|select|choose|study|apply)\b"
    r"|not\s+(?:taking|joining|studying|enrolling|enroling|applying|selecting|interested)\b"
    r"|neither\b"
    r"|none\b"
    r"|no\s+(?:extended(?:\s+(?:part|module))?|module)\b"
    r"|(?:core|compulsory)\s+(?:math(?:s|ematics)?|part)?\s*(?:only\b|$)"
    r"|(?:不選修?|不修讀?|不報讀|不參加|無需|毋須|只修讀?(?:核心|必修)|兩[者科][皆均都]不)"
    r")",
    re.IGNORECASE,
)
_MATH_MOD_DUAL_NEG_RE = re.compile(
    r"(?:"
    r"\bneither\s+(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|module\s*1)\s+nor\s+(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|module\s*2)\b"
    r"|\bneither\s+(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|module\s*2)\s+nor\s+(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|module\s*1)\b"
    r"|\bneither\s+(?:extended\s+)?module\b"
    r"|\b(?:compulsory|core)\s+(?:part|math(?:s|ematics)?)?\s+only\b"
    r"|\bno\s+extended(?:\s+(?:part|module))?\b"
    r"|\b(?:no|without|not\s+(?:taking|joining)|do\s+not\s+(?:take|join)|don'?t\s+(?:take|join))\s+(?:"
    r"either\b"
    r"|(?:m\s*1|module\s*1)\s*(?:[/&]|\bor\b|\bnor\b|\band\b|,\s*(?:no|not|nor)\s+)\s*(?:m\s*2|module\s*2)(?![A-Za-z0-9])"
    r"|(?:m\s*2|module\s*2)\s*(?:[/&]|\bor\b|\bnor\b|\band\b|,\s*(?:no|not|nor)\s+)\s*(?:m\s*1|module\s*1)(?![A-Za-z0-9])"
    r")"
    r"|兩[者科][皆均都]不"
    r"|不(?:選修?|修讀?|報讀|參加)\s*(?:m\s*1|單元\s*[一1])\s*(?:或|及|和|[/／])\s*(?:m\s*2|單元\s*[二2])"
    r"|不(?:選修?|修讀?|報讀|參加)\s*(?:m\s*2|單元\s*[二2])\s*(?:或|及|和|[/／])\s*(?:m\s*1|單元\s*[一1])"
    r"|只修讀?(?:必修|核心)(?:部分|數學)?"
    r")",
    re.IGNORECASE,
)
_MATH_LEAD_NO_M1_RE = re.compile(r"^\s*no\s+(?:m\s*1(?![A-Za-z0-9])|module\s*1\b)", re.IGNORECASE)
_MATH_LEAD_NO_M2_RE = re.compile(r"^\s*no\s+(?:m\s*2(?![A-Za-z0-9])|module\s*2\b)", re.IGNORECASE)
_MATH_GT_M1_M2_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|單元\s*[一1](?!\d))\s*(?:>|＞|->|→)\s*(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|單元\s*[二2](?!\d))",
    re.IGNORECASE,
)
_MATH_GT_M2_M1_RE = re.compile(
    r"(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|單元\s*[二2](?!\d))\s*(?:>|＞|->|→)\s*(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|單元\s*[一1](?!\d))",
    re.IGNORECASE,
)
_MATH_FIRST_M1_RE = re.compile(
    r"(?:"
    r"(?:1st|first|primary)(?:\s+choice)?\s*[:：=\-]?\s*(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|單元\s*[一1](?!\d))"
    r"|(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b)\s*(?:as\s+)?\(?\s*(?:1st|first|primary)\b"
    r"|(?:首選|第一志願|第一選擇)\s*[:：=\-]?\s*(?:m\s*1(?![A-Za-z0-9])|module\s*1\b|單元\s*[一1](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_FIRST_M2_RE = re.compile(
    r"(?:"
    r"(?:1st|first|primary)(?:\s+choice)?\s*[:：=\-]?\s*(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|單元\s*[二2](?!\d))"
    r"|(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b)\s*(?:as\s+)?\(?\s*(?:1st|first|primary)\b"
    r"|(?:首選|第一志願|第一選擇)\s*[:：=\-]?\s*(?:m\s*2(?![A-Za-z0-9])|module\s*2\b|單元\s*[二2](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_BACKUP_M1_RE = re.compile(
    r"(?:"
    r"(?:2nd|second|backup|alt(?:ernative)?|fallback)(?:\s+choice)?\s*[:：=\-]?\s*(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|單元\s*[一1](?!\d))"
    r"|(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b)\s*(?:as\s+)?\(?\s*(?:2nd|second|backup|alt(?:ernative)?|fallback)\b"
    r"|(?:次選|後備|備選|第二志願|第二選擇)\s*[:：=\-]?\s*(?:m\s*1(?![A-Za-z0-9])|module\s*1\b|單元\s*[一1](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_BACKUP_M2_RE = re.compile(
    r"(?:"
    r"(?:2nd|second|backup|alt(?:ernative)?|fallback)(?:\s+choice)?\s*[:：=\-]?\s*(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|單元\s*[二2](?!\d))"
    r"|(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b)\s*(?:as\s+)?\(?\s*(?:2nd|second|backup|alt(?:ernative)?|fallback)\b"
    r"|(?:次選|後備|備選|第二志願|第二選擇)\s*[:：=\-]?\s*(?:m\s*2(?![A-Za-z0-9])|module\s*2\b|單元\s*[二2](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_PREFER_M1_RE = re.compile(
    r"(?:"
    r"\bprefer(?:s|red|ring)?\s+(?:taking\s+|to\s+take\s+)?(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b|calculus\s*(?:&|and)\s*stat)"
    r"|(?:(?<![A-Za-z0-9])m\s*1(?![A-Za-z0-9])|\bmodule\s*1\b)\s+preferred\b"
    r"|(?:優先|傾向|較喜歡)\s*[:：=\-]?\s*(?:m\s*1(?![A-Za-z0-9])|module\s*1\b|單元\s*[一1](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_PREFER_M2_RE = re.compile(
    r"(?:"
    r"\bprefer(?:s|red|ring)?\s+(?:taking\s+|to\s+take\s+)?(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b|algebra\s*(?:&|and)\s*calc)"
    r"|(?:(?<![A-Za-z0-9])m\s*2(?![A-Za-z0-9])|\bmodule\s*2\b)\s+preferred\b"
    r"|(?:優先|傾向|較喜歡)\s*[:：=\-]?\s*(?:m\s*2(?![A-Za-z0-9])|module\s*2\b|單元\s*[二2](?!\d))"
    r")",
    re.IGNORECASE,
)
_MATH_EXCL_M1_RE = re.compile(
    r"(?:\b(?:not|no|without|exclude|excluding)\s+(?:m\s*1(?![A-Za-z0-9])|module\s*1\b)|不(?:選修?|修讀?|要)\s*(?:m\s*1(?![A-Za-z0-9])|單元\s*[一1](?!\d)))",
    re.IGNORECASE,
)
_MATH_EXCL_M2_RE = re.compile(
    r"(?:\b(?:not|no|without|exclude|excluding)\s+(?:m\s*2(?![A-Za-z0-9])|module\s*2\b)|不(?:選修?|修讀?|要)\s*(?:m\s*2(?![A-Za-z0-9])|單元\s*[二2](?!\d)))",
    re.IGNORECASE,
)
_MATH_ONLY_RE = re.compile(r"(?:\bonly\b|只(?:選修?|修讀?))", re.IGNORECASE)
_MATH_PREFER_RE = re.compile(r"(?:\bprefer(?:s|red|ring)?\b|優先|傾向)", re.IGNORECASE)
_MATH_PAREN_EXT_MARK_RE = re.compile(r"^\s*math(?:s|ematics)?\s*\(\s*extended\s*\)\s*$", re.IGNORECASE)
_MATH_YES_TOKENS = frozenset({
    "yes", "y", "true", "✓", "✔", "x", "join", "take", "taking", "select", "selected",
    "interested", "apply", "enrol", "enroll", "是", "有", "選", "選修", "修讀", "參加", "報讀",
})


def _strip_math_option_prefix(raw_val: Any) -> str:
    s = re.sub(r"\s+", " ", _clean_str(raw_val).replace("\u3000", " ")).strip()
    if not s:
        return ""
    stripped = _MATH_OPT_PREFIX_RE.sub("", s, count=1).strip()
    return stripped or s


def is_explicit_math_none(raw_val: Any) -> bool:
    """Return True when a non-empty value explicitly means Core Math / neither M1 nor M2."""
    raw_s = re.sub(r"\s+", " ", _clean_str(raw_val).replace("\u3000", " ")).strip()
    if not raw_s:
        return False
    stripped = _strip_math_option_prefix(raw_s)
    for cand in (raw_s, stripped):
        cl = cand.lower()
        if cl in _MATH_MOD_NONE_EXACT and cl != "":
            return True
        if _MATH_MOD_DUAL_NEG_RE.search(cand):
            return True
        if _MATH_MOD_NEG_LEAD_RE.match(cand):
            # Guard against affirmative dual negation edge case like "Not M1, M2 only" (handled below)
            return True
        if _MATH_LEAD_NO_M1_RE.match(cand) and not _MATH_M2_TOKEN_RE.search(cand):
            return True
        if _MATH_LEAD_NO_M2_RE.match(cand) and not _MATH_M1_TOKEN_RE.search(cand):
            return True
    return False


def _detect_single_math_module_col(raw_header: str) -> str | None:
    """Return 'M1' or 'M2' when a choice-sheet column tracks one extended module (e.g. '[M1]', 'M2')."""
    s = _clean_str(raw_header)
    if not s:
        return None
    hn = _norm_header(s)
    if (
        _ROSTER_WEIGHT_TAG_RE.search(s)
        or _ROSTER_MARK_SUFFIX_RE.search(hn)
        or ORDER_SUFFIX_RE.search(s)
        or "appeal" in hn
        or hn in MATH_STATUS_HEADERS
        or hn in MATH_ORDER_COL_HEADERS
    ):
        return None
    m_br = BRACKET_SUBJ_RE.search(s)
    if m_br:
        inner = m_br.group(1).strip()
        if inner and not inner.isdigit() and inner.upper() != "F":
            has_m1 = bool(_MATH_M1_TOKEN_RE.search(inner))
            has_m2 = bool(_MATH_M2_TOKEN_RE.search(inner))
            if has_m1 and not has_m2:
                return "M1"
            if has_m2 and not has_m1:
                return "M2"
            return None
    has_m1 = bool(_MATH_M1_TOKEN_RE.search(s))
    has_m2 = bool(_MATH_M2_TOKEN_RE.search(s))
    if has_m1 and not has_m2:
        return "M1"
    if has_m2 and not has_m1:
        return "M2"
    return None


def _detect_math_pref_slot_header(raw_header: str) -> str | None:
    """Return 'math_1st' or 'math_backup' for two-column M1/M2 preference headers (incl. Google Form brackets)."""
    s = _clean_str(raw_header)
    hn = _norm_header(s)
    if not hn:
        return None
    if hn in MATH_1ST_HEADERS:
        return "math_1st"
    if hn in MATH_BACKUP_HEADERS:
        return "math_backup"
    if (
        _ROSTER_WEIGHT_TAG_RE.search(s)
        or _ROSTER_MARK_SUFFIX_RE.search(hn)
        or ORDER_SUFFIX_RE.search(s)
        or "appeal" in hn
    ):
        return None
    has_math_ctx = (
        "m1/m2" in hn
        or "m1 / m2" in hn
        or "m1 or m2" in hn
        or "extended part" in hn
        or "extended module" in hn
        or "數學延伸" in s
        or ("math" in hn and ("module" in hn or "extended" in hn or "m1" in hn or "m2" in hn))
        or (bool(_MATH_M1_TOKEN_RE.search(s)) and bool(_MATH_M2_TOKEN_RE.search(s)))
    )
    if not has_math_ctx:
        return None
    m_br = BRACKET_SUBJ_RE.search(s)
    slot_text = _norm_header(m_br.group(1)) if m_br else hn
    is_1st = bool(re.search(r"(?:\b(?:1st|first|primary)(?:\s+(?:choice|pref(?:erence)?))?\b|\bchoice\s*1\b|首選|第一志願|第一選擇)", slot_text, re.IGNORECASE))
    is_2nd = bool(re.search(r"(?:\b(?:2nd|second|backup|alt(?:ernative)?|fallback)(?:\s+(?:choice|pref(?:erence)?))?\b|\bchoice\s*2\b|次選|後備|備選|第二志願|第二選擇)", slot_text, re.IGNORECASE))
    if is_1st and not is_2nd:
        return "math_1st"
    if is_2nd and not is_1st:
        return "math_backup"
    return None


def _parse_single_module_col_cell(val: Any) -> tuple[str, int]:
    """Interpret one cell under a dedicated [M1] or [M2] column.

    Returns ('rank', r), ('yes', 1), or ('none', 0).
    """
    if val is None:
        return ("none", 0)
    if isinstance(val, bool):
        return ("yes", 1) if val else ("none", 0)
    s = _clean_str(val)
    if not s:
        return ("none", 0)
    if is_explicit_math_none(s):
        return ("none", 0)
    rv = parse_rank_value(s)
    if rv is not None:
        return ("rank", rv)
    stripped = _strip_math_option_prefix(s)
    low = stripped.lower()
    if low in _MATH_YES_TOKENS:
        return ("yes", 1)
    if re.search(r"(?:\b(?:1st|first|primary)\b|首選|第一志願|第一選擇)", low, re.IGNORECASE):
        return ("rank", 1)
    if re.search(r"(?:\b(?:2nd|second|backup|alt(?:ernative)?|fallback)\b|次選|後備|備選|第二志願|第二選擇)", low, re.IGNORECASE):
        return ("rank", 2)
    m_ord = re.search(r"\b(\d+)\s*(?:st|nd|rd|th)\b", low, re.IGNORECASE)
    if m_ord:
        return ("rank", int(m_ord.group(1)))
    if _MATH_M1_TOKEN_RE.search(stripped) or _MATH_M2_TOKEN_RE.search(stripped):
        return ("yes", 1)
    return ("none", 0)


def _combine_separate_m1_m2_cells(m1_val: Any, m2_val: Any) -> str:
    """Combine dedicated [M1] and [M2] ranking/selection columns into canonical choice."""
    k1, v1 = _parse_single_module_col_cell(m1_val)
    k2, v2 = _parse_single_module_col_cell(m2_val)
    if k1 == "none" and k2 == "none":
        return ""
    if k1 != "none" and k2 == "none":
        return "M1"
    if k2 != "none" and k1 == "none":
        return "M2"
    if k1 == "rank" and k2 == "rank":
        return "M2>M1" if v2 < v1 else "M1>M2"
    if k1 == "rank" and k2 == "yes":
        return "M2>M1" if v1 >= 2 else "M1>M2"
    if k2 == "rank" and k1 == "yes":
        return "M1>M2" if v2 >= 2 else "M2>M1"
    return "M1>M2"


def _is_math_module_header(raw_header: str) -> bool:
    """Return True when a column header represents Math Extended Part (M1/M2) choice, never marks."""
    s = _clean_str(raw_header)
    hn = _norm_header(s)
    if not hn:
        return False
    if hn in MATH_MODULE_HEADERS or hn in MATH_CHOICE_HEADERS:
        return True
    if (
        _ROSTER_WEIGHT_TAG_RE.search(s)
        or _ROSTER_MARK_SUFFIX_RE.search(hn)
        or ORDER_SUFFIX_RE.search(s)
        or _MATH_PAREN_EXT_MARK_RE.match(s)
        or "appeal" in hn
    ):
        return False
    if (
        hn in MATH_1ST_HEADERS
        or hn in MATH_BACKUP_HEADERS
        or hn in MATH_STATUS_HEADERS
        or hn in MATH_ORDER_COL_HEADERS
    ):
        return False
    if _detect_single_math_module_col(s) is not None:
        return False
    if _detect_math_pref_slot_header(s) is not None:
        return False
    if (
        "m1/m2" in hn
        or "m1 / m2" in hn
        or "m1 or m2" in hn
        or "m1 & m2" in hn
        or "m1 and m2" in hn
        or "extended part" in hn
        or "extended module" in hn
        or "數學延伸" in s
    ):
        return True
    if _MATH_M1_TOKEN_RE.search(s) and _MATH_M2_TOKEN_RE.search(s):
        return True
    return ("math" in hn) and (
        "module" in hn
        or ("extended" in hn and ("m1" in hn or "m2" in hn or "choice" in hn or "prefer" in hn or "take" in hn))
    )


def _is_math_order_header(raw_header: str) -> str | None:
    """Return 'Math', 'M1', or 'M2' when a matrix/list order column carries Math priority marks/ranks."""
    s = _clean_str(raw_header)
    if not s:
        return None
    if _is_math_module_header(s):
        return None
    base = WEIGHT_TAG_RE.sub("", s).strip()
    base = ORDER_SUFFIX_RE.sub("", base).strip()
    base = re.sub(r"\s*\((?:total|overall|core|compulsory|extended)\)\s*$", "", base, flags=re.IGNORECASE).strip()
    bn = re.sub(r"[\s._\-]+", " ", base).strip().lower()
    if bn in {"math", "maths", "mathematics", "core math", "core maths", "core mathematics", "m1/m2", "m1 / m2", "math m1/m2", "math ext"}:
        return MATH_ORDER_KEY
    if bn in {"m1", "math m1", "maths m1", "module 1", "math module 1"}:
        return "M1"
    if bn in {"m2", "math m2", "maths m2", "module 2", "math module 2"}:
        return "M2"
    return None


def normalize_math_module_cap(raw_val: Any, default: int = DEFAULT_MATH_MODULE_CAP) -> int:
    """Parse and validate a non-negative M1/M2 capacity integer (0 = not offered / closed)."""
    if raw_val is None or (isinstance(raw_val, str) and not raw_val.strip()):
        return int(default)
    if isinstance(raw_val, bool):
        raise ValueError("Math module capacity must be a non-negative integer (0 = not offered).")
    if isinstance(raw_val, (int, float)):
        if math.isnan(raw_val) or math.isinf(raw_val) or not float(raw_val).is_integer():
            raise ValueError(f"Math module capacity must be a whole number (got {raw_val!r}).")
        val = int(raw_val)
    else:
        s = _clean_str(raw_val)
        try:
            fv = float(s)
        except ValueError as exc:
            raise ValueError(f"Math module capacity must be a whole number (got {raw_val!r}).") from exc
        if not fv.is_integer():
            raise ValueError(f"Math module capacity must be a whole number (got {raw_val!r}).")
        val = int(fv)
    if val < 0 or val > 500:
        raise ValueError(f"Math module capacity must be between 0 and 500 (got {val}).")
    return val


def _extract_single_math_mod(raw_val: Any) -> str:
    s = _clean_str(raw_val)
    if not s or is_explicit_math_none(s):
        return ""
    stripped = _strip_math_option_prefix(s)
    m1 = _MATH_M1_TOKEN_RE.search(stripped)
    m2 = _MATH_M2_TOKEN_RE.search(stripped)
    if m1 and not m2:
        return "M1"
    if m2 and not m1:
        return "M2"
    if m1 and m2:
        gt12 = bool(_MATH_GT_M1_M2_RE.search(stripped))
        gt21 = bool(_MATH_GT_M2_M1_RE.search(stripped))
        if gt21 and not gt12:
            return "M2"
        if gt12 and not gt21:
            return "M1"
        f2 = bool(_MATH_FIRST_M2_RE.search(stripped) or _MATH_BACKUP_M1_RE.search(stripped))
        f1 = bool(_MATH_FIRST_M1_RE.search(stripped) or _MATH_BACKUP_M2_RE.search(stripped))
        if f2 and not f1:
            return "M2"
        if f1 and not f2:
            return "M1"
        p2 = bool(_MATH_PREFER_M2_RE.search(stripped))
        p1 = bool(_MATH_PREFER_M1_RE.search(stripped))
        if p2 and not p1:
            return "M2"
        if p1 and not p2:
            return "M1"
        ex2 = bool(_MATH_EXCL_M2_RE.search(stripped))
        ex1 = bool(_MATH_EXCL_M1_RE.search(stripped))
        if ex2 and not ex1:
            return "M1"
        if ex1 and not ex2:
            return "M2"
        return "M1" if m1.start() < m2.start() else "M2"
    return ""


def normalize_math_module_choice(raw_val: Any, backup_val: Any = None) -> str:
    """Normalize any single- or two-column M1/M2 choice to '', 'M1', 'M2', 'M1>M2', or 'M2>M1'."""
    if backup_val is not None and _clean_str(backup_val) != "":
        first = _extract_single_math_mod(raw_val)
        second = _extract_single_math_mod(backup_val)
        if first and second and first != second:
            return f"{first}>{second}"
        if first:
            return first
        if second:
            return second
        return ""

    if isinstance(raw_val, (list, tuple)):
        mods: list[str] = []
        for item in raw_val:
            tok = _extract_single_math_mod(item)
            if tok and tok not in mods:
                mods.append(tok)
        if not mods:
            return ""
        return f"{mods[0]}>{mods[1]}" if len(mods) >= 2 else mods[0]

    s = _clean_str(raw_val)
    if not s or is_explicit_math_none(s):
        return ""
    stripped = _strip_math_option_prefix(s)

    # Exact canonical strings fast path
    compact = re.sub(r"\s+", "", stripped).replace("＞", ">").upper()
    if compact in ("M1", "M2", "M1>M2", "M2>M1"):
        return compact

    # Explicit ranking operator, ordinal/backup, preference, and single-exclusion rules
    has_m1 = _MATH_M1_TOKEN_RE.search(stripped)
    has_m2 = _MATH_M2_TOKEN_RE.search(stripped)

    if has_m1 and has_m2:
        gt12 = bool(_MATH_GT_M1_M2_RE.search(stripped))
        gt21 = bool(_MATH_GT_M2_M1_RE.search(stripped))
        if gt21 and not gt12:
            return "M2>M1"
        if gt12 and not gt21:
            return "M1>M2"
        f2 = bool(_MATH_FIRST_M2_RE.search(stripped) or _MATH_BACKUP_M1_RE.search(stripped))
        f1 = bool(_MATH_FIRST_M1_RE.search(stripped) or _MATH_BACKUP_M2_RE.search(stripped))
        if f2 and not f1:
            return "M2>M1"
        if f1 and not f2:
            return "M1>M2"
        p2 = bool(_MATH_PREFER_M2_RE.search(stripped))
        p1 = bool(_MATH_PREFER_M1_RE.search(stripped))
        if p2 and not p1:
            return "M2>M1"
        if p1 and not p2:
            return "M1>M2"
        ex2 = bool(_MATH_EXCL_M2_RE.search(stripped))
        ex1 = bool(_MATH_EXCL_M1_RE.search(stripped))
        if ex2 and not ex1:
            return "M1"
        if ex1 and not ex2:
            return "M2"
        return "M1>M2" if has_m1.start() < has_m2.start() else "M2>M1"

    if has_m1:
        if _MATH_PREFER_RE.search(stripped) and not _MATH_ONLY_RE.search(stripped):
            return "M1>M2"
        return "M1"
    if has_m2:
        if _MATH_PREFER_RE.search(stripped) and not _MATH_ONLY_RE.search(stripped):
            return "M2>M1"
        return "M2"
    return ""


def parse_math_module_prefs(raw_val: Any, backup_val: Any = None) -> list[str]:
    """Return ordered preference list: [], ['M1'], ['M2'], ['M1', 'M2'], or ['M2', 'M1']."""
    canon = normalize_math_module_choice(raw_val, backup_val=backup_val)
    if canon == "M1":
        return ["M1"]
    if canon == "M2":
        return ["M2"]
    if canon == "M1>M2":
        return ["M1", "M2"]
    if canon == "M2>M1":
        return ["M2", "M1"]
    return []


def normalize_assigned_math_module(raw_val: Any) -> str:
    """Normalize an assigned Mathematics Extended Part module to '', 'M1', or 'M2'."""
    s = _clean_str(raw_val)
    if not s or is_explicit_math_none(s):
        return ""
    stripped = _strip_math_option_prefix(s)
    compact = re.sub(r"\s+", "", stripped).upper()
    if compact in ("M1", "M2"):
        return compact
    # Reject dual preference expressions like 'M1>M2' unless only one module is referenced
    m1 = _MATH_M1_TOKEN_RE.search(stripped)
    m2 = _MATH_M2_TOKEN_RE.search(stripped)
    if m1 and not m2:
        return "M1"
    if m2 and not m1:
        return "M2"
    return ""


def format_math_module_choice_display(choice: str) -> str:
    """Format canonical math_module_choice into crisp sentence-case label without arrows/middle dots."""
    c = normalize_math_module_choice(choice)
    if c == "M1":
        return "M1 only"
    if c == "M2":
        return "M2 only"
    if c == "M1>M2":
        return "1st: M1, backup: M2"
    if c == "M2>M1":
        return "1st: M2, backup: M1"
    return "Core Mathematics"


def summarize_math_demand(
    students: list[dict[str, Any]],
    m1_cap: int = DEFAULT_MATH_MODULE_CAP,
    m2_cap: int = DEFAULT_MATH_MODULE_CAP,
) -> dict[str, Any]:
    """Summarize M1/M2 requested choice distribution across active students."""
    m1_only = m2_only = m1_b2 = m2_b1 = core_only = 0
    for st in students:
        raw = (
            st.get("math_module_choice")
            if st.get("math_module_choice") not in (None, "")
            else (st.get("math_module") if "math_module" in st else st.get("mathModule"))
        )
        c = normalize_math_module_choice(raw)
        if c == "M1":
            m1_only += 1
        elif c == "M2":
            m2_only += 1
        elif c == "M1>M2":
            m1_b2 += 1
        elif c == "M2>M1":
            m2_b1 += 1
        else:
            core_only += 1
    return {
        "m1_only": m1_only,
        "m2_only": m2_only,
        "m1_backup_m2": m1_b2,
        "m2_backup_m1": m2_b1,
        "none": core_only,
        "m1_1st": m1_only + m1_b2,
        "m2_1st": m2_only + m2_b1,
        "m1_backup": m2_b1,
        "m2_backup": m1_b2,
        "total_applicants": m1_only + m2_only + m1_b2 + m2_b1,
        "default_m1_cap": int(m1_cap),
        "default_m2_cap": int(m2_cap),
    }


def normalize_math_appeal(raw_val: Any, current_module: str = "") -> tuple[str, str | None]:
    """Normalize and validate a Stage 2 M1/M2 appeal request against student's Round 1 module."""
    cur = normalize_assigned_math_module(current_module)
    s = _clean_str(raw_val)
    if not s:
        return "", None
    sl = re.sub(r"\s+", " ", s).strip().lower()
    if sl in {"", "none", "no", "no change", "unchanged", "keep", "n/a", "na", "-", "—", "–"}:
        return "", None

    canon_key = re.sub(r"[\s\-]+", "_", sl)
    parsed = ""
    if canon_key in ("add_m1", "join_m1"):
        parsed = "add_m1"
    elif canon_key in ("add_m2", "join_m2"):
        parsed = "add_m2"
    elif canon_key in ("add_m1_b2", "add_m1_backup_m2", "add_m1>m2", "join_m1_b2", "join_m1>m2"):
        parsed = "add_m1_b2"
    elif canon_key in ("add_m2_b1", "add_m2_backup_m1", "add_m2>m1", "join_m2_b1", "join_m2>m1"):
        parsed = "add_m2_b1"
    elif canon_key in ("drop", "drop_m1", "drop_m2", "drop_math", "drop_module", "leave", "withdraw", "core", "core_math", "core_mathematics"):
        if canon_key == "drop_m1" and cur == "M2":
            return "", "Student holds M2 in Round 1, cannot drop M1."
        if canon_key == "drop_m2" and cur == "M1":
            return "", "Student holds M1 in Round 1, cannot drop M2."
        parsed = "drop"
    elif canon_key in ("switch_m1_m2", "switch_m1_to_m2", "m1_to_m2", "m1>m2", "m1->m2", "m1_m2"):
        parsed = "switch_m1_m2"
    elif canon_key in ("switch_m2_m1", "switch_m2_to_m1", "m2_to_m1", "m2>m1", "m2->m1", "m2_m1"):
        parsed = "switch_m2_m1"
    else:
        has_drop_w = bool(re.search(r"\b(?:drop|withdraw|leave|quit|core|compulsory)\b", sl))
        has_switch_w = bool(re.search(r"\b(?:switch|change|move|swap|transfer)\b|->|→|\bto\b", sl))
        has_add_w = bool(re.search(r"\b(?:add|join|enroll|enrol|apply|take)\b", sl))
        has_m1 = _MATH_M1_TOKEN_RE.search(s)
        has_m2 = _MATH_M2_TOKEN_RE.search(s)
        if has_drop_w and not has_switch_w:
            if has_m1 and not has_m2 and cur == "M2":
                return "", "Student holds M2 in Round 1, cannot drop M1."
            if has_m2 and not has_m1 and cur == "M1":
                return "", "Student holds M1 in Round 1, cannot drop M2."
            parsed = "drop"
        elif has_switch_w:
            if has_m1 and has_m2:
                parsed = "switch_m1_m2" if has_m1.start() < has_m2.start() else "switch_m2_m1"
            elif has_m2:
                parsed = "switch_m1_m2"
            elif has_m1:
                parsed = "switch_m2_m1"
            elif cur == "M1":
                parsed = "switch_m1_m2"
            elif cur == "M2":
                parsed = "switch_m2_m1"
        elif has_add_w or (cur == "" and (has_m1 or has_m2)):
            ch = normalize_math_module_choice(s)
            if ch == "M1":
                parsed = "add_m1"
            elif ch == "M2":
                parsed = "add_m2"
            elif ch == "M1>M2":
                parsed = "add_m1_b2"
            elif ch == "M2>M1":
                parsed = "add_m2_b1"
        elif cur == "M1" and has_m2 and not has_m1:
            parsed = "switch_m1_m2"
        elif cur == "M2" and has_m1 and not has_m2:
            parsed = "switch_m2_m1"

    if not parsed:
        return "", f"Unrecognized Math module appeal '{s}'."

    # Validate compatibility against Round 1 assigned module
    if cur == "":
        if parsed == "drop":
            return "", "Student is in Core Mathematics in Round 1 and has no M1/M2 module to drop."
        if parsed in ("switch_m1_m2", "switch_m2_m1"):
            return "", "Student is in Core Mathematics in Round 1; use Add M1 or Add M2 instead of Switch."
    elif cur == "M1":
        if parsed in ("add_m1", "add_m2", "add_m1_b2", "add_m2_b1"):
            return "", "Student already holds M1 in Round 1; use Switch M1 to M2 or Drop M1."
        if parsed == "switch_m2_m1":
            return "", "Student already holds M1 in Round 1."
    elif cur == "M2":
        if parsed in ("add_m1", "add_m2", "add_m1_b2", "add_m2_b1"):
            return "", "Student already holds M2 in Round 1; use Switch M2 to M1 or Drop M2."
        if parsed == "switch_m1_m2":
            return "", "Student already holds M2 in Round 1."

    return parsed, None


def format_math_appeal_display(math_appeal: str, current_module: str = "") -> str:
    """Format canonical Stage 2 math_appeal token into clean human text."""
    cur = normalize_assigned_math_module(current_module)
    if math_appeal == "add_m1":
        return "Add M1"
    if math_appeal == "add_m2":
        return "Add M2"
    if math_appeal == "add_m1_b2":
        return "Add M1 (backup M2)"
    if math_appeal == "add_m2_b1":
        return "Add M2 (backup M1)"
    if math_appeal == "drop":
        return f"Drop {cur}" if cur else "Drop math module"
    if math_appeal == "switch_m1_m2":
        return "Switch M1 to M2"
    if math_appeal == "switch_m2_m1":
        return "Switch M2 to M1"
    return ""


def extract_email_student_id(val: Any) -> str | None:
    """Extract numeric student admission ID from school email (e.g. 's90123@school.edu.hk' -> '90123')."""
    s = _clean_str(val)
    if not s:
        return None
    m = EMAIL_ID_RE.match(s)
    return m.group(1) if m else None


def canonicalize_subject_name(raw_header: str) -> str:
    """Extract Google Form bracketed [Subject] and normalize known subject aliases cleanly."""
    s = _clean_str(raw_header)
    if not s:
        return ""
    m = BRACKET_SUBJ_RE.search(s)
    if m:
        inner = m.group(1).strip()
        # Distinguish Google Form '[Phy]' / '[C.Hist]' from marksheet weights '[100]' / '[F]'
        if inner and not inner.isdigit() and inner.upper() != "F":
            s = inner
    key = re.sub(r"\s+", " ", s).strip().lower()
    if key in CANONICAL_SUBJECT_ALIASES:
        return CANONICAL_SUBJECT_ALIASES[key]
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", key)
    if compact in CANONICAL_SUBJECT_ALIASES:
        return CANONICAL_SUBJECT_ALIASES[compact]
    return s


def is_default_zero_class_subject(subject: str) -> bool:
    """Return True when a subject (including aliases like 'Visual Arts') defaults to 0 classes."""
    return canonicalize_subject_name(subject) in DEFAULT_ZERO_CLASS_SUBJECTS


def _match_subject_to_cohort(header_str: str, subjects: list[str]) -> str | None:
    """Match an allocation-order or marksheet header against cohort subject names and aliases."""
    s = _clean_str(header_str)
    if not s:
        return None
    by_lower = {subj.lower(): subj for subj in subjects}
    by_compact = {re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", subj.lower()): subj for subj in subjects}
    by_canon = {canonicalize_subject_name(subj).lower(): subj for subj in subjects}

    if s.lower() in by_lower:
        return by_lower[s.lower()]

    # Strip trailing Order / Rank / Score / Marks / Priority and weight tags like [100]
    cleaned = ORDER_SUFFIX_RE.sub("", s).strip()
    m_br = BRACKET_SUBJ_RE.search(cleaned)
    if m_br:
        inner = m_br.group(1).strip()
        if inner.isdigit() or inner.upper() == "F":
            cleaned = WEIGHT_TAG_RE.sub("", cleaned).strip()
        else:
            cleaned = inner

    low = re.sub(r"\s+", " ", cleaned).strip().lower()
    if low in by_lower:
        return by_lower[low]
    comp = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", low)
    if comp in by_compact:
        return by_compact[comp]
    canon = canonicalize_subject_name(cleaned).lower()
    if canon in by_canon:
        return by_canon[canon]
    return None


def _parse_timestamp_sort_key(val: Any) -> tuple[int, float]:
    """Parse Google Form or ISO timestamp string into (1, epoch_seconds), or (0, 0.0) if unparseable."""
    s = _clean_str(val)
    if not s:
        return (0, 0.0)
    # Collapse internal spaces
    s_norm = re.sub(r"\s+", " ", s).strip()
    try:
        dt = datetime.fromisoformat(s_norm.replace("Z", "+00:00"))
        return (1, dt.timestamp())
    except ValueError:
        pass
    for fmt in (
        "%m/%d/%Y %H:%M:%S",
        "%m/%d/%Y %H:%M",
        "%m/%d/%Y %I:%M:%S %p",
        "%m/%d/%Y %I:%M %p",
        "%Y/%m/%d %H:%M:%S",
        "%Y/%m/%d %H:%M",
        "%Y-%m-%d %H:%M:%S",
        "%Y-%m-%d %H:%M",
        "%d/%m/%Y %H:%M:%S",
        "%d/%m/%Y %H:%M",
        "%d-%m-%Y %H:%M:%S",
        "%d-%m-%Y %H:%M",
    ):
        try:
            dt = datetime.strptime(s_norm, fmt)
            return (1, dt.timestamp())
        except ValueError:
            continue
    return (0, 0.0)


def _is_f4_class_name(cls_val: str) -> bool:
    """Return True if a class code represents an F4/S4 repeater class (e.g. '4H', '4K', 'F4A')."""
    s = _clean_str(cls_val)
    return bool(s and F4_CLASS_RE.match(s))


def _classify_student_status(
    cls_val: str,
    status_header: str,
    status_val: Any,
    tier_header: str,
    tier_val: Any,
) -> tuple[bool, str, int, int | None]:
    """Return (excluded, exclude_reason, priority_tier, priority_rank) from row status/tier/class."""
    excluded = False
    exclude_reason = ""
    priority_tier = 2
    priority_rank: int | None = None

    st_str = re.sub(r"\s+", " ", _clean_str(status_val)).strip()
    st_low = st_str.lower()
    st_hdr_low = _norm_header(status_header)
    tr_str = re.sub(r"\s+", " ", _clean_str(tier_val)).strip()
    tr_low = tr_str.lower()
    tr_hdr_low = _norm_header(tier_header)

    if st_low:
        if st_low in EXCLUDED_STATUS_TOKENS or (
            st_hdr_low in {"exclude", "excluded"} and st_low in {"yes", "y", "true", "1"}
        ):
            excluded = True
            exclude_reason = f"Marked {st_str}" if st_low not in {"yes", "y", "true", "1"} else "Marked Excluded"
        elif st_low in F4_STATUS_TOKENS or (
            "f4" in st_low and ("repeat" in st_low or "priority" in st_low)
        ):
            priority_tier = 1

    explicit_regular_tier = False
    if tr_low:
        if tr_hdr_low in {"priority_rank", "priority rank"}:
            pr = parse_rank_value(tr_str)
            if pr is not None:
                priority_tier = 1
                priority_rank = pr
        elif tr_low in F4_STATUS_TOKENS or tr_low in {"yes", "y", "true"}:
            priority_tier = 1
        elif tr_low in {"2", "tier 2", "tier2", "f3", "s3", "regular", "normal", "standard", "no", "false"}:
            explicit_regular_tier = True
            priority_tier = 2

    if not excluded and not explicit_regular_tier and priority_tier != 1 and _is_f4_class_name(cls_val):
        priority_tier = 1

    return excluded, exclude_reason, priority_tier, priority_rank


def _header_external_kind(col_header: str) -> str | None:
    """Detect whether a long Google Form question header asks about a 3rd or 4th elective subject."""
    hn = _norm_header(col_header)
    if not hn:
        return None
    if "elective" in hn or "subject" in hn:
        # Exclude Category C language interest or F5/F6 ApL interest questions
        if "category c" in hn or "applied learning" in hn:
            return None
        if EXT_4TH_RE.search(hn):
            return "4th"
        if EXT_3RD_RE.search(hn):
            return "3rd"
    return None


def _parse_external_cell(col_header: str, cell_val: Any) -> tuple[str | None, str | None]:
    """Classify an external-elective cell as ('3rd', label), ('4th', label), or (None, None)."""
    text = _clean_str(cell_val)
    if not text:
        return None, None
    low = text.lower()
    if low in {"no", "none", "n/a", "na", "-", "--", "false", "0", "nil"} or low.startswith(("no,", "no ")):
        return None, None

    kind: str | None = None
    if EXT_3RD_RE.search(low):
        kind = "3rd"
    elif EXT_4TH_RE.search(low):
        kind = "4th"
    else:
        hdr_kind = _header_external_kind(col_header)
        if hdr_kind is not None:
            kind = hdr_kind
        else:
            return None, None

    hn = _norm_header(col_header)
    is_long_prompt = len(col_header.strip()) > 28 or "?" in col_header
    label = col_header.strip()
    if hn in GENERIC_EXTERNAL_HEADERS or is_long_prompt:
        cleaned = re.sub(r"^\s*yes\s*,?\s*", "", text, flags=re.IGNORECASE).strip()
        m = EXT_GENERIC_SUBJ_RE.match(cleaned)
        if m:
            cand = m.group(1).strip(" ,:-()")
            if cand and cand.lower() not in {"yes", "y", "true", "as", "a", "an", "the", "elective", "subject", "external"}:
                label = cand
        elif cleaned and cleaned.lower() not in {"yes", "y", "true"}:
            label = cleaned
        else:
            # Concise fallback label if student answered plain 'Yes' to a long prompt
            label = "4th Elective" if kind == "4th" else "External 3rd"
    return kind, label


def _detect_columns(
    grid: list[list[Any]],
) -> tuple[int, dict[str, int], list[tuple[int, str]], list[tuple[int, str]]]:
    """Find header row, identity column indices, in-school subject cols, and external-elective cols."""
    header_idx = -1
    for r_idx, row in enumerate(grid[:15]):
        non_empty = [c for c in row if _clean_str(c)]
        if len(non_empty) >= 3:
            header_idx = r_idx
            break
    if header_idx == -1:
        raise ValueError("No header row with at least 3 columns was found.")

    header_row = grid[header_idx]
    id_cols: dict[str, int] = {}
    candidate_cols: list[tuple[int, str]] = []

    for c_idx, raw_h in enumerate(header_row):
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)
        single_math_mod = _detect_single_math_module_col(h_str)
        math_slot = _detect_math_pref_slot_header(h_str)
        if hn in CLASS_HEADERS and "class" not in id_cols:
            id_cols["class"] = c_idx
        elif hn in NUM_HEADERS and "num" not in id_cols:
            id_cols["num"] = c_idx
        elif hn in ID_HEADERS and "id" not in id_cols:
            id_cols["id"] = c_idx
        elif hn in EMAIL_HEADERS and "email" not in id_cols:
            id_cols["email"] = c_idx
        elif hn in TIMESTAMP_HEADERS and "timestamp" not in id_cols:
            id_cols["timestamp"] = c_idx
        elif hn in STATUS_HEADERS and "status" not in id_cols:
            id_cols["status"] = c_idx
        elif hn in PRIORITY_TIER_HEADERS and "priority_tier" not in id_cols:
            id_cols["priority_tier"] = c_idx
        elif hn in NAME_HEADERS and "name" not in id_cols:
            id_cols["name"] = c_idx
        elif hn in CHI_NAME_HEADERS and "chi_name" not in id_cols:
            id_cols["chi_name"] = c_idx
        elif hn in ELECTIVE_COUNT_HEADERS and "in_school_count" not in id_cols:
            id_cols["in_school_count"] = c_idx
        elif single_math_mod == "M1":
            id_cols.setdefault("math_m1_col", c_idx)
        elif single_math_mod == "M2":
            id_cols.setdefault("math_m2_col", c_idx)
        elif math_slot == "math_1st":
            id_cols.setdefault("math_1st", c_idx)
        elif math_slot == "math_backup":
            id_cols.setdefault("math_backup", c_idx)
        elif hn in MATH_CHOICE_HEADERS:
            id_cols.setdefault("math_choice", c_idx)
        elif _is_math_module_header(h_str):
            id_cols.setdefault("math_module", c_idx)
        elif hn in MATH_STATUS_HEADERS or hn in MATH_ORDER_COL_HEADERS:
            continue
        elif hn in IGNORED_HEADERS:
            continue
        else:
            candidate_cols.append((c_idx, h_str))

    # Filter candidate columns into in-school preference-rank subject columns vs external-elective columns
    data_rows = [
        row
        for row in grid[header_idx + 1 :]
        if row and any(c is not None and _clean_str(c) != "" for c in row)
    ]
    n_data_rows = len(data_rows)
    subject_cols: list[tuple[int, str]] = []
    external_cols: list[tuple[int, str]] = []

    for c_idx, h_str in candidate_cols:
        non_empty = 0
        rank_like = 0
        ext_like = 0
        rank_vals: set[int] = set()
        for row in data_rows:
            if c_idx >= len(row):
                continue
            val = row[c_idx]
            if val is None or _clean_str(val) == "":
                continue
            non_empty += 1
            rv = parse_rank_value(val)
            if rv is not None and 1 <= rv <= max(30, len(candidate_cols) + 5):
                rank_like += 1
                rank_vals.add(rv)
            if _parse_external_cell(h_str, val)[0] is not None:
                ext_like += 1

        hn = _norm_header(h_str)
        hdr_ext = _header_external_kind(h_str)
        fill_rate = (non_empty / n_data_rows) if n_data_rows > 0 else 0.0
        is_sparse_external = (
            (n_data_rows >= 3 and fill_rate < 0.5)
            or (
                n_data_rows >= 2
                and hn in EXTERNAL_SUBJECT_HINTS
                and non_empty < n_data_rows
                and bool(rank_vals)
                and rank_vals.issubset({3, 4, 5})
            )
        )
        if non_empty > 0 and rank_like / non_empty >= 0.5 and not is_sparse_external and hdr_ext is None:
            canon_subj = canonicalize_subject_name(h_str)
            subject_cols.append((c_idx, canon_subj))
        elif ext_like > 0 or hn in EXTERNAL_SUBJECT_HINTS or hdr_ext is not None:
            external_cols.append((c_idx, h_str))

    if len(subject_cols) < 2:
        raise ValueError(
            "Could not detect at least 2 subject preference columns containing ranks (e.g. 1st, 2nd, 3rd or 1, 2, 3)."
        )
    return header_idx, id_cols, subject_cols, external_cols


def suggest_subject_config(
    subjects: list[str],
    demand: dict[str, dict[str, int]],
    n_blocks: int = 3,
    default_cap: int = 32,
) -> list[dict[str, Any]]:
    """Suggest sensible initial min/max classes and caps from subject top-K demand.

    VA (Visual Arts) defaults to 0 classes (unoffered in-school) while staying
    present as an editable row so a teacher can still enable it explicitly.
    """
    top_key = f"top_{n_blocks}"
    threshold = max(2, int(default_cap * 0.22))
    default_zero = {s for s in subjects if is_default_zero_class_subject(s)}
    # Cap automatic 0..1 ranges to at most 2 lowest-demand subjects so small cohorts never explode combinations
    low_demand = sorted(
        (demand.get(s, {}).get(top_key, demand.get(s, {}).get("top_3", 0)), s)
        for s in subjects
        if s not in default_zero
        and demand.get(s, {}).get(top_key, demand.get(s, {}).get("top_3", 0)) <= threshold
    )
    flexible_subjs = {s for _, s in low_demand[:2]}

    configs: list[dict[str, Any]] = []
    for subj in subjects:
        d = demand.get(subj, {})
        top_demand = d.get(top_key, d.get("top_3", 0))
        if subj in default_zero:
            min_c, max_c = 0, 0
        elif subj in flexible_subjs:
            min_c, max_c = 0, 1
        else:
            est = max(1, min(n_blocks, int(round(top_demand / default_cap))))
            min_c, max_c = est, est
        configs.append(
            {
                "subject": subj,
                "min_classes": min_c,
                "max_classes": max_c,
                "max_class_size": default_cap,
                "block_rule": "spread",
                "allowed_blocks": list(range(n_blocks)),
            }
        )
    return configs


def _is_form_responses_sheet(sheet_name: str, id_cols: dict[str, int]) -> bool:
    """Return True for Google Form response tables (by Timestamp/Email columns or sheet name)."""
    if "timestamp" in id_cols or "email" in id_cols:
        return True
    sn = _norm_header(sheet_name)
    return "form response" in sn or sn in {"responses", "all responses", "raw responses"}


def _extract_row_math_choice(row: list[Any], id_cols: dict[str, int]) -> tuple[str, bool]:
    """Extract canonical M1/M2 choice and whether any math cell on this row was non-empty."""
    def _cell(key: str) -> Any:
        idx = id_cols.get(key)
        return row[idx] if idx is not None and idx < len(row) else None

    if "math_1st" in id_cols or "math_backup" in id_cols:
        raw_1st = _cell("math_1st")
        raw_bak = _cell("math_backup")
        if _clean_str(raw_1st) or _clean_str(raw_bak):
            return normalize_math_module_choice(raw_1st, backup_val=raw_bak), True
    if "math_m1_col" in id_cols or "math_m2_col" in id_cols:
        raw_m1 = _cell("math_m1_col")
        raw_m2 = _cell("math_m2_col")
        if (raw_m1 is not None and (isinstance(raw_m1, bool) or _clean_str(raw_m1))) or (
            raw_m2 is not None and (isinstance(raw_m2, bool) or _clean_str(raw_m2))
        ):
            return _combine_separate_m1_m2_cells(raw_m1, raw_m2), True
    if "math_choice" in id_cols:
        raw_choice = _cell("math_choice")
        if _clean_str(raw_choice):
            return normalize_math_module_choice(raw_choice), True
    if "math_module" in id_cols:
        raw_single = _cell("math_module")
        if _clean_str(raw_single):
            return normalize_math_module_choice(raw_single), True
    return "", False


def _is_newer_form_submission(
    new_ts: tuple[int, float],
    new_seq: int,
    prev_ts: tuple[int, float],
    prev_seq: int,
) -> bool:
    if new_ts[0] == 1 and prev_ts[0] == 1:
        return (new_ts[1], new_seq) >= (prev_ts[1], prev_seq)
    return new_seq >= prev_seq


def parse_student_choices(data: bytes, filename: str) -> dict[str, Any]:
    """Parse student subject preferences from .numbers, .xlsx, or .csv/.tsv bytes."""
    sheets = read_spreadsheet_sheets(data, filename)
    if not sheets:
        raise ValueError("The uploaded file contains no readable worksheets.")

    students: list[dict[str, Any]] = []
    subjects: list[str] | None = None
    external_col_names: list[str] = []
    seen_ext_cols: set[str] = set()
    validation_issues: list[dict[str, Any]] = []
    skipped_rows: list[dict[str, Any]] = []
    multi_sheet = len(sheets) > 1
    seq_per_class: dict[str, int] = {}
    seen_ids: set[str] = set()
    student_idx_by_id: dict[str, int] = {}
    student_ts_by_id: dict[str, tuple[tuple[int, float], int]] = {}
    student_meta_by_id: dict[str, dict[str, Any]] = {}
    row_seq = 0
    dedup_count = 0

    for sheet_name, grid in sheets:
        if not grid or all(all(c is None or _clean_str(c) == "" for c in row) for row in grid):
            continue
        try:
            header_idx, id_cols, sheet_subj_cols, sheet_ext_cols = _detect_columns(grid)
        except ValueError as exc:
            if multi_sheet:
                validation_issues.append(
                    {"severity": "warning", "sheet": sheet_name, "row": 1, "message": f"Skipped sheet '{sheet_name}': {exc}"}
                )
                continue
            raise

        header_row = grid[header_idx]
        status_hdr_name = _clean_str(header_row[id_cols["status"]]) if "status" in id_cols and id_cols["status"] < len(header_row) else ""
        tier_hdr_name = _clean_str(header_row[id_cols["priority_tier"]]) if "priority_tier" in id_cols and id_cols["priority_tier"] < len(header_row) else ""
        is_form_sheet = _is_form_responses_sheet(sheet_name, id_cols)
        sheet_has_math_col = any(
            k in id_cols for k in ("math_1st", "math_backup", "math_m1_col", "math_m2_col", "math_choice", "math_module")
        )
        sheet_has_ext_cols = bool(sheet_ext_cols)

        for _, ext_h in sheet_ext_cols:
            if ext_h.lower() not in seen_ext_cols:
                seen_ext_cols.add(ext_h.lower())
                external_col_names.append(ext_h)

        sheet_subjects = [name for _, name in sheet_subj_cols]
        if subjects is None:
            subjects = sheet_subjects
        else:
            if [s.lower() for s in sheet_subjects] != [s.lower() for s in subjects]:
                # Align columns by case-insensitive subject name if same set
                if set(s.lower() for s in sheet_subjects) == set(s.lower() for s in subjects):
                    col_by_lower = {name.lower(): c_idx for c_idx, name in sheet_subj_cols}
                    sheet_subj_cols = [(col_by_lower[s.lower()], s) for s in subjects]
                else:
                    raise ValueError(
                        f"Subject headers in sheet '{sheet_name}' ({sheet_subjects}) do not match first sheet ({subjects})."
                    )

        n_subj = len(subjects)
        for r_idx in range(header_idx + 1, len(grid)):
            row = grid[r_idx]
            if not row or all(c is None or _clean_str(c) == "" for c in row):
                continue

            # Check if all subject cells are empty (e.g. summary footer row or blank student)
            raw_subj_vals = [row[c_idx] if c_idx < len(row) else None for c_idx, _ in sheet_subj_cols]
            if all(v is None or _clean_str(v) == "" for v in raw_subj_vals):
                skipped_rows.append({"sheet": sheet_name, "row": r_idx + 1, "reason": "Empty subject rankings"})
                continue

            row_seq += 1
            cls_val = (
                _clean_str(row[id_cols["class"]])
                if "class" in id_cols and id_cols["class"] < len(row) and _clean_str(row[id_cols["class"]])
                else (sheet_name if multi_sheet else "Cohort")
            )
            seq_per_class[cls_val] = seq_per_class.get(cls_val, 0) + 1

            raw_num = row[id_cols["num"]] if "num" in id_cols and id_cols["num"] < len(row) else None
            num_parsed = parse_rank_value(raw_num)
            num_val = num_parsed if num_parsed is not None else seq_per_class[cls_val]

            raw_email = row[id_cols["email"]] if "email" in id_cols and id_cols["email"] < len(row) else None
            email_val = _clean_str(raw_email)
            email_id = extract_email_student_id(email_val)

            raw_id = row[id_cols["id"]] if "id" in id_cols and id_cols["id"] < len(row) else None
            explicit_id = _clean_id(raw_id)
            if explicit_id and "@" in explicit_id:
                extracted = extract_email_student_id(explicit_id)
                if extracted:
                    explicit_id = extracted

            has_real_id = bool(explicit_id or email_id)
            id_str = explicit_id or email_id or f"{cls_val}-{num_val:02d}"

            raw_ts = row[id_cols["timestamp"]] if "timestamp" in id_cols and id_cols["timestamp"] < len(row) else None
            ts_key = _parse_timestamp_sort_key(raw_ts)

            name_val = (
                _clean_str(row[id_cols["name"]])
                if "name" in id_cols and id_cols["name"] < len(row)
                else ""
            )
            chi_val = (
                _clean_str(row[id_cols["chi_name"]])
                if "chi_name" in id_cols and id_cols["chi_name"] < len(row)
                else ""
            )

            # Parse per-student external electives and M1/M2 choice before cross-sheet merge
            external_3rd: list[str] = []
            external_4th: list[str] = []
            for ext_c_idx, ext_h in sheet_ext_cols:
                if ext_c_idx >= len(row):
                    continue
                kind, label = _parse_external_cell(ext_h, row[ext_c_idx])
                if kind == "3rd" and label:
                    if label not in external_3rd:
                        external_3rd.append(label)
                elif kind == "4th" and label:
                    if label not in external_4th:
                        external_4th.append(label)

            math_module_val, row_has_math_raw = _extract_row_math_choice(row, id_cols)

            replacing_idx: int | None = None
            merge_prev_for_curated: dict[str, Any] | None = None
            merge_prev_meta: dict[str, Any] | None = None
            if id_str in seen_ids:
                prev_meta = student_meta_by_id.get(id_str)
                if has_real_id and id_str in student_idx_by_id and prev_meta is not None:
                    prev_idx = student_idx_by_id[id_str]
                    prev_st = students[prev_idx]
                    prev_is_form = bool(prev_meta["is_form"])
                    same_sheet = prev_meta["sheet"] == sheet_name
                    if prev_is_form and is_form_sheet:
                        prev_ts, prev_seq = student_ts_by_id[id_str]
                        dedup_count += 1
                        validation_issues.append(
                            {
                                "severity": "warning",
                                "sheet": sheet_name,
                                "row": r_idx + 1,
                                "student": id_str,
                                "message": f"Duplicate form submission for student ID '{id_str}'; kept latest submission.",
                            }
                        )
                        new_is_newer = _is_newer_form_submission(ts_key, row_seq, prev_ts, prev_seq)
                        if not new_is_newer:
                            if not prev_meta["has_math_col"] and not prev_meta["has_math_raw"] and row_has_math_raw:
                                prev_st["math_module"] = math_module_val
                                prev_st["math_module_choice"] = math_module_val
                                prev_meta["has_math_raw"] = True
                                prev_meta["form_math_raw"] = True
                                prev_meta["form_math_val"] = math_module_val
                            continue
                        if not sheet_has_math_col and not row_has_math_raw and prev_meta["has_math_raw"]:
                            math_module_val = str(prev_st.get("math_module_choice") or "")
                            row_has_math_raw = True
                        replacing_idx = prev_idx
                    elif prev_is_form and not is_form_sheet and not same_sheet:
                        # Curated per-class sheet supersedes earlier Form Responses row; backfill missing fields
                        dedup_count += 1
                        validation_issues.append(
                            {
                                "severity": "warning",
                                "sheet": sheet_name,
                                "row": r_idx + 1,
                                "student": id_str,
                                "message": f"Merged student ID '{id_str}' across '{prev_meta['sheet']}' and '{sheet_name}'; kept '{sheet_name}'.",
                            }
                        )
                        replacing_idx = prev_idx
                        merge_prev_for_curated = prev_st
                        merge_prev_meta = prev_meta
                    elif (not prev_is_form) and is_form_sheet and not same_sheet:
                        # Earlier curated per-class sheet stays primary; backfill missing fields from latest form row
                        dedup_count += 1
                        validation_issues.append(
                            {
                                "severity": "warning",
                                "sheet": sheet_name,
                                "row": r_idx + 1,
                                "student": id_str,
                                "message": f"Merged student ID '{id_str}' across '{prev_meta['sheet']}' and '{sheet_name}'; kept '{prev_meta['sheet']}'.",
                            }
                        )
                        prev_form_ts = prev_meta.get("form_ts")
                        form_is_newer = (
                            prev_form_ts is None
                            or _is_newer_form_submission(ts_key, row_seq, prev_form_ts[0], prev_form_ts[1])
                        )
                        if form_is_newer:
                            prev_meta["form_ts"] = (ts_key, row_seq)
                            if row_has_math_raw:
                                prev_meta["form_math_raw"] = True
                                prev_meta["form_math_val"] = math_module_val
                            elif sheet_has_math_col:
                                prev_meta["form_math_raw"] = False
                                prev_meta["form_math_val"] = ""
                            if not prev_meta["has_math_raw"] and prev_meta["form_math_raw"]:
                                prev_st["math_module"] = prev_meta["form_math_val"]
                                prev_st["math_module_choice"] = prev_meta["form_math_val"]
                            if not prev_st.get("email") and email_val:
                                prev_st["email"] = email_val
                            if not prev_st.get("chi_name") and chi_val:
                                prev_st["chi_name"] = chi_val
                            if not prev_meta["has_ext_cols"] and sheet_has_ext_cols:
                                prev_st["external_3rd"] = list(external_3rd)
                                prev_st["external_4th"] = list(external_4th)
                        continue
                    else:
                        validation_issues.append(
                            {
                                "severity": "warning",
                                "sheet": sheet_name,
                                "row": r_idx + 1,
                                "student": id_str,
                                "message": f"Duplicate student ID '{id_str}'; disambiguated automatically.",
                            }
                        )
                        id_str = f"{id_str}_{r_idx + 1}"
                else:
                    validation_issues.append(
                        {
                            "severity": "warning",
                            "sheet": sheet_name,
                            "row": r_idx + 1,
                            "student": id_str,
                            "message": f"Duplicate student ID '{id_str}'; disambiguated automatically.",
                        }
                    )
                    id_str = f"{id_str}_{r_idx + 1}"
            seen_ids.add(id_str)

            if not name_val and not chi_val:
                name_val = f"Student {id_str}"

            parsed_ranks: list[int | None] = [parse_rank_value(v) for v in raw_subj_vals]
            missing_subjs = [subjects[i] for i, r in enumerate(parsed_ranks) if r is None]
            present_ranks = [r for r in parsed_ranks if r is not None]
            out_of_range = [r for r in present_ranks if r < 1 or r > n_subj]
            dup_ranks = sorted({r for r in present_ranks if present_ranks.count(r) > 1})

            if out_of_range:
                validation_issues.append(
                    {
                        "severity": "error",
                        "sheet": sheet_name,
                        "row": r_idx + 1,
                        "student": f"{cls_val} #{num_val} ({id_str})",
                        "message": f"Rank out of range 1..{n_subj}: {out_of_range}",
                    }
                )
            if dup_ranks:
                validation_issues.append(
                    {
                        "severity": "warning",
                        "sheet": sheet_name,
                        "row": r_idx + 1,
                        "student": f"{cls_val} #{num_val} ({id_str})",
                        "message": f"Duplicate ranks {dup_ranks}; kept as provided.",
                    }
                )
            if missing_subjs:
                severity = "error" if len(present_ranks) < 2 else "warning"
                validation_issues.append(
                    {
                        "severity": severity,
                        "sheet": sheet_name,
                        "row": r_idx + 1,
                        "student": f"{cls_val} #{num_val} ({id_str})",
                        "message": f"Missing rank for {', '.join(missing_subjs)}; assigned lowest priority ({n_subj}).",
                    }
                )

            final_ranks = [min(max(r, 1), n_subj) if r is not None else n_subj for r in parsed_ranks]

            # Preserve integer ID when purely numeric for compatibility with Form A exports
            id_out: int | str = int(id_str) if id_str.isdigit() else id_str

            in_school_override: int | None = None
            if "in_school_count" in id_cols and id_cols["in_school_count"] < len(row):
                raw_cnt = parse_rank_value(row[id_cols["in_school_count"]])
                if raw_cnt is not None and raw_cnt >= 1:
                    in_school_override = raw_cnt

            raw_status = row[id_cols["status"]] if "status" in id_cols and id_cols["status"] < len(row) else None
            raw_tier = row[id_cols["priority_tier"]] if "priority_tier" in id_cols and id_cols["priority_tier"] < len(row) else None
            is_excluded, excl_reason, priority_tier, priority_rank = _classify_student_status(
                cls_val, status_hdr_name, raw_status, tier_hdr_name, raw_tier
            )

            if merge_prev_for_curated is not None and merge_prev_meta is not None:
                if not row_has_math_raw and merge_prev_meta.get("form_math_raw"):
                    math_module_val = str(merge_prev_meta.get("form_math_val") or "")
                if not email_val and merge_prev_for_curated.get("email"):
                    email_val = str(merge_prev_for_curated["email"])
                if not chi_val and merge_prev_for_curated.get("chi_name"):
                    chi_val = str(merge_prev_for_curated["chi_name"])
                if not sheet_has_ext_cols and merge_prev_meta.get("has_ext_cols"):
                    external_3rd = list(merge_prev_for_curated.get("external_3rd") or [])
                    external_4th = list(merge_prev_for_curated.get("external_4th") or [])

            student_obj: dict[str, Any] = {
                "class": cls_val,
                "num": num_val,
                "id": id_out,
                "id_str": id_str,
                "name": name_val,
                "chi_name": chi_val,
                "ranks": final_ranks,
                "external_3rd": external_3rd,
                "external_4th": external_4th,
                "in_school_electives": in_school_override,
                "math_module": math_module_val,
                "math_module_choice": math_module_val,
                "email": email_val,
                "excluded": is_excluded,
                "exclude_reason": excl_reason,
                "priority_tier": priority_tier,
                "is_f4_repeater": priority_tier == 1,
                "priority_rank": priority_rank,
                "has_explicit_id": has_real_id,
            }

            if replacing_idx is not None:
                students[replacing_idx] = student_obj
                if is_form_sheet:
                    student_ts_by_id[id_str] = (ts_key, row_seq)
                    student_meta_by_id[id_str] = {
                        "sheet": sheet_name,
                        "is_form": True,
                        "has_math_col": sheet_has_math_col,
                        "has_math_raw": row_has_math_raw,
                        "has_ext_cols": sheet_has_ext_cols,
                        "form_ts": (ts_key, row_seq),
                        "form_math_raw": row_has_math_raw,
                        "form_math_val": math_module_val,
                    }
                elif merge_prev_meta is not None:
                    student_meta_by_id[id_str] = {
                        "sheet": sheet_name,
                        "is_form": False,
                        "has_math_col": sheet_has_math_col,
                        "has_math_raw": row_has_math_raw,
                        "has_ext_cols": sheet_has_ext_cols,
                        "form_ts": merge_prev_meta.get("form_ts"),
                        "form_math_raw": bool(merge_prev_meta.get("form_math_raw")),
                        "form_math_val": str(merge_prev_meta.get("form_math_val") or ""),
                    }
            else:
                student_idx_by_id[id_str] = len(students)
                student_ts_by_id[id_str] = (ts_key, row_seq)
                student_meta_by_id[id_str] = {
                    "sheet": sheet_name,
                    "is_form": is_form_sheet,
                    "has_math_col": sheet_has_math_col,
                    "has_math_raw": row_has_math_raw,
                    "has_ext_cols": sheet_has_ext_cols,
                    "form_ts": (ts_key, row_seq) if is_form_sheet else None,
                    "form_math_raw": row_has_math_raw if is_form_sheet else False,
                    "form_math_val": math_module_val if is_form_sheet else "",
                }
                students.append(student_obj)

    if not students or not subjects:
        raise ValueError("No valid student rows were found in the uploaded file.")

    # Compute class counts and ordering after deduplication
    class_counts: dict[str, int] = {}
    class_order: list[str] = []
    excluded_candidates: list[dict[str, Any]] = []
    f4_repeaters: list[dict[str, Any]] = []
    for st in students:
        cls_val = st["class"]
        if cls_val not in class_counts:
            class_counts[cls_val] = 0
            class_order.append(cls_val)
        class_counts[cls_val] += 1
        if st.get("excluded"):
            excluded_candidates.append(
                {
                    "id": st["id"],
                    "id_str": st["id_str"],
                    "class": st["class"],
                    "num": st["num"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "reason": st.get("exclude_reason") or "Marked Excluded",
                }
            )
        if st.get("is_f4_repeater") and not st.get("excluded"):
            f4_repeaters.append(st)

    # Compute live demand summary per subject (excluding explicitly marked F3 repeaters/leavers)
    active_for_stats = [st for st in students if not st.get("excluded")] or students
    n_subj = len(subjects)
    demand: dict[str, dict[str, int]] = {}
    for s_idx, subj in enumerate(subjects):
        by_rank: dict[str, int] = {}
        for r in range(1, n_subj + 1):
            by_rank[str(r)] = sum(1 for st in active_for_stats if st["ranks"][s_idx] == r)
        entry: dict[str, int] = {
            "1st": by_rank.get("1", 0),
            "2nd": by_rank.get("2", 0),
            "3rd": by_rank.get("3", 0),
            "4th": by_rank.get("4", 0),
            "5th": by_rank.get("5", 0),
        }
        for k in range(2, min(6, n_subj + 1)):
            # Per-student primary demand: External-3rd students (k_i = k - 1) count r <= k_i only
            entry[f"top_{k}"] = sum(
                1 for st in active_for_stats if st["ranks"][s_idx] <= student_required_electives(st, k)
            )
        entry["by_rank"] = by_rank  # type: ignore[assignment]
        demand[subj] = entry

    # Compute external-elective summary (default 3-block baseline)
    ext_3rd_counts: dict[str, int] = {}
    ext_4th_counts: dict[str, int] = {}
    reduced_load_students = 0
    extra_elective_students = 0
    required_in_school_seats = 0
    for st in active_for_stats:
        k_default = student_required_electives(st, n_blocks=3)
        required_in_school_seats += k_default
        if k_default < 3 or st["external_3rd"]:
            reduced_load_students += 1
        if st["external_4th"]:
            extra_elective_students += 1
        for label in st["external_3rd"]:
            ext_3rd_counts[label] = ext_3rd_counts.get(label, 0) + 1
        for label in st["external_4th"]:
            ext_4th_counts[label] = ext_4th_counts.get(label, 0) + 1

    has_errors = any(item["severity"] == "error" for item in validation_issues)

    return {
        "filename": filename,
        "total_students": len(students),
        "active_students_count": len(active_for_stats),
        "subjects": subjects,
        "classes": class_order,
        "class_counts": class_counts,
        "demand": demand,
        "students": students,
        "excluded_candidates": excluded_candidates,
        "f4_repeaters": f4_repeaters,
        "deduplicated_submissions": dedup_count,
        "required_in_school_seats": required_in_school_seats,
        "reduced_load_students": reduced_load_students,
        "extra_elective_students": extra_elective_students,
        "external_summary": {
            "columns": external_col_names,
            "required_in_school_seats": required_in_school_seats,
            "reduced_load_students": reduced_load_students,
            "extra_elective_students": extra_elective_students,
            "external_3rd_counts": ext_3rd_counts,
            "external_4th_counts": ext_4th_counts,
        },
        "math_demand": summarize_math_demand(active_for_stats),
        "suggested_config": suggest_subject_config(subjects, demand, n_blocks=3, default_cap=32),
        "validation": {
            "valid": not has_errors,
            "error_count": sum(1 for item in validation_issues if item["severity"] == "error"),
            "warning_count": sum(1 for item in validation_issues if item["severity"] == "warning"),
            "issues": validation_issues[:50],
            "skipped_rows": len(skipped_rows),
            "deduplicated_submissions": dedup_count,
            "required_in_school_seats": required_in_school_seats,
            "reduced_load_students": reduced_load_students,
            "extra_elective_students": extra_elective_students,
        },
    }


_ROSTER_SUMMARY_LABELS = frozenset(
    {
        "average",
        "avg",
        "mean",
        "median",
        "sd",
        "std",
        "std dev",
        "standard deviation",
        "highest",
        "lowest",
        "max",
        "min",
        "maximum",
        "minimum",
        "total",
        "grand total",
        "sum",
        "count",
        "pass",
        "pass %",
        "pass rate",
        "fail",
        "fail %",
        "summary",
        "remark",
        "remarks",
        "full mark",
        "full marks",
        "weight",
        "weighting",
    }
)
_ROSTER_WEIGHT_TAG_RE = re.compile(r"\[\s*(?:\d+(?:\.\d+)?|f)\s*\]\s*$", re.IGNORECASE)
_ROSTER_MARK_SUFFIX_RE = re.compile(
    r"(?:^|\b)(?:rank|score|scores|mark|marks|grade|gpa|total|average|avg)\s*$",
    re.IGNORECASE,
)
_ROSTER_REPEATER_HEADERS = frozenset(
    {"repeater", "repeater status", "repeater_status", "f3 repeater", "s3 repeater"}
)
_ROSTER_REPEATER_YES = frozenset({"yes", "y", "true", "1", "r", "rep", "repeater"})
_ROSTER_REPEATER_TOKENS = frozenset({"repeater", "repeat", "repeating", "retaining", "retained"})


def _extract_roster_id_cols(header_row: list[Any]) -> dict[str, int]:
    """Identify student identity columns from a single worksheet header row."""
    id_cols: dict[str, int] = {}
    for c_idx, raw_h in enumerate(header_row):
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)
        if hn in CLASS_HEADERS and "class" not in id_cols:
            id_cols["class"] = c_idx
        elif hn in NUM_HEADERS and "num" not in id_cols:
            id_cols["num"] = c_idx
        elif hn in ID_HEADERS and "id" not in id_cols:
            id_cols["id"] = c_idx
        elif hn in EMAIL_HEADERS and "email" not in id_cols:
            id_cols["email"] = c_idx
        elif hn in STATUS_HEADERS and "status" not in id_cols:
            id_cols["status"] = c_idx
        elif hn in PRIORITY_TIER_HEADERS and "priority_tier" not in id_cols:
            id_cols["priority_tier"] = c_idx
        elif hn in NAME_HEADERS and "name" not in id_cols:
            id_cols["name"] = c_idx
        elif hn in CHI_NAME_HEADERS and "chi_name" not in id_cols:
            id_cols["chi_name"] = c_idx
    return id_cols


def _find_roster_header(grid: list[list[Any]]) -> tuple[int, dict[str, int]] | None:
    """Locate the strongest identity header row within the top 20 rows of a sheet."""
    best_idx = -1
    best_cols: dict[str, int] = {}
    best_score = (0, 0)
    primary_keys = {"id", "email", "name", "chi_name"}
    for r_idx, row in enumerate(grid[:20]):
        if not row:
            continue
        cols = _extract_roster_id_cols(row)
        if not cols:
            continue
        prim_cnt = sum(1 for k in primary_keys if k in cols)
        has_cls_num = "class" in cols and "num" in cols
        if prim_cnt == 0 and not has_cls_num:
            continue
        score = (len(cols), prim_cnt)
        if score > best_score:
            best_score = score
            best_idx = r_idx
            best_cols = cols
    if best_idx == -1:
        return None
    return best_idx, best_cols


def _grid_looks_like_marksheet(grid: list[list[Any]], header_idx: int, id_cols: dict[str, int]) -> bool:
    """Return True if a sheet carries Master Marksheet or exam-score markers."""
    header_row = grid[header_idx]
    if _detect_master_marksheet_columns(header_row)["is_marksheet"]:
        return True

    id_col_indices = set(id_cols.values())
    weight_tag_cols = 0
    mark_suffix_cols = 0
    overall_cols = 0
    non_id_indices: list[int] = []

    for c_idx, raw_h in enumerate(header_row):
        if c_idx in id_col_indices:
            continue
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)
        if (
            hn in TIMESTAMP_HEADERS
            or hn in ELECTIVE_COUNT_HEADERS
            or hn in IGNORED_HEADERS
            or hn in MATH_1ST_HEADERS
            or hn in MATH_BACKUP_HEADERS
            or hn in MATH_STATUS_HEADERS
            or hn in MATH_ORDER_COL_HEADERS
            or _detect_math_pref_slot_header(h_str) is not None
            or _is_math_module_header(h_str)
        ):
            continue
        non_id_indices.append(c_idx)
        if _ROSTER_WEIGHT_TAG_RE.search(h_str):
            weight_tag_cols += 1
        if hn in OVERALL_HEADERS:
            overall_cols += 1
        elif _ROSTER_MARK_SUFFIX_RE.search(hn):
            mark_suffix_cols += 1

    if weight_tag_cols >= 2 or mark_suffix_cols >= 2 or (overall_cols >= 1 and (weight_tag_cols >= 1 or mark_suffix_cols >= 1)):
        return True

    score_like_cols = 0
    sample_rows = grid[header_idx + 1 : header_idx + 41]
    for c_idx in non_id_indices:
        has_score_val = False
        for row in sample_rows:
            if c_idx >= len(row):
                continue
            val = row[c_idx]
            if val is None or _clean_str(val) == "":
                continue
            fv = parse_float_value(val)
            if fv is not None and (abs(fv - round(fv)) > 1e-6 or fv > 30):
                has_score_val = True
                break
        if has_score_val:
            score_like_cols += 1
    return score_like_cols >= 2 or (overall_cols >= 1 and score_like_cols >= 1)


def _sheet_has_valid_choice_ranks(grid: list[list[Any]]) -> bool:
    """Return True if a sheet has >= 2 subject preference rank columns with ranks in 1..M."""
    try:
        header_idx, id_cols, subj_cols, _ = _detect_columns(grid)
    except ValueError:
        return False
    if len(subj_cols) < 2:
        return False
    if _grid_looks_like_marksheet(grid, header_idx, id_cols):
        return False
    header_row = grid[header_idx]
    for c_idx, _ in subj_cols:
        raw_h = _clean_str(header_row[c_idx]) if c_idx < len(header_row) else ""
        hn = _norm_header(raw_h)
        if _ROSTER_WEIGHT_TAG_RE.search(raw_h) or _ROSTER_MARK_SUFFIX_RE.search(hn):
            return False

    m = len(subj_cols)
    total_vals = 0
    in_range_vals = 0
    for row in grid[header_idx + 1 :]:
        if not row:
            continue
        for c_idx, _ in subj_cols:
            if c_idx >= len(row):
                continue
            rv = parse_rank_value(row[c_idx])
            if rv is not None:
                total_vals += 1
                if 1 <= rv <= m:
                    in_range_vals += 1
    return total_vals > 0 and (in_range_vals / total_vals) >= 0.5


def parse_student_roster(data: bytes, filename: str) -> dict[str, Any]:
    """Parse a student namelist, Master Marksheet (marks stripped), or ranked choice file.

    Supports `.numbers`, `.xlsx`, `.csv`, and `.tsv`. When `>= 2` ranked subject
    preference columns are present (and the file is not an exam marksheet), delegates
    to `parse_student_choices` and returns `has_choices=True, roster_only=False`.
    Otherwise extracts ONLY sanitized identity fields (`id_str`, `class_name`,
    `class_no`, `name`, `chi_name`, `email`, plus auto-detected `excluded` flags)
    with all exam marks/scores stripped in memory, returning
    `has_choices=False, roster_only=True`.
    """
    sheets = read_spreadsheet_sheets(data, filename)
    if not sheets:
        raise ValueError("The uploaded file contains no readable worksheets.")

    detected_marksheet = False
    has_choice_sheet = False
    for _, grid in sheets:
        if not grid or all(all(c is None or _clean_str(c) == "" for c in row) for row in grid):
            continue
        hdr_found = _find_roster_header(grid)
        if hdr_found is not None and _grid_looks_like_marksheet(grid, hdr_found[0], hdr_found[1]):
            detected_marksheet = True
        elif _sheet_has_valid_choice_ranks(grid):
            has_choice_sheet = True

    if has_choice_sheet and not detected_marksheet:
        cohort = parse_student_choices(data, filename)
        return {
            **cohort,
            "has_choices": True,
            "roster_only": False,
        }

    # Parse strictly as sanitized identity roster (all marks/scores discarded in memory)
    students: list[dict[str, Any]] = []
    excluded_students: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    skipped_rows = 0
    multi_sheet = len(sheets) > 1
    seq_per_class: dict[str, int] = {}
    seen_ids: set[str] = set()
    usable_sheets = 0

    for sheet_name, grid in sheets:
        if not grid or all(all(c is None or _clean_str(c) == "" for c in row) for row in grid):
            continue
        hdr_found = _find_roster_header(grid)
        if hdr_found is None:
            if multi_sheet:
                warnings.append(
                    {
                        "severity": "warning",
                        "sheet": sheet_name,
                        "row": 1,
                        "message": f"Skipped sheet '{sheet_name}': no student identity columns found.",
                    }
                )
            continue

        usable_sheets += 1
        header_idx, id_cols = hdr_found
        header_row = grid[header_idx]
        status_hdr_name = (
            _clean_str(header_row[id_cols["status"]])
            if "status" in id_cols and id_cols["status"] < len(header_row)
            else ""
        )
        status_hdr_low = _norm_header(status_hdr_name)
        tier_hdr_name = (
            _clean_str(header_row[id_cols["priority_tier"]])
            if "priority_tier" in id_cols and id_cols["priority_tier"] < len(header_row)
            else ""
        )

        for r_idx in range(header_idx + 1, len(grid)):
            row = grid[r_idx]
            if not row or all(c is None or _clean_str(c) == "" for c in row):
                continue

            raw_cls = (
                _clean_str(row[id_cols["class"]])
                if "class" in id_cols and id_cols["class"] < len(row)
                else ""
            )
            raw_num = row[id_cols["num"]] if "num" in id_cols and id_cols["num"] < len(row) else None
            num_parsed = parse_rank_value(raw_num)

            raw_email = (
                _clean_str(row[id_cols["email"]])
                if "email" in id_cols and id_cols["email"] < len(row)
                else ""
            )
            email_val = raw_email.lower() if "@" in raw_email else ""
            email_id = extract_email_student_id(email_val)

            raw_id = row[id_cols["id"]] if "id" in id_cols and id_cols["id"] < len(row) else None
            explicit_id = _clean_id(raw_id)
            if explicit_id and "@" in explicit_id:
                extracted = extract_email_student_id(explicit_id)
                if not email_val:
                    email_val = explicit_id.lower()
                if extracted:
                    explicit_id = extracted

            name_val = (
                _clean_str(row[id_cols["name"]])
                if "name" in id_cols and id_cols["name"] < len(row)
                else ""
            )
            chi_val = (
                _clean_str(row[id_cols["chi_name"]])
                if "chi_name" in id_cols and id_cols["chi_name"] < len(row)
                else ""
            )

            # Skip blank identity rows or marksheet sub-header / summary footer rows
            if not explicit_id and not email_val and not name_val and not chi_val:
                skipped_rows += 1
                continue
            probe_candidates = [
                re.sub(r"[:：]+$", "", candidate.strip().lower())
                for candidate in (raw_cls, name_val, explicit_id, chi_val)
                if candidate and candidate.strip()
            ]
            is_summary_label = any(
                lbl in _ROSTER_SUMMARY_LABELS
                or any(
                    lbl.startswith(f"{pfx} ")
                    for pfx in ("average", "total", "grand total", "full mark", "pass rate", "std dev")
                )
                for lbl in probe_candidates
            )
            if is_summary_label and not email_val and num_parsed is None and (
                not explicit_id or explicit_id.lower() in _ROSTER_SUMMARY_LABELS
            ):
                skipped_rows += 1
                continue

            cls_val = raw_cls or (sheet_name if multi_sheet else "Cohort")
            seq_per_class[cls_val] = seq_per_class.get(cls_val, 0) + 1
            num_val = num_parsed if num_parsed is not None else seq_per_class[cls_val]

            has_real_id = bool(explicit_id or email_id)
            id_str = explicit_id or email_id or f"{cls_val}-{num_val:02d}"
            if id_str in seen_ids:
                if has_real_id:
                    warnings.append(
                        {
                            "severity": "warning",
                            "sheet": sheet_name,
                            "row": r_idx + 1,
                            "student": id_str,
                            "message": f"Duplicate student ID '{id_str}'; kept first row.",
                        }
                    )
                    skipped_rows += 1
                    continue
                id_str = f"{id_str}_{r_idx + 1}"
            seen_ids.add(id_str)

            if not name_val and not chi_val:
                name_val = f"Student {id_str}"

            raw_status = row[id_cols["status"]] if "status" in id_cols and id_cols["status"] < len(row) else None
            raw_tier = row[id_cols["priority_tier"]] if "priority_tier" in id_cols and id_cols["priority_tier"] < len(row) else None
            is_excluded, excl_reason, _, _ = _classify_student_status(
                cls_val, status_hdr_name, raw_status, tier_hdr_name, raw_tier
            )
            if not is_excluded and not _is_f4_class_name(cls_val):
                st_low = re.sub(r"\s+", " ", _clean_str(raw_status)).strip().lower()
                if (status_hdr_low in _ROSTER_REPEATER_HEADERS and st_low in _ROSTER_REPEATER_YES) or (
                    st_low in _ROSTER_REPEATER_TOKENS
                ):
                    is_excluded = True
                    excl_reason = "F3 Repeater"

            id_out: int | str = int(id_str) if id_str.isdigit() else id_str
            student_obj: dict[str, Any] = {
                "id": id_out,
                "id_str": id_str,
                "class": cls_val,
                "class_name": cls_val,
                "num": num_val,
                "class_no": num_val,
                "name": name_val,
                "chi_name": chi_val,
                "email": email_val,
                "excluded": is_excluded,
                "exclude_reason": excl_reason,
            }
            students.append(student_obj)
            if is_excluded:
                excluded_students.append(
                    {
                        "id": id_out,
                        "id_str": id_str,
                        "class": cls_val,
                        "class_name": cls_val,
                        "num": num_val,
                        "class_no": num_val,
                        "name": name_val,
                        "chi_name": chi_val,
                        "reason": excl_reason or "Marked Excluded",
                    }
                )

    if usable_sheets == 0:
        raise ValueError(
            "Could not locate student identity columns (expected headers such as Class, #, ID, Name, or Email)."
        )
    if not students:
        raise ValueError("No valid student rows were found in the uploaded roster file.")

    class_counts: dict[str, int] = {}
    class_order: list[str] = []
    for st in students:
        cls_val = st["class_name"]
        if cls_val not in class_counts:
            class_counts[cls_val] = 0
            class_order.append(cls_val)
        class_counts[cls_val] += 1

    active_count = sum(1 for st in students if not st["excluded"])
    return {
        "filename": filename,
        "has_choices": False,
        "roster_only": True,
        "source_kind": "master_marksheet" if detected_marksheet else "namelist",
        "total_students": len(students),
        "active_students_count": active_count,
        "excluded_count": len(excluded_students),
        "subjects": [],
        "classes": class_order,
        "class_counts": class_counts,
        "students": students,
        "excluded_students": excluded_students,
        "validation": {
            "valid": True,
            "error_count": 0,
            "warning_count": len(warnings),
            "issues": warnings[:50],
            "skipped_rows": skipped_rows,
        },
    }


# ---------------------------------------------------------------------------
# Per-Subject Student Allocation Order Parser (Formats A, B, C, & Master Marksheet)
# ---------------------------------------------------------------------------

OVERALL_HEADERS = {
    "overall", "total", "average", "avg", "omf", "overall_rank", "overall rank",
    "overall_mark", "overall mark", "score", "rank", "average score", "avg score", "grand total",
}

MASTER_MARKSHEET_DIRECT_CANON: dict[str, str] = {
    "physics": "Phy",
    "phy": "Phy",
    "chemistry": "Chem",
    "chem": "Chem",
    "biology": "Bio",
    "bio": "Bio",
    "geography": "Geog",
    "geog": "Geog",
    "geo": "Geog",
    "chinese history": "C.Hist",
    "c hist": "C.Hist",
    "chist": "C.Hist",
    "chis": "C.Hist",
    "chin hist": "C.Hist",
    "history": "Hist",
    "hist": "Hist",
    "visual arts": "VA",
    "visual art": "VA",
    "va": "VA",
}

MASTER_MARKSHEET_FORMULA_DESC: dict[str, str] = {
    "Econ": "ENG + MATH",
    "BAFS": "ENG + MATH",
    "ICT": "4 * CL + ENG + MATH",
    "Phy": "PHY",
    "Chem": "CHEM",
    "Bio": "BIO",
    "Geog": "GEOG",
    "Hist": "HIST",
    "C.Hist": "C.HIST",
    "VA": "VA",
    "Math": "MATH",
}

MASTER_MARKSHEET_DIRECT_TOKENS: dict[str, str] = {
    "Phy": "PHY",
    "Chem": "CHEM",
    "Bio": "BIO",
    "Geog": "GEOG",
    "Hist": "HIST",
    "C.Hist": "C.HIST",
    "VA": "VA",
}

MASTER_MARKSHEET_CANON_ORDER: tuple[str, ...] = (
    "CHIN",
    "ENG",
    "MATH",
    "CL",
    "PHY",
    "CHEM",
    "BIO",
    "GEOG",
    "HIST",
    "C.HIST",
    "VA",
)

MASTER_MARKSHEET_EXTRA_SHORT_ALIASES: dict[str, str] = {
    "physical education": "PE",
    "ethics and religious studies": "ERS",
    "ethics & religious studies": "ERS",
    "religious education": "RE",
    "putonghua": "PTH",
    "integrated science": "IS",
    "life and society": "LS",
    "life & society": "LS",
    "citizenship and social development": "CSD",
    "design and technology": "DT",
    "design & technology": "DT",
    "home economics": "HE",
    "music": "MUSIC",
    "grand total": "TOTAL",
    "overall total": "TOTAL",
    "overall score": "OVERALL",
}

MASTER_MARKSHEET_FUNCTIONS = frozenset({"MAX", "MIN", "AVG"})
MASTER_MARKSHEET_RESERVED_TOKENS = frozenset({"MAX", "MIN", "NONE"})
_MAX_FORMULA_LENGTH = 500
_MAX_FORMULA_DEPTH = 64


def _make_unique_column_token(header: str, used_upper: set[str]) -> str:
    """Derive a clean, unambiguous uppercase identifier token from a spreadsheet header."""
    hn = _norm_header(header)
    base_no_tag = WEIGHT_TAG_RE.sub("", hn).strip()
    base_clean = re.sub(r"[.\(\)]+", " ", base_no_tag)
    base_clean = re.sub(r"\s+", " ", base_clean).strip()

    candidate = MASTER_MARKSHEET_EXTRA_SHORT_ALIASES.get(base_clean, "")
    if not candidate:
        raw_base = WEIGHT_TAG_RE.sub("", header).strip() or header.strip()
        words = re.findall(r"[A-Za-z0-9]+", raw_base)
        if words:
            candidate = "_".join(w.upper() for w in words)
        else:
            candidate = "COL"
    if not candidate[0].isalpha():
        candidate = f"COL_{candidate}"
    candidate = re.sub(r"_+", "_", candidate).strip("_") or "COL"

    if candidate not in used_upper and candidate not in MASTER_MARKSHEET_RESERVED_TOKENS and candidate != "AVG":
        used_upper.add(candidate)
        return candidate
    suffix = 2
    while f"{candidate}_{suffix}" in used_upper or f"{candidate}_{suffix}" in MASTER_MARKSHEET_RESERVED_TOKENS:
        suffix += 1
    tok = f"{candidate}_{suffix}"
    used_upper.add(tok)
    return tok


def _read_balanced_bracket(expr: str, start: int, prefix: str) -> tuple[str, int]:
    """Read a balanced '[...]' column reference starting at `start`, returning (inner_text, next_pos)."""
    depth = 0
    pos = start
    n = len(expr)
    while pos < n:
        ch = expr[pos]
        if ch == "[":
            depth += 1
        elif ch == "]":
            depth -= 1
            if depth == 0:
                inner = expr[start + 1 : pos].strip()
                if not inner:
                    raise ValueError(f"{prefix}Empty column reference '[]' at position {start + 1}.")
                return inner, pos + 1
        pos += 1
    raise ValueError(f"{prefix}Unclosed '[' in column reference starting at position {start + 1}.")


def _tokenize_marksheet_formula(expr: str, prefix: str = "") -> list[tuple[str, str, int]]:
    """Deterministically tokenize a Master Marksheet arithmetic formula without eval/ast."""
    if not isinstance(expr, str):
        raise ValueError(f"{prefix}Formula must be a text string.")
    if len(expr) > _MAX_FORMULA_LENGTH:
        raise ValueError(f"{prefix}Formula exceeds maximum length ({_MAX_FORMULA_LENGTH} characters).")

    tokens: list[tuple[str, str, int]] = []
    pos = 0
    n = len(expr)
    while pos < n:
        ch = expr[pos]
        if ch in " \t\r\n":
            pos += 1
            continue
        if ch == "[":
            inner, next_pos = _read_balanced_bracket(expr, pos, prefix)
            tokens.append(("BRACKET", inner, pos))
            pos = next_pos
            continue
        if ch == "]":
            raise ValueError(f"{prefix}Unexpected ']' at position {pos + 1}.")
        if ch in "+-*/":
            tokens.append(("OP", ch, pos))
            pos += 1
            continue
        if ch == "(":
            tokens.append(("LPAREN", ch, pos))
            pos += 1
            continue
        if ch == ")":
            tokens.append(("RPAREN", ch, pos))
            pos += 1
            continue
        if ch == ",":
            tokens.append(("COMMA", ch, pos))
            pos += 1
            continue
        if ch.isdigit() or (ch == "." and pos + 1 < n and expr[pos + 1].isdigit()):
            start = pos
            dot_count = 0
            while pos < n and (expr[pos].isdigit() or expr[pos] == "."):
                if expr[pos] == ".":
                    dot_count += 1
                    if dot_count > 1:
                        raise ValueError(f"{prefix}Malformed number near position {start + 1}.")
                pos += 1
            raw_num = expr[start:pos]
            if raw_num.endswith("."):
                raise ValueError(f"{prefix}Malformed number '{raw_num}' at position {start + 1}.")
            if pos < n and (expr[pos].isalpha() or expr[pos] == "_"):
                raise ValueError(
                    f"{prefix}Unexpected character '{expr[pos]}' right after number '{raw_num}' at position {pos + 1} (missing '*' operator?)."
                )
            try:
                fv = float(raw_num)
            except ValueError as exc:
                raise ValueError(f"{prefix}Invalid number '{raw_num}' at position {start + 1}.") from exc
            if not math.isfinite(fv):
                raise ValueError(f"{prefix}Number '{raw_num}' is out of range at position {start + 1}.")
            tokens.append(("NUM", raw_num, start))
            continue
        if ch.isascii() and ch.isalpha():
            start = pos
            pos += 1
            while pos < n and expr[pos].isascii() and (expr[pos].isalnum() or expr[pos] in "_."):
                pos += 1
            ident = expr[start:pos]
            if ident.endswith(".") or ".." in ident or "__" in ident or "._" in ident or "_." in ident:
                raise ValueError(f"{prefix}Invalid identifier '{ident}' at position {start + 1}.")
            tokens.append(("IDENT", ident, start))
            continue
        raise ValueError(f"{prefix}Invalid character '{ch}' at position {pos + 1}.")

    tokens.append(("EOF", "", n))
    return tokens


def _lookup_bracket_column(inner: str, col_catalog: dict[str, Any]) -> dict[str, Any] | None:
    low = inner.strip().lower()
    entry = col_catalog["bracket_to_entry"].get(low)
    if entry is not None:
        return entry
    compact = re.sub(r"\s+", " ", low).strip()
    entry = col_catalog["bracket_to_entry"].get(compact)
    if entry is not None:
        return entry
    return col_catalog["bracket_base_to_entry"].get(compact)


def _format_available_tokens(col_catalog: dict[str, Any]) -> str:
    toks = [c["token"] for c in col_catalog.get("available_columns") or []]
    return ", ".join(toks) if toks else "(none detected)"


def _try_eval_const_ast(node: tuple[Any, ...], expr_clean: str, prefix: str) -> tuple[bool, float]:
    """Check all constant sub-expressions for division by zero or overflow at compile time."""
    kind = node[0]
    if kind == "num":
        return True, float(node[1])
    if kind == "col":
        return False, 0.0
    if kind == "unary":
        op, child = node[1], node[2]
        is_c, val = _try_eval_const_ast(child, expr_clean, prefix)
        if not is_c:
            return False, 0.0
        return True, -val if op == "-" else val
    if kind == "bin":
        op, left, right = node[1], node[2], node[3]
        lc, lv = _try_eval_const_ast(left, expr_clean, prefix)
        rc, rv = _try_eval_const_ast(right, expr_clean, prefix)
        if op == "/" and rc and rv == 0.0:
            raise ValueError(f"{prefix}Division by zero in formula '{expr_clean}'.")
        if not (lc and rc):
            return False, 0.0
        if op == "+":
            res = lv + rv
        elif op == "-":
            res = lv - rv
        elif op == "*":
            res = lv * rv
        else:
            res = lv / rv
        if not math.isfinite(res):
            raise ValueError(f"{prefix}Numeric overflow in formula '{expr_clean}'.")
        return True, res
    if kind == "fn":
        fn_name, args = node[1], node[2]
        vals: list[float] = []
        all_c = True
        for arg in args:
            ac, av = _try_eval_const_ast(arg, expr_clean, prefix)
            if ac:
                vals.append(av)
            else:
                all_c = False
        if not all_c:
            return False, 0.0
        if fn_name == "MAX":
            res = max(vals)
        elif fn_name == "MIN":
            res = min(vals)
        else:
            res = sum(vals) / len(vals)
        if not math.isfinite(res):
            raise ValueError(f"{prefix}Numeric overflow in formula '{expr_clean}'.")
        return True, res
    return False, 0.0


def compile_marksheet_formula(
    expr: str,
    col_catalog: dict[str, Any],
    subject: str = "",
) -> dict[str, Any]:
    """Safely parse and validate a Master Marksheet formula via recursive descent (zero eval)."""
    prefix = f"{subject}: " if subject else ""
    if not isinstance(expr, str):
        raise ValueError(f"{prefix}Formula must be a text string.")
    expr_clean = expr.strip()
    if not expr_clean:
        raise ValueError(f"{prefix}Formula cannot be empty.")

    tokens = _tokenize_marksheet_formula(expr_clean, prefix=prefix)
    state_idx = 0
    source_columns: list[str] = []
    seen_headers: set[str] = set()
    referenced_tokens: list[str] = []
    seen_tokens: set[str] = set()
    avail_str = _format_available_tokens(col_catalog)

    def _peek(offset: int = 0) -> tuple[str, str, int]:
        idx = state_idx + offset
        return tokens[idx] if idx < len(tokens) else tokens[-1]

    def _advance() -> tuple[str, str, int]:
        nonlocal state_idx
        tok = tokens[state_idx]
        state_idx += 1
        return tok

    def _record_col(entry: dict[str, Any]) -> tuple[Any, ...]:
        hdr = entry["header"]
        tok_name = entry["token"]
        if hdr and hdr not in seen_headers:
            seen_headers.add(hdr)
            source_columns.append(hdr)
        if tok_name not in seen_tokens:
            seen_tokens.add(tok_name)
            referenced_tokens.append(tok_name)
        return ("col", tok_name, entry["col_idx"], hdr)

    def _parse_add(depth: int) -> tuple[Any, ...]:
        if depth > _MAX_FORMULA_DEPTH:
            raise ValueError(f"{prefix}Formula nesting is too deep.")
        node = _parse_mul(depth + 1)
        while _peek()[0] == "OP" and _peek()[1] in ("+", "-"):
            op = _advance()[1]
            rhs = _parse_mul(depth + 1)
            node = ("bin", op, node, rhs)
        return node

    def _parse_mul(depth: int) -> tuple[Any, ...]:
        if depth > _MAX_FORMULA_DEPTH:
            raise ValueError(f"{prefix}Formula nesting is too deep.")
        node = _parse_unary(depth + 1)
        while _peek()[0] == "OP" and _peek()[1] in ("*", "/"):
            op = _advance()[1]
            rhs = _parse_unary(depth + 1)
            node = ("bin", op, node, rhs)
        return node

    def _parse_unary(depth: int) -> tuple[Any, ...]:
        if depth > _MAX_FORMULA_DEPTH:
            raise ValueError(f"{prefix}Formula nesting is too deep.")
        if _peek()[0] == "OP" and _peek()[1] in ("+", "-"):
            op = _advance()[1]
            operand = _parse_unary(depth + 1)
            return ("unary", op, operand)
        return _parse_primary(depth + 1)

    def _parse_primary(depth: int) -> tuple[Any, ...]:
        if depth > _MAX_FORMULA_DEPTH:
            raise ValueError(f"{prefix}Formula nesting is too deep.")
        kind, text, pos = _peek()
        if kind == "NUM":
            _advance()
            return ("num", float(text))
        if kind == "BRACKET":
            _advance()
            entry = _lookup_bracket_column(text, col_catalog)
            if entry is None:
                raise ValueError(f"{prefix}Unknown column '[{text}]'. Available columns: {avail_str}.")
            return _record_col(entry)
        if kind == "IDENT":
            _advance()
            upper = text.upper()
            if _peek()[0] == "LPAREN":
                if upper not in MASTER_MARKSHEET_FUNCTIONS:
                    raise ValueError(
                        f"{prefix}Unknown function '{text}()'. Supported functions: MAX, MIN, AVG."
                    )
                _advance()  # consume '('
                args: list[tuple[Any, ...]] = []
                if _peek()[0] == "RPAREN":
                    raise ValueError(f"{prefix}Function {upper}() requires at least 2 arguments.")
                while True:
                    args.append(_parse_add(depth + 1))
                    nxt_kind, nxt_text, nxt_pos = _peek()
                    if nxt_kind == "COMMA":
                        _advance()
                        if _peek()[0] == "RPAREN":
                            raise ValueError(
                                f"{prefix}Trailing comma in {upper}() at position {nxt_pos + 1}."
                            )
                        continue
                    if nxt_kind == "RPAREN":
                        _advance()
                        break
                    raise ValueError(
                        f"{prefix}Expected ',' or ')' in {upper}() at position {nxt_pos + 1} (got '{nxt_text or 'end of formula'}')."
                    )
                if len(args) < 2:
                    raise ValueError(
                        f"{prefix}Function {upper}() requires at least 2 arguments (got {len(args)})."
                    )
                return ("fn", upper, tuple(args))
            entry = col_catalog["alias_to_entry"].get(upper)
            if entry is None:
                raise ValueError(f"{prefix}Unknown column '{text}'. Available columns: {avail_str}.")
            return _record_col(entry)
        if kind == "LPAREN":
            _advance()
            if _peek()[0] == "RPAREN":
                raise ValueError(f"{prefix}Empty parentheses '()' at position {pos + 1}.")
            inner = _parse_add(depth + 1)
            if _peek()[0] != "RPAREN":
                nxt_kind, nxt_text, nxt_pos = _peek()
                if nxt_kind == "EOF":
                    raise ValueError(f"{prefix}Missing closing ')' for '(' at position {pos + 1}.")
                raise ValueError(
                    f"{prefix}Expected ')' at position {nxt_pos + 1} (got '{nxt_text}')."
                )
            _advance()
            return inner
        if kind == "EOF":
            raise ValueError(f"{prefix}Unexpected end of formula.")
        raise ValueError(f"{prefix}Unexpected '{text}' at position {pos + 1}.")

    ast_node = _parse_add(0)
    end_kind, end_text, end_pos = _peek()
    if end_kind != "EOF":
        raise ValueError(f"{prefix}Unexpected '{end_text}' at position {end_pos + 1}.")

    _try_eval_const_ast(ast_node, expr_clean, prefix)
    return {
        "expr": expr_clean,
        "ast": ast_node,
        "source_columns": source_columns,
        "referenced_tokens": referenced_tokens,
        "subject": subject,
    }


def evaluate_compiled_marksheet_formula(
    compiled: dict[str, Any],
    row: list[Any],
    row_cache: dict[int, float | None] | None = None,
    missing_sentinel: float | None = None,
) -> float | None:
    """Evaluate a compiled marksheet formula AST against one row, propagating missing marks."""
    subject = compiled.get("subject") or ""
    prefix = f"{subject}: " if subject else ""
    expr_clean = compiled.get("expr") or ""
    cache = row_cache if row_cache is not None else {}

    def _eval(node: tuple[Any, ...]) -> float | None:
        kind = node[0]
        if kind == "num":
            return float(node[1])
        if kind == "col":
            c_idx = node[2]
            if c_idx not in cache:
                cache[c_idx] = parse_float_value(row[c_idx]) if c_idx < len(row) else None
            return cache[c_idx]
        if kind == "unary":
            val = _eval(node[2])
            if val is None:
                return None
            return -val if node[1] == "-" else val
        if kind == "bin":
            op = node[1]
            lv = _eval(node[2])
            rv = _eval(node[3])
            if op == "/" and rv is not None and rv == 0.0:
                raise ValueError(
                    f"{prefix}Division by zero in formula '{expr_clean}' (denominator evaluated to 0)."
                )
            if lv is None or rv is None:
                return None
            if op == "+":
                res = lv + rv
            elif op == "-":
                res = lv - rv
            elif op == "*":
                res = lv * rv
            else:
                res = lv / rv
            if not math.isfinite(res):
                raise ValueError(f"{prefix}Numeric overflow in formula '{expr_clean}'.")
            return res
        if kind == "fn":
            fn_name, args = node[1], node[2]
            vals: list[float] = []
            for arg in args:
                av = _eval(arg)
                if av is None:
                    return None
                vals.append(av)
            if fn_name == "MAX":
                res = max(vals)
            elif fn_name == "MIN":
                res = min(vals)
            else:
                res = sum(vals) / len(vals)
            if not math.isfinite(res):
                raise ValueError(f"{prefix}Numeric overflow in formula '{expr_clean}'.")
            return res
        return None

    out = _eval(compiled["ast"])
    return missing_sentinel if out is None else out


def _normalize_formula_signature(expr: str, col_catalog: dict[str, Any]) -> str:
    """Return a whitespace/case/alias-normalized signature for comparing formula equality."""
    clean = (expr or "").strip()
    if not clean:
        return ""
    try:
        toks = _tokenize_marksheet_formula(clean)
    except ValueError:
        return re.sub(r"\s+", " ", clean).strip().upper()
    parts: list[str] = []
    for i, (kind, text, _) in enumerate(toks):
        if kind == "EOF":
            break
        if kind == "NUM":
            fv = float(text)
            parts.append(str(int(fv)) if fv.is_integer() else repr(fv))
        elif kind == "IDENT":
            nxt_kind = toks[i + 1][0] if i + 1 < len(toks) else "EOF"
            upper = text.upper()
            if nxt_kind == "LPAREN":
                parts.append(upper)
            else:
                entry = col_catalog["alias_to_entry"].get(upper)
                parts.append(entry["token"] if entry is not None else upper)
        elif kind == "BRACKET":
            entry = _lookup_bracket_column(text, col_catalog)
            if entry is not None:
                parts.append(entry["token"])
            else:
                norm_inner = re.sub(r"\s+", " ", text).strip().lower()
                parts.append(f"[{norm_inner}]")
        else:
            parts.append(text)
    return " ".join(parts)


def resolve_marksheet_tie_breaker(
    tie_breaker: str | None,
    col_catalog: dict[str, Any],
) -> tuple[str, int | None, str]:
    """Resolve an optional Master Marksheet tie-breaker column token (or 'none')."""
    if tie_breaker is None or not str(tie_breaker).strip():
        avg_entry = col_catalog["alias_to_entry"].get("AVG")
        if avg_entry is not None:
            return avg_entry["token"], avg_entry["col_idx"], avg_entry["header"]
        return "none", None, ""
    if not isinstance(tie_breaker, str):
        raise ValueError("Tie-breaker must be a column token string or 'none'.")
    raw = tie_breaker.strip()
    if raw.lower() == "none":
        return "none", None, ""
    entry: dict[str, Any] | None = None
    if raw.startswith("[") and raw.endswith("]"):
        inner, next_pos = _read_balanced_bracket(raw, 0, "Tie-breaker: ")
        if next_pos == len(raw):
            entry = _lookup_bracket_column(inner, col_catalog)
    if entry is None:
        entry = col_catalog["alias_to_entry"].get(raw.upper())
    if entry is None:
        entry = _lookup_bracket_column(raw, col_catalog)
    if entry is None:
        avail_str = _format_available_tokens(col_catalog)
        raise ValueError(f"Tie-breaker: Unknown column '{raw}'. Use 'none' or one of: {avail_str}.")
    return entry["token"], entry["col_idx"], entry["header"]


def _build_master_marksheet_catalog(
    header_row: list[Any],
    data_rows: list[list[Any]],
    mm: dict[str, Any],
) -> dict[str, Any]:
    """Build complete token/alias/header catalog for a Master Marksheet header + rows."""
    skip_indices: set[int] = set()
    for k in ("col_id", "col_cls", "col_num", "col_name"):
        if mm.get(k) is not None:
            skip_indices.add(int(mm[k]))

    canon_entries: dict[str, dict[str, Any]] = {}
    assigned_cols: set[int] = set()

    def _add_canon(token: str, col_idx: int | None, header: str) -> None:
        if col_idx is None or col_idx in assigned_cols:
            return
        canon_entries[token] = {"token": token, "header": header, "col_idx": col_idx}
        assigned_cols.add(col_idx)

    _add_canon("CHIN", mm.get("col_chin"), mm.get("col_chin_header", ""))
    _add_canon("ENG", mm.get("col_eng"), mm.get("col_eng_header", ""))
    _add_canon("MATH", mm.get("col_math"), mm.get("col_math_header", ""))
    _add_canon("CL", mm.get("col_cl"), mm.get("col_cl_header", ""))
    for subj_canon, tok_name in MASTER_MARKSHEET_DIRECT_TOKENS.items():
        if subj_canon in mm["direct_cols"]:
            _add_canon(tok_name, mm["direct_cols"][subj_canon], mm["direct_headers"][subj_canon])
    avg_entry: dict[str, Any] | None = None
    if mm.get("col_avg") is not None and mm["col_avg"] not in assigned_cols:
        avg_entry = {"token": "AVG", "header": mm.get("col_avg_header", ""), "col_idx": mm["col_avg"]}
        assigned_cols.add(mm["col_avg"])

    used_upper: set[str] = set(canon_entries.keys())
    if avg_entry is not None:
        used_upper.add("AVG")
    # Reserve core aliases so extra columns never collide with MATHS / CHIST
    reserved_for_extras = set(used_upper) | {"MATHS", "CHIST"}

    extra_direct_idx_set = {ci for ci, _ in (mm.get("extra_direct_cols") or {}).values()}
    extra_entries: list[dict[str, Any]] = []
    for c_idx, raw_h in enumerate(header_row):
        if c_idx in skip_indices or c_idx in assigned_cols:
            continue
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)
        if hn in CHI_NAME_HEADERS or hn in IGNORED_HEADERS:
            continue
        if re.search(r"\brank\b\s*$", hn):
            continue

        num_cnt = 0
        txt_cnt = 0
        for row in data_rows:
            if c_idx >= len(row):
                continue
            cell = row[c_idx]
            if cell is None:
                continue
            if isinstance(cell, str):
                cs = cell.strip()
                if not cs or cs.lower() in MISSING_NUMERIC_TOKENS:
                    continue
            fv = parse_float_value(cell)
            if fv is not None:
                num_cnt += 1
            else:
                txt_cnt += 1

        is_numeric_col = (num_cnt > 0 and num_cnt >= txt_cnt) or (
            c_idx in extra_direct_idx_set and txt_cnt == 0
        )
        if not is_numeric_col:
            continue

        tok = _make_unique_column_token(h_str, reserved_for_extras)
        used_upper.add(tok)
        assigned_cols.add(c_idx)
        extra_entries.append({"token": tok, "header": h_str, "col_idx": c_idx})

    ordered_entries: list[dict[str, Any]] = []
    for tok in MASTER_MARKSHEET_CANON_ORDER:
        if tok in canon_entries:
            ordered_entries.append(canon_entries[tok])
    ordered_entries.extend(extra_entries)
    if avg_entry is not None:
        ordered_entries.append(avg_entry)

    alias_to_entry: dict[str, dict[str, Any]] = {}
    for entry in ordered_entries:
        alias_to_entry[entry["token"].upper()] = entry

    # Standard aliases (MATHS -> MATH, CHIST -> C.HIST, plus safe secondary aliases)
    if "MATH" in canon_entries:
        alias_to_entry.setdefault("MATHS", canon_entries["MATH"])
        alias_to_entry.setdefault("MATHEMATICS", canon_entries["MATH"])
    if "C.HIST" in canon_entries:
        alias_to_entry.setdefault("CHIST", canon_entries["C.HIST"])
        alias_to_entry.setdefault("CHIS", canon_entries["C.HIST"])
    if "GEOG" in canon_entries:
        alias_to_entry.setdefault("GEO", canon_entries["GEOG"])
    if "CHIN" in canon_entries:
        alias_to_entry.setdefault("CHINESE", canon_entries["CHIN"])
    if "ENG" in canon_entries:
        alias_to_entry.setdefault("ENGLISH", canon_entries["ENG"])

    bracket_to_entry: dict[str, dict[str, Any]] = {}
    base_counts: dict[str, int] = {}
    base_map: dict[str, dict[str, Any]] = {}
    for entry in ordered_entries:
        h_low = entry["header"].strip().lower()
        h_compact = re.sub(r"\s+", " ", h_low).strip()
        if h_low:
            bracket_to_entry.setdefault(h_low, entry)
        if h_compact:
            bracket_to_entry.setdefault(h_compact, entry)
        stripped_base = re.sub(r"\s+", " ", WEIGHT_TAG_RE.sub("", entry["header"]).strip().lower()).strip()
        if stripped_base:
            base_counts[stripped_base] = base_counts.get(stripped_base, 0) + 1
            base_map[stripped_base] = entry

    bracket_base_to_entry = {k: v for k, v in base_map.items() if base_counts.get(k) == 1}
    col_idx_to_token = {entry["col_idx"]: entry["token"] for entry in ordered_entries}

    return {
        "entries": ordered_entries,
        "available_columns": [{"token": e["token"], "header": e["header"]} for e in ordered_entries],
        "alias_to_entry": alias_to_entry,
        "bracket_to_entry": bracket_to_entry,
        "bracket_base_to_entry": bracket_base_to_entry,
        "col_idx_to_token": col_idx_to_token,
    }


def _resolve_formula_overrides(
    formula_overrides: dict[str, str] | None,
    subjects: list[str],
) -> dict[str, str]:
    """Validate and map subject override keys onto cohort subject names."""
    if formula_overrides is None:
        return {}
    if not isinstance(formula_overrides, dict):
        raise ValueError("formula_overrides must be an object mapping subject names to formula strings.")
    subj_by_exact = {s: s for s in subjects}
    subj_by_lower = {s.lower(): s for s in subjects}
    subj_by_canon = {canonicalize_subject_name(s).lower(): s for s in subjects}
    math_aliases = {"math", "maths", "mathematics", "m1/m2", "m1 / m2", "math (m1/m2)", "extended math"}

    resolved: dict[str, str] = {}
    for raw_key, raw_expr in formula_overrides.items():
        if not isinstance(raw_key, str) or not raw_key.strip():
            raise ValueError("formula_overrides keys must be non-empty subject names.")
        key = raw_key.strip()
        target = (
            subj_by_exact.get(key)
            or subj_by_lower.get(key.lower())
            or subj_by_canon.get(canonicalize_subject_name(key).lower())
        )
        if target is None and key.lower() in math_aliases:
            target = MATH_ORDER_KEY
        if target is None:
            avail_list = list(subjects) + ([MATH_ORDER_KEY] if MATH_ORDER_KEY not in subjects else [])
            raise ValueError(
                f"Unknown subject '{key}' in formula_overrides. Available subjects: {', '.join(avail_list)}."
            )
        if not isinstance(raw_expr, str):
            raise ValueError(f"{target}: Formula must be a text string.")
        expr_clean = raw_expr.strip()
        if not expr_clean:
            raise ValueError(f"{target}: Formula cannot be empty.")
        resolved[target] = expr_clean
    return resolved


def _default_marksheet_formula_for_subject(
    subj: str,
    mm: dict[str, Any],
    col_catalog: dict[str, Any],
) -> tuple[str, list[str]]:
    """Return canonical default formula expression and source column headers for `subj`."""
    canon = canonicalize_subject_name(subj)
    if subj == MATH_ORDER_KEY or canon.lower() == "math":
        if mm["col_math"] is not None:
            return "MATH", [mm["col_math_header"]]
        if mm["col_avg"] is not None:
            return "AVG", [mm["col_avg_header"]]
        return "", []
    if canon in ("Econ", "BAFS"):
        src_cols = [c for c in (mm["col_eng_header"], mm["col_math_header"]) if c]
        return "ENG + MATH", src_cols
    if canon == "ICT":
        src_cols = [c for c in (mm["col_cl_header"], mm["col_eng_header"], mm["col_math_header"]) if c]
        return "4 * CL + ENG + MATH", src_cols
    if canon in mm["direct_cols"]:
        tok = MASTER_MARKSHEET_DIRECT_TOKENS.get(canon) or col_catalog["col_idx_to_token"].get(mm["direct_cols"][canon], canon.upper())
        return tok, [mm["direct_headers"][canon]]
    if subj.lower() in mm["extra_direct_cols"]:
        c_i, eh = mm["extra_direct_cols"][subj.lower()]
        tok = col_catalog["col_idx_to_token"].get(c_i) or f"[{eh}]"
        return tok, [eh]
    if mm["col_avg"] is not None:
        return "AVG", [mm["col_avg_header"]]
    return "", []


def _student_is_f4_priority(st: dict[str, Any]) -> bool:
    """Return True if a student dict is an F4 repeater / Tier-1 priority entrant."""
    if st.get("is_f4_repeater"):
        return True
    pt = st.get("priority_tier")
    if pt is not None:
        try:
            return int(pt) == 1
        except (TypeError, ValueError):
            pass
    return _is_f4_class_name(str(st.get("class") or ""))


def _build_student_lookup(students: list[dict[str, Any]]) -> tuple[dict[str, int], dict[tuple[str, int], int]]:
    """Build multi-key lookup maps from normalized ID / Class-# / (Class, #) to student index."""
    by_key: dict[str, int] = {}
    by_cls_num: dict[tuple[str, int], int] = {}
    # Insert Class-# keys first, then real IDs second so explicit IDs always win any collision
    for idx, st in enumerate(students):
        cls_u = str(st["class"]).strip().upper()
        num = int(st["num"])
        by_cls_num[(cls_u, num)] = idx
        cls_keys = (
            f"{cls_u}-{num}".lower(),
            f"{cls_u}-{num:02d}".lower(),
            f"{cls_u} {num}".lower(),
            f"{cls_u} #{num}".lower(),
            f"{cls_u}{num}".lower(),
            f"{cls_u}{num:02d}".lower(),
        )
        for k in cls_keys:
            if k:
                by_key[k] = idx
    for idx, st in enumerate(students):
        id_s = _clean_id(st.get("id_str") or st.get("id"))
        if not id_s:
            continue
        id_keys = {id_s.lower()}
        if id_s.isdigit():
            id_keys.add(id_s.lstrip("0").lower())
            id_keys.add(f"s{id_s}".lower())
        em = _clean_str(st.get("email"))
        if em:
            id_keys.add(em.lower())
            em_id = extract_email_student_id(em)
            if em_id:
                id_keys.add(em_id.lower())
                id_keys.add(f"s{em_id}".lower())
        for k in id_keys:
            if k:
                by_key[k] = idx
    return by_key, by_cls_num


def _build_id_only_lookup(students: list[dict[str, Any]]) -> tuple[dict[str, int], bool]:
    """Build an ID/email-only lookup map so ID matching strictly takes precedence over Class No."""
    by_id: dict[str, int] = {}
    explicit_count = 0
    for idx, st in enumerate(students):
        cls_u = str(st["class"]).strip().upper()
        num = int(st["num"])
        id_s = _clean_id(st.get("id_str") or st.get("id"))
        synth_id = f"{cls_u}-{num:02d}".lower()
        is_explicit = bool(st.get("has_explicit_id")) or (bool(id_s) and id_s.lower() != synth_id)
        if is_explicit:
            explicit_count += 1
        if id_s:
            by_id[id_s.lower()] = idx
            if id_s.isdigit():
                by_id[id_s.lstrip("0").lower()] = idx
                by_id[f"s{id_s}".lower()] = idx
        em = _clean_str(st.get("email"))
        if em:
            by_id[em.lower()] = idx
            em_id = extract_email_student_id(em)
            if em_id:
                by_id[em_id.lower()] = idx
                by_id[f"s{em_id}".lower()] = idx
    has_explicit_ids = explicit_count >= max(1, len(students) // 2)
    return by_id, has_explicit_ids


def _match_student_key(raw_val: Any, by_key: dict[str, int]) -> int | None:
    s = _clean_id(raw_val)
    if not s:
        return None
    low = re.sub(r"\s+", " ", s).strip().lower()
    if low in by_key:
        return by_key[low]
    if "@" in low:
        em_id = extract_email_student_id(low)
        if em_id and em_id.lower() in by_key:
            return by_key[em_id.lower()]
    if low.startswith("s") and low[1:].isdigit() and low[1:] in by_key:
        return by_key[low[1:]]
    compact = re.sub(r"[\s#_-]+", "", low)
    if compact in by_key:
        return by_key[compact]
    if low.isdigit() and low.lstrip("0") in by_key:
        return by_key[low.lstrip("0")]
    return None


def _detect_master_marksheet_columns(header_row: list[Any]) -> dict[str, Any]:
    """Identify Master Marksheet component & subject columns (skipping Rank columns)."""
    col_id: int | None = None
    col_cls: int | None = None
    col_num: int | None = None
    col_name: int | None = None
    col_chin: int | None = None
    col_chin_fallback: int | None = None
    col_eng: int | None = None
    col_eng_fallback: int | None = None
    col_math: int | None = None
    col_math_fallback: int | None = None
    col_cl: int | None = None
    col_avg: int | None = None
    col_avg_fallback: int | None = None
    direct_cols: dict[str, int] = {}
    direct_headers: dict[str, str] = {}
    extra_direct_cols: dict[str, tuple[int, str]] = {}
    has_explicit_econ_or_bafs = False

    for c_idx, raw_h in enumerate(header_row):
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)
        if hn in ID_HEADERS and col_id is None:
            col_id = c_idx
            continue
        if hn in CLASS_HEADERS and col_cls is None:
            col_cls = c_idx
            continue
        if hn in NUM_HEADERS and col_num is None:
            col_num = c_idx
            continue
        if hn in NAME_HEADERS and col_name is None:
            col_name = c_idx
            continue
        if hn in CHI_NAME_HEADERS or hn in IGNORED_HEADERS:
            continue

        # Ignore '... Rank' columns completely
        if re.search(r"\brank\b\s*$", hn):
            continue

        base_no_tag = WEIGHT_TAG_RE.sub("", hn).strip()
        base_clean = re.sub(r"[.\(\)]+", " ", base_no_tag)
        base_clean = re.sub(r"\s+", " ", base_clean).strip()

        if base_clean in {"econ", "economics", "bafs", "bads"} or base_clean.startswith(("econ ", "bafs ")):
            has_explicit_econ_or_bafs = True

        # Chinese Total
        if base_clean in {"chin total", "chinese total", "chinese language total"} and col_chin is None:
            col_chin = c_idx
            continue
        if base_clean in {"chin", "chinese", "chinese language"} and col_chin_fallback is None:
            col_chin_fallback = c_idx
            continue

        # English Total
        if base_clean in {"eng total", "english total", "english language total"} and col_eng is None:
            col_eng = c_idx
            continue
        if base_clean in {"eng", "english", "english language"} and col_eng_fallback is None:
            col_eng_fallback = c_idx
            continue

        # Maths Total
        if base_clean in {"maths total", "math total", "mathematics total"} and col_math is None:
            col_math = c_idx
            continue
        if base_clean in {"maths", "math", "mathematics"} and col_math_fallback is None:
            col_math_fallback = c_idx
            continue

        # Computer Literacy
        if (
            base_clean in {"computer literacy", "comp lit", "computer", "cl"}
            or base_clean.startswith("computer literacy")
        ) and col_cl is None:
            col_cl = c_idx
            continue

        # Average Score
        if base_clean in {"average score", "avg score", "overall average", "average", "avg"} and col_avg is None:
            col_avg = c_idx
            continue
        if base_clean in {"grand total", "overall total", "overall score"} and col_avg_fallback is None:
            col_avg_fallback = c_idx
            continue

        # Direct subjects (Physics, Chemistry, Biology, Geography, History, Chinese History, Visual Arts)
        if base_clean in MASTER_MARKSHEET_DIRECT_CANON:
            canon = MASTER_MARKSHEET_DIRECT_CANON[base_clean]
            if canon not in direct_cols:
                direct_cols[canon] = c_idx
                direct_headers[canon] = h_str
            continue

        # Track other non-component subject columns (e.g. Music [50], Physical Education [50])
        if base_clean and not any(tok in base_clean for tok in ("chin ", "ncs ", "eng ", "maths ", "math ", "late", "absence", "conduct", "star", "pass ", "fail ", "promotion", "ideea", "wamfo")):
            extra_direct_cols.setdefault(base_clean, (c_idx, h_str))

    eff_chin = col_chin if col_chin is not None else col_chin_fallback
    eff_eng = col_eng if col_eng is not None else col_eng_fallback
    eff_math = col_math if col_math is not None else col_math_fallback
    eff_avg = col_avg if col_avg is not None else col_avg_fallback

    is_marksheet = bool(
        eff_eng is not None
        and eff_math is not None
        and not has_explicit_econ_or_bafs
        and (col_cl is not None or eff_avg is not None or len(direct_cols) >= 2)
    )
    return {
        "is_marksheet": is_marksheet,
        "col_id": col_id,
        "col_cls": col_cls,
        "col_num": col_num,
        "col_name": col_name,
        "col_chin": eff_chin,
        "col_chin_header": _clean_str(header_row[eff_chin]) if eff_chin is not None else "",
        "col_eng": eff_eng,
        "col_eng_header": _clean_str(header_row[eff_eng]) if eff_eng is not None else "",
        "col_math": eff_math,
        "col_math_header": _clean_str(header_row[eff_math]) if eff_math is not None else "",
        "col_cl": col_cl,
        "col_cl_header": _clean_str(header_row[col_cl]) if col_cl is not None else "",
        "col_avg": eff_avg,
        "col_avg_header": _clean_str(header_row[eff_avg]) if eff_avg is not None else "",
        "direct_cols": direct_cols,
        "direct_headers": direct_headers,
        "extra_direct_cols": extra_direct_cols,
    }


def parse_allocation_order(
    data: bytes | None,
    filename: str,
    students: list[dict[str, Any]],
    subjects: list[str],
    format_hint: str = "auto",
    value_type: str = "rank",
    formula_overrides: dict[str, str] | None = None,
    tie_breaker: str | None = None,
) -> dict[str, Any]:
    """Parse per-subject student allocation order in Matrix, Ordered Lists, Master Marksheet, or Blank mode.

    Args:
        data: File bytes or None/empty for Blank mock mode.
        filename: Original filename (or 'pasted.csv').
        students: Parsed student list from parse_student_choices (or Stage 2 baseline).
        subjects: Subject names list.
        format_hint: 'auto' | 'master_marksheet' | 'matrix' | 'ordered_lists' | 'blank'
        value_type: For Matrix format: 'rank' (1 = highest) or 'mark' (higher = highest).
        formula_overrides: Optional {subject: expr} formula overrides for Master Marksheet format.
        tie_breaker: Optional tie-breaker column token (default 'AVG') or 'none' for Master Marksheet format.
    """
    if not data or not data.strip() or format_hint == "blank":
        return {
            "active": False,
            "detected_format": "blank",
            "value_type": value_type,
            "filename": "",
            "matched_per_subject": {s: 0 for s in subjects},
            "total_matched_students": 0,
            "unmatched_ids": [],
            "unmatched_id_count": 0,
            "unmatched_subjects": [],
            "has_overall_fallback": False,
            "order_ranks": {},
            "order_raw": {},
            "has_math_order": False,
            "math_order_keys": [],
            "math_order_ranks": {},
            "math_order_raw": {},
            "missing_from_order_ids": [],
            "excluded_candidates": [],
            "f4_repeater_ids": [],
            "detected_priority_entrants": [],
            "formula_rules": [],
            "available_columns": [],
            "default_formulas": {},
            "active_formulas": {},
            "tie_breaker": "none",
            "default_tie_breaker": "none",
            "is_customized": False,
        }

    sheets = read_spreadsheet_sheets(data, filename or "order.csv")
    if not sheets:
        raise ValueError("Allocation order file contains no readable tables.")

    n_students = len(students)
    by_key, by_cls_num = _build_student_lookup(students)
    by_id, has_explicit_ids = _build_id_only_lookup(students)

    # Pick all non-empty grids (supports multi-sheet matrices like 3W, 3Y, 3H, 3K!)
    usable_grids: list[tuple[str, int, list[list[Any]]]] = []
    for sname, grid in sheets:
        for r_idx, row in enumerate(grid[:10]):
            if sum(1 for c in row if _clean_str(c)) >= 1:
                usable_grids.append((sname, r_idx, grid))
                break

    if not usable_grids:
        raise ValueError("Allocation order file is empty.")

    first_header = usable_grids[0][2][usable_grids[0][1]]
    header_norms = [_norm_header(c) for c in first_header]
    mm_probe = _detect_master_marksheet_columns(first_header)

    has_id_col = any(h in ID_HEADERS for h in header_norms)
    has_cls_col = any(h in CLASS_HEADERS for h in header_norms)
    has_num_col = any(h in NUM_HEADERS for h in header_norms)
    has_overall_col = any(h in OVERALL_HEADERS for h in header_norms)

    # Determine format: master_marksheet vs ordered_lists vs matrix
    if format_hint == "master_marksheet":
        detected_kind = "master_marksheet"
    elif format_hint == "matrix":
        detected_kind = "matrix"
    elif format_hint == "ordered_lists":
        detected_kind = "ordered_lists"
    else:
        if mm_probe["is_marksheet"]:
            detected_kind = "master_marksheet"
        elif has_id_col or (has_cls_col and has_num_col) or has_overall_col:
            detected_kind = "matrix"
        else:
            matched_hdrs = [
                c for c in first_header
                if _match_subject_to_cohort(_clean_str(c), subjects) is not None
                or _is_math_order_header(_clean_str(c)) is not None
            ]
            if matched_hdrs:
                sample_hits = 0
                sample_total = 0
                for c_idx, raw_h in enumerate(first_header):
                    if (
                        _match_subject_to_cohort(_clean_str(raw_h), subjects) is None
                        and _is_math_order_header(_clean_str(raw_h)) is None
                    ):
                        continue
                    for row in usable_grids[0][2][usable_grids[0][1] + 1 : usable_grids[0][1] + 25]:
                        if c_idx < len(row) and _clean_str(row[c_idx]):
                            sample_total += 1
                            if _match_student_key(row[c_idx], by_key) is not None:
                                sample_hits += 1
                if sample_total > 0 and sample_hits / sample_total >= 0.4:
                    detected_kind = "ordered_lists"
                else:
                    detected_kind = "matrix"
            else:
                detected_kind = "matrix"

    unmatched_ids: list[str] = []
    unmatched_subjects: list[str] = []
    seen_unmatched_subj: set[str] = set()
    raw_values: dict[str, dict[int, float]] = {s: {} for s in subjects}
    math_order_keys: list[str] = []
    missing_score_cells: set[tuple[str, int]] = set()
    overall_values: dict[int, float] = {}
    missing_overall_students: set[int] = set()
    row_order_idx: dict[int, int] = {}
    has_overall_fallback = False
    formula_rules: list[dict[str, Any]] = []
    available_columns: list[dict[str, str]] = []
    default_formulas: dict[str, str] = {}
    active_formulas: dict[str, str] = {}
    effective_tie_breaker = "none"
    default_tie_breaker = "none"
    is_customized = False
    detected_priority_entrants: list[dict[str, Any]] = []
    matched_row_students: set[int] = set()
    marksheet_rows_total = 0

    def _resolve_row_student(
        row: list[Any],
        col_id: int | None,
        col_cls: int | None,
        col_num: int | None,
        sheet_name: str,
        multi_sheet: bool,
    ) -> tuple[int | None, str]:
        stu_idx: int | None = None
        raw_ident = ""
        has_row_id = col_id is not None and col_id < len(row) and bool(_clean_id(row[col_id]))
        if has_row_id and col_id is not None:
            raw_ident = _clean_id(row[col_id])
            stu_idx = _match_student_key(raw_ident, by_id)
            if stu_idx is None and not has_explicit_ids:
                stu_idx = _match_student_key(raw_ident, by_key)
        # Only fall back to (Class, #) when row has NO explicit ID or cohort itself has no explicit IDs
        if stu_idx is None and (not has_row_id or not has_explicit_ids) and col_num is not None and col_num < len(row):
            cls_s = (
                _clean_str(row[col_cls]).upper()
                if col_cls is not None and col_cls < len(row) and _clean_str(row[col_cls])
                else (sheet_name.upper() if multi_sheet else "")
            )
            num_v = parse_rank_value(row[col_num])
            if cls_s and num_v is not None:
                raw_ident = raw_ident or f"{cls_s}-{num_v}"
                stu_idx = by_cls_num.get((cls_s, num_v))
        return stu_idx, raw_ident

    if detected_kind == "master_marksheet":
        resolved_overrides = _resolve_formula_overrides(formula_overrides, subjects)
        multi_sheet = len(usable_grids) > 1
        any_valid_mm = False
        global_row_counter = 0

        for sname, header_idx, grid in usable_grids:
            header_row = grid[header_idx]
            mm = _detect_master_marksheet_columns(header_row)
            col_id = mm["col_id"]
            col_cls = mm["col_cls"]
            col_num = mm["col_num"]
            col_eng = mm["col_eng"]
            col_math = mm["col_math"]
            direct_cols = mm["direct_cols"]

            if col_eng is None and col_math is None and not direct_cols:
                continue
            any_valid_mm = True

            data_rows = grid[header_idx + 1 :]
            col_catalog = _build_master_marksheet_catalog(header_row, data_rows, mm)
            sheet_default_tb = "AVG" if "AVG" in col_catalog["alias_to_entry"] else "none"
            tb_token, tb_col_idx, _ = resolve_marksheet_tie_breaker(tie_breaker, col_catalog)
            if tb_col_idx is not None:
                has_overall_fallback = True

            compiled_by_subj: dict[str, dict[str, Any] | None] = {}
            sheet_rules: list[dict[str, Any]] = []
            sheet_defaults: dict[str, str] = {}
            sheet_actives: dict[str, str] = {}
            sheet_any_custom = tb_token != sheet_default_tb

            sheet_eval_subjects = list(subjects)
            if MATH_ORDER_KEY not in sheet_eval_subjects and (
                col_math is not None or MATH_ORDER_KEY in resolved_overrides
            ):
                sheet_eval_subjects.append(MATH_ORDER_KEY)
                raw_values.setdefault(MATH_ORDER_KEY, {})
                if MATH_ORDER_KEY not in math_order_keys:
                    math_order_keys.append(MATH_ORDER_KEY)

            for subj in sheet_eval_subjects:
                def_expr, def_src = _default_marksheet_formula_for_subject(subj, mm, col_catalog)
                sheet_defaults[subj] = def_expr
                is_overridden = subj in resolved_overrides
                act_expr = resolved_overrides[subj] if is_overridden else def_expr

                compiled_fn: dict[str, Any] | None = None
                src_cols: list[str] = []
                if is_overridden:
                    compiled_fn = compile_marksheet_formula(act_expr, col_catalog, subject=subj)
                    src_cols = compiled_fn["source_columns"]
                elif def_expr:
                    try:
                        compiled_fn = compile_marksheet_formula(def_expr, col_catalog, subject=subj)
                        src_cols = compiled_fn["source_columns"]
                    except ValueError:
                        # Un-overridden default referencing an absent optional column (e.g. CL missing):
                        # preserve prior engine behavior by scoring missing (-1.0) without failing load.
                        compiled_fn = None
                        src_cols = def_src

                is_custom_subj = bool(
                    is_overridden
                    and _normalize_formula_signature(act_expr, col_catalog)
                    != _normalize_formula_signature(def_expr, col_catalog)
                )
                if is_custom_subj:
                    sheet_any_custom = True

                compiled_by_subj[subj] = compiled_fn
                sheet_actives[subj] = act_expr
                if act_expr or def_expr:
                    rule_entry: dict[str, Any] = {
                        "subject": subj,
                        "formula": act_expr,
                        "default_formula": def_expr,
                        "is_custom": is_custom_subj,
                        "source_columns": src_cols,
                    }
                    if subj == MATH_ORDER_KEY and subj not in subjects:
                        rule_entry["is_math_module"] = True
                    sheet_rules.append(rule_entry)

            if not available_columns:
                available_columns = col_catalog["available_columns"]
                default_formulas = sheet_defaults
                active_formulas = sheet_actives
                formula_rules = sheet_rules
                effective_tie_breaker = tb_token
                default_tie_breaker = sheet_default_tb
                is_customized = sheet_any_custom

            for row in data_rows:
                if not row or all(c is None or _clean_str(c) == "" for c in row):
                    continue
                global_row_counter += 1
                stu_idx, raw_ident = _resolve_row_student(row, col_id, col_cls, col_num, sname, multi_sheet)
                if stu_idx is None:
                    if raw_ident:
                        marksheet_rows_total += 1
                        if raw_ident not in unmatched_ids:
                            unmatched_ids.append(raw_ident)
                    continue

                marksheet_rows_total += 1
                matched_row_students.add(stu_idx)
                row_order_idx[stu_idx] = global_row_counter
                row_cache: dict[int, float | None] = {}

                if tb_col_idx is not None:
                    tb_v = parse_float_value(row[tb_col_idx]) if tb_col_idx < len(row) else None
                    row_cache[tb_col_idx] = tb_v
                    if tb_v is None:
                        overall_values[stu_idx] = -1.0
                        missing_overall_students.add(stu_idx)
                    else:
                        overall_values[stu_idx] = tb_v
                        missing_overall_students.discard(stu_idx)

                for subj in sheet_eval_subjects:
                    compiled_fn = compiled_by_subj.get(subj)
                    if compiled_fn is None:
                        raw_values[subj][stu_idx] = -1.0
                        missing_score_cells.add((subj, stu_idx))
                    else:
                        score_v = evaluate_compiled_marksheet_formula(
                            compiled_fn,
                            row,
                            row_cache=row_cache,
                            missing_sentinel=None,
                        )
                        if score_v is None:
                            raw_values[subj][stu_idx] = -1.0
                            missing_score_cells.add((subj, stu_idx))
                        else:
                            if score_v == 0.0:
                                score_v = 0.0
                            raw_values[subj][stu_idx] = score_v
                            missing_score_cells.discard((subj, stu_idx))

        if not any_valid_mm:
            raise ValueError(
                "Master Marksheet columns were not found (expected headers such as Eng. (Total), Maths. (Total), "
                "Computer Literacy, Physics/Chemistry/Biology, and Average Score)."
            )
        detected_format = "master_marksheet"
        effective_value_type = "mark"

    elif detected_kind == "ordered_lists":
        for sname, header_idx, grid in usable_grids:
            header_row = grid[header_idx]
            subj_cols: list[tuple[int, str]] = []
            for c_idx, raw_h in enumerate(header_row):
                hs = _clean_str(raw_h)
                if not hs:
                    continue
                matched_s = _match_subject_to_cohort(hs, subjects)
                if matched_s is not None:
                    subj_cols.append((c_idx, matched_s))
                else:
                    mk = _is_math_order_header(hs)
                    if mk is not None:
                        raw_values.setdefault(mk, {})
                        if mk not in math_order_keys:
                            math_order_keys.append(mk)
                        subj_cols.append((c_idx, mk))
                    elif hs.lower() not in IGNORED_HEADERS and hs not in seen_unmatched_subj:
                        seen_unmatched_subj.add(hs)
                        unmatched_subjects.append(hs)

            for c_idx, subj_name in subj_cols:
                pos = 0
                for row in grid[header_idx + 1 :]:
                    if c_idx >= len(row):
                        continue
                    cell = row[c_idx]
                    cs = _clean_id(cell)
                    if not cs:
                        continue
                    stu_idx = _match_student_key(cs, by_key)
                    if stu_idx is None:
                        if cs not in unmatched_ids:
                            unmatched_ids.append(cs)
                        continue
                    matched_row_students.add(stu_idx)
                    if stu_idx not in raw_values[subj_name]:
                        pos += 1
                        raw_values[subj_name][stu_idx] = float(pos)

        detected_format = "ordered_lists"
        effective_value_type = "rank"

    else:
        # Format A: Student x Subject Matrix (supports multi-sheet matrices and 'ECON Order'/'CHIS Order' aliases)
        multi_sheet = len(usable_grids) > 1
        global_row_counter = 0
        raw_uniform_priority_cands: list[dict[str, Any]] = []
        min_non_uniform_rank: float | None = None
        for sname, header_idx, grid in usable_grids:
            header_row = grid[header_idx]
            col_id = col_cls = col_num = col_overall = col_name = None
            subj_cols = []
            for c_idx, raw_h in enumerate(header_row):
                hs = _clean_str(raw_h)
                if not hs:
                    continue
                hn = _norm_header(hs)
                if hn in ID_HEADERS and col_id is None:
                    col_id = c_idx
                elif hn in CLASS_HEADERS and col_cls is None:
                    col_cls = c_idx
                elif hn in NUM_HEADERS and col_num is None:
                    col_num = c_idx
                elif hn in NAME_HEADERS and col_name is None:
                    col_name = c_idx
                elif hn in OVERALL_HEADERS and col_overall is None:
                    col_overall = c_idx
                    has_overall_fallback = True
                else:
                    matched_s = _match_subject_to_cohort(hs, subjects)
                    if matched_s is not None:
                        subj_cols.append((c_idx, matched_s))
                    else:
                        mk = _is_math_order_header(hs)
                        if mk is not None:
                            raw_values.setdefault(mk, {})
                            if mk not in math_order_keys:
                                math_order_keys.append(mk)
                            subj_cols.append((c_idx, mk))
                        elif hn not in CHI_NAME_HEADERS and hn not in IGNORED_HEADERS and not _is_math_module_header(hs):
                            if hs not in seen_unmatched_subj:
                                seen_unmatched_subj.add(hs)
                                unmatched_subjects.append(hs)

            if col_id is None and col_num is None:
                col_id = 0

            for row in grid[header_idx + 1 :]:
                if not row or all(c is None or _clean_str(c) == "" for c in row):
                    continue
                global_row_counter += 1
                stu_idx, raw_ident = _resolve_row_student(row, col_id, col_cls, col_num, sname, multi_sheet)

                # Detect uniform top-rank priority entrant rows (e.g. conflict.xlsx rows 146-149 with 1..4 across all subjects)
                if value_type != "mark" and len(subj_cols) >= 2:
                    row_sub_vals = [
                        parse_float_value(row[c_i]) for c_i, _ in subj_cols if c_i < len(row)
                    ]
                    valid_sv = [v for v in row_sub_vals if v is not None]
                    if len(valid_sv) == len(subj_cols):
                        if len(set(valid_sv)) == 1 and 1 <= valid_sv[0] <= 20 and float(valid_sv[0]).is_integer():
                            r_cls = _clean_str(row[col_cls]) if col_cls is not None and col_cls < len(row) else ""
                            r_num = parse_rank_value(row[col_num]) if col_num is not None and col_num < len(row) else 1
                            r_nm = _clean_str(row[col_name]) if col_name is not None and col_name < len(row) else ""
                            raw_uniform_priority_cands.append(
                                {
                                    "id_str": raw_ident or f"{r_cls}-{r_num or 1}",
                                    "class": r_cls,
                                    "num": r_num or 1,
                                    "name": r_nm,
                                    "priority_rank": int(valid_sv[0]),
                                    "in_choices": stu_idx is not None,
                                }
                            )
                        else:
                            row_min = min(valid_sv)
                            if min_non_uniform_rank is None or row_min < min_non_uniform_rank:
                                min_non_uniform_rank = row_min

                if stu_idx is None:
                    if raw_ident and raw_ident not in unmatched_ids:
                        unmatched_ids.append(raw_ident)
                    continue

                matched_row_students.add(stu_idx)
                row_order_idx[stu_idx] = global_row_counter

                if col_overall is not None and col_overall < len(row):
                    ov = parse_float_value(row[col_overall])
                    if ov is not None:
                        overall_values[stu_idx] = ov

                for c_idx, subj_name in subj_cols:
                    if c_idx < len(row):
                        fv = parse_float_value(row[c_idx])
                        if fv is not None:
                            raw_values[subj_name][stu_idx] = fv

        for cand in raw_uniform_priority_cands:
            is_f4_cls = _is_f4_class_name(cand["class"])
            strictly_ahead = min_non_uniform_rank is not None and cand["priority_rank"] < min_non_uniform_rank
            if is_f4_cls or strictly_ahead:
                detected_priority_entrants.append(cand)

        effective_value_type = "mark" if value_type == "mark" else "rank"
        detected_format = f"matrix_{effective_value_type}"

    detected_priority_entrants.sort(key=lambda x: (x["priority_rank"], x["id_str"]))

    # Identify F4 repeaters / top-priority entrants among loaded students (ranks 1..R across every subject)
    priority_in_choices_by_id = {
        pe["id_str"].lower(): pe["priority_rank"]
        for pe in detected_priority_entrants
        if pe["in_choices"]
    }
    f4_indices: list[int] = []
    for idx, st in enumerate(students):
        if _student_is_f4_priority(st) or st["id_str"].lower() in priority_in_choices_by_id:
            f4_indices.append(idx)

    f4_indices.sort(
        key=lambda idx: (
            students[idx].get("priority_rank")
            if students[idx].get("priority_rank") is not None
            else priority_in_choices_by_id.get(students[idx]["id_str"].lower(), 10**6),
            idx,
        )
    )
    f4_set = set(f4_indices)
    r_priority = len(f4_indices)

    # Convert raw values into consistent contiguous per-subject ranks:
    # - F4 repeaters occupy ranks 1..R across every subject
    # - Matched F3 students occupy contiguous ranks R+1..R+N_matched
    # - Unmatched F3 students (excluded candidates) follow after R+N_matched
    order_ranks: dict[str, dict[str, int]] = {st["id_str"]: {} for st in students}
    order_raw: dict[str, dict[str, float | int | str | None]] = {st["id_str"]: {} for st in students}
    matched_per_subject: dict[str, int] = {}
    matched_students_set: set[int] = set(matched_row_students)

    higher_is_better = effective_value_type == "mark"

    all_rank_keys = list(subjects) + [mk for mk in math_order_keys if mk not in subjects]
    for subj in all_rank_keys:
        subj_map = raw_values[subj]
        matched_count = 0

        # 1. Assign top ranks 1..R to F4 repeaters
        for p_rank, f_idx in enumerate(f4_indices, start=1):
            fid = students[f_idx]["id_str"]
            order_ranks[fid][subj] = p_rank
            if effective_value_type == "mark":
                order_raw[fid][subj] = "F4 Priority"
            else:
                order_raw[fid][subj] = p_rank

        # 2. Sort participating non-F4 students
        scored: list[tuple[int, float, float, int, int]] = []
        is_extra_math_key = subj in math_order_keys and subj not in subjects
        for idx in range(n_students):
            if idx in f4_set:
                continue
            val = subj_map.get(idx)
            if val is None and idx in overall_values and detected_format != "master_marksheet" and not is_extra_math_key:
                val = overall_values[idx]
            is_matched_stu = (idx in matched_row_students) or (val is not None)
            is_missing_mm = detected_format == "master_marksheet" and (subj, idx) in missing_score_cells
            if val is not None:
                matched_count += 1
                matched_students_set.add(idx)
                primary = 1e11 if is_missing_mm else (-val if higher_is_better else val)
                if detected_format == "master_marksheet" and idx in missing_overall_students:
                    tie_ov = 1e11
                else:
                    ov_val = overall_values.get(idx)
                    tie_ov = (-ov_val if higher_is_better else ov_val) if ov_val is not None else 1e12
                r_tie = row_order_idx.get(idx, idx)
                scored.append((0, primary, tie_ov, r_tie, idx))
                if is_missing_mm:
                    order_raw[students[idx]["id_str"]][subj] = None
                else:
                    raw_clean: float | int = (
                        int(val)
                        if float(val).is_integer()
                        else round(val, 3 if detected_format == "master_marksheet" else 2)
                    )
                    order_raw[students[idx]["id_str"]][subj] = raw_clean
            elif is_matched_stu:
                matched_count += 1
                matched_students_set.add(idx)
                ov_val = overall_values.get(idx)
                tie_ov = (-ov_val if higher_is_better else ov_val) if ov_val is not None else 1e12
                scored.append((0, 1e11, tie_ov, row_order_idx.get(idx, idx), idx))
                order_raw[students[idx]["id_str"]][subj] = None
            else:
                scored.append((1, 1e12, 1e12, idx, idx))
                order_raw[students[idx]["id_str"]][subj] = None

        scored.sort()
        for rank_pos, (_, _, _, _, idx) in enumerate(scored, start=r_priority + 1):
            order_ranks[students[idx]["id_str"]][subj] = rank_pos
        matched_per_subject[subj] = matched_count + r_priority

    # Identify F3 students present in Choices but absent from Marksheet / Allocation Order
    missing_from_order_ids: list[str] = []
    excluded_candidates: list[dict[str, Any]] = []
    if len(matched_students_set) > 0:
        src_label = "Master Marksheet" if detected_format == "master_marksheet" else "Allocation Order"
        for idx, st in enumerate(students):
            if idx in f4_set or idx in matched_students_set:
                continue
            missing_from_order_ids.append(st["id_str"])
            excluded_candidates.append(
                {
                    "id": st["id"],
                    "id_str": st["id_str"],
                    "class": st["class"],
                    "num": st["num"],
                    "name": st["name"],
                    "chi_name": st["chi_name"],
                    "reason": st.get("exclude_reason") or f"Absent from {src_label}",
                }
            )

    active_math_keys = [
        mk for mk in math_order_keys
        if any(
            (mk, idx) not in missing_score_cells
            for idx in raw_values.get(mk, {})
        )
    ]
    has_math_order = len(active_math_keys) > 0
    primary_math_key = (
        MATH_ORDER_KEY if MATH_ORDER_KEY in active_math_keys
        else (active_math_keys[0] if active_math_keys else None)
    )
    math_order_ranks_out = (
        {sid: order_ranks[sid][primary_math_key] for sid in order_ranks if primary_math_key in order_ranks[sid]}
        if primary_math_key
        else {}
    )
    math_order_raw_out = (
        {sid: order_raw[sid].get(primary_math_key) for sid in order_raw if primary_math_key in order_raw[sid]}
        if primary_math_key
        else {}
    )

    return {
        "active": len(matched_students_set) > 0 or r_priority > 0,
        "detected_format": detected_format,
        "value_type": effective_value_type,
        "filename": filename,
        "matched_per_subject": matched_per_subject,
        "total_matched_students": len(matched_students_set),
        "marksheet_rows_total": marksheet_rows_total,
        "unmatched_ids": unmatched_ids[:50],
        "unmatched_id_count": len(unmatched_ids),
        "unmatched_subjects": unmatched_subjects,
        "has_overall_fallback": has_overall_fallback,
        "order_ranks": order_ranks,
        "order_raw": order_raw,
        "has_math_order": has_math_order,
        "math_order_keys": active_math_keys,
        "math_order_ranks": math_order_ranks_out,
        "math_order_raw": math_order_raw_out,
        "missing_from_order_ids": missing_from_order_ids,
        "excluded_candidates": excluded_candidates,
        "f4_repeater_ids": [students[idx]["id_str"] for idx in f4_indices],
        "detected_priority_entrants": detected_priority_entrants,
        "formula_rules": formula_rules,
        "available_columns": available_columns,
        "default_formulas": default_formulas,
        "active_formulas": active_formulas,
        "tie_breaker": effective_tie_breaker,
        "default_tie_breaker": default_tie_breaker,
        "is_customized": is_customized,
    }


def parse_f4_repeaters(
    data: bytes,
    filename: str,
    subjects: list[str],
) -> dict[str, Any]:
    """Parse structured F4 Repeater / Priority Entrant preferences and align them to cohort subjects."""
    parsed = parse_student_choices(data, filename)
    src_subjs = parsed["subjects"]
    src_map: dict[str, int] = {}
    for i, s in enumerate(src_subjs):
        src_map[s.lower()] = i
        src_map[canonicalize_subject_name(s).lower()] = i

    aligned_indices: list[int] = []
    missing_subjs: list[str] = []
    for subj in subjects:
        s_i = src_map.get(subj.lower())
        if s_i is None:
            s_i = src_map.get(canonicalize_subject_name(subj).lower())
        if s_i is None:
            missing_subjs.append(subj)
        else:
            aligned_indices.append(s_i)

    if missing_subjs:
        raise ValueError(
            f"F4 Repeaters file is missing preference column(s) for: {', '.join(missing_subjs)}."
        )

    repeaters: list[dict[str, Any]] = []
    m_subj = len(subjects)
    for idx, st in enumerate(parsed["students"], start=1):
        orig_ranks = st["ranks"]
        # Re-normalize ranks across the cohort's offered subjects
        raw_r = [orig_ranks[i] for i in aligned_indices]
        order = sorted(range(m_subj), key=lambda k: (raw_r[k], k))
        norm_ranks = [0] * m_subj
        for pos, k in enumerate(order, start=1):
            norm_ranks[k] = pos
        repeaters.append(
            {
                **st,
                "ranks": norm_ranks,
                "excluded": False,
                "exclude_reason": "",
                "priority_tier": 1,
                "is_f4_repeater": True,
                "priority_rank": st.get("priority_rank") or idx,
            }
        )

    return {
        "filename": filename,
        "count": len(repeaters),
        "repeaters": repeaters,
        "validation": parsed["validation"],
    }


def prepare_cohort_and_order(
    students: list[dict[str, Any]],
    subjects: list[str],
    order_data: dict[str, Any] | None = None,
    excluded_ids: list[str] | set[str] | None = None,
    f4_repeaters: list[dict[str, Any]] | None = None,
    excluded_reasons: dict[str, str] | None = None,
) -> tuple[list[dict[str, Any]], dict[str, Any] | None, list[dict[str, Any]], int]:
    """Filter excluded F3 repeaters, merge F4 priority repeaters at ranks 1..R, and shift F3 ranks to R+1..R+N.

    Returns (active_students, effective_order_data, excluded_students_list, f4_count).
    """
    excl_set = {str(x).strip() for x in (excluded_ids or []) if str(x).strip()}
    reasons_map = dict(excluded_reasons or {})
    n_subj = len(subjects)

    # Index explicit extra F4 repeaters by id_str (so they cleanly override or append without duplicating)
    extra_f4_by_id: dict[str, dict[str, Any]] = {}
    extra_f4_order: list[str] = []
    for raw_rep in (f4_repeaters or []):
        rep_id_str = _clean_id(raw_rep.get("id_str") or raw_rep.get("id"))
        cls_val = _clean_str(raw_rep.get("class")) or "4H"
        num_p = parse_rank_value(raw_rep.get("num"))
        num_val = num_p if num_p is not None else (len(extra_f4_order) + 1)
        if not rep_id_str:
            rep_id_str = f"{cls_val}-{num_val:02d}"
        id_out: int | str = int(rep_id_str) if rep_id_str.isdigit() else rep_id_str
        raw_ranks = list(raw_rep.get("ranks") or [])
        if len(raw_ranks) != n_subj:
            raise ValueError(
                f"F4 repeater '{rep_id_str}' must specify {n_subj} preference ranks (got {len(raw_ranks)})."
            )
        norm_ranks = [min(max(int(r), 1), n_subj) for r in raw_ranks]
        raw_rep_math = (
            raw_rep.get("math_module_choice")
            if raw_rep.get("math_module_choice") not in (None, "")
            else (raw_rep.get("math_module") if "math_module" in raw_rep else raw_rep.get("mathModule"))
        )
        rep_math_canon = normalize_math_module_choice(raw_rep_math)
        rep_obj: dict[str, Any] = {
            "class": cls_val,
            "num": num_val,
            "id": id_out,
            "id_str": rep_id_str,
            "name": _clean_str(raw_rep.get("name")) or f"F4 Repeater {rep_id_str}",
            "chi_name": _clean_str(raw_rep.get("chi_name")),
            "ranks": norm_ranks,
            "external_3rd": list(raw_rep.get("external_3rd") or []),
            "external_4th": list(raw_rep.get("external_4th") or []),
            "in_school_electives": raw_rep.get("in_school_electives"),
            "math_module": rep_math_canon,
            "math_module_choice": rep_math_canon,
            "email": _clean_str(raw_rep.get("email")),
            "excluded": False,
            "exclude_reason": "",
            "priority_tier": 1,
            "is_f4_repeater": True,
            "priority_rank": raw_rep.get("priority_rank"),
        }
        if rep_id_str in extra_f4_by_id:
            raise ValueError(f"Duplicate F4 student ID {rep_id_str}. Each repeater must appear only once.")
        extra_f4_order.append(rep_id_str)
        extra_f4_by_id[rep_id_str] = rep_obj

    excluded_students: list[dict[str, Any]] = []
    f4_list: list[dict[str, Any]] = []
    f3_list: list[dict[str, Any]] = []
    seen_active_ids: set[str] = set()

    for st in students:
        sid = str(st.get("id_str") or _clean_id(st.get("id")))
        if sid in extra_f4_by_id:
            # Explicit F4 repeater entry supersedes any cohort row with same ID
            continue
        is_excl = bool(st.get("excluded")) or (sid in excl_set)
        if is_excl:
            excluded_students.append(
                {
                    "id": st.get("id", sid),
                    "id_str": sid,
                    "class": str(st.get("class") or ""),
                    "num": int(st.get("num") or 0),
                    "name": str(st.get("name") or ""),
                    "chi_name": str(st.get("chi_name") or ""),
                    "reason": reasons_map.get(sid) or st.get("exclude_reason") or "F3 Repeater / Excluded",
                }
            )
            continue

        if _student_is_f4_priority(st):
            f4_list.append({**st, "id_str": sid, "priority_tier": 1, "is_f4_repeater": True, "excluded": False})
        else:
            f3_list.append({**st, "id_str": sid, "priority_tier": 2, "is_f4_repeater": False, "excluded": False})
        seen_active_ids.add(sid)

    for rid in extra_f4_order:
        if rid in excl_set:
            rep = extra_f4_by_id[rid]
            excluded_students.append(
                {
                    "id": rep["id"],
                    "id_str": rid,
                    "class": rep["class"],
                    "num": rep["num"],
                    "name": rep["name"],
                    "chi_name": rep["chi_name"],
                    "reason": reasons_map.get(rid) or "Excluded",
                }
            )
            continue
        if rid not in seen_active_ids:
            f4_list.append(extra_f4_by_id[rid])
            seen_active_ids.add(rid)

    # Sort F4 repeaters stably by explicit priority_rank if provided
    f4_list.sort(
        key=lambda item: (
            item["priority_rank"] if item.get("priority_rank") is not None else 10**6,
            item["class"],
            item["num"],
            item["id_str"],
        )
    )
    for p_idx, rep in enumerate(f4_list, start=1):
        rep["priority_rank"] = p_idx

    r_f4 = len(f4_list)
    active_students = f4_list + f3_list

    # Re-normalize per-subject allocation order so:
    # - F4 repeaters occupy exact ranks 1..R across every subject
    # - Participating F3 students occupy contiguous ranks R+1..R+N_f3
    has_active_order = bool(order_data and order_data.get("active"))
    if not has_active_order and r_f4 == 0:
        return active_students, order_data, excluded_students, 0

    src_ranks = (order_data.get("order_ranks") or {}) if has_active_order else {}
    src_raw = (order_data.get("order_raw") or {}) if has_active_order else {}
    val_type = (order_data.get("value_type") or "rank") if has_active_order else "rank"
    det_fmt = (order_data.get("detected_format") or "matrix_rank") if has_active_order else "f4_priority_only"

    new_order_ranks: dict[str, dict[str, int]] = {st["id_str"]: {} for st in active_students}
    new_order_raw: dict[str, dict[str, Any]] = {st["id_str"]: {} for st in active_students}
    matched_per_subject: dict[str, int] = {}

    src_math_keys: list[str] = []
    if has_active_order and order_data:
        for mk in (order_data.get("math_order_keys") or []):
            if mk in (MATH_ORDER_KEY, "M1", "M2") and mk not in subjects and mk not in src_math_keys:
                src_math_keys.append(mk)
        for mk in (MATH_ORDER_KEY, "M1", "M2"):
            if mk not in subjects and mk not in src_math_keys:
                if any(src_ranks.get(sid, {}).get(mk) is not None for sid in src_ranks):
                    src_math_keys.append(mk)
    src_math_ranks_top = (order_data.get("math_order_ranks") or {}) if (has_active_order and order_data) else {}
    src_math_raw_top = (order_data.get("math_order_raw") or {}) if (has_active_order and order_data) else {}
    if src_math_ranks_top and MATH_ORDER_KEY not in src_math_keys and MATH_ORDER_KEY not in subjects:
        src_math_keys.insert(0, MATH_ORDER_KEY)

    all_eff_keys = list(subjects) + src_math_keys
    for subj in all_eff_keys:
        # 1..R for F4 repeaters
        for p_idx, rep in enumerate(f4_list, start=1):
            rid = rep["id_str"]
            new_order_ranks[rid][subj] = p_idx
            new_order_raw[rid][subj] = "F4 Priority" if val_type == "mark" else p_idx

        # R+1..R+N_f3 for participating F3 students preserving their relative order
        f3_ordered: list[tuple[int, int, str]] = []
        for idx, st in enumerate(f3_list):
            sid = st["id_str"]
            orig_r = src_ranks.get(sid, {}).get(subj)
            if orig_r is None and subj == MATH_ORDER_KEY:
                orig_r = src_math_ranks_top.get(sid)
            f3_ordered.append((int(orig_r) if orig_r is not None else 10**9, idx, sid))
        f3_ordered.sort()
        for pos, (orig_r, _, sid) in enumerate(f3_ordered, start=r_f4 + 1):
            new_order_ranks[sid][subj] = pos
            raw_v = src_raw.get(sid, {}).get(subj) if has_active_order else None
            if raw_v is None and subj == MATH_ORDER_KEY and has_active_order:
                raw_v = src_math_raw_top.get(sid)
            new_order_raw[sid][subj] = raw_v

        matched_per_subject[subj] = r_f4 + sum(1 for orig_r, _, _ in f3_ordered if orig_r < 10**9)

    eff_has_math_order = bool(
        has_active_order
        and (
            (order_data and order_data.get("has_math_order"))
            or any(matched_per_subject.get(mk, 0) > r_f4 for mk in src_math_keys)
            or (src_math_keys and r_f4 > 0 and len(f3_list) == 0)
        )
    )
    eff_primary_mk = (
        MATH_ORDER_KEY if MATH_ORDER_KEY in src_math_keys
        else (src_math_keys[0] if src_math_keys else None)
    )
    eff_math_ranks = (
        {st["id_str"]: new_order_ranks[st["id_str"]][eff_primary_mk] for st in active_students}
        if (eff_has_math_order and eff_primary_mk)
        else {}
    )
    eff_math_raw = (
        {st["id_str"]: new_order_raw[st["id_str"]].get(eff_primary_mk) for st in active_students}
        if (eff_has_math_order and eff_primary_mk)
        else {}
    )

    effective_order: dict[str, Any] = {
        **(order_data or {}),
        "active": True,
        "detected_format": det_fmt,
        "value_type": val_type,
        "filename": (order_data.get("filename") if order_data else "") or ("F4 Priority Order" if r_f4 > 0 else ""),
        "matched_per_subject": matched_per_subject,
        "total_matched_students": r_f4 + sum(
            1 for st in f3_list if any(src_ranks.get(st["id_str"], {}).get(s) is not None for s in all_eff_keys)
        ) if has_active_order else r_f4,
        "order_ranks": new_order_ranks,
        "order_raw": new_order_raw,
        "has_math_order": eff_has_math_order,
        "math_order_keys": list(src_math_keys) if eff_has_math_order else [],
        "math_order_ranks": eff_math_ranks,
        "math_order_raw": eff_math_raw,
        "f4_repeater_ids": [rep["id_str"] for rep in f4_list],
    }
    return active_students, effective_order, excluded_students, r_f4


# ---------------------------------------------------------------------------
# Stage 2: Round 1 Baseline Loader & Student Appeal Parsers / Validators
# ---------------------------------------------------------------------------

DROP_NONE = "__NONE__"
ADD_EXTERNAL_3RD = "__EXTERNAL_3RD__"

FREE_CELL_RE = re.compile(r"^free(?:\s*\((.+?)\))?$", re.IGNORECASE)
EXT_PAREN_RE = re.compile(r"^(.+?)\s*\(\s*(?:external|ext|3rd(?:\s*ext)?)\s*\)$", re.IGNORECASE)
EXT_PLAIN_RE = re.compile(r"^(?:external|ext|n/?a|none|free|-|—|–)$", re.IGNORECASE)
SEC_SUFFIX_RE = re.compile(r"^(.+?)\s*\((\d+)\)$")
ORDER_CELL_RE = re.compile(r"^#(\d+)(?:\s*\((?:raw\s+)?([^)]+)\))?$")
BLOCK_SUBJ_HDR_RE = re.compile(r"^(.+?)[_\s]+subject$", re.IGNORECASE)
BLOCK_RANK_HDR_RE = re.compile(r"^(.+?)[_\s]+rank$", re.IGNORECASE)
BLOCK_ORDER_HDR_RE = re.compile(r"^(.+?)[_\s]+order$", re.IGNORECASE)
BLOCK_BARE_HDR_RE = re.compile(r"^(?:X|B|Block\s*)[1-5]$", re.IGNORECASE)

ROUND1_SEAT_HEADERS = ELECTIVE_COUNT_HEADERS | {
    "in_school_seats", "in-school seats", "in school seats",
    "in_school", "in school", "seats",
}
ROUND1_SKIP_PREF_HEADERS = (
    IGNORED_HEADERS
    | ROUND1_SEAT_HEADERS
    | GENERIC_EXTERNAL_HEADERS
    | MATH_MODULE_HEADERS
    | MATH_CHOICE_HEADERS
    | MATH_1ST_HEADERS
    | MATH_BACKUP_HEADERS
    | MATH_STATUS_HEADERS
    | MATH_ORDER_COL_HEADERS
    | {
        "assigned_ranks", "assigned ranks", "rank_sum", "rank sum",
        "top2_hits", "top3_hits", "top4_hits", "top5_hits",
        "top2 hits", "top3 hits", "top4 hits", "top5 hits",
        "primary_hits", "primary hits", "miss_count", "miss count",
        "max_miss_depth", "max miss depth",
        "change_status", "change status", "status", "appeal_status",
        "max_rank", "max rank",
    }
)


def format_appeal_subject_display(val: str | None) -> str:
    """Return human-readable label for a Drop/Add subject or special external sentinel."""
    if not val:
        return ""
    if val == DROP_NONE:
        return "None (add 3rd in-school)"
    if val == ADD_EXTERNAL_3RD:
        return "External 3rd (free block)"
    return str(val)


def _norm_sheet_key(name: str) -> str:
    return re.sub(r"[\s_-]+", "", _clean_str(name)).lower()


def _strip_section_suffix(subject_text: str) -> str:
    m = SEC_SUFFIX_RE.match(subject_text.strip())
    return m.group(1).strip() if m else subject_text.strip()


def _parse_order_cell(val: Any) -> tuple[int | None, Any]:
    s = _clean_str(val)
    if not s:
        return None, None
    m = ORDER_CELL_RE.match(s)
    if m:
        rank_i = int(m.group(1))
        raw_s = m.group(2).strip() if m.group(2) else None
        if raw_s is not None:
            fv = parse_float_value(raw_s)
            if fv is not None:
                raw_out: Any = int(fv) if fv.is_integer() else round(fv, 2)
            else:
                raw_out = raw_s
        else:
            raw_out = None
        return rank_i, raw_out
    rv = parse_rank_value(val)
    return rv, None


def _parse_round1_block_cell(subj_val: Any, rank_val: Any = None) -> dict[str, Any]:
    """Classify one Round 1 block cell as an in-school subject or an external/free slot."""
    s_raw = _clean_str(subj_val)
    r_raw = _clean_str(rank_val)
    r_low = r_raw.lower()
    rank_looks_ext = bool(
        r_low and (
            "ext" in r_low
            or "free" in r_low
            or r_low in {"-", "—", "–", "n/a", "na", "none"}
        )
    )

    if not s_raw:
        return {
            "subject": "External",
            "base_subject": None,
            "is_external": True,
            "external_subject": "External",
            "rank": None,
            "rank_ordinal": "3rd (Ext)",
        }

    m_free = FREE_CELL_RE.match(s_raw)
    if m_free:
        ext_name = m_free.group(1).strip() if m_free.group(1) else "External"
        if ext_name.lower() in {"external", "ext", "free", ""}:
            ext_name = "External"
        disp = f"{ext_name} (External)" if ext_name != "External" else "External"
        return {
            "subject": disp,
            "base_subject": None,
            "is_external": True,
            "external_subject": ext_name,
            "rank": None,
            "rank_ordinal": "3rd (Ext)",
        }

    m_ext = EXT_PAREN_RE.match(s_raw)
    if m_ext:
        ext_name = m_ext.group(1).strip()
        if ext_name.lower() in {"free", "external", "ext", ""}:
            ext_name = "External"
        disp = f"{ext_name} (External)" if ext_name != "External" else "External"
        return {
            "subject": disp,
            "base_subject": None,
            "is_external": True,
            "external_subject": ext_name,
            "rank": None,
            "rank_ordinal": "3rd (Ext)",
        }

    if EXT_PLAIN_RE.match(s_raw):
        return {
            "subject": "External",
            "base_subject": None,
            "is_external": True,
            "external_subject": "External",
            "rank": None,
            "rank_ordinal": "3rd (Ext)",
        }

    base_subj = _strip_section_suffix(s_raw)
    r_parsed = None if rank_looks_ext else parse_rank_value(rank_val)
    return {
        "subject": base_subj,
        "base_subject": base_subj,
        "section_label": s_raw,
        "is_external": False,
        "external_subject": None,
        "rank": r_parsed,
        "rank_ordinal": rank_ordinal(r_parsed) if r_parsed is not None else "",
    }


def _parse_external_elective_summary_cell(val: Any) -> tuple[list[str], list[str]]:
    """Parse an exported External_Elective column like 'Music (3rd), PE (4th)'."""
    text = _clean_str(val)
    if not text:
        return [], []
    low = text.lower()
    if low in {"no", "none", "n/a", "na", "-", "—", "–", "nil", "0"}:
        return [], []

    ext_3rd: list[str] = []
    ext_4th: list[str] = []
    for chunk in re.split(r"[,;]+", text):
        c = chunk.strip()
        if not c:
            continue
        m3 = re.match(r"^(.+?)\s*\(\s*(?:3rd|third|replace\w*|1\s*slot|2\s*slots?)\s*\)$", c, re.IGNORECASE)
        if m3:
            lbl = m3.group(1).strip()
            if lbl and lbl not in ext_3rd:
                ext_3rd.append(lbl)
            continue
        m4 = re.match(r"^(.+?)\s*\(\s*(?:4th|5th|fourth|fifth|extra|additional)\s*\)$", c, re.IGNORECASE)
        if m4:
            lbl = m4.group(1).strip()
            if lbl and lbl not in ext_4th:
                ext_4th.append(lbl)
            continue
        kind, lbl = _parse_external_cell("External", c)
        if kind == "3rd" and lbl and lbl not in ext_3rd:
            ext_3rd.append(lbl)
        elif kind == "4th" and lbl and lbl not in ext_4th:
            ext_4th.append(lbl)
    return ext_3rd, ext_4th


def _build_extended_student_lookup(
    students: list[dict[str, Any]],
) -> tuple[dict[str, int], dict[tuple[str, int], int], dict[str, int], set[str]]:
    """Build ID / Class-# / (Class, #) plus unique Name / Chinese-name lookup maps."""
    by_key, by_cls_num = _build_student_lookup(students)
    name_counts: dict[str, list[int]] = {}
    for idx, st in enumerate(students):
        for field in ("name", "chi_name"):
            nm = re.sub(r"\s+", " ", _clean_str(st.get(field))).strip().lower()
            if nm:
                name_counts.setdefault(nm, []).append(idx)
    by_unique_name: dict[str, int] = {}
    ambiguous_names: set[str] = set()
    for nm, idxs in name_counts.items():
        if len(idxs) == 1:
            by_unique_name[nm] = idxs[0]
        else:
            ambiguous_names.add(nm)
    return by_key, by_cls_num, by_unique_name, ambiguous_names


def _recompute_baseline_cutoffs(baseline: dict[str, Any]) -> None:
    """Recompute per-class and per-subject Round 1 cutoffs from baseline students and order."""
    order = baseline.get("order")
    merit_active = bool(order and order.get("active"))
    baseline["merit_active"] = merit_active
    baseline["merit_value_type"] = order.get("value_type") if merit_active else None
    order_ranks = order.get("order_ranks") if merit_active else None
    order_raw = order.get("order_raw") if merit_active else None

    subjects = baseline["subjects"]
    subj_admitted: dict[str, list[tuple[int, str]]] = {s: [] for s in subjects}
    blk_subj_admitted: dict[tuple[str, str], list[tuple[int, str]]] = {}

    for st in baseline["students"]:
        sid = st["id_str"]
        st_ranks = order_ranks.get(sid, {}) if order_ranks else {}
        st_raw = order_raw.get(sid, {}) if order_raw else {}
        for asgn in st["round1_assignments"]:
            if asgn.get("is_external"):
                asgn["merit_rank"] = None
                asgn["merit_raw"] = None
                continue
            subj = asgn["subject"]
            if merit_active:
                mr = st_ranks.get(subj)
                mraw = st_raw.get(subj)
                asgn["merit_rank"] = int(mr) if mr is not None else None
                asgn["merit_raw"] = mraw
            mr_val = asgn.get("merit_rank")
            if mr_val is not None:
                subj_admitted.setdefault(subj, []).append((int(mr_val), sid))
                blk_subj_admitted.setdefault((asgn["block"], subj), []).append((int(mr_val), sid))

    subj_enrolled: dict[str, int] = {s: 0 for s in subjects}
    subj_cap: dict[str, int] = {s: 0 for s in subjects}
    for bc in baseline["block_classes"]:
        s = bc["subject"]
        subj_enrolled[s] = subj_enrolled.get(s, 0) + int(bc["enrolled"])
        subj_cap[s] = subj_cap.get(s, 0) + int(bc["cap"])
        admitted = blk_subj_admitted.get((bc["block"], s), [])
        if admitted:
            worst_rank, worst_sid = max(admitted, key=lambda x: x[0])
            bc["cutoff_rank"] = worst_rank
            if order_raw:
                bc["cutoff_raw"] = order_raw.get(worst_sid, {}).get(s)

    cutoffs: dict[str, dict[str, Any]] = {}
    for s in subjects:
        admitted = subj_admitted.get(s, [])
        cutoff_r: int | None = None
        cutoff_raw: Any = None
        if admitted:
            cutoff_r, worst_sid = max(admitted, key=lambda x: x[0])
            if order_raw:
                cutoff_raw = order_raw.get(worst_sid, {}).get(s)
        elif baseline.get("subject_cutoffs", {}).get(s):
            prev = baseline["subject_cutoffs"][s]
            cutoff_r = prev.get("cutoff_rank")
            cutoff_raw = prev.get("cutoff_raw")
        cutoffs[s] = {
            "subject": s,
            "enrolled": subj_enrolled.get(s, 0),
            "total_cap": subj_cap.get(s, 0),
            "oversubscribed": subj_enrolled.get(s, 0) >= subj_cap.get(s, 0) and subj_cap.get(s, 0) > 0,
            "cutoff_rank": cutoff_r,
            "cutoff_raw": cutoff_raw,
            "value_type": baseline["merit_value_type"],
        }
    baseline["subject_cutoffs"] = cutoffs

    # Update Math Extended Part (M1/M2) baseline enrollment, student ranks, and cut-offs
    m1_cap = normalize_math_module_cap(baseline.get("m1_cap"), default=DEFAULT_MATH_MODULE_CAP)
    m2_cap = normalize_math_module_cap(baseline.get("m2_cap"), default=DEFAULT_MATH_MODULE_CAP)
    baseline["m1_cap"] = m1_cap
    baseline["m2_cap"] = m2_cap

    has_math_ord = bool(
        merit_active
        and order
        and (
            order.get("has_math_order")
            or order.get("math_order_ranks")
            or any(
                any(k in (order_ranks.get(st["id_str"], {}) if order_ranks else {}) for k in (MATH_ORDER_KEY, "M1", "M2"))
                for st in baseline["students"]
            )
        )
    )
    math_ranks_top = (order.get("math_order_ranks") or {}) if (merit_active and order) else {}
    math_raw_top = (order.get("math_order_raw") or {}) if (merit_active and order) else {}

    m1_enr = m2_enr = 0
    m1_admitted: list[tuple[int, Any]] = []
    m2_admitted: list[tuple[int, Any]] = []
    any_math_choice_or_mod = False
    for st in baseline["students"]:
        sid = st["id_str"]
        assigned_mm = normalize_assigned_math_module(
            st.get("assigned_math_module") if "assigned_math_module" in st else st.get("math_module")
        )
        choice_mm = normalize_math_module_choice(
            st.get("math_module_choice") if "math_module_choice" in st else st.get("math_module")
        )
        if assigned_mm or choice_mm:
            any_math_choice_or_mod = True
        st["assigned_math_module"] = assigned_mm
        st["math_module"] = assigned_mm
        if "math_module_choice" not in st:
            st["math_module_choice"] = choice_mm

        if has_math_ord:
            st_r = order_ranks.get(sid, {}) if order_ranks else {}
            st_w = order_raw.get(sid, {}) if order_raw else {}
            mr_key = assigned_mm if (assigned_mm in st_r) else (MATH_ORDER_KEY if MATH_ORDER_KEY in st_r else ("M1" if "M1" in st_r else ("M2" if "M2" in st_r else None)))
            mr_val = st_r.get(mr_key) if mr_key else math_ranks_top.get(sid)
            mw_val = st_w.get(mr_key) if mr_key else math_raw_top.get(sid)
            st["math_order_rank"] = int(mr_val) if mr_val is not None else None
            st["math_raw_score"] = mw_val
        mr_cur = st.get("math_order_rank")
        mw_cur = st.get("math_raw_score")
        if assigned_mm == "M1":
            m1_enr += 1
            if mr_cur is not None:
                m1_admitted.append((int(mr_cur), mw_cur))
        elif assigned_mm == "M2":
            m2_enr += 1
            if mr_cur is not None:
                m2_admitted.append((int(mr_cur), mw_cur))

    prev_ms = dict(baseline.get("math_summary") or {})
    m1_cut_r, m1_cut_raw = (max(m1_admitted, key=lambda x: x[0]) if m1_admitted else (prev_ms.get("m1_cutoff_rank"), prev_ms.get("m1_cutoff_raw")))
    m2_cut_r, m2_cut_raw = (max(m2_admitted, key=lambda x: x[0]) if m2_admitted else (prev_ms.get("m2_cutoff_rank"), prev_ms.get("m2_cutoff_raw")))
    if has_math_ord:
        if not m1_admitted:
            m1_cut_r, m1_cut_raw = None, None
        if not m2_admitted:
            m2_cut_r, m2_cut_raw = None, None
    demand_m = summarize_math_demand(baseline["students"], m1_cap=m1_cap, m2_cap=m2_cap)
    any_math_ord_val = has_math_ord or any(st.get("math_order_rank") is not None for st in baseline["students"])
    baseline["math_summary"] = {
        **prev_ms,
        "m1_cap": m1_cap,
        "m2_cap": m2_cap,
        "m1_enrolled": m1_enr,
        "m2_enrolled": m2_enr,
        "m1_vacancies": max(0, m1_cap - m1_enr),
        "m2_vacancies": max(0, m2_cap - m2_enr),
        "m1_1st_demand": demand_m["m1_1st"],
        "m2_1st_demand": demand_m["m2_1st"],
        "m1_backup_demand": demand_m["m1_backup"],
        "m2_backup_demand": demand_m["m2_backup"],
        "total_applicants": demand_m["total_applicants"],
        "m1_cutoff_rank": m1_cut_r,
        "m1_cutoff_raw": m1_cut_raw,
        "m2_cutoff_rank": m2_cut_r,
        "m2_cutoff_raw": m2_cut_raw,
        "has_math_order": any_math_ord_val,
        "math_value_type": baseline.get("merit_value_type") if has_math_ord else prev_ms.get("math_value_type"),
        "priority_source": "Math result" if any_math_ord_val else "Preferences only",
        "has_math_data": any_math_choice_or_mod or m1_enr > 0 or m2_enr > 0,
    }


def baseline_from_stage1_scenario(
    scenario: dict[str, Any],
    order_data: dict[str, Any] | None = None,
    cohort_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Convert a solved Stage 1 scenario payload into the canonical Stage 2 baseline schema."""
    block_names = list(scenario["block_names"])
    n_blocks = len(block_names)
    offered_subjects = list(scenario.get("offered_subjects") or [])
    if not offered_subjects:
        seen_s: list[str] = []
        for bn in block_names:
            for item in scenario.get("blocks", {}).get(bn, []):
                if item["subject"] not in seen_s:
                    seen_s.append(item["subject"])
        offered_subjects = seen_s

    # Group per-block section entries into (block, subject) slots
    block_classes: list[dict[str, Any]] = []
    subject_caps: dict[str, int] = {}
    for b_idx, bn in enumerate(block_names):
        grouped: dict[str, dict[str, Any]] = {}
        order_subjs: list[str] = []
        for entry in scenario.get("blocks", {}).get(bn, []):
            s = entry["subject"]
            if s not in grouped:
                order_subjs.append(s)
                grouped[s] = {
                    "block": bn,
                    "block_idx": b_idx,
                    "subject": s,
                    "sections": 0,
                    "per_section_cap": int(entry["cap"]),
                    "cap": 0,
                    "enrolled": 0,
                    "section_labels": [],
                    "cutoff_rank": entry.get("cutoff_rank"),
                    "cutoff_raw": entry.get("cutoff_raw"),
                }
            g = grouped[s]
            g["sections"] += 1
            g["cap"] += int(entry["cap"])
            g["enrolled"] += int(entry["enrolled"])
            g["section_labels"].append(entry.get("section_label") or s)
            if entry.get("cutoff_rank") is not None:
                if g["cutoff_rank"] is None or int(entry["cutoff_rank"]) > int(g["cutoff_rank"]):
                    g["cutoff_rank"] = int(entry["cutoff_rank"])
                    g["cutoff_raw"] = entry.get("cutoff_raw")
            subject_caps[s] = int(entry["cap"])
        for s in order_subjs:
            block_classes.append(grouped[s])

    classes: list[str] = []
    class_counts: dict[str, int] = {}
    students_out: list[dict[str, Any]] = []
    has_ranks = True
    reduced_cnt = 0
    extra_cnt = 0

    cohort_math_by_id: dict[str, str] = {}
    if isinstance(cohort_data, dict):
        for cst in cohort_data.get("students") or []:
            csid = str(cst.get("id_str") or _clean_id(cst.get("id")))
            raw_cmm = (
                cst.get("math_module_choice")
                if cst.get("math_module_choice") not in (None, "")
                else (cst.get("math_module") if "math_module" in cst else cst.get("mathModule"))
            )
            cmm = normalize_math_module_choice(raw_cmm)
            if csid and cmm:
                cohort_math_by_id[csid] = cmm

    for st in scenario.get("students", []):
        cls_val = str(st["class"])
        if cls_val not in class_counts:
            classes.append(cls_val)
            class_counts[cls_val] = 0
        class_counts[cls_val] += 1

        all_ranks_raw = st.get("all_ranks")
        parsed_ranks: list[int] | None = None
        if all_ranks_raw and len(all_ranks_raw) == len(offered_subjects):
            r_ints = [parse_rank_value(v) for v in all_ranks_raw]
            if all(r is not None for r in r_ints):
                parsed_ranks = [int(r) for r in r_ints if r is not None]
        if parsed_ranks is None:
            has_ranks = False

        r1_asgns: list[dict[str, Any]] = []
        for a in st.get("assignments", []):
            is_ext = bool(a.get("is_external"))
            r1_asgns.append(
                {
                    "block": a["block"],
                    "subject": a["subject"],
                    "is_external": is_ext,
                    "external_subject": a.get("external_subject") if is_ext else None,
                    "rank": a.get("rank"),
                    "rank_ordinal": a.get("rank_ordinal") or ("3rd (Ext)" if is_ext else ""),
                    "merit_rank": a.get("merit_rank"),
                    "merit_raw": a.get("merit_raw"),
                }
            )

        req_k = int(st.get("required_electives") or sum(1 for a in r1_asgns if not a["is_external"]))
        ext_3rd = list(st.get("external_3rd") or [])
        ext_4th = list(st.get("external_4th") or [])
        if req_k < n_blocks or ext_3rd:
            reduced_cnt += 1
        if ext_4th:
            extra_cnt += 1

        is_f4 = _student_is_f4_priority(st)
        sid_str = str(st.get("id_str") or _clean_id(st["id"]))
        has_explicit_assigned = "assigned_math_module" in st
        raw_assigned_mm = st.get("assigned_math_module") if has_explicit_assigned else st.get("math_module")
        assigned_mm = normalize_assigned_math_module(raw_assigned_mm)
        raw_choice_mm = (
            st.get("math_module_choice")
            if st.get("math_module_choice") not in (None, "")
            else (
                cohort_math_by_id.get(sid_str, "")
                or (st.get("math_module") if not has_explicit_assigned else "")
                or assigned_mm
            )
        )
        choice_mm = normalize_math_module_choice(raw_choice_mm)
        if not has_explicit_assigned and not assigned_mm and choice_mm in ("M1", "M2"):
            assigned_mm = choice_mm
        students_out.append(
            {
                "class": cls_val,
                "num": int(st["num"]),
                "id": st["id"],
                "id_str": sid_str,
                "name": str(st.get("name") or ""),
                "chi_name": str(st.get("chi_name") or ""),
                "required_electives": req_k,
                "external_3rd": ext_3rd,
                "external_4th": ext_4th,
                "external_elective": str(st.get("external_elective") or ""),
                "math_module": assigned_mm,
                "assigned_math_module": assigned_mm,
                "math_module_choice": choice_mm,
                "math_choice_hit": str(st.get("math_choice_hit") or ""),
                "math_order_rank": st.get("math_order_rank"),
                "math_raw_score": st.get("math_raw_score"),
                "priority_tier": 1 if is_f4 else 2,
                "is_f4_repeater": is_f4,
                "priority_rank": st.get("priority_rank"),
                "round1_assignments": r1_asgns,
                "ranks": parsed_ranks,
            }
        )

    subject_cutoffs: dict[str, dict[str, Any]] = {}
    for sc_item in scenario.get("subject_cutoffs") or []:
        subject_cutoffs[sc_item["subject"]] = dict(sc_item)

    active_order = order_data if (order_data and order_data.get("active")) else None
    merit_active = bool(active_order) or bool(scenario.get("merit_active"))
    excluded_students = list(scenario.get("excluded_students") or [])
    f4_cnt = sum(1 for st in students_out if st["is_f4_repeater"])

    sc_ms = scenario.get("math_summary") or {}
    m1_cap_val = normalize_math_module_cap(
        scenario.get("m1_cap") if scenario.get("m1_cap") is not None else sc_ms.get("m1_cap"),
        default=DEFAULT_MATH_MODULE_CAP,
    )
    m2_cap_val = normalize_math_module_cap(
        scenario.get("m2_cap") if scenario.get("m2_cap") is not None else sc_ms.get("m2_cap"),
        default=DEFAULT_MATH_MODULE_CAP,
    )

    baseline: dict[str, Any] = {
        "source": "stage1_live",
        "filename": str(cohort_data.get("filename") if cohort_data else scenario.get("label") or "Round 1 Scenario"),
        "scenario_label": str(scenario.get("label") or "Round 1 Allocation"),
        "block_names": block_names,
        "n_blocks": n_blocks,
        "subjects": offered_subjects,
        "excluded_subjects": list(scenario.get("excluded_subjects") or []),
        "excluded_students": excluded_students,
        "f4_repeaters_count": f4_cnt,
        "ranks_shifted": bool(scenario.get("ranks_shifted")),
        "has_preference_ranks": has_ranks and len(students_out) > 0,
        "has_external_electives": reduced_cnt > 0 or extra_cnt > 0,
        "reduced_load_students": reduced_cnt,
        "extra_elective_students": extra_cnt,
        "total_students": len(students_out),
        "classes": classes,
        "class_counts": class_counts,
        "block_classes": block_classes,
        "subject_caps": subject_caps,
        "subject_cutoffs": subject_cutoffs,
        "m1_cap": m1_cap_val,
        "m2_cap": m2_cap_val,
        "math_summary": dict(sc_ms) if sc_ms else {},
        "students": students_out,
        "merit_active": merit_active,
        "merit_value_type": (active_order.get("value_type") if active_order else scenario.get("merit_value_type")),
        "order": active_order,
        "warnings": [],
    }
    _recompute_baseline_cutoffs(baseline)
    return baseline


def _extract_block_caps_from_summary(
    grid: list[list[Any]],
    block_names: list[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Scan a Summary worksheet for the Block Timetable & Class Sizes table."""
    bn_by_lower = {bn.lower(): bn for bn in block_names}
    found: dict[tuple[str, str], dict[str, Any]] = {}

    for r_idx, row in enumerate(grid):
        norms = [_norm_header(c) for c in row]
        col_blk = next((i for i, h in enumerate(norms) if h == "block"), None)
        col_subj = next((i for i, h in enumerate(norms) if h in {"subject", "class / subject", "elective"}), None)
        col_cap = next((i for i, h in enumerate(norms) if h in {"cap", "max", "capacity", "max_size", "max size"}), None)
        col_cut = next((i for i, h in enumerate(norms) if "cut-off" in h or "cutoff" in h), None)
        if col_blk is None or col_subj is None or col_cap is None:
            continue

        for data_row in grid[r_idx + 1 :]:
            if not data_row or all(c is None or _clean_str(c) == "" for c in data_row):
                break
            b_raw = _clean_str(data_row[col_blk]) if col_blk < len(data_row) else ""
            if b_raw.lower() not in bn_by_lower:
                break
            bn = bn_by_lower[b_raw.lower()]
            s_raw = _clean_str(data_row[col_subj]) if col_subj < len(data_row) else ""
            if not s_raw or s_raw.lower().startswith(("external", "free")):
                continue
            cap_val = parse_rank_value(data_row[col_cap]) if col_cap < len(data_row) else None
            if cap_val is None:
                continue
            base_s = _strip_section_suffix(s_raw)
            key = (bn, base_s.lower())
            rec = found.setdefault(
                key,
                {
                    "block": bn,
                    "subject": base_s,
                    "sections": 0,
                    "per_section_cap": cap_val,
                    "cap": 0,
                    "section_labels": [],
                    "cutoff_rank": None,
                    "cutoff_raw": None,
                },
            )
            rec["sections"] += 1
            rec["cap"] += cap_val
            rec["per_section_cap"] = cap_val
            rec["section_labels"].append(s_raw)
            if col_cut is not None and col_cut < len(data_row):
                cr, craw = _parse_order_cell(data_row[col_cut])
                if cr is not None and (rec["cutoff_rank"] is None or cr > rec["cutoff_rank"]):
                    rec["cutoff_rank"] = cr
                    rec["cutoff_raw"] = craw
        if found:
            break
    return found


def _extract_block_caps_from_rosters(
    roster_grids: list[tuple[str, list[list[Any]]]],
    block_names: list[str],
) -> dict[tuple[str, str], dict[str, Any]]:
    """Extract (block, subject) caps and section counts from Block_Rosters / X1 Rosters sheets."""
    bn_by_lower = {bn.lower(): bn for bn in block_names}
    seen_sections: dict[tuple[str, str, str], int] = {}  # (bn, base_s_lower, sec_label) -> cap
    base_name_map: dict[str, str] = {}

    for _, grid in roster_grids:
        header_idx = -1
        for r_idx, row in enumerate(grid[:10]):
            norms = [_norm_header(c) for c in row]
            if "block" in norms and "subject" in norms:
                header_idx = r_idx
                break
        if header_idx < 0:
            continue
        norms = [_norm_header(c) for c in grid[header_idx]]
        col_blk = norms.index("block")
        col_subj = norms.index("subject")
        col_cap = next((i for i, h in enumerate(norms) if h in {"cap", "max", "capacity", "max_size"}), None)
        if col_cap is None:
            continue

        for row in grid[header_idx + 1 :]:
            if not row or col_blk >= len(row) or col_subj >= len(row):
                continue
            b_raw = _clean_str(row[col_blk])
            if b_raw.lower() not in bn_by_lower:
                continue
            bn = bn_by_lower[b_raw.lower()]
            s_raw = _clean_str(row[col_subj])
            if not s_raw or s_raw.lower().startswith(("external", "free")):
                continue
            cap_val = parse_rank_value(row[col_cap]) if col_cap < len(row) else None
            if cap_val is None:
                continue
            base_s = _strip_section_suffix(s_raw)
            base_name_map.setdefault(base_s.lower(), base_s)
            seen_sections[(bn, base_s.lower(), s_raw)] = cap_val

    found: dict[tuple[str, str], dict[str, Any]] = {}
    for (bn, base_l, sec_lbl), cap_val in seen_sections.items():
        key = (bn, base_l)
        rec = found.setdefault(
            key,
            {
                "block": bn,
                "subject": base_name_map[base_l],
                "sections": 0,
                "per_section_cap": cap_val,
                "cap": 0,
                "section_labels": [],
                "cutoff_rank": None,
                "cutoff_raw": None,
            },
        )
        rec["sections"] += 1
        rec["cap"] += cap_val
        rec["per_section_cap"] = cap_val
        rec["section_labels"].append(sec_lbl)
    return found


def _extract_math_caps_from_summary(
    grid: list[list[Any]],
) -> dict[str, dict[str, Any]]:
    """Scan a Summary / Appeal_Summary worksheet for the Extended Mathematics (M1 / M2) table."""
    found: dict[str, dict[str, Any]] = {}
    for r_idx, row in enumerate(grid):
        norms = [_norm_header(c) for c in row]
        col_mod = next((i for i, h in enumerate(norms) if h in {"module", "math module", "math_module"}), None)
        col_cap = next((i for i, h in enumerate(norms) if h in {"cap", "max", "capacity", "max_size", "max size"}), None)
        col_cut = next((i for i, h in enumerate(norms) if "final_cut" in h or "final cut" in h), None)
        if col_cut is None:
            col_cut = next((i for i, h in enumerate(norms) if "cut-off" in h or "cutoff" in h), None)
        if col_mod is None or col_cap is None:
            continue
        for data_row in grid[r_idx + 1 :]:
            if not data_row or all(c is None or _clean_str(c) == "" for c in data_row):
                break
            m_raw = _clean_str(data_row[col_mod]).upper() if col_mod < len(data_row) else ""
            if m_raw not in ("M1", "M2"):
                if found:
                    break
                continue
            raw_cap = data_row[col_cap] if col_cap < len(data_row) else None
            try:
                cap_v = normalize_math_module_cap(raw_cap, default=DEFAULT_MATH_MODULE_CAP)
            except ValueError:
                continue
            cr, craw = (
                _parse_order_cell(data_row[col_cut])
                if (col_cut is not None and col_cut < len(data_row))
                else (None, None)
            )
            found[m_raw] = {"cap": cap_v, "cutoff_rank": cr, "cutoff_raw": craw}
        if found:
            break
    return found


def _extract_math_caps_from_rosters(
    roster_grids: list[tuple[str, list[list[Any]]]],
) -> dict[str, dict[str, Any]]:
    """Fallback scan of roster sheets for M1 / M2 caps (Block = 'Ext Math')."""
    found: dict[str, dict[str, Any]] = {}
    for _, grid in roster_grids:
        header_idx = -1
        for r_idx, row in enumerate(grid[:10]):
            norms = [_norm_header(c) for c in row]
            if "block" in norms and "subject" in norms:
                header_idx = r_idx
                break
        if header_idx < 0:
            continue
        norms = [_norm_header(c) for c in grid[header_idx]]
        col_blk = norms.index("block")
        col_subj = norms.index("subject")
        col_cap = next((i for i, h in enumerate(norms) if h in {"cap", "max", "capacity", "max_size"}), None)
        if col_cap is None:
            continue
        for row in grid[header_idx + 1 :]:
            if not row or col_blk >= len(row) or col_subj >= len(row):
                continue
            b_low = _clean_str(row[col_blk]).lower()
            s_up = _clean_str(row[col_subj]).upper()
            if s_up in ("M1", "M2") and b_low in {"ext math", "math", "extended math", "m1/m2"}:
                try:
                    cap_v = normalize_math_module_cap(row[col_cap], default=DEFAULT_MATH_MODULE_CAP)
                    found.setdefault(s_up, {"cap": cap_v, "cutoff_rank": None, "cutoff_raw": None})
                except ValueError:
                    pass
    return found


def _detect_round1_columns(
    grid: list[list[Any]],
) -> tuple[
    int,
    dict[str, int],
    list[tuple[str, int, int | None, int | None]],
    list[tuple[int, str]],
]:
    """Detect header row, identity columns, (block_name, subj_col, rank_col, order_col), and optional pref cols."""
    header_idx = -1
    for r_idx, row in enumerate(grid[:15]):
        non_empty = [c for c in row if _clean_str(c)]
        if len(non_empty) >= 4:
            header_idx = r_idx
            break
    if header_idx < 0:
        raise ValueError("Could not find a header row in the Round 1 result sheet.")

    header = grid[header_idx]
    id_cols: dict[str, int] = {}
    subj_cols_by_blk: list[tuple[str, int]] = []
    rank_col_by_blk_lower: dict[str, int] = {}
    order_col_by_blk_lower: dict[str, int] = {}
    bare_blk_cols: list[tuple[str, int]] = []
    other_cols: list[tuple[int, str]] = []
    used_cols: set[int] = set()

    for c_idx, raw_h in enumerate(header):
        h_str = _clean_str(raw_h)
        if not h_str:
            continue
        hn = _norm_header(h_str)

        if hn in MATH_ORDER_COL_HEADERS and "math_order" not in id_cols:
            id_cols["math_order"] = c_idx
            used_cols.add(c_idx)
            continue
        if hn in MATH_CHOICE_HEADERS and "math_choice" not in id_cols:
            id_cols["math_choice"] = c_idx
            used_cols.add(c_idx)
            continue
        if hn in MATH_STATUS_HEADERS and "math_status" not in id_cols:
            id_cols["math_status"] = c_idx
            used_cols.add(c_idx)
            continue

        m_subj = BLOCK_SUBJ_HDR_RE.match(h_str)
        if m_subj:
            subj_cols_by_blk.append((m_subj.group(1).strip(), c_idx))
            used_cols.add(c_idx)
            continue
        m_rank = BLOCK_RANK_HDR_RE.match(h_str)
        if m_rank:
            rank_col_by_blk_lower[m_rank.group(1).strip().lower()] = c_idx
            used_cols.add(c_idx)
            continue
        m_ord = BLOCK_ORDER_HDR_RE.match(h_str)
        if m_ord:
            order_col_by_blk_lower[m_ord.group(1).strip().lower()] = c_idx
            used_cols.add(c_idx)
            continue

        if hn in CLASS_HEADERS and "class" not in id_cols:
            id_cols["class"] = c_idx
            used_cols.add(c_idx)
        elif hn in NUM_HEADERS and "num" not in id_cols:
            id_cols["num"] = c_idx
            used_cols.add(c_idx)
        elif hn in ID_HEADERS and "id" not in id_cols:
            id_cols["id"] = c_idx
            used_cols.add(c_idx)
        elif hn in NAME_HEADERS and "name" not in id_cols:
            id_cols["name"] = c_idx
            used_cols.add(c_idx)
        elif hn in CHI_NAME_HEADERS and "chi_name" not in id_cols:
            id_cols["chi_name"] = c_idx
            used_cols.add(c_idx)
        elif hn in GENERIC_EXTERNAL_HEADERS and "external" not in id_cols:
            id_cols["external"] = c_idx
            used_cols.add(c_idx)
        elif _is_math_module_header(h_str):
            id_cols.setdefault("math_module", c_idx)
            used_cols.add(c_idx)
        elif _detect_single_math_module_col(h_str) is not None or _detect_math_pref_slot_header(h_str) is not None:
            used_cols.add(c_idx)
        elif hn in ROUND1_SEAT_HEADERS and "in_school_count" not in id_cols:
            id_cols["in_school_count"] = c_idx
            used_cols.add(c_idx)
        elif BLOCK_BARE_HDR_RE.match(h_str):
            bare_blk_cols.append((h_str.strip(), c_idx))
        elif hn in ROUND1_SKIP_PREF_HEADERS:
            used_cols.add(c_idx)
        else:
            other_cols.append((c_idx, h_str))

    block_specs: list[tuple[str, int, int | None, int | None]] = []
    if subj_cols_by_blk:
        for bn, sc_idx in subj_cols_by_blk:
            block_specs.append(
                (
                    bn,
                    sc_idx,
                    rank_col_by_blk_lower.get(bn.lower()),
                    order_col_by_blk_lower.get(bn.lower()),
                )
            )
    elif len(bare_blk_cols) >= 2:
        for bn, sc_idx in bare_blk_cols:
            used_cols.add(sc_idx)
            block_specs.append(
                (
                    bn,
                    sc_idx,
                    rank_col_by_blk_lower.get(bn.lower()),
                    order_col_by_blk_lower.get(bn.lower()),
                )
            )
    else:
        raise ValueError(
            "Could not detect Round 1 block assignment columns (expected headers like X1_Subject, X2_Subject, X3_Subject)."
        )

    if not (2 <= len(block_specs) <= 5):
        raise ValueError(f"Expected 2 to 5 Round 1 time blocks, detected {len(block_specs)} ({[b[0] for b in block_specs]}).")

    # Detect optional trailing preference rank columns (e.g. Phy, Chem, Bio, ...)
    data_rows = [
        row
        for row in grid[header_idx + 1 :]
        if row and any(c is not None and _clean_str(c) != "" for c in row)
    ]
    pref_cols: list[tuple[int, str]] = []
    for c_idx, h_str in other_cols:
        if c_idx in used_cols:
            continue
        non_empty = 0
        rank_like = 0
        for row in data_rows[:60]:
            if c_idx >= len(row):
                continue
            val = row[c_idx]
            if val is None or _clean_str(val) == "":
                continue
            non_empty += 1
            rv = parse_rank_value(val)
            if rv is not None and 1 <= rv <= max(30, len(other_cols) + 5):
                rank_like += 1
        if non_empty > 0 and rank_like / non_empty >= 0.5:
            pref_cols.append((c_idx, h_str))

    return header_idx, id_cols, block_specs, pref_cols


def parse_round1_result(
    data: bytes,
    filename: str,
    default_cap: int = 32,
    choices_data: dict[str, Any] | None = None,
    order_data: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Parse a saved Round 1 .xlsx workbook (web-app or Form A format) or students.csv into Stage 2 baseline."""
    sheets = read_spreadsheet_sheets(data, filename)
    if not sheets:
        raise ValueError("The uploaded Round 1 file contains no readable worksheets.")

    summary_grid: list[list[Any]] | None = None
    all_students_sheet: tuple[str, list[list[Any]]] | None = None
    roster_grids: list[tuple[str, list[list[Any]]]] = []
    class_sheets: list[tuple[str, list[list[Any]]]] = []
    excluded_sheet_grid: list[list[Any]] | None = None

    for sname, grid in sheets:
        if not grid or all(all(c is None or _clean_str(c) == "" for c in r) for r in grid):
            continue
        nk = _norm_sheet_key(sname)
        if nk in {"summary", "appealsummary"}:
            summary_grid = grid
        elif nk in {"allstudents", "allstudentsfinal"}:
            all_students_sheet = (sname, grid)
        elif "roster" in nk:
            roster_grids.append((sname, grid))
        elif nk == "excludedstudents":
            excluded_sheet_grid = grid
            continue
        elif nk in {"appealaudit", "timetablechanges"}:
            continue
        else:
            class_sheets.append((sname, grid))

    if all_students_sheet is not None:
        student_sheets = [all_students_sheet]
    elif len(sheets) == 1:
        student_sheets = [sheets[0]]
    elif class_sheets:
        student_sheets = class_sheets
    else:
        raise ValueError("Could not find an All Students / All_Students or class worksheet in the Round 1 file.")

    block_names: list[str] | None = None
    pref_subjects: list[str] | None = None
    students_out: list[dict[str, Any]] = []
    classes: list[str] = []
    class_counts: dict[str, int] = {}
    seq_per_class: dict[str, int] = {}
    seen_ids: set[str] = set()
    warnings: list[str] = []
    observed_blk_subj_counts: dict[tuple[str, str], int] = {}
    observed_subj_names: dict[str, str] = {}  # lower -> canonical display name
    observed_subj_order: list[str] = []
    any_merit_col = False

    multi_stu_sheet = len(student_sheets) > 1

    for sname, grid in student_sheets:
        header_idx, id_cols, block_specs, pref_cols = _detect_round1_columns(grid)
        sheet_bnames = [b[0] for b in block_specs]
        if block_names is None:
            block_names = sheet_bnames
        elif [b.lower() for b in sheet_bnames] != [b.lower() for b in block_names]:
            raise ValueError(
                f"Block headers in sheet '{sname}' ({sheet_bnames}) do not match first sheet ({block_names})."
            )

        sheet_pref_subjs = [name for _, name in pref_cols]
        if pref_subjects is None and len(sheet_pref_subjs) >= 2:
            pref_subjects = sheet_pref_subjs
        elif pref_subjects is not None and sheet_pref_subjs:
            if set(s.lower() for s in sheet_pref_subjs) == set(s.lower() for s in pref_subjects):
                p_by_l = {name.lower(): c_idx for c_idx, name in pref_cols}
                pref_cols = [(p_by_l[s.lower()], s) for s in pref_subjects]

        for r_idx in range(header_idx + 1, len(grid)):
            row = grid[r_idx]
            if not row or all(c is None or _clean_str(c) == "" for c in row):
                continue

            # Ensure at least one block cell is present (skip summary footer rows)
            blk_raw_vals = [row[sc_idx] if sc_idx < len(row) else None for _, sc_idx, _, _ in block_specs]
            if all(v is None or _clean_str(v) == "" for v in blk_raw_vals):
                continue

            cls_val = (
                _clean_str(row[id_cols["class"]])
                if "class" in id_cols and id_cols["class"] < len(row) and _clean_str(row[id_cols["class"]])
                else (sname if multi_stu_sheet else "Cohort")
            )
            seq_per_class[cls_val] = seq_per_class.get(cls_val, 0) + 1
            raw_num = row[id_cols["num"]] if "num" in id_cols and id_cols["num"] < len(row) else None
            num_p = parse_rank_value(raw_num)
            num_val = num_p if num_p is not None else seq_per_class[cls_val]

            raw_id = row[id_cols["id"]] if "id" in id_cols and id_cols["id"] < len(row) else None
            id_str = _clean_id(raw_id) or f"{cls_val}-{num_val:02d}"
            if id_str in seen_ids:
                warnings.append(f"Duplicate student ID '{id_str}' in Round 1 file; disambiguated automatically.")
                id_str = f"{id_str}_{r_idx + 1}"
            seen_ids.add(id_str)
            id_out: int | str = int(id_str) if id_str.isdigit() else id_str

            name_val = _clean_str(row[id_cols["name"]]) if "name" in id_cols and id_cols["name"] < len(row) else ""
            chi_val = _clean_str(row[id_cols["chi_name"]]) if "chi_name" in id_cols and id_cols["chi_name"] < len(row) else ""
            if not name_val and not chi_val:
                name_val = f"Student {id_str}"

            ext_raw = row[id_cols["external"]] if "external" in id_cols and id_cols["external"] < len(row) else ""
            ext_3rd, ext_4th = _parse_external_elective_summary_cell(ext_raw)
            raw_math_mod = (
                row[id_cols["math_module"]]
                if "math_module" in id_cols and id_cols["math_module"] < len(row)
                else ""
            )
            raw_math_choice = (
                row[id_cols["math_choice"]]
                if "math_choice" in id_cols and id_cols["math_choice"] < len(row)
                else None
            )
            raw_math_status = (
                _clean_str(row[id_cols["math_status"]])
                if "math_status" in id_cols and id_cols["math_status"] < len(row)
                else ""
            )
            raw_math_ord = (
                row[id_cols["math_order"]]
                if "math_order" in id_cols and id_cols["math_order"] < len(row)
                else None
            )
            math_ord_rank, math_ord_raw = _parse_order_cell(raw_math_ord)
            assigned_math_val = normalize_assigned_math_module(raw_math_mod)
            if raw_math_choice is not None:
                math_choice_val = normalize_math_module_choice(raw_math_choice)
            else:
                math_choice_val = normalize_math_module_choice(raw_math_mod)
            math_hit_low = raw_math_status.strip().lower()
            if math_hit_low in ("1st", "2nd", "unsuccessful"):
                math_hit_val = math_hit_low
            elif math_choice_val:
                prefs_tmp = parse_math_module_prefs(math_choice_val)
                if assigned_math_val and assigned_math_val in prefs_tmp:
                    math_hit_val = "1st" if prefs_tmp.index(assigned_math_val) == 0 else "2nd"
                elif not assigned_math_val:
                    math_hit_val = "unsuccessful"
                else:
                    math_hit_val = ""
            else:
                math_hit_val = ""

            r1_asgns: list[dict[str, Any]] = []
            for bn, sc_idx, rk_idx, ord_idx in block_specs:
                s_val = row[sc_idx] if sc_idx < len(row) else None
                r_val = row[rk_idx] if rk_idx is not None and rk_idx < len(row) else None
                o_val = row[ord_idx] if ord_idx is not None and ord_idx < len(row) else None
                parsed_blk = _parse_round1_block_cell(s_val, r_val)
                mr_rank, mr_raw = _parse_order_cell(o_val)
                if mr_rank is not None:
                    any_merit_col = True

                if parsed_blk["is_external"]:
                    ext_nm = parsed_blk["external_subject"] or "External"
                    if ext_nm != "External" and ext_nm not in ext_3rd:
                        ext_3rd.append(ext_nm)
                    r1_asgns.append(
                        {
                            "block": bn,
                            "subject": parsed_blk["subject"],
                            "is_external": True,
                            "external_subject": ext_nm,
                            "rank": None,
                            "rank_ordinal": "3rd (Ext)",
                            "merit_rank": None,
                            "merit_raw": None,
                        }
                    )
                else:
                    base_s = parsed_blk["base_subject"]
                    canon_s = observed_subj_names.setdefault(base_s.lower(), base_s)
                    if canon_s not in observed_subj_order:
                        observed_subj_order.append(canon_s)
                    observed_blk_subj_counts[(bn, canon_s.lower())] = (
                        observed_blk_subj_counts.get((bn, canon_s.lower()), 0) + 1
                    )
                    r1_asgns.append(
                        {
                            "block": bn,
                            "subject": canon_s,
                            "is_external": False,
                            "external_subject": None,
                            "rank": parsed_blk["rank"],
                            "rank_ordinal": parsed_blk["rank_ordinal"],
                            "merit_rank": mr_rank,
                            "merit_raw": mr_raw,
                        }
                    )

            req_k = sum(1 for a in r1_asgns if not a["is_external"])
            if req_k == 0:
                warnings.append(f"Skipped row {r_idx + 1} ({id_str}): zero in-school subjects detected.")
                continue

            ext_parts = [f"{s} (3rd)" for s in ext_3rd] + [f"{s} (4th)" for s in ext_4th]
            if not ext_parts and req_k < len(block_names):
                ext_parts.append(f"External ({len(block_names) - req_k} slot)")
            ext_label = ", ".join(ext_parts)

            ranks_list: list[int] | None = None
            if pref_subjects and pref_cols and len(pref_cols) == len(pref_subjects):
                raw_pr = [parse_rank_value(row[c_i] if c_i < len(row) else None) for c_i, _ in pref_cols]
                if sum(1 for v in raw_pr if v is not None) >= 2:
                    m_len = len(pref_subjects)
                    ranks_list = [min(max(v, 1), m_len) if v is not None else m_len for v in raw_pr]

            if cls_val not in class_counts:
                classes.append(cls_val)
                class_counts[cls_val] = 0
            class_counts[cls_val] += 1

            is_f4 = _is_f4_class_name(cls_val) or any(
                str(a.get("merit_raw") or "").lower().startswith("f4") for a in r1_asgns
            )
            f4_merit_ranks = [
                int(a["merit_rank"])
                for a in r1_asgns
                if not a["is_external"] and a.get("merit_rank") is not None
            ]
            priority_rank_val = min(f4_merit_ranks) if (is_f4 and f4_merit_ranks) else None
            students_out.append(
                {
                    "class": cls_val,
                    "num": num_val,
                    "id": id_out,
                    "id_str": id_str,
                    "name": name_val,
                    "chi_name": chi_val,
                    "required_electives": req_k,
                    "external_3rd": ext_3rd,
                    "external_4th": ext_4th,
                    "external_elective": ext_label,
                    "math_module": assigned_math_val,
                    "assigned_math_module": assigned_math_val,
                    "math_module_choice": math_choice_val,
                    "math_choice_hit": math_hit_val,
                    "math_order_rank": math_ord_rank,
                    "math_raw_score": math_ord_raw,
                    "priority_tier": 1 if is_f4 else 2,
                    "is_f4_repeater": is_f4,
                    "priority_rank": priority_rank_val,
                    "round1_assignments": r1_asgns,
                    "ranks": ranks_list,
                }
            )

    if not students_out or not block_names:
        raise ValueError("No valid Round 1 student assignment rows were found in the uploaded file.")

    # Extract class caps from Summary and/or Rosters sheets
    meta_caps: dict[tuple[str, str], dict[str, Any]] = {}
    meta_math_caps: dict[str, dict[str, Any]] = {}
    if summary_grid is not None:
        meta_caps.update(_extract_block_caps_from_summary(summary_grid, block_names))
        meta_math_caps.update(_extract_math_caps_from_summary(summary_grid))
    if roster_grids:
        roster_caps = _extract_block_caps_from_rosters(roster_grids, block_names)
        for k, v in roster_caps.items():
            meta_caps.setdefault(k, v)
        roster_math_caps = _extract_math_caps_from_rosters(roster_grids)
        for k, v in roster_math_caps.items():
            meta_math_caps.setdefault(k, v)

    # Canonicalize subject list (prefer preference-column order if present, keeping all offered subjects)
    offered_lower_set = {s_l for _, s_l in observed_blk_subj_counts} | {s_l for _, s_l in meta_caps}
    excluded_subjects: list[str] = []
    ranks_shifted = False

    if pref_subjects:
        # Filter pref_subjects to offered subjects and shift ranks if any pref column is unoffered
        offered_pref_indices = [i for i, s in enumerate(pref_subjects) if s.lower() in offered_lower_set]
        unoffered_pref_indices = [i for i, s in enumerate(pref_subjects) if s.lower() not in offered_lower_set]
        subjects = [observed_subj_names.get(pref_subjects[i].lower(), pref_subjects[i]) for i in offered_pref_indices]
        excluded_subjects = [pref_subjects[i] for i in unoffered_pref_indices]

        # Append any offered subject not listed in pref_subjects
        subj_l_set = {s.lower() for s in subjects}
        for s in observed_subj_order:
            if s.lower() not in subj_l_set:
                subjects.append(s)
                subj_l_set.add(s.lower())

        # Shift preference ranks if any unoffered subjects were excluded
        if unoffered_pref_indices and len(offered_pref_indices) == len(subjects):
            ranks_shifted = True
            m_off = len(subjects)
            for st in students_out:
                if st["ranks"] is not None and len(st["ranks"]) == len(pref_subjects):
                    orig = st["ranks"]
                    shifted = []
                    for idx in offered_pref_indices:
                        rv = orig[idx]
                        shift = sum(1 for u in unoffered_pref_indices if orig[u] < rv)
                        shifted.append(max(1, min(m_off, rv - shift)))
                    st["ranks"] = shifted
        elif len(subjects) != len(pref_subjects):
            # Preference columns didn't cover every offered subject; mark unavailable unless choices attached
            for st in students_out:
                if st["ranks"] is not None and len(st["ranks"]) != len(subjects):
                    st["ranks"] = None
    else:
        subjects = list(observed_subj_order)
        subj_l_set = {s.lower() for s in subjects}
        for _, rec in meta_caps.items():
            if rec["subject"].lower() not in subj_l_set:
                subjects.append(rec["subject"])
                subj_l_set.add(rec["subject"].lower())

    canon_by_lower = {s.lower(): s for s in subjects}
    subj_idx_map = {s: idx for idx, s in enumerate(subjects)}

    # Ensure every student's assignment uses canonical subject casing and fills rank if known
    has_preference_ranks = all(st["ranks"] is not None and len(st["ranks"]) == len(subjects) for st in students_out)
    for st in students_out:
        for a in st["round1_assignments"]:
            if not a["is_external"]:
                a["subject"] = canon_by_lower.get(a["subject"].lower(), a["subject"])
                if a["rank"] is None and has_preference_ranks and st["ranks"] is not None:
                    s_i = subj_idx_map.get(a["subject"])
                    if s_i is not None:
                        a["rank"] = st["ranks"][s_i]
                        a["rank_ordinal"] = rank_ordinal(a["rank"])

    # Build canonical block_classes list
    block_classes: list[dict[str, Any]] = []
    subject_caps: dict[str, int] = {}
    for b_idx, bn in enumerate(block_names):
        seen_s_l: list[str] = []
        for s in subjects:
            key = (bn, s.lower())
            if key in meta_caps or key in observed_blk_subj_counts:
                seen_s_l.append(s.lower())
        for s_l in seen_s_l:
            canon_s = canon_by_lower[s_l]
            enrolled = observed_blk_subj_counts.get((bn, s_l), 0)
            m = meta_caps.get((bn, s_l))
            if m is not None:
                sections = max(1, int(m["sections"]))
                per_sec_cap = max(1, int(m["per_section_cap"]))
                cap = max(per_sec_cap, int(m["cap"]))
                sec_labels = list(m["section_labels"]) if m["section_labels"] else [canon_s]
                c_rank = m.get("cutoff_rank")
                c_raw = m.get("cutoff_raw")
                if enrolled > cap:
                    warnings.append(
                        f"Round 1 class {bn} {canon_s} has {enrolled} enrolled students exceeding parsed cap {cap}."
                    )
            else:
                sections = 1
                per_sec_cap = max(int(default_cap), enrolled)
                cap = per_sec_cap
                sec_labels = [canon_s]
                c_rank = None
                c_raw = None
            subject_caps[canon_s] = per_sec_cap
            block_classes.append(
                {
                    "block": bn,
                    "block_idx": b_idx,
                    "subject": canon_s,
                    "sections": sections,
                    "per_section_cap": per_sec_cap,
                    "cap": cap,
                    "enrolled": enrolled,
                    "section_labels": sec_labels,
                    "cutoff_rank": c_rank,
                    "cutoff_raw": c_raw,
                }
            )

    # Parse informational Excluded_Students sheet if present in Round 1 workbook (occupies 0 seats)
    parsed_excluded_students: list[dict[str, Any]] = []
    if excluded_sheet_grid and len(excluded_sheet_grid) >= 2:
        eh = [_norm_header(c) for c in excluded_sheet_grid[0]]
        ec_cls = next((i for i, h in enumerate(eh) if h in CLASS_HEADERS), None)
        ec_num = next((i for i, h in enumerate(eh) if h in NUM_HEADERS), None)
        ec_id = next((i for i, h in enumerate(eh) if h in ID_HEADERS), None)
        ec_nm = next((i for i, h in enumerate(eh) if h in NAME_HEADERS), None)
        ec_zh = next((i for i, h in enumerate(eh) if h in CHI_NAME_HEADERS), None)
        ec_rsn = next((i for i, h in enumerate(eh) if h in {"reason", "status", "note", "notes"}), None)
        for erow in excluded_sheet_grid[1:]:
            if not erow or all(c is None or _clean_str(c) == "" for c in erow):
                continue
            eid_s = _clean_id(erow[ec_id]) if ec_id is not None and ec_id < len(erow) else ""
            if not eid_s:
                continue
            parsed_excluded_students.append(
                {
                    "id": int(eid_s) if eid_s.isdigit() else eid_s,
                    "id_str": eid_s,
                    "class": _clean_str(erow[ec_cls]) if ec_cls is not None and ec_cls < len(erow) else "",
                    "num": parse_rank_value(erow[ec_num]) or 0 if ec_num is not None and ec_num < len(erow) else 0,
                    "name": _clean_str(erow[ec_nm]) if ec_nm is not None and ec_nm < len(erow) else "",
                    "chi_name": _clean_str(erow[ec_zh]) if ec_zh is not None and ec_zh < len(erow) else "",
                    "reason": _clean_str(erow[ec_rsn]) if ec_rsn is not None and ec_rsn < len(erow) else "Excluded",
                }
            )

    n_blocks = len(block_names)
    reduced_cnt = sum(1 for st in students_out if st["required_electives"] < n_blocks or st["external_3rd"])
    extra_cnt = sum(1 for st in students_out if st["external_4th"])
    f4_cnt = sum(1 for st in students_out if st.get("is_f4_repeater"))

    m1_cap_parsed = (
        int(meta_math_caps["M1"]["cap"])
        if "M1" in meta_math_caps
        else DEFAULT_MATH_MODULE_CAP
    )
    m2_cap_parsed = (
        int(meta_math_caps["M2"]["cap"])
        if "M2" in meta_math_caps
        else DEFAULT_MATH_MODULE_CAP
    )
    init_math_summary: dict[str, Any] = {
        "m1_cap": m1_cap_parsed,
        "m2_cap": m2_cap_parsed,
        "m1_cutoff_rank": meta_math_caps.get("M1", {}).get("cutoff_rank"),
        "m1_cutoff_raw": meta_math_caps.get("M1", {}).get("cutoff_raw"),
        "m2_cutoff_rank": meta_math_caps.get("M2", {}).get("cutoff_rank"),
        "m2_cutoff_raw": meta_math_caps.get("M2", {}).get("cutoff_raw"),
    }

    baseline: dict[str, Any] = {
        "source": "file_upload",
        "filename": filename,
        "scenario_label": Path(filename).stem or "Uploaded Round 1 Result",
        "block_names": block_names,
        "n_blocks": n_blocks,
        "subjects": subjects,
        "excluded_subjects": excluded_subjects,
        "excluded_students": parsed_excluded_students,
        "f4_repeaters_count": f4_cnt,
        "ranks_shifted": ranks_shifted,
        "has_preference_ranks": has_preference_ranks,
        "has_external_electives": reduced_cnt > 0 or extra_cnt > 0,
        "reduced_load_students": reduced_cnt,
        "extra_elective_students": extra_cnt,
        "total_students": len(students_out),
        "classes": classes,
        "class_counts": class_counts,
        "block_classes": block_classes,
        "subject_caps": subject_caps,
        "subject_cutoffs": {},
        "m1_cap": m1_cap_parsed,
        "m2_cap": m2_cap_parsed,
        "math_summary": init_math_summary,
        "students": students_out,
        "merit_active": any_merit_col,
        "merit_value_type": None,
        "order": None,
        "warnings": warnings,
    }

    # Build initial subject cutoffs from any parsed block cutoff / X1_Order columns
    if any_merit_col or any(bc.get("cutoff_rank") is not None for bc in block_classes):
        subj_enr: dict[str, int] = {s: 0 for s in subjects}
        subj_cap_tot: dict[str, int] = {s: 0 for s in subjects}
        subj_worst: dict[str, tuple[int, Any]] = {}
        for bc in block_classes:
            s = bc["subject"]
            subj_enr[s] = subj_enr.get(s, 0) + bc["enrolled"]
            subj_cap_tot[s] = subj_cap_tot.get(s, 0) + bc["cap"]
            if bc.get("cutoff_rank") is not None:
                prev = subj_worst.get(s)
                if prev is None or bc["cutoff_rank"] > prev[0]:
                    subj_worst[s] = (bc["cutoff_rank"], bc.get("cutoff_raw"))
        for st in students_out:
            for a in st["round1_assignments"]:
                if not a["is_external"] and a.get("merit_rank") is not None:
                    s = a["subject"]
                    prev = subj_worst.get(s)
                    if prev is None or a["merit_rank"] > prev[0]:
                        subj_worst[s] = (a["merit_rank"], a.get("merit_raw"))
        for s in subjects:
            wr = subj_worst.get(s)
            baseline["subject_cutoffs"][s] = {
                "subject": s,
                "enrolled": subj_enr.get(s, 0),
                "total_cap": subj_cap_tot.get(s, 0),
                "oversubscribed": subj_enr.get(s, 0) >= subj_cap_tot.get(s, 0) and subj_cap_tot.get(s, 0) > 0,
                "cutoff_rank": wr[0] if wr else None,
                "cutoff_raw": wr[1] if wr else None,
                "value_type": None,
            }
        # Refresh math_summary enrollment & cutoffs even when order file not yet attached
        m1_enr_p = sum(1 for st in students_out if st.get("assigned_math_module") == "M1")
        m2_enr_p = sum(1 for st in students_out if st.get("assigned_math_module") == "M2")
        m1_adm_p = [(int(st["math_order_rank"]), st.get("math_raw_score")) for st in students_out if st.get("assigned_math_module") == "M1" and st.get("math_order_rank") is not None]
        m2_adm_p = [(int(st["math_order_rank"]), st.get("math_raw_score")) for st in students_out if st.get("assigned_math_module") == "M2" and st.get("math_order_rank") is not None]
        dm_p = summarize_math_demand(students_out, m1_cap=m1_cap_parsed, m2_cap=m2_cap_parsed)
        any_m_ord_p = any(st.get("math_order_rank") is not None for st in students_out) or init_math_summary.get("m1_cutoff_rank") is not None or init_math_summary.get("m2_cutoff_rank") is not None
        baseline["math_summary"] = {
            "m1_cap": m1_cap_parsed,
            "m2_cap": m2_cap_parsed,
            "m1_enrolled": m1_enr_p,
            "m2_enrolled": m2_enr_p,
            "m1_vacancies": max(0, m1_cap_parsed - m1_enr_p),
            "m2_vacancies": max(0, m2_cap_parsed - m2_enr_p),
            "m1_1st_demand": dm_p["m1_1st"],
            "m2_1st_demand": dm_p["m2_1st"],
            "m1_backup_demand": dm_p["m1_backup"],
            "m2_backup_demand": dm_p["m2_backup"],
            "total_applicants": dm_p["total_applicants"],
            "m1_cutoff_rank": max(m1_adm_p, key=lambda x: x[0])[0] if m1_adm_p else init_math_summary.get("m1_cutoff_rank"),
            "m1_cutoff_raw": max(m1_adm_p, key=lambda x: x[0])[1] if m1_adm_p else init_math_summary.get("m1_cutoff_raw"),
            "m2_cutoff_rank": max(m2_adm_p, key=lambda x: x[0])[0] if m2_adm_p else init_math_summary.get("m2_cutoff_rank"),
            "m2_cutoff_raw": max(m2_adm_p, key=lambda x: x[0])[1] if m2_adm_p else init_math_summary.get("m2_cutoff_raw"),
            "has_math_order": any_m_ord_p,
            "math_value_type": None,
            "priority_source": "Math result" if any_m_ord_p else "Preferences only",
            "has_math_data": dm_p["total_applicants"] > 0 or m1_enr_p > 0 or m2_enr_p > 0,
        }
    else:
        _recompute_baseline_cutoffs(baseline)

    if choices_data is not None:
        attach_choices_to_baseline(baseline, choices_data)
    if order_data is not None:
        attach_order_to_baseline(baseline, order_data)

    return baseline


def attach_choices_to_baseline(baseline: dict[str, Any], choices_data: dict[str, Any]) -> dict[str, Any]:
    """Overlay full student preference ranks from an original choices file onto a Stage 2 baseline."""
    c_subjects = choices_data.get("subjects") or []
    c_students = choices_data.get("students") or []
    if not c_subjects or not c_students:
        raise ValueError("Student choices payload is empty.")

    b_subjects = baseline["subjects"]
    c_idx_by_lower = {s.lower(): idx for idx, s in enumerate(c_subjects)}
    missing_subjs = [s for s in b_subjects if s.lower() not in c_idx_by_lower]
    if missing_subjs:
        raise ValueError(
            f"Original choices file is missing Round 1 offered subject(s): {', '.join(missing_subjs)}."
        )

    offered_c_indices = [c_idx_by_lower[s.lower()] for s in b_subjects]
    offered_set = set(offered_c_indices)
    unoffered_c_indices = [i for i in range(len(c_subjects)) if i not in offered_set]
    excluded = [c_subjects[i] for i in unoffered_c_indices]
    m_off = len(b_subjects)

    by_key, by_cls_num, by_name, _ = _build_extended_student_lookup(c_students)
    matched = 0
    for st in baseline["students"]:
        c_i = _match_student_key(st["id_str"], by_key)
        if c_i is None:
            c_i = by_cls_num.get((str(st["class"]).strip().upper(), int(st["num"])))
        if c_i is None:
            nm = re.sub(r"\s+", " ", _clean_str(st.get("name"))).strip().lower()
            c_i = by_name.get(nm)
        if c_i is None:
            continue
        matched += 1
        orig_ranks = c_students[c_i]["ranks"]
        shifted: list[int] = []
        for idx in offered_c_indices:
            rv = orig_ranks[idx]
            shift = sum(1 for u in unoffered_c_indices if orig_ranks[u] < rv)
            shifted.append(max(1, min(m_off, rv - shift)))
        st["ranks"] = shifted
        c_math = normalize_math_module_choice(
            c_students[c_i].get("math_module_choice")
            if c_students[c_i].get("math_module_choice") not in (None, "")
            else c_students[c_i].get("math_module")
        )
        if c_math and not _clean_str(st.get("math_module_choice")):
            st["math_module_choice"] = c_math
        for a in st["round1_assignments"]:
            if not a["is_external"]:
                s_pos = b_subjects.index(a["subject"]) if a["subject"] in b_subjects else -1
                if s_pos >= 0:
                    a["rank"] = shifted[s_pos]
                    a["rank_ordinal"] = rank_ordinal(shifted[s_pos])

    baseline["excluded_subjects"] = excluded
    baseline["ranks_shifted"] = len(excluded) > 0
    baseline["has_preference_ranks"] = matched == len(baseline["students"]) and matched > 0
    baseline["choices_attached"] = {
        "filename": choices_data.get("filename", ""),
        "matched_students": matched,
        "total_students": len(baseline["students"]),
    }
    return baseline


def attach_order_to_baseline(baseline: dict[str, Any], order_data: dict[str, Any] | None) -> dict[str, Any]:
    """Attach (or clear) a parsed per-subject allocation order onto a Stage 2 baseline."""
    if order_data and order_data.get("active"):
        baseline["order"] = order_data
    else:
        baseline["order"] = None
    _recompute_baseline_cutoffs(baseline)
    return baseline


# ---------------------------------------------------------------------------
# Stage 2 Appeal Input Parser & Strict Validator
# ---------------------------------------------------------------------------

APPEAL_DROP1_HEADERS = {"drop", "drop_subject", "drop subject", "drop 1", "drop_1", "drop1", "from", "current", "current_subject", "current subject", "drop_subject_1"}
APPEAL_ADD1_HEADERS = {"add", "add_subject", "add subject", "add 1", "add_1", "add1", "to", "target", "target_subject", "target subject", "request", "requested", "new", "new_subject", "add_subject_1"}
APPEAL_BACKUP_HEADERS = {"backup_add", "backup add", "backup", "alt_add", "alt add", "alternative", "alt", "2nd_add", "2nd add", "second_choice", "second choice", "backup_subject", "backup subject"}
APPEAL_DROP2_HEADERS = {"drop 2", "drop_2", "drop2", "drop_subject_2", "drop subject 2", "second_drop", "second drop"}
APPEAL_ADD2_HEADERS = {"add 2", "add_2", "add2", "add_subject_2", "add subject 2", "second_add", "second add"}
APPEAL_OVERRIDE_HEADERS = {"override", "action", "decision", "force", "priority_override", "priority override", "rule"}
APPEAL_MATH_HEADERS = {
    "math_appeal", "math appeal", "math-appeal", "mathappeal",
    "math_change", "math change", "math module appeal", "math_module_appeal",
    "mathematics module appeal", "m1/m2 appeal", "m1/m2_appeal", "m1/m2 change",
    "math_request", "math request",
}
APPEAL_MATH_OVERRIDE_HEADERS = {"math_override", "math override"}
APPEAL_NOTE_HEADERS = {"reason", "note", "notes", "remarks", "remark", "comment", "comments"}


def _normalize_subject_token(raw_val: Any, offered_subjects: list[str], role: str) -> tuple[str | None, str | None]:
    """Normalize a raw Drop / Add / Backup subject string into canonical offered subject or sentinel.

    Returns (normalized_value, error_message).
    """
    text = _clean_str(raw_val)
    if not text:
        return None, None
    low = re.sub(r"\s+", " ", text).strip().lower()

    if role == "drop":
        if low in {
            "none", "none (add 3rd in-school)", "free", "free block", "external", "external 3rd",
            "external 3rd (free block)", "__none__", "-", "—", "nil", "n/a", "add 3rd", "add 3rd in-school",
        } or low.startswith("none (") or low.startswith("free ("):
            return DROP_NONE, None
    if role in ("add", "backup"):
        if low in {
            "external", "external 3rd", "external 3rd (free block)", "external 3rd elective",
            "free", "free block", "drop to external", "__external_3rd__", "ext", "ext 3rd",
        } or low.startswith("external 3rd"):
            return ADD_EXTERNAL_3RD, None

    # Exact case-insensitive match
    by_lower = {s.lower(): s for s in offered_subjects}
    if low in by_lower:
        return by_lower[low], None

    # Punctuation-stripped match (e.g. CHist -> C.Hist)
    compact = re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", low)
    by_compact = {re.sub(r"[^a-z0-9\u4e00-\u9fff]+", "", s.lower()): s for s in offered_subjects}
    if compact in by_compact:
        return by_compact[compact], None

    return None, f"Subject '{text}' is not offered in Round 1 (offered: {', '.join(offered_subjects)})."


def _normalize_override(raw_val: Any) -> tuple[str, str | None]:
    text = _clean_str(raw_val)
    if not text:
        return "auto", None
    low = re.sub(r"[\s_-]+", " ", text).strip().lower()
    if low in {"auto", "auto (optimize)", "optimize", "normal", "default"}:
        return "auto", None
    if low in {"force approve", "approve", "force", "must approve", "forced", "yes", "grant"}:
        return "force_approve", None
    if low in {"force reject", "reject", "deny", "decline", "force decline", "no", "block"}:
        return "force_reject", None
    return "auto", f"Unrecognized override '{text}'; defaulted to Auto (Optimize)."


def validate_appeals(
    raw_appeals: list[dict[str, Any]],
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Strictly validate raw appeal entries against a Stage 2 baseline without crashing on bad rows."""
    students = baseline.get("students") or []
    offered_subjects = baseline.get("subjects") or []
    n_blocks = int(baseline.get("n_blocks") or len(baseline.get("block_names") or []))

    by_key, by_cls_num, by_name, ambiguous_names = _build_extended_student_lookup(students)
    errors: list[dict[str, Any]] = []
    warnings: list[dict[str, Any]] = []
    valid_appeals: list[dict[str, Any]] = []
    seen_pairs_by_student: dict[str, set[tuple[str, str]]] = {}
    seen_math_by_student: set[str] = set()

    for idx, item in enumerate(raw_appeals, start=1):
        row_num = int(item.get("row") or idx)
        stu_idx: int | None = None
        ident_desc = ""

        # Match student by ID -> (Class, #) -> unique Name / Chinese Name
        raw_id = item.get("student_id") if item.get("student_id") not in (None, "") else item.get("id")
        if raw_id not in (None, ""):
            ident_desc = _clean_id(raw_id)
            stu_idx = _match_student_key(raw_id, by_key)

        if stu_idx is None:
            raw_cls = _clean_str(item.get("class")).upper()
            raw_num = parse_rank_value(item.get("num"))
            if raw_cls and raw_num is not None:
                ident_desc = ident_desc or f"{raw_cls} #{raw_num}"
                stu_idx = by_cls_num.get((raw_cls, raw_num))

        if stu_idx is None:
            for field in ("name", "chi_name"):
                nm_raw = _clean_str(item.get(field))
                if not nm_raw:
                    continue
                nm_low = re.sub(r"\s+", " ", nm_raw).strip().lower()
                ident_desc = ident_desc or nm_raw
                if nm_low in by_name:
                    stu_idx = by_name[nm_low]
                    break
                if nm_low in ambiguous_names:
                    errors.append(
                        {
                            "row": row_num,
                            "student": nm_raw,
                            "message": f"Ambiguous student name '{nm_raw}'; please identify by Student ID or Class/#.",
                        }
                    )
                    stu_idx = -2
                    break

        if stu_idx == -2:
            continue
        if stu_idx is None:
            errors.append(
                {
                    "row": row_num,
                    "student": ident_desc or f"Row {row_num}",
                    "message": f"Unknown student '{ident_desc or '(blank)'}' — not found in Round 1 cohort.",
                }
            )
            continue

        st = students[stu_idx]
        stu_label = f"{st['class']} #{st['num']} {st['name']} ({st['id_str']})"
        r1_in_school = [a["subject"] for a in st["round1_assignments"] if not a.get("is_external")]
        r1_set = set(r1_in_school)
        free_slots = n_blocks - len(r1_in_school)

        r1_math = normalize_assigned_math_module(
            st.get("assigned_math_module") if "assigned_math_module" in st else st.get("math_module")
        )
        raw_math_ap = (
            item.get("math_appeal")
            if item.get("math_appeal") not in (None, "")
            else item.get("mathAppeal")
        )
        math_appeal, err_math = normalize_math_appeal(raw_math_ap, current_module=r1_math)

        drop1, err_d1 = _normalize_subject_token(item.get("drop_subject"), offered_subjects, "drop")
        add1, err_a1 = _normalize_subject_token(item.get("add_subject"), offered_subjects, "add")
        backup1, err_b1 = _normalize_subject_token(item.get("backup_add"), offered_subjects, "backup")
        drop2, err_d2 = _normalize_subject_token(item.get("drop_subject_2"), offered_subjects, "drop")
        add2, err_a2 = _normalize_subject_token(item.get("add_subject_2"), offered_subjects, "add")
        override, warn_ov = _normalize_override(item.get("override"))
        raw_math_ov = item.get("math_override") if "math_override" in item else item.get("mathOverride")
        if raw_math_ov not in (None, ""):
            math_override, warn_mov = _normalize_override(raw_math_ov)
        else:
            math_override, warn_mov = override, None
        note = _clean_str(item.get("note"))

        has_any_elec_input = bool(
            drop1 or add1 or err_d1 or err_a1 or backup1 or err_b1 or drop2 or add2 or err_d2 or err_a2
        )
        has_math_input = bool(math_appeal)

        row_errs: list[str] = []
        if err_math:
            row_errs.append(f"Math module: {err_math}")
        if err_d1:
            row_errs.append(f"Drop: {err_d1}")
        if err_a1:
            row_errs.append(f"Add: {err_a1}")
        if has_any_elec_input or (not has_math_input and not err_math):
            if not drop1 and not err_d1:
                row_errs.append("Missing Drop subject.")
            if not add1 and not err_a1:
                row_errs.append("Missing Add subject.")

        def _check_pair(d_val: str | None, a_val: str | None, tag: str) -> list[str]:
            errs: list[str] = []
            if not d_val or not a_val:
                return errs
            if d_val == a_val:
                errs.append(f"{tag}Drop and Add cannot be the same subject ('{format_appeal_subject_display(d_val)}').")
                return errs
            if d_val == DROP_NONE:
                if free_slots <= 0:
                    errs.append(f"{tag}Student has no free/external-3rd block in Round 1 to replace with an in-school subject.")
                if a_val == ADD_EXTERNAL_3RD:
                    errs.append(f"{tag}Cannot drop None (free block) and add External 3rd (free block).")
            else:
                if d_val not in r1_set:
                    errs.append(
                        f"{tag}Student does not hold '{d_val}' in Round 1 (current: {', '.join(r1_in_school) or 'none'})."
                    )
            if a_val == ADD_EXTERNAL_3RD:
                if len(r1_in_school) < 2:
                    errs.append(f"{tag}Student must keep at least 1 in-school elective.")
            else:
                if a_val in r1_set:
                    errs.append(f"{tag}Student already holds '{a_val}' in Round 1.")
            return errs

        if drop1 and add1:
            row_errs.extend(_check_pair(drop1, add1, ""))

        if err_b1:
            warnings.append({"row": row_num, "student": stu_label, "message": f"Ignored invalid Backup Add: {err_b1}"})
            backup1 = None
        elif backup1:
            if not drop1 or not add1:
                warnings.append({"row": row_num, "student": stu_label, "message": "Ignored Backup Add without primary Drop/Add pair."})
                backup1 = None
            elif backup1 == add1 or backup1 == drop1:
                warnings.append(
                    {
                        "row": row_num,
                        "student": stu_label,
                        "message": f"Ignored Backup Add '{format_appeal_subject_display(backup1)}' (same as primary Add or Drop).",
                    }
                )
                backup1 = None
            else:
                b_errs = _check_pair(drop1, backup1, "Backup Add: ")
                if b_errs:
                    warnings.append({"row": row_num, "student": stu_label, "message": " ".join(b_errs)})
                    backup1 = None

        # Optional 2nd drop/add pair
        if (drop2 or err_d2) != (add2 or err_a2) and ((drop2 is None) != (add2 is None)):
            row_errs.append("Second pair requires both Drop 2 and Add 2.")
        else:
            if err_d2:
                row_errs.append(f"Drop 2: {err_d2}")
            if err_a2:
                row_errs.append(f"Add 2: {err_a2}")
            if drop2 and add2:
                if not drop1 or not add1:
                    row_errs.append("Second pair requires a primary Drop and Add pair.")
                else:
                    row_errs.extend(_check_pair(drop2, add2, "Pair 2: "))
                    if drop2 == drop1 and not (drop1 == DROP_NONE and free_slots >= 2):
                        row_errs.append(f"Pair 2 cannot drop the same subject '{format_appeal_subject_display(drop2)}' as Pair 1.")
                    if add2 == add1 and add1 != ADD_EXTERNAL_3RD:
                        row_errs.append(f"Pair 2 cannot add the same subject '{format_appeal_subject_display(add2)}' as Pair 1.")
                    # Ensure resulting in-school load stays in 1..n_blocks
                    delta1 = (0 if add1 == ADD_EXTERNAL_3RD else 1) - (0 if drop1 == DROP_NONE else 1)
                    delta2 = (0 if add2 == ADD_EXTERNAL_3RD else 1) - (0 if drop2 == DROP_NONE else 1)
                    new_load = len(r1_in_school) + delta1 + delta2
                    if not (1 <= new_load <= n_blocks):
                        row_errs.append(
                            f"Combined Pair 1 + Pair 2 would leave {new_load} in-school subjects (must be 1..{n_blocks})."
                        )

        if row_errs:
            errors.append({"row": row_num, "student": stu_label, "message": " ".join(row_errs)})
            continue

        if warn_ov:
            warnings.append({"row": row_num, "student": stu_label, "message": warn_ov})
        if warn_mov:
            warnings.append({"row": row_num, "student": stu_label, "message": f"Math override: {warn_mov}"})

        # Deduplicate exact duplicate (student, drop1, add1) and duplicate math_appeal per student
        eff_drop1 = str(drop1) if (drop1 and add1) else ""
        eff_add1 = str(add1) if (drop1 and add1) else ""
        if eff_drop1 and eff_add1:
            stu_seen = seen_pairs_by_student.setdefault(st["id_str"], set())
            pair_key = (eff_drop1, eff_add1)
            if pair_key in stu_seen:
                if not math_appeal or st["id_str"] in seen_math_by_student:
                    warnings.append(
                        {
                            "row": row_num,
                            "student": stu_label,
                            "message": f"Duplicate appeal {format_appeal_subject_display(eff_drop1)} -> {format_appeal_subject_display(eff_add1)} skipped.",
                        }
                    )
                    continue
                # Keep only the non-duplicate math appeal portion
                eff_drop1 = ""
                eff_add1 = ""
                backup1 = None
                drop2 = None
                add2 = None
            else:
                stu_seen.add(pair_key)
                if drop2 and add2:
                    stu_seen.add((str(drop2), str(add2)))

        if math_appeal:
            if st["id_str"] in seen_math_by_student:
                if not (eff_drop1 and eff_add1):
                    warnings.append(
                        {
                            "row": row_num,
                            "student": stu_label,
                            "message": f"Duplicate Math module appeal ({format_math_appeal_display(math_appeal, r1_math)}) skipped.",
                        }
                    )
                    continue
                warnings.append(
                    {
                        "row": row_num,
                        "student": stu_label,
                        "message": f"Duplicate Math module appeal ({format_math_appeal_display(math_appeal, r1_math)}) ignored on combined row.",
                    }
                )
                math_appeal = ""
            else:
                seen_math_by_student.add(st["id_str"])

        appeal_id = _clean_str(item.get("appeal_id")) or f"AP-{len(valid_appeals) + 1:03d}"
        valid_appeals.append(
            {
                "appeal_id": appeal_id,
                "student_id": st["id_str"],
                "class": st["class"],
                "num": st["num"],
                "name": st["name"],
                "chi_name": st["chi_name"],
                "drop_subject": eff_drop1,
                "add_subject": eff_add1,
                "backup_add": backup1,
                "drop_subject_2": drop2,
                "add_subject_2": add2,
                "math_appeal": math_appeal,
                "math_appeal_display": format_math_appeal_display(math_appeal, r1_math) if math_appeal else "",
                "round1_math_module": r1_math,
                "override": override,
                "math_override": math_override,
                "note": note,
            }
        )

    return {
        "appeals": valid_appeals,
        "validation": {
            "valid": len(errors) == 0,
            "valid_count": len(valid_appeals),
            "error_count": len(errors),
            "warning_count": len(warnings),
            "errors": errors[:100],
            "warnings": warnings[:100],
        },
    }


def parse_appeals(
    data: bytes,
    filename: str,
    baseline: dict[str, Any],
) -> dict[str, Any]:
    """Parse student appeal rows from .numbers, .xlsx, .csv, .tsv, or pasted text and validate against baseline."""
    if not data or not data.strip():
        raise ValueError("Appeal input is empty.")
    sheets = read_spreadsheet_sheets(data, filename or "appeals.csv")
    if not sheets:
        raise ValueError("No readable worksheets found in appeal file.")

    raw_appeals: list[dict[str, Any]] = []
    parsed_any_sheet = False

    for sname, grid in sheets:
        if not grid:
            continue
        header_idx = -1
        for r_idx, row in enumerate(grid[:15]):
            norms = [_norm_header(c) for c in row]
            has_drop = any(h in APPEAL_DROP1_HEADERS for h in norms)
            has_add = any(h in APPEAL_ADD1_HEADERS for h in norms)
            has_math_ap = any(h in APPEAL_MATH_HEADERS for h in norms)
            if (has_drop and has_add) or has_math_ap:
                header_idx = r_idx
                break
        if header_idx < 0:
            continue
        parsed_any_sheet = True
        header = grid[header_idx]
        cols: dict[str, int] = {}
        for c_idx, raw_h in enumerate(header):
            hn = _norm_header(raw_h)
            if not hn:
                continue
            if hn in ID_HEADERS and "id" not in cols:
                cols["id"] = c_idx
            elif hn in CLASS_HEADERS and "class" not in cols:
                cols["class"] = c_idx
            elif hn in NUM_HEADERS and "num" not in cols:
                cols["num"] = c_idx
            elif hn in NAME_HEADERS and "name" not in cols:
                cols["name"] = c_idx
            elif hn in CHI_NAME_HEADERS and "chi_name" not in cols:
                cols["chi_name"] = c_idx
            elif hn in APPEAL_DROP1_HEADERS and "drop1" not in cols:
                cols["drop1"] = c_idx
            elif hn in APPEAL_ADD1_HEADERS and "add1" not in cols:
                cols["add1"] = c_idx
            elif hn in APPEAL_BACKUP_HEADERS and "backup1" not in cols:
                cols["backup1"] = c_idx
            elif hn in APPEAL_DROP2_HEADERS and "drop2" not in cols:
                cols["drop2"] = c_idx
            elif hn in APPEAL_ADD2_HEADERS and "add2" not in cols:
                cols["add2"] = c_idx
            elif hn in APPEAL_MATH_HEADERS and "math_appeal" not in cols:
                cols["math_appeal"] = c_idx
            elif hn in APPEAL_MATH_OVERRIDE_HEADERS and "math_override" not in cols:
                cols["math_override"] = c_idx
            elif hn in APPEAL_OVERRIDE_HEADERS and "override" not in cols:
                cols["override"] = c_idx
            elif hn in APPEAL_NOTE_HEADERS and "note" not in cols:
                cols["note"] = c_idx

        for r_idx in range(header_idx + 1, len(grid)):
            row = grid[r_idx]
            if not row or all(c is None or _clean_str(c) == "" for c in row):
                continue

            def _cell(key: str) -> Any:
                c_i = cols.get(key)
                return row[c_i] if c_i is not None and c_i < len(row) else None

            raw_appeals.append(
                {
                    "row": r_idx + 1,
                    "sheet": sname,
                    "id": _cell("id"),
                    "class": _cell("class"),
                    "num": _cell("num"),
                    "name": _cell("name"),
                    "chi_name": _cell("chi_name"),
                    "drop_subject": _cell("drop1"),
                    "add_subject": _cell("add1"),
                    "backup_add": _cell("backup1"),
                    "drop_subject_2": _cell("drop2"),
                    "add_subject_2": _cell("add2"),
                    "math_appeal": _cell("math_appeal"),
                    "math_override": _cell("math_override"),
                    "override": _cell("override"),
                    "note": _cell("note"),
                }
            )

    if not parsed_any_sheet:
        raise ValueError(
            "Could not detect appeal columns. Include headers such as ID (or Class, #), Drop, and Add "
            "(or Math_Appeal, plus optional Backup_Add, Drop 2, Add 2, Override, Note)."
        )

    res = validate_appeals(raw_appeals, baseline)
    res["filename"] = filename
    res["total_rows"] = len(raw_appeals)
    return res

