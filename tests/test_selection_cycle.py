"""Exercise the annual workflow with a synthetic roster and a contested seat."""

import base64
import unittest
from io import BytesIO
from unittest.mock import patch
from zipfile import ZipFile

from allocator.exporter import class_reports, staffing_report
from allocator.parsers import read_xlsx_sheets

from allocator import selection_cycle as cycle
from allocator.appeals import solve_appeals
from allocator.exporter import build_stage2_xlsx_bytes
from allocator.publication import parse_saved_result
from allocator.firebase_sync import (
    LocalPortalStore, check_portal_appeal_decisions, fetch_submission_status,
    publish_final_results, publish_round1_results, pull_stage1_submissions,
    pull_stage2_appeals, push_portal_config, push_roster,
)
from allocator.parsers import baseline_from_stage1_scenario, parse_allocation_order
from allocator.solver import solve_scenarios


class TestSelectionCycle(unittest.TestCase):
    def setUp(self):
        self.store = LocalPortalStore()
        self.subjects = ["Phy", "Chem", "Bio", "ICT"]
        self.year = "2026-2027"
        push_roster(self.store, [
            {"id_str": str(260000+i), "class": "3A", "num": i, "name": f"Student {i}"}
            for i in (1, 2, 3)
        ])
        self.open_phase("form_a")

    def open_phase(self, phase, **extra):
        config = {"stage": phase, "schoolYear": self.year, "offeredSubjects": self.subjects, **extra}
        push_portal_config(self.store, config)
        self.cfg = self.store.get_doc("config/public")

    def send(self, sid="260001", **changes):
        return self.store.student_submit_stage1(sid, {
            "phase": self.cfg["stage"], "schoolYear": self.year, "parentDiscussed": True,
            "ranks": [1, 2, 3, 4], **changes,
        })

    def allocate(self):
        cohort = pull_stage1_submissions(self.store)["cohort"]
        order = parse_allocation_order(
            b"ID,Phy,Chem,Bio,ICT\n260001,3,1,1,1\n260002,2,2,2,2\n260003,1,3,3,3\n",
            "priority.csv", cohort["students"], cohort["subjects"])
        config = {
            "block_names": ["X1", "X2", "X3"], "allocation_mode": "strict_merit",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 1 if s == "Phy" else 3,
                 "block_rule": "spread", "allowed_blocks": [0, 1, 2]} for s in self.subjects
            ],
        }
        scenario = solve_scenarios(cohort["students"], cohort["subjects"], config, order)["scenarios"][0]
        scenario["selection_version"] = cohort["selection_version"]
        return scenario, order

    def test_every_eligible_student_has_a_complete_result_before_writes(self):
        for sid in ("260001", "260002", "260003"):
            self.send(sid)
        scenario, _ = self.allocate()
        a, b, c = scenario["students"]
        for rows, message in [
            ([a, b], "Missing results"),
            ([a, b, dict(c, id_str="269999")], "Missing results"),
            ([a, b, b], "Duplicate timetable"),
            ([a, b, dict(c, assignments=[])], "Incomplete timetable"),
        ]:
            with self.subTest(message=message), self.assertRaisesRegex(ValueError, message):
                publish_round1_results(self.store, dict(scenario, students=rows))
            self.assertFalse(self.store.list_docs(f"selection/{self.year}/mockResults"))
            self.assertIsNone(self.store.get_doc("students/269999"))
            self.assertEqual(self.store.get_doc("config/public")["stage"], "form_a")

    def test_custom_openings_and_resaving(self):
        schedule = dict(annualSchedule=True, schoolYear=self.year, offeredSubjects=self.subjects,
                        mockOpens="2026-10-12T08:15", stage1Deadline="2026-11-20T17:00",
                        officialOpens="2027-04-28T15:30", officialDeadline="2027-05-21T17:00",
                        stage2Deadline="2027-07-31T17:00")
        for key, value in [("mockOpens", ""), ("mockOpens", schedule["stage1Deadline"]),
                           ("officialOpens", schedule["stage1Deadline"]),
                           ("officialOpens", schedule["officialDeadline"])]:
            with self.subTest(key=key, value=value), self.assertRaises(ValueError):
                push_portal_config(self.store, {**schedule, key: value})
        push_portal_config(self.store, schedule)
        self.cfg = self.store.get_doc("config/public")
        with patch.object(cycle, "now") as clock:
            clock.return_value = cycle.instant("2026-10-12T00:14:59Z")
            with self.assertRaises(PermissionError):
                self.send()
            clock.return_value = cycle.instant("2026-10-12T00:15Z")
            for sid in ("260001", "260002", "260003"):
                self.send(sid)
            mock, _ = self.allocate()
            clock.return_value = cycle.instant("2027-01-20T08:00Z")
            publish_round1_results(self.store, mock)
            # A deadline-only update from an older desktop must keep the custom dates.
            push_portal_config(self.store, {k: v for k, v in schedule.items() if not k.endswith("Opens")})
            cfg = self.store.get_doc("config/public")
            self.assertEqual(str(cfg["mockOpens"]), "2026-10-12T00:15:00Z")
            self.assertEqual(str(cfg["officialOpens"]), "2027-04-28T07:30:00Z")
            clock.return_value = cycle.instant("2027-04-28T07:29:59Z")
            with self.assertRaises(PermissionError):
                self.send(phase="form_b")
            clock.return_value = cycle.instant("2027-04-28T07:30Z")
            self.send(phase="form_b")
            self.assertEqual(fetch_submission_status(self.store)["submitted_count"], 1)

    def test_scheduled_year(self):
        schedule = dict(annualSchedule=True, schoolYear=self.year, offeredSubjects=self.subjects,
                        stage1Deadline="2026-11-20T17:00+08:00", officialDeadline="2027-05-21T17:00+08:00",
                        stage2Deadline="2027-07-31T17:00+08:00")
        with self.assertRaises(ValueError):
            push_portal_config(self.store, {**schedule, "officialDeadline": "2027-04-30T10:00Z"})
        push_portal_config(self.store, schedule)
        self.cfg = self.store.get_doc("config/public")
        with patch.object(cycle, "now") as clock:
            clock.return_value = cycle.instant("2026-09-30T15:59:59Z")
            with self.assertRaises(PermissionError):
                self.send()
            clock.return_value = cycle.instant("2026-09-30T16:00Z")
            for sid in ("260001", "260002", "260003"):
                self.send(sid)
            mock, order = self.allocate()
            with self.assertRaisesRegex(ValueError, "deadline"):
                publish_round1_results(self.store, mock)
            clock.return_value = cycle.instant("2027-01-18T11:00Z")
            with self.assertRaises(PermissionError):
                self.send()
            with self.assertRaisesRegex(ValueError, "merit"):
                publish_round1_results(self.store, {**mock, "allocation_mode": "cohort_satisfaction"})
            publish_round1_results(self.store, mock)
            push_portal_config(self.store, schedule)
            self.assertEqual(fetch_submission_status(self.store)["stage"], "mock_results")
            clock.return_value = cycle.instant("2027-04-30T16:00Z")
            self.assertEqual(fetch_submission_status(self.store)["submitted_count"], 0)
            self.assertEqual(fetch_submission_status(self.store)["stage"], "form_b")
            with self.assertRaises(ValueError):
                self.send()
            for sid in ("260001", "260002", "260003"):
                self.send(sid, phase="form_b")
            july, order = self.allocate()
            clock.return_value = cycle.instant("2027-07-05T09:00Z")
            with self.assertRaisesRegex(ValueError, "current online"):
                publish_round1_results(self.store, mock)
            publish_round1_results(self.store, july)
            self.assertEqual(fetch_submission_status(self.store)["stage"], "form_c")
            # Existing schedules open on publication. An explicit date delays only appeals.
            for invalid in (schedule["officialDeadline"], schedule["stage2Deadline"]):
                with self.assertRaisesRegex(ValueError, "Appeals must open"):
                    push_portal_config(self.store, {**schedule, "appealOpens": invalid})
            push_portal_config(self.store, {**schedule, "appealOpens": "2027-07-15T14:30+08:00"})
            push_portal_config(self.store, schedule)
            clock.return_value = cycle.instant("2027-07-15T06:29:59Z")
            self.assertEqual(fetch_submission_status(self.store)["stage"], "allocated")
            request = {"phase": "form_c", "schoolYear": self.year, "parentDiscussed": True,
                       "dropSubject": "ICT", "addSubject": "Phy", "note": "I would like to study Physics at university."}
            with self.assertRaises(PermissionError):
                self.store.student_submit_appeal("260001", request)
            with self.assertRaises(PermissionError):
                self.store.student_withdraw_appeal("260001")
            clock.return_value = cycle.instant("2027-07-15T06:30Z")
            self.assertEqual(fetch_submission_status(self.store)["stage"], "form_c")
            self.store.student_submit_appeal("260001", request)
            self.store.student_withdraw_appeal("260001")
            baseline = baseline_from_stage1_scenario(july, order)
            result = solve_appeals(baseline, [], appeal_priority_mode="merit_priority")
            with self.assertRaisesRegex(ValueError, "deadline"):
                publish_final_results(self.store, result, baseline=baseline)
            clock.return_value = cycle.instant("2027-07-31T09:00:01Z")
            self.assertEqual(fetch_submission_status(self.store)["stage"], "allocated")
            publish_final_results(self.store, result, baseline=baseline)
            self.assertEqual(fetch_submission_status(self.store)["stage"], "completed")

    def test_shareable_reports(self):
        for sid in ("260001", "260002", "260003"):
            self.send(sid)
        result, _ = self.allocate()
        result["students"][0]["class"] = "3B"
        result["students"][0]["name"] = "Only in B"
        result["students"][1]["name"] = "Only in A"
        forecast = read_xlsx_sheets(staffing_report(result))[0][1]
        self.assertNotIn("Only in", str(forecast))
        self.assertEqual(next(r[1] for r in forecast if r[0] == "Total"), result["n_classes"])
        with ZipFile(BytesIO(class_reports(result, "Mock allocation"))) as archive:
            self.assertEqual(len(archive.namelist()), 2)
            for filename in archive.namelist():
                rows = read_xlsx_sheets(archive.read(filename))[0][1]
                group = "A" if "3A" in filename else "B"
                self.assertIn("Only in " + group, str(rows))
                self.assertNotIn("Only in " + ("B" if group == "A" else "A"), str(rows))
                for label in ("Order", "Rank", "Marks", "260001"):
                    self.assertNotIn(label, str(rows))

    def test_subject_combinations_and_order(self):
        for invalid in (dict(external3rd="VA"), dict(external4th="VA"), dict(external3rd="PE", external4th="ERS"),
                        dict(external4th="Other"), dict(parentDiscussed=False), dict(phase="form_b")):
            with self.subTest(invalid=invalid), self.assertRaises(ValueError):
                self.send(**invalid)
        self.send(external4th="ERS")
        self.send("260002", external3rd="Music")
        self.send("260003")
        rows = pull_stage1_submissions(self.store)["cohort"]["students"]
        self.assertEqual(rows[0]["external_4th"], ["ERS"])
        self.assertEqual(rows[1]["external_3rd"], ["Music"])
        with self.assertRaisesRegex(ValueError, "subject order"):
            self.open_phase("form_b", offeredSubjects=self.subjects[::-1])
        with self.assertRaisesRegex(ValueError, "external"):
            self.open_phase("form_b", offeredSubjects=self.subjects + ["VA"])

    def test_retired_choice_kept_for_review_and_backup(self):
        for phase, form in (("form_a", "formA"), ("form_b", "formB")):
            self.open_phase(phase)
            self.send()
            path = f"selection/{self.year}/{form}/260001"
            self.store.patch_doc(path, {**self.store.get_doc(path), "external4th": "VA"})
            before = self.store.get_doc(path)
            legacy = {**self.cfg, "external4thOptions": ["VA", "Music", "PE"]}
            self.store.patch_doc("config/public", legacy)
            for retired in ("VA", "Visual Arts", "V.A."):
                with self.assertRaisesRegex(ValueError, "no longer available"):
                    self.send(external4th=retired)
            self.open_phase(phase, external4thOptions=legacy["external4thOptions"])
            self.assertEqual(self.cfg["external4thOptions"], ["Music", "PE"])
            status = fetch_submission_status(self.store)
            self.assertEqual(status["submitted_count"], 1)
            self.assertEqual(status["va_review"], [{
                "studentId": "260001", "class": "3A", "num": 1, "name": "Student 1", "slot": "4th",
            }])
            pulled = pull_stage1_submissions(self.store)
            self.assertEqual(pulled["invalid_submissions"], [])
            self.assertEqual(pulled["cohort"]["students"][0]["external_4th"], ["VA"])
            self.assertIn(b"VA", base64.b64decode(pulled["backup_csv_base64"]))
            self.assertEqual(self.store.get_doc(path), before)
            self.send(external4th="Music")
            self.assertEqual(fetch_submission_status(self.store)["va_review"], [])

    def test_amendments_and_academic_years(self):
        self.send(external3rd="ERS")
        self.open_phase("form_b")
        self.assertEqual(fetch_submission_status(self.store)["submitted_count"], 0)
        self.send(external4th="ERS")
        self.send("260002", external3rd="Music")
        before = self.store.get_doc("selection/2026-2027/formB/260001")
        self.open_phase("amendment")
        with self.assertRaisesRegex(ValueError, "existing official"):
            self.send("260003")
        self.send(external4th="PE")
        self.assertEqual(self.store.get_doc("selection/2026-2027/formB/260001"), before)
        rows = pull_stage1_submissions(self.store)["cohort"]["students"]
        self.assertEqual(len(rows), 2)
        self.assertEqual(rows[0]["external_4th"], ["PE"])
        self.assertEqual(rows[1]["external_3rd"], ["Music"])
        self.assertEqual(self.store.get_doc("selection/2026-2027/formA/260001")["external3rd"], "ERS")
        self.year = "2027-2028"
        self.open_phase("form_a")
        self.assertEqual(fetch_submission_status(self.store)["submitted_count"], 0)

    def test_publish_and_change(self):
        for sid in ("260001", "260002", "260003"):
            self.send(sid)
        mock, _ = self.allocate()
        self.assertEqual(publish_round1_results(self.store, mock)["stage"], "mock_results")
        self.open_phase("form_b")
        for sid in ("260001", "260002", "260003"):
            self.send(sid)
        with self.assertRaisesRegex(ValueError, "current online form"):
            publish_round1_results(self.store, mock)
        scenario, order = self.allocate()
        for wrong in (dict(allocation_mode="cohort_satisfaction"), dict(merit_value_type="fallback_order"),
                      dict(active_formulas={"ICT": "AVG"}), dict(justified_envy_count=1)):
            with self.subTest(wrong=wrong), self.assertRaises(ValueError):
                publish_round1_results(self.store, {**scenario, **wrong})
        self.assertEqual(self.store.list_docs("selection/2026-2027/results"), [])
        self.open_phase("amendment")
        self.send(external4th="ERS")
        with self.assertRaisesRegex(ValueError, "current online form"):
            publish_round1_results(self.store, scenario)
        scenario, order = self.allocate()
        winners = [s["id_str"] for s in scenario["students"] if any(
            a["subject"] == "Phy" for a in s["assignments"])]
        self.assertEqual(winners, ["260003"])
        self.assertEqual(publish_round1_results(self.store, scenario)["stage"], "allocated")
        baseline = baseline_from_stage1_scenario(scenario, order)
        self.open_phase("form_c")
        self.store.student_submit_appeal("260001", {
            "phase": "form_c", "schoolYear": self.year, "parentDiscussed": True,
            "dropSubject": "ICT", "addSubject": "Phy", "note": "I would like to study Physics at university.",
        })
        requests = pull_stage2_appeals(self.store, baseline)["appeals"]
        self.assertEqual(len(requests), 1)
        with self.assertRaisesRegex(ValueError, "no matching"):
            check_portal_appeal_decisions(self.store, baseline, [])
        result = solve_appeals(baseline, requests, appeal_priority_mode="merit_priority")
        check_portal_appeal_decisions(self.store, baseline, result["appeal_audit"])
        with self.assertRaisesRegex(ValueError, "academic merit"):
            publish_final_results(self.store, {**result, "appeal_priority_mode": "max_appeals"}, baseline=baseline)
        result["selection_version"] = scenario["selection_version"]
        original = baseline["students"][0]["round1_assignments"][0]
        saved = parse_saved_result(build_stage2_xlsx_bytes(result), "final.xlsx")
        self.assertEqual(saved["stage2_result"]["selection_version"], scenario["selection_version"])
        self.open_phase("stage1_open")
        with self.assertRaisesRegex(ValueError, "matching school year"):
            publish_round1_results(self.store, scenario)
        with self.assertRaisesRegex(ValueError, "matching school year"):
            publish_final_results(self.store, saved["stage2_result"], baseline=saved["baseline"])
        self.assertEqual(self.store.list_docs("results"), [])
        self.open_phase("form_c")
        with self.assertRaisesRegex(ValueError, "current online form"):
            publish_final_results(self.store, {**result, "selection_version": "stale"}, baseline=baseline)
        two = {**result["students"][0], "external_3rd": ["PE"], "external_4th": ["VA"]}
        with self.assertRaisesRegex(ValueError, "one external"):
            publish_final_results(self.store, {**result, "students": [two]}, baseline=baseline)
        bad = {**original, "subject": "Other"}
        baseline["students"][0]["round1_assignments"][0] = bad
        with self.assertRaisesRegex(ValueError, "differs from the July"):
            publish_final_results(self.store, result, baseline=baseline)
        self.assertEqual(self.store.list_docs("selection/2026-2027/finalResults"), [])
        self.assertEqual(publish_final_results(self.store, saved["stage2_result"], baseline=saved["baseline"])["stage"], "completed")
        for collection in ("results", "mockResults", "finalResults"):
            self.assertEqual(len(self.store.list_docs("selection/2026-2027/" + collection)), 3)
        self.assertEqual(self.store.list_docs("results"), [])
