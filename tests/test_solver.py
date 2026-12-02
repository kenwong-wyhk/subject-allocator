"""Tests for Mode 1 (Cohort Satisfaction + tie-break), Mode 2 (Strict Merit Priority),
multi-block configurations, and exact reproduction on Form A .numbers."""

from __future__ import annotations

import unittest
from pathlib import Path

from allocator.parsers import parse_allocation_order, parse_student_choices
from allocator.sample_data import load_sample_cohort
from allocator.solver import solve_scenarios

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
            # Verify no duplicate subjects per student and no class over capacity
            for st in sc["students"]:
                subjs = [a["subject"] for a in st["assignments"]]
                self.assertEqual(len(set(subjs)), 3)
            for bn, entries in sc["blocks"].items():
                self.assertEqual(sum(e["enrolled"] for e in entries), cohort["total_students"])
                for e in entries:
                    self.assertLessEqual(e["enrolled"], e["cap"])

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
            self.assertEqual(len({a["subject"] for a in st["assignments"]}), 4)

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

    @unittest.skipUnless(FORM_A_PATH.is_file(), "Real Form A .numbers file not present on this machine")
    def test_exact_reproduction_form_a_numbers(self) -> None:
        parsed = parse_student_choices(FORM_A_PATH.read_bytes(), FORM_A_PATH.name)
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "subjects_config": parsed["suggested_config"],
        }
        res = solve_scenarios(parsed["students"], parsed["subjects"], cfg)
        by_slug = {sc["slug"]: sc for sc in res["scenarios"]}

        # VA=0 Option A: 393/426 top-3, 109/142 full top-3
        va0_a = by_slug["va0_max_topk"]
        self.assertEqual(va0_a["topk_seats"], 393)
        self.assertEqual(va0_a["full_topk_students"], 109)

        # VA=1 Option A: 399/426 top-3, 115/142 full top-3
        va1_a = by_slug["va1_max_topk"]
        self.assertEqual(va1_a["topk_seats"], 399)
        self.assertEqual(va1_a["full_topk_students"], 115)

        # VA=0 Option B: 392/426 top-3, 0 in 6th+
        va0_b = by_slug["va0_min_worst"]
        self.assertEqual(va0_b["topk_seats"], 392)
        self.assertEqual(va0_b["rank_k3_plus_seats"], 0)

        # VA=1 Option B: 398/426 top-3, 114/142 full top-3, 0 in 6th+, 1 in 5th
        va1_b = by_slug["va1_min_worst"]
        self.assertEqual(va1_b["topk_seats"], 398)
        self.assertEqual(va1_b["full_topk_students"], 114)
        self.assertEqual(va1_b["rank_k3_plus_seats"], 0)
        self.assertEqual(va1_b["rank_k2_seats"], 1)


if __name__ == "__main__":
    unittest.main()
