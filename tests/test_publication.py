"""The committee workbook must round-trip every student-facing field."""

import copy
import unittest

from allocator.appeals import solve_appeals
from allocator.exporter import build_stage2_xlsx_bytes, build_stage2_students_csv_bytes
from allocator.firebase_sync import LocalPortalStore, check_portal_appeal_decisions, publish_final_results
from allocator.parsers import prepare_cohort_and_order, read_xlsx_sheets
from allocator.publication import parse_saved_result, read_publication_history
from allocator.sample_data import load_sample_stage2_appeals


class TestSavedFinal(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        demo = load_sample_stage2_appeals()
        cls.baseline = demo["baseline"]
        cls.result = solve_appeals(cls.baseline, demo["appeals"])
        cls.xlsx = build_stage2_xlsx_bytes(cls.result)

    def publish(self, result, baseline):
        store = LocalPortalStore()
        info = publish_final_results(
            store, result, baseline=baseline, ensure_roster=False, flip_stage=None,
            published_at="2026-01-01T00:00:00Z",
        )
        return info["appeals_notified"], {doc["studentId"]: doc for doc in store.list_docs("results")}

    def test_round_trip_every_student_and_decision(self):
        direct = self.publish(self.result, self.baseline)
        self.assertEqual(direct[0], 14)
        self.assertEqual(len(direct[1]), 120)
        saved = parse_saved_result(self.xlsx, "renamed.xlsx")
        self.assertEqual(self.publish(saved["stage2_result"], saved["baseline"]), direct)
        self.assertNotIn("merit_raw", str(saved))
        self.assertNotIn("add_merit_rank", str(saved))

    def test_changed_missing_or_inconsistent_history_cannot_publish(self):
        sheets = dict(read_xlsx_sheets(self.xlsx))
        for name in ("Publication_History", "All_Students_Final", "Appeal_Audit"):
            with self.subTest(sheet=name):
                bad = copy.deepcopy(sheets)
                bad[name][-1][0] = "Edited"
                with self.assertRaisesRegex(ValueError, "history|changed"):
                    read_publication_history(bad)
        del sheets["Publication_History"]
        self.assertIsNone(read_publication_history(sheets))

    def test_final_rechecks_roster_before_writing(self):
        store = LocalPortalStore()
        store.patch_doc("students/269999", {"studentId": "269999", "class": "3A"})
        with self.assertRaisesRegex(ValueError, "Missing results.*269999"):
            publish_final_results(store, self.result, baseline=self.baseline)
        self.assertFalse(store.list_docs("results"))
        self.assertEqual(len(store.list_docs("students")), 1)

    def test_csv_is_roster_only(self):
        upload = parse_saved_result(build_stage2_students_csv_bytes(self.result), "final.csv")
        self.assertTrue(upload["roster_only"])
        self.assertNotIn("stage2_result", upload)
        self.assertEqual(len(upload["baseline"]["students"]), 120)

    def test_duplicate_f4_ids_rejected(self):
        repeater = {"id_str": "90002", "ranks": [1, 2, 3]}
        with self.assertRaisesRegex(ValueError, "Duplicate F4.*90002"):
            prepare_cohort_and_order([], ["A", "B", "C"], f4_repeaters=[repeater, repeater])

    def test_reject_duplicate_mismatched_and_missing_ids_before_writes(self):
        for problem in ("duplicate", "mismatch", "unknown decision"):
            with self.subTest(problem=problem):
                store = LocalPortalStore()
                result = copy.deepcopy(self.result)
                if problem == "duplicate":
                    result["students"][1] = result["students"][0]
                elif problem == "mismatch":
                    result["students"].pop()
                else:
                    result["appeal_audit"][0]["student_id"] = "999999"
                with self.assertRaises(ValueError):
                    publish_final_results(store, result, baseline=self.baseline)
                for name in ("students", "results"):
                    self.assertEqual(store.list_docs(name), [])

    def test_decisions_must_match_current_portal_request(self):
        store = LocalPortalStore()
        saved = parse_saved_result(self.xlsx, "final.xlsx")
        requests = saved["stage2_result"]["appeal_audit"]
        first = requests[0]
        sid = first["student_id"]
        path = "appeals/" + sid
        doc = {"studentId": sid, "dropSubject": first["drop_subject"], "addSubject": first["add_subject"]}
        check_portal_appeal_decisions(store, None, [])
        store.patch_doc(path, doc)
        with self.assertRaisesRegex(ValueError, "no matching decision"):
            check_portal_appeal_decisions(store, None, [])
        for baseline in (self.baseline, saved["baseline"]):
            with self.subTest(reopened=baseline is saved["baseline"]):
                store.patch_doc(path, {**doc, "backupAdd": None, "mathAppeal": ""})
                check_portal_appeal_decisions(store, baseline, requests)
                with self.assertRaisesRegex(ValueError, "no matching decision"):
                    check_portal_appeal_decisions(store, baseline, requests[1:])
                student = next(row for row in baseline["students"] if row["id_str"] == sid)
                held = {a["subject"] for a in student["round1_assignments"]}
                backup = next(subj for subj in baseline["subjects"] if subj not in held and subj != doc["addSubject"])
                store.patch_doc(path, {**doc, "backupAdd": backup})
                with self.assertRaisesRegex(ValueError, "no matching decision"):
                    check_portal_appeal_decisions(store, baseline, requests)
                store.patch_doc(path, {**doc, "backupAdd": None, "mathAppeal": "drop"})
                with self.assertRaisesRegex(ValueError, "no matching decision"):
                    check_portal_appeal_decisions(store, baseline, requests)
                check_portal_appeal_decisions(store, baseline, requests + [
                    {"student_id": sid, "appeal_kind": "math", "math_appeal": "drop", "status": "granted"},
                ])
        self.assertEqual(store.list_docs("results"), [])
