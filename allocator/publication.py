"""Lossless publication from a Final workbook, separate from the roster-only reader."""

from __future__ import annotations

import hashlib
import json
from collections import defaultdict
from typing import Any

from .parsers import parse_round1_result, read_spreadsheet_sheets

_VERSION = "Subject Allocator / Final v1"
_POLICY_VERSION = "Subject Allocator / Final v2"
_COLUMNS = ["Student ID", "Original timetable", "Final timetable", "Decisions"]
_SLOT_FIELDS = "block subject is_external external_subject"
_STUDENT_FIELDS = "class num id id_str name chi_name external_3rd external_4th external_elective assigned_math_module change_status"
_DECISION_FIELDS = (
    "appeal_id pair_index student_id appeal_kind math_appeal math_appeal_display math_from math_to "
    "drop_subject drop_display add_subject add_display granted_subject backup_display backup_add "
    "status granted override"
)


def _keep(row: dict, fields: str) -> dict:
    return {key: row[key] for key in fields.split() if key in row}


def _encode(obj: Any) -> str:
    return json.dumps(obj, ensure_ascii=False, sort_keys=True, separators=(",", ":"), allow_nan=False)


def _digest(*tables: list[list[Any]]) -> str:
    """Detect edits to the master, audit or history after export. This is not a signature."""
    digest = hashlib.sha256()
    for table in tables:
        for row in table:
            cells = []
            for val in row:
                if isinstance(val, float) and val.is_integer():
                    val = int(val)
                cells.append("" if val is None else str(val).replace("\r\n", "\n").replace("\r", "\n"))
            while cells and not cells[-1]:
                cells.pop()
            digest.update(_encode(cells).encode("utf-8"))
        digest.update(b"\n")
    return digest.hexdigest()


def publication_history(result: dict, master: list, audit: list) -> list:
    """Include only data needed to reconstruct the two timetables and public decisions."""
    students = result.get("students") or []
    if not students or not all(st.get("round1_assignments") for st in students):
        return []  # Older in-memory solves can still be exported for teaching rosters.
    decisions = defaultdict(list)
    for item in result["appeal_audit"]:
        decisions[str(item["student_id"])].append(_keep(item, _DECISION_FIELDS))
    rows = []
    for st in students:
        sid = str(st["id_str"])
        first = {
            "id_str": sid,
            "round1_assignments": [_keep(a, _SLOT_FIELDS) for a in st["round1_assignments"]],
            "assigned_math_module": st["round1_math_module"],
            "external_elective": st["round1_external"],
        }
        final = _keep(st, _STUDENT_FIELDS)
        final["assignments"] = [_keep(a, _SLOT_FIELDS) for a in st["assignments"]]
        rows.append([sid, _encode(first), _encode(final), _encode(decisions[sid])])
    # Save policy evidence with the committee file. Include no raw scores or priority ranks.
    policy = _keep(result, "appeal_priority_mode merit_active merit_format merit_value_type selection_version")
    policy["math_summary"] = _keep(result.get("math_summary", {}), "appeals_total has_math_order")
    policy["active_formulas"] = _keep(result.get("active_formulas") or {}, "ICT")
    policy["review"] = _keep(result.get("summary", {}), "math_appellant_envy_count appellant_envy_count")
    meta = [_POLICY_VERSION, _encode(result["block_names"]), _encode(result["subjects"]), _encode(policy)]
    return [meta + [_digest([meta], rows, master, audit)], _COLUMNS] + rows


def read_publication_history(sheets: dict[str, list]) -> dict | None:
    """Refuse incomplete, changed or mixed versions before any portal write."""
    history = sheets.get("Publication_History")
    if history is None:
        return None
    error = "Final workbook history is incomplete or changed. Use the original, unedited Final workbook."
    try:
        meta, columns, *rows = history
        master, audit = sheets["All_Students_Final"], sheets["Appeal_Audit"]
        if (not rows or columns[:4] != _COLUMNS or any(columns[4:])
                or len(meta) != {_VERSION: 4, _POLICY_VERSION: 5}.get(meta[0])
                or len(rows) != len(master) - 1 or meta[-1] != _digest([meta[:-1]], rows, master, audit)):
            raise ValueError(error)
        policy = json.loads(meta[3]) if meta[0] == _POLICY_VERSION else {}
        review = policy.pop("review", {})
        if not isinstance(review, dict):
            raise ValueError(error)
        blocks, subjects = json.loads(meta[1]), json.loads(meta[2])
        originals, students, decisions = [], [], []
        ids = set()
        for sid, raw_first, raw_final, raw_items, *padding in rows:
            if any(padding):
                raise ValueError(error)
            first, final, items = map(json.loads, (raw_first, raw_final, raw_items))
            if (not sid or sid in ids or first["id_str"] != sid or final["id_str"] != sid
                    or any(str(item["student_id"]) != sid or not item["status"] for item in items)):
                raise ValueError(error)
            for slots in (first["round1_assignments"], final["assignments"]):
                if not blocks or [slot["block"] for slot in slots] != blocks:
                    raise ValueError(error)
            ids.add(sid)
            first.update(_keep(final, "class num id name chi_name"))
            originals.append(first)
            students.append(final)
            decisions.extend(items)
        if len(decisions) != len(audit) - 1:
            raise ValueError(error)
    except (AttributeError, IndexError, KeyError, TypeError, ValueError) as exc:
        raise ValueError(error) from exc
    return {
        "baseline": {"students": originals, "block_names": blocks, "subjects": subjects},
        "stage2_result": {
            **_keep(policy, "appeal_priority_mode merit_active merit_format merit_value_type selection_version math_summary active_formulas"),
            "students": students, "block_names": blocks, "subjects": subjects, "n_blocks": len(blocks),
            "appeal_audit": decisions,
            "summary": {
                **_keep(review, "math_appellant_envy_count appellant_envy_count"),
                "total_appeals": len(decisions),
                "granted_appeals": sum(bool(a.get("granted")) for a in decisions),
            },
        },
    }


def parse_saved_result(data: bytes, filename: str) -> dict:
    sheets = read_spreadsheet_sheets(data, filename)
    if len(dict(sheets)) != len(sheets):
        raise ValueError("Duplicate worksheet names. Use the original workbook.")
    saved = read_publication_history(dict(sheets))
    if saved:
        return saved
    # A bare table cannot distinguish an old Final from Round 1 or reconstruct decisions.
    baseline = parse_round1_result(data, filename)
    baseline["roster_only"] = True
    return {"baseline": baseline, "roster_only": True}
