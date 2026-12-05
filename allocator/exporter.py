"""Pure-Python multi-sheet OpenXML (.xlsx) and CSV/ZIP exporter.

Compatible with Apple Numbers and Microsoft Excel, with CJK column-width
handling and UTF-8 BOM CSV output.
"""

from __future__ import annotations

import csv
import io
import re
import xml.etree.ElementTree as ET
import zipfile
from typing import Any
from xml.sax.saxutils import escape

from .parsers import rank_ordinal

NS_MAIN = "http://schemas.openxmlformats.org/spreadsheetml/2006/main"
NS_REL = "http://schemas.openxmlformats.org/officeDocument/2006/relationships"

INVALID_SHEET_CHARS_RE = re.compile(r"[:\\/?*\[\]]")


def col_letter(idx: int) -> str:
    """Convert 1-based column index to Excel column letter (1->A, 24->X)."""
    letters: list[str] = []
    while idx > 0:
        idx, rem = divmod(idx - 1, 26)
        letters.append(chr(65 + rem))
    return "".join(reversed(letters))


def display_width(val: Any) -> int:
    """Estimate column width accounting for wide CJK characters."""
    s = str(val)
    return sum(2 if ord(ch) > 127 else 1 for ch in s)


def sanitize_sheet_name(name: str, existing: set[str]) -> str:
    """Sanitize an Excel worksheet tab name (<= 31 chars, unique, valid chars)."""
    clean = INVALID_SHEET_CHARS_RE.sub("_", str(name)).strip() or "Sheet"
    base = clean[:31]
    cand = base
    suffix = 2
    while cand.lower() in existing:
        tag = f" ({suffix})"
        cand = f"{base[: 31 - len(tag)]}{tag}"
        suffix += 1
    existing.add(cand.lower())
    return cand


def build_worksheet_xml(
    rows: list[list[Any]],
    header_rows: set[int] | None = None,
    bold_rows: set[int] | None = None,
) -> str:
    """Render an OpenXML worksheet with inline strings and CJK-aware column widths."""
    header_rows = header_rows or set()
    bold_rows = bold_rows or set()
    max_cols = max((len(r) for r in rows), default=1)
    col_widths = [8] * max_cols
    for r in rows:
        for c_idx, val in enumerate(r):
            if val is not None and val != "":
                col_widths[c_idx] = min(46, max(col_widths[c_idx], display_width(val) + 3))

    cols_xml = "".join(
        f'<col min="{i + 1}" max="{i + 1}" width="{w}" customWidth="1"/>'
        for i, w in enumerate(col_widths)
    )

    row_chunks: list[str] = []
    for r_idx, row in enumerate(rows, start=1):
        style = 1 if r_idx in header_rows else (2 if r_idx in bold_rows else 0)
        cells: list[str] = []
        for c_idx, val in enumerate(row, start=1):
            if val is None or val == "":
                continue
            ref = f"{col_letter(c_idx)}{r_idx}"
            if isinstance(val, (int, float)) and not isinstance(val, bool):
                cells.append(f'<c r="{ref}" s="{style}"><v>{val}</v></c>')
            else:
                text = escape(str(val))
                cells.append(
                    f'<c r="{ref}" t="inlineStr" s="{style}"><is><t xml:space="preserve">{text}</t></is></c>'
                )
        row_chunks.append(f'<row r="{r_idx}">{"".join(cells)}</row>')

    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<worksheet xmlns="{NS_MAIN}">'
        f'<cols>{cols_xml}</cols>'
        f'<sheetData>{"".join(row_chunks)}</sheetData>'
        '</worksheet>'
    )


def build_styles_xml() -> str:
    """Minimal OpenXML stylesheet: 0=normal, 1=header fill+bold, 2=bold."""
    return (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<styleSheet xmlns="{NS_MAIN}">'
        '<fonts count="2">'
        '<font><sz val="11"/><name val="Calibri"/></font>'
        '<font><b/><sz val="11"/><name val="Calibri"/></font>'
        '</fonts>'
        '<fills count="3">'
        '<fill><patternFill patternType="none"/></fill>'
        '<fill><patternFill patternType="gray125"/></fill>'
        '<fill><patternFill patternType="solid"><fgColor rgb="FFE4EFE9"/></patternFill></fill>'
        '</fills>'
        '<borders count="2">'
        '<border><left/><right/><top/><bottom/><diagonal/></border>'
        '<border><left/><right/><top/><bottom style="thin"><color rgb="FFB7CCC1"/></bottom><diagonal/></border>'
        '</borders>'
        '<cellStyleXfs count="1"><xf numFmtId="0" fontId="0" fillId="0" borderId="0"/></cellStyleXfs>'
        '<cellXfs count="3">'
        '<xf numFmtId="0" fontId="0" fillId="0" borderId="0" xfId="0"/>'
        '<xf numFmtId="0" fontId="1" fillId="2" borderId="1" xfId="0" applyFont="1" applyFill="1" applyBorder="1"/>'
        '<xf numFmtId="0" fontId="1" fillId="0" borderId="0" xfId="0" applyFont="1"/>'
        '</cellXfs>'
        '</styleSheet>'
    )


def _format_tie_breaker_label(tie_breaker: str | None) -> str:
    tb = str(tie_breaker or "").strip()
    if not tb or tb.lower() == "none":
        return "None (row order)"
    return tb


def _format_rank_weights_summary(weights: list[Any]) -> str:
    return ", ".join(f"{rank_ordinal(idx + 1)}={w}" for idx, w in enumerate(weights))


def _format_rank_weights_csv(weights: list[Any]) -> str:
    return ", ".join(str(w) for w in weights)


def _append_formula_rules_section(
    rows: list[list[Any]],
    header_rows: set[int],
    bold_rows: set[int],
    formula_rules: list[dict[str, Any]],
    tie_breaker: str | None,
    formula_customized: bool,
) -> None:
    if not formula_rules:
        return
    rows.append([])
    bold_rows.add(len(rows) + 1)
    status_label = "Custom" if formula_customized else "Default"
    rows.append([f"Marksheet Formula Rules ({status_label})"])
    header_rows.add(len(rows) + 1)
    rows.append(["Subject", "Formula", "Status", "Source Columns"])
    for rule in formula_rules:
        is_c = bool(rule.get("is_custom"))
        src = ", ".join(str(c) for c in (rule.get("source_columns") or []) if c)
        rows.append(
            [
                rule.get("subject", ""),
                rule.get("formula", ""),
                "Custom" if is_c else "Default",
                src,
            ]
        )
    tb_is_custom = bool(formula_customized and str(tie_breaker or "").upper() != "AVG")
    rows.append(
        [
            "Tie-breaker",
            _format_tie_breaker_label(tie_breaker),
            "Custom" if tb_is_custom else "Default",
            "Secondary sort before row order",
        ]
    )


def _format_order_val(merit_rank: int | None, merit_raw: Any, value_type: str | None) -> str:
    if merit_rank is None:
        return ""
    if merit_raw is not None and value_type == "mark":
        return f"#{merit_rank} ({merit_raw})"
    if merit_raw is not None and value_type == "rank" and str(merit_raw) != str(merit_rank):
        return f"#{merit_rank} (raw {merit_raw})"
    return f"#{merit_rank}"


def _format_math_status(hit: str | None) -> str:
    h = str(hit or "").strip().lower()
    if h == "1st":
        return "1st"
    if h == "2nd":
        return "2nd"
    if h == "unsuccessful":
        return "Unsuccessful"
    if h == "added":
        return "Added"
    if h == "dropped":
        return "Dropped"
    return ""


def _student_table_rows(scenario: dict[str, Any], subjects: list[str]) -> tuple[list[str], list[list[Any]]]:
    block_names = scenario["block_names"]
    k = scenario["n_blocks"]
    merit_active = bool(scenario.get("merit_active"))
    val_type = scenario.get("merit_value_type")
    exp_subjects = scenario.get("offered_subjects") or subjects
    students_list = scenario["students"]
    has_math_module = any(
        str(st.get("math_module_choice") or st.get("assigned_math_module") or st.get("math_module") or "").strip()
        for st in students_list
    )
    ms = scenario.get("math_summary") or {}
    math_val_type = ms.get("math_value_type") or val_type
    has_math_order_col = has_math_module and any(st.get("math_order_rank") is not None for st in students_list)

    header: list[str] = ["Class", "#", "ID", "Name", "姓名"]
    for bn in block_names:
        header.extend([f"{bn}_Subject", f"{bn}_Rank"])
        if merit_active:
            header.append(f"{bn}_Order")
    header.append("External_Elective")
    if has_math_module:
        header.extend(["Math_Choice", "Math_Module", "Math_Status"])
        if has_math_order_col:
            header.append("Math_Order")
    header.extend(
        ["Assigned_Ranks", f"Top{k}_Hits", "Miss_Count", "Max_Miss_Depth", "Rank_Sum", *exp_subjects]
    )

    rows: list[list[Any]] = []
    for st in students_list:
        r: list[Any] = [st["class"], st["num"], st["id"], st["name"], st["chi_name"]]
        for asgn in st["assignments"]:
            r.extend([asgn["subject"], asgn["rank_ordinal"]])
            if merit_active:
                r.append(_format_order_val(asgn.get("merit_rank"), asgn.get("merit_raw"), val_type))
        r.append(st.get("external_elective", ""))
        if has_math_module:
            assigned_mm = str(
                st.get("assigned_math_module") if "assigned_math_module" in st else (st.get("math_module") or "")
            ).strip()
            choice_mm = str(st.get("math_module_choice") or "").strip()
            r.extend([choice_mm, assigned_mm, _format_math_status(st.get("math_choice_hit"))])
            if has_math_order_col:
                r.append(_format_order_val(st.get("math_order_rank"), st.get("math_raw_score"), math_val_type))
        r.extend(
            [
                st["assigned_ranks_str"],
                st["topk_hits"],
                st.get("miss_count", max(0, st.get("required_electives", k) - st["topk_hits"])),
                st.get("max_miss_depth", 0),
                st["rank_sum"],
                *st["all_ranks"],
            ]
        )
        rows.append(r)
    return header, rows


def _roster_table_rows(scenario: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    merit_active = bool(scenario.get("merit_active"))
    val_type = scenario.get("merit_value_type")
    ms = scenario.get("math_summary") or {}
    math_val_type = ms.get("math_value_type") or val_type
    has_math_ord = bool(ms.get("has_math_order"))
    header = ["Block", "Subject", "Class_Size", "Cap", "Class", "#", "ID", "Name", "姓名", "Preference_Rank", "Allocation_Order"]
    rows: list[list[Any]] = []
    for r in scenario["rosters"]:
        order_str = _format_order_val(r.get("merit_rank"), r.get("merit_raw"), val_type) if merit_active else ""
        rows.append(
            [
                r["block"],
                r["subject"],
                r["class_size"],
                r["cap"],
                r["class"],
                r["num"],
                r["id"],
                r["name"],
                r["chi_name"],
                r["preference_rank_ordinal"],
                order_str,
            ]
        )
    math_rosters = scenario.get("math_rosters") or {}
    for mod in ("M1", "M2"):
        for r in math_rosters.get(mod) or []:
            ord_str = (
                _format_order_val(r.get("math_order_rank"), r.get("math_raw_score"), math_val_type)
                if has_math_ord
                else ""
            )
            rows.append(
                [
                    "Ext Math",
                    mod,
                    r["class_size"],
                    r["cap"],
                    r["class"],
                    r["num"],
                    r["id"],
                    r["name"],
                    r["chi_name"],
                    r.get("math_choice_hit") or r.get("preference_rank_ordinal") or "",
                    ord_str,
                ]
            )
    return header, rows


def _build_summary_rows(
    scenario: dict[str, Any],
    all_scenarios: list[dict[str, Any]] | None = None,
) -> tuple[list[list[Any]], set[int], set[int]]:
    k = scenario["n_blocks"]
    rc = scenario["rank_counts"]
    merit_active = bool(scenario.get("merit_active"))
    val_type = scenario.get("merit_value_type")

    # Class count breakdown
    cls_counts: dict[str, int] = {}
    for st in scenario["students"]:
        cls_counts[st["class"]] = cls_counts.get(st["class"], 0) + 1
    cls_breakdown = ", ".join(f"{c} ({n})" for c, n in cls_counts.items())

    mode_label = (
        "Mode 1: Max Cohort Satisfaction + Order Tie-Break"
        if scenario["allocation_mode"] == "cohort_satisfaction"
        else "Mode 2: Strict Per-Subject Merit Priority"
    )
    topk_parts = " / ".join(str(rc.get(str(r), 0)) for r in range(1, k + 1))

    m_offered = scenario.get("m_offered", len(scenario.get("offered_subjects") or []))
    excluded_subjs = scenario.get("excluded_subjects") or []
    scoring_label = scenario.get("scoring_target_label") or scenario.get("scoring_target") or ""
    scoring_pts = scenario.get("scoring_points")
    scoring_pts_max = scenario.get("scoring_points_max")
    pen_gt_k = scenario.get("penalty_gt_k", scenario.get("penalty_gt3", 0))
    miss_1 = scenario.get("miss_1_seats", scenario.get("rank_k1_seats", 0))
    miss_2 = scenario.get("miss_2_seats", scenario.get("rank_k2_seats", 0))
    miss_3p = scenario.get("miss_3_plus_seats", scenario.get("rank_k3_plus_seats", 0))
    multi_miss = scenario.get("multi_miss_students", 0)
    tail_units = scenario.get("tail_penalty_units", 0)
    worst_miss = scenario.get("worst_miss", 0)
    worst_rank = scenario.get("worst_rank", 0)
    has_reduced = bool(scenario.get("reduced_load_students"))
    primary_desc = f"primary choices (top {k}; top {max(1, k - 1)} for External-3rd)" if has_reduced else f"top {k} choices"
    scoring_detail = (
        f"Tail units: {tail_units}"
        if scenario.get("scoring_target") == "tail_penalty"
        else (f"Points: {scoring_pts}/{scoring_pts_max}" if scoring_pts is not None else "")
    )

    rows: list[list[Any]] = [
        [f"Subject Allocation Summary: {scenario['label']}", "", "", "", "", ""],
        [],
        ["Metric", "Value", "Details"],
        ["Scenario", scenario["label"], scenario.get("optimality_note", "")],
        ["Allocation Mode", mode_label, f"Solved in {scenario['solve_seconds']}s ({scenario['layouts_evaluated']} layouts screened)"],
        [
            "Scoring Target",
            scoring_label,
            scoring_detail,
        ],
        ["Students Allocated", scenario["n_students"], cls_breakdown],
        ["Offered Classes", scenario["n_classes"], f"Blocks: {', '.join(scenario['block_names'])}"],
    ]
    if scenario.get("rank_weights"):
        rw = scenario["rank_weights"]
        shift_flag = scenario.get("custom_weights_shift_ext3")
        shift_txt = "On" if (True if shift_flag is None else bool(shift_flag)) else "Off"
        rows.insert(
            6,
            [
                "Custom Point Weights",
                _format_rank_weights_summary(rw),
                f"Ext-3rd backup shift: {shift_txt}",
            ],
        )
    if excluded_subjs:
        rows.append(
            [
                "Unoffered Subjects Excluded",
                ", ".join(excluded_subjs),
                f"Remaining {m_offered} offered subjects shifted up to contiguous ranks 1..{m_offered}",
            ]
        )
    if scenario.get("has_external_electives"):
        rows.append(
            [
                "External Electives",
                f"{scenario.get('reduced_load_students', 0)} reduced-load / {scenario.get('extra_elective_students', 0)} 4th-elective",
                f"{scenario['total_seats']} total in-school elective seats required",
            ]
        )
    if scenario.get("f4_repeaters_count"):
        r_f4 = int(scenario["f4_repeaters_count"])
        rows.append(
            [
                "F4 Repeaters / Priority Entrants",
                r_f4,
                f"Placed at top priority ranks 1..{r_f4} across every subject ahead of all F3 students",
            ]
        )
    formula_rules = scenario.get("formula_rules") or []
    if formula_rules:
        tb_label = _format_tie_breaker_label(scenario.get("tie_breaker"))
        custom_cnt = sum(1 for r in formula_rules if r.get("is_custom"))
        is_cust = bool(scenario.get("formula_customized")) or custom_cnt > 0
        detail_bits = [f"Tie-break: {tb_label}"]
        if custom_cnt > 0:
            detail_bits.append(f"{custom_cnt} custom subject formula(s)")
        rows.append(
            [
                "Marksheet Formulas",
                "Custom" if is_cust else "Default",
                "; ".join(detail_bits),
            ]
        )
    excl_students = scenario.get("excluded_students") or []
    if excl_students:
        rows.append(
            [
                "Excluded_Students (0 Seats)",
                len(excl_students),
                "F3 repeaters / leaving students excluded from allocation (0 seats occupied)",
            ]
        )

    rows.extend(
        [
            [
                "Full Primary Students",
                f"{scenario['full_topk_students']} / {scenario['n_students']}",
                f"{scenario['full_topk_pct']}% receive all required in-school electives from their {primary_desc}",
            ],
            [
                "Students with <= 1 Miss",
                f"{scenario['near_topk_students']} / {scenario['n_students']}",
                f"{scenario['near_topk_pct']}% receive at least k_i - 1 primary choices",
            ],
            [
                "Primary Seats Granted",
                f"{scenario['topk_seats']} / {scenario['total_seats']}",
                f"{scenario['topk_seats_pct']}% of {scenario['total_seats']} total in-school elective seats",
            ],
            [f"1st..{k}th Choice Seats", topk_parts, "Raw preference rank counts"],
            [
                "+1 Miss / +2 Tail / +3+ Tail Seats",
                f"{miss_1} / {miss_2} / {miss_3p}",
                f"Miss depth sum (>k_i) = {pen_gt_k}; Tail penalty units = {tail_units}",
            ],
            [
                "Multi-Miss Students (>=2 misses)",
                multi_miss,
                f"Worst miss: +{worst_miss}; Worst choice: {rank_ordinal(worst_rank)}"
                if worst_rank
                else "No misses",
            ],
            ["Total Rank Sum (Mean Rank)", scenario["total_rank_sum"], f"Mean rank = {scenario['mean_rank']}"],
            [
                "Justified Envy Count",
                scenario["justified_envy_count"],
                "Audited across all block-feasible subject swaps" if merit_active else "Allocation order not provided (mock mode)",
            ],
            [],
        ]
    )

    header_rows = {1, 3}
    bold_rows: set[int] = set()
    bold_rows.add(len(rows) + 1)
    rows.append(["Block Timetable & Class Sizes"])
    header_rows.add(len(rows) + 1)
    rows.append(["Block", "Subject", "Enrolled", "Cap", "Utilization / Breakdown", "Cut-off Order"])

    block_ext_counts = scenario.get("block_external_counts") or {}
    for bn in scenario["block_names"]:
        entries = scenario["blocks"].get(bn, [])
        block_in_school = sum(e["enrolled"] for e in entries)
        block_ext = int(block_ext_counts.get(bn, 0))
        for entry in entries:
            cutoff_str = (
                _format_order_val(entry.get("cutoff_rank"), entry.get("cutoff_raw"), val_type)
                if merit_active
                else ""
            )
            rows.append(
                [
                    bn,
                    entry["section_label"],
                    entry["enrolled"],
                    entry["cap"],
                    f"{entry['utilization_pct']}%",
                    cutoff_str,
                ]
            )
        if scenario.get("has_external_electives"):
            bold_rows.add(len(rows) + 1)
            rows.append(
                [
                    bn,
                    "External / Free",
                    block_ext,
                    "-",
                    f"{block_in_school} in-school · {block_ext} external",
                    "",
                ]
            )

    ms = scenario.get("math_summary")
    if isinstance(ms, dict):
        m_val_type = ms.get("math_value_type") or val_type
        m_has_ord = bool(ms.get("has_math_order"))
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append([
            f"Extended Mathematics (M1 / M2) — Outside Elective Blocks ({ms.get('priority_source', 'Preferences only')})"
        ])
        header_rows.add(len(rows) + 1)
        rows.append([
            "Module", "Enrolled", "Cap", "Vacancies", "1st Demand", "Backup Demand",
            "Utilization", "Cut-off Order",
        ])
        for mod, mk in (("M1", "m1"), ("M2", "m2")):
            cap_v = int(ms.get(f"{mk}_cap", 36))
            enr_v = int(ms.get(f"{mk}_enrolled", 0))
            vac_v = max(0, cap_v - enr_v)
            util_s = "Closed" if cap_v == 0 else f"{round(100.0 * enr_v / cap_v, 1)}%"
            cut_s = (
                _format_order_val(ms.get(f"{mk}_cutoff_rank"), ms.get(f"{mk}_cutoff_raw"), m_val_type)
                if m_has_ord
                else ""
            )
            rows.append([
                mod,
                enr_v,
                cap_v,
                vac_v,
                int(ms.get(f"{mk}_1st_demand", 0)),
                int(ms.get(f"{mk}_backup_demand", 0)),
                util_s,
                cut_s,
            ])
        rows.append([
            "Outcomes",
            f"1st: {ms.get('first_choice_hits', 0)}",
            f"Backup: {ms.get('backup_hits', 0)}",
            f"Unsuccessful: {ms.get('unsuccessful_count', 0)}",
            f"Core only: {ms.get('core_only_count', 0)}",
            f"Applicants: {ms.get('total_applicants', 0)}",
            f"Envy: {ms.get('math_envy_count', 0)}",
            ms.get("priority_source", "Preferences only"),
        ])

    if scenario.get("tail_cases"):
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append([f"Tail & Multi-Miss Students ({len(scenario['tail_cases'])})"])
        header_rows.add(len(rows) + 1)
        rows.append(["Class", "#", "ID", "Name", "姓名", "Primary_K", "Misses", "Worst_Miss", *scenario["block_names"]])
        for c in scenario["tail_cases"]:
            m_depth = c.get("max_miss_depth", 0)
            rows.append(
                [
                    c["class"],
                    c["num"],
                    c["id"],
                    c["name"],
                    c["chi_name"],
                    c.get("required_electives", k),
                    c.get("miss_count", 0),
                    f"+{m_depth}" if m_depth else "0",
                    *[f"{a['subject']} ({a['rank_ordinal']})" for a in c["assignments"]],
                ]
            )

    if all_scenarios and len(all_scenarios) > 1:
        has_custom_cols = any(sc.get("rank_weights") is not None or sc.get("custom_points") is not None for sc in all_scenarios)
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append(["Scenario Comparison"])
        header_rows.add(len(rows) + 1)
        comp_header = [
            "Scenario",
            "Scoring Target",
            "Classes",
            "Full Primary",
            "Primary Seats",
            "+1 / +2 / +3+ Miss",
            "Multi-Miss",
            "Tail Units",
            "Worst Choice",
            "Penalty (>k_i)",
            "Total Rank Sum",
            "Score",
            "Justified Envy",
        ]
        if has_custom_cols:
            comp_header.extend(["Custom Points", "Rank Weights", "Ext-3rd Shift"])
        rows.append(comp_header)
        for sc in all_scenarios:
            sc_m1 = sc.get("miss_1_seats", sc.get("rank_k1_seats", 0))
            sc_m2 = sc.get("miss_2_seats", sc.get("rank_k2_seats", 0))
            sc_m3 = sc.get("miss_3_plus_seats", sc.get("rank_k3_plus_seats", 0))
            sc_wr = sc.get("worst_rank", 0)
            sc_score = (
                f"Tail {sc.get('tail_penalty_units', 0)}"
                if sc.get("scoring_target") == "tail_penalty"
                else (
                    f"{sc.get('scoring_points', '')}/{sc.get('scoring_points_max', '')}"
                    if sc.get("scoring_points") is not None
                    else ""
                )
            )
            comp_row: list[Any] = [
                sc["label"],
                sc.get("scoring_target_label", sc.get("scoring_target", "")),
                sc["n_classes"],
                f"{sc['full_topk_students']} / {sc['n_students']} ({sc['full_topk_pct']}%)",
                f"{sc['topk_seats']} / {sc['total_seats']} ({sc['topk_seats_pct']}%)",
                f"{sc_m1} / {sc_m2} / {sc_m3}",
                sc.get("multi_miss_students", 0),
                sc.get("tail_penalty_units", 0),
                rank_ordinal(sc_wr) if sc_wr else "",
                sc.get("penalty_gt_k", sc.get("penalty_gt3", 0)),
                sc["total_rank_sum"],
                sc_score,
                sc["justified_envy_count"],
            ]
            if has_custom_cols:
                cp = sc.get("custom_points")
                cp_max = sc.get("custom_points_max")
                rw = sc.get("rank_weights")
                shift_flag = sc.get("custom_weights_shift_ext3")
                comp_row.extend(
                    [
                        f"{cp}/{cp_max}" if cp is not None else "",
                        _format_rank_weights_summary(rw) if rw else "",
                        ("On" if (True if shift_flag is None else bool(shift_flag)) else "Off") if rw else "",
                    ]
                )
            rows.append(comp_row)

    if excl_students:
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append([f"Excluded_Students (Informational — 0 Seats Occupied, {len(excl_students)} student(s))"])
        header_rows.add(len(rows) + 1)
        rows.append(["Class", "#", "ID", "Name", "姓名", "Reason", "Seats_Occupied"])
        for ex in excl_students:
            rows.append(
                [
                    ex.get("class", ""),
                    ex.get("num", ""),
                    ex.get("id", ex.get("id_str", "")),
                    ex.get("name", ""),
                    ex.get("chi_name", ""),
                    ex.get("reason", "Excluded"),
                    0,
                ]
            )

    if formula_rules:
        _append_formula_rules_section(
            rows,
            header_rows,
            bold_rows,
            formula_rules,
            scenario.get("tie_breaker"),
            bool(scenario.get("formula_customized")),
        )

    return rows, header_rows, bold_rows


def _excluded_students_table_rows(excluded_students: list[dict[str, Any]]) -> tuple[list[str], list[list[Any]]]:
    header = ["Class", "#", "ID", "Name", "姓名", "Reason", "Seats_Occupied"]
    rows = [
        [
            ex.get("class", ""),
            ex.get("num", ""),
            ex.get("id", ex.get("id_str", "")),
            ex.get("name", ""),
            ex.get("chi_name", ""),
            ex.get("reason", "Excluded"),
            0,
        ]
        for ex in excluded_students
    ]
    return header, rows


def build_xlsx_bytes(
    scenario: dict[str, Any],
    subjects: list[str],
    all_scenarios: list[dict[str, Any]] | None = None,
) -> bytes:
    """Package Summary, per-class sheets, All Students, per-block Rosters, and optional Excluded_Students into .xlsx bytes."""
    used_names: set[str] = set()
    sheets: list[tuple[str, str]] = []

    sum_rows, sum_headers, sum_bold = _build_summary_rows(scenario, all_scenarios=all_scenarios)
    sheets.append((sanitize_sheet_name("Summary", used_names), build_worksheet_xml(sum_rows, sum_headers, sum_bold)))

    stu_header, stu_body = _student_table_rows(scenario, subjects)
    class_order: list[str] = []
    for st in scenario["students"]:
        if st["class"] not in class_order:
            class_order.append(st["class"])

    for cls_name in class_order:
        cls_rows = [stu_header] + [r for r in stu_body if r[0] == cls_name]
        sheets.append((sanitize_sheet_name(cls_name, used_names), build_worksheet_xml(cls_rows, {1})))

    sheets.append((sanitize_sheet_name("All Students", used_names), build_worksheet_xml([stu_header] + stu_body, {1})))

    ros_header, ros_body = _roster_table_rows(scenario)
    for bn in scenario["block_names"]:
        blk_rows = [ros_header] + [r for r in ros_body if r[0] == bn]
        sheets.append((sanitize_sheet_name(f"{bn} Rosters", used_names), build_worksheet_xml(blk_rows, {1})))

    math_ros_rows = [r for r in ros_body if r[0] == "Ext Math"]
    if math_ros_rows:
        sheets.append((sanitize_sheet_name("M1-M2 Rosters", used_names), build_worksheet_xml([ros_header] + math_ros_rows, {1})))

    excl_students = scenario.get("excluded_students") or []
    if excl_students:
        ex_h, ex_rows = _excluded_students_table_rows(excl_students)
        sheets.append((sanitize_sheet_name("Excluded_Students", used_names), build_worksheet_xml([ex_h] + ex_rows, {1})))

    return _package_xlsx_sheets(sheets)


def _package_xlsx_sheets(sheets: list[tuple[str, str]]) -> bytes:
    """Package [(sheet_name, worksheet_xml), ...] into OpenXML .xlsx bytes."""
    sheet_overrides = "".join(
        f'<Override PartName="/xl/worksheets/sheet{i}.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
        for i in range(1, len(sheets) + 1)
    )
    content_types = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
        '<Default Extension="rels" ContentType="application/vnd.openxmlformats-officedocument.relationships+xml"/>'
        '<Default Extension="xml" ContentType="application/xml"/>'
        '<Override PartName="/xl/workbook.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
        '<Override PartName="/xl/styles.xml" '
        'ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.styles+xml"/>'
        f'{sheet_overrides}'
        '</Types>'
    )
    root_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        '<Relationship Id="rId1" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" '
        'Target="xl/workbook.xml"/>'
        '</Relationships>'
    )
    wb_sheets = "".join(
        f'<sheet name="{escape(name)}" sheetId="{i}" r:id="rId{i}"/>'
        for i, (name, _) in enumerate(sheets, start=1)
    )
    workbook_xml = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        f'<workbook xmlns="{NS_MAIN}" xmlns:r="{NS_REL}">'
        f'<sheets>{wb_sheets}</sheets>'
        '</workbook>'
    )
    wb_rels_items = "".join(
        f'<Relationship Id="rId{i}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" '
        f'Target="worksheets/sheet{i}.xml"/>'
        for i in range(1, len(sheets) + 1)
    ) + (
        f'<Relationship Id="rId{len(sheets) + 1}" '
        'Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/styles" '
        'Target="styles.xml"/>'
    )
    wb_rels = (
        '<?xml version="1.0" encoding="UTF-8" standalone="yes"?>\n'
        '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
        f'{wb_rels_items}'
        '</Relationships>'
    )

    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("[Content_Types].xml", content_types)
        zf.writestr("_rels/.rels", root_rels)
        zf.writestr("xl/workbook.xml", workbook_xml)
        zf.writestr("xl/_rels/workbook.xml.rels", wb_rels)
        zf.writestr("xl/styles.xml", build_styles_xml())
        for i, (_, xml_str) in enumerate(sheets, start=1):
            zf.writestr(f"xl/worksheets/sheet{i}.xml", xml_str)
    return out.getvalue()


def verify_xlsx_bytes(data: bytes) -> list[tuple[str, int]]:
    """Parse every XML part inside .xlsx bytes and return [(sheet_name, row_count), ...]."""
    out: list[tuple[str, int]] = []
    with zipfile.ZipFile(io.BytesIO(data), "r") as zf:
        for name in zf.namelist():
            if name.endswith(".xml") or name.endswith(".rels"):
                ET.fromstring(zf.read(name))
        wb = ET.fromstring(zf.read("xl/workbook.xml"))
        sheet_elems = wb.findall(f".//{{{NS_MAIN}}}sheet")
        for idx, elem in enumerate(sheet_elems, start=1):
            ws = ET.fromstring(zf.read(f"xl/worksheets/sheet{idx}.xml"))
            nrows = len(ws.findall(f".//{{{NS_MAIN}}}row"))
            out.append((elem.attrib["name"], nrows))
    return out


# ---------------------------------------------------------------------------
# CSV & ZIP bundle builders (UTF-8 BOM utf-8-sig)
# ---------------------------------------------------------------------------


def _rows_to_csv_bytes(header: list[str], rows: list[list[Any]]) -> bytes:
    buf = io.StringIO()
    writer = csv.writer(buf)
    writer.writerow(header)
    for row in rows:
        writer.writerow(["" if v is None else v for v in row])
    return buf.getvalue().encode("utf-8-sig")


def build_students_csv_bytes(scenario: dict[str, Any], subjects: list[str]) -> bytes:
    header, rows = _student_table_rows(scenario, subjects)
    return _rows_to_csv_bytes(header, rows)


def build_rosters_csv_bytes(scenario: dict[str, Any]) -> bytes:
    header, rows = _roster_table_rows(scenario)
    return _rows_to_csv_bytes(header, rows)


def build_comparison_csv_bytes(scenarios: list[dict[str, Any]]) -> bytes:
    if not scenarios:
        return b""
    first = scenarios[0]
    k = first["n_blocks"]
    block_names = first["block_names"]
    header = [
        "Scenario",
        "Scoring_Target",
        "Allocation_Mode",
        "Excluded_Subjects",
        "Total_Classes",
        f"Full_Top{k}_Students",
        f"Full_Top{k}_Pct",
        f"Top{k}_Seats",
        f"Top{k}_Seats_Pct",
        "1st",
        "2nd",
        "3rd",
        f"{k + 1}th",
        f"{k + 2}th",
        f"{k + 3}th_Plus",
        "Miss_1_Seats",
        "Miss_2_Seats",
        "Miss_3_Plus_Seats",
        "Multi_Miss_Students",
        "Tail_Penalty_Units",
        "Worst_Miss",
        "Worst_Rank",
        f"Penalty_Gt{k}",
        "Total_Rank_Sum",
        "Mean_Rank",
        "Scoring_Points",
        "Scoring_Points_Max",
        "Custom_Points",
        "Custom_Points_Max",
        "Rank_Weights",
        "Custom_Weights_Shift_Ext3",
        "Justified_Envy",
        *[f"{bn}_Classes" for bn in block_names],
    ]
    rows: list[list[Any]] = []
    for sc in scenarios:
        rc = sc["rank_counts"]
        blk_strs = [
            " | ".join(f"{item['section_label']}:{item['enrolled']}/{item['cap']}" for item in sc["blocks"].get(bn, []))
            for bn in block_names
        ]
        rows.append(
            [
                sc["label"],
                sc.get("scoring_target", ""),
                sc["allocation_mode"],
                ", ".join(sc.get("excluded_subjects") or []),
                sc["n_classes"],
                sc["full_topk_students"],
                sc["full_topk_pct"],
                sc["topk_seats"],
                sc["topk_seats_pct"],
                rc.get("1", 0),
                rc.get("2", 0),
                rc.get("3", 0),
                sc["rank_k1_seats"],
                sc["rank_k2_seats"],
                sc["rank_k3_plus_seats"],
                sc.get("miss_1_seats", sc["rank_k1_seats"]),
                sc.get("miss_2_seats", sc["rank_k2_seats"]),
                sc.get("miss_3_plus_seats", sc["rank_k3_plus_seats"]),
                sc.get("multi_miss_students", 0),
                sc.get("tail_penalty_units", 0),
                sc.get("worst_miss", 0),
                sc.get("worst_rank", 0),
                sc.get("penalty_gt_k", sc.get("penalty_gt3", 0)),
                sc["total_rank_sum"],
                sc["mean_rank"],
                "" if sc.get("scoring_points") is None else sc.get("scoring_points"),
                "" if sc.get("scoring_points_max") is None else sc.get("scoring_points_max"),
                "" if sc.get("custom_points") is None else sc.get("custom_points"),
                "" if sc.get("custom_points_max") is None else sc.get("custom_points_max"),
                _format_rank_weights_csv(sc["rank_weights"]) if sc.get("rank_weights") else "",
                (
                    ""
                    if not sc.get("rank_weights")
                    else ("true" if (True if sc.get("custom_weights_shift_ext3") is None else bool(sc.get("custom_weights_shift_ext3"))) else "false")
                ),
                sc["justified_envy_count"],
                *blk_strs,
            ]
        )
    return _rows_to_csv_bytes(header, rows)


def build_csv_zip_bytes(
    scenario: dict[str, Any],
    subjects: list[str],
    all_scenarios: list[dict[str, Any]],
) -> bytes:
    """Bundle students.csv, rosters.csv, and comparison_summary.csv into one ZIP archive."""
    out = io.BytesIO()
    slug = re.sub(r"[^A-Za-z0-9_-]+", "_", scenario.get("slug", "allocation")).strip("_") or "allocation"
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(f"{slug}_students.csv", build_students_csv_bytes(scenario, subjects))
        zf.writestr(f"{slug}_rosters.csv", build_rosters_csv_bytes(scenario))
        zf.writestr("comparison_summary.csv", build_comparison_csv_bytes(all_scenarios))
        excl_students = scenario.get("excluded_students") or []
        if excl_students:
            ex_h, ex_rows = _excluded_students_table_rows(excl_students)
            zf.writestr("excluded_students.csv", _rows_to_csv_bytes(ex_h, ex_rows))
    return out.getvalue()


# ---------------------------------------------------------------------------
# Stage 2 Post-Result Appeals Exporters (.xlsx & CSV / ZIP)
# ---------------------------------------------------------------------------


def _stage2_audit_table_rows(result: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    header = [
        "Appeal_ID",
        "Pair",
        "Appeal_Type",
        "Class",
        "#",
        "ID",
        "Name",
        "姓名",
        "Round1_Subjects",
        "Drop",
        "Add",
        "Backup_Add",
        "Override",
        "Add_Merit_Order",
        "R1_Cutoff",
        "Met_R1_Cutoff",
        "Status",
        "Mechanism",
        "Final_Subjects",
        "Final_Timetable",
        "Explanation",
        "Note",
    ]
    rows: list[list[Any]] = []
    for item in result.get("appeal_audit") or []:
        met = item.get("met_r1_cutoff")
        met_str = "Yes" if met is True else ("No" if met is False else "")
        ap_type = "Math Module" if item.get("appeal_kind") == "math" else "Elective"
        rows.append(
            [
                item.get("appeal_id", ""),
                item.get("pair_index", 1),
                ap_type,
                item.get("class", ""),
                item.get("num", ""),
                item.get("student_id", ""),
                item.get("name", ""),
                item.get("chi_name", ""),
                ", ".join(item.get("round1_subjects") or []),
                item.get("drop_display", ""),
                item.get("add_display", ""),
                item.get("backup_display", ""),
                item.get("override", "auto"),
                item.get("add_merit_display", ""),
                item.get("add_r1_cutoff_display", ""),
                met_str,
                item.get("status_label", ""),
                "Swap Chain" if item.get("mechanism") == "swap_chain" else ("Direct Fill" if item.get("mechanism") == "direct_fill" else "Declined"),
                ", ".join(item.get("final_subjects") or []),
                item.get("final_slots_str", ""),
                item.get("explanation", ""),
                item.get("note", ""),
            ]
        )
    return header, rows


def _stage2_changes_table_rows(result: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    header = [
        "Change_Type",
        "Class",
        "#",
        "ID",
        "Name",
        "姓名",
        "Subject_Change",
        "Round1_Timetable",
        "Final_Timetable",
        "Blocks_Moved",
        "Reason",
    ]
    rows: list[list[Any]] = []
    for ch in result.get("timetable_changes") or []:
        rows.append(
            [
                ch.get("change_label", ""),
                ch.get("class", ""),
                ch.get("num", ""),
                ch.get("student_id", ""),
                ch.get("name", ""),
                ch.get("chi_name", ""),
                ch.get("subject_change_str", ""),
                ch.get("round1_slots_str", ""),
                ch.get("final_slots_str", ""),
                ch.get("blocks_changed", 0),
                ch.get("reason", ""),
            ]
        )
    return header, rows


def _stage2_enrollment_table_rows(result: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    merit_active = bool(result.get("merit_active"))
    val_type = result.get("merit_value_type")
    header = [
        "Block",
        "Subject",
        "Round1_Enrolled",
        "Final_Enrolled",
        "Delta",
        "Cap",
        "Vacancies",
        "Utilization",
        "Final_Cutoff",
    ]
    rows: list[list[Any]] = []
    for item in result.get("class_enrollment") or []:
        d = int(item.get("delta", 0))
        d_str = f"+{d}" if d > 0 else str(d)
        cut_str = (
            _format_order_val(item.get("final_cutoff_rank"), item.get("final_cutoff_raw"), val_type)
            if merit_active
            else ""
        )
        rows.append(
            [
                item.get("block", ""),
                item.get("section_label", item.get("subject", "")),
                item.get("round1_enrolled", 0),
                item.get("final_enrolled", 0),
                d_str,
                item.get("cap", 0),
                item.get("vacancies", 0),
                f"{item.get('utilization_pct', 0.0)}%",
                cut_str,
            ]
        )
    return header, rows


def _stage2_students_table_rows(result: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    block_names = result["block_names"]
    k = result["n_blocks"]
    merit_active = bool(result.get("merit_active"))
    val_type = result.get("merit_value_type")
    has_prefs = bool(result.get("has_preference_ranks"))
    subjects = result.get("subjects") or []
    s2_students = result.get("students") or []
    has_math_module = any(
        str(
            st.get("math_module_choice")
            or st.get("assigned_math_module")
            or st.get("round1_math_module")
            or st.get("math_module")
            or ""
        ).strip()
        for st in s2_students
    )
    ms = result.get("math_summary") or {}
    math_val_type = ms.get("math_value_type") or val_type
    has_math_order_col = has_math_module and any(st.get("math_order_rank") is not None for st in s2_students)

    header: list[str] = ["Class", "#", "ID", "Name", "姓名"]
    for bn in block_names:
        header.extend([f"{bn}_Subject", f"{bn}_Rank"])
        if merit_active:
            header.append(f"{bn}_Order")
    header.append("External_Elective")
    if has_math_module:
        header.extend(["Math_Choice", "Math_Module", "Math_Status"])
        if has_math_order_col:
            header.append("Math_Order")
    header.extend(["Change_Status", "Assigned_Ranks", f"Top{k}_Hits", "Rank_Sum"])
    if has_prefs:
        header.extend(subjects)

    rows: list[list[Any]] = []
    for st in s2_students:
        r: list[Any] = [st["class"], st["num"], st["id"], st["name"], st["chi_name"]]
        for asgn in st["assignments"]:
            r.extend([asgn["subject"], asgn["rank_ordinal"]])
            if merit_active:
                r.append(_format_order_val(asgn.get("merit_rank"), asgn.get("merit_raw"), val_type))
        r.append(st.get("external_elective", ""))
        if has_math_module:
            assigned_mm = str(
                st.get("assigned_math_module") if "assigned_math_module" in st else (st.get("math_module") or "")
            ).strip()
            choice_mm = str(st.get("math_module_choice") or "").strip()
            r.extend([choice_mm, assigned_mm, _format_math_status(st.get("math_choice_hit"))])
            if has_math_order_col:
                r.append(_format_order_val(st.get("math_order_rank"), st.get("math_raw_score"), math_val_type))
        r.extend(
            [
                st.get("change_status", "Unchanged"),
                st.get("assigned_ranks_str", ""),
                st.get("topk_hits", 0),
                st.get("rank_sum", 0),
            ]
        )
        if has_prefs:
            r.extend(st.get("all_ranks") or [""] * len(subjects))
        rows.append(r)
    return header, rows


def _stage2_rosters_table_rows(result: dict[str, Any]) -> tuple[list[str], list[list[Any]]]:
    merit_active = bool(result.get("merit_active"))
    val_type = result.get("merit_value_type")
    header = [
        "Block",
        "Subject",
        "Class_Size",
        "Cap",
        "Class",
        "#",
        "ID",
        "Name",
        "姓名",
        "Preference_Rank",
        "Allocation_Order",
        "Change_Status",
    ]
    rows: list[list[Any]] = []
    for r in result.get("rosters") or []:
        order_str = _format_order_val(r.get("merit_rank"), r.get("merit_raw"), val_type) if merit_active else ""
        rows.append(
            [
                r["block"],
                r["subject"],
                r["class_size"],
                r["cap"],
                r["class"],
                r["num"],
                r["id"],
                r["name"],
                r["chi_name"],
                r["preference_rank_ordinal"],
                order_str,
                r.get("change_status", "Unchanged"),
            ]
        )
    ms = result.get("math_summary") or {}
    m_has_ord = bool(ms.get("has_math_order"))
    m_val_type = ms.get("math_value_type") or val_type
    math_rosters = result.get("math_rosters") or {}
    for mod in ("M1", "M2"):
        for r in math_rosters.get(mod) or []:
            ord_str = (
                _format_order_val(r.get("math_order_rank"), r.get("math_raw_score"), m_val_type)
                if m_has_ord
                else ""
            )
            rows.append(
                [
                    "Ext Math",
                    mod,
                    r["class_size"],
                    r["cap"],
                    r["class"],
                    r["num"],
                    r["id"],
                    r["name"],
                    r["chi_name"],
                    r.get("math_choice_hit") or r.get("preference_rank_ordinal") or "",
                    ord_str,
                    r.get("change_status", "Unchanged"),
                ]
            )
    return header, rows


def _build_stage2_summary_rows(result: dict[str, Any]) -> tuple[list[list[Any]], set[int], set[int]]:
    sm = result["summary"]
    k = result["n_blocks"]
    swap_label = (
        "Allow Silent Block Swaps (100% subject protection, minimal shifts)"
        if result["block_swap_mode"] == "allow_block_swaps"
        else "Strict Block Lock (0 silent shifts for non-appealing students)"
    )
    prio_label = (
        "Max Granted Appeals (merit & preference tie-break)"
        if result["appeal_priority_mode"] == "max_appeals"
        else "Subject Merit Priority (zero justified envy among appellants)"
    )

    topk_delta = sm["topk_seats_delta"]
    topk_d_str = f"+{topk_delta}" if topk_delta > 0 else str(topk_delta)
    rsum_delta = sm["rank_sum_delta"]
    rsum_d_str = f"+{rsum_delta}" if rsum_delta > 0 else str(rsum_delta)

    rows: list[list[Any]] = [
        [f"Stage 2 Post-Result Subject Appeals Summary: {result.get('scenario_label', '')}", "", "", "", "", "", "", "", ""],
        [],
        ["Metric", "Value", "Details"],
        ["Non-Appealing Protection", swap_label, f"Solved in {result.get('solve_seconds', 0)}s"],
        ["Contested-Seat Priority", prio_label, "Allocation order active" if result.get("merit_active") else "Preference improvement fallback"],
        [
            "Granted Appeals",
            f"{sm['granted_appeals']} / {sm['total_appeals']} ({sm['granted_pct']}%)",
            f"Primary: {sm['granted_primary']} (Forced: {sm['granted_forced']}), Backup: {sm['granted_backup']}, Declined: {sm['declined_appeals']}",
        ],
        [
            "Direct Fills vs Swap Chains",
            f"{sm['direct_fills']} direct / {sm['swap_chains']} swap-chain",
            f"{len(result.get('swap_chains') or [])} coordinated swap chain(s) detected",
        ],
        [
            "Non-Appealing Subjects Kept",
            f"{sm['non_appealing_subjects_kept']} / {sm['non_appealing_students']} ({sm['non_appealing_kept_pct']}%)",
            "Zero unplanned subject loss for non-appealing students",
        ],
        [
            "Silent Block Shifts",
            f"{sm['silent_block_shifts_students']} students ({sm['silent_block_shifts_slots']} slots)",
            f"Appellant kept-subject block reshuffles: {sm['appellant_block_reshuffles']}",
        ],
        [
            f"Top-{k} Seats (Round 1 -> Final)",
            f"{sm['round1_topk_seats']}/{sm['round1_total_seats']} ({sm['round1_topk_pct']}%) -> {sm['final_topk_seats']}/{sm['final_total_seats']} ({sm['final_topk_pct']}%)",
            f"Delta: {topk_d_str} top-{k} seats; Full Top-{k} students: {sm['round1_full_topk_students']} -> {sm['final_full_topk_students']}",
        ],
        [
            "Total Rank Sum (Round 1 -> Final)",
            f"{sm['round1_rank_sum']} -> {sm['final_rank_sum']}",
            f"Delta: {rsum_d_str}",
        ],
        [
            "Justified Envy Among Appellants",
            sm["appellant_envy_count"],
            "Audited across all block-feasible appellant swap-outs",
        ],
        [],
    ]

    s2_formula_rules = result.get("formula_rules") or []
    if s2_formula_rules:
        tb_label = _format_tie_breaker_label(result.get("tie_breaker"))
        custom_cnt = sum(1 for r in s2_formula_rules if r.get("is_custom"))
        is_cust = bool(result.get("formula_customized")) or custom_cnt > 0
        detail_bits = [f"Tie-break: {tb_label}"]
        if custom_cnt > 0:
            detail_bits.append(f"{custom_cnt} custom subject formula(s)")
        rows.insert(
            5,
            [
                "Marksheet Formulas",
                "Custom" if is_cust else "Default",
                "; ".join(detail_bits),
            ],
        )

    header_rows = {1, 3}
    bold_rows: set[int] = set()
    bold_rows.add(len(rows) + 1)
    rows.append(["Final Class Enrollment (Round 1 -> Final)"])
    enr_header, enr_rows = _stage2_enrollment_table_rows(result)
    header_rows.add(len(rows) + 1)
    rows.append(enr_header)
    rows.extend(enr_rows)

    s2_ms = result.get("math_summary")
    if isinstance(s2_ms, dict):
        m_val_type = s2_ms.get("math_value_type") or result.get("merit_value_type")
        m_has_ord = bool(s2_ms.get("has_math_order"))
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append([
            f"Extended Mathematics (M1 / M2) Final Enrollment ({s2_ms.get('priority_source', 'Preferences only')})"
        ])
        header_rows.add(len(rows) + 1)
        rows.append([
            "Module", "Round1_Enrolled", "Final_Enrolled", "Delta", "Cap",
            "Vacancies", "Utilization", "R1_Cutoff", "Final_Cutoff",
        ])
        for mod, mk in (("M1", "m1"), ("M2", "m2")):
            cap_v = int(s2_ms.get(f"{mk}_cap", 36))
            r1_e = int(s2_ms.get(f"r1_{mk}_enrolled", 0))
            fin_e = int(s2_ms.get(f"{mk}_enrolled", 0))
            d_v = fin_e - r1_e
            d_s = f"+{d_v}" if d_v > 0 else str(d_v)
            util_s = "Closed" if cap_v == 0 else f"{round(100.0 * fin_e / cap_v, 1)}%"
            r1_cs = _format_order_val(s2_ms.get(f"r1_{mk}_cutoff_rank"), s2_ms.get(f"r1_{mk}_cutoff_raw"), m_val_type) if m_has_ord else ""
            fn_cs = _format_order_val(s2_ms.get(f"{mk}_cutoff_rank"), s2_ms.get(f"{mk}_cutoff_raw"), m_val_type) if m_has_ord else ""
            rows.append([mod, r1_e, fin_e, d_s, cap_v, max(0, cap_v - fin_e), util_s, r1_cs, fn_cs])
        rows.append([
            "Math Appeals",
            f"Total: {s2_ms.get('appeals_total', 0)}",
            f"Granted: {s2_ms.get('appeals_granted', 0)}",
            f"Primary: {s2_ms.get('appeals_granted_primary', 0)}",
            f"Backup: {s2_ms.get('appeals_granted_backup', 0)}",
            f"Declined: {s2_ms.get('appeals_declined', 0)}",
            f"Swaps: {s2_ms.get('swap_chains', 0)}",
            f"Envy: {s2_ms.get('math_appellant_envy_count', 0)}",
            "",
        ])

    if result.get("swap_chains"):
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append(["Detected Swap Chains"])
        header_rows.add(len(rows) + 1)
        rows.append(["Chain_ID", "Type", "Length", "Description"])
        for ch in result["swap_chains"]:
            rows.append([ch["chain_id"], ch["kind"], ch["length"], ch["description"]])

    excl_students = result.get("excluded_students") or []
    if excl_students:
        rows.append([])
        bold_rows.add(len(rows) + 1)
        rows.append([f"Excluded_Students (Informational — 0 Seats Occupied, {len(excl_students)} student(s))"])
        ex_h, ex_rows = _excluded_students_table_rows(excl_students)
        header_rows.add(len(rows) + 1)
        rows.append(ex_h)
        rows.extend(ex_rows)

    if s2_formula_rules:
        _append_formula_rules_section(
            rows,
            header_rows,
            bold_rows,
            s2_formula_rules,
            result.get("tie_breaker"),
            bool(result.get("formula_customized")),
        )

    return rows, header_rows, bold_rows


def build_stage2_xlsx_bytes(result: dict[str, Any]) -> bytes:
    """Build Stage 2 multi-sheet .xlsx workbook:
    Appeal_Summary, Appeal_Audit, Timetable_Changes, All_Students_Final, per-class sheets, Block_Rosters_Final,
    and optional Excluded_Students.
    """
    used_names: set[str] = set()
    sheets: list[tuple[str, str]] = []

    sum_rows, sum_headers, sum_bold = _build_stage2_summary_rows(result)
    sheets.append((sanitize_sheet_name("Appeal_Summary", used_names), build_worksheet_xml(sum_rows, sum_headers, sum_bold)))

    aud_h, aud_rows = _stage2_audit_table_rows(result)
    sheets.append((sanitize_sheet_name("Appeal_Audit", used_names), build_worksheet_xml([aud_h] + aud_rows, {1})))

    chg_h, chg_rows = _stage2_changes_table_rows(result)
    sheets.append((sanitize_sheet_name("Timetable_Changes", used_names), build_worksheet_xml([chg_h] + chg_rows, {1})))

    stu_h, stu_rows = _stage2_students_table_rows(result)
    sheets.append((sanitize_sheet_name("All_Students_Final", used_names), build_worksheet_xml([stu_h] + stu_rows, {1})))

    class_order: list[str] = []
    for st in result.get("students") or []:
        if st["class"] not in class_order:
            class_order.append(st["class"])
    for cls_name in class_order:
        cls_rows = [stu_h] + [r for r in stu_rows if r[0] == cls_name]
        sheets.append((sanitize_sheet_name(cls_name, used_names), build_worksheet_xml(cls_rows, {1})))

    ros_h, ros_rows = _stage2_rosters_table_rows(result)
    sheets.append((sanitize_sheet_name("Block_Rosters_Final", used_names), build_worksheet_xml([ros_h] + ros_rows, {1})))

    excl_students = result.get("excluded_students") or []
    if excl_students:
        ex_h, ex_rows = _excluded_students_table_rows(excl_students)
        sheets.append((sanitize_sheet_name("Excluded_Students", used_names), build_worksheet_xml([ex_h] + ex_rows, {1})))

    return _package_xlsx_sheets(sheets)


def build_stage2_audit_csv_bytes(result: dict[str, Any]) -> bytes:
    h, rows = _stage2_audit_table_rows(result)
    return _rows_to_csv_bytes(h, rows)


def build_stage2_changes_csv_bytes(result: dict[str, Any]) -> bytes:
    h, rows = _stage2_changes_table_rows(result)
    return _rows_to_csv_bytes(h, rows)


def build_stage2_enrollment_csv_bytes(result: dict[str, Any]) -> bytes:
    h, rows = _stage2_enrollment_table_rows(result)
    return _rows_to_csv_bytes(h, rows)


def build_stage2_students_csv_bytes(result: dict[str, Any]) -> bytes:
    h, rows = _stage2_students_table_rows(result)
    return _rows_to_csv_bytes(h, rows)


def build_stage2_rosters_csv_bytes(result: dict[str, Any]) -> bytes:
    h, rows = _stage2_rosters_table_rows(result)
    return _rows_to_csv_bytes(h, rows)


def build_stage2_csv_zip_bytes(result: dict[str, Any]) -> bytes:
    """Bundle Stage 2 CSVs (audit, timetable_changes, enrollment, final students, final rosters) into one ZIP."""
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("appeal_audit.csv", build_stage2_audit_csv_bytes(result))
        zf.writestr("timetable_changes.csv", build_stage2_changes_csv_bytes(result))
        zf.writestr("class_enrollment.csv", build_stage2_enrollment_csv_bytes(result))
        zf.writestr("all_students_final.csv", build_stage2_students_csv_bytes(result))
        zf.writestr("block_rosters_final.csv", build_stage2_rosters_csv_bytes(result))
        excl_students = result.get("excluded_students") or []
        if excl_students:
            ex_h, ex_rows = _excluded_students_table_rows(excl_students)
            zf.writestr("excluded_students.csv", _rows_to_csv_bytes(ex_h, ex_rows))
    return out.getvalue()
