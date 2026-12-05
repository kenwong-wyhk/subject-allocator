"""Tests for multi-sheet .xlsx, UTF-8 BOM CSV, and ZIP bundle exports."""

from __future__ import annotations

import io
import unittest
import zipfile

from allocator.appeals import solve_appeals
from allocator.exporter import (
    build_comparison_csv_bytes,
    build_csv_zip_bytes,
    build_rosters_csv_bytes,
    build_stage2_audit_csv_bytes,
    build_stage2_changes_csv_bytes,
    build_stage2_csv_zip_bytes,
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    verify_xlsx_bytes,
)
from allocator.parsers import baseline_from_stage1_scenario, parse_round1_result, read_xlsx_sheets
from allocator.sample_data import load_sample_cohort
from allocator.solver import solve_scenarios


class TestExporter(unittest.TestCase):
    def test_xlsx_and_csv_zip_exports(self) -> None:
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        order = sample["order"]
        # Use a fast 30-student subset for quick unit test execution
        sub_students = cohort["students"][:30]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 15, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        res = solve_scenarios(sub_students, cohort["subjects"], cfg, order_data=order)
        sc = res["scenarios"][0]

        xlsx_bytes = build_xlsx_bytes(sc, cohort["subjects"], all_scenarios=res["scenarios"])
        sheet_counts = verify_xlsx_bytes(xlsx_bytes)
        sheet_names = [name for name, _ in sheet_counts]

        self.assertIn("Summary", sheet_names)
        self.assertIn("All Students", sheet_names)
        self.assertIn("X1 Rosters", sheet_names)
        self.assertIn("X2 Rosters", sheet_names)
        self.assertIn("X3 Rosters", sheet_names)
        self.assertIn("3A", sheet_names)

        # Round-trip parse with our own pure-Python xlsx reader
        parsed_sheets = dict(read_xlsx_sheets(xlsx_bytes))
        self.assertEqual(len(parsed_sheets["All Students"]), 31)  # header + 30 students
        self.assertTrue(any(ord(ch) > 127 for ch in str(parsed_sheets["All Students"][1][4])))

        # Verify External_Elective column and <Subj> (External) / 3rd (Ext) block labels
        all_header = parsed_sheets["All Students"][0]
        self.assertIn("External_Elective", all_header)
        ext_col_idx = all_header.index("External_Elective")
        ext_col_vals = [str(row[ext_col_idx] or "") for row in parsed_sheets["All Students"][1:]]
        self.assertTrue(any("(3rd)" in v for v in ext_col_vals))
        self.assertTrue(any("(4th)" in v for v in ext_col_vals))
        all_cells_flat = [str(c or "") for row in parsed_sheets["All Students"][1:] for c in row]
        self.assertTrue(any("(External)" in c for c in all_cells_flat))
        self.assertTrue(any(c == "3rd (Ext)" for c in all_cells_flat))

        # Verify Summary sheet includes in-school & external block breakdown
        summary_flat = [str(c or "") for row in parsed_sheets["Summary"] for c in row]
        self.assertTrue(any("in-school" in c and "external" in c for c in summary_flat))

        # CSV UTF-8 BOM checks
        stu_csv = build_students_csv_bytes(sc, cohort["subjects"])
        self.assertTrue(stu_csv.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"External_Elective", stu_csv)
        self.assertIn(b"(External)", stu_csv)
        self.assertIn(b"3rd (Ext)", stu_csv)
        ros_csv = build_rosters_csv_bytes(sc)
        self.assertTrue(ros_csv.startswith(b"\xef\xbb\xbf"))
        comp_csv = build_comparison_csv_bytes(res["scenarios"])
        self.assertTrue(comp_csv.startswith(b"\xef\xbb\xbf"))

        # ZIP bundle check
        zip_bytes = build_csv_zip_bytes(sc, cohort["subjects"], res["scenarios"])
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = zf.namelist()
            self.assertEqual(len(names), 3)
            self.assertIn("comparison_summary.csv", names)

    def test_export_with_unoffered_subject_shifted_ranks(self) -> None:
        sample = load_sample_cohort(include_order=False)
        cohort = sample["cohort"]
        sub_students = cohort["students"][:24]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "both",
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 0 if s == "VA" else 1,
                    "max_classes": 0 if s == "VA" else 1,
                    "max_class_size": 15,
                    "block_rule": "spread",
                    "allowed_blocks": [0, 1, 2],
                }
                for s in cohort["subjects"]
            ],
        }
        res = solve_scenarios(sub_students, cohort["subjects"], cfg)
        self.assertEqual(len(res["scenarios"]), 2)
        sc = res["scenarios"][0]
        xlsx_bytes = build_xlsx_bytes(sc, cohort["subjects"], all_scenarios=res["scenarios"])
        parsed_sheets = dict(read_xlsx_sheets(xlsx_bytes))
        header = parsed_sheets["All Students"][0]
        self.assertNotIn("VA", header)
        self.assertIn("Phy", header)
        self.assertIn("ICT", header)
        summary_flat = [str(c or "") for row in parsed_sheets["Summary"] for c in row]
        self.assertTrue(any("Unoffered Subjects Excluded" in c for c in summary_flat))
        self.assertTrue(any("Scoring Target" in c for c in summary_flat))
        comp_csv = build_comparison_csv_bytes(res["scenarios"]).decode("utf-8-sig")
        self.assertIn("Scoring_Target", comp_csv)
        self.assertIn("Penalty_Gt3", comp_csv)
        self.assertIn("Tail_Penalty_Units", comp_csv)
        self.assertIn("Multi_Miss_Students", comp_csv)
        self.assertIn("linear", comp_csv)
        self.assertIn("flat_top3_linear", comp_csv)

    def test_export_scoring_target_all_and_tail_penalty_roundtrip(self) -> None:
        sample = load_sample_cohort(include_order=False)
        cohort = sample["cohort"]
        sub_students = cohort["students"][:24]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "all",
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 1,
                    "max_classes": 1,
                    "max_class_size": 15,
                    "block_rule": "spread",
                    "allowed_blocks": [0, 1, 2],
                }
                for s in cohort["subjects"]
            ],
        }
        res = solve_scenarios(sub_students, cohort["subjects"], cfg)
        self.assertEqual(
            [s["scoring_target"] for s in res["scenarios"]],
            ["tail_penalty", "flat_top3_linear", "linear"],
        )
        tail_sc = res["scenarios"][0]
        xlsx_bytes = build_xlsx_bytes(tail_sc, cohort["subjects"], all_scenarios=res["scenarios"])
        self.assertTrue(verify_xlsx_bytes(xlsx_bytes))
        parsed_sheets = dict(read_xlsx_sheets(xlsx_bytes))
        stu_header = parsed_sheets["All Students"][0]
        self.assertIn("Miss_Count", stu_header)
        self.assertIn("Max_Miss_Depth", stu_header)

        summary_flat = [str(c or "") for row in parsed_sheets["Summary"] for c in row]
        self.assertTrue(any("Tail units:" in c for c in summary_flat))
        self.assertTrue(any("Primary Seats Granted" in c for c in summary_flat))
        self.assertTrue(any("Tail Units" in c for c in summary_flat))

        comp_csv = build_comparison_csv_bytes(res["scenarios"]).decode("utf-8-sig")
        for col in (
            "Miss_1_Seats",
            "Miss_2_Seats",
            "Miss_3_Plus_Seats",
            "Multi_Miss_Students",
            "Tail_Penalty_Units",
            "Worst_Miss",
            "Worst_Rank",
        ):
            self.assertIn(col, comp_csv)
        self.assertIn("tail_penalty", comp_csv)
        self.assertIn("flat_top3_linear", comp_csv)
        self.assertIn("linear", comp_csv)

        # Round-trip re-import ignores Miss_Count and Max_Miss_Depth summary columns
        reloaded = parse_round1_result(xlsx_bytes, "tail_export.xlsx")
        self.assertEqual(reloaded["total_students"], 24)
        self.assertEqual(reloaded["subjects"], cohort["subjects"])

    def test_export_custom_weights_xlsx_csv_and_zip(self) -> None:
        sample = load_sample_cohort(include_order=False)
        cohort = sample["cohort"]
        sub_students = cohort["students"][:24]
        weights = [10, 9, 8, 5, 1, -5, -15, -35, -75, -155]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "all",
            "rank_weights": weights,
            "custom_weights_shift_ext3": False,
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 1,
                    "max_classes": 1,
                    "max_class_size": 15,
                    "block_rule": "spread",
                    "allowed_blocks": [0, 1, 2],
                }
                for s in cohort["subjects"]
            ],
        }
        res = solve_scenarios(sub_students, cohort["subjects"], cfg)
        self.assertEqual(
            [s["scoring_target"] for s in res["scenarios"]],
            ["custom_weights", "tail_penalty", "flat_top3_linear", "linear"],
        )
        cw_sc = res["scenarios"][0]
        self.assertEqual(cw_sc["scoring_points"], cw_sc["custom_points"])
        self.assertEqual(cw_sc["rank_weights"], weights)
        self.assertFalse(cw_sc["custom_weights_shift_ext3"])

        xlsx_bytes = build_xlsx_bytes(cw_sc, cohort["subjects"], all_scenarios=res["scenarios"])
        self.assertTrue(verify_xlsx_bytes(xlsx_bytes))
        parsed_sheets = dict(read_xlsx_sheets(xlsx_bytes))
        summary_flat = "\n".join(str(c) for row in parsed_sheets["Summary"] for c in row if c is not None)
        self.assertIn("Custom Point Weights", summary_flat)
        self.assertIn("1st=10, 2nd=9, 3rd=8, 4th=5", summary_flat)
        self.assertIn("Ext-3rd backup shift: Off", summary_flat)
        self.assertIn("Custom Points", summary_flat)
        self.assertIn("Rank Weights", summary_flat)
        self.assertIn("Ext-3rd Shift", summary_flat)
        self.assertIn(f"Points: {cw_sc['custom_points']}/{cw_sc['custom_points_max']}", summary_flat)

        # Round-trip re-import remains compatible
        reloaded = parse_round1_result(xlsx_bytes, "custom_export.xlsx")
        self.assertEqual(reloaded["total_students"], 24)
        self.assertEqual(reloaded["subjects"], cohort["subjects"])

        # CSV & ZIP bundle include custom weights metadata columns
        zip_bytes = build_csv_zip_bytes(cw_sc, cohort["subjects"], res["scenarios"])
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            comp_csv = zf.read("comparison_summary.csv").decode("utf-8-sig")
        for col in ("Custom_Points", "Custom_Points_Max", "Rank_Weights", "Custom_Weights_Shift_Ext3"):
            self.assertIn(col, comp_csv)
        self.assertIn("custom_weights", comp_csv)
        self.assertIn("10, 9, 8, 5, 1, -5, -15, -35, -75, -155", comp_csv)
        self.assertIn(",false,", comp_csv)

    def test_stage2_xlsx_and_csv_zip_exports(self) -> None:
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        order = sample["order"]
        sub_students = cohort["students"][:28]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 14, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        r1 = solve_scenarios(sub_students, cohort["subjects"], cfg, order_data=order)
        sc = r1["scenarios"][0]
        bl = baseline_from_stage1_scenario(sc, order_data=order, cohort_data=cohort)

        # Pick 2 synthetic appeals from the solved baseline
        appeals = []
        for st in bl["students"][:2]:
            held = [a["subject"] for a in st["round1_assignments"] if not a["is_external"]]
            add_s = next(s for s in bl["subjects"] if s not in held)
            appeals.append({"student_id": st["id_str"], "drop_subject": held[-1], "add_subject": add_s, "note": "Export test"})

        res2 = solve_appeals(bl, appeals, block_swap_mode="allow_block_swaps", appeal_priority_mode="max_appeals")

        xlsx_bytes = build_stage2_xlsx_bytes(res2)
        sheet_counts = verify_xlsx_bytes(xlsx_bytes)
        sheet_names = [n for n, _ in sheet_counts]

        self.assertIn("Appeal_Summary", sheet_names)
        self.assertIn("Appeal_Audit", sheet_names)
        self.assertIn("Timetable_Changes", sheet_names)
        self.assertIn("All_Students_Final", sheet_names)
        self.assertIn("Block_Rosters_Final", sheet_names)
        self.assertIn("3A", sheet_names)

        # Round-trip re-parse All_Students_Final as a fresh Round 1 baseline
        reloaded = parse_round1_result(xlsx_bytes, "Stage2_Appeals.xlsx")
        self.assertEqual(reloaded["total_students"], 28)
        self.assertEqual(reloaded["block_names"], ["X1", "X2", "X3"])

        # CSV UTF-8 BOM & ZIP archive checks
        aud_csv = build_stage2_audit_csv_bytes(res2)
        self.assertTrue(aud_csv.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"Appeal_ID", aud_csv)
        chg_csv = build_stage2_changes_csv_bytes(res2)
        self.assertTrue(chg_csv.startswith(b"\xef\xbb\xbf"))
        self.assertIn(b"Change_Type", chg_csv)

        zip_bytes = build_stage2_csv_zip_bytes(res2)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            names = set(zf.namelist())
            self.assertEqual(
                names,
                {
                    "appeal_audit.csv",
                    "timetable_changes.csv",
                    "class_enrollment.csv",
                    "all_students_final.csv",
                    "block_rosters_final.csv",
                },
            )


if __name__ == "__main__":
    unittest.main()
