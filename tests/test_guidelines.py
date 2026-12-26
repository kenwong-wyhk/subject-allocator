"""School-year checks independent of hosting, Word, and the browser."""
import json
import unittest

from allocator import guidelines as guide


class StudentGuidelineTest(unittest.TestCase):
    def setUp(self):
        self.year = "2026-2027"
        self.config = {
            "schoolYear": self.year, "mockOpens": "2026-10-01T16:00:00Z",
            "stage1Deadline": "2026-11-20T09:00:00Z", "officialOpens": "2027-05-01T00:00:00+08:00",
            "officialDeadline": "2027-05-21T09:00:00Z", "appealOpens": "2027-07-12T09:00:00Z",
            "stage2Deadline": "2027-07-19T09:00:00Z", "external4thOptions": ["VA", "Music", "ERS", "PE"],
        }
        self.d = guide.new_draft(self.year)
        for e, date in zip(self.d["events"], ["2026-10-01", "2027-01-01", "2027-07-12", "2027-08-02"]):
            e["date"] = date
        self.d.update(reviewed=True, portal=guide.portal_snapshot(self.config, self.year))

    def test_handout_is_student_facing(self):
        data, issues = guide.content(self.year, self.d)
        self.assertEqual(issues, [])
        self.assertIn("2 Oct 2026, 00:00", data["events"][1][1])
        self.assertIn("academic merit", str(data))
        self.assertIn("Rank all 9", str(data))
        for forbidden in ("Visual Art", "VA", "Form A", "Form B", "Form C", "Computer Literacy", "forms.gle"):
            self.assertNotIn(forbidden, json.dumps(data))

    def test_discussion_is_part_of_both_choice_periods(self):
        data, issues = guide.content(self.year, self.d)
        self.assertFalse(issues)
        actions = {name: action for name, _, action in data["events"]}
        for stage in ("Mock choices", "Official choices"):
            self.assertRegex(actions[stage], r"Discuss .*submit")
        for stage in ("Mock result", "July allocation", "Appeals", "Confirmed result"):
            self.assertNotIn("discuss", actions[stage].lower())
        self.assertIn("parent or guardian and teachers", data["instructions"][0])
        self.assertIn("parent agreement", data["instructions"][-1])

    def test_old_july_default_updates_without_overwriting_teacher_edits(self):
        event = self.d["events"][2]
        old = "Discuss your result with your parents and teachers."
        event["action"] = old
        updated = guide.current_wording(self.d)
        self.assertFalse(updated["reviewed"])
        self.assertEqual(updated["events"][2]["action"], guide.JULY_ACTION)
        self.assertEqual(event["action"], old)
        self.assertTrue(self.d["reviewed"])
        self.assertEqual(guide.new_draft("2027-2028", self.d)["events"][2]["action"], guide.JULY_ACTION)
        event["action"] = "Check your timetable with the school office."
        self.assertEqual(guide.new_draft("2027-2028", self.d)["events"][2]["action"], event["action"])

    def test_retired_subject_and_changed_module_options(self):
        cfg = {**self.config, "offeredSubjects": ["Phy", "Econ", "Geog", "Visual Arts", "VA"], "m1Cap": "0",
               "external3rdOptions": [], "external4thOptions": ["VA", "PE"]}
        self.d["portal"] = guide.portal_snapshot(cfg, self.year)
        self.assertEqual(self.d["portal"]["modules"], ["M2"])
        data, issues = guide.content(self.year, self.d)
        self.assertFalse(issues)
        self.assertIn("Rank all 3", str(data))
        self.assertNotIn("external third", str(data))
        self.d["timetable"][3][1] = "Visual Art"
        with self.assertRaisesRegex(ValueError, "Visual Arts"):
            guide.content(self.year, self.d)

    def test_date_conflicts_are_specific_and_drafts_remain_readable(self):
        self.d["events"][1].update(date="2026-11-01")
        self.d["events"][2].update(time="17:01")
        self.d["events"][3].update(date="2027-07-19", time="16:59")
        data, issues = guide.content(self.year, self.d)
        self.assertTrue(data["draft"])
        self.assertEqual(len(issues), 3)
        self.assertIn("after mock choices close", str(issues))
        self.assertIn("Appeals cannot start", str(issues))
        self.assertIn("after appeals close", str(issues))

    def test_publication_opens_appeals_when_start_is_blank(self):
        self.d["portal"]["dates"]["appealOpens"] = ""
        data, checks = guide.content(self.year, self.d)
        self.assertFalse(checks)
        self.assertIn("On July publication", str(data))
        self.d["portal"]["dates"]["officialOpens"] = ""
        self.assertIn("opening times", str(guide.content(self.year, self.d)[1]))

    def test_optional_events_and_bad_dates(self):
        self.d["events"].pop(0)
        extra = dict(kind="custom", name="Briefing", action="Bring questions.", date="2026-10-01", time="")
        self.d["events"].append(extra)
        data, issues = guide.content(self.year, self.d)
        self.assertFalse(issues)
        self.assertEqual(data["events"][0][0], "Briefing")
        for day, time in [("2026-02-30", ""), ("2027-10-01", ""), ("2027-05-01", "24:00")]:
            extra.update(date=day, time=time)
            self.assertTrue(guide.content(self.year, self.d)[1])

    def test_year_rollover_refreshes_only_confirmed_electives(self):
        rows = self.d["timetable"]
        rows[0][2] = "8"
        rows[4][2] = "6"
        next_draft = guide.new_draft("2027-2028", self.d, ["X1   Geography", "X2   History"])
        self.assertEqual(next_draft["referenceYear"], "2027-2028")
        self.assertEqual(next_draft["timetable"][0], rows[0])
        self.assertEqual(next_draft["timetable"][4], ["Electives", "X1   Geography", "6"])
        self.assertEqual(next_draft["timetable"][-1], rows[-1])
        self.assertTrue(self.d["events"][0]["date"])
        self.assertFalse(next_draft["events"][0]["date"])
        self.assertFalse(next_draft["reviewed"])
        self.assertNotEqual(self.d["timetable"][4], next_draft["timetable"][4])
