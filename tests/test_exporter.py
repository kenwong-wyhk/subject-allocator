"""Tests for multi-sheet .xlsx, UTF-8 BOM CSV, and ZIP bundle exports."""

from __future__ import annotations

import io
import re
import unittest
import zipfile

from allocator.appeals import solve_appeals
from allocator.exporter import (
    build_comparison_csv_bytes,
    build_csv_zip_bytes,
    build_next_year_roster_data,
    build_rosters_csv_bytes,
    build_stage2_audit_csv_bytes,
    build_stage2_changes_csv_bytes,
    build_stage2_csv_zip_bytes,
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    export_next_year_roster_xlsx,
    export_next_year_roster_zip,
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

    def _assert_clean_roster_privacy(
        self,
        xlsx_bytes: bytes,
        zip_bytes: bytes,
        *,
        sentinel_tokens: tuple[str, ...] = (),
    ) -> tuple[dict[str, list[list[object]]], dict[str, str]]:
        """Strictly verify zero ranks, merit orders, exam scores, formulas, or appeal notes leak."""
        ordinal_re = re.compile(r"\b(?:1st|2nd|3rd|[4-9]th|10th)\b", re.IGNORECASE)
        forbidden_header_tokens = (
            "rank",
            "order",
            "merit",
            "score",
            "cutoff",
            "cut-off",
            "choice",
            "math_status",
            "topk",
            "top3",
            "miss_count",
            "max_miss",
            "change_status",
            "formula",
            "priority",
            "envy",
            "preference",
            "appeal_id",
        )
        sheets = dict(read_xlsx_sheets(xlsx_bytes))
        for sname, rows in sheets.items():
            hdr = rows[7] if sname == "Overview" and len(rows) > 7 else (rows[0] if rows else [])
            for col in hdr:
                cl = str(col or "").strip().lower()
                for bad in forbidden_header_tokens:
                    self.assertNotIn(bad, cl, f"Forbidden column '{col}' in sheet '{sname}'")
            for r_idx, row in enumerate(rows, start=1):
                for cell in row:
                    txt = str(cell or "")
                    self.assertIsNone(
                        ordinal_re.search(txt),
                        f"Ordinal rank token leaked in sheet '{sname}' row {r_idx}: {txt!r}",
                    )
                    self.assertNotIn("M1>M2", txt, f"Math backup choice leaked in '{sname}'")
                    self.assertNotIn("M2>M1", txt, f"Math backup choice leaked in '{sname}'")
                    for tok in sentinel_tokens:
                        self.assertNotIn(tok, txt, f"Sentinel '{tok}' leaked in sheet '{sname}' row {r_idx}")

        csv_texts: dict[str, str] = {}
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            for name in zf.namelist():
                raw = zf.read(name)
                self.assertTrue(raw.startswith(b"\xef\xbb\xbf"), f"Missing UTF-8 BOM in {name}")
                txt = raw.decode("utf-8-sig")
                csv_texts[name] = txt
                first_line = txt.splitlines()[0].lower() if txt.splitlines() else ""
                for bad in forbidden_header_tokens:
                    self.assertNotIn(bad, first_line, f"Forbidden CSV header '{bad}' in {name}: {first_line}")
                self.assertIsNone(ordinal_re.search(txt), f"Ordinal rank token leaked in {name}")
                self.assertNotIn("M1>M2", txt, f"Math backup choice leaked in {name}")
                self.assertNotIn("M2>M1", txt, f"Math backup choice leaked in {name}")
                for tok in sentinel_tokens:
                    self.assertNotIn(tok, txt, f"Sentinel '{tok}' leaked in {name}")
        return sheets, csv_texts

    def test_next_year_roster_pack_final_and_round1_privacy_clean(self) -> None:
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        order = sample["order"]
        sub_students = [dict(st) for st in cohort["students"][:28]]
        # Assign distinct M1/M2 preferences including backup expressions and a sentinel custom email
        math_choices = ["M1", "M2", "M1>M2", "M2>M1", ""]
        for i, st in enumerate(sub_students):
            st["math_module_choice"] = math_choices[i % len(math_choices)]
            st["math_module"] = st["math_module_choice"]
        custom_email_sid = sub_students[0]["id_str"]
        email_map = {custom_email_sid: "custom.student@wahyan.edu.hk"}

        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "m1_cap": 10,
            "m2_cap": 10,
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 0 if s == "VA" else 1,
                    "max_classes": 0 if s == "VA" else 1,
                    "max_class_size": 16,
                    "block_rule": "spread",
                    "allowed_blocks": [0, 1, 2],
                }
                for s in cohort["subjects"]
            ],
        }
        r1 = solve_scenarios(sub_students, cohort["subjects"], cfg, order_data=order)
        sc = r1["scenarios"][0]
        # Inject distinctive sentinel exam marks to verify zero mark leakage
        sc["students"][0]["assignments"][0]["merit_raw"] = 98.73
        sc["students"][0]["math_raw_score"] = 94.61
        sc["students"][1]["assignments"][0]["merit_raw"] = 71.49

        bl = baseline_from_stage1_scenario(sc, order_data=order, cohort_data=cohort)
        held = [a["subject"] for a in bl["students"][0]["round1_assignments"] if not a["is_external"]]
        add_s = next(s for s in bl["subjects"] if s not in held)
        appeals = [
            {
                "student_id": bl["students"][0]["id_str"],
                "drop_subject": held[-1],
                "add_subject": add_s,
                "note": "SECRET_APPEAL_NOTE_XYZ",
            }
        ]
        res2 = solve_appeals(bl, appeals, block_swap_mode="allow_block_swaps", appeal_priority_mode="max_appeals")
        res2["students"][0]["assignments"][0]["merit_raw"] = 98.73
        res2["students"][0]["math_raw_score"] = 94.61
        # Simulate a student who appealed to drop a subject for generic External 3rd
        res2["students"][2]["external_3rd"] = ["External 3rd"]
        res2["students"][2]["external_elective"] = "External (3rd)"
        res2["students"][2]["assignments"][-1] = {
            "block": "X3",
            "subject": "External 3rd (External)",
            "is_external": True,
            "rank": 0,
            "rank_ordinal": "3rd (Ext)",
        }

        sentinels = ("98.73", "94.61", "71.49", "SECRET_APPEAL_NOTE_XYZ", "4*CL")

        # 1. Stage 4 Final export (.xlsx + .zip)
        final_xlsx = export_next_year_roster_xlsx(res2, email_map=email_map, school_year="2026-2027")
        final_zip = export_next_year_roster_zip(res2, email_map=email_map, school_year="2026-2027")
        self.assertTrue(verify_xlsx_bytes(final_xlsx))
        sheets, csvs = self._assert_clean_roster_privacy(final_xlsx, final_zip, sentinel_tokens=sentinels)

        self.assertIn("Overview", sheets)
        self.assertIn("Master_Student_List", sheets)
        self.assertIn("Ext Math - M1", sheets)
        self.assertIn("Ext Math - M2", sheets)
        self.assertTrue(any(n.startswith("X1 - ") for n in sheets))
        self.assertTrue(any(n.startswith("X2 - ") for n in sheets))
        self.assertTrue(any(n.startswith("X3 - ") for n in sheets))
        self.assertTrue(any("Free_External" in n for n in sheets))

        master = sheets["Master_Student_List"]
        self.assertEqual(
            master[0],
            ["Class", "#", "ID", "Name", "姓名", "Email", "X1", "X2", "X3", "Mathematics_Module", "External"],
        )
        self.assertEqual(len(master), 29)  # header + 28 students
        email_col = [str(r[5]) for r in master[1:]]
        self.assertIn("custom.student@wahyan.edu.hk", email_col)
        self.assertTrue(all("@wahyan.edu.hk" in e for e in email_col))

        # Verify ZIP layout and teaching group seat totals match students * blocks
        self.assertIn("overview.csv", csvs)
        self.assertIn("master_student_list.csv", csvs)
        self.assertIn("teaching_groups/Ext_Math_M1.csv", csvs)
        self.assertIn("teaching_groups/Ext_Math_M2.csv", csvs)
        self.assertTrue(any(n.startswith("teaching_groups/X") and "Free_External" in n for n in csvs))

        roster_data = build_next_year_roster_data(res2, email_map=email_map, school_year="2026-2027")
        block_seats = sum(len(g["students"]) for g in roster_data["groups"] if g["block"] in ("X1", "X2", "X3"))
        self.assertEqual(block_seats, 28 * 3)
        self.assertEqual(roster_data["source_label"], "Final result")

        # 2. Stage 2 Round 1 fallback (0 appeals)
        r1_xlsx = export_next_year_roster_xlsx(sc, email_map=email_map, school_year="2026-2027")
        r1_zip = export_next_year_roster_zip(sc, email_map=email_map, school_year="2026-2027")
        self.assertTrue(verify_xlsx_bytes(r1_xlsx))
        r1_sheets, _ = self._assert_clean_roster_privacy(r1_xlsx, r1_zip, sentinel_tokens=sentinels)
        ov_flat = "\n".join(str(c) for row in r1_sheets["Overview"] for c in row if c is not None)
        self.assertIn("Round 1 result (no appeals)", ov_flat)
        self.assertEqual(len(r1_sheets["Master_Student_List"]), 29)

        # 3. Reloaded saved Round 1 baseline fallback
        reloaded = parse_round1_result(build_xlsx_bytes(sc, cohort["subjects"]), "saved_r1.xlsx")
        bl_xlsx = export_next_year_roster_xlsx(reloaded, email_map=email_map, school_year="2026-2027")
        bl_zip = export_next_year_roster_zip(reloaded, email_map=email_map, school_year="2026-2027")
        self.assertTrue(verify_xlsx_bytes(bl_xlsx))
        bl_sheets, _ = self._assert_clean_roster_privacy(bl_xlsx, bl_zip, sentinel_tokens=sentinels)
        self.assertEqual(len(bl_sheets["Master_Student_List"]), 29)


if __name__ == "__main__":
    unittest.main()
