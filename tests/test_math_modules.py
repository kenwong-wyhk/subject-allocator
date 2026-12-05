"""Comprehensive tests for Mathematics Extended Part (M1 / M2) allocation, Stage 2 appeals, exports, and portal sync."""

from __future__ import annotations

import base64
import csv
import io
import json
import re
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from allocator.appeals import AppealConflictError, solve_appeals
from allocator.exporter import (
    build_rosters_csv_bytes,
    build_stage2_audit_csv_bytes,
    build_stage2_csv_zip_bytes,
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    verify_xlsx_bytes,
)
from allocator.firebase_sync import (
    ALLOWED_APPEAL_KEYS,
    ALLOWED_PUBLIC_CONFIG_KEYS,
    ALLOWED_RESULT_KEYS,
    FORBIDDEN_SENSITIVE_KEYS,
    LocalPortalStore,
    PrivacyViolationError,
    assert_outbound_safe,
    publish_final_results,
    publish_round1_results,
    pull_stage1_submissions,
    pull_stage2_appeals,
    push_portal_config,
    push_roster,
    sanitize_result_doc,
)
from allocator.parsers import (
    DEFAULT_MATH_MODULE_CAP,
    baseline_from_stage1_scenario,
    normalize_math_appeal,
    normalize_math_module_choice,
    parse_allocation_order,
    parse_appeals,
    parse_math_module_prefs,
    parse_round1_result,
    parse_student_choices,
    read_spreadsheet_sheets,
)
from allocator.sample_data import load_sample_cohort, load_sample_stage2_appeals
from allocator.solver import solve_math_modules, solve_scenarios
from app import create_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _mini_subjects_cfg(subjects: list[str], cap: int = 120) -> list[dict[str, Any]]:
    return [
        {
            "subject": s,
            "min_classes": 1,
            "max_classes": 1,
            "max_class_size": cap,
            "block_rule": "spread",
            "allowed_blocks": [0, 1, 2],
        }
        for s in subjects
    ]


class TestMathModuleParsingAndMarksheet(unittest.TestCase):
    def test_flexible_choice_normalization_and_prefs(self) -> None:
        cases = [
            ("", "", []),
            ("None", "", []),
            ("Core", "", []),
            ("Core Mathematics", "", []),
            ("Compulsory only", "", []),
            ("No", "", []),
            ("Neither", "", []),
            ("Do not join", "", []),
            ("No M1/M2", "", []),
            ("Not taking M1 or M2", "", []),
            ("M1", "M1", ["M1"]),
            ("M1 only", "M1", ["M1"]),
            ("Module 1", "M1", ["M1"]),
            ("M1 (Calculus & Statistics)", "M1", ["M1"]),
            ("M2", "M2", ["M2"]),
            ("M2 only", "M2", ["M2"]),
            ("Module 2", "M2", ["M2"]),
            ("M1>M2", "M1>M2", ["M1", "M2"]),
            ("M1 > M2", "M1>M2", ["M1", "M2"]),
            ("M1, M2", "M1>M2", ["M1", "M2"]),
            ("M1 / M2", "M1>M2", ["M1", "M2"]),
            ("1st M1, 2nd M2", "M1>M2", ["M1", "M2"]),
            ("1st: M1, backup: M2", "M1>M2", ["M1", "M2"]),
            ("M1 (backup M2)", "M1>M2", ["M1", "M2"]),
            ("2nd: M2, 1st: M1", "M1>M2", ["M1", "M2"]),
            ("Prefer M1", "M1>M2", ["M1", "M2"]),
            ("M2>M1", "M2>M1", ["M2", "M1"]),
            ("M2 > M1", "M2>M1", ["M2", "M1"]),
            ("1st M2, backup M1", "M2>M1", ["M2", "M1"]),
            ("M2 (backup M1)", "M2>M1", ["M2", "M1"]),
            ("2nd: M1, 1st: M2", "M2>M1", ["M2", "M1"]),
            ("Prefer M2", "M2>M1", ["M2", "M1"]),
        ]
        for raw, exp_canon, exp_prefs in cases:
            with self.subTest(raw=raw):
                self.assertEqual(normalize_math_module_choice(raw), exp_canon)
                self.assertEqual(parse_math_module_prefs(raw), exp_prefs)

    def test_single_and_two_column_csv_parsing_and_math_demand(self) -> None:
        buf = io.StringIO()
        w = csv.writer(buf)
        w.writerow(["Class", "#", "ID", "Name", "Phy", "Chem", "Bio", "Econ", "Math 1st", "Math Backup"])
        w.writerow(["3A", 1, 1001, "A", 1, 2, 3, 4, "M1", ""])
        w.writerow(["3A", 2, 1002, "B", 1, 2, 3, 4, "M2", "None"])
        w.writerow(["3A", 3, 1003, "C", 1, 2, 3, 4, "M1", "M2"])
        w.writerow(["3A", 4, 1004, "D", 1, 2, 3, 4, "M2", "M1"])
        w.writerow(["3A", 5, 1005, "E", 1, 2, 3, 4, "Core", ""])
        parsed = parse_student_choices(buf.getvalue().encode("utf-8"), "two_col.csv")
        by_id = {s["id_str"]: s["math_module_choice"] for s in parsed["students"]}
        self.assertEqual(by_id, {"1001": "M1", "1002": "M2", "1003": "M1>M2", "1004": "M2>M1", "1005": ""})
        md = parsed["math_demand"]
        self.assertEqual(md["m1_1st"], 2)
        self.assertEqual(md["m2_1st"], 2)
        self.assertEqual(md["m1_backup"], 1)
        self.assertEqual(md["m2_backup"], 1)
        self.assertEqual(md["none"], 1)
        self.assertEqual(md["total_applicants"], 4)
        self.assertEqual(md["default_m1_cap"], DEFAULT_MATH_MODULE_CAP)
        self.assertEqual(md["default_m2_cap"], DEFAULT_MATH_MODULE_CAP)

    def test_master_marksheet_math_formula_default_tiebreak_and_custom_override(self) -> None:
        students = [
            {"class": "3A", "num": 1, "id": 101, "id_str": "101", "name": "TieLowAvg", "chi_name": "", "ranks": [1, 2, 3, 4]},
            {"class": "3A", "num": 2, "id": 102, "id_str": "102", "name": "TieHighAvg", "chi_name": "", "ranks": [1, 2, 3, 4]},
            {"class": "3A", "num": 3, "id": 103, "id_str": "103", "name": "HighPhy", "chi_name": "", "ranks": [1, 2, 3, 4]},
        ]
        subjects = ["Phy", "Chem", "Bio", "Econ"]
        mm_csv = (
            "Class,#,ID,Name,ENG [200],MATH [200],PHY [100],CHEM [100],BIO [100],Average\n"
            "3A,1,101,TieLowAvg,140,180,50,60,60,72.0\n"
            "3A,2,102,TieHighAvg,150,180,55,65,65,81.5\n"
            "3A,3,103,HighPhy,140,170,99,70,70,79.0\n"
        ).encode("utf-8")

        ord_def = parse_allocation_order(mm_csv, "mm.csv", students, subjects)
        self.assertTrue(ord_def["has_math_order"])
        self.assertEqual(ord_def["default_formulas"]["Math"], "MATH")
        self.assertEqual(ord_def["active_formulas"]["Math"], "MATH")
        # 102 beats 101 via Average Score tie-break (81.5 > 72.0), both beat 103 (180 > 170)
        self.assertEqual(ord_def["order_ranks"]["102"]["Math"], 1)
        self.assertEqual(ord_def["order_ranks"]["101"]["Math"], 2)
        self.assertEqual(ord_def["order_ranks"]["103"]["Math"], 3)

        # Custom override for Math formula
        ord_cust = parse_allocation_order(
            mm_csv, "mm.csv", students, subjects, formula_overrides={"Math": "MATH + PHY"}
        )
        self.assertTrue(ord_cust["is_customized"])
        self.assertEqual(ord_cust["active_formulas"]["Math"], "MATH + PHY")
        # 103 has 170+99=269 > 102 (235) > 101 (230)
        self.assertEqual(ord_cust["order_ranks"]["103"]["Math"], 1)
        self.assertEqual(ord_cust["order_ranks"]["102"]["Math"], 2)
        self.assertEqual(ord_cust["order_ranks"]["101"]["Math"], 3)


class TestStage1MathAllocation(unittest.TestCase):
    def test_oversubscribed_m2_spills_backup_into_m1_strictly_by_math_rank_in_both_modes(self) -> None:
        """42 M2-first students (36 top, 3 M2>M1 ranks 37..39, 3 M2-only ranks 40..42) + 36 M1-only ranks 43..78.

        Top 36 get M2; ranks 37..39 (M2>M1) MUST spill into M1 ahead of ranks 76..78 (M1-only),
        with 0 justified Math envy in BOTH cohort_satisfaction and strict_merit X1-X3 modes,
        while ranks 40..42 (M2-only) receive Core Math ('', unsuccessful).
        """
        subjects = ["Phy", "Chem", "Bio", "Econ"]
        students: list[dict[str, Any]] = []
        order_ranks: dict[str, dict[str, int]] = {}
        order_raw: dict[str, dict[str, float]] = {}

        for rank_i in range(1, 79):
            sid = str(3000 + rank_i)
            if rank_i <= 36:
                mc = "M2"
            elif rank_i <= 39:
                mc = "M2>M1"
            elif rank_i <= 42:
                mc = "M2"
            else:
                mc = "M1"
            ext3 = ["Music"] if rank_i in (1, 50) else []
            students.append({
                "class": f"3{['A', 'B', 'C'][rank_i % 3]}",
                "num": rank_i,
                "id": 3000 + rank_i,
                "id_str": sid,
                "name": f"Pupil {rank_i}",
                "chi_name": "",
                "ranks": [1, 2, 3, 4],
                "external_3rd": ext3,
                "external_4th": [],
                "math_module": mc,
                "math_module_choice": mc,
            })
            order_ranks[sid] = {s: rank_i for s in subjects}
            order_ranks[sid]["Math"] = rank_i
            order_raw[sid] = {s: float(200 - rank_i) for s in subjects}
            order_raw[sid]["Math"] = float(200 - rank_i)

        order_data = {
            "active": True,
            "detected_format": "master_marksheet",
            "value_type": "mark",
            "filename": "mm.csv",
            "has_math_order": True,
            "math_order_keys": ["Math"],
            "order_ranks": order_ranks,
            "order_raw": order_raw,
        }

        for mode in ("cohort_satisfaction", "strict_merit"):
            with self.subTest(mode=mode):
                cfg = {
                    "block_names": ["X1", "X2", "X3"],
                    "allocation_mode": mode,
                    "scoring_target": "linear",
                    "subjects_config": _mini_subjects_cfg(subjects, cap=80),
                }
                res = solve_scenarios(students, subjects, cfg, order_data=order_data)
                sc = res["scenarios"][0]
                ms = sc["math_summary"]
                self.assertEqual(ms["m1_cap"], 36)
                self.assertEqual(ms["m2_cap"], 36)
                self.assertEqual(ms["m1_enrolled"], 36)
                self.assertEqual(ms["m2_enrolled"], 36)
                self.assertEqual(ms["first_choice_hits"], 69)  # 36 M2 + 33 M1 (ranks 43..75)
                self.assertEqual(ms["backup_hits"], 3)         # ranks 37..39 (M2>M1 -> M1)
                self.assertEqual(ms["unsuccessful_count"], 6)  # ranks 40..42 (M2-only) + ranks 76..78 (M1-only)
                self.assertEqual(ms["math_envy_count"], 0)
                self.assertEqual(ms["priority_source"], "Math result")
                self.assertEqual(ms["m2_cutoff_rank"], 36)
                self.assertEqual(ms["m1_cutoff_rank"], 75)

                by_id = {s["id_str"]: s for s in sc["students"]}
                # Ranks 37..39 spilled into M1 as 2nd choice
                for r in (37, 38, 39):
                    st = by_id[str(3000 + r)]
                    self.assertEqual(st["assigned_math_module"], "M1")
                    self.assertEqual(st["math_choice_hit"], "2nd")
                # Ranks 40..42 M2-only -> Core Math unsuccessful
                for r in (40, 41, 42):
                    st = by_id[str(3000 + r)]
                    self.assertEqual(st["assigned_math_module"], "")
                    self.assertEqual(st["math_choice_hit"], "unsuccessful")
                # Ranks 76..78 M1-only displaced by higher-Math M2>M1 spill
                for r in (76, 77, 78):
                    st = by_id[str(3000 + r)]
                    self.assertEqual(st["assigned_math_module"], "")
                    self.assertEqual(st["math_choice_hit"], "unsuccessful")
                # External-3rd k_i = 2 and normal k_i = 3 completely untouched!
                self.assertEqual(by_id["3001"]["required_electives"], 2)
                self.assertEqual(by_id["3050"]["required_electives"], 2)
                self.assertEqual(by_id["3002"]["required_electives"], 3)

    def test_f4_repeaters_rank_ahead_and_excluded_f3_take_zero_math_seats(self) -> None:
        subjects = ["Phy", "Chem", "Bio", "Econ"]
        students = [
            {"class": "3A", "num": 1, "id": 1, "id_str": "1", "name": "ExclTopMath", "chi_name": "", "ranks": [1, 2, 3, 4], "external_3rd": [], "external_4th": [], "math_module": "M2"},
            {"class": "3A", "num": 2, "id": 2, "id_str": "2", "name": "F3Top", "chi_name": "", "ranks": [1, 2, 3, 4], "external_3rd": [], "external_4th": [], "math_module": "M2"},
            {"class": "3A", "num": 3, "id": 3, "id_str": "3", "name": "F3Second", "chi_name": "", "ranks": [1, 2, 3, 4], "external_3rd": [], "external_4th": [], "math_module": "M2"},
        ]
        order_data = {
            "active": True,
            "detected_format": "matrix_mark",
            "value_type": "mark",
            "has_math_order": True,
            "math_order_keys": ["Math"],
            "order_ranks": {
                "1": {**{s: 1 for s in subjects}, "Math": 1},
                "2": {**{s: 2 for s in subjects}, "Math": 2},
                "3": {**{s: 3 for s in subjects}, "Math": 3},
            },
            "order_raw": {
                "1": {**{s: 99 for s in subjects}, "Math": 99},
                "2": {**{s: 95 for s in subjects}, "Math": 95},
                "3": {**{s: 90 for s in subjects}, "Math": 90},
            },
        }
        f4_rep = {
            "id_str": "9001", "class": "4H", "num": 1, "name": "F4Rep",
            "ranks": [1, 2, 3, 4], "math_module": "M2", "priority_rank": 1,
        }
        res = solve_scenarios(
            students,
            subjects,
            {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "linear",
                "m1_cap": 2,
                "m2_cap": 2,
                "subjects_config": _mini_subjects_cfg(subjects, cap=10),
                "excluded_ids": ["1"],
                "f4_repeaters": [f4_rep],
            },
            order_data=order_data,
        )
        sc = res["scenarios"][0]
        by_id = {s["id_str"]: s for s in sc["students"]}
        self.assertNotIn("1", by_id)  # Excluded F3 takes 0 M2 seats
        self.assertEqual(by_id["9001"]["assigned_math_module"], "M2")
        self.assertEqual(by_id["9001"]["math_order_rank"], 1)
        self.assertEqual(by_id["2"]["assigned_math_module"], "M2")
        self.assertEqual(by_id["2"]["math_order_rank"], 2)
        self.assertEqual(by_id["3"]["assigned_math_module"], "")
        self.assertEqual(by_id["3"]["math_choice_hit"], "unsuccessful")
        self.assertEqual(sc["math_summary"]["m2_enrolled"], 2)
        self.assertEqual(sc["math_summary"]["math_envy_count"], 0)

    def test_preferences_only_mode_maximizes_first_then_backup_hits_and_closed_cap(self) -> None:
        students = [
            {"class": "3A", "num": 1, "id": 1, "id_str": "1", "name": "S1", "chi_name": "", "math_module": "M2>M1"},
            {"class": "3A", "num": 2, "id": 2, "id_str": "2", "name": "S2", "chi_name": "", "math_module": "M2"},
        ]
        alloc = solve_math_modules(students, m1_cap=1, m2_cap=1, order_data=None)
        self.assertEqual(alloc["math_summary"]["priority_source"], "Preferences only")
        self.assertEqual(alloc["math_summary"]["first_choice_hits"], 1)
        self.assertEqual(alloc["math_summary"]["backup_hits"], 1)
        # S2 gets M2 (1st) so S1 can spill to M1 (2nd) -> (1, 1) global optimum
        self.assertEqual(alloc["per_student"][0]["assigned_math_module"], "M1")
        self.assertEqual(alloc["per_student"][1]["assigned_math_module"], "M2")

        # Closed M2 (cap=0): S1 spills to M1 (2nd), S2 is unsuccessful
        closed = solve_math_modules(students, m1_cap=1, m2_cap=0, order_data=None)
        self.assertEqual(closed["math_summary"]["m2_enrolled"], 0)
        self.assertEqual(closed["per_student"][0]["assigned_math_module"], "M1")
        self.assertEqual(closed["per_student"][0]["math_choice_hit"], "2nd")
        self.assertEqual(closed["per_student"][1]["assigned_math_module"], "")
        self.assertEqual(closed["per_student"][1]["math_choice_hit"], "unsuccessful")

    def test_separate_m1_m2_order_columns_zero_envy_da(self) -> None:
        students = [
            {"class": "3A", "num": 1, "id": 1, "id_str": "1", "name": "S1", "chi_name": "", "ranks": [1, 2, 3], "math_module": "M1>M2"},
            {"class": "3A", "num": 2, "id": 2, "id_str": "2", "name": "S2", "chi_name": "", "ranks": [1, 2, 3], "math_module": "M1>M2"},
            {"class": "3A", "num": 3, "id": 3, "id_str": "3", "name": "S3", "chi_name": "", "ranks": [1, 2, 3], "math_module": "M2>M1"},
        ]
        mat_csv = (
            "ID,Phy,Chem,Bio,M1 Rank,M2 Rank\n"
            "1,1,2,3,2,1\n"
            "2,2,1,3,1,3\n"
            "3,3,2,1,3,2\n"
        ).encode("utf-8")
        order = parse_allocation_order(mat_csv, "mat.csv", students, ["Phy", "Chem", "Bio"], format_hint="matrix", value_type="rank")
        self.assertTrue(order["has_math_order"])
        alloc = solve_math_modules(students, m1_cap=1, m2_cap=1, order_data=order)
        # S2 wins M1 (M1 rank 1), S1 rejected from M1 proposes to M2 and beats S3 (M2 rank 1 < 2)!
        self.assertEqual(alloc["per_student"][1]["assigned_math_module"], "M1")
        self.assertEqual(alloc["per_student"][0]["assigned_math_module"], "M2")
        self.assertEqual(alloc["per_student"][2]["assigned_math_module"], "")
        self.assertEqual(alloc["math_summary"]["math_envy_count"], 0)


class TestExportReloadAndStage2MathAppeals(unittest.TestCase):
    def test_stage1_xlsx_export_reload_preserves_caps_choice_and_assigned(self) -> None:
        subjects = ["Phy", "Chem", "Bio", "Econ"]
        students = [
            {"class": "3A", "num": i, "id": 500 + i, "id_str": str(500 + i), "name": f"Stu{i}", "chi_name": "", "ranks": [1, 2, 3, 4], "external_3rd": [], "external_4th": [], "math_module": mc}
            for i, mc in enumerate(["M2", "M2>M1", "M2", "M1", "M1>M2", ""], start=1)
        ]
        order_data = {
            "active": True,
            "detected_format": "matrix_mark",
            "value_type": "mark",
            "has_math_order": True,
            "math_order_keys": ["Math"],
            "order_ranks": {str(500 + i): {**{s: i for s in subjects}, "Math": i} for i in range(1, 7)},
            "order_raw": {str(500 + i): {**{s: 100 - i for s in subjects}, "Math": 100 - i} for i in range(1, 7)},
        }
        res = solve_scenarios(
            students,
            subjects,
            {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "linear",
                "m1_cap": 2,
                "m2_cap": 1,
                "subjects_config": _mini_subjects_cfg(subjects, cap=10),
            },
            order_data=order_data,
        )
        sc = res["scenarios"][0]
        xlsx = build_xlsx_bytes(sc, subjects, all_scenarios=res["scenarios"])
        sheet_names = [n for n, _ in verify_xlsx_bytes(xlsx)]
        self.assertIn("M1-M2 Rosters", sheet_names)
        rosters_csv = build_rosters_csv_bytes(sc).decode("utf-8-sig")
        self.assertIn("Ext Math,M1,", rosters_csv)
        self.assertIn("Ext Math,M2,", rosters_csv)
        stu_csv = build_students_csv_bytes(sc, subjects).decode("utf-8-sig")
        self.assertIn("Math_Choice,Math_Module,Math_Status,Math_Order", stu_csv)

        reloaded = parse_round1_result(xlsx, "round1_math.xlsx")
        self.assertEqual(reloaded["m1_cap"], 2)
        self.assertEqual(reloaded["m2_cap"], 1)
        by_id = {s["id_str"]: s for s in reloaded["students"]}
        self.assertEqual(by_id["501"]["math_module_choice"], "M2")
        self.assertEqual(by_id["501"]["assigned_math_module"], "M2")
        self.assertEqual(by_id["502"]["math_module_choice"], "M2>M1")
        self.assertEqual(by_id["502"]["assigned_math_module"], "M1")
        self.assertEqual(by_id["502"]["math_choice_hit"], "2nd")
        self.assertEqual(by_id["503"]["math_module_choice"], "M2")
        self.assertEqual(by_id["503"]["assigned_math_module"], "")
        self.assertEqual(by_id["503"]["math_choice_hit"], "unsuccessful")
        self.assertEqual(by_id["501"]["math_order_rank"], 1)

        # Also test cap = 0 round-trip
        res0 = solve_scenarios(
            students,
            subjects,
            {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "linear",
                "m1_cap": 3,
                "m2_cap": 0,
                "subjects_config": _mini_subjects_cfg(subjects, cap=10),
            },
            order_data=order_data,
        )
        rel0 = parse_round1_result(build_xlsx_bytes(res0["scenarios"][0], subjects), "r1_closed.xlsx")
        self.assertEqual(rel0["m1_cap"], 3)
        self.assertEqual(rel0["m2_cap"], 0)

    def _build_full_36_baseline(self) -> dict[str, Any]:
        """Build a baseline with M1 = 36/36, M2 = 36/36, and 6 Core Math students (78 total)."""
        subjects = ["Phy", "Chem", "Bio", "Econ"]
        students: list[dict[str, Any]] = []
        order_ranks: dict[str, dict[str, int]] = {}
        order_raw: dict[str, dict[str, float]] = {}
        for i in range(1, 79):
            sid = str(6000 + i)
            if i <= 36:
                mod = "M1"
            elif i <= 72:
                mod = "M2"
            else:
                mod = ""
            students.append({
                "class": "3A",
                "num": i,
                "id": 6000 + i,
                "id_str": sid,
                "name": f"Learner {i}",
                "chi_name": "",
                "required_electives": 3,
                "external_3rd": [],
                "external_4th": [],
                "external_elective": "",
                "math_module": mod,
                "assigned_math_module": mod,
                "math_module_choice": mod,
                "math_order_rank": i,
                "math_raw_score": float(200 - i),
                "ranks": [1, 2, 3, 4],
                "round1_assignments": [
                    {"block": "X1", "subject": "Phy", "is_external": False, "rank": 1, "rank_ordinal": "1st"},
                    {"block": "X2", "subject": "Chem", "is_external": False, "rank": 2, "rank_ordinal": "2nd"},
                    {"block": "X3", "subject": "Bio", "is_external": False, "rank": 3, "rank_ordinal": "3rd"},
                ],
            })
            order_ranks[sid] = {**{s: i for s in subjects}, "Math": i}
            order_raw[sid] = {**{s: float(200 - i) for s in subjects}, "Math": float(200 - i)}
        return {
            "source": "stage1_live",
            "scenario_label": "Full 36/36 M1/M2",
            "block_names": ["X1", "X2", "X3"],
            "n_blocks": 3,
            "subjects": subjects,
            "total_students": 78,
            "m1_cap": 36,
            "m2_cap": 36,
            "has_preference_ranks": True,
            "merit_active": True,
            "merit_value_type": "mark",
            "block_classes": [
                {"block": "X1", "block_idx": 0, "subject": "Phy", "sections": 1, "per_section_cap": 80, "cap": 80, "enrolled": 78},
                {"block": "X2", "block_idx": 1, "subject": "Chem", "sections": 1, "per_section_cap": 80, "cap": 80, "enrolled": 78},
                {"block": "X3", "block_idx": 2, "subject": "Bio", "sections": 1, "per_section_cap": 80, "cap": 80, "enrolled": 78},
                {"block": "X3", "block_idx": 2, "subject": "Econ", "sections": 1, "per_section_cap": 80, "cap": 80, "enrolled": 0},
            ],
            "students": students,
            "order": {
                "active": True,
                "detected_format": "matrix_mark",
                "value_type": "mark",
                "has_math_order": True,
                "math_order_keys": ["Math"],
                "order_ranks": order_ranks,
                "order_raw": order_raw,
            },
        }

    def test_stage2_cyclic_swap_drop_for_add_combined_and_overrides(self) -> None:
        bl = self._build_full_36_baseline()
        # 6001 (M1, rank 1) switches M1 -> M2; 6050 (M2, rank 50) switches M2 -> M1 (cyclic swap at 36/36!)
        # 6072 (M2, rank 72) drops M2 -> frees 1 M2 seat
        # 6073 (Core, rank 73) adds M2 (beats 6074 rank 74 who also wants M2!)
        # 6075 (Core, rank 75) combined Bio->Econ + Add M2 (declined because 6073 won freed seat, Bio->Econ granted!)
        # 6002 (M1, rank 2) drops M1 with force_reject -> MUST keep M1!
        appeals = [
            {"appeal_id": "AP-1", "student_id": "6001", "math_appeal": "switch_m1_m2"},
            {"appeal_id": "AP-2", "student_id": "6050", "math_appeal": "switch_m2_m1"},
            {"appeal_id": "AP-3", "student_id": "6072", "math_appeal": "drop"},
            {"appeal_id": "AP-4", "student_id": "6074", "math_appeal": "add_m2"},
            {"appeal_id": "AP-5", "student_id": "6073", "math_appeal": "add_m2"},
            {"appeal_id": "AP-6", "student_id": "6075", "drop_subject": "Bio", "add_subject": "Econ", "math_appeal": "add_m2"},
            {"appeal_id": "AP-7", "student_id": "6002", "math_appeal": "drop", "override": "force_reject"},
        ]
        for pmode in ("merit_priority", "max_appeals"):
            with self.subTest(priority_mode=pmode):
                res = solve_appeals(bl, appeals, appeal_priority_mode=pmode)
                by_id = {s["id_str"]: s for s in res["students"]}
                self.assertEqual(by_id["6001"]["assigned_math_module"], "M2")
                self.assertEqual(by_id["6050"]["assigned_math_module"], "M1")
                self.assertEqual(by_id["6072"]["assigned_math_module"], "")
                self.assertEqual(by_id["6073"]["assigned_math_module"], "M2")
                self.assertEqual(by_id["6074"]["assigned_math_module"], "")
                self.assertEqual(by_id["6075"]["assigned_math_module"], "")
                self.assertIn("Econ", {a["subject"] for a in by_id["6075"]["assignments"]})
                self.assertEqual(by_id["6002"]["assigned_math_module"], "M1")
                self.assertEqual(res["math_summary"]["m1_enrolled"], 36)
                self.assertEqual(res["math_summary"]["m2_enrolled"], 36)
                self.assertEqual(res["math_summary"]["math_appellant_envy_count"], 0)
                self.assertTrue(any(ch["kind"] == "math_2way_swap" for ch in res["swap_chains"]))

                # Verify Stage 2 exports stay valid and preserve exact 5 CSV names in ZIP
                s2_xlsx = build_stage2_xlsx_bytes(res)
                self.assertTrue(verify_xlsx_bytes(s2_xlsx))
                aud_csv = build_stage2_audit_csv_bytes(res).decode("utf-8-sig")
                self.assertIn("Math Module", aud_csv)
                zbytes = build_stage2_csv_zip_bytes(res)
                with zipfile.ZipFile(io.BytesIO(zbytes), "r") as zf:
                    self.assertEqual(len(zf.namelist()), 5)

                # Verify privacy firewall on published final docs (zero classmate names or ranks/marks!)
                aud_6001 = [a for a in res["appeal_audit"] if a["student_id"] == "6001"]
                doc_6001 = sanitize_result_doc(
                    by_id["6001"],
                    is_final=True,
                    round1_student=next(s for s in bl["students"] if s["id_str"] == "6001"),
                    appeal_audit_items=aud_6001,
                )
                self.assertEqual(set(doc_6001.keys()), ALLOWED_RESULT_KEYS)
                self.assertEqual(doc_6001["round1MathModule"], "M1")
                self.assertEqual(doc_6001["finalMathModule"], "M2")
                self.assertNotIn("Learner 50", json.dumps(doc_6001, default=str))
                assert_outbound_safe(doc_6001)

                # Force-rejected math appeal receives honest neutral note (no false capacity reason)
                aud_6002 = [a for a in res["appeal_audit"] if a["student_id"] == "6002"]
                doc_6002 = sanitize_result_doc(by_id["6002"], is_final=True, appeal_audit_items=aud_6002)
                self.assertEqual(doc_6002["appealStatus"], "Declined")
                self.assertIn("was not approved", doc_6002["appealExplanation"])
                self.assertNotIn("capacity", doc_6002["appealExplanation"].lower())

        # Math-only CSV upload parses without Drop/Add columns
        math_only_csv = b"ID,Math_Appeal,Note\n6001,Switch M1 to M2,Calculus interest\n6072,Drop M2,Workload\n"
        parsed_ap = parse_appeals(math_only_csv, "math_appeals.csv", bl)
        self.assertEqual(parsed_ap["validation"]["error_count"], 0)
        self.assertEqual([a["math_appeal"] for a in parsed_ap["appeals"]], ["switch_m1_m2", "drop"])

        # Force Approve overflow raises AppealConflictError
        with self.assertRaises(AppealConflictError) as ctx:
            solve_appeals(
                bl,
                [{"student_id": "6073", "math_appeal": "add_m2", "override": "force_approve"}],
            )
        self.assertTrue(len(ctx.exception.conflicts) >= 1)
        self.assertEqual(ctx.exception.conflicts[0]["subject"], "M2")

    def test_stage2_backup_add_and_validation_rules(self) -> None:
        bl = self._build_full_36_baseline()
        # 6001 drops M1 -> M1 has 1 open seat, M2 still full 36/36
        # 6073 asks add_m2_b1 -> gets backup M1!
        res = solve_appeals(
            bl,
            [
                {"student_id": "6001", "math_appeal": "drop"},
                {"student_id": "6073", "math_appeal": "add_m2_b1"},
            ],
            appeal_priority_mode="merit_priority",
        )
        by_id = {s["id_str"]: s for s in res["students"]}
        self.assertEqual(by_id["6073"]["assigned_math_module"], "M1")
        aud = next(a for a in res["appeal_audit"] if a["student_id"] == "6073")
        self.assertEqual(aud["status"], "backup_granted")

        # Invalid transitions rejected cleanly
        _, err1 = normalize_math_appeal("drop", current_module="")
        self.assertIsNotNone(err1)
        _, err2 = normalize_math_appeal("add_m1", current_module="M1")
        self.assertIsNotNone(err2)
        _, err3 = normalize_math_appeal("switch_m1_m2", current_module="M2")
        self.assertIsNotNone(err3)


class TestPortalFirestoreRulesAndSampleShowcase(unittest.TestCase):
    def test_portal_store_stage1_stage2_math_appeals_and_privacy_firewall(self) -> None:
        store = LocalPortalStore()
        future = (datetime.now(timezone.utc) + timedelta(hours=4)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cfg_resp = push_portal_config(
            store,
            {
                "schoolYear": "2026-2027",
                "offeredSubjects": ["Phy", "Chem", "Bio", "Econ"],
                "m1Cap": 36,
                "m2Cap": 0,  # M2 closed!
                "stage": "stage1_open",
                "stage1Deadline": future,
            },
        )
        cfg = cfg_resp["config"]
        self.assertEqual(set(cfg.keys()), ALLOWED_PUBLIC_CONFIG_KEYS)
        self.assertEqual(cfg["m1Cap"], 36)
        self.assertEqual(cfg["m2Cap"], 0)

        roster = [
            {"studentId": "8001", "class": "3A", "num": 1, "name": "Amy"},
            {"studentId": "8002", "class": "3A", "num": 2, "name": "Ben"},
            {"studentId": "8003", "class": "3A", "num": 3, "name": "Carl"},
        ]
        push_roster(store, roster)

        # Closed M2 rejects M2 / M1>M2 in Stage 1
        with self.assertRaises(ValueError):
            store.student_submit_stage1("8001", {"ranks": [1, 2, 3, 4], "mathModule": "M1>M2", "parentDiscussed": True})

        # Open both M1 & M2 and submit all canonical choices including M1>M2 and M2>M1
        push_portal_config(
            store,
            {
                "schoolYear": "2026-2027",
                "offeredSubjects": ["Phy", "Chem", "Bio", "Econ"],
                "m1Cap": 1,
                "m2Cap": 1,
                "stage": "stage1_open",
                "stage1Deadline": future,
            },
        )
        store.student_submit_stage1("8001", {"ranks": [1, 2, 3, 4], "mathModule": "M1>M2", "parentDiscussed": True})
        store.student_submit_stage1("8002", {"ranks": [2, 1, 3, 4], "mathModule": "M2>M1", "parentDiscussed": True})
        store.student_submit_stage1("8003", {"ranks": [3, 2, 1, 4], "mathModule": "", "parentDiscussed": True})

        pulled = pull_stage1_submissions(store, backup_dir=None)
        by_id = {s["id_str"]: s["math_module_choice"] for s in pulled["cohort"]["students"]}
        self.assertEqual(by_id, {"8001": "M1>M2", "8002": "M2>M1", "8003": ""})

        # Solve Stage 1 & publish Round 1
        r1 = solve_scenarios(
            pulled["cohort"]["students"],
            pulled["cohort"]["subjects"],
            {
                "block_names": ["X1", "X2", "X3"],
                "m1_cap": 1,
                "m2_cap": 1,
                "scoring_target": "linear",
                "subjects_config": _mini_subjects_cfg(pulled["cohort"]["subjects"], cap=5),
            },
        )
        sc = r1["scenarios"][0]
        publish_round1_results(store, sc, flip_stage="stage2_open")
        pub_after = store.get_doc("config/public")
        assert pub_after is not None
        self.assertEqual(pub_after["m1Cap"], 1)
        self.assertEqual(pub_after["m2Cap"], 1)

        rdoc1 = store.get_doc("results/8001")
        assert rdoc1 is not None
        self.assertEqual(rdoc1["round1MathModule"], "M1")
        self.assertIsNone(rdoc1["finalMathModule"])

        # Submit standalone math-only appeal (8001 switch M1->M2) & combined appeal (8002 switch M2->M1 + elective)
        ap1 = store.student_submit_appeal("8001", {"mathAppeal": "switch_m1_m2", "parentDiscussed": True})
        self.assertTrue(set(ap1.keys()).issubset(ALLOWED_APPEAL_KEYS))
        self.assertEqual(ap1["dropSubject"], "")
        self.assertEqual(ap1["mathAppeal"], "switch_m1_m2")

        st2_r1 = next(s for s in sc["students"] if s["id_str"] == "8002")
        held2 = [a["subject"] for a in st2_r1["assignments"] if not a["is_external"]]
        add2 = next(s for s in sc["offered_subjects"] if s not in held2)
        store.student_submit_appeal(
            "8002",
            {"dropSubject": held2[-1], "addSubject": add2, "mathAppeal": "switch_m2_m1", "parentDiscussed": True},
        )

        bl = baseline_from_stage1_scenario(sc, cohort_data=pulled["cohort"])
        pulled_ap = pull_stage2_appeals(store, bl)
        self.assertEqual(pulled_ap["validation"]["validation"]["error_count"], 0)
        self.assertEqual(len(pulled_ap["appeals"]), 2)

        s2 = solve_appeals(bl, pulled_ap["appeals"])
        publish_final_results(store, s2, baseline=bl, flip_stage="final_published")
        fin1 = store.get_doc("results/8001")
        fin2 = store.get_doc("results/8002")
        assert fin1 is not None and fin2 is not None
        self.assertEqual(fin1["finalMathModule"], "M2")
        self.assertEqual(fin2["finalMathModule"], "M1")

        # Sensitive math keys blocked by privacy firewall
        for bad_key in ("math_order_rank", "math_raw_score", "m1_cutoff_rank", "m2_cutoff_raw", "math_envy_count"):
            self.assertIn(bad_key, FORBIDDEN_SENSITIVE_KEYS)
            with self.assertRaises(PrivacyViolationError):
                assert_outbound_safe({bad_key: 1})

    def test_firestore_rules_allow_m1_m2_choices_and_standalone_math_appeals(self) -> None:
        rules = (REPO_ROOT / "firebase" / "firestore.rules").read_text(encoding="utf-8")
        self.assertIn("'M1>M2'", rules)
        self.assertIn("'M2>M1'", rules)
        self.assertIn("isValidMathModuleChoice(d)", rules)
        self.assertIn("'mathAppeal'", rules)
        self.assertIn("isValidMathAppealValue(d)", rules)
        for tok in ("add_m1", "add_m2", "add_m1_b2", "add_m2_b1", "drop", "switch_m1_m2", "switch_m2_m1"):
            self.assertIn(f"'{tok}'", rules)
        self.assertIn("(hasDrop || hasMath)", rules)
        self.assertIn("'m1Cap'", rules)
        self.assertIn("'m2Cap'", rules)

        # Ensure teacher submission validator stays 0-read
        m_tch = re.search(r"function isValidTeacherSubmission\(studentId\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        assert m_tch is not None
        self.assertIn("isValidMathModuleChoice(d)", m_tch.group(1))
        self.assertNotIn("publicConfig", m_tch.group(1))

    def test_sample_cohort_and_http_api_showcase(self) -> None:
        sample = load_sample_cohort(include_order=True)
        md = sample["cohort"]["math_demand"]
        self.assertGreater(md["m1_1st"], 0)
        self.assertGreater(md["m2_1st"], 0)
        self.assertGreater(md["m1_backup"], 0)
        self.assertGreater(md["m2_backup"], 0)
        self.assertTrue(sample["order"]["has_math_order"])

        s2_sample = load_sample_stage2_appeals()
        self.assertTrue(any(a.get("math_appeal") for a in s2_sample["appeals"]))

        # Verify HTTP server starts with 0 students and honors m1_cap / m2_cap on /api/solve and /api/stage2/solve
        server = create_server(host="127.0.0.1", port=0)
        port = server.server_address[1]
        t = threading.Thread(target=server.serve_forever, daemon=True)
        t.start()
        try:
            with urllib.request.urlopen(f"http://127.0.0.1:{port}/api/student-portal/roster-picker") as resp:
                picker = json.loads(resp.read())
                self.assertEqual(picker.get("students", []), [])

            req_s1 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/solve",
                data=json.dumps({
                    "students": sample["cohort"]["students"][:24],
                    "subjects": sample["cohort"]["subjects"],
                    "config": {
                        "block_names": ["X1", "X2", "X3"],
                        "scoring_target": "linear",
                        "m1_cap": 4,
                        "m2_cap": 5,
                        "subjects_config": _mini_subjects_cfg(sample["cohort"]["subjects"], cap=15),
                    },
                    "order": sample["order"],
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req_s1) as resp:
                solved = json.loads(resp.read())
            sc = solved["scenarios"][0]
            self.assertEqual(sc["m1_cap"], 4)
            self.assertEqual(sc["m2_cap"], 5)
            self.assertLessEqual(sc["math_summary"]["m1_enrolled"], 4)
            self.assertLessEqual(sc["math_summary"]["m2_enrolled"], 5)
            self.assertEqual(sc["math_summary"]["math_envy_count"], 0)
            self.assertEqual(sc["math_summary"]["priority_source"], "Math result")

            # Verify HTTP 409 on Stage 2 forced math capacity conflict
            bl = baseline_from_stage1_scenario(sc, order_data=sample["order"], cohort_data=sample["cohort"])
            core_stu = next(s for s in bl["students"] if not s["assigned_math_module"])
            req_s2 = urllib.request.Request(
                f"http://127.0.0.1:{port}/api/stage2/solve",
                data=json.dumps({
                    "baseline": bl,
                    "appeals": [{"student_id": core_stu["id_str"], "math_appeal": "add_m2", "override": "force_approve"}],
                    "m1_cap": 4,
                    "m2_cap": 0,
                }).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(req_s2)
            self.assertEqual(http_err.exception.code, 409)
        finally:
            server.shutdown()
            server.server_close()


if __name__ == "__main__":
    unittest.main()
