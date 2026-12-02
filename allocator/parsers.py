"""Unified pure-Python parsers for .numbers, .xlsx, and .csv/.tsv files.

Supports:
1. Student subject preferences (multi-sheet or single-sheet).
2. Per-subject student allocation order in three formats:
   - Format A: Rank or Mark Matrix (Student x Subject, with optional Overall fallback)
   - Format B: Ordered Student Lists per Subject (each column is a subject header)
   - Format C: Blank / Mock Mode (omitted)
"""

from __future__ import annotations

import csv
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


def parse_float_value(val: Any) -> float | None:
    """Parse a numeric value (int, float, numeric string, or ordinal) into float."""
    if val is None or isinstance(val, bool):
        return None
    if isinstance(val, (int, float)):
        fv = float(val)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    s = str(val).strip()
    if not s:
        return None
    # Strip trailing % or ordinal suffix if present
    s_clean = s.rstrip("%").strip()
    try:
        fv = float(s_clean)
        return None if (math.isnan(fv) or math.isinf(fv)) else fv
    except ValueError:
        m = ORDINAL_RE.match(s)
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
        for did in drawable_ids:
            if did is None or did not in all_objs:
                continue
            dfields = _parse_proto(all_objs[did][0][1])
            tmodel_id = next((_ref_id(v) for f, _, v in dfields if f == 2), None)
            if tmodel_id is None or tmodel_id not in all_objs:
                continue
            tm_fields = _parse_proto(all_objs[tmodel_id][0][1])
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

            sheets.append((sheet_name, _trim_trailing_empty_rows(grid)))
            break  # Primary table per sheet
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
ID_HEADERS = {"id", "student id", "student_id", "regno", "reg no", "reg_no", "strn", "學生編號", "studentid"}
NAME_HEADERS = {"name", "eng name", "english name", "student name", "full name", "eng_name", "英文姓名"}
CHI_NAME_HEADERS = {"姓名", "中文姓名", "chi name", "chi_name", "chinese name", "cname"}
ELECTIVE_COUNT_HEADERS = {
    "in_school_electives", "in-school electives", "in school electives",
    "in_school_count", "in-school count", "in school count",
    "electives_count", "electives count", "elective_count", "elective count",
    "required_electives", "required electives", "num_electives", "num electives",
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
    "assigned ranks", "x1", "x2", "x3", "x4", "x5", "x1_subject", "x2_subject", "x3_subject",
    "x1_rank", "x2_rank", "x3_rank", "gender", "sex",
}

EXT_3RD_RE = re.compile(r"\b(?:3rd|third|replace|replacing|replacement)\b", re.IGNORECASE)
EXT_4TH_RE = re.compile(r"\b(?:4th|5th|fourth|fifth|extra|additional)\b", re.IGNORECASE)
EXT_GENERIC_SUBJ_RE = re.compile(
    r"^([A-Za-z0-9.&/\-\u4e00-\u9fff]+(?:\s+[A-Za-z0-9.&/\-\u4e00-\u9fff]+){0,3}?)"
    r"\s*(?:as\s+(?:a\s+|an\s+)?)?(?:\(?\s*(?:3rd|4th|5th|third|fourth|fifth|replace|extra)\b)",
    re.IGNORECASE,
)


def _norm_header(val: Any) -> str:
    return re.sub(r"\s+", " ", _clean_str(val)).strip().lower()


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
        return None, None

    hn = _norm_header(col_header)
    label = col_header.strip()
    if hn in GENERIC_EXTERNAL_HEADERS:
        cleaned = re.sub(r"^\s*yes\s*,?\s*", "", text, flags=re.IGNORECASE).strip()
        m = EXT_GENERIC_SUBJ_RE.match(cleaned)
        if m:
            cand = m.group(1).strip(" ,:-()")
            if cand and cand.lower() not in {"yes", "y", "true", "as", "a", "an", "the", "elective", "subject", "external"}:
                label = cand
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
        if hn in CLASS_HEADERS and "class" not in id_cols:
            id_cols["class"] = c_idx
        elif hn in NUM_HEADERS and "num" not in id_cols:
            id_cols["num"] = c_idx
        elif hn in ID_HEADERS and "id" not in id_cols:
            id_cols["id"] = c_idx
        elif hn in NAME_HEADERS and "name" not in id_cols:
            id_cols["name"] = c_idx
        elif hn in CHI_NAME_HEADERS and "chi_name" not in id_cols:
            id_cols["chi_name"] = c_idx
        elif hn in ELECTIVE_COUNT_HEADERS and "in_school_count" not in id_cols:
            id_cols["in_school_count"] = c_idx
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
        if non_empty > 0 and rank_like / non_empty >= 0.5 and not is_sparse_external:
            subject_cols.append((c_idx, h_str))
        elif ext_like > 0 or hn in EXTERNAL_SUBJECT_HINTS:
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
    """Suggest sensible initial min/max classes and caps from subject top-K demand."""
    top_key = f"top_{n_blocks}"
    threshold = max(2, int(default_cap * 0.22))
    # Cap automatic 0..1 ranges to at most 2 lowest-demand subjects so small cohorts never explode combinations
    low_demand = sorted(
        (demand.get(s, {}).get(top_key, demand.get(s, {}).get("top_3", 0)), s)
        for s in subjects
        if demand.get(s, {}).get(top_key, demand.get(s, {}).get("top_3", 0)) <= threshold
    )
    flexible_subjs = {s for _, s in low_demand[:2]}

    configs: list[dict[str, Any]] = []
    for subj in subjects:
        d = demand.get(subj, {})
        top_demand = d.get(top_key, d.get("top_3", 0))
        if subj in flexible_subjs:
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
    class_counts: dict[str, int] = {}
    class_order: list[str] = []
    multi_sheet = len(sheets) > 1
    seq_per_class: dict[str, int] = {}
    seen_ids: set[str] = set()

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

            cls_val = (
                _clean_str(row[id_cols["class"]])
                if "class" in id_cols and id_cols["class"] < len(row) and _clean_str(row[id_cols["class"]])
                else (sheet_name if multi_sheet else "Cohort")
            )
            seq_per_class[cls_val] = seq_per_class.get(cls_val, 0) + 1

            raw_num = row[id_cols["num"]] if "num" in id_cols and id_cols["num"] < len(row) else None
            num_parsed = parse_rank_value(raw_num)
            num_val = num_parsed if num_parsed is not None else seq_per_class[cls_val]

            raw_id = row[id_cols["id"]] if "id" in id_cols and id_cols["id"] < len(row) else None
            id_str = _clean_id(raw_id)
            if not id_str:
                id_str = f"{cls_val}-{num_val:02d}"
            if id_str in seen_ids:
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

            if cls_val not in class_counts:
                class_counts[cls_val] = 0
                class_order.append(cls_val)
            class_counts[cls_val] += 1

            # Preserve integer ID when purely numeric for compatibility with Form A exports
            id_out: int | str = int(id_str) if id_str.isdigit() else id_str

            # Parse per-student external electives and optional explicit in-school elective count
            external_3rd: list[str] = []
            external_4th: list[str] = []
            for ext_c_idx, ext_h in sheet_ext_cols:
                if ext_c_idx >= len(row):
                    continue
                kind, label = _parse_external_cell(ext_h, row[ext_c_idx])
                if kind == "3rd" and label:
                    external_3rd.append(label)
                elif kind == "4th" and label:
                    external_4th.append(label)

            in_school_override: int | None = None
            if "in_school_count" in id_cols and id_cols["in_school_count"] < len(row):
                raw_cnt = parse_rank_value(row[id_cols["in_school_count"]])
                if raw_cnt is not None and raw_cnt >= 1:
                    in_school_override = raw_cnt

            students.append(
                {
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
                }
            )

    if not students or not subjects:
        raise ValueError("No valid student rows were found in the uploaded file.")

    # Compute live demand summary per subject
    n_subj = len(subjects)
    demand: dict[str, dict[str, int]] = {}
    for s_idx, subj in enumerate(subjects):
        by_rank: dict[str, int] = {}
        for r in range(1, n_subj + 1):
            by_rank[str(r)] = sum(1 for st in students if st["ranks"][s_idx] == r)
        entry: dict[str, int] = {
            "1st": by_rank.get("1", 0),
            "2nd": by_rank.get("2", 0),
            "3rd": by_rank.get("3", 0),
            "4th": by_rank.get("4", 0),
            "5th": by_rank.get("5", 0),
        }
        for k in range(2, min(6, n_subj + 1)):
            entry[f"top_{k}"] = sum(by_rank.get(str(r), 0) for r in range(1, k + 1))
        entry["by_rank"] = by_rank  # type: ignore[assignment]
        demand[subj] = entry

    # Compute external-elective summary (default 3-block baseline)
    ext_3rd_counts: dict[str, int] = {}
    ext_4th_counts: dict[str, int] = {}
    reduced_load_students = 0
    extra_elective_students = 0
    required_in_school_seats = 0
    for st in students:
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
        "subjects": subjects,
        "classes": class_order,
        "class_counts": class_counts,
        "demand": demand,
        "students": students,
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
        "suggested_config": suggest_subject_config(subjects, demand, n_blocks=3, default_cap=32),
        "validation": {
            "valid": not has_errors,
            "error_count": sum(1 for item in validation_issues if item["severity"] == "error"),
            "warning_count": sum(1 for item in validation_issues if item["severity"] == "warning"),
            "issues": validation_issues[:50],
            "skipped_rows": len(skipped_rows),
            "required_in_school_seats": required_in_school_seats,
            "reduced_load_students": reduced_load_students,
            "extra_elective_students": extra_elective_students,
        },
    }


# ---------------------------------------------------------------------------
# Per-Subject Student Allocation Order Parser (Formats A, B, C)
# ---------------------------------------------------------------------------

OVERALL_HEADERS = {"overall", "total", "average", "avg", "omf", "overall_rank", "overall rank", "overall_mark", "overall mark", "score", "rank"}


def _build_student_lookup(students: list[dict[str, Any]]) -> tuple[dict[str, int], dict[tuple[str, int], int]]:
    """Build multi-key lookup maps from normalized ID / Class-# / (Class, #) to student index."""
    by_key: dict[str, int] = {}
    by_cls_num: dict[tuple[str, int], int] = {}
    for idx, st in enumerate(students):
        cls_u = str(st["class"]).strip().upper()
        num = int(st["num"])
        id_s = _clean_id(st["id"])
        by_cls_num[(cls_u, num)] = idx
        keys = {
            id_s.lower(),
            id_s.lstrip("0").lower() if id_s.isdigit() else id_s.lower(),
            f"{cls_u}-{num}".lower(),
            f"{cls_u}-{num:02d}".lower(),
            f"{cls_u} {num}".lower(),
            f"{cls_u} #{num}".lower(),
            f"{cls_u}{num}".lower(),
            f"{cls_u}{num:02d}".lower(),
        }
        for k in keys:
            if k:
                by_key[k] = idx
    return by_key, by_cls_num


def _match_student_key(raw_val: Any, by_key: dict[str, int]) -> int | None:
    s = _clean_id(raw_val)
    if not s:
        return None
    low = re.sub(r"\s+", " ", s).strip().lower()
    if low in by_key:
        return by_key[low]
    compact = re.sub(r"[\s#_-]+", "", low)
    if compact in by_key:
        return by_key[compact]
    if low.isdigit() and low.lstrip("0") in by_key:
        return by_key[low.lstrip("0")]
    return None


def parse_allocation_order(
    data: bytes | None,
    filename: str,
    students: list[dict[str, Any]],
    subjects: list[str],
    format_hint: str = "auto",
    value_type: str = "rank",
) -> dict[str, Any]:
    """Parse per-subject student allocation order in Format A, B, or C.

    Args:
        data: File bytes or None/empty for Format C (blank mock mode).
        filename: Original filename (or 'pasted.csv').
        students: Parsed student list from parse_student_choices.
        subjects: Subject names list from parse_student_choices.
        format_hint: 'auto' | 'matrix' | 'ordered_lists' | 'blank'
        value_type: For Format A (Matrix): 'rank' (1 = highest) or 'mark' (higher = highest).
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
            "unmatched_subjects": [],
            "has_overall_fallback": False,
            "order_ranks": {},
            "order_raw": {},
        }

    sheets = read_spreadsheet_sheets(data, filename or "order.csv")
    if not sheets:
        raise ValueError("Allocation order file contains no readable tables.")

    # Combine or locate primary table across sheets
    subj_by_lower = {s.lower(): s for s in subjects}
    n_students = len(students)
    by_key, by_cls_num = _build_student_lookup(students)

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

    has_id_col = any(h in ID_HEADERS for h in header_norms)
    has_cls_col = any(h in CLASS_HEADERS for h in header_norms)
    has_num_col = any(h in NUM_HEADERS for h in header_norms)
    has_overall_col = any(h in OVERALL_HEADERS for h in header_norms)

    # Determine Format A vs Format B
    if format_hint == "matrix":
        detected_kind = "matrix"
    elif format_hint == "ordered_lists":
        detected_kind = "ordered_lists"
    else:
        if has_id_col or (has_cls_col and has_num_col) or has_overall_col:
            detected_kind = "matrix"
        else:
            # Check if headers match subjects and data cells look like student IDs / Class-#
            matched_hdrs = [c for c in first_header if _clean_str(c).lower() in subj_by_lower]
            if matched_hdrs:
                # Inspect first 20 non-empty data cells under matched headers
                sample_hits = 0
                sample_total = 0
                for c_idx, raw_h in enumerate(first_header):
                    if _clean_str(raw_h).lower() not in subj_by_lower:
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
    # raw_values[s_name][stu_idx] = numeric score/rank (or list position)
    raw_values: dict[str, dict[int, float]] = {s: {} for s in subjects}
    overall_values: dict[int, float] = {}
    has_overall_fallback = False

    if detected_kind == "ordered_lists":
        for sname, header_idx, grid in usable_grids:
            header_row = grid[header_idx]
            subj_cols: list[tuple[int, str]] = []
            for c_idx, raw_h in enumerate(header_row):
                hs = _clean_str(raw_h)
                if not hs:
                    continue
                if hs.lower() in subj_by_lower:
                    subj_cols.append((c_idx, subj_by_lower[hs.lower()]))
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
                    if stu_idx not in raw_values[subj_name]:
                        pos += 1
                        raw_values[subj_name][stu_idx] = float(pos)

        detected_format = "ordered_lists"
        effective_value_type = "rank"
    else:
        # Format A: Student x Subject Matrix (supports multi-sheet matrices too)
        multi_sheet = len(usable_grids) > 1
        for sname, header_idx, grid in usable_grids:
            header_row = grid[header_idx]
            col_id = col_cls = col_num = col_overall = None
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
                elif hn in OVERALL_HEADERS and col_overall is None:
                    col_overall = c_idx
                    has_overall_fallback = True
                elif hs.lower() in subj_by_lower:
                    subj_cols.append((c_idx, subj_by_lower[hs.lower()]))
                elif hn not in NAME_HEADERS and hn not in CHI_NAME_HEADERS and hn not in IGNORED_HEADERS:
                    if hs not in seen_unmatched_subj:
                        seen_unmatched_subj.add(hs)
                        unmatched_subjects.append(hs)

            if col_id is None and col_num is None:
                # Fallback: assume column 0 is student ID / key
                col_id = 0

            for row in grid[header_idx + 1 :]:
                if not row or all(c is None or _clean_str(c) == "" for c in row):
                    continue
                stu_idx: int | None = None
                raw_ident = ""
                if col_id is not None and col_id < len(row) and _clean_id(row[col_id]):
                    raw_ident = _clean_id(row[col_id])
                    stu_idx = _match_student_key(raw_ident, by_key)
                if stu_idx is None and col_num is not None and col_num < len(row):
                    cls_s = (
                        _clean_str(row[col_cls]).upper()
                        if col_cls is not None and col_cls < len(row) and _clean_str(row[col_cls])
                        else (sname.upper() if multi_sheet else "")
                    )
                    num_v = parse_rank_value(row[col_num])
                    if cls_s and num_v is not None:
                        raw_ident = raw_ident or f"{cls_s}-{num_v}"
                        stu_idx = by_cls_num.get((cls_s, num_v))
                if stu_idx is None:
                    if raw_ident and raw_ident not in unmatched_ids:
                        unmatched_ids.append(raw_ident)
                    continue

                if col_overall is not None and col_overall < len(row):
                    ov = parse_float_value(row[col_overall])
                    if ov is not None:
                        overall_values[stu_idx] = ov

                for c_idx, subj_name in subj_cols:
                    if c_idx < len(row):
                        fv = parse_float_value(row[c_idx])
                        if fv is not None:
                            raw_values[subj_name][stu_idx] = fv

        effective_value_type = "mark" if value_type == "mark" else "rank"
        detected_format = f"matrix_{effective_value_type}"

    # Convert raw values (with optional Overall fallback) into consistent 1..N per-subject ranks
    order_ranks: dict[str, dict[str, int]] = {st["id_str"]: {} for st in students}
    order_raw: dict[str, dict[str, float | int | None]] = {st["id_str"]: {} for st in students}
    matched_per_subject: dict[str, int] = {}
    matched_students_set: set[int] = set()

    higher_is_better = effective_value_type == "mark"

    for subj in subjects:
        subj_map = raw_values[subj]
        matched_count = 0
        scored: list[tuple[int, float, float, int]] = []
        for idx in range(n_students):
            val = subj_map.get(idx)
            used_fallback = False
            if val is None and idx in overall_values:
                val = overall_values[idx]
                used_fallback = True
            if val is not None:
                matched_count += 1
                matched_students_set.add(idx)
                primary = -val if higher_is_better else val
                ov_val = overall_values.get(idx)
                tie_ov = (-ov_val if higher_is_better else ov_val) if ov_val is not None else 1e12
                # Group 0 = explicitly present (or overall fallback), Group 1 = missing
                scored.append((0 if not used_fallback else 0, primary, tie_ov, idx))
                raw_clean: float | int = int(val) if float(val).is_integer() else round(val, 2)
                order_raw[students[idx]["id_str"]][subj] = raw_clean
            else:
                scored.append((1, 1e12, 1e12, idx))
                order_raw[students[idx]["id_str"]][subj] = None

        scored.sort()
        for rank_pos, (_, _, _, idx) in enumerate(scored, start=1):
            order_ranks[students[idx]["id_str"]][subj] = rank_pos
        matched_per_subject[subj] = matched_count

    return {
        "active": len(matched_students_set) > 0,
        "detected_format": detected_format,
        "value_type": effective_value_type,
        "filename": filename,
        "matched_per_subject": matched_per_subject,
        "total_matched_students": len(matched_students_set),
        "unmatched_ids": unmatched_ids[:50],
        "unmatched_id_count": len(unmatched_ids),
        "unmatched_subjects": unmatched_subjects,
        "has_overall_fallback": has_overall_fallback,
        "order_ranks": order_ranks,
        "order_raw": order_raw,
    }
