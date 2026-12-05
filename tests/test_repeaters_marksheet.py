"""Synthetic unit & integration tests for Google Form CSV parsing, Master Marksheet
formula engine, F3 repeater exclusion (0 seats), and F4 repeater top priority (ranks 1..R).
"""

from __future__ import annotations

import io
import json
import tempfile
import unittest
import zipfile
from pathlib import Path

import cli
from allocator.appeals import solve_appeals
from allocator.exporter import (
    build_csv_zip_bytes,
    build_stage2_xlsx_bytes,
    build_xlsx_bytes,
    verify_xlsx_bytes,
)
from allocator.parsers import (
    _build_master_marksheet_catalog,
    _detect_master_marksheet_columns,
    baseline_from_stage1_scenario,
    compile_marksheet_formula,
    evaluate_compiled_marksheet_formula,
    parse_allocation_order,
    parse_f4_repeaters,
    parse_round1_result,
    parse_student_choices,
    prepare_cohort_and_order,
    read_xlsx_sheets,
)
from allocator.solver import solve_scenarios
from tests.test_parsers import _make_shared_strings_xlsx


def _build_synthetic_google_form_csv() -> bytes:
    """Synthetic Google Form CSV with [Subj] headers, aliases, email IDs, duplicate timestamp, typo Class No, and 4th electives."""
    lines = [
        ",".join(
            [
                "Timestamp",
                "Email Address",
                "Class",
                "Class No ",
                "Full Name",
                '"Please indicate your preference order for each of the elective subjects. [Phy]"',
                '"Please indicate your preference order for each of the elective subjects. [Chem]"',
                '"Please indicate your preference order for each of the elective subjects. [Bio]"',
                '"Please indicate your preference order for each of the elective subjects. [ECON]"',
                '"Please indicate your preference order for each of the elective subjects. [BADS]"',
                '"Please indicate your preference order for each of the elective subjects. [GEO]"',
                '"Please indicate your preference order for each of the elective subjects. [Hist]"',
                '"Please indicate your preference order for each of the elective subjects. [CHIS]"',
                '"Please indicate your preference order for each of the elective subjects. [ICT]"',
                '"Which extended module of Mathematics will you take?"',
                '"(Optional) Will you choose Music / PE as your fourth elective subject?"',
                '"(Optional) Will you consider ERS / VA as your fourth elective subject?"',
                '"(Optional) Are you interested in studying Applied Learning in F5 and F6?"',
                '"Music"',
            ]
        ),
        # Older duplicate submission for s90001 (should be replaced by newer timestamp below!)
        '11/17/2025 10:00:00,s90001@school.edu.hk,3A,01,Alpha One,9th,8th,7th,6th,5th,4th,3rd,2nd,1st,1. M1 only,No,No,No,',
        # Newer submission for s90001 (Phy 1st, Chem 2nd, Econ 3rd) + Music 4th elective (keeps k_i=3!)
        '11/18/2025 14:30:00,s90001@school.edu.hk,3A,01,Alpha One,1st,2nd,4th,3rd,5th,6th,7th,8th,9th,1. M1 only,Music,No,No,',
        # s90002 with Class No typo ('99' instead of '02') — email ID 90002 MUST take precedence!
        '11/17/2025 11:00:00,s90002@school.edu.hk,3A,99,Beta Two,1st,3rd,2nd,4th,5th,6th,7th,8th,9th,2. M2 only,No,VA,Yes,',
        # s90003 with external 3rd elective (Music as 3rd -> k_i = 2)
        '11/17/2025 12:00:00,s90003@school.edu.hk,3A,03,Gamma Three,2nd,1st,3rd,4th,5th,6th,7th,8th,9th,1. M1 only,No,No,No,"Yes, Music as a 3rd elective"',
        # s90004 regular student (will tie on Econ score with s90005, broken by Average Score!)
        '11/17/2025 13:00:00,s90004@school.edu.hk,3B,01,Delta Four,4th,5th,6th,1st,2nd,7th,8th,9th,3rd,1. M1 only,PE,No,No,',
        # s90005 regular student
        '11/17/2025 14:00:00,s90005@school.edu.hk,3B,02,Epsilon Five,5th,4th,6th,1st,2nd,7th,8th,9th,3rd,1. M1 only,No,ERS,No,',
        # s90006 regular student
        '11/17/2025 15:00:00,s90006@school.edu.hk,3B,03,Zeta Six,3rd,2nd,1st,4th,5th,6th,7th,8th,9th,1. M1 only,No,No,No,',
        # s90007 absent from Master Marksheet -> auto-flagged as F3 Repeater / Excluded candidate
        '11/17/2025 16:00:00,s90007@school.edu.hk,3B,04,Eta Seven (Leaving),1st,2nd,3rd,4th,5th,6th,7th,8th,9th,1. M1 only,No,No,No,',
    ]
    return ("\n".join(lines) + "\n").encode("utf-8-sig")


def _build_synthetic_master_marksheet_xlsx() -> bytes:
    """Synthetic F3 Master Marksheet .xlsx matching exact school headers, '*' marks, NULL, and blank separator row."""
    header = [
        "Adm No",
        "Class",
        "Num",
        "Name",
        "姓名",
        "Chin. (Total) [200]",
        "Chin. (Total) [200] Rank",
        "Eng. (Total) [200]",
        "Eng. (Total) [200] Rank",
        "Maths. (Total) [200]",
        "Maths. (Total) [200] Rank",
        "Biology [100]",
        "Biology [100] Rank",
        "Chemistry [100]",
        "Chemistry [100] Rank",
        "Chinese History [100]",
        "Chinese History [100] Rank",
        "Geography [100]",
        "Geography [100] Rank",
        "History [100]",
        "History [100] Rank",
        "Physics [100]",
        "Physics [100] Rank",
        "Computer Literacy [50]",
        "Computer Literacy [50] Rank",
        "Visual Arts [50]",
        "Visual Arts [50] Rank",
        "Average Score",
        "Average Score Rank",
    ]
    rows = [
        header,
        # 90001: Eng=160, Math=170 (Econ/BAFS=330), CL=40 (ICT=160+330=490), Phy=90, Avg=82.5
        [90001, "3A", 1, "Alpha One", "甲一", 140.0, "1/6", 160.0, "2/6", 170.0, "1/6", 75.0, "3/6", 88.0, "1/6", 72.0, "2/6", 70.0, "3/6", 68.0, "4/6", 90.0, "1/6", 40.0, "2/6", 38.0, "2/6", 82.5, "1/6"],
        # 90002: true Class No is 2 (choices had typo 99!), '*' adjusted Eng & Avg marks!
        # Eng=*150.5, Math=*150.5 (Econ/BAFS=301.0), CL=*45.0 (ICT=180+301=481.0), Phy=*85.25, C.Hist=NULL -> -1.0
        [90002, "3A", 2, "Beta Two", "乙二", "*120.0", "N/A", "*150.500", "N/A", "*150.500", "N/A", 80.0, "2/6", 82.0, "2/6", "NULL", "N/A", 74.0, "2/6", 75.0, "2/6", "*85.250", "N/A", "*45.000", "N/A", 42.0, "1/6", "*78.400", "N/A"],
        # Blank separator row (as seen in real school marksheets)
        [None] * len(header),
        # 90003: Eng=140, Math=140 (Econ/BAFS=280), CL=35 (ICT=140+280=420), Phy=70, Avg=71.0
        [90003, "3A", 3, "Gamma Three", "丙三", 130.0, "3/6", 140.0, "4/6", 140.0, "4/6", 70.0, "4/6", 79.0, "3/6", 65.0, "4/6", 68.0, "4/6", 70.0, "3/6", 70.0, "4/6", 35.0, "4/6", 32.0, "4/6", 71.0, "4/6"],
        # 90004 & 90005: EXACT tie on Econ/BAFS (150+150=300) and ICT (4*42+300=468), broken by Average Score!
        # 90004 has Avg=75.0, 90005 has Avg=80.0 -> 90005 MUST rank ahead of 90004!
        [90004, "3B", 1, "Delta Four", "丁四", 110.0, "5/6", 150.0, "3/6", 150.0, "3/6", 66.0, "5/6", 72.0, "5/6", 70.0, "3/6", 65.0, "5/6", 64.0, "5/6", 72.0, "3/6", 42.0, "1/6", 35.0, "3/6", 75.0, "3/6"],
        [90005, "3B", 2, "Epsilon Five", "戊五", 145.0, "2/6", 150.0, "3/6", 150.0, "3/6", 84.0, "1/6", 75.0, "4/6", 80.0, "1/6", 82.0, "1/6", 81.0, "1/6", 68.0, "5/6", 42.0, "1/6", 30.0, "5/6", 80.0, "2/6"],
        # 90006: Eng=120, Math=130 (Econ/BAFS=250), CL=30 (ICT=120+250=370), Phy=60, Avg=65.0
        [90006, "3B", 3, "Zeta Six", "己六", 100.0, "6/6", 120.0, "6/6", 130.0, "6/6", 60.0, "6/6", 61.0, "6/6", 60.0, "5/6", 60.0, "6/6", 60.0, "6/6", 60.0, "6/6", 30.0, "6/6", 28.0, "6/6", 65.0, "6/6"],
        # Extra student 99001 in marksheet not in choices -> appears in unmatched_ids
        [99001, "3B", 5, "Extra Marksheet", "多餘", 100.0, "7/7", 100.0, "7/7", 100.0, "7/7", 50.0, "7/7", 50.0, "7/7", 50.0, "6/6", 50.0, "7/7", 50.0, "7/7", 50.0, "7/7", 25.0, "7/7", 25.0, "7/7", 50.0, "7/7"],
    ]
    return _make_shared_strings_xlsx([("Sheet1", rows)])


class TestRepeatersAndMarksheet(unittest.TestCase):
    def test_google_form_csv_parsing_dedup_email_id_and_4th_electives(self) -> None:
        csv_bytes = _build_synthetic_google_form_csv()
        parsed = parse_student_choices(csv_bytes, "Mock_Selection_2025.csv")

        # 8 data rows -> 7 unique students after deduplicating s90001 (kept latest timestamp!)
        self.assertEqual(parsed["total_students"], 7)
        self.assertEqual(parsed["deduplicated_submissions"], 1)
        self.assertEqual(
            parsed["subjects"],
            ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT"],
        )
        self.assertTrue(parsed["validation"]["valid"])

        by_id = {st["id_str"]: st for st in parsed["students"]}
        self.assertIn("90001", by_id)
        self.assertIn("90002", by_id)
        # Newer submission for 90001 has Phy=1st, Chem=2nd, Bio=4th, Econ=3rd (older had Phy=9th)
        self.assertEqual(by_id["90001"]["ranks"][:4], [1, 2, 4, 3])
        self.assertEqual(by_id["90001"]["external_4th"], ["Music"])
        self.assertEqual(by_id["90001"]["external_3rd"], [])

        # 4th electives keep k_i = 3; external 3rd (90003) reduces k_i = 2
        self.assertEqual(by_id["90002"]["external_4th"], ["VA"])
        self.assertEqual(by_id["90004"]["external_4th"], ["PE"])
        self.assertEqual(by_id["90005"]["external_4th"], ["ERS"])
        self.assertEqual(by_id["90003"]["external_3rd"], ["Music"])
        self.assertEqual(parsed["reduced_load_students"], 1)
        self.assertEqual(parsed["extra_elective_students"], 4)
        self.assertEqual(parsed["required_in_school_seats"], 6 * 3 + 1 * 2)

    def test_master_marksheet_auto_detect_formulas_star_marks_and_tiebreak(self) -> None:
        cohort = parse_student_choices(_build_synthetic_google_form_csv(), "form.csv")
        mm_bytes = _build_synthetic_master_marksheet_xlsx()

        # Auto-detect Master Marksheet
        order = parse_allocation_order(
            mm_bytes,
            "Synthetic_F3_Master_Marksheet.xlsx",
            cohort["students"],
            cohort["subjects"],
            format_hint="auto",
        )
        self.assertTrue(order["active"])
        self.assertEqual(order["detected_format"], "master_marksheet")
        self.assertEqual(order["value_type"], "mark")
        self.assertEqual(order["total_matched_students"], 6)
        self.assertEqual(order["unmatched_ids"], ["99001"])
        # 90007 is absent from marksheet -> auto-flagged as F3 excluded candidate!
        self.assertEqual(order["missing_from_order_ids"], ["90007"])
        self.assertEqual(len(order["excluded_candidates"]), 1)
        self.assertEqual(order["excluded_candidates"][0]["id_str"], "90007")

        # Email ID 90002 matched despite Class No typo ('99' vs '2') and parsed '*' adjusted marks!
        self.assertAlmostEqual(order["order_raw"]["90002"]["Phy"], 85.25)
        self.assertAlmostEqual(order["order_raw"]["90002"]["Econ"], 301.0)
        self.assertAlmostEqual(order["order_raw"]["90002"]["BAFS"], 301.0)
        self.assertAlmostEqual(order["order_raw"]["90002"]["ICT"], 481.0)
        # NULL Chinese History -> missing (ranked last among matched F3!)
        self.assertIsNone(order["order_raw"]["90002"]["C.Hist"])
        self.assertEqual(order["order_ranks"]["90002"]["C.Hist"], 6)

        # Verify exact Econ/BAFS formula: 90001(330) > 90002(301) > 90005(300, Avg 80) > 90004(300, Avg 75) > 90003(280) > 90006(250)
        for subj in ("Econ", "BAFS"):
            self.assertEqual(order["order_ranks"]["90001"][subj], 1)
            self.assertEqual(order["order_ranks"]["90002"][subj], 2)
            self.assertEqual(order["order_ranks"]["90005"][subj], 3)
            self.assertEqual(order["order_ranks"]["90004"][subj], 4)
            self.assertEqual(order["order_ranks"]["90003"][subj], 5)
            self.assertEqual(order["order_ranks"]["90006"][subj], 6)

        # Verify exact ICT formula: 90001(490) > 90002(481) > 90005(468, Avg 80) > 90004(468, Avg 75) > 90003(420) > 90006(370)
        self.assertEqual(order["order_ranks"]["90001"]["ICT"], 1)
        self.assertEqual(order["order_ranks"]["90002"]["ICT"], 2)
        self.assertEqual(order["order_ranks"]["90005"]["ICT"], 3)
        self.assertEqual(order["order_ranks"]["90004"]["ICT"], 4)
        self.assertEqual(order["order_ranks"]["90003"]["ICT"], 5)
        self.assertEqual(order["order_ranks"]["90006"]["ICT"], 6)

        # Verify contiguous unique ranks 1..6 across all 9 subjects after excluding 90007
        active_stu, eff_ord, excl_list, r_f4 = prepare_cohort_and_order(
            cohort["students"], cohort["subjects"], order, excluded_ids=order["missing_from_order_ids"]
        )
        self.assertEqual(len(active_stu), 6)
        self.assertEqual([e["id_str"] for e in excl_list], ["90007"])
        self.assertEqual(r_f4, 0)
        for subj in cohort["subjects"]:
            ranks = sorted(eff_ord["order_ranks"][st["id_str"]][subj] for st in active_stu)
            self.assertEqual(ranks, [1, 2, 3, 4, 5, 6])

    def test_f3_exclude_and_f4_top_priority_mode1_mode2_and_exports(self) -> None:
        # 6 F3 students + 1 explicitly marked F3 Repeater + 2 F4 Repeaters (4H, 4K)
        # Phy has only 1 class of cap=3, and ALL 6 active F3 + 2 F4 repeaters rank Phy 1st!
        # Both F4 repeaters MUST occupy ranks 1..2 and win Phy seats in BOTH Mode 1 (tie-break) and Mode 2 (strict merit)!
        choices_csv = (
            "Class,#,ID,Name,姓名,Status,Phy,Chem,Bio,Econ,BAFS,Geog\n"
            "3A,1,8001,F3 Top,甲,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3A,2,8002,F3 Second,乙,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3A,3,8003,F3 Third,丙,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3A,4,8004,F3 Fourth,丁,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3B,1,8005,F3 Fifth,戊,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3B,2,8006,F3 Repeater Out,己,F3 Repeater,1st,2nd,3rd,4th,5th,6th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(choices_csv, "with_f3_rep.csv")
        self.assertEqual(len(cohort["excluded_candidates"]), 1)
        self.assertEqual(cohort["excluded_candidates"][0]["id_str"], "8006")

        # Upload F3 marks (only 8001..8005; 8001 highest)
        marks_csv = (
            "ID,Overall,Phy,Chem,Bio,Econ,BAFS,Geog\n"
            "8001,95,98,96,95,94,93,92\n"
            "8002,90,90,90,90,90,90,90\n"
            "8003,80,80,80,80,80,80,80\n"
            "8004,70,70,70,70,70,70,70\n"
            "8005,60,60,60,60,60,60,60\n"
        ).encode("utf-8")
        order = parse_allocation_order(
            marks_csv, "f3_marks.csv", cohort["students"], cohort["subjects"], format_hint="matrix", value_type="mark"
        )

        # Structured F4 repeaters CSV (Class 4H & 4K)
        f4_csv = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,BAFS,Geog\n"
            "4H,1,7001,F4 Priority One,重讀一,1st,2nd,3rd,4th,5th,6th\n"
            "4K,2,7002,F4 Priority Two,重讀二,1st,2nd,3rd,4th,5th,6th\n"
        ).encode("utf-8")
        parsed_f4 = parse_f4_repeaters(f4_csv, "f4_repeaters.csv", cohort["subjects"])
        self.assertEqual(parsed_f4["count"], 2)

        subjs_cfg = [
            {"subject": "Phy", "min_classes": 1, "max_classes": 1, "max_class_size": 3, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Chem", "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Bio", "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Econ", "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "BAFS", "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Geog", "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
        ]

        for mode in ("cohort_satisfaction", "strict_merit"):
            cfg = {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": mode,
                "scoring_target": "linear",
                "subjects_config": subjs_cfg,
                "f4_repeaters": parsed_f4["repeaters"],
            }
            res = solve_scenarios(cohort["students"], cohort["subjects"], cfg, order_data=order)
            sc = res["scenarios"][0]
            # 5 active F3 + 2 F4 = 7 allocated; 8006 excluded (0 seats!)
            self.assertEqual(sc["n_students"], 7)
            self.assertEqual(sc["total_seats"], 21)
            self.assertEqual(sc["f4_repeaters_count"], 2)
            self.assertEqual([e["id_str"] for e in sc["excluded_students"]], ["8006"])
            self.assertNotIn("8006", [st["id_str"] for st in sc["students"]])

            # Verify effective_order places 7001, 7002 at ranks 1..2 and shifts F3 to 3..7 across every subject
            eff_ranks = res["effective_order"]["order_ranks"]
            for subj in cohort["subjects"]:
                self.assertEqual(eff_ranks["7001"][subj], 1)
                self.assertEqual(eff_ranks["7002"][subj], 2)
                self.assertEqual(eff_ranks["8001"][subj], 3)
                self.assertEqual(eff_ranks["8005"][subj], 7)

            # Phy cap=3 -> winners MUST be 7001 (#1), 7002 (#2), and 8001 (#3)!
            phy_ids = sorted(
                st["id_str"]
                for st in sc["students"]
                if any(a["subject"] == "Phy" for a in st["assignments"])
            )
            self.assertEqual(phy_ids, ["7001", "7002", "8001"])
            if mode == "strict_merit":
                self.assertEqual(sc["justified_envy_count"], 0)

            # Export .xlsx and verify Excluded_Students sheet, 4H/4K sheets, and round-trip into Stage 2!
            xlsx_bytes = build_xlsx_bytes(sc, cohort["subjects"], all_scenarios=res["scenarios"])
            sheets = dict(read_xlsx_sheets(xlsx_bytes))
            self.assertIn("Excluded_Students", sheets)
            self.assertIn("4H", sheets)
            self.assertIn("4K", sheets)
            self.assertEqual(len(sheets["All Students"]), 8)  # header + 7 active students (0 seats for 8006!)
            self.assertEqual(len(sheets["Excluded_Students"]), 2)  # header + 8006

            zip_bytes = build_csv_zip_bytes(sc, cohort["subjects"], res["scenarios"])
            with zipfile.ZipFile(io.BytesIO(zip_bytes)) as zf:
                self.assertIn("excluded_students.csv", zf.namelist())

            # Reload exported .xlsx into Stage 2 -> must keep 7 active students (NOT re-add 8006!) and preserve excluded_students
            reloaded = parse_round1_result(xlsx_bytes, "r1_repeaters.xlsx")
            self.assertEqual(reloaded["total_students"], 7)
            self.assertEqual([e["id_str"] for e in reloaded["excluded_students"]], ["8006"])
            self.assertEqual(reloaded["f4_repeaters_count"], 2)

    def test_conflict_style_matrix_priority_rows_and_cli_roundtrip(self) -> None:
        # Matrix order with 'ECON Order'/'CHIS Order'/'GEO Order' headers and uniform rank 1..2 priority rows
        choices_csv = (
            "Class,#,ID,Name,Phy,Chem,Bio,Econ,BAFS,Geog,Hist,C.Hist,ICT\n"
            "4H,1,7101,Priority One,1st,2nd,3rd,4th,5th,6th,7th,8th,9th\n"
            "3A,1,8101,F3 A,1st,2nd,3rd,4th,5th,6th,7th,8th,9th\n"
            "3A,2,8102,F3 B,2nd,1st,3rd,4th,5th,6th,7th,8th,9th\n"
            "3A,3,8103,F3 C,3rd,2nd,1st,4th,5th,6th,7th,8th,9th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(choices_csv, "c.csv")

        order_csv = (
            "Student No.,Student Name,Class,Class No.,ECON Order,BAFS Order,BIO Order,CHEM Order,CHIS Order,GEO Order,HIST Order,PHY Order,ICT Order\n"
            "8101,F3 A,3A,1,4,4,3,4,3,4,3,4,3\n"
            "8102,F3 B,3A,2,3,3,4,3,4,3,4,3,4\n"
            "7101,Priority One,4H,1,1,1,1,1,1,1,1,1,1\n"
            "7102,External Priority,4K,2,2,2,2,2,2,2,2,2,2\n"
        ).encode("utf-8")
        ord_res = parse_allocation_order(order_csv, "conflict_style.csv", cohort["students"], cohort["subjects"])
        self.assertEqual(ord_res["detected_format"], "matrix_rank")
        self.assertEqual(ord_res["missing_from_order_ids"], ["8103"])
        self.assertEqual(len(ord_res["detected_priority_entrants"]), 2)
        self.assertEqual(ord_res["order_ranks"]["7101"]["Phy"], 1)
        self.assertEqual(ord_res["order_ranks"]["8102"]["Phy"], 2)
        self.assertEqual(ord_res["order_ranks"]["8101"]["Phy"], 3)

        # CLI end-to-end with Master Marksheet + --exclude-missing-order + --f4-repeaters
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            form_p = td_p / "form.csv"
            mm_p = td_p / "marksheet.xlsx"
            f4_p = td_p / "f4.csv"
            out_dir = td_p / "out"
            form_p.write_bytes(_build_synthetic_google_form_csv())
            mm_p.write_bytes(_build_synthetic_master_marksheet_xlsx())
            f4_p.write_bytes(
                (
                    "Class,#,ID,Name,Phy,Chem,Bio,Econ,BAFS,Geog,Hist,C.Hist,ICT\n"
                    "4H,1,7901,F4 Cli,1st,2nd,3rd,4th,5th,6th,7th,8th,9th\n"
                ).encode("utf-8")
            )
            rc = cli.main(
                [
                    str(form_p),
                    "--order",
                    str(mm_p),
                    "--order-format",
                    "master_marksheet",
                    "--exclude-missing-order",
                    "--f4-repeaters",
                    str(f4_p),
                    "--mode",
                    "strict_merit",
                    "--cap",
                    "5",
                    "--classes",
                    "Phy=2",
                    "--classes",
                    "Chem=1",
                    "--classes",
                    "Bio=1",
                    "--classes",
                    "Econ=1",
                    "--classes",
                    "BAFS=1",
                    "--classes",
                    "Geog=1",
                    "--classes",
                    "Hist=1",
                    "--classes",
                    "C.Hist=1",
                    "--classes",
                    "ICT=1",
                    "--out-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            sc = summary["scenarios"][0]
            # 7 in form - 1 missing (90007) + 1 F4 (7901) = 7 active students
            self.assertEqual(sc["n_students"], 7)
            self.assertEqual(sc["f4_repeaters_count"], 1)
            self.assertEqual([e["id_str"] for e in sc["excluded_students"]], ["90007"])
            self.assertEqual(sc["justified_envy_count"], 0)
            f4_row = next(st for st in sc["students"] if st["id_str"] == "7901")
            self.assertEqual([a["merit_rank"] for a in f4_row["assignments"]], [1, 1, 1])
            self.assertEqual(f4_row["topk_hits"], 3)
            self.assertEqual(sorted(a["subject"] for a in f4_row["assignments"]), ["Bio", "Chem", "Phy"])

    def test_marksheet_formula_defaults_custom_expressions_tiebreak_and_missing(self) -> None:
        cohort = parse_student_choices(_build_synthetic_google_form_csv(), "form.csv")
        mm_bytes = _build_synthetic_master_marksheet_xlsx()

        # 1. Default metadata & exact parity
        default_ord = parse_allocation_order(
            mm_bytes, "mm.xlsx", cohort["students"], cohort["subjects"], format_hint="auto"
        )
        self.assertFalse(default_ord["is_customized"])
        self.assertEqual(default_ord["tie_breaker"], "AVG")
        self.assertEqual(default_ord["default_tie_breaker"], "AVG")
        tokens = [c["token"] for c in default_ord["available_columns"]]
        self.assertEqual(
            tokens,
            ["CHIN", "ENG", "MATH", "CL", "PHY", "CHEM", "BIO", "GEOG", "HIST", "C.HIST", "VA", "AVG"],
        )
        self.assertEqual(default_ord["default_formulas"]["Econ"], "ENG + MATH")
        self.assertEqual(default_ord["default_formulas"]["BAFS"], "ENG + MATH")
        self.assertEqual(default_ord["default_formulas"]["ICT"], "4 * CL + ENG + MATH")
        self.assertEqual(default_ord["default_formulas"]["Phy"], "PHY")
        self.assertEqual(default_ord["default_formulas"]["C.Hist"], "C.HIST")
        self.assertEqual(default_ord["active_formulas"], default_ord["default_formulas"])
        self.assertTrue(all(not r["is_custom"] for r in default_ord["formula_rules"]))

        # Whitespace/case/alias equivalent overrides remain non-customized with identical ranks
        equiv_ord = parse_allocation_order(
            mm_bytes,
            "mm.xlsx",
            cohort["students"],
            cohort["subjects"],
            formula_overrides={"econ": "eng+maths", "C.Hist": "chist"},
            tie_breaker="avg",
        )
        self.assertFalse(equiv_ord["is_customized"])
        self.assertEqual(equiv_ord["order_ranks"], default_ord["order_ranks"])
        self.assertEqual(equiv_ord["order_raw"], default_ord["order_raw"])

        # 2. Custom weights, parentheses/division, MAX/MIN/AVG() + bare AVG column, unary +/- & negative score
        custom_ord = parse_allocation_order(
            mm_bytes,
            "mm.xlsx",
            cohort["students"],
            cohort["subjects"],
            formula_overrides={
                "ICT": "2 * CL + ENG + MATH",
                "Econ": "(CHIN + ENG) / 2 + MATH",
                "BAFS": "MAX(CHIN, ENG) + MATH",
                "Bio": "MIN(PHY, CHEM) + AVG(CHIN, ENG, MATH) / 10 + AVG",
                "Hist": "ENG - MATH",
                "C.Hist": "MAX(C.HIST, ENG)",
            },
            tie_breaker="AVG",
        )
        self.assertTrue(custom_ord["is_customized"])
        # 90001: CL=40, ENG=160, MATH=170 -> 2*40+160+170 = 410
        self.assertAlmostEqual(custom_ord["order_raw"]["90001"]["ICT"], 410)
        # 90002: CL=45, ENG=150.5, MATH=150.5 -> 90+301 = 391
        self.assertAlmostEqual(custom_ord["order_raw"]["90002"]["ICT"], 391)
        # 90001: (140+160)/2 + 170 = 320; 90005: (145+150)/2 + 150 = 297.5; 90004: (110+150)/2 + 150 = 280
        self.assertAlmostEqual(custom_ord["order_raw"]["90001"]["Econ"], 320)
        self.assertAlmostEqual(custom_ord["order_raw"]["90005"]["Econ"], 297.5)
        self.assertAlmostEqual(custom_ord["order_raw"]["90004"]["Econ"], 280)
        # 90005(297.5) > 90002((120+150.5)/2+150.5=285.75) > 90004(280) -> rank flipped vs default!
        self.assertEqual(custom_ord["order_ranks"]["90005"]["Econ"], 2)
        self.assertEqual(custom_ord["order_ranks"]["90002"]["Econ"], 3)
        self.assertEqual(custom_ord["order_ranks"]["90004"]["Econ"], 4)
        # BAFS MAX(CHIN, ENG) + MATH: 90001 -> 160 + 170 = 330
        self.assertAlmostEqual(custom_ord["order_raw"]["90001"]["BAFS"], 330)
        # Bio mixes MIN, AVG(), and bare AVG column: 90001 -> min(90,88)=88 + avg(140,160,170)/10=15.6667 + 82.5 = 186.167
        self.assertAlmostEqual(custom_ord["order_raw"]["90001"]["Bio"], round(88 + (470 / 3) / 10 + 82.5, 3))
        # Valid negative custom score (90001: 160 - 170 = -10) stays numeric rather than becoming None!
        self.assertEqual(custom_ord["order_raw"]["90001"]["Hist"], -10)
        # Missing-mark propagation: 90002 has C.Hist=NULL -> MAX(C.HIST, ENG) is None & ranked last (6th)
        self.assertIsNone(custom_ord["order_raw"]["90002"]["C.Hist"])
        self.assertEqual(custom_ord["order_ranks"]["90002"]["C.Hist"], 6)
        self.assertEqual(custom_ord["active_formulas"]["ICT"], "2 * CL + ENG + MATH")
        ict_rule = next(r for r in custom_ord["formula_rules"] if r["subject"] == "ICT")
        self.assertTrue(ict_rule["is_custom"])
        self.assertEqual(ict_rule["formula"], "2 * CL + ENG + MATH")
        self.assertEqual(ict_rule["default_formula"], "4 * CL + ENG + MATH")

        # Direct sentinel verification (-1.0) on missing component
        hdr = ["Adm No", "Eng. (Total) [200]", "Chinese History [100]", "Maths. (Total) [200]"]
        row_missing = [90002, 150.5, "NULL", 150.5]
        mm = _detect_master_marksheet_columns(hdr)
        cat = _build_master_marksheet_catalog(hdr, [row_missing], mm)
        compiled = compile_marksheet_formula("C.HIST + ENG", cat, subject="C.Hist")
        self.assertEqual(evaluate_compiled_marksheet_formula(compiled, row_missing, missing_sentinel=-1.0), -1.0)

        # 3. Tie-breaker variations on Econ exact tie (90004 & 90005 both have 150+150=300)
        # Default AVG: 90005 (80) beats 90004 (75)
        self.assertLess(default_ord["order_ranks"]["90005"]["Econ"], default_ord["order_ranks"]["90004"]["Econ"])
        # tie_breaker='none': row order -> 90004 (earlier row) beats 90005!
        tb_none = parse_allocation_order(
            mm_bytes, "mm.xlsx", cohort["students"], cohort["subjects"], tie_breaker="none"
        )
        self.assertTrue(tb_none["is_customized"])
        self.assertEqual(tb_none["tie_breaker"], "none")
        self.assertFalse(tb_none["has_overall_fallback"])
        self.assertLess(tb_none["order_ranks"]["90004"]["Econ"], tb_none["order_ranks"]["90005"]["Econ"])
        # tie_breaker='PHY': 90004 (Phy=72) beats 90005 (Phy=68)!
        tb_phy = parse_allocation_order(
            mm_bytes, "mm.xlsx", cohort["students"], cohort["subjects"], tie_breaker="PHY"
        )
        self.assertTrue(tb_phy["is_customized"])
        self.assertEqual(tb_phy["tie_breaker"], "PHY")
        self.assertTrue(tb_phy["has_overall_fallback"])
        self.assertLess(tb_phy["order_ranks"]["90004"]["Econ"], tb_phy["order_ranks"]["90005"]["Econ"])
        # Bracket header syntax for tie-breaker
        tb_bracket = parse_allocation_order(
            mm_bytes, "mm.xlsx", cohort["students"], cohort["subjects"], tie_breaker="[Physics [100]]"
        )
        self.assertEqual(tb_bracket["tie_breaker"], "PHY")

        # 4. Extra numeric columns, [Exact Header] nested-bracket syntax, and AVG fallback for subject without direct col
        extra_csv = (
            "Adm No,Class,Num,Name,Chin. (Total) [200],Eng. (Total) [200],Maths. (Total) [200],"
            "Computer Literacy [50],Physics [100],STEAM Bonus [10],Conduct Grade,Zero Col,Average Score\n"
            "90001,3A,1,Alpha One,140,160,170,40,90,2,A,0,82.5\n"
            "90002,3A,2,Beta Two,120,150,150,45,85,10,A-,5,78.4\n"
        ).encode("utf-8")
        extra_ord = parse_allocation_order(
            extra_csv,
            "extra_mm.csv",
            cohort["students"],
            ["Phy", "Econ", "ERS"],
            formula_overrides={
                "Phy": "[Physics [100]] + 2 * [STEAM Bonus [10]]",
                "Econ": "[Chin. (Total) [200]] + STEAM_BONUS",
            },
        )
        extra_tokens = [c["token"] for c in extra_ord["available_columns"]]
        self.assertIn("STEAM_BONUS", extra_tokens)
        self.assertNotIn("CONDUCT_GRADE", extra_tokens)  # non-numeric text column excluded
        self.assertEqual(extra_ord["default_formulas"]["ERS"], "AVG")
        # 90002: 85 + 2*10 = 105 > 90001: 90 + 2*2 = 94
        self.assertEqual(extra_ord["order_raw"]["90002"]["Phy"], 105)
        self.assertEqual(extra_ord["order_raw"]["90001"]["Phy"], 94)
        self.assertEqual(extra_ord["order_ranks"]["90002"]["Phy"], 1)
        self.assertEqual(extra_ord["order_ranks"]["90001"]["Phy"], 2)
        self.assertEqual(extra_ord["order_raw"]["90001"]["Econ"], 142)

        # Runtime division by zero when student's column evaluates to 0
        with self.assertRaises(ValueError) as div_ctx:
            parse_allocation_order(
                extra_csv,
                "extra_mm.csv",
                cohort["students"],
                ["Phy", "Econ"],
                formula_overrides={"Phy": "PHY / [Zero Col]"},
            )
        self.assertIn("Phy", str(div_ctx.exception))
        self.assertIn("Division by zero", str(div_ctx.exception))

    def test_marksheet_formula_rejects_errors_and_injection_attempts(self) -> None:
        cohort = parse_student_choices(_build_synthetic_google_form_csv(), "form.csv")
        mm_bytes = _build_synthetic_master_marksheet_xlsx()

        bad_formulas = [
            ("", "empty"),
            ("   ", "empty"),
            ("ENG +", "Unexpected"),
            ("(ENG + MATH", "closing"),
            ("ENG + MATH)", "Unexpected"),
            ("()", "Empty parentheses"),
            ("ENG MATH", "Unexpected"),
            ("4CL + ENG", "missing '*'"),
            ("1.2.3 + ENG", "Malformed number"),
            ("[Chin. (Total)", "Unclosed"),
            ("[]", "Empty column"),
            ("FOO + ENG", "Unknown column"),
            ("[No Such Header]", "Unknown column"),
            ("MAX()", "at least 2"),
            ("MAX(ENG)", "at least 2"),
            ("MIN(PHY)", "at least 2"),
            ("AVG(CHIN)", "at least 2"),
            ("MAX(ENG, )", "Trailing comma"),
            ("SUM(ENG, MATH)", "Unknown function"),
            ("ENG / 0", "Division by zero"),
            ("ENG / (2 - 2)", "Division by zero"),
            ("ENG + (10 / 0)", "Division by zero"),
            # Code / attribute injection attempts
            ("__import__('os')", "Invalid character"),
            ("__import__('os').system('id')", "Invalid character"),
            ("(1).__class__", "Invalid character"),
            ("(1).__class__.__base__", "Invalid character"),
            ("ENG.__class__", "Invalid identifier"),
            ("eval('1+1')", "Invalid character"),
            ("exec('x=1')", "Invalid character"),
            ("open('/etc/passwd')", "Invalid character"),
            ("eval(ENG)", "Unknown function"),
            ("exec(ENG)", "Unknown function"),
            ("open(ENG)", "Unknown function"),
            ("ENG; import os", "Invalid character"),
        ]
        for expr, expected_frag in bad_formulas:
            with self.subTest(expr=expr):
                with self.assertRaises(ValueError) as ctx:
                    parse_allocation_order(
                        mm_bytes,
                        "mm.xlsx",
                        cohort["students"],
                        cohort["subjects"],
                        formula_overrides={"ICT": expr},
                    )
                msg = str(ctx.exception)
                self.assertIn("ICT", msg)
                self.assertIn(expected_frag.lower(), msg.lower())

        # Unknown tie-breaker rejected clearly
        with self.assertRaises(ValueError) as tb_ctx:
            parse_allocation_order(
                mm_bytes,
                "mm.xlsx",
                cohort["students"],
                cohort["subjects"],
                tie_breaker="NO_SUCH_COL",
            )
        self.assertIn("Tie-breaker", str(tb_ctx.exception))
        self.assertIn("AVG", str(tb_ctx.exception))

        # Unknown subject key in formula_overrides rejected clearly
        with self.assertRaises(ValueError) as subj_ctx:
            parse_allocation_order(
                mm_bytes,
                "mm.xlsx",
                cohort["students"],
                cohort["subjects"],
                formula_overrides={"Astrology": "ENG + MATH"},
            )
        self.assertIn("Astrology", str(subj_ctx.exception))

    def test_marksheet_custom_formulas_cli_and_xlsx_export(self) -> None:
        with tempfile.TemporaryDirectory() as td:
            td_p = Path(td)
            form_p = td_p / "form.csv"
            mm_p = td_p / "marksheet.xlsx"
            out_dir = td_p / "out"
            form_p.write_bytes(_build_synthetic_google_form_csv())
            mm_p.write_bytes(_build_synthetic_master_marksheet_xlsx())

            rc = cli.main(
                [
                    str(form_p),
                    "--order",
                    str(mm_p),
                    "--formula",
                    "ICT=2 * CL + ENG + MATH",
                    "--formula",
                    "Econ=(CHIN + ENG) / 2 + MATH",
                    "--tie-breaker",
                    "PHY",
                    "--exclude-missing-order",
                    "--mode",
                    "strict_merit",
                    "--cap",
                    "5",
                    "--classes",
                    "Phy=1",
                    "--classes",
                    "Chem=1",
                    "--classes",
                    "Bio=1",
                    "--classes",
                    "Econ=1",
                    "--classes",
                    "BAFS=1",
                    "--classes",
                    "Geog=1",
                    "--classes",
                    "Hist=1",
                    "--classes",
                    "C.Hist=1",
                    "--classes",
                    "ICT=1",
                    "--out-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertTrue(summary["effective_order"]["is_customized"])
            self.assertEqual(summary["effective_order"]["tie_breaker"], "PHY")
            self.assertEqual(summary["effective_order"]["active_formulas"]["ICT"], "2 * CL + ENG + MATH")

            sc = summary["scenarios"][0]
            self.assertTrue(sc["formula_customized"])
            xlsx_path = out_dir / f"{sc['slug']}.xlsx"
            xlsx_bytes = xlsx_path.read_bytes()
            self.assertTrue(verify_xlsx_bytes(xlsx_bytes))
            sheets = dict(read_xlsx_sheets(xlsx_bytes))
            flat_summary = "\n".join(str(cell) for row in sheets["Summary"] for cell in row if cell is not None)
            self.assertIn("Marksheet Formula Rules (Custom)", flat_summary)
            self.assertIn("2 * CL + ENG + MATH", flat_summary)
            self.assertIn("(CHIN + ENG) / 2 + MATH", flat_summary)
            self.assertIn("PHY", flat_summary)

            # Invalid CLI formula exits cleanly with code 1
            bad_rc = cli.main(
                [
                    str(form_p),
                    "--order",
                    str(mm_p),
                    "--formula",
                    "ICT=__import__('os')",
                    "--out-dir",
                    str(td_p / "bad_out"),
                ]
            )
            self.assertEqual(bad_rc, 1)


if __name__ == "__main__":
    unittest.main()
