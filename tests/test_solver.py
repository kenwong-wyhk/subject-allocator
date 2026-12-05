"""Tests for Mode 1 (Cohort Satisfaction + tie-break), Mode 2 (Strict Merit Priority),
multi-block configurations, and exact reproduction on Form A .numbers."""

from __future__ import annotations

import unittest
from pathlib import Path

from allocator.parsers import parse_allocation_order, parse_student_choices
from allocator.sample_data import load_sample_cohort
from allocator.solver import (
    build_layout_tuples,
    fast_conflict_lower_bound,
    shift_ranks_for_offered_subjects,
    solve_layout_exact,
    solve_scenarios,
    subset_cost_flat_top3_linear,
    subset_cost_linear,
    subset_cost_tail_penalty,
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

        res_tail = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "tail_penalty", "subjects_config": base_subjs},
        )
        self.assertEqual(len(res_tail["scenarios"]), 1)
        self.assertEqual(res_tail["scenarios"][0]["scoring_target"], "tail_penalty")
        self.assertIsNone(res_tail["scenarios"][0]["scoring_points"])

        res_all = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "all", "subjects_config": base_subjs},
        )
        self.assertEqual(
            [s["scoring_target"] for s in res_all["scenarios"]],
            ["tail_penalty", "flat_top3_linear", "linear"],
        )

        # Mode 2 (strict_merit) selects matching target for all / tail_penalty / flat_top3_linear / linear
        for req_t, exp_t in [
            ("all", "tail_penalty"),
            ("tail_penalty", "tail_penalty"),
            ("flat_top3_linear", "flat_top3_linear"),
            ("linear", "linear"),
        ]:
            res_m2 = solve_scenarios(
                cohort["students"],
                cohort["subjects"],
                {"block_names": ["X1", "X2", "X3"], "allocation_mode": "strict_merit", "scoring_target": req_t, "subjects_config": base_subjs},
            )
            self.assertEqual(res_m2["scenarios"][0]["scoring_target"], exp_t)

    def test_subset_cost_tail_penalty_formula_and_k_target(self) -> None:
        # Ranks 1..11 (indices 0..10)
        ranks = list(range(1, 12))
        # Zero misses for k_target=3 -> 0 tail units + sum(1,2,3)=6
        self.assertEqual(subset_cost_tail_penalty(ranks, (0, 1, 2), 3), 6)
        # Single miss depths d = 1..8 against k_target=3 -> 4 ** min(6, d - 1)
        expected_units = {1: 1, 2: 4, 3: 16, 4: 64, 5: 256, 6: 1024, 7: 4096, 8: 4096}
        for d, units in expected_units.items():
            s_idx = 3 + d - 1  # rank = 3 + d
            self.assertEqual(
                subset_cost_tail_penalty(ranks, (0, 1, s_idx), 3),
                10_000 * units + (1 + 2 + (3 + d)),
            )
        # Multi-miss concentration: two d=1 misses on one student (1+1+2 = 4 units) vs two students (1+1 = 2 units)
        dup_ranks = [1, 4, 4]
        one_stu_double = subset_cost_tail_penalty(dup_ranks, (0, 1, 2), 3) // 10_000
        two_stu_single = 2 * (subset_cost_tail_penalty([1, 2, 4], (0, 1, 2), 3) // 10_000)
        self.assertEqual(one_stu_double, 4)
        self.assertEqual(two_stu_single, 2)
        # External-3rd (k_target=2) with None slot: 3rd is +1 miss (1 unit), 4th is +2 tail (4 units)
        self.assertEqual(subset_cost_tail_penalty(ranks, (0, 1, None), 2), 3)
        self.assertEqual(subset_cost_tail_penalty(ranks, (0, 2, None), 2), 10_000 * 1 + 4)
        self.assertEqual(subset_cost_tail_penalty(ranks, (0, 3, None), 2), 10_000 * 4 + 5)

    def test_external_3rd_top2_primary_threshold_kpis_and_lower_bound(self) -> None:
        # Force an External-3rd student (k_i=2) to receive 1st + 3rd (+1 miss) and another to receive 1st + 4th (+2 tail),
        # while a regular student (k_i=3) receives 1st + 2nd + 3rd (0 misses).
        csv_bytes = (
            "Class,#,ID,Name,姓名,A,B,C,D,E,Music\n"
            '3A,1,1,Reg,甲,1st,2nd,3rd,4th,5th,\n'
            '3A,2,2,ExtMiss1,乙,1st,2nd,3rd,4th,5th,"Yes, Music as a 3rd elective"\n'
            '3A,3,3,ExtTail2,丙,1st,2nd,3rd,4th,5th,"Yes, Music as a 3rd elective"\n'
        ).encode("utf-8")
        cohort = parse_student_choices(csv_bytes, "ext_top2.csv")
        # Fixed blocks: X1 has A(cap 3), X2 has B(cap 1) + D(cap 2), X3 has C(cap 2) + E(cap 2)
        subjs_cfg = [
            {"subject": "A", "min_classes": 1, "max_classes": 1, "max_class_size": 3, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "B", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [1]},
            {"subject": "C", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "D", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [1]},
            {"subject": "E", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [2]},
        ]
        # Only 1 seat in B (2nd) and 2 seats in C (3rd), total seats needed = 3 + 2 + 2 = 7.
        # Every valid assignment puts Reg in (A, ?, ?), and forces one B, two C, one D across the 4 remaining seats.
        res = solve_scenarios(
            cohort["students"],
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "all", "subjects_config": subjs_cfg},
        )
        self.assertEqual([s["scoring_target"] for s in res["scenarios"]], ["tail_penalty", "flat_top3_linear", "linear"])
        for sc in res["scenarios"]:
            # All 3 get A(1st)=3 primary; B(2nd)=1 primary; C(3rd) only counts as primary for Reg (k_i=3), NOT for Ext (k_i=2)!
            # Check exact per-student KPI consistency on every scenario
            self.assertEqual(sc["total_seats"], 7)
            self.assertEqual(sc["topk_seats"], sum(st["topk_hits"] for st in sc["students"]))
            self.assertEqual(sc["flat_top_points_max"], 3 * 3 + 2 * 4 + 2 * 4)  # m=5: k=3->3, k=2->4
            for st in sc["students"]:
                k_i = st["required_electives"]
                assigned_rs = [a["rank"] for a in st["assignments"] if not a["is_external"]]
                self.assertEqual(st["topk_hits"], sum(1 for r in assigned_rs if r <= k_i))
                self.assertEqual(st["miss_count"], sum(1 for r in assigned_rs if r > k_i))
                self.assertEqual(st["max_miss_depth"], max((r - k_i for r in assigned_rs if r > k_i), default=0))
            # Tail penalty avoids giving Ext a 4th choice (d=2, 4 units):
            # Optimal for tail_penalty: Reg gets (A=1, C=3, D=4 -> d=1, tu=1), Ext1 gets (A=1, B=2 -> tu=0), Ext2 gets (A=1, C=3 -> d=1, tu=1) => total tu=2!
            if sc["scoring_target"] == "tail_penalty":
                self.assertEqual(sc["tail_penalty_units"], 2)
                self.assertEqual(sc["miss_1_seats"], 2)
                self.assertEqual(sc["miss_2_seats"], 0)
                self.assertEqual(sc["topk_seats"], 5)  # Reg: 2 (1st,3rd), Ext1: 2 (1st,2nd), Ext2: 1 (1st only; 3rd is +1 miss!)
                self.assertEqual(sc["full_topk_students"], 1)
                self.assertEqual(len(sc["tail_cases"]), 0)

        # Also force an External-3rd student directly into 4th choice (k_i=2 -> d=2 tail_cases!)
        csv_tail = (
            "Class,#,ID,Name,姓名,A,B,C,D,Music\n"
            '3A,1,1,ExtForced,甲,1st,2nd,3rd,4th,"Yes, Music as a 3rd elective"\n'
        ).encode("utf-8")
        coh_t2 = parse_student_choices(csv_tail, "ext_tail.csv")
        # Put A, B, C ALL in block 0, D in block 1 -> ExtForced (k_i=2) MUST pick A(1st) in X1 and D(4th) in X2!
        forced_cfg = [
            {"subject": "A", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "B", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "C", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "D", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [1]},
        ]
        res_t2 = solve_scenarios(
            coh_t2["students"],
            coh_t2["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "tail_penalty", "subjects_config": forced_cfg},
        )
        sc_t2 = res_t2["scenarios"][0]
        self.assertEqual(sc_t2["topk_seats"], 1)
        self.assertEqual(sc_t2["full_topk_students"], 0)
        self.assertEqual(sc_t2["miss_2_seats"], 1)
        self.assertEqual(sc_t2["penalty_gt_k"], 2)
        self.assertEqual(sc_t2["tail_penalty_units"], 4)
        self.assertEqual(sc_t2["worst_miss"], 2)
        self.assertEqual(sc_t2["worst_rank"], 4)
        self.assertEqual(len(sc_t2["tail_cases"]), 1)
        self.assertEqual(sc_t2["tail_cases"][0]["id_str"], "1")

        # Verify fast_conflict_lower_bound is an exact lower bound of build_layout_tuples for mixed k_i in {2, 3}
        layout = [[(0, 1)], [(1, 1), (3, 1)], [(2, 1), (4, 1)]]
        for fn in (subset_cost_tail_penalty, subset_cost_flat_top3_linear, subset_cost_linear):
            clb = fast_conflict_lower_bound(cohort["students"], layout, fn)
            _, _, stu_opts = build_layout_tuples(cohort["students"], layout, [3, 1, 2, 2, 2], fn)
            exact_unconstrained = sum(min(opt[0] for opt in opts) for opts in stu_opts)
            self.assertEqual(clb, exact_unconstrained)

    def test_tail_penalty_eliminates_deep_backup_and_multi_miss(self) -> None:
        # Proof 1: Deep backup (5th choice) elimination vs both linear and flat_top3_linear.
        # X1: P(cap 4), Z(cap 1); X2: Q(cap 4); X3: C1(1), C2(1), C3(1), C4(1).
        # Direct jump: Stu4->C1(3), Stu1->C4(5, d=2), Stu2->C2(3), Stu3->C3(3) => excess=2, sum=26, tail_units=4.
        # 3-step spread: Stu4->C1(3), Stu1->C2(4, d=1), Stu2->C3(4, d=1), Stu3->C4(4, d=1) => excess=3, sum=27, tail_units=3.
        csv_deep = (
            "Class,#,ID,Name,姓名,P,Q,C1,C2,C3,C4,Z\n"
            "3A,1,1,Stu1,甲,1st,2nd,3rd,4th,6th,5th,7th\n"
            "3A,2,2,Stu2,乙,1st,2nd,6th,3rd,4th,7th,5th\n"
            "3A,3,3,Stu3,丙,1st,2nd,6th,7th,3rd,4th,5th\n"
            "3A,4,4,Stu4,丁,1st,2nd,3rd,5th,6th,7th,4th\n"
        ).encode("utf-8")
        coh_deep = parse_student_choices(csv_deep, "deep_tail.csv")
        deep_cfg = [
            {"subject": "P", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "Q", "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [1]},
            {"subject": "C1", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "C2", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "C3", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "C4", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "Z", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [0]},
        ]
        res_deep = solve_scenarios(
            coh_deep["students"],
            coh_deep["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "all", "subjects_config": deep_cfg},
        )
        by_t = {s["scoring_target"]: s for s in res_deep["scenarios"]}
        self.assertEqual(by_t["linear"]["worst_rank"], 5)
        self.assertEqual(by_t["linear"]["miss_2_seats"], 1)
        self.assertEqual(by_t["flat_top3_linear"]["worst_rank"], 5)
        self.assertEqual(by_t["flat_top3_linear"]["miss_2_seats"], 1)
        self.assertEqual(by_t["tail_penalty"]["worst_rank"], 4)
        self.assertEqual(by_t["tail_penalty"]["miss_2_seats"], 0)
        self.assertEqual(by_t["tail_penalty"]["miss_1_seats"], 3)
        self.assertEqual(by_t["tail_penalty"]["tail_penalty_units"], 3)

        # Proof 2: Multi-miss concentration elimination vs both linear and flat_top3_linear.
        # 2 students, 3 blocks: X1={A1(1), A2(1)}, X2={B1(1), B2(1)}, X3={C1(2), C2(1)}.
        #   Concentrated (Stu1: A2=4,B2=5,C1=1; Stu2: A1=1,B1=2,C1=3): sum=16, excess=3, tu=7, multi_miss=1
        #   Spread A     (Stu1: A1=3,B2=5,C1=1; Stu2: A2=4,B1=2,C1=3): sum=18, excess=3, tu=5, multi_miss=0
        #   Spread B     (Stu1: A2=4,B1=2,C1=1; Stu2: A1=1,B2=6,C1=3): sum=17, excess=4, tu=17, multi_miss=0
        csv_multi = (
            "Class,#,ID,Name,姓名,A1,A2,B1,B2,C1,C2\n"
            "3A,1,1,Stu1,甲,3rd,4th,2nd,5th,1st,6th\n"
            "3A,2,2,Stu2,乙,1st,4th,2nd,6th,3rd,5th\n"
        ).encode("utf-8")
        coh_m = parse_student_choices(csv_multi, "multi_miss.csv")
        multi_cfg = [
            {"subject": "A1", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "A2", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [0]},
            {"subject": "B1", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [1]},
            {"subject": "B2", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [1]},
            {"subject": "C1", "min_classes": 1, "max_classes": 1, "max_class_size": 2, "block_rule": "spread", "allowed_blocks": [2]},
            {"subject": "C2", "min_classes": 1, "max_classes": 1, "max_class_size": 1, "block_rule": "spread", "allowed_blocks": [2]},
        ]
        res_m = solve_scenarios(
            coh_m["students"],
            coh_m["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "all", "subjects_config": multi_cfg},
        )
        by_m = {s["scoring_target"]: s for s in res_m["scenarios"]}
        self.assertEqual(by_m["linear"]["multi_miss_students"], 1)
        self.assertEqual(by_m["flat_top3_linear"]["multi_miss_students"], 1)
        self.assertEqual(by_m["tail_penalty"]["multi_miss_students"], 0)
        self.assertEqual(by_m["tail_penalty"]["tail_penalty_units"], 5)
        self.assertEqual(len(by_m["linear"]["tail_cases"]), 1)

    @unittest.skipUnless(FORM_A_PATH.is_file(), "Real Form A .numbers file not present on this machine")
    def test_exact_reproduction_form_a_numbers(self) -> None:
        parsed = parse_student_choices(FORM_A_PATH.read_bytes(), FORM_A_PATH.name)
        self.assertEqual(parsed["total_students"], 142)
        self.assertEqual(parsed["reduced_load_students"], 8)
        self.assertEqual(parsed["extra_elective_students"], 9)
        self.assertEqual(parsed["required_in_school_seats"], 418)

        # VA=0 (M_offered=9, shifted 1..9 ranks) with scoring_target="both" (API compatibility)
        va0_subjs_cfg = [
            {**c, "min_classes": 0, "max_classes": 0} if c["subject"] == "VA" else c
            for c in parsed["suggested_config"]
        ]
        cfg_both = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "both",
            "subjects_config": va0_subjs_cfg,
        }
        res_both = solve_scenarios(parsed["students"], parsed["subjects"], cfg_both)
        self.assertEqual([sc["scoring_target"] for sc in res_both["scenarios"]], ["linear", "flat_top3_linear"])

        # And scoring_target="all" returns ["tail_penalty", "flat_top3_linear", "linear"]
        cfg_all = {**cfg_both, "scoring_target": "all"}
        res = solve_scenarios(parsed["students"], parsed["subjects"], cfg_all)
        self.assertEqual(
            [sc["scoring_target"] for sc in res["scenarios"]],
            ["tail_penalty", "flat_top3_linear", "linear"],
        )
        by_target = {sc["scoring_target"]: sc for sc in res["scenarios"]}

        # Linear: global optimum 8540026 (rank_sum=854, penalty_gt_k=26 including 2 External-3rd 3rd-choice misses)
        lin = by_target["linear"]
        self.assertEqual(lin["m_offered"], 9)
        self.assertEqual(lin["excluded_subjects"], ["VA"])
        self.assertTrue(lin["ranks_shifted"])
        self.assertEqual(lin["total_seats"], 418)
        self.assertEqual(lin["exact_opt"], 8540026)
        self.assertEqual(lin["total_rank_sum"], 854)
        self.assertEqual(lin["top3_seats"], 394)
        self.assertEqual(lin["topk_seats"], 392)
        self.assertEqual(lin["full_topk_students"], 116)
        self.assertEqual(lin["penalty_gt3"], 24)
        self.assertEqual(lin["penalty_gt_k"], 26)
        self.assertEqual(lin["miss_1_seats"], 26)
        self.assertEqual(lin["miss_2_seats"] + lin["miss_3_plus_seats"], 0)
        self.assertEqual(lin["multi_miss_students"], 0)
        self.assertEqual(lin["tail_penalty_units"], 26)
        self.assertEqual(lin["worst_miss"], 1)
        self.assertEqual(lin["worst_rank"], 4)
        self.assertEqual(lin["rank_counts"].get("1"), 142)
        self.assertEqual(lin["rank_counts"].get("2"), 140)
        self.assertEqual(lin["rank_counts"].get("3"), 112)
        self.assertEqual(lin["rank_counts"].get("4"), 24)
        self.assertEqual(sorted(len(entries) for entries in lin["blocks"].values()), [5, 5, 5])
        for st in lin["students"]:
            self.assertEqual(len(st["all_ranks"]), 9)
            self.assertEqual(set(st["all_ranks"]), {"1st", "2nd", "3rd", "4th", "5th", "6th", "7th", "8th", "9th"})

        # Top choices (flat_top3_linear) & Tail penalty both achieve exact global optimum 240856
        # (24 single +1 misses, 0 +2+ tail, 0 multi-miss, primary_seats=394/418, rank_sum=856)
        for tkey in ("tail_penalty", "flat_top3_linear"):
            sc = by_target[tkey]
            self.assertEqual(sc["m_offered"], 9)
            self.assertEqual(sc["excluded_subjects"], ["VA"])
            self.assertTrue(sc["ranks_shifted"])
            self.assertEqual(sc["total_seats"], 418)
            self.assertEqual(sc["exact_opt"], 240856)
            self.assertEqual(sc["penalty_gt_k"], 24)
            self.assertEqual(sc["total_rank_sum"], 856)
            self.assertEqual(sc["topk_seats"], 394)
            self.assertEqual(sc["full_topk_students"], 118)
            self.assertEqual(sc["miss_1_seats"], 24)
            self.assertEqual(sc["miss_2_seats"] + sc["miss_3_plus_seats"], 0)
            self.assertEqual(sc["multi_miss_students"], 0)
            self.assertEqual(sc["tail_penalty_units"], 24)
            self.assertEqual(sc["worst_miss"], 1)
            self.assertEqual(sc["worst_rank"], 4)
            self.assertEqual(sc["flat_top_points"], 2918)
            self.assertEqual(sc["flat_top_points_max"], 2942)
            self.assertEqual(sorted(len(entries) for entries in sc["blocks"].values()), [5, 5, 5])
            ext3_rows = [st for st in sc["students"] if st["required_electives"] == 2]
            self.assertEqual(len(ext3_rows), 8)
            for st in ext3_rows:
                in_rs = [a["rank"] for a in st["assignments"] if not a["is_external"]]
                self.assertEqual(st["topk_hits"], sum(1 for r in in_rs if r <= 2))
        self.assertIsNone(by_target["tail_penalty"]["scoring_points"])
        self.assertEqual(by_target["flat_top3_linear"]["scoring_points"], 2918)

        # Directly verify the reference 5-5-5 layout achieves all three exact global optima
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
        tail_obj, tail_asgn, _, _, _, _ = solve_layout_exact(
            shifted_stu, ref_layout, [32] * 9, subset_cost_tail_penalty, max_nodes=40
        )
        self.assertIsNotNone(tail_asgn)
        self.assertEqual(tail_obj[0], 240856)
        lin_obj, lin_asgn, _, _, _, _ = solve_layout_exact(
            shifted_stu, ref_layout, [32] * 9, subset_cost_linear, max_nodes=40
        )
        self.assertIsNotNone(lin_asgn)
        self.assertEqual(lin_obj[0], 8540026)
        flat_obj, flat_asgn, _, _, _, _ = solve_layout_exact(
            shifted_stu, ref_layout, [32] * 9, subset_cost_flat_top3_linear, max_nodes=40
        )
        self.assertIsNotNone(flat_asgn)
        self.assertEqual(flat_obj[0], 240856)


if __name__ == "__main__":
    unittest.main()
