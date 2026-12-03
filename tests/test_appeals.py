"""Comprehensive tests for Stage 2 Post-First-Round Subject Appeal (Drop & Add) workflow.

All tests use strictly synthetic data (zero real student PII).
"""

from __future__ import annotations

import io
import tempfile
import unittest
import zipfile
from pathlib import Path

import cli
from allocator.appeals import AppealConflictError, solve_appeals
from allocator.exporter import (
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    verify_xlsx_bytes,
)
from allocator.parsers import (
    ADD_EXTERNAL_3RD,
    DROP_NONE,
    attach_choices_to_baseline,
    attach_order_to_baseline,
    baseline_from_stage1_scenario,
    parse_allocation_order,
    parse_appeals,
    parse_round1_result,
    parse_student_choices,
)
from allocator.sample_data import load_sample_cohort, load_sample_stage2_appeals
from allocator.solver import solve_scenarios
from tests.test_parsers import _make_shared_strings_xlsx


def _make_baseline(
    block_names: list[str],
    subjects: list[str],
    block_classes: list[tuple[str, str, int]],
    students_spec: list[tuple[str, str, int, str, list[str | None], list[int] | None]],
    order_data: dict | None = None,
) -> dict:
    """Compact synthetic baseline builder for exact algorithmic unit tests."""
    blk_to_idx = {bn: idx for idx, bn in enumerate(block_names)}
    subj_to_idx = {s: idx for idx, s in enumerate(subjects)}
    enr_counts: dict[tuple[str, str], int] = {}
    students_out = []
    classes: list[str] = []
    class_counts: dict[str, int] = {}

    for cls_name, sid, num, name, slots, ranks in students_spec:
        if cls_name not in class_counts:
            classes.append(cls_name)
            class_counts[cls_name] = 0
        class_counts[cls_name] += 1
        r1_asgns = []
        ext_3rd = []
        for bn, s_val in zip(block_names, slots):
            if s_val is None:
                ext_3rd.append("Music")
                r1_asgns.append(
                    {
                        "block": bn,
                        "subject": "Music (External)",
                        "is_external": True,
                        "external_subject": "Music",
                        "rank": None,
                        "rank_ordinal": "3rd (Ext)",
                        "merit_rank": None,
                        "merit_raw": None,
                    }
                )
            else:
                enr_counts[(bn, s_val)] = enr_counts.get((bn, s_val), 0) + 1
                rk = ranks[subj_to_idx[s_val]] if ranks is not None else None
                r1_asgns.append(
                    {
                        "block": bn,
                        "subject": s_val,
                        "is_external": False,
                        "external_subject": None,
                        "rank": rk,
                        "rank_ordinal": f"{rk}th" if rk else "",
                        "merit_rank": None,
                        "merit_raw": None,
                    }
                )
        req_k = sum(1 for s_val in slots if s_val is not None)
        students_out.append(
            {
                "class": cls_name,
                "num": num,
                "id": int(sid) if sid.isdigit() else sid,
                "id_str": sid,
                "name": name,
                "chi_name": "",
                "required_electives": req_k,
                "external_3rd": ext_3rd,
                "external_4th": [],
                "external_elective": ", ".join(f"{e} (3rd)" for e in ext_3rd),
                "round1_assignments": r1_asgns,
                "ranks": ranks,
            }
        )

    bc_list = []
    subj_caps = {}
    for bn, s_name, cap in block_classes:
        bc_list.append(
            {
                "block": bn,
                "block_idx": blk_to_idx[bn],
                "subject": s_name,
                "sections": 1,
                "per_section_cap": cap,
                "cap": cap,
                "enrolled": enr_counts.get((bn, s_name), 0),
                "section_labels": [s_name],
                "cutoff_rank": None,
                "cutoff_raw": None,
            }
        )
        subj_caps[s_name] = cap

    baseline = {
        "source": "synthetic",
        "filename": "synthetic.xlsx",
        "scenario_label": "Synthetic Baseline",
        "block_names": block_names,
        "n_blocks": len(block_names),
        "subjects": subjects,
        "excluded_subjects": [],
        "ranks_shifted": False,
        "has_preference_ranks": all(st["ranks"] is not None for st in students_out),
        "has_external_electives": any(st["required_electives"] < len(block_names) for st in students_out),
        "reduced_load_students": sum(1 for st in students_out if st["required_electives"] < len(block_names)),
        "extra_elective_students": 0,
        "total_students": len(students_out),
        "classes": classes,
        "class_counts": class_counts,
        "block_classes": bc_list,
        "subject_caps": subj_caps,
        "subject_cutoffs": {},
        "students": students_out,
        "merit_active": False,
        "merit_value_type": None,
        "order": None,
        "warnings": [],
    }
    if order_data is not None:
        attach_order_to_baseline(baseline, order_data)
    return baseline


class TestStage2Appeals(unittest.TestCase):
    def test_reload_webapp_xlsx_and_csv_preserves_external_3rd_and_shifted_ranks(self) -> None:
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        order = sample["order"]
        sub_students = cohort["students"][:32]
        # Exclude VA (0 classes) so ranks shift 1..9
        subjs_cfg = [
            {
                "subject": s,
                "min_classes": 0 if s == "VA" else 1,
                "max_classes": 0 if s == "VA" else 1,
                "max_class_size": 16,
                "block_rule": "spread",
                "allowed_blocks": [0, 1, 2],
            }
            for s in cohort["subjects"]
        ]
        res = solve_scenarios(
            sub_students,
            cohort["subjects"],
            {"block_names": ["X1", "X2", "X3"], "allocation_mode": "cohort_satisfaction", "scoring_target": "linear", "subjects_config": subjs_cfg},
            order_data=order,
        )
        sc = res["scenarios"][0]

        # 1. Live baseline from Stage 1 scenario
        live_bl = baseline_from_stage1_scenario(sc, order_data=order, cohort_data=cohort)
        self.assertEqual(live_bl["total_students"], 32)
        self.assertEqual(live_bl["subjects"], sc["offered_subjects"])
        self.assertTrue(live_bl["merit_active"])
        self.assertTrue(live_bl["has_preference_ranks"])
        self.assertGreater(live_bl["reduced_load_students"], 0)

        # 2. Reload web-app .xlsx export
        xlsx_bytes = build_xlsx_bytes(sc, cohort["subjects"], all_scenarios=res["scenarios"])
        xlsx_bl = parse_round1_result(xlsx_bytes, "Subject_Allocation_linear.xlsx")
        self.assertEqual(xlsx_bl["total_students"], 32)
        self.assertEqual(xlsx_bl["block_names"], ["X1", "X2", "X3"])
        self.assertEqual(xlsx_bl["subjects"], sc["offered_subjects"])
        self.assertTrue(xlsx_bl["has_preference_ranks"])
        self.assertEqual(xlsx_bl["reduced_load_students"], live_bl["reduced_load_students"])
        self.assertEqual(xlsx_bl["extra_elective_students"], live_bl["extra_elective_students"])
        # Verify caps reconstructed from Summary sheet (16)
        for bc in xlsx_bl["block_classes"]:
            self.assertEqual(bc["cap"], 16)

        # 3. Reload students.csv export
        csv_bytes = build_students_csv_bytes(sc, cohort["subjects"])
        csv_bl = parse_round1_result(csv_bytes, "linear_students.csv", default_cap=16)
        self.assertEqual(csv_bl["total_students"], 32)
        self.assertEqual(csv_bl["reduced_load_students"], live_bl["reduced_load_students"])
        self.assertTrue(csv_bl["has_preference_ranks"])

    def test_reload_form_a_style_xlsx_and_four_block_csv(self) -> None:
        # Synthetic Form A-style workbook with All_Students, Summary, Block_Rosters, Free (Music), In_School_Seats
        summary_rows = [
            ["Synthetic Round 1 Summary"],
            [],
            ["Block", "Subject", "Enrolled", "Cap"],
            ["X1", "Phy", 2, 2],
            ["X1", "Hist", 1, 2],
            ["X2", "Chem", 2, 2],
            ["X2", "Econ", 2, 2],
            ["X3", "Bio", 2, 2],
            ["X3", "ICT", 1, 2],
        ]
        all_stu_rows = [
            ["Class", "#", "ID", "Name", "姓名", "External_Elective", "In_School_Seats", "X1_Subject", "X1_Rank", "X2_Subject", "X2_Rank", "X3_Subject", "X3_Rank"],
            ["3W", 1, 9001, "Alpha One", "甲一", "", 3, "Phy", "1st", "Chem", "2nd", "Bio", "3rd"],
            ["3W", 2, 9002, "Beta Two", "乙二", "Music (3rd)", 2, "Free (Music)", "—", "Econ", "1st", "Bio", "2nd"],
            ["3Y", 1, 9003, "Gamma Three", "丙三", "PE (4th)", 3, "Phy", "2nd", "Econ", "1st", "ICT", "3rd"],
            ["3Y", 2, 9004, "Delta Four", "丁四", "", 3, "Hist", "4th", "Chem", "1st", "Free (ERS)", "Ext"],
        ]
        roster_rows = [
            ["Block", "Subject", "Class_Size", "Cap", "Class", "#", "ID", "Name", "姓名", "Preference_Rank"],
            ["X1", "Phy", 2, 2, "3W", 1, 9001, "Alpha One", "甲一", "1st"],
        ]
        xlsx_bytes = _make_shared_strings_xlsx(
            [("Summary", summary_rows), ("All_Students", all_stu_rows), ("Block_Rosters", roster_rows)]
        )
        bl = parse_round1_result(xlsx_bytes, "FormA_Round1_Synthetic.xlsx")
        self.assertEqual(bl["total_students"], 4)
        self.assertEqual(bl["block_names"], ["X1", "X2", "X3"])
        self.assertEqual(bl["reduced_load_students"], 2)
        self.assertEqual(bl["extra_elective_students"], 1)
        self.assertFalse(bl["has_preference_ranks"])

        beta = next(s for s in bl["students"] if s["id_str"] == "9002")
        self.assertEqual(beta["required_electives"], 2)
        self.assertTrue(beta["round1_assignments"][0]["is_external"])
        self.assertEqual(beta["round1_assignments"][0]["external_subject"], "Music")
        self.assertEqual(beta["external_3rd"], ["Music"])

        delta = next(s for s in bl["students"] if s["id_str"] == "9004")
        self.assertEqual(delta["required_electives"], 2)
        self.assertTrue(delta["round1_assignments"][2]["is_external"])
        self.assertEqual(delta["external_3rd"], ["ERS"])

        # Attach original choices with an extra excluded subject (VA) -> shifted 1..6 ranks
        choices_csv = (
            "Class,#,ID,Name,姓名,Phy,Chem,Bio,Econ,Hist,ICT,VA\n"
            "3W,1,9001,Alpha One,甲一,2nd,3rd,4th,5th,6th,7th,1st\n"
            "3W,2,9002,Beta Two,乙二,4th,5th,2nd,1st,6th,3rd,7th\n"
            "3Y,1,9003,Gamma Three,丙三,2nd,4th,5th,1st,6th,3rd,7th\n"
            "3Y,2,9004,Delta Four,丁四,5th,1st,3rd,2nd,4th,6th,7th\n"
        ).encode("utf-8")
        choices = parse_student_choices(choices_csv, "orig_choices.csv")
        attach_choices_to_baseline(bl, choices)
        self.assertTrue(bl["has_preference_ranks"])
        self.assertEqual(bl["excluded_subjects"], ["VA"])
        self.assertTrue(bl["ranks_shifted"])
        alpha = next(s for s in bl["students"] if s["id_str"] == "9001")
        # Alpha had VA=1st so remaining 6 subjects shift up to 1..6!
        self.assertEqual(sorted(alpha["ranks"]), [1, 2, 3, 4, 5, 6])

        # Also test 4-block arbitrary block names (B1..B4) CSV reload
        csv_4blk = (
            "Class,#,ID,Name,B1_Subject,B1_Rank,B2_Subject,B2_Rank,B3_Subject,B3_Rank,B4_Subject,B4_Rank\n"
            "4A,1,501,Stu1,Phy,1st,Chem,2nd,Bio,3rd,Econ,4th\n"
            "4A,2,502,Stu2,Chem,1st,Bio,2nd,Econ,3rd,Free (Music),Ext\n"
        ).encode("utf-8")
        bl4 = parse_round1_result(csv_4blk, "four_blocks.csv", default_cap=20)
        self.assertEqual(bl4["block_names"], ["B1", "B2", "B3", "B4"])
        self.assertEqual(bl4["n_blocks"], 4)
        self.assertEqual(bl4["reduced_load_students"], 1)

    def test_parse_appeals_csv_xlsx_and_strict_validation_errors(self) -> None:
        bl = _make_baseline(
            block_names=["X1", "X2", "X3"],
            subjects=["Phy", "Chem", "Bio", "Econ", "Hist"],
            block_classes=[
                ("X1", "Phy", 2), ("X1", "Hist", 2),
                ("X2", "Chem", 2), ("X2", "Econ", 2),
                ("X3", "Bio", 2), ("X3", "Econ", 2),
            ],
            students_spec=[
                ("3A", "101", 1, "Alice Chan", ["Phy", "Chem", "Bio"], [1, 2, 3, 4, 5]),
                ("3A", "102", 2, "Bob Wong", ["Hist", "Econ", None], [3, 4, 5, 1, 2]),
            ],
        )

        # Mix valid rows (ID, Class/#, unique Name, Drop 2/Add 2, Backup, special sentinels) + invalid rows
        appeals_tsv = (
            "ID\tClass\t#\tName\tDrop_Subject\tAdd_Subject\tBackup_Add\tDrop 2\tAdd 2\tOverride\tReason\n"
            "101\t\t\t\tBio\tEcon\tHist\t\t\tAuto\tPrefer commerce\n"
            "\t3A\t2\t\tNone (add 3rd in-school)\tPhy\t\t\t\tForce Approve\tDrop external 3rd\n"
            "\t\t\tAlice Chan\tPhy\tExternal 3rd (free block)\t\t\t\tForce Reject\tTesting reject\n"
            "999\t\t\tUnknown Kid\tPhy\tEcon\t\t\t\tAuto\tBad ID\n"
            "101\t\t\t\tHist\tEcon\t\t\t\tAuto\tDoes not hold Hist\n"
            "101\t\t\t\tBio\tPhy\t\t\t\tAuto\tAlready holds Phy\n"
            "101\t\t\t\tBio\tVA\t\t\t\tAuto\tUnoffered subject\n"
            "101\t\t\t\tNone\tEcon\t\t\t\tAuto\tNo free block to drop\n"
        ).encode("utf-8")

        parsed = parse_appeals(appeals_tsv, "appeals.tsv", bl)
        val = parsed["validation"]
        self.assertEqual(val["valid_count"], 3)
        self.assertEqual(val["error_count"], 5)
        self.assertFalse(val["valid"])
        err_msgs = " | ".join(e["message"] for e in val["errors"])
        self.assertIn("Unknown student", err_msgs)
        self.assertIn("does not hold 'Hist'", err_msgs)
        self.assertIn("already holds 'Phy'", err_msgs)
        self.assertIn("not offered", err_msgs)
        self.assertIn("no free/external-3rd block", err_msgs)

        # Check normalized valid rows
        ap0, ap1, ap2 = parsed["appeals"]
        self.assertEqual((ap0["student_id"], ap0["drop_subject"], ap0["add_subject"], ap0["backup_add"]), ("101", "Bio", "Econ", "Hist"))
        self.assertEqual((ap1["student_id"], ap1["drop_subject"], ap1["add_subject"], ap1["override"]), ("102", DROP_NONE, "Phy", "force_approve"))
        self.assertEqual((ap2["student_id"], ap2["drop_subject"], ap2["add_subject"], ap2["override"]), ("101", "Phy", ADD_EXTERNAL_3RD, "force_reject"))

        # Also verify .xlsx appeal workbook parsing
        xlsx_appeals = _make_shared_strings_xlsx(
            [
                (
                    "Appeals",
                    [
                        ["ID", "Drop 1", "Add 1", "Drop 2", "Add 2", "Decision", "Note"],
                        [101, "Phy", "Econ", "Bio", "Hist", "Auto", "Double switch"],
                    ],
                )
            ]
        )
        parsed_x = parse_appeals(xlsx_appeals, "appeals.xlsx", bl)
        self.assertTrue(parsed_x["validation"]["valid"])
        self.assertEqual(parsed_x["appeals"][0]["drop_subject_2"], "Bio")
        self.assertEqual(parsed_x["appeals"][0]["add_subject_2"], "Hist")

    def test_full_capacity_three_way_cyclic_swap_chain(self) -> None:
        # 6 students across 3 blocks; Phy, Chem, Bio in X1 are ALL at 100% capacity (2/2 each)!
        # 3 bystanders hold Phy, Chem, Bio (must never lose their subjects).
        # 3 appellants form a 3-way cyclic swap: S1(Phy->Chem), S2(Chem->Bio), S3(Bio->Phy).
        bl = _make_baseline(
            block_names=["X1", "X2", "X3"],
            subjects=["Phy", "Chem", "Bio", "Econ", "Geog"],
            block_classes=[
                ("X1", "Phy", 2),
                ("X1", "Chem", 2),
                ("X1", "Bio", 2),
                ("X2", "Econ", 6),
                ("X3", "Geog", 6),
            ],
            students_spec=[
                ("3A", "1", 1, "App1", ["Phy", "Econ", "Geog"], [4, 1, 5, 2, 3]),
                ("3A", "2", 2, "App2", ["Chem", "Econ", "Geog"], [5, 4, 1, 2, 3]),
                ("3A", "3", 3, "App3", ["Bio", "Econ", "Geog"], [1, 5, 4, 2, 3]),
                ("3B", "4", 1, "Keep1", ["Phy", "Econ", "Geog"], [1, 4, 5, 2, 3]),
                ("3B", "5", 2, "Keep2", ["Chem", "Econ", "Geog"], [4, 1, 5, 2, 3]),
                ("3B", "6", 3, "Keep3", ["Bio", "Econ", "Geog"], [5, 4, 1, 2, 3]),
            ],
        )
        appeals = [
            {"student_id": "1", "drop_subject": "Phy", "add_subject": "Chem"},
            {"student_id": "2", "drop_subject": "Chem", "add_subject": "Bio"},
            {"student_id": "3", "drop_subject": "Bio", "add_subject": "Phy"},
        ]

        for bm in ("strict_lock", "allow_block_swaps"):
            for pm in ("max_appeals", "merit_priority"):
                res = solve_appeals(bl, appeals, block_swap_mode=bm, appeal_priority_mode=pm)
                sm = res["summary"]
                self.assertEqual(sm["granted_appeals"], 3)
                self.assertEqual(sm["swap_chains"], 3)
                self.assertEqual(sm["direct_fills"], 0)
                self.assertEqual(sm["non_appealing_kept_pct"], 100.0)
                self.assertEqual(sm["silent_block_shifts_students"], 0)
                self.assertEqual(sm["appellant_envy_count"], 0)
                self.assertEqual(len(res["swap_chains"]), 1)
                self.assertEqual(res["swap_chains"][0]["length"], 3)
                for row in res["appeal_audit"]:
                    self.assertEqual(row["status"], "swapped")
                    self.assertIn("3-way cyclic swap chain", row["explanation"])
                # Verify final enrollments stay exactly 2/2 for Phy, Chem, Bio
                for ce in res["class_enrollment"]:
                    if ce["block"] == "X1":
                        self.assertEqual(ce["final_enrolled"], 2)
                        self.assertEqual(ce["delta"], 0)

    def test_allow_block_swaps_unlocks_appeal_blocked_by_strict_lock_and_minimizes_shifts(self) -> None:
        # X1: Phy(cap 2, enr 0), Chem(cap 2, enr 2: B1, B2), Hist(cap 2, enr 1: A)
        # X2: Phy(cap 2, enr 2: B1, B2), Chem(cap 2, enr 1: A), ICT(cap 1, enr 0)
        # X3: Bio(cap 3, enr 3: A, B1, B2)
        # Appellant A holds {Hist(X1), Chem(X2), Bio(X3)} and wants Drop Hist -> Add ICT (ICT only in X2!).
        # Under strict_lock: B1 & B2 locked in X1:Chem (2/2 FULL) -> A cannot move Chem to X1 -> DECLINED!
        # Under allow_block_swaps: ONLY ONE bystander (B1 or B2) silently shifts (X1:Chem, X2:Phy -> X1:Phy, X2:Chem),
        # unlocking A (X1:Chem, X2:ICT, X3:Bio) with 100% of bystanders keeping exact {Phy, Chem, Bio} and minimal shifts (1 student)!
        bl = _make_baseline(
            block_names=["X1", "X2", "X3"],
            subjects=["Phy", "Chem", "Bio", "Hist", "ICT"],
            block_classes=[
                ("X1", "Phy", 2),
                ("X1", "Chem", 2),
                ("X1", "Hist", 2),
                ("X2", "Phy", 2),
                ("X2", "Chem", 2),
                ("X2", "ICT", 1),
                ("X3", "Bio", 3),
            ],
            students_spec=[
                ("3A", "1", 1, "Appellant A", ["Hist", "Chem", "Bio"], [5, 1, 2, 4, 3]),
                ("3A", "2", 2, "Bystander B1", ["Chem", "Phy", "Bio"], [1, 2, 3, 4, 5]),
                ("3A", "3", 3, "Bystander B2", ["Chem", "Phy", "Bio"], [1, 2, 3, 4, 5]),
            ],
        )
        appeals = [{"student_id": "1", "drop_subject": "Hist", "add_subject": "ICT"}]

        res_strict = solve_appeals(bl, appeals, block_swap_mode="strict_lock", appeal_priority_mode="max_appeals")
        self.assertEqual(res_strict["summary"]["granted_appeals"], 0)
        self.assertEqual(res_strict["summary"]["silent_block_shifts_students"], 0)
        self.assertEqual(res_strict["appeal_audit"][0]["status"], "declined")
        self.assertIn("Allow Silent Block Swaps", res_strict["appeal_audit"][0]["explanation"])

        res_allow = solve_appeals(bl, appeals, block_swap_mode="allow_block_swaps", appeal_priority_mode="max_appeals")
        sm = res_allow["summary"]
        self.assertEqual(sm["granted_appeals"], 1)
        self.assertEqual(sm["non_appealing_kept_pct"], 100.0)
        # Exactly 1 bystander shifted (NOT both!) -> provably minimal block shifts
        self.assertEqual(sm["silent_block_shifts_students"], 1)
        self.assertEqual(sm["silent_block_shifts_slots"], 2)

        # Verify BOTH bystanders kept their exact Round 1 subject set {Phy, Chem, Bio}
        for sid in ("2", "3"):
            st_fin = next(s for s in res_allow["students"] if s["id_str"] == sid)
            fin_subjs = {a["subject"] for a in st_fin["assignments"] if not a["is_external"]}
            self.assertEqual(fin_subjs, {"Phy", "Chem", "Bio"})

        # Verify Timetable Change Log clearly separates Appeal Subject Change vs Silent Block Re-slot
        chg_types = [c["change_type"] for c in res_allow["timetable_changes"]]
        self.assertEqual(chg_types, ["appeal_subject_change", "silent_block_reslot"])

    def test_max_appeals_vs_merit_priority_distinct_winners_and_zero_envy(self) -> None:
        # Contention scenario:
        #   Econ has 1 open seat (cap 2, enr 1: KeepEcon).
        #   Geog is FULL (cap 1, enr 1: StuB).
        #   Hist, BAFS, Phy, Bio have open capacity.
        # Appeals:
        #   StuA (merit #1 in Econ): Drop Hist -> Add Econ
        #   StuB (merit #4 in Econ): Drop Geog -> Add Econ
        #   StuC (merit #2 in Geog): Drop BAFS -> Add Geog
        #
        # Under max_appeals: {StuB, StuC} wins (2 appeals granted > 1 appeal granted!).
        # Under merit_priority: {StuA} wins because StuA (#1 in Econ) takes precedence over
        #   StuB (#4 in Econ), with ZERO justified envy among appellants!
        bl = _make_baseline(
            block_names=["X1", "X2", "X3"],
            subjects=["Phy", "Bio", "Econ", "Geog", "Hist", "BAFS"],
            block_classes=[
                ("X1", "Phy", 5),
                ("X2", "Bio", 5),
                ("X3", "Econ", 2),
                ("X3", "Geog", 1),
                ("X3", "Hist", 2),
                ("X3", "BAFS", 2),
            ],
            students_spec=[
                ("3A", "1", 1, "StuA_HighMerit", ["Phy", "Bio", "Hist"], [1, 2, 3, 5, 4, 6]),
                ("3A", "2", 2, "StuB_LowMerit", ["Phy", "Bio", "Geog"], [1, 2, 3, 4, 5, 6]),
                ("3A", "3", 3, "StuC_ChainPartner", ["Phy", "Bio", "BAFS"], [1, 2, 5, 3, 6, 4]),
                ("3B", "4", 1, "KeepEcon", ["Phy", "Bio", "Econ"], [1, 2, 3, 4, 5, 6]),
            ],
        )
        # Merit ranks: Econ -> StuA (#1), KeepEcon (#2), StuC (#3), StuB (#4)
        #              Geog -> KeepEcon (#1), StuC (#2), StuA (#3), StuB (#4)
        order_csv = (
            "ID,Phy,Bio,Econ,Geog,Hist,BAFS\n"
            "1,1,1,1,3,1,1\n"
            "2,2,2,4,4,2,2\n"
            "3,3,3,3,2,3,3\n"
            "4,4,4,2,1,4,4\n"
        ).encode("utf-8")
        order = parse_allocation_order(order_csv, "order.csv", bl["students"], bl["subjects"], format_hint="matrix", value_type="rank")
        attach_order_to_baseline(bl, order)

        appeals = [
            {"student_id": "1", "drop_subject": "Hist", "add_subject": "Econ"},
            {"student_id": "2", "drop_subject": "Geog", "add_subject": "Econ"},
            {"student_id": "3", "drop_subject": "BAFS", "add_subject": "Geog"},
        ]

        res_max = solve_appeals(bl, appeals, block_swap_mode="allow_block_swaps", appeal_priority_mode="max_appeals")
        granted_max = {a["student_id"] for a in res_max["appeal_audit"] if a["granted"]}
        self.assertEqual(granted_max, {"2", "3"})
        self.assertEqual(res_max["summary"]["granted_appeals"], 2)

        res_merit = solve_appeals(bl, appeals, block_swap_mode="allow_block_swaps", appeal_priority_mode="merit_priority")
        granted_merit = {a["student_id"] for a in res_merit["appeal_audit"] if a["granted"]}
        self.assertEqual(granted_merit, {"1"})
        self.assertEqual(res_merit["summary"]["granted_appeals"], 1)
        self.assertEqual(res_merit["summary"]["appellant_envy_count"], 0)
        # Verify merit rank and Round 1 cut-off indicator are populated
        audit_a = next(a for a in res_merit["appeal_audit"] if a["student_id"] == "1")
        self.assertEqual(audit_a["add_merit_rank"], 1)
        self.assertEqual(audit_a["add_r1_cutoff_rank"], 2)
        self.assertTrue(audit_a["met_r1_cutoff"])

        # Also verify non-competing full-capacity 2-way swap chain IS still allowed in merit_priority!
        # Tighten Econ cap to 1 (FULL!), add KeepEcon appealing Econ->Geog (#1 in Geog):
        # StuA (#1 in Econ) drops Hist (cannot help KeepEcon get Geog), while StuB (#4 in Econ) drops Geog and swaps with KeepEcon!
        appeals_swap = [
            {"student_id": "1", "drop_subject": "Hist", "add_subject": "Econ"},
            {"student_id": "2", "drop_subject": "Geog", "add_subject": "Econ"},
            {"student_id": "4", "drop_subject": "Econ", "add_subject": "Geog"},
        ]
        res_swap_merit = solve_appeals(
            bl,
            appeals_swap,
            block_swap_mode="strict_lock",
            appeal_priority_mode="merit_priority",
            class_caps_override={"X3::Econ": 1},
        )
        granted_swap = {a["student_id"] for a in res_swap_merit["appeal_audit"] if a["granted"]}
        self.assertEqual(granted_swap, {"2", "4"})
        self.assertEqual(res_swap_merit["summary"]["appellant_envy_count"], 0)

    def test_force_approve_force_reject_and_conflict_diagnostics(self) -> None:
        bl = _make_baseline(
            block_names=["X1", "X2"],
            subjects=["Phy", "Chem", "Econ", "Hist"],
            block_classes=[
                ("X1", "Phy", 3),
                ("X2", "Chem", 2),
                ("X2", "Econ", 1),  # 1 open seat total!
                ("X2", "Hist", 2),
            ],
            students_spec=[
                ("3A", "1", 1, "Alpha", ["Phy", "Chem"], [1, 3, 2, 4]),
                ("3A", "2", 2, "Beta", ["Phy", "Hist"], [1, 4, 2, 3]),
            ],
        )
        order_csv = "ID,Phy,Chem,Econ,Hist\n1,1,1,1,1\n2,2,2,2,2\n".encode("utf-8")
        attach_order_to_baseline(bl, parse_allocation_order(order_csv, "ord.csv", bl["students"], bl["subjects"]))

        # 1. Force Reject blocks Alpha (#1) so Beta (#2) gets the open seat in Econ
        res_rej = solve_appeals(
            bl,
            [
                {"student_id": "1", "drop_subject": "Chem", "add_subject": "Econ", "override": "force_reject"},
                {"student_id": "2", "drop_subject": "Hist", "add_subject": "Econ", "override": "auto"},
            ],
            appeal_priority_mode="merit_priority",
        )
        by_id = {a["student_id"]: a for a in res_rej["appeal_audit"]}
        self.assertFalse(by_id["1"]["granted"])
        self.assertIn("Force Rejected", by_id["1"]["explanation"])
        self.assertTrue(by_id["2"]["granted"])

        # 2. Force Approve lets lower-merit Beta (#2) win over Alpha (#1) cleanly
        res_force = solve_appeals(
            bl,
            [
                {"student_id": "1", "drop_subject": "Chem", "add_subject": "Econ", "override": "auto"},
                {"student_id": "2", "drop_subject": "Hist", "add_subject": "Econ", "override": "force_approve"},
            ],
            appeal_priority_mode="merit_priority",
        )
        by_id_f = {a["student_id"]: a for a in res_force["appeal_audit"]}
        self.assertTrue(by_id_f["2"]["granted"])
        self.assertEqual(by_id_f["2"]["status"], "forced")
        self.assertFalse(by_id_f["1"]["granted"])

        # 3. Two conflicting Force Approve requests for 1 open seat in Econ -> AppealConflictError naming both!
        with self.assertRaises(AppealConflictError) as ctx:
            solve_appeals(
                bl,
                [
                    {"student_id": "1", "drop_subject": "Chem", "add_subject": "Econ", "override": "force_approve"},
                    {"student_id": "2", "drop_subject": "Hist", "add_subject": "Econ", "override": "force_approve"},
                ],
                appeal_priority_mode="max_appeals",
            )
        msg = str(ctx.exception)
        self.assertIn("Alpha", msg)
        self.assertIn("Beta", msg)
        self.assertIn("Econ", msg)
        self.assertTrue(len(ctx.exception.conflicts) >= 1)

    def test_backup_add_double_pair_and_external_3rd_transitions(self) -> None:
        bl = _make_baseline(
            block_names=["X1", "X2", "X3"],
            subjects=["Phy", "Chem", "Bio", "Econ", "Hist"],
            block_classes=[
                ("X1", "Phy", 2),
                ("X1", "Hist", 2),
                ("X2", "Chem", 1),  # FULL (1/1: Stu2)
                ("X2", "Econ", 2),
                ("X3", "Bio", 3),
                ("X3", "Econ", 2),
            ],
            students_spec=[
                ("3A", "1", 1, "Stu1_Backup", ["Phy", "Econ", "Bio"], [1, 2, 3, 5, 4]),
                ("3A", "2", 2, "Stu2_ExtDrop", ["Hist", "Chem", "Bio"], [4, 2, 3, 1, 5]),
                ("3A", "3", 3, "Stu3_Add3rd", ["Phy", None, "Bio"], [1, 3, 2, 4, 5]),
            ],
        )
        # Test 1: Stu2 stays -> Chem is FULL -> Stu1 gets Backup Hist!
        # AND Stu3 (external 3rd free block in X2) drops None -> adds Econ (open in X2)!
        res1 = solve_appeals(
            bl,
            [
                {"student_id": "1", "drop_subject": "Phy", "add_subject": "Chem", "backup_add": "Hist"},
                {"student_id": "3", "drop_subject": DROP_NONE, "add_subject": "Econ"},
            ],
        )
        by_id1 = {a["student_id"]: a for a in res1["appeal_audit"]}
        self.assertEqual(by_id1["1"]["status"], "backup_granted")
        self.assertEqual(by_id1["1"]["granted_subject"], "Hist")
        self.assertTrue(by_id1["3"]["granted"])
        stu3_fin = next(s for s in res1["students"] if s["id_str"] == "3")
        self.assertEqual(stu3_fin["required_electives"], 3)

        # Test 2: Stu2 drops Chem -> External 3rd (freeing Chem!), unlocking Stu1's PRIMARY Chem + 2nd pair (Phy->Hist)!
        res2 = solve_appeals(
            bl,
            [
                {
                    "student_id": "1",
                    "drop_subject": "Econ",
                    "add_subject": "Chem",
                    "backup_add": "Hist",
                    "drop_subject_2": "Phy",
                    "add_subject_2": "Hist",
                },
                {"student_id": "2", "drop_subject": "Chem", "add_subject": ADD_EXTERNAL_3RD},
            ],
        )
        stu1_pairs = [a for a in res2["appeal_audit"] if a["student_id"] == "1"]
        self.assertEqual(len(stu1_pairs), 2)
        self.assertTrue(all(a["granted"] for a in stu1_pairs))
        self.assertEqual({a["granted_subject"] for a in stu1_pairs}, {"Chem", "Hist"})
        stu2_audit = next(a for a in res2["appeal_audit"] if a["student_id"] == "2")
        self.assertTrue(stu2_audit["granted"])
        stu2_fin = next(s for s in res2["students"] if s["id_str"] == "2")
        self.assertEqual(stu2_fin["required_electives"], 2)

    def test_sample_stage2_and_cli_roundtrip(self) -> None:
        s2 = load_sample_stage2_appeals()
        self.assertEqual(s2["baseline"]["total_students"], 120)
        self.assertGreaterEqual(len(s2["appeals"]), 6)

        # Run CLI end-to-end on a quick synthetic 24-student Round 1 + appeals CSV
        sample = load_sample_cohort(include_order=True)
        cohort = sample["cohort"]
        sub_students = cohort["students"][:24]
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 12, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        r1 = solve_scenarios(sub_students, cohort["subjects"], cfg, order_data=sample["order"])
        sc = r1["scenarios"][0]
        r1_xlsx = build_xlsx_bytes(sc, cohort["subjects"], all_scenarios=r1["scenarios"])

        # Pick first student's 3rd block subject to drop and first unassigned subject to add
        st0 = sc["students"][0]
        held = [a["subject"] for a in st0["assignments"] if not a["is_external"]]
        target_add = next(s for s in sc["offered_subjects"] if s not in held)
        appeals_csv = f"ID,Drop,Add,Override,Note\n{st0['id_str']},{held[-1]},{target_add},Auto,CLI test\n".encode("utf-8")

        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            r1_file = td_path / "round1.xlsx"
            ap_file = td_path / "appeals.csv"
            out_xlsx = td_path / "stage2.xlsx"
            out_zip = td_path / "stage2.zip"
            r1_file.write_bytes(r1_xlsx)
            ap_file.write_bytes(appeals_csv)

            rc = cli.main(
                [
                    "--stage",
                    "appeals",
                    "--round1",
                    str(r1_file),
                    "--appeals",
                    str(ap_file),
                    "--block-swaps",
                    "allow",
                    "--appeal-priority",
                    "merit_priority",
                    "--out-xlsx",
                    str(out_xlsx),
                    "--out-zip",
                    str(out_zip),
                ]
            )
            self.assertEqual(rc, 0)
            self.assertTrue(out_xlsx.is_file())
            self.assertTrue(out_zip.is_file())
            sheet_names = [n for n, _ in verify_xlsx_bytes(out_xlsx.read_bytes())]
            self.assertIn("Appeal_Summary", sheet_names)
            self.assertIn("Appeal_Audit", sheet_names)
            self.assertIn("Timetable_Changes", sheet_names)
            self.assertIn("All_Students_Final", sheet_names)
            self.assertIn("Block_Rosters_Final", sheet_names)
            with zipfile.ZipFile(io.BytesIO(out_zip.read_bytes())) as zf:
                self.assertIn("appeal_audit.csv", zf.namelist())
                self.assertIn("timetable_changes.csv", zf.namelist())

    def test_stage2_f4_repeater_top_priority_in_merit_appeals_and_excluded_export(self) -> None:
        # Stage 1 with 5 active F3 + 1 excluded F3 repeater + 1 F4 repeater (4H).
        # Then in Stage 2, both F4 repeater (4H) and top F3 student appeal into a contested subject with 1 open seat:
        # F4 repeater MUST win under merit_priority with 0 appellant envy, and Stage 2 export preserves Excluded_Students & 4H tab!
        choices_csv = (
            "Class,#,ID,Name,姓名,Status,Phy,Chem,Bio,Econ,BAFS,Geog\n"
            "3A,1,9101,F3 Star,甲,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3A,2,9102,F3 Two,乙,Active,1st,2nd,3rd,4th,5th,6th\n"
            "3A,3,9103,F3 Three,丙,Active,4th,5th,6th,1st,2nd,3rd\n"
            "3A,4,9104,F3 Four,丁,Active,4th,5th,6th,1st,2nd,3rd\n"
            "3A,5,9105,F3 Five,戊,Active,2nd,3rd,1st,5th,4th,6th\n"
            "3A,6,9106,F3 Out,己,F3 Repeater,1st,2nd,3rd,4th,5th,6th\n"
            "4H,1,7201,F4 Repeater,重讀,F4 Repeater,4th,5th,6th,1st,2nd,3rd\n"
        ).encode("utf-8")
        cohort = parse_student_choices(choices_csv, "s2_rep.csv")
        marks_csv = (
            "ID,Overall,Phy,Chem,Bio,Econ,BAFS,Geog\n"
            "9101,99,99,99,99,99,99,99\n"
            "9102,85,85,85,85,85,85,85\n"
            "9103,80,80,80,80,80,80,80\n"
            "9104,75,75,75,75,75,75,75\n"
            "9105,70,70,70,70,70,70,70\n"
        ).encode("utf-8")
        order = parse_allocation_order(
            marks_csv, "m.csv", cohort["students"], cohort["subjects"], format_hint="matrix", value_type="mark"
        )
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        r1 = solve_scenarios(cohort["students"], cohort["subjects"], cfg, order_data=order)
        sc = r1["scenarios"][0]
        bl = baseline_from_stage1_scenario(sc, order_data=r1["effective_order"], cohort_data=cohort)

        self.assertEqual(bl["total_students"], 6)
        self.assertEqual(bl["f4_repeaters_count"], 1)
        self.assertEqual([e["id_str"] for e in bl["excluded_students"]], ["9106"])

        # Find a subject held by neither 7201 (F4) nor 9103 (F3) or pick Phy:
        # 7201 holds Econ/BAFS/Geog; 9103 holds Econ/BAFS/Geog; Phy has 3 enrolled (9101,9102,9105) and cap=4 -> 1 open seat!
        st_f4 = next(st for st in bl["students"] if st["id_str"] == "7201")
        st_f3 = next(st for st in bl["students"] if st["id_str"] == "9103")
        f4_held = [a["subject"] for a in st_f4["round1_assignments"] if not a["is_external"]]
        f3_held = [a["subject"] for a in st_f3["round1_assignments"] if not a["is_external"]]
        self.assertNotIn("Phy", f4_held)
        self.assertNotIn("Phy", f3_held)

        # Ensure Phy has exactly 1 open seat by setting its cap = current_enrolled + 1,
        # and have both 7201 (F4) and 9103 (F3) drop the subject currently in Phy's block so both appeals are block-feasible!
        phy_bc = next(bc for bc in bl["block_classes"] if bc["subject"] == "Phy")
        phy_blk = phy_bc["block"]
        caps_ov = {f"{phy_blk}::Phy": phy_bc["enrolled"] + 1}
        f4_drop = next(a["subject"] for a in st_f4["round1_assignments"] if a["block"] == phy_blk)
        f3_drop = next(a["subject"] for a in st_f3["round1_assignments"] if a["block"] == phy_blk)

        appeals = [
            {"student_id": "9103", "drop_subject": f3_drop, "add_subject": "Phy", "note": "F3 appeal"},
            {"student_id": "7201", "drop_subject": f4_drop, "add_subject": "Phy", "note": "F4 repeater appeal"},
        ]
        res2 = solve_appeals(
            bl,
            appeals,
            block_swap_mode="allow_block_swaps",
            appeal_priority_mode="merit_priority",
            class_caps_override=caps_ov,
        )
        self.assertEqual(res2["summary"]["appellant_envy_count"], 0)
        by_sid = {item["student_id"]: item for item in res2["appeal_audit"]}
        self.assertTrue(by_sid["7201"]["granted"])
        self.assertFalse(by_sid["9103"]["granted"])
        self.assertEqual(by_sid["7201"]["add_merit_rank"], 1)

        s2_xlsx = build_stage2_xlsx_bytes(res2)
        s2_sheets = [n for n, _ in verify_xlsx_bytes(s2_xlsx)]
        self.assertIn("4H", s2_sheets)
        self.assertIn("Excluded_Students", s2_sheets)


if __name__ == "__main__":
    unittest.main()
