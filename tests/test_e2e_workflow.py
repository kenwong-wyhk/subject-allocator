"""Full-lifecycle End-to-End functional audit suite (Stages A -> H).

Exercises the complete annual Subject Allocator workflow continuously through real
HTTP endpoints, `LocalPortalStore`, real `.xlsx`/`.csv`/`.zip` byte round-trips
(including saved Stage 1 `.xlsx` reload into Stage 2), Master Marksheet custom
formulas, custom point weights, F3/F4 repeaters, `VA = 0` exclusion & rank shifting,
External-3rd Top-2 primary load, `math_module` preservation, Stage 2 cyclic swaps &
IIS conflict diagnostics, and strict Option A outbound privacy-firewall checks.
"""

from __future__ import annotations

import base64
import csv
import io
import json
import random
import tempfile
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from allocator.appeals import solve_appeals
from allocator.exporter import (
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    build_worksheet_xml,
    _package_xlsx_sheets,
)
from allocator.firebase_sync import (
    ALLOWED_RESULT_KEYS,
    ALLOWED_ROSTER_KEYS,
    FORBIDDEN_SENSITIVE_KEYS,
    LocalPortalStore,
    assert_outbound_safe,
    publish_final_results,
    pull_stage1_submissions,
    push_portal_config,
    push_roster,
)
from allocator.parsers import (
    ADD_EXTERNAL_3RD,
    DROP_NONE,
    parse_round1_result,
    parse_student_choices,
    parse_student_roster,
    rank_ordinal,
    read_spreadsheet_sheets,
)
from allocator.solver import solve_scenarios
from app import create_server

REPO_ROOT = Path(__file__).resolve().parent.parent
ALL_SUBJECTS_10 = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"]
OFFERED_9 = [s for s in ALL_SUBJECTS_10 if s != "VA"]


def _collect_all_keys(obj: Any) -> set[str]:
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k).strip().lower())
            keys |= _collect_all_keys(v)
    elif isinstance(obj, (list, tuple)):
        for item in obj:
            keys |= _collect_all_keys(item)
    return keys


def _build_synthetic_cohort(
    n_students: int = 48,
    n_ext3: int = 8,
    n_ext4: int = 4,
    seed: int = 4242,
) -> tuple[list[dict[str, Any]], bytes, bytes, bytes, bytes]:
    """Return (roster_meta, namelist_csv, namelist_xlsx, marksheet_csv, choices_10_csv).

    Includes 2 F3 repeaters marked excluded in the namelist/choices, mixed-case and
    whitespace emails, blank email fallback, duplicate ID row in namelist, and
    1 additional F3 student absent from the Master Marksheet.
    """
    rng = random.Random(seed)
    classes = ["3W", "3Y", "3H", "3K"]
    ext3_cycle = ["Music", "ERS", "PE"]
    ext4_cycle = ["Music", "ERS", "PE"]
    math_cycle = ["M1", "M2", "Prefer M1", "Prefer M2", "Neither", ""]

    profiles = [
        [9.5, 9.2, 8.2, 4.5, 2.5, 2.0, 1.8, 1.5, 5.2, 1.2],
        [8.8, 8.6, 5.0, 8.2, 4.8, 2.4, 2.0, 1.6, 4.5, 1.4],
        [3.2, 5.5, 4.8, 9.4, 8.9, 5.2, 3.8, 3.0, 4.6, 2.2],
        [2.2, 2.8, 4.0, 6.2, 4.5, 8.5, 8.1, 7.8, 3.2, 3.5],
        [6.0, 4.8, 3.5, 6.0, 4.0, 4.2, 3.4, 2.8, 8.6, 7.2],
    ]

    meta: list[dict[str, Any]] = []
    nl_buf = io.StringIO()
    nl_w = csv.writer(nl_buf)
    nl_w.writerow(["Class", "#", "ID", "Name", "姓名", "Email", "Status"])

    nl_xlsx_rows: dict[str, list[list[Any]]] = {c: [["Class", "#", "ID", "Name", "姓名", "Email", "Status"]] for c in classes}

    mm_buf = io.StringIO()
    mm_w = csv.writer(mm_buf)
    mm_w.writerow([
        "Class", "#", "ID", "Name", "姓名",
        "CHIN [200]", "ENG [200]", "MATH [200]", "CL [50]",
        "PHY [100]", "CHEM [100]", "BIO [100]", "GEOG [100]",
        "HIST [100]", "C.HIST [100]", "VA [100]", "Average",
    ])

    ch_buf = io.StringIO()
    ch_w = csv.writer(ch_buf)
    ch_w.writerow(["Class", "#", "ID", "Name", "姓名", "Email", "Status", *ALL_SUBJECTS_10, "Music", "ERS", "PE", "Math Module"])

    per_cls = max(1, n_students // len(classes))
    for i in range(n_students):
        cls_name = classes[min(len(classes) - 1, i // per_cls)]
        cls_no = (i % per_cls) + 1
        sid = str(260101 + i)
        name = f"Student Alpha{i + 1:03d}"
        chi = f"陳明{i + 1}"
        # Email edge cases: mixed case + surrounding whitespace, custom alias, and blank fallback
        if i % 5 == 0:
            raw_email = f"  S{sid}@WAHYAN.EDU.HK  "
            expected_email = f"s{sid}@wahyan.edu.hk"
        elif i % 5 == 1:
            raw_email = f"  Custom.S{sid}@WahYan.edu.hk "
            expected_email = f"custom.s{sid}@wahyan.edu.hk"
        else:
            raw_email = ""
            expected_email = f"s{sid}@wahyan.edu.hk"

        # Last 2 students are marked F3 repeaters on roster
        status = "F3 Repeater" if i >= n_students - 2 else ""
        is_f3_rep_roster = i >= n_students - 2
        # Index n_students - 3 is absent from Master Marksheet (auto-flagged excluded candidate in Stage D)
        absent_from_mm = i == n_students - 3

        prof = profiles[i % len(profiles)]
        scored = [(prof[s] + rng.gauss(0.0, 1.5), s) for s in range(10)]
        scored.sort(reverse=True)
        ranks10 = [0] * 10
        for pos, (_, s_idx) in enumerate(scored, start=1):
            ranks10[s_idx] = pos

        # Shift VA (index 9) out for 9-subject offered ranks
        va_r = ranks10[9]
        ranks9 = [r - (1 if va_r < r else 0) for r in ranks10[:9]]

        ext3 = ext3_cycle[i % len(ext3_cycle)] if i < n_ext3 else ""
        ext4 = ext4_cycle[i % len(ext4_cycle)] if (n_ext3 <= i < n_ext3 + n_ext4) else ""
        math_mod = math_cycle[i % len(math_cycle)]

        nl_row = [cls_name, cls_no, sid, name, chi, raw_email, status]
        nl_w.writerow(nl_row)
        nl_xlsx_rows[cls_name].append(nl_row)
        if i == 0:
            # Duplicate ID row in namelist must be deduplicated cleanly
            nl_w.writerow([cls_name, cls_no, sid, "Duplicate Row", chi, raw_email, ""])

        ext_cells = ["", "", ""]
        for ci, label in enumerate(("Music", "ERS", "PE")):
            if ext3 == label:
                ext_cells[ci] = f"Yes, {label} as a 3rd elective"
            elif ext4 == label:
                ext_cells[ci] = f"Yes, {label} as a 4th elective"
        ch_w.writerow([
            cls_name, cls_no, sid, name, chi, raw_email, status,
            *[rank_ordinal(r) for r in ranks10], *ext_cells, math_mod,
        ])

        if not is_f3_rep_roster and not absent_from_mm:
            # Distinct marks so custom formula `2 * ENG + MATH` and `tie_breaker = PHY` have clear effects
            eng = round(110.0 + ((i * 13) % 75) + (i % 3) * 0.5, 1)
            math = round(105.0 + ((i * 17) % 80), 1)
            chin = round(120.0 + ((i * 7) % 60), 1)
            cl = round(25.0 + ((i * 11) % 24), 1)
            phy = round(50.0 + ((i * 19) % 48), 1)
            chem = round(48.0 + ((i * 23) % 49), 1)
            bio = round(52.0 + ((i * 5) % 45), 1)
            geog = round(55.0 + ((i * 3) % 40), 1)
            hist = round(54.0 + ((i * 9) % 41), 1)
            chist = round(51.0 + ((i * 11) % 42), 1)
            va = round(60.0 + ((i * 6) % 35), 1)
            avg = round((chin / 2 + eng / 2 + math / 2 + phy + chem + bio) / 6, 2)
            # Include one '*' adjusted mark on student 2
            eng_cell: Any = f"*{eng}" if i == 2 else eng
            mm_w.writerow([
                cls_name, cls_no, sid, name, chi,
                chin, eng_cell, math, cl,
                phy, chem, bio, geog, hist, chist, va, avg,
            ])

        meta.append({
            "id_str": sid,
            "class": cls_name,
            "num": cls_no,
            "name": name,
            "chi_name": chi,
            "expected_email": expected_email,
            "is_f3_rep_roster": is_f3_rep_roster,
            "absent_from_mm": absent_from_mm,
            "ranks10": ranks10,
            "ranks9": ranks9,
            "ext3": ext3,
            "ext4": ext4,
            "math_module": math_mod,
        })

    # Footer summary row on namelist must be ignored
    nl_w.writerow(["", "", "", "Average", "", "", ""])
    mm_w.writerow(["", "", "", "Average", "", 150, 145, 140, 35, 70, 70, 70, 70, 70, 70, 70, 70])

    xlsx_sheets = [(c, build_worksheet_xml(rows, {1})) for c, rows in nl_xlsx_rows.items()]
    nl_xlsx = _package_xlsx_sheets(xlsx_sheets)

    return (
        meta,
        nl_buf.getvalue().encode("utf-8-sig"),
        nl_xlsx,
        mm_buf.getvalue().encode("utf-8-sig"),
        ch_buf.getvalue().encode("utf-8-sig"),
    )


class TestEndToEndAnnualWorkflow(unittest.TestCase):
    """Continuous Stage A -> Stage H functional audit via HTTP server + LocalPortalStore."""

    def setUp(self) -> None:
        self._tmp = tempfile.TemporaryDirectory()
        self.tmp_path = Path(self._tmp.name)
        self.store = LocalPortalStore()
        self.server = create_server(
            host="127.0.0.1",
            port=0,
            quiet=True,
            local_portal=self.store,
            portal_config_path=self.tmp_path / ".portal_config.json",
            portal_backups_dir=self.tmp_path / "portal_backups",
        )
        self.base_url = f"http://127.0.0.1:{self.server.server_address[1]}"
        self._thread = threading.Thread(target=self.server.serve_forever, daemon=True)
        self._thread.start()
        # Start with a clean empty portal store
        self.store.reset()

    def tearDown(self) -> None:
        self.server.shutdown()
        self.server.server_close()
        self._thread.join(timeout=3)
        self._tmp.cleanup()

    def _get(self, path: str) -> tuple[int, bytes, dict[str, str]]:
        req = urllib.request.Request(f"{self.base_url}{path}", method="GET")
        with urllib.request.urlopen(req, timeout=30) as resp:
            return resp.status, resp.read(), dict(resp.headers.items())

    def _post_json(self, path: str, body: dict[str, Any]) -> tuple[int, bytes, dict[str, str]]:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with urllib.request.urlopen(req, timeout=60) as resp:
            return resp.status, resp.read(), dict(resp.headers.items())

    def _post_expect_error(self, path: str, body: dict[str, Any], expected_status: int) -> dict[str, Any]:
        raw = json.dumps(body, ensure_ascii=False).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base_url}{path}",
            data=raw,
            headers={"Content-Type": "application/json; charset=utf-8"},
            method="POST",
        )
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            urllib.request.urlopen(req, timeout=30)
        try:
            self.assertEqual(ctx.exception.code, expected_status)
            data = json.loads(ctx.exception.read().decode("utf-8"))
        finally:
            ctx.exception.close()
        return data

    def test_full_annual_lifecycle_stage_a_through_h_http_and_xlsx_roundtrip(self) -> None:
        meta, nl_csv, nl_xlsx, mm_csv, ch10_csv = _build_synthetic_cohort(
            n_students=48, n_ext3=8, n_ext4=4, seed=4242,
        )
        active_roster_meta = [m for m in meta if not m["is_f3_rep_roster"]]
        f3_rep_ids = {m["id_str"] for m in meta if m["is_f3_rep_roster"]}
        self.assertEqual(len(active_roster_meta), 46)
        self.assertEqual(len(f3_rep_ids), 2)

        # ===================================================================
        # STAGE A — Roster Import & Portal Setup
        # ===================================================================
        # A1. Plain namelist CSV (dedup, summary footer skipped, F3 repeaters flagged)
        st_code, raw, _ = self._post_json("/api/portal/parse-roster", {
            "filename": "namelist.csv",
            "content_base64": base64.b64encode(nl_csv).decode("ascii"),
        })
        self.assertEqual(st_code, 200)
        nl_parsed = json.loads(raw)
        self.assertFalse(nl_parsed["has_choices"])
        self.assertTrue(nl_parsed["roster_only"])
        self.assertEqual(nl_parsed["total_students"], 48)
        self.assertEqual(nl_parsed["active_students_count"], 46)
        self.assertEqual(nl_parsed["excluded_count"], 2)
        self.assertEqual(nl_parsed["validation"]["warning_count"], 1)  # duplicate ID warning

        # A2. Multi-sheet .xlsx namelist
        st_code, raw, _ = self._post_json("/api/portal/parse-roster", {
            "filename": "namelist.xlsx",
            "content_base64": base64.b64encode(nl_xlsx).decode("ascii"),
        })
        self.assertEqual(st_code, 200)
        xlsx_parsed = json.loads(raw)
        self.assertEqual(xlsx_parsed["total_students"], 48)
        self.assertEqual(xlsx_parsed["classes"], ["3W", "3Y", "3H", "3K"])

        # A3. Master Marksheet uploaded as roster -> ZERO marks retained
        st_code, raw, _ = self._post_json("/api/portal/parse-roster", {
            "filename": "F3_Master_Marksheet.csv",
            "content_base64": base64.b64encode(mm_csv).decode("ascii"),
        })
        self.assertEqual(st_code, 200)
        mm_roster = json.loads(raw)
        self.assertTrue(mm_roster["roster_only"])
        self.assertEqual(mm_roster["source_kind"], "master_marksheet")
        self.assertEqual(mm_roster["total_students"], 45)  # 48 - 2 F3 reps - 1 absent
        assert_outbound_safe(mm_roster["students"], context="mm_roster")
        self.assertTrue(_collect_all_keys(mm_roster["students"]).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))

        # A4. Choices CSV uploaded to portal (include_choices off vs on, overwrite_existing=False)
        st_code, raw, _ = self._post_json("/api/portal/parse-roster", {
            "filename": "choices_10.csv",
            "content_base64": base64.b64encode(ch10_csv).decode("ascii"),
        })
        self.assertEqual(st_code, 200)
        ch_parsed = json.loads(raw)
        self.assertTrue(ch_parsed["has_choices"])
        self.assertEqual(len(ch_parsed["subjects"]), 10)
        # Verify Math Module parsed natively from choices CSV
        self.assertEqual(ch_parsed["students"][0]["math_module"], "M1")
        self.assertEqual(ch_parsed["students"][1]["math_module"], "M2")

        future_s1 = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        cfg_s1 = {
            "schoolYear": "2026-2027",
            "offeredSubjects": OFFERED_9,
            "external3rdOptions": ["Music", "ERS", "PE"],
            "external4thOptions": ["VA", "Music", "ERS", "PE"],
            "askMathModule": True,
            "stage": "stage1_open",
            "stage1Deadline": future_s1,
            "announcement": "Submit before deadline.",
        }
        # Push with include_choices=False -> 0 submissions created, F3 repeaters excluded
        _, raw, _ = self._post_json("/api/portal/push-roster", {
            "target": "simulator",
            "students": ch_parsed["students"],
            "excluded_ids": sorted(f3_rep_ids),
            "config": cfg_s1,
            "admin_emails": ["CoTeacher@WahYan.edu.hk"],
            "include_choices": False,
        })
        push_off = json.loads(raw)
        self.assertEqual(push_off["pushed_count"], 46)
        self.assertEqual(push_off["skipped_excluded"], 2)
        self.assertEqual(push_off["choices_pushed_count"], 0)
        self.assertEqual(len(self.store.list_docs("submissions")), 0)

        # Verify normalized email & fallback s<id>@wahyan.edu.hk + strict whitelist
        for m in active_roster_meta:
            doc = self.store.get_doc(f"students/{m['id_str']}")
            self.assertIsNotNone(doc)
            self.assertEqual(set(doc.keys()), ALLOWED_ROSTER_KEYS)
            self.assertEqual(doc["email"], m["expected_email"])
        for rep_id in f3_rep_ids:
            self.assertIsNone(self.store.get_doc(f"students/{rep_id}"))

        # Pre-seed student 0 via portal submission, then seed file choices with overwrite_choices=False
        s0 = active_roster_meta[0]
        custom_s0_ranks = list(reversed(range(1, 10)))
        self._post_json("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": s0["expected_email"],
            "ranks": custom_s0_ranks,
            "mathModule": "M2",
            "external3rd": "Music",
        })
        _, raw, _ = self._post_json("/api/portal/push-roster", {
            "target": "simulator",
            "students": ch_parsed["students"],
            "excluded_ids": sorted(f3_rep_ids),
            "all_subjects": ALL_SUBJECTS_10,
            "offered_subjects": OFFERED_9,
            "include_choices": True,
            "overwrite_choices": False,
        })
        push_on = json.loads(raw)
        self.assertEqual(push_on["choices_pushed_count"], 45)
        self.assertEqual(push_on["choices_skipped_existing"], 1)
        self.assertEqual(self.store.get_doc(f"submissions/{s0['id_str']}")["ranks"], custom_s0_ranks)
        self.assertEqual(self.store.get_doc(f"submissions/{s0['id_str']}")["mathModule"], "M2")
        self.assertEqual(self.store.get_doc(f"submissions/{active_roster_meta[1]['id_str']}")["mathModule"], "M2")
        self.assertEqual(len(self.store.get_doc(f"submissions/{active_roster_meta[1]['id_str']}")["ranks"]), 9)

        # A5. Clear portal preserves auditLogs & config/admins while wiping students/submissions/results/appeals
        self.store.patch_doc(f"results/{s0['id_str']}", {"studentId": s0["id_str"], "round1Assignments": []})
        self.store.patch_doc(f"appeals/{s0['id_str']}", {"studentId": s0["id_str"], "dropSubject": "Phy", "addSubject": "Chem"})
        logs_before_clear = len(self.store.list_docs("auditLogs"))
        self.assertGreaterEqual(logs_before_clear, 1)
        _, raw, _ = self._post_json("/api/portal/clear", {"target": "simulator", "clear_results": True})
        cleared = json.loads(raw)
        self.assertEqual(cleared["deleted"]["students"], 46)
        self.assertEqual(cleared["deleted"]["submissions"], 46)
        self.assertEqual(cleared["deleted"]["results"], 1)
        self.assertEqual(cleared["deleted"]["appeals"], 1)
        self.assertEqual(len(self.store.list_docs("auditLogs")), logs_before_clear)
        admins_doc = self.store.get_doc("config/admins")
        self.assertIn("coteacher@wahyan.edu.hk", admins_doc["emails"])
        self.assertIn("kenwong@wahyan.edu.hk", admins_doc["emails"])

        # Re-push clean namelist roster + 9-subject Stage 1 open config
        self._post_json("/api/portal/push-roster", {
            "target": "simulator",
            "students": nl_parsed["students"],
            "config": cfg_s1,
            "include_choices": False,
        })
        self.assertEqual(len(self.store.list_docs("students")), 46)
        self.assertEqual(len(self.store.list_docs("submissions")), 0)

        # ===================================================================
        # STAGE B — Stage 1 Student Portal (9 offered subjects, edits, lockdown)
        # ===================================================================
        # B1. Stale 10-subject submission rejected (400)
        self._post_expect_error("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": s0["expected_email"],
            "ranks": list(range(1, 11)),
        }, 400)
        # Duplicate External 3rd == External 4th rejected (400)
        self._post_expect_error("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": s0["expected_email"],
            "ranks": s0["ranks9"],
            "external3rd": "Music",
            "external4th": "music",
        }, 400)
        # Wrong email (IDOR attempt) rejected (403)
        self._post_expect_error("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": "attacker@wahyan.edu.hk",
            "ranks": s0["ranks9"],
        }, 403)

        # B2. 43 of 46 students submit (leave 3 pending, including 0 of the 8 ext3 and keeping absent_from_mm submitted)
        pending_ids = {active_roster_meta[20]["id_str"], active_roster_meta[21]["id_str"], active_roster_meta[22]["id_str"]}
        for m in active_roster_meta:
            if m["id_str"] in pending_ids:
                continue
            self._post_json("/api/student-portal/submit-stage1", {
                "student_id": m["id_str"],
                "email": m["expected_email"],
                "ranks": m["ranks9"],
                "mathModule": m["math_module"],
                "external3rd": m["ext3"],
                "external4th": m["ext4"],
            })

        # Unlimited edits before deadline: s0 updates mathModule and back -> stage1_submit then stage1_update
        first_sub_at = self.store.get_doc(f"submissions/{s0['id_str']}")["submittedAt"]
        self._post_json("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": s0["expected_email"],
            "ranks": s0["ranks9"],
            "mathModule": "M1",
            "external3rd": s0["ext3"],
            "external4th": s0["ext4"],
        })
        updated_s0 = self.store.get_doc(f"submissions/{s0['id_str']}")
        self.assertEqual(updated_s0["submittedAt"], first_sub_at)
        s0_logs = [l for l in self.store.list_docs("auditLogs") if l["studentId"] == s0["id_str"]]
        self.assertIn("stage1_submit", [l["action"] for l in s0_logs])
        self.assertIn("stage1_update", [l["action"] for l in s0_logs])
        # External-3rd audit summary records Top 2 in-school
        self.assertTrue(any("Top 2 in-school:" in l["summary"] for l in s0_logs))
        s10_logs = [l for l in self.store.list_docs("auditLogs") if l["studentId"] == active_roster_meta[10]["id_str"]]
        self.assertTrue(any("Top 3 in-school:" in l["summary"] for l in s10_logs))

        # B3. Strict lockdown after stage1Deadline passes (403) and when stage == 'closed' (403)
        past_iso = (datetime.now(timezone.utc) - timedelta(minutes=5)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._post_json("/api/portal/push-config", {
            "target": "simulator",
            "config": {**cfg_s1, "stage1Deadline": past_iso},
        })
        self._post_expect_error("/api/student-portal/submit-stage1", {
            "student_id": active_roster_meta[20]["id_str"],
            "email": active_roster_meta[20]["expected_email"],
            "ranks": active_roster_meta[20]["ranks9"],
        }, 403)
        self._post_json("/api/portal/push-config", {
            "target": "simulator",
            "config": {**cfg_s1, "stage": "closed", "stage1Deadline": None},
        })
        self._post_expect_error("/api/student-portal/submit-stage1", {
            "student_id": s0["id_str"],
            "email": s0["expected_email"],
            "ranks": s0["ranks9"],
        }, 403)

        # ===================================================================
        # STAGE C — Pull Stage 1 Submissions -> mathModule & Partial Cohort
        # ===================================================================
        _, status_raw, _ = self._post_json("/api/portal/status", {"target": "simulator"})
        status_doc = json.loads(status_raw)
        self.assertEqual(status_doc["total_roster"], 46)
        self.assertEqual(status_doc["submitted_count"], 43)
        self.assertEqual(status_doc["pending_count"], 3)
        self.assertEqual({x["studentId"] for x in status_doc["missing_students"]}, pending_ids)

        _, pull_raw, _ = self._post_json("/api/portal/pull-stage1", {
            "target": "simulator",
            "save_backup": True,
        })
        pulled = json.loads(pull_raw)
        self.assertEqual(pulled["submitted_count"], 43)
        self.assertEqual(pulled["total_roster"], 46)
        self.assertEqual(pulled["missing_count"], 3)
        self.assertEqual(len(pulled["cohort"]["subjects"]), 9)
        self.assertNotIn("VA", pulled["cohort"]["subjects"])
        self.assertEqual(pulled["cohort"]["reduced_load_students"], 8)
        self.assertEqual(pulled["cohort"]["extra_elective_students"], 4)

        # Download backup CSV via HTTP and re-parse via /api/parse -> math_module MUST survive!
        dl_status, backup_csv_bytes, _ = self._get(pulled["backup_download_url"])
        self.assertEqual(dl_status, 200)
        _, reparse_raw, _ = self._post_json("/api/parse", {
            "filename": pulled["backup_filename"],
            "content_base64": base64.b64encode(backup_csv_bytes).decode("ascii"),
        })
        reparsed_cohort = json.loads(reparse_raw)
        canon_map = {"M1": "M1", "M2": "M2", "Prefer M1": "M1>M2", "Prefer M2": "M2>M1", "Neither": "", "": ""}
        expected_math_choice_by_id = {
            m["id_str"]: canon_map[m["math_module"]] for m in active_roster_meta if m["id_str"] not in pending_ids
        }
        expected_math_by_id = {
            sid: (ch.split(">")[0] if ch else "") for sid, ch in expected_math_choice_by_id.items()
        }
        for st in reparsed_cohort["students"]:
            self.assertEqual(st["math_module"], expected_math_choice_by_id[st["id_str"]])
            self.assertEqual(st["math_module_choice"], expected_math_choice_by_id[st["id_str"]])

        pulled_cohort = pulled["cohort"]

        # Verify in-school subject chosen as External 3rd recomputes cohort seats & reduced_load
        ext_in_store = LocalPortalStore()
        push_portal_config(ext_in_store, {
            "schoolYear": "2026-2027",
            "offeredSubjects": ALL_SUBJECTS_10,
            "external3rdOptions": ["Music", "VA"],
            "stage": "stage1_open",
        })
        push_roster(ext_in_store, nl_parsed["students"][:2])
        # Recreate a historical receipt directly. New VA selections are blocked.
        legacy_path = "submissions/" + meta[0]["id_str"]
        ext_in_store.patch_doc(legacy_path, {"studentId": meta[0]["id_str"], "ranks": list(range(1, 11)), "external3rd": "VA"})
        ext_in_store.patch_doc("submissions/" + meta[1]["id_str"], {
            "studentId": meta[1]["id_str"], "ranks": list(range(1, 11)), "external3rd": "",
        })
        in_pull = pull_stage1_submissions(ext_in_store, backup_dir=None)
        self.assertEqual(in_pull["cohort"]["reduced_load_students"], 1)
        self.assertEqual(in_pull["cohort"]["required_in_school_seats"], 5)
        self.assertEqual(in_pull["cohort"]["external_summary"]["external_3rd_counts"], {"VA": 1})
        self.assertEqual(in_pull["cohort"]["demand"]["Bio"]["top_3"], 1)  # stu0 has k_i=2, so rank 3 Bio excluded

        # ===================================================================
        # STAGE D — Master Marksheet Custom Formulas + Repeaters + Stage 1 Optimization
        # ===================================================================
        _, ord_raw, _ = self._post_json("/api/parse-order", {
            "filename": "F3_Master_Marksheet.csv",
            "content_base64": base64.b64encode(mm_csv).decode("ascii"),
            "students": pulled_cohort["students"],
            "subjects": pulled_cohort["subjects"],
            "formula_overrides": {"Econ": "2 * ENG + MATH", "ICT": "3 * CL + MATH"},
            "tie_breaker": "PHY",
        })
        mm_order = json.loads(ord_raw)
        self.assertEqual(mm_order["detected_format"], "master_marksheet")
        self.assertTrue(mm_order["is_customized"])
        self.assertEqual(mm_order["tie_breaker"], "PHY")
        self.assertIn("order_source_id", mm_order)
        absent_sid = next(m["id_str"] for m in meta if m["absent_from_mm"])
        self.assertEqual([c["id_str"] for c in mm_order["excluded_candidates"]], [absent_sid])

        # Fixed 9-subject class counts with tight capacity for Stage 2 appeal dynamics (44 active students, 8 ext3 -> 124 seats)
        subjects_cfg_9 = [
            {"subject": "Phy", "min_classes": 2, "max_classes": 2, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Chem", "min_classes": 2, "max_classes": 2, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Bio", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Econ", "min_classes": 2, "max_classes": 2, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "BAFS", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Geog", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "Hist", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "C.Hist", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
            {"subject": "ICT", "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]},
        ]
        f4_repeaters = [
            {
                "id_str": "250001", "class": "4H", "num": 1, "name": "Repeater FourH",
                "chi_name": "重讀甲", "ranks": [1, 2, 3, 4, 5, 6, 7, 8, 9],
                "priority_rank": 1, "math_module": "M2",
            },
            {
                "id_str": "250002", "class": "3W", "num": 99, "name": "Repeater NonFourCls",
                "chi_name": "重讀乙", "ranks": [2, 1, 4, 3, 5, 6, 7, 8, 9],
                "priority_rank": 2, "math_module": "M1",
            },
        ]
        expected_math_choice_by_id["250001"] = "M2"
        expected_math_choice_by_id["250002"] = "M1"
        expected_math_by_id["250001"] = "M2"
        expected_math_by_id["250002"] = "M1"
        custom_weights = [100, 90, 80, 40, 20, 10, 5, 0, -25]

        # D1. Compare all WITHOUT custom weights -> 3 scenarios
        _, solve3_raw, _ = self._post_json("/api/solve", {
            "students": pulled_cohort["students"],
            "subjects": pulled_cohort["subjects"],
            "config": {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "all",
                "subjects_config": subjects_cfg_9,
                "excluded_ids": [absent_sid],
                "excluded_reasons": {absent_sid: "Absent from Master Marksheet"},
                "f4_repeaters": f4_repeaters,
            },
            "order": mm_order,
        })
        solve3 = json.loads(solve3_raw)
        self.assertEqual([s["scoring_target"] for s in solve3["scenarios"]], ["tail_penalty", "flat_top3_linear", "linear"])

        # D2. Compare all WITH custom weights -> 4 scenarios
        _, solve4_raw, _ = self._post_json("/api/solve", {
            "students": pulled_cohort["students"],
            "subjects": pulled_cohort["subjects"],
            "config": {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "all",
                "rank_weights": custom_weights,
                "custom_weights_shift_ext3": True,
                "subjects_config": subjects_cfg_9,
                "excluded_ids": [absent_sid],
                "excluded_reasons": {absent_sid: "Absent from Master Marksheet"},
                "f4_repeaters": f4_repeaters,
            },
            "order": mm_order,
        })
        solve4 = json.loads(solve4_raw)
        self.assertEqual(
            [s["scoring_target"] for s in solve4["scenarios"]],
            ["custom_weights", "tail_penalty", "flat_top3_linear", "linear"],
        )
        sc_cw = solve4["scenarios"][0]
        self.assertEqual(sc_cw["n_students"], 44)  # 43 pulled - 1 absent + 2 F4 repeaters
        self.assertEqual(sc_cw["reduced_load_students"], 8)
        self.assertEqual(sc_cw["f4_repeaters_count"], 2)
        self.assertEqual([e["id_str"] for e in sc_cw["excluded_students"]], [absent_sid])
        self.assertNotIn(absent_sid, {s["id_str"] for s in sc_cw["students"]})
        self.assertTrue(sc_cw["formula_customized"])
        self.assertEqual(sc_cw["tie_breaker"], "PHY")
        # math_module_choice & assigned math_module preserved on all 44 students including F4 repeaters!
        for st in sc_cw["students"]:
            self.assertEqual(st["math_module_choice"], expected_math_choice_by_id[st["id_str"]])
            self.assertEqual(st["assigned_math_module"], expected_math_by_id[st["id_str"]])
            self.assertEqual(st["math_module"], expected_math_by_id[st["id_str"]])

        # D3. Strict merit with custom weights + shift_ext3=False -> 0 justified envy, F4 protected at ranks 1..2
        _, sm_raw, _ = self._post_json("/api/solve", {
            "students": pulled_cohort["students"],
            "subjects": pulled_cohort["subjects"],
            "config": {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "strict_merit",
                "scoring_target": "custom_weights",
                "rank_weights": custom_weights,
                "custom_weights_shift_ext3": False,
                "subjects_config": subjects_cfg_9,
                "excluded_ids": [absent_sid],
                "f4_repeaters": f4_repeaters,
            },
            "order": mm_order,
        })
        solve_sm = json.loads(sm_raw)
        sc_sm = solve_sm["scenarios"][0]
        self.assertEqual(sc_sm["justified_envy_count"], 0)
        self.assertFalse(sc_sm["custom_weights_shift_ext3"])
        f4_s1 = {s["id_str"]: s for s in sc_sm["students"] if s["is_f4_repeater"]}
        self.assertEqual(set(f4_s1.keys()), {"250001", "250002"})
        self.assertTrue(all(a["merit_rank"] == 1 for a in f4_s1["250001"]["assignments"]))
        self.assertTrue(all(a["merit_rank"] == 2 for a in f4_s1["250002"]["assignments"]))

        # ===================================================================
        # STAGE E — Stage 1 Exports & Round 1 Portal Publish
        # ===================================================================
        run_id = solve4["run_id"]
        _, s1_xlsx, _ = self._get(f"/api/export/xlsx?run_id={run_id}&scenario={sc_cw['slug']}")
        _, s1_zip, _ = self._get(f"/api/export/zip?run_id={run_id}&scenario={sc_cw['slug']}")
        _, s1_comp_csv, _ = self._get(f"/api/export/csv?run_id={run_id}&scenario={sc_cw['slug']}&kind=comparison")
        _, s1_stu_csv, _ = self._get(f"/api/export/csv?run_id={run_id}&scenario={sc_cw['slug']}&kind=students")

        sheets_s1 = dict(read_spreadsheet_sheets(s1_xlsx, "round1.xlsx"))
        self.assertIn("Summary", sheets_s1)
        self.assertIn("All Students", sheets_s1)
        self.assertIn("Excluded_Students", sheets_s1)
        summary_text = "\n".join(" ".join(str(c) for c in row) for row in sheets_s1["Summary"])
        self.assertIn("Custom Point Weights", summary_text)
        self.assertIn("Marksheet Formula Rules (Custom)", summary_text)
        self.assertIn("2 * ENG + MATH", summary_text)
        self.assertIn("PHY", summary_text)

        all_stu_hdr = sheets_s1["All Students"][0]
        self.assertIn("Math_Choice", all_stu_hdr)
        self.assertIn("Math_Module", all_stu_hdr)
        self.assertIn("Math_Status", all_stu_hdr)
        self.assertIn("Math_Order", all_stu_hdr)
        mc_col = all_stu_hdr.index("Math_Choice")
        mm_col = all_stu_hdr.index("Math_Module")
        id_col = all_stu_hdr.index("ID")
        xlsx_math_map = {str(r[id_col]): str(r[mm_col] or "") for r in sheets_s1["All Students"][1:]}
        xlsx_choice_map = {str(r[id_col]): str(r[mc_col] or "") for r in sheets_s1["All Students"][1:]}
        for sid, exp_mm in expected_math_by_id.items():
            if sid == absent_sid:
                continue
            self.assertEqual(xlsx_math_map[sid], exp_mm)
            self.assertEqual(xlsx_choice_map[sid], expected_math_choice_by_id[sid])

        with zipfile.ZipFile(io.BytesIO(s1_zip), "r") as zf:
            names = set(zf.namelist())
            self.assertIn("comparison_summary.csv", names)
            self.assertIn("excluded_students.csv", names)
        self.assertIn("Custom_Points", s1_comp_csv.decode("utf-8-sig").splitlines()[0])
        self.assertIn("Math_Module", s1_stu_csv.decode("utf-8-sig").splitlines()[0])

        # Also push F4 repeaters to portal roster so they can view Round 1 / appeal in Stage 2
        push_roster(self.store, f4_repeaters)
        rejected = self._post_expect_error("/api/portal/publish-round1", {
            "target": "simulator", "scenario": sc_cw,
        }, 400)
        self.assertIn("Missing results for 3 students", rejected["error"])
        self.assertFalse(self.store.list_docs("results"))
        # The remaining round-trip fixture represents a different, fully covered
        # roster. Keep its 44 allocations and contested appeal seats unchanged.
        for sid in pending_ids:
            self.store.delete_doc(f"students/{sid}")
        _, pub1_raw, _ = self._post_json("/api/portal/publish-round1", {
            "target": "simulator",
            "scenario": sc_cw,
            "flip_stage": "round1_published",
        })
        pub1 = json.loads(pub1_raw)
        self.assertEqual(pub1["published_count"], 44)
        self.assertEqual(pub1["stage"], "round1_published")

        for rdoc in self.store.list_docs("results"):
            assert_outbound_safe(rdoc, context=f"r1/{rdoc['studentId']}")
            self.assertEqual(set(rdoc.keys()), ALLOWED_RESULT_KEYS)
            self.assertTrue(_collect_all_keys(rdoc).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))
        ext3_r1_doc = self.store.get_doc(f"results/{s0['id_str']}")
        ext_slots = [a for a in ext3_r1_doc["round1Assignments"] if a["isExternal"]]
        self.assertEqual(len(ext_slots), 1)
        self.assertEqual(ext_slots[0]["subject"], "Free (Music External)")

        # ===================================================================
        # STAGE F — Stage 1 -> Stage 2 Seam (Saved .xlsx Reload AND Live Handoff)
        # ===================================================================
        # F1. Saved .xlsx reload into Stage 2
        _, reload_raw, _ = self._post_json("/api/stage2/parse-round1", {
            "filename": "Subject_Allocation_round1.xlsx",
            "content_base64": base64.b64encode(s1_xlsx).decode("ascii"),
        })
        bl_reload = json.loads(reload_raw)["baseline"]
        self.assertEqual(bl_reload["warnings"], [])
        self.assertEqual(bl_reload["subjects"], OFFERED_9)
        self.assertEqual(len(bl_reload["subjects"]), 9)
        self.assertEqual(bl_reload["total_students"], 44)
        self.assertEqual(bl_reload["reduced_load_students"], 8)
        self.assertEqual(bl_reload["extra_elective_students"], 4)
        self.assertEqual(bl_reload["f4_repeaters_count"], 2)
        self.assertEqual([e["id_str"] for e in bl_reload["excluded_students"]], [absent_sid])
        self.assertTrue(all(bc["cap"] == 16 for bc in bl_reload["block_classes"]))
        self.assertEqual(len(bl_reload["block_classes"]), 12)  # 2+2+1+2+1+1+1+1+1

        reload_by_id = {s["id_str"]: s for s in bl_reload["students"]}
        # F4 repeaters keep is_f4_repeater AND recovered priority_rank 1 & 2!
        self.assertTrue(reload_by_id["250001"]["is_f4_repeater"])
        self.assertEqual(reload_by_id["250001"]["priority_rank"], 1)
        self.assertTrue(reload_by_id["250002"]["is_f4_repeater"])
        self.assertEqual(reload_by_id["250002"]["priority_rank"], 2)
        # External-3rd students keep k_i = 2 and External slot
        for m in active_roster_meta[:8]:
            rs = reload_by_id[m["id_str"]]
            self.assertEqual(rs["required_electives"], 2)
            self.assertEqual(sum(1 for a in rs["round1_assignments"] if a["is_external"]), 1)
            self.assertIn(m["ext3"], rs["external_3rd"])
        # Both math_module_choice and assigned math_module survived saved .xlsx reload!
        for sid, rs in reload_by_id.items():
            self.assertEqual(rs["math_module"], expected_math_by_id[sid])
            self.assertEqual(rs["assigned_math_module"], expected_math_by_id[sid])
            self.assertEqual(rs["math_module_choice"], expected_math_choice_by_id[sid])

        # F2. Live handoff preserves custom Master Marksheet formula order into Stage 2
        _, live_raw, _ = self._post_json("/api/stage2/baseline-from-scenario", {
            "scenario": sc_cw,
            "order": solve4["effective_order"],
            "cohort": pulled_cohort,
        })
        bl_live = json.loads(live_raw)["baseline"]
        self.assertTrue(bl_live["merit_active"])
        self.assertTrue(bl_live["order"]["is_customized"])
        self.assertEqual(bl_live["order"]["tie_breaker"], "PHY")
        self.assertEqual(bl_live["order"]["active_formulas"]["Econ"], "2 * ENG + MATH")
        self.assertEqual(bl_live["order"]["order_ranks"]["250001"]["Econ"], 1)
        self.assertEqual(bl_live["order"]["order_ranks"]["250002"]["Econ"], 2)
        for st in bl_live["students"]:
            self.assertEqual(st["math_module"], expected_math_by_id[st["id_str"]])

        # ===================================================================
        # STAGE G — Stage 2 Appeals Portal -> Pull Appeals -> Stage 2 MILP
        # ===================================================================
        future_s2 = (datetime.now(timezone.utc) + timedelta(hours=6)).strftime("%Y-%m-%dT%H:%M:%SZ")
        self._post_json("/api/portal/push-config", {
            "target": "simulator",
            "config": {**cfg_s1, "stage": "stage2_open", "stage2Deadline": future_s2},
        })

        live_by_id = {s["id_str"]: s for s in bl_live["students"]}
        ext3_stu = live_by_id[s0["id_str"]]
        ext3_held = [a["subject"] for a in ext3_stu["round1_assignments"] if not a["is_external"]]
        ext3_open_add = next(s for s in OFFERED_9 if s not in ext3_held)

        # Pick 3 full-load F3 students for: (1) normal swap, (2) drop to External 3rd, (3) edit + withdraw
        full_stus = [s for s in bl_live["students"] if s["required_electives"] == 3 and not s["is_f4_repeater"]]
        stu_norm, stu_drop_ext, stu_withdraw, stu_force_rej = full_stus[0], full_stus[1], full_stus[2], full_stus[3]
        norm_held = [a["subject"] for a in stu_norm["round1_assignments"] if not a["is_external"]]
        norm_add = next(s for s in OFFERED_9 if s not in norm_held)
        drop_ext_held = [a["subject"] for a in stu_drop_ext["round1_assignments"] if not a["is_external"]]
        wd_held = [a["subject"] for a in stu_withdraw["round1_assignments"] if not a["is_external"]]
        wd_add = next(s for s in OFFERED_9 if s not in wd_held)
        fr_held = [a["subject"] for a in stu_force_rej["round1_assignments"] if not a["is_external"]]
        fr_add = next(s for s in OFFERED_9 if s not in fr_held)

        # G1. Unoffered VA rejected (400), DROP_NONE -> ADD_EXTERNAL_3RD rejected (400), ANY override key rejected (403)
        self._post_expect_error("/api/student-portal/submit-appeal", {
            "student_id": stu_norm["id_str"],
            "dropSubject": norm_held[0],
            "addSubject": "VA",
        }, 400)
        self._post_expect_error("/api/student-portal/submit-appeal", {
            "student_id": ext3_stu["id_str"],
            "dropSubject": DROP_NONE,
            "addSubject": ADD_EXTERNAL_3RD,
        }, 400)
        for bad_ov in ("force_approve", "auto", "", None):
            self._post_expect_error("/api/student-portal/submit-appeal", {
                "student_id": stu_norm["id_str"],
                "dropSubject": norm_held[0],
                "addSubject": norm_add,
                "override": bad_ov,
            }, 403)

        # Submit, update, and withdraw before stage2Deadline
        self._post_json("/api/student-portal/submit-appeal", {
            "student_id": stu_withdraw["id_str"],
            "dropSubject": wd_held[0],
            "addSubject": wd_add,
            "note": "First draft",
        })
        self._post_json("/api/student-portal/submit-appeal", {
            "student_id": stu_withdraw["id_str"],
            "dropSubject": wd_held[1],
            "addSubject": wd_add,
            "note": "Edited draft",
        })
        self._post_json("/api/student-portal/withdraw-appeal", {"student_id": stu_withdraw["id_str"]})
        self.assertIsNone(self.store.get_doc(f"appeals/{stu_withdraw['id_str']}"))
        wd_actions = [l["action"] for l in self.store.list_docs("auditLogs") if l["studentId"] == stu_withdraw["id_str"]]
        self.assertEqual(wd_actions[-3:], ["stage2_submit", "stage2_update", "stage2_withdraw"])

        # Submit active appeals (incl. External-3rd swapping 1 of its 2 in-school subjects)
        self._post_json("/api/student-portal/submit-appeal", {
            "student_id": ext3_stu["id_str"],
            "dropSubject": ext3_held[0],
            "addSubject": ext3_open_add,
            "note": "Swap keeping external 3rd",
        })
        self._post_json("/api/student-portal/submit-appeal", {
            "student_id": stu_drop_ext["id_str"],
            "dropSubject": drop_ext_held[0],
            "addSubject": ADD_EXTERNAL_3RD,
            "note": "Enrolled in external Music",
        })
        # Deadline lockdown on Stage 2
        self._post_json("/api/portal/push-config", {
            "target": "simulator",
            "config": {**cfg_s1, "stage": "stage2_open", "stage2Deadline": past_iso},
        })
        self._post_expect_error("/api/student-portal/submit-appeal", {
            "student_id": stu_norm["id_str"],
            "dropSubject": norm_held[0],
            "addSubject": norm_add,
        }, 403)
        self._post_expect_error("/api/student-portal/withdraw-appeal", {
            "student_id": ext3_stu["id_str"],
        }, 403)

        # Inject a tampered remote doc with override="force_approve" and an invalid stale VA doc directly into store
        self.store.patch_doc(f"appeals/{stu_norm['id_str']}", {
            "studentId": stu_norm["id_str"],
            "email": f"s{stu_norm['id_str']}@wahyan.edu.hk",
            "dropSubject": norm_held[0],
            "addSubject": norm_add,
            "override": "force_approve",
            "note": "Tampered remote doc",
            "submittedAt": "2026-12-05T09:00:00Z",
        })
        self.store.patch_doc(f"appeals/{full_stus[4]['id_str']}", {
            "studentId": full_stus[4]["id_str"],
            "email": f"s{full_stus[4]['id_str']}@wahyan.edu.hk",
            "dropSubject": [a["subject"] for a in full_stus[4]["round1_assignments"] if not a["is_external"]][0],
            "addSubject": "VA",  # Unoffered!
            "submittedAt": "2026-12-05T09:01:00Z",
        })

        # G2. Pull Stage 2 appeals -> tampered override forced to 'auto', invalid VA skipped cleanly
        _, pull2_raw, _ = self._post_json("/api/portal/pull-stage2", {
            "target": "simulator",
            "baseline": bl_live,
        })
        pull2 = json.loads(pull2_raw)
        self.assertEqual(pull2["raw_count"], 4)
        self.assertEqual(len(pull2["appeals"]), 3)
        self.assertEqual(pull2["validation"]["validation"]["error_count"], 1)
        for ap in pull2["appeals"]:
            self.assertEqual(ap["override"], "auto")

        # Add one teacher-side Force Reject appeal
        appeals_to_solve = [
            *pull2["appeals"],
            {
                "appeal_id": "TEACH-FR",
                "student_id": stu_force_rej["id_str"],
                "drop_subject": fr_held[0],
                "add_subject": fr_add,
                "override": "force_reject",
                "note": "Teacher declined",
            },
        ]

        # G3. Solve Stage 2 across modes (0-appeals, strict_lock vs allow_block_swaps, max_appeals vs merit_priority)
        _, s2_zero_raw, _ = self._post_json("/api/stage2/solve", {
            "baseline": bl_live,
            "appeals": [],
            "block_swap_mode": "strict_lock",
            "appeal_priority_mode": "merit_priority",
        })
        s2_zero = json.loads(s2_zero_raw)
        self.assertEqual(s2_zero["summary"]["total_appeals"], 0)
        self.assertEqual(s2_zero["summary"]["granted_appeals"], 0)
        self.assertEqual(s2_zero["summary"]["non_appealing_kept_pct"], 100.0)

        _, s2_strict_raw, _ = self._post_json("/api/stage2/solve", {
            "baseline": bl_live,
            "appeals": appeals_to_solve,
            "block_swap_mode": "strict_lock",
            "appeal_priority_mode": "max_appeals",
        })
        s2_strict = json.loads(s2_strict_raw)
        self.assertEqual(s2_strict["summary"]["silent_block_shifts_students"], 0)

        _, s2_merit_raw, _ = self._post_json("/api/stage2/solve", {
            "baseline": bl_live,
            "appeals": appeals_to_solve,
            "block_swap_mode": "allow_block_swaps",
            "appeal_priority_mode": "merit_priority",
        })
        s2_merit = json.loads(s2_merit_raw)
        self.assertEqual(s2_merit["summary"]["appellant_envy_count"], 0)
        self.assertEqual(s2_merit["summary"]["non_appealing_kept_pct"], 100.0)
        self.assertTrue(s2_merit["formula_customized"])
        self.assertEqual(s2_merit["tie_breaker"], "PHY")

        # External-3rd appellant still has k_i = 2 and 1 External slot
        s2_by_id = {s["id_str"]: s for s in s2_merit["students"]}
        self.assertEqual(s2_by_id[ext3_stu["id_str"]]["required_electives"], 2)
        self.assertEqual(sum(1 for a in s2_by_id[ext3_stu["id_str"]]["assignments"] if a["is_external"]), 1)
        # Drop-to-External-3rd student has clean external_elective label (no "External 3rd (3rd)")
        self.assertEqual(s2_by_id[stu_drop_ext["id_str"]]["required_electives"], 2)
        self.assertEqual(s2_by_id[stu_drop_ext["id_str"]]["external_elective"], "External (3rd)")
        # math_module preserved on all 44 final students!
        for sid, fst in s2_by_id.items():
            self.assertEqual(fst["math_module"], expected_math_by_id[sid])

        # Force Approve IIS conflict check (409 Conflict when 2 students force-approved into 0-vacancy subject)
        target_subj = OFFERED_9[0]
        non_holders = [
            s for s in bl_live["students"]
            if target_subj not in {a["subject"] for a in s["round1_assignments"] if not a["is_external"]}
        ][:2]
        tight_caps = {
            f"{bc['block']}::{bc['subject']}": max(1, bc["enrolled"])
            for bc in bl_live["block_classes"]
            if bc["subject"] == target_subj
        }
        conflict_resp = self._post_expect_error("/api/stage2/solve", {
            "baseline": bl_live,
            "appeals": [
                {
                    "student_id": non_holders[0]["id_str"],
                    "drop_subject": next(a["subject"] for a in non_holders[0]["round1_assignments"] if not a["is_external"]),
                    "add_subject": target_subj,
                    "override": "force_approve",
                },
                {
                    "student_id": non_holders[1]["id_str"],
                    "drop_subject": next(a["subject"] for a in non_holders[1]["round1_assignments"] if not a["is_external"]),
                    "add_subject": target_subj,
                    "override": "force_approve",
                },
            ],
            "class_caps_override": tight_caps,
        }, 409)
        self.assertIn("conflicts", conflict_resp)
        self.assertTrue(len(conflict_resp["conflicts"]) >= 1)

        # ===================================================================
        # STAGE H — Stage 2 Exports & Final Portal Publish
        # ===================================================================
        _, pubf_raw, _ = self._post_json("/api/portal/publish-final", {
            "target": "simulator",
            "stage2_result": s2_merit,
            "baseline": bl_live,
            "flip_stage": "final_published",
        })
        pubf = json.loads(pubf_raw)
        self.assertEqual(pubf["published_count"], 44)
        self.assertEqual(pubf["stage"], "final_published")

        for rdoc in self.store.list_docs("results"):
            assert_outbound_safe(rdoc, context=f"final/{rdoc['studentId']}")
            self.assertEqual(set(rdoc.keys()), ALLOWED_RESULT_KEYS)
            self.assertTrue(_collect_all_keys(rdoc).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))

        # Force-rejected student receives honest neutral message (not false capacity explanation!)
        fr_doc = self.store.get_doc(f"results/{stu_force_rej['id_str']}")
        self.assertEqual(fr_doc["appealStatus"], "Declined")
        self.assertIn("was not approved", fr_doc["appealExplanation"])
        self.assertNotIn("capacity", fr_doc["appealExplanation"].lower())

        # Drop-to-External-3rd student gets clean "Free (External 3rd)" (no doubled "External")
        de_doc = self.store.get_doc(f"results/{stu_drop_ext['id_str']}")
        de_ext = [a for a in de_doc["finalAssignments"] if a["isExternal"]]
        self.assertEqual(len(de_ext), 1)
        self.assertEqual(de_ext[0]["subject"], "Free (External 3rd)")

        # Export Stage 2 .xlsx & .zip via HTTP and verify round-trip parsing + Math_Module
        s2_run_id = s2_merit["run_id"]
        _, s2_xlsx, _ = self._get(f"/api/stage2/export/xlsx?run_id={s2_run_id}")
        _, s2_zip, _ = self._get(f"/api/stage2/export/zip?run_id={s2_run_id}")

        s2_sheets = dict(read_spreadsheet_sheets(s2_xlsx, "stage2.xlsx"))
        for req_sheet in ("Appeal_Summary", "Appeal_Audit", "Timetable_Changes", "All_Students_Final", "Block_Rosters_Final", "Excluded_Students"):
            self.assertIn(req_sheet, s2_sheets)
        fin_hdr = s2_sheets["All_Students_Final"][0]
        self.assertIn("Math_Module", fin_hdr)
        f_mm_col = fin_hdr.index("Math_Module")
        f_id_col = fin_hdr.index("ID")
        s2_xlsx_math = {str(r[f_id_col]): str(r[f_mm_col] or "") for r in s2_sheets["All_Students_Final"][1:]}
        for sid, fst in s2_by_id.items():
            self.assertEqual(s2_xlsx_math[sid], expected_math_by_id[sid])

        with zipfile.ZipFile(io.BytesIO(s2_zip), "r") as zf:
            znames = set(zf.namelist())
            self.assertTrue({
                "appeal_audit.csv", "timetable_changes.csv", "class_enrollment.csv",
                "all_students_final.csv", "block_rosters_final.csv", "excluded_students.csv",
            }.issubset(znames))
            self.assertIn("Math_Module", zf.read("all_students_final.csv").decode("utf-8-sig").splitlines()[0])

        # Stage 2 exported .xlsx can itself reload cleanly through parse_round1_result
        reloaded_s2 = parse_round1_result(s2_xlsx, "stage2_final.xlsx")
        self.assertEqual(reloaded_s2["total_students"], 44)
        self.assertEqual(reloaded_s2["subjects"], OFFERED_9)
        self.assertEqual(
            {s["id_str"]: s["math_module"] for s in reloaded_s2["students"]}[s0["id_str"]],
            expected_math_by_id[s0["id_str"]],
        )

    def test_cyclic_2way_and_3way_swap_privacy_firewall(self) -> None:
        """Full-capacity 2-way & 3-way cyclic swap chains leak zero classmate names/marks to Firestore."""
        subjects = ["Phy", "Chem", "Bio", "Econ", "Hist"]
        # 5 students across 3 blocks X1/X2/X3; 3-way cycle on X1 (Phy->Chem->Bio->Phy) + 2-way cycle on X2 (Econ<->Hist)
        baseline = {
            "source": "stage1_live",
            "scenario_label": "Cyclic Swap Audit",
            "block_names": ["X1", "X2", "X3"],
            "n_blocks": 3,
            "subjects": subjects,
            "excluded_subjects": [],
            "excluded_students": [],
            "f4_repeaters_count": 0,
            "ranks_shifted": False,
            "has_preference_ranks": True,
            "has_external_electives": False,
            "reduced_load_students": 0,
            "extra_elective_students": 0,
            "total_students": 5,
            "classes": ["3A"],
            "class_counts": {"3A": 5},
            "block_classes": [
                {"block": "X1", "block_idx": 0, "subject": "Phy", "sections": 1, "per_section_cap": 1, "cap": 1, "enrolled": 1, "section_labels": ["Phy"]},
                {"block": "X1", "block_idx": 0, "subject": "Chem", "sections": 1, "per_section_cap": 1, "cap": 1, "enrolled": 1, "section_labels": ["Chem"]},
                {"block": "X1", "block_idx": 0, "subject": "Bio", "sections": 1, "per_section_cap": 1, "cap": 1, "enrolled": 1, "section_labels": ["Bio"]},
                {"block": "X1", "block_idx": 0, "subject": "Econ", "sections": 1, "per_section_cap": 1, "cap": 1, "enrolled": 1, "section_labels": ["Econ"]},
                {"block": "X1", "block_idx": 0, "subject": "Hist", "sections": 1, "per_section_cap": 1, "cap": 1, "enrolled": 1, "section_labels": ["Hist"]},
                {"block": "X2", "block_idx": 1, "subject": "Econ", "sections": 1, "per_section_cap": 3, "cap": 3, "enrolled": 3, "section_labels": ["Econ"]},
                {"block": "X2", "block_idx": 1, "subject": "Phy", "sections": 1, "per_section_cap": 2, "cap": 2, "enrolled": 2, "section_labels": ["Phy"]},
                {"block": "X3", "block_idx": 2, "subject": "Hist", "sections": 1, "per_section_cap": 3, "cap": 3, "enrolled": 3, "section_labels": ["Hist"]},
                {"block": "X3", "block_idx": 2, "subject": "Chem", "sections": 1, "per_section_cap": 2, "cap": 2, "enrolled": 2, "section_labels": ["Chem"]},
            ],
            "subject_caps": {s: 3 for s in subjects},
            "subject_cutoffs": {},
            "merit_active": False,
            "merit_value_type": None,
            "order": None,
            "warnings": [],
            "students": [
                {"class": "3A", "num": 1, "id": 9001, "id_str": "9001", "name": "Alice Zephyr", "chi_name": "甲", "required_electives": 3, "external_3rd": [], "external_4th": [], "external_elective": "", "math_module": "M1", "ranks": [2, 1, 3, 4, 5], "round1_assignments": [{"block": "X1", "subject": "Phy", "is_external": False, "rank": 2, "rank_ordinal": "2nd"}, {"block": "X2", "subject": "Econ", "is_external": False, "rank": 4, "rank_ordinal": "4th"}, {"block": "X3", "subject": "Hist", "is_external": False, "rank": 5, "rank_ordinal": "5th"}]},
                {"class": "3A", "num": 2, "id": 9002, "id_str": "9002", "name": "Boris Quartz", "chi_name": "乙", "required_electives": 3, "external_3rd": [], "external_4th": [], "external_elective": "", "math_module": "M2", "ranks": [3, 2, 1, 4, 5], "round1_assignments": [{"block": "X1", "subject": "Chem", "is_external": False, "rank": 2, "rank_ordinal": "2nd"}, {"block": "X2", "subject": "Econ", "is_external": False, "rank": 4, "rank_ordinal": "4th"}, {"block": "X3", "subject": "Hist", "is_external": False, "rank": 5, "rank_ordinal": "5th"}]},
                {"class": "3A", "num": 3, "id": 9003, "id_str": "9003", "name": "Clara Nimbus", "chi_name": "丙", "required_electives": 3, "external_3rd": [], "external_4th": [], "external_elective": "", "math_module": "M1", "ranks": [1, 3, 2, 4, 5], "round1_assignments": [{"block": "X1", "subject": "Bio", "is_external": False, "rank": 2, "rank_ordinal": "2nd"}, {"block": "X2", "subject": "Econ", "is_external": False, "rank": 4, "rank_ordinal": "4th"}, {"block": "X3", "subject": "Hist", "is_external": False, "rank": 5, "rank_ordinal": "5th"}]},
                {"class": "3A", "num": 4, "id": 9004, "id_str": "9004", "name": "Darius Cobalt", "chi_name": "丁", "required_electives": 3, "external_3rd": [], "external_4th": [], "external_elective": "", "math_module": "", "ranks": [3, 4, 5, 2, 1], "round1_assignments": [{"block": "X1", "subject": "Econ", "is_external": False, "rank": 2, "rank_ordinal": "2nd"}, {"block": "X2", "subject": "Phy", "is_external": False, "rank": 3, "rank_ordinal": "3rd"}, {"block": "X3", "subject": "Chem", "is_external": False, "rank": 4, "rank_ordinal": "4th"}]},
                {"class": "3A", "num": 5, "id": 9005, "id_str": "9005", "name": "Elena Velvet", "chi_name": "戊", "required_electives": 3, "external_3rd": [], "external_4th": [], "external_elective": "", "math_module": "Neither", "ranks": [3, 4, 5, 1, 2], "round1_assignments": [{"block": "X1", "subject": "Hist", "is_external": False, "rank": 2, "rank_ordinal": "2nd"}, {"block": "X2", "subject": "Phy", "is_external": False, "rank": 3, "rank_ordinal": "3rd"}, {"block": "X3", "subject": "Chem", "is_external": False, "rank": 4, "rank_ordinal": "4th"}]},
            ],
        }
        appeals = [
            {"student_id": "9001", "drop_subject": "Phy", "add_subject": "Chem"},
            {"student_id": "9002", "drop_subject": "Chem", "add_subject": "Bio"},
            {"student_id": "9003", "drop_subject": "Bio", "add_subject": "Phy"},
            {"student_id": "9004", "drop_subject": "Econ", "add_subject": "Hist"},
            {"student_id": "9005", "drop_subject": "Hist", "add_subject": "Econ"},
        ]
        s2_res = solve_appeals(baseline, appeals, block_swap_mode="strict_lock", appeal_priority_mode="max_appeals")
        self.assertEqual(s2_res["summary"]["granted_appeals"], 5)
        self.assertEqual(s2_res["summary"]["swap_chains"], 5)
        chain_lens = sorted(c["length"] for c in s2_res["swap_chains"])
        self.assertEqual(chain_lens, [2, 3])
        # Local teacher audit mentions classmate names, proving sanitization actually strips them!
        self.assertTrue(any("Boris Quartz" in item["explanation"] for item in s2_res["appeal_audit"]))

        publish_final_results(self.store, s2_res, baseline=baseline, flip_stage="final_published")
        all_names = ["Alice", "Zephyr", "Boris", "Quartz", "Clara", "Nimbus", "Darius", "Cobalt", "Elena", "Velvet"]
        for rdoc in self.store.list_docs("results"):
            assert_outbound_safe(rdoc, context=f"cyc/{rdoc['studentId']}")
            self.assertEqual(rdoc["appealStatus"], "Swapped")
            serialized = json.dumps(rdoc, ensure_ascii=False)
            for token in all_names:
                self.assertNotIn(token, serialized)

    def test_partial_139_of_142_submissions_and_no_math_module_compat(self) -> None:
        """139/142 partial submission pull loads 139 cleanly and reports 3 pending; absent Math Module omits column."""
        roster = [
            {"studentId": str(270001 + i), "class": ["3W", "3Y", "3H", "3K"][i % 4], "num": (i // 4) + 1, "name": f"Pupil {i + 1}"}
            for i in range(142)
        ]
        push_portal_config(self.store, {
            "schoolYear": "2026-2027",
            "offeredSubjects": OFFERED_9,
            "stage": "stage1_open",
        })
        push_roster(self.store, roster)
        for i in range(139):
            self.store.student_submit_stage1(roster[i]["studentId"], {
                "ranks": list(range(1, 10)),
                "mathModule": "",
                "external3rd": "ERS" if i < 8 else "",
            })

        pulled = pull_stage1_submissions(self.store, backup_dir=None)
        self.assertEqual(pulled["total_roster"], 142)
        self.assertEqual(pulled["submitted_count"], 139)
        self.assertEqual(pulled["missing_count"], 3)
        self.assertEqual(len(pulled["cohort"]["students"]), 139)
        self.assertEqual([m["studentId"] for m in pulled["missing_students"]], ["270140", "270141", "270142"])

        # Backwards compatibility: files with NO math_module values omit Math_Module column in Stage 1 & Stage 2 exports
        mini_students = [
            {"class": "3A", "num": i + 1, "id": 100 + i, "id_str": str(100 + i), "name": f"S{i}", "chi_name": "", "ranks": [1, 2, 3, 4], "external_3rd": [], "external_4th": []}
            for i in range(6)
        ]
        mini_subjs = ["Phy", "Chem", "Bio", "Econ"]
        mini_cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "subjects_config": [{"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 6, "block_rule": "spread", "allowed_blocks": [0, 1, 2]} for s in mini_subjs],
        }
        res = solve_scenarios(mini_students, mini_subjs, mini_cfg)
        sc = res["scenarios"][0]
        csv_hdr = build_students_csv_bytes(sc, mini_subjs).decode("utf-8-sig").splitlines()[0]
        self.assertNotIn("Math_Module", csv_hdr)
        xlsx_sheets = dict(read_spreadsheet_sheets(build_xlsx_bytes(sc, mini_subjs), "mini.xlsx"))
        self.assertNotIn("Math_Module", xlsx_sheets["All Students"][0])

        bl = parse_round1_result(build_xlsx_bytes(sc, mini_subjs), "mini.xlsx")
        s2 = solve_appeals(bl, [])
        s2_sheets = dict(read_spreadsheet_sheets(build_stage2_xlsx_bytes(s2), "mini_s2.xlsx"))
        self.assertNotIn("Math_Module", s2_sheets["All_Students_Final"][0])

    def test_frontend_wiring_invariants_for_audit_fixes(self) -> None:
        """Verify stale invalidation, portal select sync, and live student portal refresh hooks exist."""
        app_js = (REPO_ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        # Stale invalidation across Stage 1 setup controls
        self.assertGreaterEqual(app_js.count("setStage1ResultsStale(true)"), 15)
        # Immediate portal bridge sync after solve, scenario switch, Stage 2 baseline, and Stage 2 results
        self.assertGreaterEqual(app_js.count("refreshPortalBridgeUI()"), 7)
        self.assertIn("portal_pull", app_js)
        self.assertIn("R1 cut-offs loaded", app_js)

        student_js = (REPO_ROOT / "firebase" / "public" / "js" / "student.js").read_text(encoding="utf-8")
        self.assertIn("function isExternalSlot(", student_js)
        self.assertIn("nextCfg.stage !== prevStage", student_js)
        self.assertIn("if (!wasExpired && Date.now() > d.getTime())", student_js)
        self.assertIn('const mathSel = $("mathModuleSelect")', student_js)

        # Verify Firestore rules invariants remain intact
        rules = (REPO_ROOT / "firebase" / "firestore.rules").read_text(encoding="utf-8")
        self.assertIn("!('override' in d)", rules)
        self.assertIn("allow update, delete: if false;", rules)
        self.assertIn("request.time <= publicConfig().stage1Deadline", rules)
        self.assertIn("request.time <= publicConfig().stage2Deadline", rules)


if __name__ == "__main__":
    unittest.main()
