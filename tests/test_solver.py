"""Tests for Mode 1 (Cohort Satisfaction + tie-break), Mode 2 (Strict Merit Priority),
multi-block configurations, and exact reproduction on Form A .numbers."""

from __future__ import annotations

import unittest
from pathlib import Path

from allocator.parsers import parse_allocation_order, parse_student_choices
from allocator.sample_data import load_sample_cohort
from allocator.solver import (
    shift_ranks_for_offered_subjects,
    solve_layout_exact,
    solve_scenarios,
    subset_cost_flat_top3_linear,
    subset_cost_linear,
)

FORM_A_PATH = Path(
    "/Users/teacher/Library/CloudStorage/GoogleDrive-kenwong@wahyan.edu.hk"
    "/My Drive/2627/Subject Selection/Form A - Mock Subject Selection (Responses).numbers"
)


class TestSolver(unittest.TestCase):
    def test_mode1_tie_break_respects_allocation_order(self) -> None:
        # 4 students all want Phy (1st) and Chem (2nd), Bio (3rd), Econ (4th).
        # 2 blocks (X1, X2), Phy cap=2 (1 class in X1), Chem cap=4, Bio cap=4, Econ cap=4.
        # Only 2 of the 4 students can get Phy; allocation order must pick students #1 and #2!
        csv_choices = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ\n"
            "3A,1,1,Stu1,甲,1st,2nd,3rd,4th\n"
            "3A,2,2,Stu2,乙,1st,2nd,3rd,4th\n"
            "3A,3,3,Stu3,丙,1st,2nd,3rd,4th\n"
            "3A,4,4,Stu4,丁,1st,2nd,3rd,4th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(csv_choices, "tie.csv")
        # Give Stu3 and Stu4 highest priority in Phy (ranks 1 and 2)
        order_csv = (
            "ID,Phy,Chem,Bio,Econ\n"
            "1,4,1,1,1\n"
            "2,3,2,2,2\n"
            "3,1,3,3,3\n"
            "4,2,4,4,4\n"
        ).encode("utf-8")
        order = parse_allocation_order(order_csv, "ord.csv", cohort["students"], cohort["subjects"])
        cfg = {
            "block_names": ["X1", "X2"],
            "allocation_mode": "cohort_satisfaction",
            "include_option_b": False,
            "subjects_config": [
                {"subject": "Phy", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [0, 1]},
                {"subject": "Chem", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1]},
                {"subject": "Bio", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1]},
                {"subject": "Econ", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1]},
            ],
        }
        res = solve_scenarios(cohort["students"], cohort["subjects"], cfg, order_data=order)
        sc = res["scenarios"][0]
        phy_ids = sorted(
            st["id_str"]
            for st in sc["students"]
            if any(a["subject"] == "Phy" for a in st["assignments"])
        )
        self.assertEqual(phy_ids, ["3", "4"])
        self.assertEqual(sc["justified_envy_count"], 0)

    def test_mode2_strict_merit_zero_justified_envy(self) -> None:
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        order = sample["order"]
        # Sample cohort has both k_i = 2 (external 3rd) and k_i = 3 students
        self.assertGreater(cohort["reduced_load_students"], 0)
        self.assertGreater(cohort["extra_elective_students"], 0)
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "subjects_config": cohort["suggested_config"],
        }
        res = solve_scenarios(cohort["students"], cohort["subjects"], cfg, order_data=order)
        self.assertGreaterEqual(len(res["scenarios"]), 1)
        for sc in res["scenarios"]:
            self.assertEqual(sc["justified_envy_count"], 0)
            self.assertEqual(len(sc["students"]), cohort["total_students"])
            self.assertEqual(sc["total_seats"], cohort["required_in_school_seats"])
            # Verify no duplicate subjects per student, exact in-school count, and no class over capacity
            for st in sc["students"]:
                in_school = [a["subject"] for a in st["assignments"] if not a["is_external"]]
                ext_slots = [a for a in st["assignments"] if a["is_external"]]
                self.assertEqual(len(set(in_school)), st["required_electives"])
                self.assertEqual(len(in_school) + len(ext_slots), 3)
            for bn, entries in sc["blocks"].items():
                ext_cnt = sc["block_external_counts"][bn]
                self.assertEqual(sum(e["enrolled"] for e in entries) + ext_cnt, cohort["total_students"])
                for e in entries:
                    self.assertLessEqual(e["enrolled"], e["cap"])

    def test_exhaustive_global_proof_option(self) -> None:
        # Small cohort with mixed k_i = 2 and k_i = 3 students; verify exhaustive=True certifies global optimum
        csv_bytes = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,BAFS,Music\n"
            '3A,1,1,Stu1,甲,1st,2nd,3rd,4th,5th,\n'
            '3A,2,2,Stu2,乙,1st,2nd,3rd,4th,5th,\n'
            '3A,3,3,Stu3,丙,2nd,1st,3rd,4th,5th,"Yes, Music as a 3rd elective"\n'
            '3A,4,4,Stu4,丁,3rd,2nd,1st,4th,5th,\n'
            '3A,5,5,Stu5,戊,4th,3rd,1st,2nd,5th,\n'
            '3A,6,6,Stu6,己,5th,4th,2nd,1st,3rd,"Yes, Music as a 4th elective"\n'
        ).encode("utf-8")
        cohort = parse_student_choices(csv_bytes, "small_ext.csv")
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "include_option_b": False,
            "exhaustive": True,
            "subjects_config": [
                {"subject": "Phy", "min_classes": 2, "max_classes": 2, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
                {"subject": "Chem", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
                {"subject": "Bio", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
                {"subject": "Econ", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
                {"subject": "BAFS", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            ],
        }
        res = solve_scenarios(cohort["students"], cohort["subjects"], cfg)
        sc = res["scenarios"][0]
        self.assertIn("Certified global optimum", sc["optimality_note"])
        self.assertEqual(sc["total_seats"], 17)
        stu3 = next(s for s in sc["students"] if s["id_str"] == "3")
        self.assertEqual(stu3["required_electives"], 2)
        self.assertEqual(stu3["external_elective"], "Music (3rd)")
        ext_blocks = [a for a in stu3["assignments"] if a["is_external"]]
        self.assertEqual(len(ext_blocks), 1)
        self.assertEqual(ext_blocks[0]["subject"], "Music (External)")
        self.assertEqual(ext_blocks[0]["rank_ordinal"], "3rd (Ext)")

    def test_four_blocks_and_any_block_rule(self) -> None:
        sample = load_sample_cohort(include_order=False)
        cohort = sample["cohort"]
        # Use a smaller 40-student slice for fast 4-block verification
        small_students = cohort["students"][:40]
        subjs = cohort["subjects"][:6]
        # Re-normalize ranks 1..6 for the 6 subjects
        trimmed_students = []
        for st in small_students:
            sub_r = [(st["ranks"][i], i) for i in range(6)]
            sub_r.sort()
            new_r = [0] * 6
            for pos, (_, idx) in enumerate(sub_r, start=1):
                new_r[idx] = pos
            trimmed_students.append({**st, "ranks": new_r})

        cfg = {
            "block_names": ["B1", "B2", "B3", "B4"],
            "allocation_mode": "cohort_satisfaction",
            "include_option_b": False,
            "subjects_config": [
                {"subject": subjs[0], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "spread", "allowed_blocks": [0, 1, 2, 3]},
                {"subject": subjs[1], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "any", "allowed_blocks": [0, 1]},
                {"subject": subjs[2], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "spread", "allowed_blocks": [0, 1, 2, 3]},
                {"subject": subjs[3], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "spread", "allowed_blocks": [0, 1, 2, 3]},
                {"subject": subjs[4], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "spread", "allowed_blocks": [0, 1, 2, 3]},
                {"subject": subjs[5], "min_classes": 2, "max_classes": 2, "max_class_size": 20, "block_rule": "spread", "allowed_blocks": [0, 1, 2, 3]},
            ],
        }
        res = solve_scenarios(trimmed_students, subjs, cfg)
        sc = res["scenarios"][0]
        self.assertEqual(sc["n_blocks"], 4)
        self.assertEqual(sc["n_students"], 40)
        for st in sc["students"]:
            in_school = [a["subject"] for a in st["assignments"] if not a["is_external"]]
            self.assertEqual(len(set(in_school)), st["required_electives"])
            self.assertEqual(len(st["assignments"]), 4)

    def test_infeasible_capacity_raises_clear_error(self) -> None:
        sample = load_sample_cohort(include_order=False)
        cohort = sample["cohort"]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 5, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        with self.assertRaises(ValueError) as ctx:
            solve_scenarios(cohort["students"], cohort["subjects"], cfg)
        self.assertIn("infeasible", str(ctx.exception).lower())

    def test_unoffered_subject_rank_shift_single_and_multiple(self) -> None:
        # 5 subjects: Phy, Chem, Bio, Econ, VA
        # Drop VA (0 classes) -> remaining 4 subjects form contiguous 1..4 ranks per student
        # Drop both Bio and VA (0 classes) -> remaining 3 subjects form contiguous 1..3 ranks per student
        csv_bytes = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,VA\n"
            "3A,1,1,Stu1,甲,2nd,3rd,4th,5th,1st\n"
            "3A,2,2,Stu2,乙,1st,5th,2nd,4th,3rd\n"
            "3A,3,3,Stu3,丙,1st,2nd,3rd,4th,5th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(csv_bytes, "shift.csv")

        # Drop 1 subject (VA=0)
        s1, off1, excl1, _ = shift_ranks_for_offered_subjects(
            cohort["students"], cohort["subjects"], (1, 1, 1, 1, 0)
        )
        self.assertEqual(off1, ["Phy", "Chem", "Bio", "Econ"])
        self.assertEqual(excl1, ["VA"])
        # Stu1 had VA=1st -> Phy..Econ shift from 2,3,4,5 to 1,2,3,4
        self.assertEqual(s1[0]["ranks"], [1, 2, 3, 4])
        # Stu2 had VA=3rd -> 1,2 stay 1,2; 4,5 shift to 3,4
        self.assertEqual(s1[1]["ranks"], [1, 4, 2, 3])
        # Stu3 had VA=5th -> 1..4 unchanged
        self.assertEqual(s1[2]["ranks"], [1, 2, 3, 4])

        # Drop 2 subjects (Bio=0, VA=0)
        s2, off2, excl2, _ = shift_ranks_for_offered_subjects(
            cohort["students"], cohort["subjects"], (1, 1, 0, 1, 0)
        )
        self.assertEqual(off2, ["Phy", "Chem", "Econ"])
        self.assertEqual(excl2, ["Bio", "VA"])
        self.assertEqual(s2[0]["ranks"], [1, 2, 3])
        self.assertEqual(s2[1]["ranks"], [1, 3, 2])
        self.assertEqual(s2[2]["ranks"], [1, 2, 3])

        # Keep all subjects (>=1 class) -> unchanged
        s_all, off_all, excl_all, _ = shift_ranks_for_offered_subjects(
            cohort["students"], cohort["subjects"], (1, 1, 1, 1, 1)
        )
        self.assertEqual(off_all, cohort["subjects"])
        self.assertEqual(excl_all, [])
        self.assertEqual(s_all[0]["ranks"], [2, 3, 4, 5, 1])

    def test_scoring_targets_linear_vs_flat_top3_linear_synthetic(self) -> None:
        # 6 students, 3 blocks, 6 subjects (drop last subject VA=0 -> 5 offered subjects)
        # Verify single-target selection ("linear", "flat_top3_linear") and side-by-side ("both")
        csv_bytes = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,BAFS,VA\n"
            "3A,1,1,Stu1,甲,2nd,3rd,4th,5th,6th,1st\n"
            "3A,2,2,Stu2,乙,1st,2nd,3rd,4th,5th,6th\n"
            "3A,3,3,Stu3,丙,1st,2nd,4th,3rd,5th,6th\n"
            "3A,4,4,Stu4,丁,1st,3rd,2nd,4th,5th,6th\n"
            "3A,5,5,Stu5,戊,2nd,1st,3rd,5th,4th,6th\n"
            "3A,6,6,Stu6,己,3rd,2nd,1st,4th,5th,6th\n"
        ).encode("utf-8")
        cohort = parse_student_choices(csv_bytes, "targets.csv")
        base_subjs = [
            {"subject": "Phy", "min_classes": 2, "max_classes": 2, "max_class_size": 3, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Chem", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Bio", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Econ", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "BAFS", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "VA", "min_classes": 0, "max_classes": 0, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
        ]

        res_both = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "both", "subjects_config": base_subjs},
        )
        self.assertEqual([s["scoring_target"] for s in res_both["scenarios"]], ["linear", "flat_top3_linear"])
        for sc in res_both["scenarios"]:
            self.assertEqual(sc["m_offered"], 5)
            self.assertEqual(sc["excluded_subjects"], ["VA"])
            self.assertTrue(sc["ranks_shifted"])
            # Stu1 had VA=1st, so after shifting, Stu1's shifted ranks for Phy..BAFS are 1st..5th
            stu1 = next(st for st in sc["students"] if st["id_str"] == "1")
            self.assertEqual(stu1["all_ranks"], ["1st", "2nd", "3rd", "4th", "5th"])

        res_lin = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "linear", "subjects_config": base_subjs},
        )
        self.assertEqual(len(res_lin["scenarios"]), 1)
        self.assertEqual(res_lin["scenarios"][0]["scoring_target"], "linear")

        res_flat = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "flat_top3_linear", "subjects_config": base_subjs},
        )
        self.assertEqual(len(res_flat["scenarios"]), 1)
        self.assertEqual(res_flat["scenarios"][0]["scoring_target"], "flat_top3_linear")

    @unittest.skipUnless(FORM_A_PATH.is_file(), "Real Form A .numbers file not present on this machine")
    def test_exact_reproduction_form_a_numbers(self) -> None:
        parsed = parse_student_choices(FORM_A_PATH.read_bytes(), FORM_A_PATH.name)
        self.assertEqual(parsed["total_students"], 142)
        self.assertEqual(parsed["reduced_load_students"], 8)
        self.assertEqual(parsed["extra_elective_students"], 9)
        self.assertEqual(parsed["required_in_school_seats"], 418)

        # VA=0 (M_offered=9, shifted 1..9 ranks) with both scoring targets
        va0_subjs_cfg = [
            {**c, "min_classes": 0, "max_classes": 0} if c["subject"] == "VA" else c
            for c in parsed["suggested_config"]
        ]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "both",
            "subjects_config": va0_subjs_cfg,
        }
        res = solve_scenarios(parsed["students"], parsed["subjects"], cfg)
        by_target = {sc["scoring_target"]: sc for sc in res["scenarios"]}
        self.assertEqual(set(by_target.keys()), {"linear", "flat_top3_linear"})

        # Linear across all ranks: total_rank_sum == 854, top3_seats == 394 (1st: 142, 2nd: 140, 3rd: 112, 4th: 24, 5th+: 0)
        lin = by_target["linear"]
        self.assertEqual(lin["m_offered"], 9)
        self.assertEqual(lin["excluded_subjects"], ["VA"])
        self.assertTrue(lin["ranks_shifted"])
        self.assertEqual(lin["total_seats"], 418)
        self.assertEqual(lin["total_rank_sum"], 854)
        self.assertEqual(lin["top3_seats"], 394)
        self.assertEqual(lin["topk_seats"], 394)
        self.assertEqual(lin["rank_counts"].get("1"), 142)
        self.assertEqual(lin["rank_counts"].get("2"), 140)
        self.assertEqual(lin["rank_counts"].get("3"), 112)
        self.assertEqual(lin["rank_counts"].get("4"), 24)
        self.assertEqual(lin["rank_k2_seats"] + lin["rank_k3_plus_seats"], 0)
        self.assertEqual(sorted(len(entries) for entries in lin["blocks"].values()), [5, 5, 5])
        for st in lin["students"]:
            self.assertEqual(len(st["all_ranks"]), 9)
            self.assertEqual(set(st["all_ranks"]), {"1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th"})

        # Flat Top-3 + Linear Tail: penalty_gt3 == 22, total_rank_sum == 856, top3_seats == 396 (1st: 140, 2nd: 140, 3rd: 116, 4th: 22, 5th+: 0)
        flat = by_target["flat_top3_linear"]
        self.assertEqual(flat["m_offered"], 9)
        self.assertEqual(flat["excluded_subjects"], ["VA"])
        self.assertTrue(flat["ranks_shifted"])
        self.assertEqual(flat["total_seats"], 418)
        self.assertEqual(flat["penalty_gt3"], 22)
        self.assertEqual(flat["total_rank_sum"], 856)
        self.assertEqual(flat["top3_seats"], 396)
        self.assertEqual(flat["topk_seats"], 396)
        self.assertEqual(flat["rank_counts"].get("1"), 140)
        self.assertEqual(flat["rank_counts"].get("2"), 140)
        self.assertEqual(flat["rank_counts"].get("3"), 116)
        self.assertEqual(flat["rank_counts"].get("4"), 22)
        self.assertEqual(flat["rank_k2_seats"] + flat["rank_k3_plus_seats"], 0)
        self.assertEqual(sorted(len(entries) for entries in flat["blocks"].values()), [5, 5, 5])

        # Also directly verify the reference 5-5-5 layout achieves both exact optima
        counts_va0 = [c["min_classes"] for c in va0_subjs_cfg]
        shifted_stu, off_subjs, _, _ = shift_ranks_for_offered_subjects(
            parsed["students"], parsed["subjects"], counts_va0
        )
        s2i = {s: i for i, s in enumerate(off_subjs)}
        ref_layout = [
            [(s2i[s], 1) for s in ["Phy", "Chem", "Bio", "Econ", "C.Hist"]],
            [(s2i[s], 1) for s in ["Phy", "Chem", "Bio", "Geog", "ICT"]],
            [(s2i[s], 1) for s in ["Phy", "Chem", "Econ", "BAFS", "Hist"]],
        ]
        lin_obj, lin_asgn, lin_opts, _, _, _ = solve_layout_exact(
            shifted_stu, ref_layout, [32] * 9, subset_cost_linear, max_nodes=40
        )
        self.assertIsNotNone(lin_asgn)
        self.assertEqual(lin_obj[0], 8540024)
        flat_obj, flat_asgn, flat_opts, _, _, _ = solve_layout_exact(
            shifted_stu, ref_layout, [32] * 9, subset_cost_flat_top3_linear, max_nodes=40
        )
        self.assertIsNotNone(flat_asgn)
        self.assertEqual(flat_obj[0], 220856)


if __name__ == "__main__":
    unittest.main()
