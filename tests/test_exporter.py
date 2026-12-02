"""Tests for multi-sheet .xlsx, UTF-8 BOM CSV, and ZIP bundle exports."""

from __future__ import annotations

import io
import unittest
import zipfile

from allocator.exporter import (
    build_comparison_csv_bytes,
    build_csv_zip_bytes,
    build_rosters_csv_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    verify_xlsx_bytes,
)
from allocator.parsers import read_xlsx_sheets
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
        self.assertIn("linear", comp_csv)
        self.assertIn("flat_top3_linear", comp_csv)


if __name__ == "__main__":
    unittest.main()
