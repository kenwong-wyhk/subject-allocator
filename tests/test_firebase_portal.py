"""Comprehensive tests for Option A Firebase Student Portal, Privacy Firewall, and Local Simulator."""

from __future__ import annotations

import json
import os
import re
import shutil
import ssl
import subprocess
import sys
import tempfile
import threading
import types
import unittest
import urllib.error
import urllib.parse
import urllib.request
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any
from unittest import mock

from tests.fixtures import FORM_A_PATH

from allocator.appeals import solve_appeals
from allocator.firebase_sync import (
    ALLOWED_ASSIGNMENT_KEYS,
    ALLOWED_PUBLIC_CONFIG_KEYS,
    ALLOWED_RESULT_KEYS,
    ALLOWED_ROSTER_KEYS,
    ALLOWED_SUBMISSION_KEYS,
    DEFAULT_EXTERNAL_4TH_OPTIONS,
    DEFAULT_OFFERED_SUBJECTS,
    FORBIDDEN_SENSITIVE_KEYS,
    FirestoreError,
    FirestoreRestClient,
    FirestoreTimestamp,
    LocalPortalStore,
    PrivacyViolationError,
    _build_verified_ssl_context,
    assert_outbound_safe,
    clear_portal_data,
    derive_offered_subjects,
    fetch_submission_status,
    firestore_doc_to_py,
    parse_firebase_config_input,
    publish_final_results,
    publish_round1_results,
    pull_stage1_submissions,
    pull_stage2_appeals,
    push_portal_config,
    push_roster,
    push_submissions_from_cohort,
    py_to_firestore_fields,
    remap_ranks_for_offered_subjects,
    sanitize_appeal_explanation,
    sanitize_public_config_doc,
    sanitize_result_doc,
    sanitize_student_roster_doc,
    validate_choice_submission,
)
from allocator.parsers import (
    baseline_from_stage1_scenario,
    parse_allocation_order,
    parse_student_choices,
    parse_student_roster,
)
from allocator.sample_data import generate_sample_csvs
from allocator.solver import solve_scenarios
from app import _seed_local_portal_sample, create_server

REPO_ROOT = Path(__file__).resolve().parent.parent


def _collect_all_keys(obj: Any) -> set[str]:
    """Recursively collect every dict key name (lowercased) inside a nested payload."""
    keys: set[str] = set()
    if isinstance(obj, dict):
        for k, v in obj.items():
            keys.add(str(k).lower())
            keys.update(_collect_all_keys(v))
    elif isinstance(obj, list):
        for item in obj:
            keys.update(_collect_all_keys(item))
    return keys


class MockFirestoreServer:
    """In-process pure-stdlib HTTP mock of Cloud Firestore v1 REST API."""

    def __init__(
        self,
        project_id: str = "demo-wyhk-portal",
        expected_token: str = "test-id-token",
        support_commit: bool = True,
        max_commit_writes: int | None = None,
    ) -> None:
        self.project_id = project_id
        self.expected_token = expected_token
        self.support_commit = support_commit
        self.max_commit_writes = max_commit_writes
        self.commit_batch_sizes: list[int] = []
        self.docs: dict[str, dict[str, Any]] = {}  # "collection/docId" -> raw REST fields dict
        self.lock = threading.Lock()
        self.prefix = f"/v1/projects/{project_id}/databases/(default)/documents"
        self.doc_name_prefix = f"projects/{project_id}/databases/(default)/documents"

        parent = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
                return

            def _send(self, code: int, body: dict[str, Any]) -> None:
                raw = json.dumps(body).encode("utf-8")
                self.send_response(code)
                self.send_header("Content-Type", "application/json; charset=utf-8")
                self.send_header("Content-Length", str(len(raw)))
                self.end_headers()
                self.wfile.write(raw)

            def _check_auth(self) -> bool:
                if not parent.expected_token:
                    return True
                hdr = self.headers.get("Authorization", "")
                if hdr != f"Bearer {parent.expected_token}":
                    self._send(HTTPStatus.UNAUTHORIZED, {"error": {"message": "Invalid Bearer token"}})
                    return False
                return True

            def _read_body(self) -> dict[str, Any]:
                n = int(self.headers.get("Content-Length", "0"))
                return json.loads(self.rfile.read(n).decode("utf-8")) if n > 0 else {}

            def do_GET(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                if not parsed.path.startswith(parent.prefix):
                    self._send(HTTPStatus.NOT_FOUND, {"error": {"message": "Unknown prefix"}})
                    return
                rel = parsed.path[len(parent.prefix) :].strip("/")
                parts = [urllib.parse.unquote(p) for p in rel.split("/") if p]
                if len(parts) == 2:
                    key = f"{parts[0]}/{parts[1]}"
                    with parent.lock:
                        fields = parent.docs.get(key)
                    if fields is None:
                        self._send(HTTPStatus.NOT_FOUND, {"error": {"message": f"{key} not found"}})
                        return
                    self._send(HTTPStatus.OK, {"name": f"{parent.doc_name_prefix}/{key}", "fields": fields})
                    return
                if len(parts) == 1:
                    col = parts[0]
                    qs = urllib.parse.parse_qs(parsed.query)
                    page_size = int(qs.get("pageSize", ["300"])[0])
                    start_idx = int(qs.get("pageToken", ["0"])[0])
                    with parent.lock:
                        matched = sorted(
                            ((k, v) for k, v in parent.docs.items() if k.startswith(f"{col}/")),
                            key=lambda kv: kv[0],
                        )
                    page = matched[start_idx : start_idx + page_size]
                    out: dict[str, Any] = {
                        "documents": [
                            {"name": f"{parent.doc_name_prefix}/{k}", "fields": v}
                            for k, v in page
                        ]
                    }
                    if start_idx + page_size < len(matched):
                        out["nextPageToken"] = str(start_idx + page_size)
                    self._send(HTTPStatus.OK, out)
                    return
                self._send(HTTPStatus.BAD_REQUEST, {"error": {"message": f"Bad path: {rel}"}})

            def do_PATCH(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                rel = parsed.path[len(parent.prefix) :].strip("/")
                parts = [urllib.parse.unquote(p) for p in rel.split("/") if p]
                if len(parts) != 2:
                    self._send(HTTPStatus.BAD_REQUEST, {"error": {"message": "Expected collection/docId"}})
                    return
                key = f"{parts[0]}/{parts[1]}"
                body = self._read_body()
                fields = body.get("fields") or {}
                qs = urllib.parse.parse_qs(parsed.query)
                mask = qs.get("updateMask.fieldPaths")
                with parent.lock:
                    if mask and key in parent.docs:
                        merged = dict(parent.docs[key])
                        for f in mask:
                            if f in fields:
                                merged[f] = fields[f]
                        parent.docs[key] = merged
                    else:
                        parent.docs[key] = fields
                    saved = parent.docs[key]
                self._send(HTTPStatus.OK, {"name": f"{parent.doc_name_prefix}/{key}", "fields": saved})

            def do_POST(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                if parsed.path == f"{parent.prefix}:commit":
                    if not parent.support_commit:
                        self._send(HTTPStatus.NOT_IMPLEMENTED, {"error": {"message": ":commit disabled"}})
                        return
                    body = self._read_body()
                    writes = body.get("writes") or []
                    with parent.lock:
                        parent.commit_batch_sizes.append(len(writes))
                        limit = parent.max_commit_writes
                    if limit is not None and len(writes) > limit:
                        self._send(
                            HTTPStatus.FORBIDDEN,
                            {"error": {"message": "Missing or insufficient permissions."}},
                        )
                        return
                    with parent.lock:
                        for w in writes:
                            upd = w.get("update") or {}
                            name = str(upd.get("name") or "")
                            if name.startswith(parent.doc_name_prefix + "/"):
                                key = name[len(parent.doc_name_prefix) + 1 :]
                                parent.docs[key] = upd.get("fields") or {}
                    self._send(HTTPStatus.OK, {"writeResults": [{} for _ in writes]})
                    return

                rel = parsed.path[len(parent.prefix) :].strip("/")
                qs = urllib.parse.parse_qs(parsed.query)
                doc_id = (qs.get("documentId") or [f"auto_{len(parent.docs) + 1}"])[0]
                key = f"{rel}/{doc_id}"
                body = self._read_body()
                fields = body.get("fields") or {}
                with parent.lock:
                    parent.docs[key] = fields
                self._send(HTTPStatus.OK, {"name": f"{parent.doc_name_prefix}/{key}", "fields": fields})

            def do_DELETE(self) -> None:
                if not self._check_auth():
                    return
                parsed = urllib.parse.urlparse(self.path)
                rel = parsed.path[len(parent.prefix) :].strip("/")
                with parent.lock:
                    existed = parent.docs.pop(rel, None) is not None
                if not existed:
                    self._send(HTTPStatus.NOT_FOUND, {"error": {"message": "Not found"}})
                    return
                self._send(HTTPStatus.OK, {})

        ThreadingHTTPServer.allow_reuse_address = True
        self.httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.port = self.httpd.server_address[1]
        self.base_url = f"http://127.0.0.1:{self.port}{self.prefix}"
        self.thread = threading.Thread(target=self.httpd.serve_forever, daemon=True)

    def start(self) -> None:
        self.thread.start()

    def stop(self) -> None:
        self.httpd.shutdown()
        self.httpd.server_close()

    def put_py_doc(self, path: str, data: dict[str, Any]) -> None:
        with self.lock:
            self.docs[path] = py_to_firestore_fields(data)

    def all_py_docs(self) -> dict[str, dict[str, Any]]:
        with self.lock:
            return {k: firestore_doc_to_py({"fields": v}) for k, v in self.docs.items()}


class TestPrivacyFirewall(unittest.TestCase):
    """Strict Option A outbound sanitizer & forbidden-key firewall tests."""

    REQUIRED_SENSITIVE_KEYS = (
        "marks",
        "average_score",
        "merit_rank",
        "order_ranks",
        "cutoff_rank",
        "cutoff_raw",
        "excluded_candidates",
        "is_f4_repeater",
    )

    def test_assert_outbound_safe_blocks_every_sensitive_key(self) -> None:
        for key in self.REQUIRED_SENSITIVE_KEYS:
            with self.subTest(key=key):
                with self.assertRaises(PrivacyViolationError):
                    assert_outbound_safe({"studentId": "260001", key: 123})
                with self.assertRaises(PrivacyViolationError):
                    assert_outbound_safe({"nested": [{"deep": {key: "secret"}}]})

    def test_roster_sanitizer_strips_all_sensitive_fields_and_skips_excluded(self) -> None:
        bloated_student = {
            "class": "3W",
            "num": 12,
            "id": 260012,
            "id_str": "260012",
            "name": "Chan Tai Man",
            "chi_name": "陳大文",
            "ranks": [1, 2, 3, 4],
            "marks": {"Phy": 91.5, "Chem": 88.0},
            "average_score": 89.2,
            "merit_rank": 3,
            "order_ranks": {"Phy": 3},
            "cutoff_rank": 25,
            "cutoff_raw": 71.0,
            "excluded_candidates": ["260099"],
            "is_f4_repeater": True,
            "priority_tier": 1,
            "priority_rank": 1,
            "excluded": False,
        }
        doc = sanitize_student_roster_doc(bloated_student)
        self.assertIsNotNone(doc)
        assert doc is not None
        self.assertEqual(set(doc.keys()), ALLOWED_ROSTER_KEYS)
        self.assertEqual(doc["email"], "s260012@wahyan.edu.hk")
        self.assertEqual(doc["studentId"], "260012")
        self.assertEqual(doc["chiName"], "陳大文")
        self.assertTrue(_collect_all_keys(doc).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))
        self.assertNotIn("ranks", doc)

        # Excluded F3 repeater returns None by default
        bloated_student["excluded"] = True
        self.assertIsNone(sanitize_student_roster_doc(bloated_student))
        # Explicit email preserved when included
        bloated_student["email"] = "custom.alias@wahyan.edu.hk"
        inc = sanitize_student_roster_doc(bloated_student, include_excluded=True)
        self.assertIsNotNone(inc)
        self.assertEqual(inc["email"], "custom.alias@wahyan.edu.hk")

    def test_result_sanitizer_strips_ranks_marks_and_classmate_swap_names(self) -> None:
        bloated_r1 = {
            "id_str": "260003",
            "name": "Wong Wing Kit",
            "marks": {"Phy": 88},
            "average_score": 84.5,
            "is_f4_repeater": False,
            "priority_tier": 2,
            "rank_sum": 3,
            "max_rank": 2,
            "all_ranks": ["2nd", "8th"],
            "external_3rd": ["ERS"],
            "external_elective": "ERS (3rd)",
            "assignments": [
                {"block": "X1", "subject": "ERS (External)", "is_external": True, "external_subject": "ERS", "rank": None, "merit_rank": None, "merit_raw": None},
                {"block": "X2", "subject": "Phy", "is_external": False, "rank": 2, "rank_ordinal": "2nd", "merit_rank": 16, "merit_raw": 88.0},
                {"block": "X3", "subject": "ICT", "is_external": False, "rank": 1, "rank_ordinal": "1st", "merit_rank": 26, "merit_raw": 83.2},
            ],
        }
        r1_doc = sanitize_result_doc(bloated_r1, is_final=False)
        self.assertEqual(set(r1_doc.keys()), ALLOWED_RESULT_KEYS)
        self.assertEqual(r1_doc["round1FreeBlock"], "X1")
        self.assertEqual(r1_doc["round1ExternalLabel"], "ERS (3rd)")
        self.assertIsNone(r1_doc["finalAssignments"])
        for slot in r1_doc["round1Assignments"]:
            self.assertEqual(set(slot.keys()), ALLOWED_ASSIGNMENT_KEYS)
        self.assertTrue(_collect_all_keys(r1_doc).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))

        # Swap-chain audit item containing classmate name & merit/cutoff numbers
        audit_item = {
            "student_id": "260003",
            "drop_subject": "Phy",
            "add_subject": "Bio",
            "status": "swapped",
            "granted": True,
            "granted_subject": "Bio",
            "add_merit_rank": 33,
            "add_merit_raw": 81.1,
            "add_r1_cutoff_rank": 118,
            "add_r1_cutoff_raw": 49.9,
            "explanation": "2-way cyclic swap chain: Wong Wing Kit (Phy->Bio) -> Lee Sze Chai (Bio->Phy)",
        }
        status, expl = sanitize_appeal_explanation([audit_item])
        self.assertEqual(status, "Swapped")
        self.assertNotIn("Lee Sze Chai", expl)
        self.assertNotIn("81.1", expl)
        self.assertNotIn("118", expl)
        self.assertIn("Phy -> Bio", expl)

        # Declined and backup explanations
        st_dec, ex_dec = sanitize_appeal_explanation([{"drop_subject": "Hist", "add_subject": "Econ", "status": "declined", "granted": False}])
        self.assertEqual(st_dec, "Declined")
        self.assertIn("capacity", ex_dec.lower())

        st_bak, ex_bak = sanitize_appeal_explanation([{"drop_subject": "Hist", "add_subject": "Econ", "backup_add": "Geog", "granted_subject": "Geog", "status": "backup_granted", "granted": True}])
        self.assertEqual(st_bak, "Backup Granted")
        self.assertIn("Geog", ex_bak)

    def test_public_config_sanitizer_and_firestore_value_roundtrip(self) -> None:
        cfg = sanitize_public_config_doc(
            {
                "schoolYear": "2026-2027",
                "offeredSubjects": ["Phy", "Chem", "Bio"],
                "stage": "stage1_open",
                "stage1Deadline": "2026-06-30T23:59",
                "stage2Deadline": None,
                "announcement": "Submit before deadline.",
                "marks": {"Phy": 99},  # Must be stripped!
                "cutoff_rank": 10,
            }
        )
        self.assertEqual(set(cfg.keys()), ALLOWED_PUBLIC_CONFIG_KEYS)
        self.assertIsInstance(cfg["stage1Deadline"], FirestoreTimestamp)
        self.assertTrue(cfg["stage1Deadline"].iso_utc.endswith("Z"))

        fields = py_to_firestore_fields(cfg)
        self.assertIn("timestampValue", fields["stage1Deadline"])
        self.assertIn("nullValue", fields["stage2Deadline"])
        back = firestore_doc_to_py({"fields": fields})
        self.assertEqual(back["offeredSubjects"], ["Phy", "Chem", "Bio"])
        self.assertEqual(back["stage"], "stage1_open")
        self.assertTrue(back["askMathModule"])

    def test_parse_firebase_config_js_snippet(self) -> None:
        js = """
        const firebaseConfig = {
          // comment
          apiKey: 'AIzaTestKey123',
          authDomain: "wyhk-demo.firebaseapp.com",
          projectId: "wyhk-demo",
          appId: "1:123:web:abc",
          ignoredSecret: "nope",
        };
        """
        parsed = parse_firebase_config_input(js)
        self.assertEqual(parsed["apiKey"], "AIzaTestKey123")
        self.assertEqual(parsed["projectId"], "wyhk-demo")
        self.assertNotIn("ignoredSecret", parsed)

    def test_rest_client_blocks_forbidden_payload_before_network(self) -> None:
        client = FirestoreRestClient("demo-proj", id_token="tok", base_url="http://127.0.0.1:1")
        with self.assertRaises(PrivacyViolationError):
            client.patch_doc("students/1", {"studentId": "1", "average_score": 88.5})
        with self.assertRaises(PrivacyViolationError):
            client.batch_write_docs([("results/1", {"studentId": "1", "merit_rank": 2})])


class TestMockFirestoreEndToEnd(unittest.TestCase):
    """Full Stage 1 + Stage 2 lifecycle against an in-process mock Firestore REST server."""

    def test_full_stage1_and_stage2_sync_pipeline(self) -> None:
        mock = MockFirestoreServer(project_id="wyhk-e2e", expected_token="teacher-jwt-xyz", support_commit=True)
        mock.start()
        try:
            client = FirestoreRestClient(
                project_id="wyhk-e2e",
                id_token="teacher-jwt-xyz",
                base_url=mock.base_url,
            )

            # 1. Synthetic 24-student cohort + local marks order
            choices_bytes, order_bytes = generate_sample_csvs(seed=77, students_per_class=6)
            orig_cohort = parse_student_choices(choices_bytes, "synth_24.csv")
            subjects = orig_cohort["subjects"]
            excluded_sid = orig_cohort["students"][-1]["id_str"]

            # 2. Push config + roster (skipping 1 excluded F3 repeater)
            cfg_res = push_portal_config(
                client,
                {
                    "schoolYear": "2026-2027",
                    "offeredSubjects": subjects,
                    "external3rdOptions": ["Music", "ERS", "PE"],
                    "external4thOptions": ["VA", "Music", "ERS", "PE"],
                    "askMathModule": True,
                    "stage": "stage1_open",
                    "stage1Deadline": "2027-06-30T16:00:00Z",
                    "announcement": "Test window open.",
                },
                admin_emails=["co.teacher@wahyan.edu.hk"],
            )
            self.assertTrue(cfg_res["ok"])
            self.assertIn("kenwong@wahyan.edu.hk", cfg_res["admins"]["emails"])
            self.assertIn("co.teacher@wahyan.edu.hk", cfg_res["admins"]["emails"])

            roster_res = push_roster(client, orig_cohort["students"], excluded_ids=[excluded_sid])
            self.assertEqual(roster_res["pushed_count"], 23)
            self.assertEqual(roster_res["skipped_excluded"], 1)
            self.assertIsNone(client.get_doc(f"students/{excluded_sid}"))

            # 3. Simulate 20 student Stage 1 submissions (leaving 3 missing), incl. VA external 4th collision
            active_students = [s for s in orig_cohort["students"] if s["id_str"] != excluded_sid]
            for idx, st in enumerate(active_students[:20]):
                ext3 = st["external_3rd"][0] if st.get("external_3rd") else ""
                ext4 = "VA" if idx == 0 else (st["external_4th"][0] if st.get("external_4th") else "")
                mock.put_py_doc(
                    f"submissions/{st['id_str']}",
                    {
                        "studentId": st["id_str"],
                        "email": f"s{st['id_str']}@wahyan.edu.hk",
                        "ranks": st["ranks"],
                        "mathModule": "M2" if idx % 2 == 0 else "Neither",
                        "external3rd": ext3,
                        "external4th": ext4,
                        "submittedAt": FirestoreTimestamp("2026-12-05T02:00:00Z"),
                        "updatedAt": FirestoreTimestamp("2026-12-05T02:05:00Z"),
                    },
                )

            # 4. Check live per-class progress (also exercises pagination with tiny page_size directly)
            paginated = client.list_docs("students", page_size=7)
            self.assertEqual(len(paginated), 23)

            status = fetch_submission_status(client)
            self.assertEqual(status["total_roster"], 23)
            self.assertEqual(status["submitted_count"], 20)
            self.assertEqual(status["pending_count"], 3)
            self.assertEqual(len(status["missing_students"]), 3)
            self.assertEqual(sum(r["submitted"] for r in status["by_class"]), 20)

            # Submit remaining 3 students
            for st in active_students[20:]:
                mock.put_py_doc(
                    f"submissions/{st['id_str']}",
                    {
                        "studentId": st["id_str"],
                        "email": f"s{st['id_str']}@wahyan.edu.hk",
                        "ranks": st["ranks"],
                        "mathModule": "M1",
                        "external3rd": "",
                        "external4th": "",
                        "submittedAt": FirestoreTimestamp("2026-12-05T02:10:00Z"),
                        "updatedAt": FirestoreTimestamp("2026-12-05T02:10:00Z"),
                    },
                )

            # 5. Pull Stage 1 submissions + CSV backup
            with tempfile.TemporaryDirectory() as tmpdir:
                pulled = pull_stage1_submissions(client, backup_dir=Path(tmpdir))
                self.assertEqual(pulled["submitted_count"], 23)
                self.assertEqual(pulled["missing_count"], 0)
                backup_path = Path(pulled["backup_path"])
                self.assertTrue(backup_path.is_file())
                self.assertTrue(backup_path.read_bytes().startswith(b"\xef\xbb\xbf"))

            pulled_cohort = pulled["cohort"]
            self.assertEqual(pulled_cohort["total_students"], 23)
            self.assertEqual(pulled_cohort["subjects"], subjects)
            self.assertIn("VA", pulled_cohort["students"][0]["external_4th"])

            # 6. Attach local Master Marksheet / Marks order & solve Stage 1 MILP locally
            order = parse_allocation_order(
                order_bytes,
                "synth_marks.csv",
                pulled_cohort["students"],
                subjects,
                format_hint="matrix",
                value_type="mark",
            )
            self.assertTrue(order["active"])
            cfg = {
                "block_names": ["X1", "X2", "X3"],
                "allocation_mode": "cohort_satisfaction",
                "scoring_target": "linear",
                "subjects_config": [
                    {
                        "subject": s,
                        "min_classes": 1,
                        "max_classes": 1,
                        "max_class_size": 12,
                        "block_rule": "spread",
                        "allowed_blocks": [0, 1, 2],
                    }
                    for s in subjects
                ],
            }
            s1_res = solve_scenarios(pulled_cohort["students"], subjects, cfg, order_data=order)
            scenario = s1_res["scenarios"][0]

            # 7. Publish Round 1 results
            pub_r1 = publish_round1_results(client, scenario, flip_stage="round1_published")
            self.assertEqual(pub_r1["published_count"], 23)
            self.assertEqual(pub_r1["stage"], "round1_published")
            self.assertEqual(client.get_doc("config/public")["stage"], "round1_published")

            # 8. Carry to Stage 2 baseline & simulate student appeals (incl. tampered `override` field!)
            baseline = baseline_from_stage1_scenario(scenario, order_data=order, cohort_data=pulled_cohort)
            st_a = baseline["students"][0]
            st_b = baseline["students"][1]
            held_a = [a["subject"] for a in st_a["round1_assignments"] if not a["is_external"]]
            held_b = [a["subject"] for a in st_b["round1_assignments"] if not a["is_external"]]
            # Construct a mutual swap if possible, otherwise direct drops/adds
            add_a = next((s for s in held_b if s not in held_a), next(s for s in subjects if s not in held_a))
            add_b = next((s for s in held_a if s not in held_b), next(s for s in subjects if s not in held_b))

            mock.put_py_doc(
                f"appeals/{st_a['id_str']}",
                {
                    "studentId": st_a["id_str"],
                    "email": f"s{st_a['id_str']}@wahyan.edu.hk",
                    "dropSubject": held_a[0],
                    "addSubject": add_a,
                    "backupAdd": None,
                    "override": "force_approve",  # Must be ignored / reset to "auto"!
                    "note": "Prefer science combination",
                    "submittedAt": FirestoreTimestamp("2026-12-06T01:00:00Z"),
                },
            )
            mock.put_py_doc(
                f"appeals/{st_b['id_str']}",
                {
                    "studentId": st_b["id_str"],
                    "email": f"s{st_b['id_str']}@wahyan.edu.hk",
                    "dropSubject": held_b[0],
                    "addSubject": add_b,
                    "backupAdd": None,
                    "note": "Prefer commerce track",
                    "submittedAt": FirestoreTimestamp("2026-12-06T01:05:00Z"),
                },
            )

            # 9. Pull Stage 2 appeals -> assert override forced to auto
            pulled_ap = pull_stage2_appeals(client, baseline)
            self.assertEqual(pulled_ap["raw_count"], 2)
            self.assertEqual(len(pulled_ap["appeals"]), 2)
            for ap in pulled_ap["appeals"]:
                self.assertEqual(ap["override"], "auto")

            # 10. Run Stage 2 MILP locally
            s2_res = solve_appeals(
                baseline=baseline,
                appeals=pulled_ap["appeals"],
                block_swap_mode="allow_block_swaps",
                appeal_priority_mode="merit_priority",
            )
            self.assertTrue(s2_res["ok"])

            # 11. Publish Final Results
            pub_final = publish_final_results(client, s2_res, baseline=baseline, flip_stage="final_published")
            self.assertEqual(pub_final["published_count"], 23)
            self.assertEqual(pub_final["appeals_notified"], 2)
            self.assertEqual(client.get_doc("config/public")["stage"], "final_published")

            # 12. Global zero-leak audit across EVERY document in mock Firestore
            all_docs = mock.all_py_docs()
            for doc_path, doc_data in all_docs.items():
                keys = _collect_all_keys(doc_data)
                leaked = keys.intersection(FORBIDDEN_SENSITIVE_KEYS)
                self.assertEqual(leaked, set(), f"Forbidden key(s) {leaked} leaked into {doc_path}")
                if doc_path.startswith("results/"):
                    self.assertEqual(set(doc_data.keys()), ALLOWED_RESULT_KEYS)
                    self.assertIsNotNone(doc_data["finalAssignments"])
                    for slot in doc_data["round1Assignments"] + doc_data["finalAssignments"]:
                        self.assertEqual(set(slot.keys()), ALLOWED_ASSIGNMENT_KEYS)
                    # Classmate name must never appear in another student's appealExplanation
                    if doc_path == f"results/{st_a['id_str']}":
                        self.assertNotIn(st_b["name"], doc_data["appealExplanation"])
                    if doc_path == f"results/{st_b['id_str']}":
                        self.assertNotIn(st_a["name"], doc_data["appealExplanation"])
        finally:
            mock.stop()

    def test_batch_write_fallback_without_commit(self) -> None:
        mock = MockFirestoreServer(project_id="wyhk-fallback", expected_token="tok", support_commit=False)
        mock.start()
        try:
            client = FirestoreRestClient("wyhk-fallback", id_token="tok", base_url=mock.base_url)
            res = push_roster(
                client,
                [
                    {"id_str": "101", "class": "3A", "num": 1, "name": "Student One", "chi_name": "一"},
                    {"id_str": "102", "class": "3A", "num": 2, "name": "Student Two", "chi_name": "二"},
                ],
            )
            self.assertEqual(res["pushed_count"], 2)
            self.assertEqual(len(client.list_docs("students")), 2)
        finally:
            mock.stop()

    def test_batch_write_docs_splits_on_403_read_limit_and_propagates_small_403(self) -> None:
        def _make_items(count: int) -> list[tuple[str, dict[str, Any]]]:
            return [
                (
                    f"submissions/{260000 + i}",
                    {
                        "studentId": str(260000 + i),
                        "email": f"s{260000 + i}@wahyan.edu.hk",
                        "ranks": [1, 2, 3],
                        "submittedAt": FirestoreTimestamp("2026-12-05T02:00:00Z"),
                    },
                )
                for i in range(1, count + 1)
            ]

        # 1. Bootstrap admin (0 reads/doc): single :commit succeeds with full batch
        srv_ok = MockFirestoreServer(project_id="wyhk-admin", expected_token="tok", max_commit_writes=None)
        srv_ok.start()
        try:
            client = FirestoreRestClient("wyhk-admin", id_token="tok", base_url=srv_ok.base_url)
            written = client.batch_write_docs(_make_items(142), chunk_size=200)
            self.assertEqual(written, 142)
            self.assertEqual(srv_ok.commit_batch_sizes, [142])
        finally:
            srv_ok.stop()

        # 2. Co-teacher hitting Firestore's 20-read batch cap (2 reads/doc -> <= 8 docs succeed)
        srv_cap = MockFirestoreServer(project_id="wyhk-coteacher", expected_token="tok", max_commit_writes=8)
        srv_cap.start()
        try:
            client = FirestoreRestClient("wyhk-coteacher", id_token="tok", base_url=srv_cap.base_url)
            written = client.batch_write_docs(_make_items(142), chunk_size=200)
            self.assertEqual(written, 142)
            self.assertEqual(srv_cap.commit_batch_sizes[0], 142)
            retries = srv_cap.commit_batch_sizes[1:]
            self.assertEqual(retries, [8] * 17 + [6])
            self.assertTrue(all(size <= 8 for size in retries))
            self.assertEqual(len(srv_cap.all_py_docs()), 142)

            # Multi-chunk call stays at <= 8 after the first 403 without extra failing large chunks
            srv_cap.commit_batch_sizes.clear()
            srv_cap.docs.clear()
            written_multi = client.batch_write_docs(_make_items(25), chunk_size=12)
            self.assertEqual(written_multi, 25)
            self.assertEqual(srv_cap.commit_batch_sizes, [12, 8, 4, 8, 5])
            self.assertEqual(len(srv_cap.all_py_docs()), 25)
        finally:
            srv_cap.stop()

        # 3. Genuine 403 when <= 8-doc batch is also rejected propagates cleanly
        srv_deny = MockFirestoreServer(project_id="wyhk-deny", expected_token="tok", max_commit_writes=0)
        srv_deny.start()
        try:
            client = FirestoreRestClient("wyhk-deny", id_token="tok", base_url=srv_deny.base_url)
            # Chunk > 8 retries once with 8 docs, then raises 403 immediately
            with self.assertRaises(FirestoreError) as ctx_large:
                client.batch_write_docs(_make_items(20), chunk_size=200)
            self.assertEqual(ctx_large.exception.status_code, 403)
            self.assertEqual(srv_deny.commit_batch_sizes, [20, 8])

            # Chunk <= 8 does not retry and raises 403 directly
            for n_items, c_size in ((8, 200), (5, 200), (10, 8)):
                srv_deny.commit_batch_sizes.clear()
                with self.subTest(n_items=n_items, chunk_size=c_size):
                    with self.assertRaises(FirestoreError) as ctx_small:
                        client.batch_write_docs(_make_items(n_items), chunk_size=c_size)
                    self.assertEqual(ctx_small.exception.status_code, 403)
                    self.assertEqual(srv_deny.commit_batch_sizes, [min(n_items, c_size)])
        finally:
            srv_deny.stop()


class TestLocalStudentPortalAndTeacherApi(unittest.TestCase):
    """Tests for /student portal static routes, simulator API, and /api/portal/* endpoints."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.tmpdir = tempfile.TemporaryDirectory()
        cls.cfg_path = Path(cls.tmpdir.name) / ".portal_config.json"
        cls.bk_dir = Path(cls.tmpdir.name) / "portal_backups"
        cls.store = LocalPortalStore()
        cls.server = create_server(
            "127.0.0.1",
            0,
            quiet=True,
            portal_config_path=cls.cfg_path,
            portal_backups_dir=cls.bk_dir,
            local_portal=cls.store,
        )
        cls.base = f"http://127.0.0.1:{cls.server.server_address[1]}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()
        cls.tmpdir.cleanup()

    def _get(self, path: str) -> tuple[int, bytes, dict[str, str]]:
        with urllib.request.urlopen(f"{self.base}{path}") as resp:
            return resp.status, resp.read(), dict(resp.headers.items())

    def _post_json(self, path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            return resp.status, json.loads(resp.read().decode("utf-8"))

    def test_student_portal_and_teacher_tab_routes(self) -> None:
        # Teacher app contains 3rd tab & portal bridge buttons
        status, html, _ = self._get("/")
        self.assertEqual(status, 200)
        for token in (
            b"btnStagePortal",
            b"portalWorkspace",
            b"linkOpenStudentPreview",
            b"btnPortalPushRoster",
            b"btnPortalPullStage1",
            b"btnPortalPublishRound1",
            b"btnPortalPullStage2",
            b"btnPortalPublishFinal",
        ):
            self.assertIn(token, html)

        # Student portal HTML, CSS, JS on both /student and /student/
        for route in ("/student", "/student/"):
            status, body, hdrs = self._get(route)
            self.assertEqual(status, 200)
            self.assertIn(b"Elective Subject Portal", body)
            self.assertIn(b"s1ParentDiscussedCheck", body)
            self.assertIn(b"s2ParentDiscussedCheck", body)
            self.assertNotIn(b"btnPrintChoiceSlip", body)
            self.assertNotIn(b"printSlip", body)
            self.assertEqual(hdrs.get("X-Frame-Options"), "DENY")
            self.assertEqual(hdrs.get("X-Content-Type-Options"), "nosniff")
            self.assertIn("Referrer-Policy", hdrs)

        for asset, expected_mime in (
            ("/student/css/student.css", "text/css"),
            ("/student/js/student.js", "application/javascript"),
            ("/css/student.css", "text/css"),
            ("/js/student.js", "application/javascript"),
        ):
            status, body, hdrs = self._get(asset)
            self.assertEqual(status, 200)
            self.assertIn(expected_mime, hdrs.get("Content-Type", ""))
            self.assertGreater(len(body), 200)

    def test_print_slip_removed_and_parent_discussed_consent(self) -> None:
        html = (REPO_ROOT / "firebase" / "public" / "index.html").read_text(encoding="utf-8")
        js = (REPO_ROOT / "firebase" / "public" / "js" / "student.js").read_text(encoding="utf-8")
        css = (REPO_ROOT / "firebase" / "public" / "css" / "student.css").read_text(encoding="utf-8")

        # 1. Print-slip UI, markup, handlers, and print CSS are completely removed
        for tok in ("btnPrintChoiceSlip", "btnPrintResultSlip", "btnPrintReadonlySlip", 'id="printSlip"', "no-print"):
            self.assertNotIn(tok, html)
        for tok in ("window.print(", "triggerPrintSlip", "buildChoicePrintSlipMarkup", "buildResultPrintSlipHtml"):
            self.assertNotIn(tok, js)
        for tok in ("@media print", ".print-slip", ".slip-header", ".no-print"):
            self.assertNotIn(tok, css)
        # Ensure standalone Firebase Hosting portal has zero /static/ references
        self.assertNotIn("/static/", html)

        # 2. Required parent/guardian discussion checkboxes are present in HTML
        self.assertIn('id="s1ParentDiscussedCheck"', html)
        self.assertIn(
            "I have discussed these subject choices with my parent or guardian, and we agree on this submission.",
            html,
        )
        self.assertIn('id="s2ParentDiscussedCheck"', html)
        self.assertIn(
            "I have discussed this appeal with my parent or guardian, and we agree on this request.",
            html,
        )

        # 3. Local simulator rejects explicit parentDiscussed: false (400) and persists parentDiscussed: true
        _seed_local_portal_sample(self.store, include_results=True)
        self._post_json("/api/student-portal/stage", {"stage": "stage1_open"})
        _, picker_raw, _ = self._get("/api/student-portal/roster-picker")
        picker = json.loads(picker_raw.decode("utf-8"))
        st0 = picker["students"][0]
        sid = st0["studentId"]
        m = len(picker["config"]["offeredSubjects"])

        for bad_val in (False, None, "true", 0):
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                self._post_json(
                    "/api/student-portal/submit-stage1",
                    {
                        "student_id": sid,
                        "email": st0["email"],
                        "ranks": list(range(1, m + 1)),
                        "parentDiscussed": bad_val,
                    },
                )
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

        status, ok_resp = self._post_json(
            "/api/student-portal/submit-stage1",
            {
                "student_id": sid,
                "email": st0["email"],
                "ranks": list(range(1, m + 1)),
                "parentDiscussed": True,
            },
        )
        self.assertEqual(status, 200)
        self.assertIs(ok_resp["submission"]["parentDiscussed"], True)

        # Stage 2 appeal rejects parentDiscussed: false (400) and persists parentDiscussed: true
        self._post_json("/api/student-portal/stage", {"stage": "stage2_open"})
        _, me_raw, _ = self._get(f"/api/student-portal/me?student_id={sid}")
        me = json.loads(me_raw.decode("utf-8"))
        held = [a["subject"] for a in me["result"]["round1Assignments"] if not a.get("isExternal")]
        add_cand = next(s for s in me["config"]["offeredSubjects"] if s not in held)

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-appeal",
                {
                    "student_id": sid,
                    "email": st0["email"],
                    "dropSubject": held[0],
                    "addSubject": add_cand,
                    "note": "Need subject for university prerequisite",
                    "parentDiscussed": False,
                },
            )
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # Blank or whitespace-only justification blocked (400)
        for bad_note in ("", "   \n\t "):
            with self.assertRaises(urllib.error.HTTPError) as ctx_note:
                self._post_json(
                    "/api/student-portal/submit-appeal",
                    {
                        "student_id": sid,
                        "email": st0["email"],
                        "dropSubject": held[0],
                        "addSubject": add_cand,
                        "note": bad_note,
                        "parentDiscussed": True,
                    },
                )
            self.assertEqual(ctx_note.exception.code, 400)
            ctx_note.exception.close()

        status_ap, ok_ap = self._post_json(
            "/api/student-portal/submit-appeal",
            {
                "student_id": sid,
                "email": st0["email"],
                "dropSubject": held[0],
                "addSubject": add_cand,
                "note": "Need subject for university prerequisite",
                "parentDiscussed": True,
            },
        )
        self.assertEqual(status_ap, 200)
        self.assertIs(ok_ap["appeal"]["parentDiscussed"], True)
        self.assertEqual(ok_ap["appeal"]["note"], "Need subject for university prerequisite")

        # 4. Firestore rules whitelist parentDiscussed, require true on student writes, keep optional on teacher seeding
        rules = (REPO_ROOT / "firebase" / "firestore.rules").read_text(encoding="utf-8")
        m_stu = re.search(r"function isStudentSubmission\(\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        m_tch = re.search(r"function isValidSubmission\(studentId\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        m_app = re.search(r"function isValidAppeal\(studentId\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        self.assertIsNotNone(m_stu)
        self.assertIsNotNone(m_tch)
        self.assertIsNotNone(m_app)
        assert m_stu is not None and m_tch is not None and m_app is not None
        self.assertIn("'parentDiscussed'", m_stu.group(1))
        self.assertIn("d.parentDiscussed == true", m_stu.group(1))
        self.assertIn("'parentDiscussed'", m_tch.group(1))
        self.assertNotIn("d.parentDiscussed == true", m_tch.group(1))
        self.assertIn("(!('parentDiscussed' in d) || d.parentDiscussed is bool)", m_tch.group(1))
        self.assertIn("'parentDiscussed'", m_app.group(1))
        self.assertIn("d.parentDiscussed == true", m_app.group(1))
        self.assertIn("'note'", m_app.group(1))
        self.assertIn("d.note.trim().size() > 0", m_app.group(1))
        stu_html = (REPO_ROOT / "firebase" / "public" / "index.html").read_text(encoding="utf-8")
        self.assertIn("Justification", stu_html)
        self.assertIn("appealNoteError", stu_html)
        self.assertNotIn("Reason (optional)", stu_html)

    def test_local_portal_config_save_and_load(self) -> None:
        status, saved = self._post_json(
            "/api/portal/config",
            {
                "firebaseConfig": '{"apiKey":"k-test","projectId":"wyhk-local-test","authDomain":"wyhk-local-test.firebaseapp.com"}',
                "schoolDomain": "wahyan.edu.hk",
                "adminEmails": ["teacher2@wahyan.edu.hk"],
                "writeHostingConfig": False,
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(saved["firebaseConfig"]["projectId"], "wyhk-local-test")
        self.assertIn("kenwong@wahyan.edu.hk", saved["adminEmails"])
        self.assertTrue(self.cfg_path.is_file())

        status, raw, _ = self._get("/api/portal/config")
        self.assertEqual(status, 200)
        reloaded = json.loads(raw.decode("utf-8"))
        self.assertEqual(reloaded["firebaseConfig"]["projectId"], "wyhk-local-test")

    def test_fresh_server_defaults_to_empty_no_auto_seed(self) -> None:
        fresh_store = LocalPortalStore()
        with tempfile.TemporaryDirectory() as td:
            td_path = Path(td)
            srv = create_server(
                "127.0.0.1",
                0,
                quiet=True,
                portal_config_path=td_path / ".portal_config.json",
                portal_backups_dir=td_path / "portal_backups",
                local_portal=fresh_store,
            )
            base = f"http://127.0.0.1:{srv.server_address[1]}"
            thread = threading.Thread(target=srv.serve_forever, daemon=True)
            thread.start()

            def _get_json(path: str) -> tuple[int, dict[str, Any]]:
                with urllib.request.urlopen(f"{base}{path}", timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            def _post_json(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
                req = urllib.request.Request(
                    f"{base}{path}",
                    data=json.dumps(payload).encode("utf-8"),
                    headers={"Content-Type": "application/json"},
                    method="POST",
                )
                with urllib.request.urlopen(req, timeout=10) as resp:
                    return resp.status, json.loads(resp.read().decode("utf-8"))

            try:
                # Fresh server starts completely empty
                self.assertFalse(fresh_store.is_initialized)
                self.assertEqual(fresh_store.list_docs("students"), [])

                code, cfg = _get_json("/api/portal/config")
                self.assertEqual(code, 200)
                self.assertFalse(cfg["simulatorInitialized"])
                self.assertEqual(cfg["simulatorRosterCount"], 0)
                self.assertEqual(cfg["simulatorSubmissionsCount"], 0)
                self.assertEqual(cfg["simulatorAppealsCount"], 0)
                self.assertEqual(cfg["simulatorResultsCount"], 0)
                self.assertEqual(cfg["simulatorStage"], "closed")
                self.assertEqual(cfg["simulatorOfferedSubjects"], [])

                # POST /api/portal/status (as Student portal tab calls on open) never auto-seeds
                for body in ({}, {"target": "simulator"}, {"target": "simulator", "auto_seed_sample": False}):
                    code, st = _post_json("/api/portal/status", body)
                    self.assertEqual(code, 200)
                    self.assertEqual(st["total_roster"], 0)
                    self.assertEqual(st["submitted_count"], 0)
                    self.assertEqual(st["pending_count"], 0)
                    self.assertEqual(st["appeals_count"], 0)
                    self.assertIsNone(st["config"])
                    self.assertFalse(fresh_store.is_initialized)

                # GET /api/student-portal/roster-picker (/student bootstrap) returns empty roster
                code, picker = _get_json("/api/student-portal/roster-picker")
                self.assertEqual(code, 200)
                self.assertEqual(picker["students"], [])
                self.assertIsNone(picker["config"])
                self.assertFalse(picker["is_initialized"])
                self.assertFalse(fresh_store.is_initialized)

                # GET /api/student-portal/me returns 404 without auto-seeding
                with self.assertRaises(urllib.error.HTTPError) as ctx:
                    _get_json("/api/student-portal/me?student_id=260001")
                self.assertEqual(ctx.exception.code, 404)
                ctx.exception.close()
                self.assertFalse(fresh_store.is_initialized)

                # POST /api/student-portal/stage only flips config/public.stage without seeding students/results
                code, stg = _post_json("/api/student-portal/stage", {"stage": "stage2_open"})
                self.assertEqual(code, 200)
                self.assertEqual(stg["config"]["stage"], "stage2_open")
                self.assertEqual(fresh_store.list_docs("students"), [])
                self.assertEqual(fresh_store.list_docs("results"), [])

                # Explicit seed_sample=True seeds 120 sample students; plain reset returns to empty
                code, seeded = _post_json("/api/student-portal/reset-sample", {"seed_sample": True})
                self.assertEqual(code, 200)
                self.assertEqual(seeded["status"]["total_roster"], 120)

                code, cleared = _post_json("/api/student-portal/reset-sample", {})
                self.assertEqual(code, 200)
                self.assertEqual(cleared["status"]["total_roster"], 0)
                self.assertEqual(cleared["status"]["submitted_count"], 0)
                self.assertFalse(fresh_store.is_initialized)

                # Verify UI guards: no auto_seed_sample: true, no redundant btnSimReset, empty view present
                index_html = (REPO_ROOT / "static" / "index.html").read_text(encoding="utf-8")
                app_js = (REPO_ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
                student_html = (REPO_ROOT / "firebase" / "public" / "index.html").read_text(encoding="utf-8")
                self.assertNotIn("btnSimReset", index_html)
                self.assertIn("btnPortalClear", index_html)
                self.assertNotIn("auto_seed_sample: true", app_js)
                self.assertIn("simEmptyView", student_html)
                self.assertIn("No students in Simulator", student_html)
            finally:
                srv.shutdown()
                srv.server_close()
                thread.join(timeout=3)

    def test_simulator_student_flow_and_rule_enforcement(self) -> None:
        self.store.reset()
        # 1. Roster picker stays empty until sample cohort is explicitly seeded
        status, raw, _ = self._get("/api/student-portal/roster-picker")
        self.assertEqual(status, 200)
        empty_picker = json.loads(raw.decode("utf-8"))
        self.assertEqual(empty_picker["students"], [])
        self.assertFalse(empty_picker["is_initialized"])

        self._post_json("/api/student-portal/reset-sample", {"seed_sample": True})
        status, raw, _ = self._get("/api/student-portal/roster-picker")
        self.assertEqual(status, 200)
        picker = json.loads(raw.decode("utf-8"))
        self.assertEqual(len(picker["students"]), 120)
        self.assertTrue(_collect_all_keys(picker).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))

        st0 = picker["students"][0]
        sid = st0["studentId"]
        m = len(picker["config"]["offeredSubjects"])

        # 2. Duplicate ranks rejected (400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-stage1",
                {"student_id": sid, "email": st0["email"], "ranks": [1] * m},
            )
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # 3. IDOR email mismatch rejected (403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-stage1",
                {"student_id": sid, "email": "s999999@wahyan.edu.hk", "ranks": list(range(1, m + 1))},
            )
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # 4. Valid Stage 1 submit succeeds & records audit log
        status, sub_resp = self._post_json(
            "/api/student-portal/submit-stage1",
            {
                "student_id": sid,
                "email": st0["email"],
                "ranks": list(range(1, m + 1)),
                "mathModule": "M1",
                "external3rd": "ERS",
                "external4th": "",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(sub_resp["submission"]["external3rd"], "ERS")

        # 5. Closing portal blocks Stage 1 edits (403)
        self._post_json("/api/student-portal/stage", {"stage": "closed"})
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-stage1",
                {"student_id": sid, "email": st0["email"], "ranks": list(range(m, 0, -1))},
            )
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # 6. Explicitly seed sanitized Round 1 results and switch to stage2_open
        _seed_local_portal_sample(self.store, include_results=True)
        self._post_json("/api/student-portal/stage", {"stage": "stage2_open"})
        _, me_raw, _ = self._get(f"/api/student-portal/me?student_id={sid}")
        me = json.loads(me_raw.decode("utf-8"))
        self.assertTrue(_collect_all_keys(me).isdisjoint(FORBIDDEN_SENSITIVE_KEYS))
        held = [a["subject"] for a in me["result"]["round1Assignments"] if not a["isExternal"]]
        target = next(s for s in me["config"]["offeredSubjects"] if s not in held)

        # 7. Override injection in appeal blocked (403)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-appeal",
                {
                    "student_id": sid,
                    "email": st0["email"],
                    "dropSubject": held[0],
                    "addSubject": target,
                    "override": "force_approve",
                },
            )
        self.assertEqual(ctx.exception.code, 403)
        ctx.exception.close()

        # 8. Note > 300 chars blocked (400) and drop == add blocked (400)
        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-appeal",
                {"student_id": sid, "email": st0["email"], "dropSubject": held[0], "addSubject": held[0]},
            )
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        with self.assertRaises(urllib.error.HTTPError) as ctx:
            self._post_json(
                "/api/student-portal/submit-appeal",
                {"student_id": sid, "email": st0["email"], "dropSubject": held[0], "addSubject": target, "note": "x" * 301},
            )
        self.assertEqual(ctx.exception.code, 400)
        ctx.exception.close()

        # 9. Valid appeal submit + withdraw + audit trail inspection
        status, ap_resp = self._post_json(
            "/api/student-portal/submit-appeal",
            {
                "student_id": sid,
                "email": st0["email"],
                "dropSubject": held[0],
                "addSubject": target,
                "note": "Interested in engineering track",
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(ap_resp["appeal"]["addSubject"], target)

        status, wd_resp = self._post_json(
            "/api/student-portal/withdraw-appeal",
            {"student_id": sid, "email": st0["email"]},
        )
        self.assertEqual(status, 200)
        self.assertTrue(wd_resp["withdrawn"])

        status, logs_resp = self._post_json("/api/portal/audit-logs", {"target": "simulator"})
        self.assertEqual(status, 200)
        actions = [l["action"] for l in logs_resp["logs"]]
        self.assertIn("stage1_submit", actions)
        self.assertIn("stage2_submit", actions)
        self.assertIn("stage2_withdraw", actions)

        # 10. Teacher simulator seed + pull Stage 1 + download backup CSV
        status, seeded = self._post_json("/api/portal/seed-simulator-demo", {"kind": "stage1", "ratio": 0.5})
        self.assertEqual(status, 200)
        self.assertEqual(seeded["submitted_count"], 60)

        status, pulled = self._post_json("/api/portal/pull-stage1", {"target": "simulator", "save_backup": True})
        self.assertEqual(status, 200)
        self.assertEqual(pulled["submitted_count"], 60)
        self.assertIn("backup_download_url", pulled)
        dl_status, dl_bytes, _ = self._get(pulled["backup_download_url"])
        self.assertEqual(dl_status, 200)
        self.assertTrue(dl_bytes.startswith(b"\xef\xbb\xbf"))


class TestFirebaseProjectConfigAndRules(unittest.TestCase):
    """Static verification of Firestore security rules, Hosting headers, and .gitignore."""

    def test_firestore_rules_security_invariants(self) -> None:
        rules_path = REPO_ROOT / "firebase" / "firestore.rules"
        self.assertTrue(rules_path.is_file())
        rules = rules_path.read_text(encoding="utf-8")

        self.assertIn("rules_version = '2';", rules)
        self.assertIn("request.auth != null", rules)
        self.assertIn("request.auth.token.email_verified == true", rules)
        self.assertIn("function isTeacher()", rules)
        self.assertIn("kenwong@wahyan.edu.hk", rules)
        self.assertIn("function studentDomainOk()", rules)
        self.assertIn("wahyan\\\\.edu\\\\.hk$", rules)
        self.assertIn("function isOwnStudent(studentId)", rules)
        self.assertIn("stage1_open", rules)
        self.assertIn("stage1Deadline", rules)
        self.assertIn("stage2_open", rules)
        self.assertIn("stage2Deadline", rules)
        self.assertIn("!('override' in d)", rules)
        self.assertIn("d.dropSubject != d.addSubject", rules)
        self.assertIn("d.note is string", rules)
        self.assertIn("d.note.trim().size() > 0", rules)
        self.assertIn("d.note.size() <= 300", rules)
        # Dynamic ranks, with retirement also enforced against stale settings.
        self.assertIn("let offered = publicConfig().offeredSubjects;", rules)
        self.assertIn("d.ranks.size() == offered.size()", rules)
        self.assertIn("function isOfferedAppealAdd(val, offered)", rules)
        self.assertIn("isOfferedAppealAdd(d.addSubject, offered)", rules)
        self.assertIn("d.backupAdd in offered", rules)
        self.assertIn("isOfferedAppealAdd(d.addSubject2, offered)", rules)
        self.assertIn("!offered.hasAny(['VA', 'Visual Arts', 'Visual Art'])", rules)
        self.assertIn("offeredSubjects.removeAll(['VA', 'Visual Arts', 'Visual Art'])", rules)

        # Verify each sensitive collection enforces `allow list: if isTeacher();`
        for col_match in (
            r"match /students/\{studentId\}\s*\{([^}]+)\}",
            r"match /submissions/\{studentId\}\s*\{([^}]+)\}",
            r"match /results/\{studentId\}\s*\{([^}]+)\}",
            r"match /appeals/\{studentId\}\s*\{([^}]+)\}",
        ):
            m = re.search(col_match, rules, re.DOTALL)
            self.assertIsNotNone(m, f"Missing block for {col_match}")
            assert m is not None
            self.assertIn("allow list: if isTeacher();", m.group(1))
            self.assertIn("isOwnStudent(studentId)", m.group(1))

        # Verify /config/admins is teacher-only
        m_adm = re.search(r"match /config/admins\s*\{([^}]+)\}", rules, re.DOTALL)
        self.assertIsNotNone(m_adm)
        assert m_adm is not None
        self.assertIn("allow read, write: if isTeacher();", m_adm.group(1))

        # Verify /auditLogs is strictly immutable (append-only)
        m_aud = re.search(r"match /auditLogs/\{logId\}\s*\{([^}]+)\}", rules, re.DOTALL)
        self.assertIsNotNone(m_aud)
        assert m_aud is not None
        self.assertIn("allow read: if isTeacher();", m_aud.group(1))
        self.assertIn("allow update, delete: if false;", m_aud.group(1))

        # Both paths use the same allowlist, field types and rank validator.
        m_stu = re.search(r"function isStudentSubmission\(\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        common = re.search(r"function isValidSubmission\(studentId\)\s*\{(.*?)\n    \}", rules, re.DOTALL)
        assert m_stu and common
        stu_body = m_stu.group(1)
        tch_body = common.group(1)
        keys = re.search(r"d\.keys\(\)\.hasOnly\(\[([^\]]+)\]\)", tch_body, re.DOTALL)
        assert keys
        allowed = set(re.findall(r"'([^']+)'", keys.group(1)))
        self.assertEqual(allowed, set(ALLOWED_SUBMISSION_KEYS))
        self.assertIn("inSchoolBlocks", allowed)
        self.assertEqual({k.lower() for k in allowed} & FORBIDDEN_SENSITIVE_KEYS, set())
        self.assertIn("let offered = publicConfig().offeredSubjects;", stu_body)
        self.assertIn("d.ranks.size() == offered.size()", stu_body)
        self.assertIn("d.parentDiscussed == true", stu_body)
        self.assertIn("d.email.lower() == request.auth.token.email.lower()", stu_body)
        self.assertIn("d.updatedAt == request.time", stu_body)
        self.assertIn("d.submittedAt == resource.data.submittedAt", stu_body)
        self.assertIn("ranks.toSet() == allowed[0:m].toSet()", rules)
        for i in range(20):
            self.assertIn(f"padded[{i}] is int", rules)

        # Teacher submission validator must execute zero cross-document reads
        tch_code = re.sub(r"//.*", "", tch_body)
        self.assertNotIn("publicConfig", tch_code)
        self.assertIsNone(re.search(r"\bget\s*\(", tch_code))
        self.assertIsNone(re.search(r"\bexists\s*\(", tch_code))
        self.assertIn("d.keys().hasAll(['studentId', 'email', 'ranks', 'submittedAt'])", tch_body)
        self.assertIn("d.studentId == studentId", tch_body)
        self.assertIn("d.email is string", tch_body)
        self.assertIn("d.email.size() > 0", tch_body)
        self.assertIn("d.email.size() <= 120", tch_body)
        self.assertIn("d.ranks is list", tch_body)
        self.assertIn("d.ranks.size() >= 1", tch_body)
        self.assertIn("d.ranks.size() <= 20", tch_body)
        self.assertIn("isValidRankPermutation(d.ranks, d.ranks.size())", tch_body)
        self.assertIn("d.inSchoolBlocks is int && d.inSchoolBlocks >= 1 && d.inSchoolBlocks <= 20", tch_body)
        self.assertIn("d.submittedAt is timestamp", tch_body)
        self.assertIn("(!('updatedAt' in d) || d.updatedAt is timestamp)", tch_body)

        m_sub_match = re.search(r"match /submissions/\{studentId\}\s*\{([^}]+)\}", rules, re.DOTALL)
        self.assertIsNotNone(m_sub_match)
        assert m_sub_match is not None
        sub_match_body = m_sub_match.group(1)
        self.assertIn("allow list: if isTeacher();", sub_match_body)
        self.assertIn("isOwnStudent(studentId)", sub_match_body)
        self.assertIn("stage1WindowOpen()", sub_match_body)
        self.assertIn("isValidSubmission(studentId)", sub_match_body)
        self.assertIn("isStudentSubmission()", sub_match_body)

    def test_firestore_rules_teacher_short_circuit_and_zero_reads(self) -> None:
        rules = (REPO_ROOT / "firebase" / "firestore.rules").read_text(encoding="utf-8")

        # Every collection block must short-circuit isTeacher() before isOwnStudent(studentId)
        for col in ("students", "submissions", "results", "appeals"):
            m_col = re.search(rf"match /{col}/\{{studentId\}}\s*\{{([^}}]+)\}}", rules, re.DOTALL)
            self.assertIsNotNone(m_col, f"Missing match block for /{col}/{{studentId}}")
            assert m_col is not None
            body = m_col.group(1)

            m_get = re.search(r"allow\s+get\s*:\s*if\s+([^;]+);", body, re.DOTALL)
            self.assertIsNotNone(m_get, f"Missing allow get in /{col}")
            assert m_get is not None
            get_expr = m_get.group(1).strip()
            self.assertIn("isTeacher()", get_expr)
            self.assertIn("isOwnStudent(studentId)", get_expr)
            self.assertLess(
                get_expr.index("isTeacher()"),
                get_expr.index("isOwnStudent(studentId)"),
                f"isTeacher() must precede isOwnStudent(studentId) in /{col} allow get",
            )

            m_del = re.search(r"allow\s+delete\s*:\s*if\s+([^;]+);", body, re.DOTALL)
            if m_del is not None:
                del_expr = m_del.group(1).strip()
                self.assertTrue(
                    del_expr.startswith("isTeacher()"),
                    f"isTeacher() must come first in /{col} allow delete: {del_expr}",
                )
                if "isOwnStudent(studentId)" in del_expr:
                    self.assertLess(
                        del_expr.index("isTeacher()"),
                        del_expr.index("isOwnStudent(studentId)"),
                    )

            for m_rule in re.finditer(r"allow\s+([^:]+):\s*if\s+([^;]+);", body, re.DOTALL):
                expr = m_rule.group(2)
                if "isTeacher()" in expr and "isOwnStudent(" in expr:
                    self.assertLess(
                        expr.index("isTeacher()"),
                        expr.index("isOwnStudent("),
                        f"isTeacher() must precede isOwnStudent() in /{col} allow {m_rule.group(1).strip()}",
                    )

        # Only the student branch reads public settings and the roster.
        # A successful teacher check still has to pass the shared validator.
        m_sub = re.search(r"match /submissions/\{studentId\}\s*\{([^}]+)\}", rules, re.DOTALL)
        assert m_sub is not None
        m_cu = re.search(r"allow\s+create\s*,\s*update\s*:\s*if\s+([^;]+);", m_sub.group(1), re.DOTALL)
        assert m_cu is not None
        self.assertEqual(
            re.sub(r"\s+", " ", m_cu.group(1)).strip(),
            "(isTeacher() || (isOwnStudent(studentId) && stage1WindowOpen() && isStudentSubmission())) "
            "&& isValidSubmission(studentId)",
        )

        # The shared submission validator has no cross-document reads.
        m_tch = re.search(
            r"function\s+isValidSubmission\(studentId\)\s*\{(.*?)\n    \}",
            rules,
            re.DOTALL,
        )
        self.assertIsNotNone(m_tch)
        assert m_tch is not None
        tch_code = re.sub(r"//.*", "", m_tch.group(1))
        self.assertNotIn("publicConfig", tch_code)
        self.assertNotIn("get(", tch_code)
        self.assertNotIn("exists(", tch_code)

    def test_firebase_json_and_gitignore(self) -> None:
        fb_json = json.loads((REPO_ROOT / "firebase" / "firebase.json").read_text(encoding="utf-8"))
        self.assertEqual(fb_json["firestore"]["rules"], "firestore.rules")
        self.assertEqual(fb_json["firestore"]["indexes"], "firestore.indexes.json")
        self.assertEqual(fb_json["hosting"]["public"], "public")

        hdr_keys = {
            h["key"]
            for rule in fb_json["hosting"]["headers"]
            for h in rule.get("headers", [])
        }
        self.assertIn("X-Frame-Options", hdr_keys)
        self.assertIn("X-Content-Type-Options", hdr_keys)
        self.assertIn("Referrer-Policy", hdr_keys)

        # Valid firestore.indexes.json
        idx_json = json.loads((REPO_ROOT / "firebase" / "firestore.indexes.json").read_text(encoding="utf-8"))
        self.assertIn("indexes", idx_json)

        # .gitignore blocks sensitive local files
        gi = (REPO_ROOT / ".gitignore").read_text(encoding="utf-8")
        for pat in (".portal_config.json", "firebase/public/firebase-config.js", "firebase/.firebaserc", "portal_backups/"):
            self.assertIn(pat, gi)


class TestDynamicPrimaryRankerHighlight(unittest.TestCase):
    """Verify dynamic Top-2 vs Top-3 primary highlighting for External 3rd/4th electives."""

    def test_student_js_primary_highlight_and_print_slip_via_node(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to execute student.js module tests")
        student_js_uri = (REPO_ROOT / "firebase" / "public" / "js" / "student.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{
  normalizeExternalChoice,
  getBaseInSchoolBlocks,
  getPrimaryChoiceCount,
  describePrimaryHighlight,
  classifyRankRow,
}} from {json.dumps(student_js_uri)};

// normalizeExternalChoice
assert.equal(normalizeExternalChoice(""), "");
assert.equal(normalizeExternalChoice("None"), "");
assert.equal(normalizeExternalChoice("  none  "), "");
assert.equal(normalizeExternalChoice(null), "");
assert.equal(normalizeExternalChoice(" Music "), "Music");

// Default 3 in-school blocks
assert.equal(getBaseInSchoolBlocks(null), 3);
assert.equal(getPrimaryChoiceCount("", null, 10), 3);
assert.equal(getPrimaryChoiceCount("None", null, 10), 3);
assert.equal(getPrimaryChoiceCount("Music", null, 10), 2);
assert.equal(getPrimaryChoiceCount("ERS", null, 10), 2);
assert.equal(getPrimaryChoiceCount("PE", null, 10), 2);

// Custom configured inSchoolBlocks
assert.equal(getPrimaryChoiceCount("", {{ inSchoolBlocks: 4 }}, 10), 4);
assert.equal(getPrimaryChoiceCount("Music", {{ inSchoolBlocks: 4 }}, 10), 3);
assert.equal(getPrimaryChoiceCount("", {{ inSchoolBlocks: 3 }}, 2), 2);

// External 3rd -> Top 2 highlighted, 3rd..10th reserve
const ext3Info = describePrimaryHighlight("ERS", {{}}, 10, "");
assert.equal(ext3Info.primaryCount, 2);
assert.equal(ext3Info.hasExternal3rd, true);
assert.equal(ext3Info.pillLabel, "Top 2 choices (External 3rd)");
assert.equal(ext3Info.ext3, "ERS");
assert.ok(ext3Info.dividerLabel.includes("3rd to 10th"));
assert.equal(ext3Info.dividerExtLabel, "External 3rd: ERS");
assert.equal(ext3Info.slipPrimaryNote, "Top 2");
assert.equal(ext3Info.slipReserveNote, "Backup");
assert.equal(ext3Info.receiptLoadLabel, "Top 2 + ERS (External 3rd)");

assert.deepEqual(classifyRankRow(1, ext3Info.primaryCount), {{ isPrimary: true, isReserve: false, tier: "primary" }});
assert.deepEqual(classifyRankRow(2, ext3Info.primaryCount), {{ isPrimary: true, isReserve: false, tier: "primary" }});
assert.deepEqual(classifyRankRow(3, ext3Info.primaryCount), {{ isPrimary: false, isReserve: true, tier: "reserve" }});

// External 4th ONLY -> keeps Top 3 highlighted!
const ext4Only = describePrimaryHighlight("", {{}}, 10, "VA");
assert.equal(ext4Only.primaryCount, 3);
assert.equal(ext4Only.hasExternal3rd, false);
assert.equal(ext4Only.pillLabel, "Top 3 choices");
assert.equal(ext4Only.receiptLoadLabel, "Top 3 + VA (External 4th)");
assert.ok(ext4Only.dividerLabel.includes("4th to 10th"));
assert.equal(ext4Only.slipPrimaryNote, "Top 3");
assert.equal(classifyRankRow(3, ext4Only.primaryCount).isPrimary, true);
assert.equal(classifyRankRow(4, ext4Only.primaryCount).isReserve, true);

// Clearing External 3rd back to None restores Top 3
const restored = describePrimaryHighlight("None", {{}}, 10, "");
assert.equal(restored.primaryCount, 3);
assert.equal(restored.pillLabel, "Top 3 choices");
assert.ok(restored.dividerLabel.includes("4th to 10th"));

// Both External 3rd + External 4th -> Top 2 highlighted, both noted in receipt
const bothExt = describePrimaryHighlight("Music", {{}}, 10, "VA");
assert.equal(bothExt.primaryCount, 2);
assert.ok(bothExt.receiptLoadLabel.includes("Music (External 3rd)"));
assert.ok(bothExt.receiptLoadLabel.includes("External 4th: VA"));
console.log("NODE_PRIMARY_HIGHLIGHT_OK");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node assertion failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("NODE_PRIMARY_HIGHLIGHT_OK", proc.stdout)

    def test_audit_log_summary_and_ui_wiring_top2_vs_top3(self) -> None:
        # 1. LocalPortalStore audit logs record Top 2 when External 3rd is selected vs Top 3 otherwise
        store = LocalPortalStore()
        subjects = ["Phy", "Chem", "Bio", "Econ", "ICT"]
        push_portal_config(store, {"schoolYear": "2026-2027", "offeredSubjects": subjects, "stage": "stage1_open"})
        push_roster(store, [{"id_str": "260001", "class": "3A", "num": 1, "name": "Test Student", "chi_name": "測試"}])

        store.student_submit_stage1(
            "260001",
            {"ranks": [1, 2, 3, 4, 5], "external3rd": "ERS", "external4th": ""},
        )
        logs = store.list_docs("auditLogs")
        self.assertIn("Top 2 in-school: Phy, Chem | Ext3: ERS", logs[0]["summary"])

        store.student_submit_stage1(
            "260001",
            {"ranks": [1, 2, 3, 4, 5], "external3rd": "None", "external4th": "ERS"},
        )
        logs = sorted(store.list_docs("auditLogs"), key=lambda x: x["createdAt"])
        self.assertIn("Top 3 in-school: Phy, Chem, Bio | Ext4: ERS", logs[-1]["summary"])

        # 2. Static markup, CSS classes, and interactive event wiring checks
        stu_html = (REPO_ROOT / "firebase" / "public" / "index.html").read_text(encoding="utf-8")
        for tok in ("s1DraftNotice", "rankTierCaption", "Choose Music, ERS or PE"):
            self.assertNotIn(tok, stu_html)
        for tok in ("rankTierBanner", "rankTierPill", "ext3Select", "ext4Select", "rankList"):
            self.assertIn(tok, stu_html)

        stu_css = (REPO_ROOT / "firebase" / "public" / "css" / "student.css").read_text(encoding="utf-8")
        self.assertIn(".rank-row--primary", stu_css)
        self.assertIn(".rank-row--reserve", stu_css)
        self.assertIn(".rank-divider", stu_css)
        self.assertNotIn(".slip-row--primary", stu_css)
        self.assertNotIn(".rank-row--top3", stu_css)

        app_js = (REPO_ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        self.assertIn("updateF4RankHighlights", app_js)
        self.assertIn('$("f4Ext3Input").addEventListener("input", updateF4RankHighlights)', app_js)

        app_css = (REPO_ROOT / "static" / "css" / "app.css").read_text(encoding="utf-8")
        self.assertIn(".f4-rank-cell--primary", app_css)


class TestOfferedSubjectsExclusionSync(unittest.TestCase):
    """Regression tests ensuring 0-class subjects (e.g. VA = 0) are excluded end-to-end."""

    ALL_10 = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"]
    OFFERED_9 = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT"]

    def test_derive_remap_and_validate_choice_submission(self) -> None:
        subjs_cfg = [
            {"subject": s, "min_classes": 0 if s in ("VA", "Hist") else 1, "max_classes": 0 if s == "VA" else 1}
            for s in self.ALL_10
        ]
        # Optional subject (min=0, max=1) stays offered; 0-class subject (max=0) is excluded
        self.assertEqual(derive_offered_subjects(subjs_cfg), self.OFFERED_9)
        self.assertEqual(
            derive_offered_subjects([{"subject": "Phy", "min_classes": 0, "max_classes": 0}]),
            [],
        )

        # Student ranked: Econ=1st, VA=2nd, Phy=3rd, ICT=4th, Chem=5th, BAFS=6th, Geog=7th, Hist=8th, C.Hist=9th, Bio=10th
        old_ranks = [3, 5, 10, 1, 6, 7, 8, 9, 4, 2]
        remapped_9 = remap_ranks_for_offered_subjects(old_ranks, self.ALL_10, self.OFFERED_9)
        self.assertEqual(remapped_9, [2, 4, 9, 1, 5, 6, 7, 8, 3])
        # Toggling VA back on appends VA cleanly at 10th while keeping 1st..9th order
        remapped_10 = remap_ranks_for_offered_subjects(remapped_9, self.OFFERED_9, self.ALL_10)
        self.assertEqual(remapped_10, [2, 4, 9, 1, 5, 6, 7, 8, 3, 10])

        # validate_choice_submission supports both positional `ranks` and ordered `choices`
        ordered_9 = ["Econ", "Phy", "ICT", "Chem", "BAFS", "Geog", "Hist", "C.Hist", "Bio"]
        self.assertEqual(validate_choice_submission({"choices": ordered_9}, self.OFFERED_9), remapped_9)
        self.assertEqual(validate_choice_submission({"ranks": remapped_9}, self.OFFERED_9), remapped_9)
        with self.assertRaises(ValueError):
            validate_choice_submission({"choices": [*ordered_9[:8], "VA"]}, self.OFFERED_9)
        with self.assertRaises(ValueError):
            validate_choice_submission({"ranks": list(range(1, 11))}, self.OFFERED_9)

    def test_fresh_server_sync_endpoint_appeal_guard_and_9_subject_roundtrip(self) -> None:
        tmpdir = tempfile.TemporaryDirectory()
        store = LocalPortalStore()
        srv = create_server(
            "127.0.0.1",
            0,
            quiet=True,
            portal_config_path=Path(tmpdir.name) / ".portal_config.json",
            portal_backups_dir=Path(tmpdir.name) / "backups",
            local_portal=store,
        )
        base = f"http://127.0.0.1:{srv.server_address[1]}"
        thread = threading.Thread(target=srv.serve_forever, daemon=True)
        thread.start()

        def get_json(path: str) -> dict[str, Any]:
            with urllib.request.urlopen(f"{base}{path}") as resp:
                return json.loads(resp.read().decode("utf-8"))

        def post_json(path: str, payload: dict[str, Any]) -> tuple[int, dict[str, Any]]:
            req = urllib.request.Request(
                f"{base}{path}",
                data=json.dumps(payload).encode("utf-8"),
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with urllib.request.urlopen(req) as resp:
                return resp.status, json.loads(resp.read().decode("utf-8"))

        try:
            # 1. Fresh server startup leaves LocalPortalStore empty until explicitly seeded;
            # New settings exclude VA from both main and external options.
            self.assertFalse(store.is_initialized)
            cfg_empty = get_json("/api/portal/config")
            self.assertEqual(cfg_empty["simulatorRosterCount"], 0)
            self.assertEqual(cfg_empty["simulatorOfferedSubjects"], [])
            self.assertEqual(cfg_empty["portalSettings"]["offeredSubjects"], self.OFFERED_9)
            self.assertEqual(DEFAULT_OFFERED_SUBJECTS, self.OFFERED_9)
            self.assertNotIn("VA", cfg_empty["portalSettings"]["offeredSubjects"])
            self.assertNotIn("VA", cfg_empty["portalSettings"]["external4thOptions"])
            self.assertEqual(DEFAULT_EXTERNAL_4TH_OPTIONS, ["Music", "ERS", "PE"])
            self.assertEqual(
                sanitize_public_config_doc({"stage": "stage1_open"})["offeredSubjects"],
                self.OFFERED_9,
            )
            self.assertEqual(
                sanitize_public_config_doc({"stage": "stage1_open", "offeredSubjects": []})["offeredSubjects"],
                [],
            )

            # Default sample seed derives offeredSubjects from suggested_config (VA = 0 -> 9 offered subjects)
            post_json("/api/student-portal/reset-sample", {"seed_sample": True})
            self.assertTrue(store.is_initialized)
            cfg_resp = get_json("/api/portal/config")
            self.assertEqual(cfg_resp["simulatorOfferedSubjects"], self.OFFERED_9)
            self.assertNotIn("VA", cfg_resp["simulatorOfferedSubjects"])

            # Student settings also exclude VA from external options.
            picker = get_json("/api/student-portal/roster-picker")
            st0 = picker["students"][0]
            sid = st0["studentId"]
            me_default = get_json(f"/api/student-portal/me?student_id={sid}")
            self.assertEqual(me_default["config"]["offeredSubjects"], self.OFFERED_9)
            self.assertNotIn("VA", me_default["config"]["external4thOptions"])

            # Save a dummy Firebase config to ensure local-offered-subjects NEVER attempts remote network calls
            post_json(
                "/api/portal/config",
                {
                    "firebaseConfig": '{"apiKey":"k","projectId":"unreachable-proj","authDomain":"x.firebaseapp.com"}',
                    "writeHostingConfig": False,
                },
            )

            # 2. Simulate an old ten-subject list. New choices must be blocked
            # while a previously saved ranking remains readable.
            status_en, en_res = post_json(
                "/api/portal/local-offered-subjects",
                {"offeredSubjects": self.ALL_10},
            )
            self.assertEqual(status_en, 200)
            self.assertEqual(en_res["offeredSubjects"], self.ALL_10)
            old_ranks = [3, 5, 10, 1, 6, 7, 8, 9, 4, 2]  # Econ=1, VA=2, Phy=3, ..., Bio=10
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post_json(
                    "/api/student-portal/submit-stage1",
                    {"student_id": sid, "email": st0["email"], "ranks": old_ranks, "mathModule": "M1"},
                )
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()
            store.patch_doc(f"submissions/{sid}", {
                "studentId": sid, "email": st0["email"], "ranks": old_ranks, "mathModule": "M1",
            })

            # 3. Setting VA = 0 via /api/portal/local-offered-subjects updates local store & shifts relative ranks
            status, sync_res = post_json(
                "/api/portal/local-offered-subjects",
                {
                    "subjects_config": [
                        {"subject": s, "min_classes": 0 if s == "VA" else 1, "max_classes": 0 if s == "VA" else 1}
                        for s in self.ALL_10
                    ]
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(sync_res["offeredSubjects"], self.OFFERED_9)
            self.assertNotIn("VA", sync_res["offeredSubjects"])
            self.assertEqual(sync_res["normalized_submissions"], 1)

            me_after = get_json(f"/api/student-portal/me?student_id={sid}")
            self.assertEqual(me_after["config"]["offeredSubjects"], self.OFFERED_9)
            self.assertEqual(me_after["submission"]["ranks"], [2, 4, 9, 1, 5, 6, 7, 8, 3])

            # Reject stale 10-subject submissions while VA = 0
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post_json(
                    "/api/student-portal/submit-stage1",
                    {"student_id": sid, "email": st0["email"], "ranks": list(range(1, 11))},
                )
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

            # 4. Toggle VA back to 1 -> VA reappears at 10th preserving 1st..9th order
            _, restore_res = post_json(
                "/api/portal/local-offered-subjects",
                {"offeredSubjects": self.ALL_10},
            )
            self.assertEqual(restore_res["offeredSubjects"], self.ALL_10)
            me_restored = get_json(f"/api/student-portal/me?student_id={sid}")
            self.assertEqual(me_restored["submission"]["ranks"], [2, 4, 9, 1, 5, 6, 7, 8, 3, 10])

            # 5. Explicit Stage 2 sample seed aligns offeredSubjects to 9-subject baseline (no VA) & blocks VA appeal
            store.reset()
            post_json("/api/student-portal/reset-sample", {"seed_sample": True, "include_results": True})
            post_json("/api/student-portal/stage", {"stage": "stage2_open"})
            me_s2 = get_json(f"/api/student-portal/me?student_id={sid}")
            self.assertNotIn("VA", me_s2["config"]["offeredSubjects"])
            self.assertEqual(len(me_s2["config"]["offeredSubjects"]), 9)
            held = [a["subject"] for a in me_s2["result"]["round1Assignments"] if not a["isExternal"]]
            with self.assertRaises(urllib.error.HTTPError) as ctx:
                post_json(
                    "/api/student-portal/submit-appeal",
                    {"student_id": sid, "email": st0["email"], "dropSubject": held[0], "addSubject": "VA"},
                )
            self.assertEqual(ctx.exception.code, 400)
            ctx.exception.close()

            # 6. Full round-trip: set VA = 0 -> seed/submit 9-subject choices -> pull into Stage 1 -> solve
            store.reset()
            choices_bytes, order_bytes = generate_sample_csvs(seed=88, students_per_class=6)
            orig = parse_student_choices(choices_bytes, "synth24.csv")
            status, seeded = post_json(
                "/api/portal/seed-simulator-demo",
                {
                    "kind": "stage1",
                    "students": orig["students"],
                    "subjects": self.OFFERED_9,
                    "all_subjects": orig["subjects"],
                    "ratio": 1.0,
                },
            )
            self.assertEqual(status, 200)
            self.assertEqual(seeded["submitted_count"], len(orig["students"]))
            self.assertEqual(seeded["config"]["offeredSubjects"], self.OFFERED_9)

            # Student submits an updated 9-subject ranking with ERS as External 4th
            first_stu = orig["students"][0]
            post_json(
                "/api/student-portal/submit-stage1",
                {
                    "student_id": first_stu["id_str"],
                    "ranks": [2, 4, 9, 1, 5, 6, 7, 8, 3],
                    "external4th": "ERS",
                },
            )

            _, pulled = post_json(
                "/api/portal/pull-stage1",
                {"target": "simulator", "subjects": self.OFFERED_9, "save_backup": True},
            )
            self.assertEqual(pulled["submitted_count"], len(orig["students"]))
            self.assertEqual(pulled["invalid_submissions"], [])
            cohort9 = pulled["cohort"]
            self.assertEqual(cohort9["subjects"], self.OFFERED_9)
            self.assertNotIn("VA", cohort9["subjects"])
            self.assertEqual(cohort9["validation"]["error_count"], 0)
            self.assertIn("ERS", cohort9["students"][0]["external_4th"])

            order9 = parse_allocation_order(
                order_bytes,
                "marks24.csv",
                cohort9["students"],
                cohort9["subjects"],
                format_hint="matrix",
                value_type="mark",
            )
            self.assertTrue(order9["active"])
            solve_res = solve_scenarios(
                cohort9["students"],
                cohort9["subjects"],
                {
                    "block_names": ["X1", "X2", "X3"],
                    "allocation_mode": "cohort_satisfaction",
                    "scoring_target": "linear",
                    "subjects_config": [
                        {
                            "subject": s,
                            "min_classes": 1,
                            "max_classes": 1,
                            "max_class_size": 15,
                            "block_rule": "spread",
                            "allowed_blocks": [0, 1, 2],
                        }
                        for s in cohort9["subjects"]
                    ],
                },
                order_data=order9,
            )
            self.assertEqual(len(solve_res["scenarios"]), 1)
            self.assertEqual(solve_res["scenarios"][0]["offered_subjects"], self.OFFERED_9)
            self.assertNotIn("VA", solve_res["scenarios"][0]["offered_subjects"])

            # 7. Pulling 10-subject submissions with an explicit 9-subject filter shifts ranks instead of rejecting
            store2 = LocalPortalStore()
            push_portal_config(store2, {"schoolYear": "2026-2027", "offeredSubjects": self.ALL_10, "stage": "stage1_open"})
            push_roster(store2, orig["students"][:6])
            for st in orig["students"][:6]:
                store2.patch_doc(f"submissions/{st['id_str']}", {"studentId": st["id_str"], "ranks": st["ranks"]})
            pulled_filtered = pull_stage1_submissions(store2, subjects=self.OFFERED_9)
            self.assertEqual(pulled_filtered["submitted_count"], 6)
            self.assertEqual(pulled_filtered["cohort"]["subjects"], self.OFFERED_9)
        finally:
            srv.shutdown()
            srv.server_close()
            tmpdir.cleanup()

    def test_frontend_student_and_teacher_normalization_via_node(self) -> None:
        node_bin = shutil.which("node")
        self.assertIsNotNone(node_bin, "Node.js is required to execute JS module tests")
        student_js_uri = (REPO_ROOT / "firebase" / "public" / "js" / "student.js").resolve().as_uri()
        app_js_uri = (REPO_ROOT / "static" / "js" / "app.js").resolve().as_uri()
        script = f"""
import assert from "node:assert/strict";
import {{
  normalizeOfferedSubjects,
  normalizeOrderedSubjects,
  isSubmissionStaleForOffered,
  resolveOrderedSubjects,
  getAppealAddOptions,
  describePrimaryHighlight,
  classifyRankRow,
}} from {json.dumps(student_js_uri)};
import {{
  DEFAULT_OFFERED_SUBJECTS,
  isDefaultZeroClassSubject,
  buildSuggestedSubjectsConfig,
  deriveOfferedSubjects,
  hasRemoteOfferedSubjectDrift,
  buildFullF4Order,
  computeVisibleF4Ranks,
}} from {json.dumps(app_js_uri)};

const all10 = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"];
const offered9 = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT"];

// 1. normalizeOfferedSubjects trims & deduplicates
assert.deepEqual(normalizeOfferedSubjects([" Phy ", "VA", "phy", "", "Chem"]), ["Phy", "VA", "Chem"]);

// 2. Normalizing a 10-subject draft containing VA strips VA & shifts remaining ranks up (1st..9th)
const draft10 = ["Econ", "VA", "Phy", "ICT", "Chem", "BAFS", "Geog", "Hist", "C.Hist", "Bio"];
const norm9 = normalizeOrderedSubjects(draft10, offered9);
assert.equal(norm9.length, 9);
assert.ok(!norm9.includes("VA"));
assert.deepEqual(norm9, ["Econ", "Phy", "ICT", "Chem", "BAFS", "Geog", "Hist", "C.Hist", "Bio"]);

// Swap select options correspond to 1..9 when normalized to 9 offered subjects
const swapValues9 = Array.from({{ length: norm9.length }}, (_, i) => i + 1);
assert.deepEqual(swapValues9, [1, 2, 3, 4, 5, 6, 7, 8, 9]);

// Toggling VA back to 1 appends VA cleanly at 10th
const norm10Back = normalizeOrderedSubjects(norm9, all10);
assert.equal(norm10Back.length, 10);
assert.equal(norm10Back[9], "VA");
assert.deepEqual(norm10Back.slice(0, 9), norm9);

// 3. Stale 10-subject saved submission normalization (positional ranks + previousOffered)
const stalePosSub = {{
  ranks: [3, 5, 10, 1, 6, 7, 8, 9, 4, 2], // Econ=1, VA=2, Phy=3, ..., Bio=10
  external3rd: "ERS",
  external4th: "",
  submittedAt: "2026-12-05T02:00:00Z",
}};
assert.equal(isSubmissionStaleForOffered(stalePosSub, offered9), true);
assert.equal(isSubmissionStaleForOffered(stalePosSub, all10), false);
const resolvedFromPrev = resolveOrderedSubjects({{
  offeredSubjects: offered9,
  submission: stalePosSub,
  previousOffered: all10,
}});
assert.deepEqual(resolvedFromPrev, ["Econ", "Phy", "ICT", "Chem", "BAFS", "Geog", "Hist", "C.Hist", "Bio"]);

// Stale 10-subject saved submission using named `choices`
const staleChoicesSub = {{ choices: draft10 }};
assert.equal(isSubmissionStaleForOffered(staleChoicesSub, offered9), true);
assert.equal(isSubmissionStaleForOffered({{ choices: norm9 }}, offered9), false);
assert.deepEqual(
  resolveOrderedSubjects({{ offeredSubjects: offered9, submission: staleChoicesSub }}),
  norm9
);

// Dynamic Top-3 vs Top-2 (External 3rd) highlighting on 9 offered subjects
const top3Info = describePrimaryHighlight("", {{}}, offered9.length, "");
assert.equal(top3Info.primaryCount, 3);
assert.ok(top3Info.dividerLabel.includes("4th to 9th"));
assert.equal(classifyRankRow(3, top3Info.primaryCount).isPrimary, true);
assert.equal(classifyRankRow(4, top3Info.primaryCount).isReserve, true);

const top2Info = describePrimaryHighlight("ERS", {{}}, offered9.length, "");
assert.equal(top2Info.primaryCount, 2);
assert.ok(top2Info.dividerLabel.includes("3rd to 9th"));
assert.equal(classifyRankRow(2, top2Info.primaryCount).isPrimary, true);
assert.equal(classifyRankRow(3, top2Info.primaryCount).isReserve, true);

// 4. Stage 2 appeal Add dropdown excludes 0-class VA and student's held Round 1 subjects
const appealFull = getAppealAddOptions(all10, ["Phy", "Chem", "Bio"], false);
assert.ok(!appealFull.subjects.includes("VA"));
assert.ok(!appealFull.subjects.includes("Phy"));
assert.deepEqual(appealFull.subjects, ["Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT"]);
assert.equal(appealFull.includeExternal3rd, true);

const appealExt3 = getAppealAddOptions(offered9, ["Phy", "Chem"], true);
assert.ok(!appealExt3.subjects.includes("VA"));
assert.equal(appealExt3.includeExternal3rd, false);

// 5. Teacher Stage 1 offered derivation & remote drift badge helper
const s1Cfg = all10.map((s) => ({{
  subject: s,
  min_classes: s === "VA" ? 0 : (s === "Hist" ? 0 : 1),
  max_classes: s === "VA" ? 0 : 1,
}}));
assert.deepEqual(deriveOfferedSubjects(s1Cfg), offered9);
assert.deepEqual(deriveOfferedSubjects([{{ subject: "Phy", min_classes: 0, max_classes: 0 }}], all10), []);
assert.equal(
  hasRemoteOfferedSubjectDrift({{ isRemoteConnected: true, stage1Offered: offered9, remoteOffered: all10 }}),
  true
);
assert.equal(
  hasRemoteOfferedSubjectDrift({{ isRemoteConnected: true, stage1Offered: offered9, remoteOffered: offered9 }}),
  false
);
assert.equal(
  hasRemoteOfferedSubjectDrift({{ isRemoteConnected: false, stage1Offered: offered9, remoteOffered: all10 }}),
  false
);

// 6. Stage 1 F4 Repeater manual ranker excludes VA when 0 and preserves relative order when toggled back > 0
const fullWithVa2 = buildFullF4Order(
  all10,
  all10,
  draft10.map((s, idx) => ({{ subject: s, rank: idx + 1 }}))
);
assert.equal(fullWithVa2[1], "VA");
const vis9 = computeVisibleF4Ranks(all10, offered9, fullWithVa2);
assert.equal(vis9.has("VA"), false);
assert.equal(vis9.size, 9);
assert.equal(vis9.get("Econ"), 1);
assert.equal(vis9.get("Phy"), 2);
assert.equal(vis9.get("Bio"), 9);
const vis10Restored = computeVisibleF4Ranks(all10, all10, fullWithVa2);
assert.equal(vis10Restored.get("Econ"), 1);
assert.equal(vis10Restored.get("VA"), 2);
assert.equal(vis10Restored.get("Phy"), 3);

// 7. Default offered subjects exclude VA, and buildSuggestedSubjectsConfig defaults VA / Visual Arts to 0..0
assert.deepEqual(DEFAULT_OFFERED_SUBJECTS, offered9);
assert.ok(!DEFAULT_OFFERED_SUBJECTS.includes("VA"));
for (const alias of ["VA", "va", "Visual Arts", "visual art", "V.A.", "Elective [Visual Arts]"]) {{
  assert.equal(isDefaultZeroClassSubject(alias), true, alias);
}}
assert.equal(isDefaultZeroClassSubject("Phy"), false);
assert.equal(isDefaultZeroClassSubject("ICT"), false);
const sugg = buildSuggestedSubjectsConfig(
  {{
    subjects: ["Phy", "Chem", "Bio", "Hist", "C.Hist", "Visual Arts"],
    demand: {{
      Phy: {{ top_3: 64 }},
      Chem: {{ top_3: 64 }},
      Bio: {{ top_3: 32 }},
      Hist: {{ top_3: 5 }},
      "C.Hist": {{ top_3: 6 }},
      "Visual Arts": {{ top_3: 48 }},
    }},
  }},
  3,
  32
);
const vaRow = sugg.find((r) => r.subject === "Visual Arts");
assert.ok(vaRow, "Visual Arts stays present as editable row");
assert.equal(vaRow.min_classes, 0);
assert.equal(vaRow.max_classes, 0);
// Visual Arts must not consume the 2-subject low-demand 0..1 flexible budget
assert.equal(sugg.find((r) => r.subject === "Hist").min_classes, 0);
assert.equal(sugg.find((r) => r.subject === "Hist").max_classes, 1);
assert.equal(sugg.find((r) => r.subject === "C.Hist").min_classes, 0);
assert.equal(sugg.find((r) => r.subject === "C.Hist").max_classes, 1);
assert.deepEqual(deriveOfferedSubjects(sugg), ["Phy", "Chem", "Bio", "Hist", "C.Hist"]);

console.log("NODE_OFFERED_SYNC_OK");
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, f"Node assertion failed:\nSTDOUT: {proc.stdout}\nSTDERR: {proc.stderr}")
        self.assertIn("NODE_OFFERED_SYNC_OK", proc.stdout)

        # Cross-tab BroadcastChannel, focus/visibility, local sync endpoint, and drift badge wiring
        app_js = (REPO_ROOT / "static" / "js" / "app.js").read_text(encoding="utf-8")
        stu_js = (REPO_ROOT / "firebase" / "public" / "js" / "student.js").read_text(encoding="utf-8")
        idx_html = (REPO_ROOT / "static" / "index.html").read_text(encoding="utf-8")
        self.assertIn('subject-allocator-portal', app_js)
        self.assertIn('typeof BroadcastChannel', app_js)
        self.assertIn("/api/portal/local-offered-subjects", app_js)
        self.assertIn('subject-allocator-portal', stu_js)
        self.assertIn('typeof BroadcastChannel', stu_js)
        self.assertIn("visibilitychange", stu_js)
        self.assertIn('addEventListener("focus"', stu_js)
        self.assertIn("portalSubjectDriftBadge", idx_html)
        self.assertIn("Unpublished subject change", idx_html)


class TestFirestoreSslVerification(unittest.TestCase):
    """Strict TLS verification and root CA bundle fallback tests."""

    def _trusted_ca_pem(self) -> str:
        # Windows loads roots from its certificate store, without a Unix PEM file.
        roots = _build_verified_ssl_context().get_ca_certs(binary_form=True)
        self.assertTrue(roots, "Expected at least one trusted CA")
        return ssl.DER_cert_to_PEM_cert(roots[0])

    def test_build_verified_ssl_context_strict_defaults_and_empty_fallback(self) -> None:
        direct_ctx = _build_verified_ssl_context()
        self.assertEqual(direct_ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(direct_ctx.check_hostname)
        self.assertGreater(len(direct_ctx.get_ca_certs()), 0)

        empty_ctx = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
        self.assertEqual(len(empty_ctx.get_ca_certs()), 0)
        tmpdir = tempfile.TemporaryDirectory()
        self.addCleanup(tmpdir.cleanup)
        bundle = Path(tmpdir.name) / "system.pem"
        bundle.write_text(self._trusted_ca_pem(), encoding="ascii")
        clean_env = {k: v for k, v in os.environ.items() if k != "SSL_CERT_FILE"}
        with (
            mock.patch.dict(os.environ, clean_env, clear=True),
            mock.patch.dict(sys.modules, {"certifi": None}),
            mock.patch("allocator.firebase_sync._SYSTEM_CA_BUNDLE_PATHS", (str(bundle),)),
            mock.patch("allocator.firebase_sync.ssl.create_default_context", return_value=empty_ctx),
        ):
            ctx = _build_verified_ssl_context()

        self.assertIs(ctx, empty_ctx)
        self.assertEqual(ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(ctx.check_hostname)
        self.assertGreater(len(ctx.get_ca_certs()), 0)

    def test_build_verified_ssl_context_ca_priority_order(self) -> None:
        system_ca = self._trusted_ca_pem()

        with tempfile.TemporaryDirectory() as tmpdir:
            env_bundle = Path(tmpdir) / "env-cert.pem"
            certifi_bundle = Path(tmpdir) / "certifi-cert.pem"
            bad_bundle = Path(tmpdir) / "invalid-cert.pem"
            env_bundle.write_text(system_ca, encoding="ascii")
            certifi_bundle.write_text(system_ca, encoding="ascii")
            bad_bundle.write_text("not a pem bundle\n", encoding="utf-8")

            fake_certifi = types.SimpleNamespace(where=lambda: str(certifi_bundle))

            # 1. SSL_CERT_FILE takes precedence over certifi and OS bundles
            loaded_env: list[str] = []
            ctx1 = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            orig_load1 = ctx1.load_verify_locations

            def spy_load1(*args: Any, **kwargs: Any) -> Any:
                if kwargs.get("cafile"):
                    loaded_env.append(str(kwargs["cafile"]))
                return orig_load1(*args, **kwargs)

            with (
                mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(env_bundle)}, clear=False),
                mock.patch.dict(sys.modules, {"certifi": fake_certifi}),
                mock.patch("allocator.firebase_sync.ssl.create_default_context", return_value=ctx1),
                mock.patch.object(ctx1, "load_verify_locations", side_effect=spy_load1),
            ):
                res1 = _build_verified_ssl_context()
            self.assertEqual(loaded_env, [str(env_bundle)])
            self.assertEqual(res1.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(res1.check_hostname)
            self.assertGreater(len(res1.get_ca_certs()), 0)

            # 2. Invalid SSL_CERT_FILE falls through to certifi.where() before OS bundles
            loaded_certifi: list[str] = []
            ctx2 = ssl.SSLContext(ssl.PROTOCOL_TLS_CLIENT)
            orig_load2 = ctx2.load_verify_locations

            def spy_load2(*args: Any, **kwargs: Any) -> Any:
                if kwargs.get("cafile"):
                    loaded_certifi.append(str(kwargs["cafile"]))
                return orig_load2(*args, **kwargs)

            with (
                mock.patch.dict(os.environ, {"SSL_CERT_FILE": str(bad_bundle)}, clear=False),
                mock.patch.dict(sys.modules, {"certifi": fake_certifi}),
                mock.patch("allocator.firebase_sync.ssl.create_default_context", return_value=ctx2),
                mock.patch.object(ctx2, "load_verify_locations", side_effect=spy_load2),
            ):
                res2 = _build_verified_ssl_context()
            self.assertEqual(loaded_certifi, [str(bad_bundle), str(certifi_bundle)])
            self.assertEqual(res2.verify_mode, ssl.CERT_REQUIRED)
            self.assertTrue(res2.check_hostname)
            self.assertGreater(len(res2.get_ca_certs()), 0)

    def test_rest_client_passes_ssl_context_to_urlopen(self) -> None:
        class _FakeResponse:
            def __init__(self, payload: dict[str, Any]) -> None:
                self._raw = json.dumps(payload).encode("utf-8")

            def read(self) -> bytes:
                return self._raw

            def __enter__(self) -> _FakeResponse:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
                return False

        custom_ctx = _build_verified_ssl_context()
        seen_contexts: list[Any] = []

        def fake_urlopen(req: Any, *args: Any, **kwargs: Any) -> _FakeResponse:
            seen_contexts.append(kwargs.get("context"))
            return _FakeResponse({"fields": {"stage": {"stringValue": "stage1_open"}}})

        client_custom = FirestoreRestClient("demo-proj", id_token="tok", ssl_context=custom_ctx)
        with mock.patch("allocator.firebase_sync.urllib.request.urlopen", side_effect=fake_urlopen):
            doc = client_custom.get_doc("config/public")
            client_custom.patch_doc("config/public", {"stage": "stage1_open"})
        self.assertEqual(doc, {"stage": "stage1_open"})
        self.assertEqual(len(seen_contexts), 2)
        for used_ctx in seen_contexts:
            self.assertIs(used_ctx, custom_ctx)

        seen_default: list[Any] = []

        def fake_urlopen_default(req: Any, *args: Any, **kwargs: Any) -> _FakeResponse:
            seen_default.append(kwargs.get("context"))
            return _FakeResponse({"writeResults": [{}]})

        client_default = FirestoreRestClient("demo-proj", id_token="tok")
        with mock.patch("allocator.firebase_sync.urllib.request.urlopen", side_effect=fake_urlopen_default):
            client_default.batch_write_docs([("config/public", {"stage": "closed"})])
        self.assertEqual(len(seen_default), 1)
        default_ctx = seen_default[0]
        self.assertIsInstance(default_ctx, ssl.SSLContext)
        self.assertEqual(default_ctx.verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(default_ctx.check_hostname)
        self.assertGreater(len(default_ctx.get_ca_certs()), 0)

    def test_rest_client_delete_doc_uses_verified_ssl_context(self) -> None:
        class _EmptyResponse:
            def read(self) -> bytes:
                return b"{}"

            def __enter__(self) -> _EmptyResponse:
                return self

            def __exit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
                return False

        custom_ctx = _build_verified_ssl_context()
        seen: list[tuple[str, str, Any]] = []

        def fake_urlopen(req: Any, *args: Any, **kwargs: Any) -> _EmptyResponse:
            seen.append((req.get_method(), req.full_url, kwargs.get("context")))
            return _EmptyResponse()

        client = FirestoreRestClient("demo-proj", id_token="tok", ssl_context=custom_ctx)
        with mock.patch("allocator.firebase_sync.urllib.request.urlopen", side_effect=fake_urlopen):
            deleted = client.delete_doc("students/260001")
        self.assertTrue(deleted)
        self.assertEqual(len(seen), 1)
        self.assertEqual(seen[0][0], "DELETE")
        self.assertTrue(seen[0][1].endswith("/students/260001"))
        self.assertIs(seen[0][2], custom_ctx)
        self.assertEqual(seen[0][2].verify_mode, ssl.CERT_REQUIRED)
        self.assertTrue(seen[0][2].check_hostname)


def _build_minimal_multi_sheet_xlsx(sheets: list[tuple[str, list[list[Any]]]]) -> bytes:
    """Create a valid pure-stdlib multi-sheet .xlsx workbook for roster parser tests."""
    import io
    import zipfile
    from xml.sax.saxutils import escape as xml_escape

    def col_letter(idx: int) -> str:
        out = ""
        n = idx + 1
        while n > 0:
            n, rem = divmod(n - 1, 26)
            out = chr(65 + rem) + out
        return out

    wb_sheets_xml = []
    wb_rels_xml = []
    ct_overrides = [
        '<Override PartName="/xl/workbook.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.sheet.main+xml"/>'
    ]
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as zf:
        for s_idx, (name, rows) in enumerate(sheets, start=1):
            rid = f"rId{s_idx}"
            wb_sheets_xml.append(f'<sheet name="{xml_escape(name)}" sheetId="{s_idx}" r:id="{rid}"/>')
            wb_rels_xml.append(
                f'<Relationship Id="{rid}" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/worksheet" Target="worksheets/sheet{s_idx}.xml"/>'
            )
            ct_overrides.append(
                f'<Override PartName="/xl/worksheets/sheet{s_idx}.xml" ContentType="application/vnd.openxmlformats-officedocument.spreadsheetml.worksheet+xml"/>'
            )
            row_xml_parts = []
            for r_i, row in enumerate(rows, start=1):
                cell_parts = []
                for c_i, val in enumerate(row):
                    if val is None or val == "":
                        continue
                    ref = f"{col_letter(c_i)}{r_i}"
                    if isinstance(val, (int, float)) and not isinstance(val, bool):
                        cell_parts.append(f'<c r="{ref}"><v>{val}</v></c>')
                    else:
                        cell_parts.append(
                            f'<c r="{ref}" t="inlineStr"><is><t>{xml_escape(str(val))}</t></is></c>'
                        )
                row_xml_parts.append(f'<row r="{r_i}">{"".join(cell_parts)}</row>')
            sheet_xml = (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                f'<sheetData>{"".join(row_xml_parts)}</sheetData>'
                "</worksheet>"
            )
            zf.writestr(f"xl/worksheets/sheet{s_idx}.xml", sheet_xml.encode("utf-8"))

        zf.writestr(
            "[Content_Types].xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Types xmlns="http://schemas.openxmlformats.org/package/2006/content-types">'
                '<Default Extension="rels" ContentType="application/vnd.openxmlformats-package.relationships+xml"/>'
                '<Default Extension="xml" ContentType="application/xml"/>'
                f'{"".join(ct_overrides)}'
                "</Types>"
            ).encode("utf-8"),
        )
        zf.writestr(
            "_rels/.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                '<Relationship Id="rId1" Type="http://schemas.openxmlformats.org/officeDocument/2006/relationships/officeDocument" Target="xl/workbook.xml"/>'
                "</Relationships>"
            ).encode("utf-8"),
        )
        zf.writestr(
            "xl/workbook.xml",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<workbook xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main" '
                'xmlns:r="http://schemas.openxmlformats.org/officeDocument/2006/relationships">'
                f'<sheets>{"".join(wb_sheets_xml)}</sheets>'
                "</workbook>"
            ).encode("utf-8"),
        )
        zf.writestr(
            "xl/_rels/workbook.xml.rels",
            (
                '<?xml version="1.0" encoding="UTF-8"?>'
                '<Relationships xmlns="http://schemas.openxmlformats.org/package/2006/relationships">'
                f'{"".join(wb_rels_xml)}'
                "</Relationships>"
            ).encode("utf-8"),
        )
    return buf.getvalue()


class TestChoicesPreviewRosterImportAndSeeding(unittest.TestCase):
    """Tests for (A) Choices preview helper, (B) opt-in choice seeding, and (C) roster import + clear portal."""

    def test_parse_student_roster_plain_csv_multisheet_xlsx_marksheet_and_choices(self) -> None:
        # 1. Plain CSV namelist with F3 Repeater marker + summary footer row
        plain_csv = (
            "Class,#,ID,Name,姓名,Email,Status\n"
            "3W,1,260001,Alice Chan,陳小明,s260001@wahyan.edu.hk,\n"
            "3W,2,260002,Bob Lee,李大文,,F3 Repeater\n"
            "3Y,1,260003,Carol Ng,吳嘉樂,S260003@WAHYAN.EDU.HK,Active\n"
            "Total,,,3,,,\n"
        ).encode("utf-8")
        res_csv = parse_student_roster(plain_csv, "f3_namelist.csv")
        self.assertFalse(res_csv["has_choices"])
        self.assertTrue(res_csv["roster_only"])
        self.assertEqual(res_csv["source_kind"], "namelist")
        self.assertEqual(res_csv["total_students"], 3)
        self.assertEqual(res_csv["active_students_count"], 2)
        self.assertEqual(res_csv["excluded_count"], 1)
        self.assertEqual(res_csv["class_counts"], {"3W": 2, "3Y": 1})
        self.assertEqual(res_csv["students"][0]["id_str"], "260001")
        self.assertEqual(res_csv["students"][0]["class_name"], "3W")
        self.assertEqual(res_csv["students"][0]["class_no"], 1)
        self.assertEqual(res_csv["students"][0]["email"], "s260001@wahyan.edu.hk")
        self.assertTrue(res_csv["students"][1]["excluded"])
        self.assertEqual(res_csv["students"][2]["email"], "s260003@wahyan.edu.hk")
        assert_outbound_safe(res_csv, context="parse_student_roster/csv")

        # 2. Multi-sheet .xlsx namelist (class inferred from sheet names, skips non-roster Notes sheet)
        xlsx_bytes = _build_minimal_multi_sheet_xlsx(
            [
                ("Notes", [["School term note only"]]),
                ("3W", [["#", "ID", "Name", "姓名", "Repeater"], [1, 260101, "David Ho", "何大偉", ""], [2, 260102, "Eric Mak", "麥志強", "Yes"]]),
                ("3H", [["#", "ID", "Name", "Email"], [1, 260201, "Frank Lam", "s260201@wahyan.edu.hk"]]),
            ]
        )
        res_xlsx = parse_student_roster(xlsx_bytes, "f3_classes.xlsx")
        self.assertFalse(res_xlsx["has_choices"])
        self.assertTrue(res_xlsx["roster_only"])
        self.assertEqual(res_xlsx["total_students"], 3)
        self.assertEqual(res_xlsx["active_students_count"], 2)
        self.assertEqual(res_xlsx["excluded_count"], 1)
        self.assertEqual(res_xlsx["classes"], ["3W", "3H"])
        self.assertTrue(res_xlsx["students"][1]["excluded"])
        assert_outbound_safe(res_xlsx, context="parse_student_roster/xlsx")

        # 3. Master Marksheet .xlsx (with 1..4 Rank columns & exam marks!) -> marks completely stripped!
        mm_bytes = _build_minimal_multi_sheet_xlsx(
            [
                (
                    "Master",
                    [
                        ["Form 3 Annual Master Marksheet 2026-2027"],
                        [
                            "Class", "#", "ID", "Name", "姓名", "Status",
                            "CHIN Total [100]", "ENG Total [100]", "MATHS Total [100]",
                            "Computer Literacy [100]", "Physics [100]", "Physics Rank",
                            "Chemistry [100]", "Chemistry Rank", "Average Score",
                        ],
                        ["3W", 1, 260301, "Grace Lau", "劉思雅", "", 84.5, 91.25, 96.75, 88.0, 94.5, 1, 92.25, 1, 91.375],
                        ["3W", 2, 260302, "Henry Tse", "謝浩然", "F3 Repeater", 41.5, 48.25, 44.75, 52.0, 39.5, 3, 42.25, 3, 44.125],
                        ["3K", 1, 260303, "Ivan Wong", "黃子軒", "", 78.5, 82.25, 85.75, 79.0, 81.5, 2, 80.25, 2, 81.25],
                        ["Average", "", "", "", "", "", 68.1, 73.9, 75.7, 73.0, 71.8, "", 71.6, "", 72.25],
                    ],
                )
            ]
        )
        res_mm = parse_student_roster(mm_bytes, "F3_Master_Marksheet.xlsx")
        self.assertFalse(res_mm["has_choices"])
        self.assertTrue(res_mm["roster_only"])
        self.assertEqual(res_mm["source_kind"], "master_marksheet")
        self.assertEqual(res_mm["total_students"], 3)
        self.assertEqual(res_mm["active_students_count"], 2)
        self.assertEqual(res_mm["excluded_count"], 1)
        assert_outbound_safe(res_mm, context="parse_student_roster/marksheet")
        dumped_mm = json.dumps(res_mm, ensure_ascii=False)
        for secret_val in ("91.25", "96.75", "94.5", "91.375", "44.125", "72.25", "Average Score", "Physics Rank"):
            self.assertNotIn(secret_val, dumped_mm)
        self.assertEqual(_collect_all_keys(res_mm) & FORBIDDEN_SENSITIVE_KEYS, set())

        # 4. Full ranked choices CSV -> has_choices=True, roster_only=False
        sample_choices_csv, _ = generate_sample_csvs()
        res_choices = parse_student_roster(sample_choices_csv, "sample_choices.csv")
        self.assertTrue(res_choices["has_choices"])
        self.assertFalse(res_choices["roster_only"])
        self.assertGreaterEqual(len(res_choices["subjects"]), 6)
        self.assertGreater(res_choices["total_students"], 0)

        # Optional real Form A .numbers smoke test if mounted locally
        form_a = FORM_A_PATH
        if form_a.is_file():
            res_fa = parse_student_roster(form_a.read_bytes(), form_a.name)
            self.assertTrue(res_fa["has_choices"])
            self.assertFalse(res_fa["roster_only"])
            self.assertEqual(res_fa["total_students"], 142)

    def test_push_submissions_from_cohort_remaps_va_zero_skips_excluded_and_existing(self) -> None:
        all_subjects = ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT", "VA"]
        offered_9 = [s for s in all_subjects if s != "VA"]

        students = [
            {
                "id_str": "260001",
                "class": "3W",
                "num": 1,
                "name": "Student One",
                # VA ranked 2nd -> after VA=0, Chem..ICT shift up by 1!
                "ranks": [1, 3, 4, 5, 6, 7, 8, 9, 10, 2],
                "external_3rd": [],
                "external_4th": ["Music"],
                "marks": 99.5,  # must never leak
            },
            {
                "id_str": "260002",
                "class": "3W",
                "num": 2,
                "name": "Student Two Ext3",
                "ranks": [2, 1, 3, 4, 5, 6, 7, 8, 9, 10],
                "external_3rd": ["PE"],
                "external_4th": [],
                "math_module": "M2",
            },
            {
                "id_str": "260003",
                "class": "3W",
                "num": 3,
                "name": "Already Submitted",
                "ranks": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                "external_3rd": [],
                "external_4th": [],
            },
            {
                "id_str": "260004",
                "class": "3W",
                "num": 4,
                "name": "Excluded Flag",
                "ranks": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
                "excluded": True,
            },
            {
                "id_str": "260005",
                "class": "3W",
                "num": 5,
                "name": "Excluded By List",
                "ranks": [1, 2, 3, 4, 5, 6, 7, 8, 9, 10],
            },
            {
                "id_str": "260006",
                "class": "3W",
                "num": 6,
                "name": "Invalid Duplicate Ranks",
                "ranks": [1, 1, 3, 4, 5, 6, 7, 8, 9, 10],
            },
        ]

        store = LocalPortalStore()
        push_portal_config(store, {"stage": "stage1_open", "offeredSubjects": offered_9})
        push_roster(store, students, excluded_ids=["260005"])
        # Pre-seed an existing student submission for 260003
        original_ranks = [9, 8, 7, 6, 5, 4, 3, 2, 1]
        store.student_submit_stage1("260003", {"ranks": original_ranks, "mathModule": "M1"})

        res1 = push_submissions_from_cohort(
            store,
            students,
            offered_subjects=offered_9,
            all_subjects=all_subjects,
            excluded_ids=["260005"],
            overwrite_existing=False,
        )
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["pushed_count"], 2)
        self.assertEqual(res1["skipped_existing"], 1)
        self.assertEqual(res1["skipped_excluded"], 2)
        self.assertEqual(res1["skipped_invalid"], 1)
        self.assertEqual(res1["remapped_count"], 2)

        sub1 = store.get_doc("submissions/260001")
        sub2 = store.get_doc("submissions/260002")
        sub3 = store.get_doc("submissions/260003")
        assert sub1 is not None and sub2 is not None and sub3 is not None
        self.assertEqual(sub1["ranks"], [1, 2, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual(sub1["mathModule"], "Neither")
        self.assertEqual(sub1["external3rd"], "")
        self.assertEqual(sub1["external4th"], "Music")
        self.assertEqual(sub1["inSchoolBlocks"], 3)
        self.assertTrue(set(sub1.keys()).issubset(ALLOWED_SUBMISSION_KEYS))
        assert_outbound_safe(sub1, context="sub1")

        self.assertEqual(sub2["ranks"], [2, 1, 3, 4, 5, 6, 7, 8, 9])
        self.assertEqual(sub2["mathModule"], "M2")
        self.assertEqual(sub2["external3rd"], "PE")
        self.assertEqual(sub2["inSchoolBlocks"], 2)
        assert_outbound_safe(sub2, context="sub2")

        # Existing student 260003 untouched!
        self.assertEqual(sub3["ranks"], original_ranks)
        self.assertEqual(sub3["mathModule"], "M1")
        self.assertIsNone(store.get_doc("submissions/260004"))
        self.assertIsNone(store.get_doc("submissions/260005"))
        self.assertIsNone(store.get_doc("submissions/260006"))

        # overwrite_existing=True updates 260003
        res2 = push_submissions_from_cohort(
            store,
            students,
            offered_subjects=offered_9,
            all_subjects=all_subjects,
            excluded_ids=["260005"],
            overwrite_existing=True,
        )
        self.assertEqual(res2["pushed_count"], 3)
        self.assertEqual(res2["skipped_existing"], 0)
        sub3_after = store.get_doc("submissions/260003")
        assert sub3_after is not None
        self.assertEqual(sub3_after["ranks"], [1, 2, 3, 4, 5, 6, 7, 8, 9])

    def test_push_submissions_normalizes_form_a_math_choices_and_simulator_explicit_none(self) -> None:
        offered = ["Phy", "Chem", "Bio", "Econ"]
        students = [
            {"id_str": "261001", "class": "3W", "num": 1, "name": "S1", "ranks": [1, 2, 3, 4], "math_module_choice": "1. M1 only"},
            {"id_str": "261002", "class": "3W", "num": 2, "name": "S2", "ranks": [1, 2, 3, 4], "math_module_choice": "2. M2 only"},
            {"id_str": "261003", "class": "3W", "num": 3, "name": "S3", "ranks": [1, 2, 3, 4], "math_module_choice": "3. Either M1 or M2 but prefer M1 (M1>M2)"},
            {"id_str": "261004", "class": "3W", "num": 4, "name": "S4", "ranks": [1, 2, 3, 4], "math_module_choice": "4. Either M1 or M2 but prefer M2 (M2>M1)"},
            {"id_str": "261005", "class": "3W", "num": 5, "name": "S5", "ranks": [1, 2, 3, 4], "math_module_choice": "5. Compulsory Part only (Neither M1 nor M2)"},
            {"id_str": "261006", "class": "3W", "num": 6, "name": "S6", "ranks": [1, 2, 3, 4]},
        ]
        store = LocalPortalStore()
        push_portal_config(store, {"stage": "stage1_open", "offeredSubjects": offered, "m1Cap": 36, "m2Cap": 36})
        push_roster(store, students)
        res = push_submissions_from_cohort(store, students[:5], offered_subjects=offered)
        self.assertEqual(res["pushed_count"], 5)
        self.assertEqual(store.get_doc("submissions/261001")["mathModule"], "M1")
        self.assertEqual(store.get_doc("submissions/261002")["mathModule"], "M2")
        self.assertEqual(store.get_doc("submissions/261003")["mathModule"], "M1>M2")
        self.assertEqual(store.get_doc("submissions/261004")["mathModule"], "M2>M1")
        self.assertEqual(store.get_doc("submissions/261005")["mathModule"], "Neither")

        # Simulator accepts explicit Form A option 5 none text and rejects arbitrary garbage
        store.student_submit_stage1(
            "261006",
            {"ranks": [1, 2, 3, 4], "mathModule": "5. Compulsory Part only (Neither M1 nor M2)", "parentDiscussed": True},
        )
        self.assertEqual(store.get_doc("submissions/261006")["mathModule"], "")
        with self.assertRaises(ValueError):
            store.student_submit_stage1(
                "261006",
                {"ranks": [1, 2, 3, 4], "mathModule": "invalid_math_token", "parentDiscussed": True},
            )

        pulled = pull_stage1_submissions(store, backup_dir=None)
        md = pulled["cohort"]["math_demand"]
        self.assertEqual(
            (md["m1_only"], md["m2_only"], md["m1_backup_m2"], md["m2_backup_m1"], md["none"]),
            (1, 1, 1, 1, 2),
        )

    def test_clear_portal_data_preserves_audit_logs_and_admins_on_local_and_rest(self) -> None:
        def _seed(client: LocalPortalStore | FirestoreRestClient) -> None:
            push_portal_config(
                client,
                {"stage": "stage1_open", "offeredSubjects": ["Phy", "Chem", "Bio"]},
                admin_emails=["kenwong@wahyan.edu.hk", "vp@wahyan.edu.hk"],
            )
            push_roster(
                client,
                [
                    {"id_str": "260001", "class": "3W", "num": 1, "name": "Alice"},
                    {"id_str": "260002", "class": "3W", "num": 2, "name": "Bob"},
                ],
            )
            push_submissions_from_cohort(
                client,
                [{"id_str": "260001", "ranks": [1, 2, 3]}],
                offered_subjects=["Phy", "Chem", "Bio"],
            )
            client.patch_doc(
                "results/260001",
                sanitize_result_doc(
                    {"id_str": "260001", "assignments": [{"block": "X1", "subject": "Phy"}]},
                    is_final=False,
                ),
            )
            client.patch_doc(
                "appeals/260001",
                {
                    "studentId": "260001",
                    "email": "s260001@wahyan.edu.hk",
                    "dropSubject": "Phy",
                    "addSubject": "Chem",
                    "submittedAt": FirestoreTimestamp("2026-06-01T00:00:00Z"),
                },
            )
            client.create_doc(
                "auditLogs",
                {
                    "studentId": "260001",
                    "email": "s260001@wahyan.edu.hk",
                    "action": "stage1_submit",
                    "stage": "stage1_open",
                    "summary": "Initial submit",
                    "createdAt": FirestoreTimestamp("2026-06-01T00:00:00Z"),
                },
                document_id="log_keep_1",
            )

        # LocalPortalStore
        local = LocalPortalStore()
        _seed(local)
        cleared_no_res = clear_portal_data(local, clear_results=False, close_stage=False)
        self.assertEqual(cleared_no_res["deleted"]["students"], 2)
        self.assertEqual(cleared_no_res["deleted"]["submissions"], 1)
        self.assertEqual(cleared_no_res["deleted"]["results"], 0)
        self.assertEqual(cleared_no_res["deleted"]["appeals"], 1)
        self.assertEqual(len(local.list_docs("results")), 1)
        self.assertEqual(len(local.list_docs("auditLogs")), 1)
        self.assertIsNotNone(local.get_doc("config/admins"))
        self.assertEqual((local.get_doc("config/public") or {}).get("stage"), "stage1_open")

        cleared_all = clear_portal_data(local, clear_results=True, close_stage=True)
        self.assertEqual(cleared_all["deleted"]["results"], 1)
        self.assertEqual(cleared_all["stage"], "closed")
        self.assertEqual(len(local.list_docs("results")), 0)
        self.assertEqual(len(local.list_docs("auditLogs")), 1)
        self.assertIsNotNone(local.get_doc("config/admins"))

        # FirestoreRestClient against MockFirestoreServer
        mock_fs = MockFirestoreServer()
        mock_fs.start()
        try:
            rest = FirestoreRestClient(
                project_id=mock_fs.project_id,
                id_token=mock_fs.expected_token,
                base_url=mock_fs.base_url,
            )
            _seed(rest)
            res = clear_portal_data(rest, clear_results=True, close_stage=False)
            self.assertEqual(res["deleted"], {"students": 2, "submissions": 1, "results": 1, "appeals": 1})
            self.assertEqual(res["deleted_total"], 5)
            remaining = set(mock_fs.all_py_docs().keys())
            self.assertIn("auditLogs/log_keep_1", remaining)
            self.assertIn("config/admins", remaining)
            self.assertIn("config/public", remaining)
            self.assertFalse(any(k.startswith(("students/", "submissions/", "results/", "appeals/")) for k in remaining))
        finally:
            mock_fs.stop()

    def test_http_endpoints_parse_roster_include_choices_and_clear(self) -> None:
        mock_fs = MockFirestoreServer()
        mock_fs.start()
        store = LocalPortalStore()
        with tempfile.TemporaryDirectory() as tmpdir:
            srv = create_server(
                "127.0.0.1",
                0,
                quiet=True,
                portal_config_path=Path(tmpdir) / ".portal_config.json",
                portal_backups_dir=Path(tmpdir) / "backups",
                local_portal=store,
            )
            port = srv.server_address[1]
            t = threading.Thread(target=srv.serve_forever, daemon=True)
            t.start()
            try:
                def _post(path: str, payload: dict[str, Any], headers: dict[str, str] | None = None) -> dict[str, Any]:
                    raw = json.dumps(payload).encode("utf-8")
                    hdrs = {"Content-Type": "application/json", **(headers or {})}
                    req = urllib.request.Request(f"http://127.0.0.1:{port}{path}", data=raw, headers=hdrs, method="POST")
                    with urllib.request.urlopen(req, timeout=10) as resp:
                        return json.loads(resp.read().decode("utf-8"))

                # 1. Clear pre-seeded simulator roster & verify 0/0 status
                clr0 = _post("/api/portal/clear", {"target": "simulator"})
                self.assertTrue(clr0["ok"])
                self.assertEqual(clr0["status"]["total_roster"], 0)

                # 2. Parse plain namelist CSV
                namelist = "Class,#,ID,Name,Email\n3W,1,260501,Sam Ho,s260501@wahyan.edu.hk\n3W,2,260502,Tim Lo,\n"
                parsed_nl = _post("/api/portal/parse-roster", {"filename": "names.csv", "text": namelist})
                self.assertTrue(parsed_nl["roster_only"])
                self.assertFalse(parsed_nl["has_choices"])
                self.assertEqual(parsed_nl["total_students"], 2)

                # 3. Parse choices CSV & push with include_choices=True and VA excluded (3 -> 2 subjects)
                choices_csv = (
                    "Class,#,ID,Name,Phy,Chem,VA,PE\n"
                    "3W,1,260601,Uma Li,1st,3rd,2nd,\n"
                    '3W,2,260602,Vic Wu,2nd,1st,3rd,"Yes, PE as a 3rd elective"\n'
                )
                parsed_ch = _post("/api/portal/parse-roster", {"filename": "choices.csv", "text": choices_csv})
                self.assertTrue(parsed_ch["has_choices"])
                self.assertFalse(parsed_ch["roster_only"])

                for target_kwargs in (
                    {"target": "simulator"},
                    {
                        "target": "firebase",
                        "project_id": mock_fs.project_id,
                        "firestore_base_url": mock_fs.base_url,
                        "id_token": mock_fs.expected_token,
                    },
                ):
                    pushed = _post(
                        "/api/portal/push-roster",
                        {
                            **target_kwargs,
                            "students": parsed_ch["students"],
                            "config": {"stage": "stage1_open", "offeredSubjects": ["Phy", "Chem"]},
                            "all_subjects": ["Phy", "Chem", "VA"],
                            "include_choices": True,
                            "overwrite_choices": False,
                        },
                    )
                    self.assertEqual(pushed["pushed_count"], 2)
                    self.assertEqual(pushed["choices_pushed_count"], 2)
                    self.assertEqual(pushed["choices_skipped_existing"], 0)

                    # Pushing again skips existing submissions by default
                    pushed_again = _post(
                        "/api/portal/push-roster",
                        {
                            **target_kwargs,
                            "students": parsed_ch["students"],
                            "all_subjects": ["Phy", "Chem", "VA"],
                            "offered_subjects": ["Phy", "Chem"],
                            "include_choices": True,
                        },
                    )
                    self.assertEqual(pushed_again["choices_pushed_count"], 0)
                    self.assertEqual(pushed_again["choices_skipped_existing"], 2)

                    # Clear portal
                    cleared = _post("/api/portal/clear", {**target_kwargs, "clear_results": True})
                    self.assertEqual(cleared["deleted"]["students"], 2)
                    self.assertEqual(cleared["deleted"]["submissions"], 2)
                    self.assertEqual(cleared["status"]["total_roster"], 0)
                    self.assertEqual(cleared["status"]["submitted_count"], 0)

                # Verify index.html wires all new Stage 1 & Student portal IDs
                with urllib.request.urlopen(f"http://127.0.0.1:{port}/", timeout=10) as resp:
                    html = resp.read()
                for token in (
                    b"choicesPreviewDisclosure",
                    b"choicesPreviewClassSelect",
                    b"choicesPreviewSearchInput",
                    b"portalIncludeChoicesCheck",
                    b"portalRosterDropzone",
                    b"portalRosterFileInput",
                    b"portalRosterMeta",
                    b"btnPortalClear",
                ):
                    self.assertIn(token, html)
            finally:
                srv.shutdown()
                srv.server_close()
                mock_fs.stop()

    def test_frontend_choices_preview_helper_via_node(self) -> None:
        node_bin = shutil.which("node")
        if not node_bin:
            self.skipTest("node binary not available")
        app_js_url = (REPO_ROOT / "static" / "js" / "app.js").resolve().as_uri()
        script = f"""
import assert from 'node:assert/strict';
import {{ computePreviewRowChoices }} from {json.dumps(app_js_url)};

const all10 = ['Phy', 'Chem', 'Bio', 'Econ', 'BAFS', 'Geog', 'Hist', 'C.Hist', 'ICT', 'VA'];
const offered9 = all10.filter((s) => s !== 'VA');

// Standard student with VA ranked 2nd
const stNormal = {{
  ranks: [1, 3, 4, 5, 6, 7, 8, 9, 10, 2],
  external_3rd: [],
  external_4th: ['Music'],
}};
const p10 = computePreviewRowChoices(stNormal, all10, all10, 3);
assert.deepEqual(p10.primary.map((x) => [x.rank, x.subject]), [[1, 'Phy'], [2, 'VA'], [3, 'Chem']]);
assert.equal(p10.backups.length, 7);
assert.equal(p10.backups[6].rank, 10);
assert.deepEqual(p10.external, ['4th: Music']);

// VA = 0 -> VA stripped, remaining shifted to 1..9
const p9 = computePreviewRowChoices(stNormal, all10, offered9, 3);
assert.deepEqual(p9.primary.map((x) => [x.rank, x.subject]), [[1, 'Phy'], [2, 'Chem'], [3, 'Bio']]);
assert.equal(p9.backups.length, 6);
assert.equal(p9.backups[0].rank, 4);
assert.equal(p9.backups[5].rank, 9);
assert.ok(!p9.backups.some((x) => x.subject === 'VA'));

// External 3rd student -> Primary shows 1st-2nd only; backups start at 3rd
const stExt3 = {{
  ranks: [2, 1, 3, 4, 5, 6, 7, 8, 9, 10],
  external_3rd: ['PE'],
  external_4th: [],
}};
const pe9 = computePreviewRowChoices(stExt3, all10, offered9, 3);
assert.deepEqual(pe9.primary.map((x) => [x.rank, x.subject]), [[1, 'Chem'], [2, 'Phy']]);
assert.equal(pe9.backups.length, 7);
assert.equal(pe9.backups[0].rank, 3);
assert.equal(pe9.backups[0].subject, 'Bio');
assert.equal(pe9.backups[6].rank, 9);
assert.deepEqual(pe9.external, ['3rd: PE']);
console.log('PREVIEW_HELPER_OK');
"""
        proc = subprocess.run(
            [node_bin, "--input-type=module", "-e", script],
            capture_output=True,
            text=True,
            timeout=15,
            check=False,
        )
        self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
        self.assertIn("PREVIEW_HELPER_OK", proc.stdout)


class TestInterfaceColours(unittest.TestCase):
    def test_documented_and_shared_palette(self):
        def palette(relative):
            css = (REPO_ROOT / relative).read_text(encoding="utf-8")
            return dict(re.findall(r"(--color-[\w-]+):\s*(oklch\([^)]+\))", css))

        guide = palette("design.md")
        staff = palette("static/css/tokens.css")
        students = palette("firebase/public/css/student.css")
        self.assertEqual(len(guide), 27)
        self.assertEqual(len(students), 32)
        self.assertEqual(students, {key: staff[key] for key in students})
        self.assertEqual(guide, {key: staff[key] for key in guide})
        self.assertEqual(guide, {key: students[key] for key in guide})


class TestDeployFirebaseLauncher(unittest.TestCase):
    """Regression tests for macOS /bin/bash 3.2 compatibility in .command launchers."""

    def _bash(self) -> Path:
        default = Path(os.environ.get("ProgramFiles", "C:/Program Files")) / "Git/bin/bash.exe"
        bash = Path(os.environ.get("SUBJECT_ALLOCATOR_BASH", default if os.name == "nt" else "/bin/bash"))
        if not bash.is_file():
            self.skipTest("Bash not available")
        return bash

    def _launcher_env(self, bin_dir: Path) -> dict[str, str]:
        # The launcher must never pick up a real npx or Firebase CLI from PATH.
        tools = [str(self._bash().parents[1] / "usr/bin")] if os.name == "nt" else ["/usr/bin", "/bin"]
        env = os.environ.copy()
        env["PATH"] = os.pathsep.join([str(bin_dir), *tools])
        env["STUB_PYTHON"] = Path(sys.executable).as_posix()
        python = bin_dir / "python3"
        python.write_text('#!/bin/sh\nexec "$STUB_PYTHON" "$@"\n', encoding="utf-8", newline="\n")
        python.chmod(0o755)
        return env

    def _run_deploy_script(
        self,
        *,
        with_firebaserc: bool,
        stdin_text: str | None = None,
        via_root_launcher: bool = False,
    ) -> tuple[subprocess.CompletedProcess[str], list[list[str]]]:
        bash_bin = self._bash()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fb_dir = root / "firebase"
            pub_dir = fb_dir / "public"
            bin_dir = root / "bin"
            pub_dir.mkdir(parents=True)
            bin_dir.mkdir(parents=True)

            script_dst = fb_dir / "deploy_firebase.command"
            shutil.copy2(REPO_ROOT / "firebase" / "deploy_firebase.command", script_dst)
            script_dst.chmod(0o755)

            target_script = script_dst
            run_cwd = fb_dir
            if via_root_launcher:
                wrapper_dst = root / "Deploy Firebase Portal.command"
                shutil.copy2(REPO_ROOT / "Deploy Firebase Portal.command", wrapper_dst)
                wrapper_dst.chmod(0o755)
                target_script = wrapper_dst
                run_cwd = root

            (pub_dir / "firebase-config.js").write_text(
                "window.__FIREBASE_CONFIG__ = { projectId: 'wyhk-stub' };\n",
                encoding="utf-8",
            )
            if with_firebaserc:
                (fb_dir / ".firebaserc").write_text(
                    json.dumps({"projects": {"default": "wyhk-stub"}}) + "\n",
                    encoding="utf-8",
                )

            log_path = root / "npx_calls.jsonl"
            stub_npx = bin_dir / "npx"
            stub_npx.write_text(
                "#!/bin/sh\n"
                'exec "$STUB_PYTHON" -c \''
                "import json, os, sys; "
                'f = open(os.environ["STUB_NPX_LOG"], "a", encoding="utf-8"); '
                'f.write(json.dumps(sys.argv[1:]) + "\\n"); '
                "f.close()' \"$@\"\n",
                encoding="utf-8",
                newline="\n",
            )
            stub_npx.chmod(0o755)

            env = self._launcher_env(bin_dir)
            env["STUB_NPX_LOG"] = str(log_path)

            run_kwargs: dict[str, Any] = {
                "cwd": str(run_cwd),
                "env": env,
                "capture_output": True,
                "timeout": 15,
                "check": False,
            }
            if stdin_text is None:
                run_kwargs["stdin"] = subprocess.DEVNULL
            else:
                # Bash expects LF even when the test runner uses Windows text mode.
                run_kwargs["input"] = stdin_text.encode("utf-8")

            result = subprocess.run([str(bash_bin), target_script.as_posix()], **run_kwargs)
            proc = subprocess.CompletedProcess(
                result.args, result.returncode, result.stdout.decode("utf-8"), result.stderr.decode("utf-8")
            )
            calls = (
                [
                    json.loads(line)
                    for line in log_path.read_text(encoding="utf-8").splitlines()
                    if line
                ]
                if log_path.is_file()
                else []
            )
            return proc, calls

    def test_command_launchers_pass_bash_syntax_check(self) -> None:
        bash_bin = self._bash()
        for rel_path in (
            "Start Subject Allocator.command",
            "Deploy Firebase Portal.command",
            "firebase/deploy_firebase.command",
        ):
            with self.subTest(script=rel_path):
                proc = subprocess.run(
                    [str(bash_bin), "-n", (REPO_ROOT / rel_path).as_posix()],
                    capture_output=True,
                    text=True,
                    timeout=10,
                    check=False,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr)
                self.assertEqual(proc.stderr, "")

    def test_deploy_firebase_command_with_firebaserc_and_devnull(self) -> None:
        for via_root in (False, True):
            with self.subTest(via_root_launcher=via_root):
                proc, calls = self._run_deploy_script(
                    with_firebaserc=True,
                    stdin_text=None,
                    via_root_launcher=via_root,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
                self.assertNotIn("unbound variable", proc.stderr.lower())
                self.assertEqual(proc.stderr, "")
                self.assertIn("Using project from firebase/.firebaserc.", proc.stdout)
                self.assertIn("Deployment complete!", proc.stdout)
                self.assertEqual(
                    calls,
                    [
                        ["--yes", "firebase-tools", "login"],
                        [
                            "--yes",
                            "firebase-tools",
                            "deploy",
                            "--only",
                            "firestore:rules,firestore:indexes,hosting",
                        ],
                    ],
                )

    def test_deploy_firebase_command_without_firebaserc_prompts_project_id(self) -> None:
        for label, stdin_text, expected_extra in (
            ("newline", "wyhk-electives-2026\n", ["--project", "wyhk-electives-2026"]),
            ("eof_no_newline", "wyhk-electives-2026", ["--project", "wyhk-electives-2026"]),
            ("empty_eof", None, []),
        ):
            with self.subTest(case=label):
                proc, calls = self._run_deploy_script(
                    with_firebaserc=False,
                    stdin_text=stdin_text,
                )
                self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
                self.assertNotIn("unbound variable", proc.stderr.lower())
                self.assertEqual(proc.stderr, "")
                self.assertNotIn("Using project from firebase/.firebaserc.", proc.stdout)
                self.assertIn("Deployment complete!", proc.stdout)
                self.assertEqual(
                    calls,
                    [
                        ["--yes", "firebase-tools", "login"],
                        [
                            "--yes",
                            "firebase-tools",
                            "deploy",
                            "--only",
                            "firestore:rules,firestore:indexes,hosting",
                            *expected_extra,
                        ],
                    ],
                )

    def test_deploy_firebase_command_generates_config_from_portal_config(self) -> None:
        bash_bin = self._bash()
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fb_dir = root / "firebase"
            pub_dir = fb_dir / "public"
            bin_dir = root / "bin"
            pub_dir.mkdir(parents=True)
            bin_dir.mkdir(parents=True)

            script_dst = fb_dir / "deploy_firebase.command"
            shutil.copy2(REPO_ROOT / "firebase" / "deploy_firebase.command", script_dst)
            script_dst.chmod(0o755)
            shutil.copy2(
                REPO_ROOT / "firebase" / "sync_hosting_config.py",
                fb_dir / "sync_hosting_config.py",
            )
            (root / ".portal_config.json").write_text(
                json.dumps(
                    {
                        "firebaseConfig": {
                            "apiKey": "stub-api-key",
                            "authDomain": "wyhk-test.firebaseapp.com",
                            "projectId": "wyhk-test",
                        },
                        "schoolDomain": "WAHYAN.EDU.HK",
                    }
                ),
                encoding="utf-8",
            )
            stub_npx = bin_dir / "npx"
            stub_npx.write_text("#!/bin/sh\nexit 0\n", encoding="utf-8", newline="\n")
            stub_npx.chmod(0o755)

            env = self._launcher_env(bin_dir)
            proc = subprocess.run(
                [str(bash_bin), script_dst.as_posix()],
                cwd=str(fb_dir),
                env=env,
                stdin=subprocess.DEVNULL,
                capture_output=True,
                text=True,
                timeout=15,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            cfg_js = (pub_dir / "firebase-config.js").read_text(encoding="utf-8")
            self.assertIn('"projectId": "wyhk-test"', cfg_js)
            self.assertIn('window.__PORTAL_SCHOOL_DOMAIN__ = "wahyan.edu.hk";', cfg_js)
            rc = json.loads((fb_dir / ".firebaserc").read_text(encoding="utf-8"))
            self.assertEqual(rc, {"projects": {"default": "wyhk-test"}})


class TestWindowsBatLaunchersAndGitattributes(unittest.TestCase):
    """Verify Windows .bat launchers, CRLF enforcement, npx call guards, and sync script."""

    BAT_FILES = (
        "Start Subject Allocator.bat",
        "Deploy Firebase Portal.bat",
        "firebase/deploy_firebase.bat",
    )
    COMMAND_FILES = (
        "Start Subject Allocator.command",
        "Deploy Firebase Portal.command",
        "firebase/deploy_firebase.command",
    )

    def test_gitattributes_enforces_launcher_line_endings(self) -> None:
        gitattributes_path = REPO_ROOT / ".gitattributes"
        self.assertTrue(gitattributes_path.is_file(), ".gitattributes must exist")
        lines = [
            " ".join(line.strip().split())
            for line in gitattributes_path.read_text(encoding="utf-8").splitlines()
            if line.strip() and not line.strip().startswith("#")
        ]
        self.assertIn("*.bat text eol=crlf", lines)
        self.assertIn("*.command text eol=lf", lines)
        self.assertIn("*.sh text eol=lf", lines)

    def test_bat_launchers_exist_and_use_strict_crlf_line_endings(self) -> None:
        for rel_path in self.BAT_FILES:
            with self.subTest(script=rel_path):
                path = REPO_ROOT / rel_path
                self.assertTrue(path.is_file(), f"Missing {rel_path}")
                raw = path.read_bytes()
                self.assertIn(b"\r\n", raw, f"{rel_path} must use CRLF line endings")
                stripped = raw.replace(b"\r\n", b"")
                self.assertNotIn(b"\n", stripped, f"{rel_path} contains bare LF")
                self.assertNotIn(b"\r", stripped, f"{rel_path} contains bare CR")
                # Keep ASCII-only so Windows cmd.exe default code pages never render mojibake
                raw.decode("ascii")

    def test_command_launchers_use_lf_line_endings(self) -> None:
        for rel_path in self.COMMAND_FILES:
            with self.subTest(script=rel_path):
                raw = (REPO_ROOT / rel_path).read_bytes()
                self.assertNotIn(b"\r", raw, f"{rel_path} must use LF line endings")

    def test_bat_launchers_guard_every_npx_invocation_with_call(self) -> None:
        for rel_path in self.BAT_FILES:
            text = (REPO_ROOT / rel_path).read_text(encoding="ascii")
            for lineno, raw_line in enumerate(text.splitlines(), start=1):
                line = raw_line.strip()
                lower = line.lower()
                if (
                    not line
                    or lower.startswith("rem ")
                    or lower == "rem"
                    or lower.startswith("::")
                    or lower.startswith("echo ")
                    or lower.startswith("echo.")
                ):
                    continue
                if re.search(r"\bnpx\b", lower):
                    self.assertRegex(
                        lower,
                        r"(^|[&(]\s*)call\s+npx\b",
                        msg=f"{rel_path}:{lineno} invokes npx without 'call': {line}",
                    )

    def test_start_subject_allocator_bat_probes_python_310_without_where_trap(self) -> None:
        text = (REPO_ROOT / "Start Subject Allocator.bat").read_text(encoding="ascii")
        self.assertIn("@echo off", text)
        self.assertIn("setlocal", text)
        self.assertIn('cd /d "%~dp0"', text)
        self.assertNotRegex(text.lower(), r"\bwhere\s+python")

        idx_py = text.index('py -3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"')
        idx_python = text.index('python -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"')
        idx_python3 = text.index('python3 -c "import sys; raise SystemExit(0 if sys.version_info >= (3, 10) else 1)"')
        self.assertLess(idx_py, idx_python)
        self.assertLess(idx_python, idx_python3)

        self.assertIn("https://www.python.org/downloads/", text)
        self.assertIn("Add python.exe to PATH", text)
        self.assertIn('%PY_CMD% "%~dp0app.py" --port 8765', text)
        self.assertIn("if errorlevel 1", text)
        self.assertIn("pause", text)

    def test_deploy_firebase_bat_wrapper_and_script_structure(self) -> None:
        wrapper = (REPO_ROOT / "Deploy Firebase Portal.bat").read_text(encoding="ascii")
        self.assertIn('call "%~dp0firebase\\deploy_firebase.bat"', wrapper)
        self.assertIn("exit /b %ERRORLEVEL%", wrapper)

        deploy = (REPO_ROOT / "firebase" / "deploy_firebase.bat").read_text(encoding="ascii")
        self.assertIn("call npx --version >nul 2>nul", deploy)
        self.assertIn("https://nodejs.org/", deploy)
        self.assertIn("public\\firebase-config.js", deploy)
        self.assertIn("..\\.portal_config.json", deploy)
        self.assertIn("sync_hosting_config.py", deploy)
        self.assertIn('"%FIREBASE_DIR%."', deploy)
        self.assertIn("sys.version_info >= (3, 10)", deploy)
        self.assertIn('set /p PROJECT_ID="Enter your Firebase Project ID (e.g. wyhk-electives-2026): "', deploy)
        self.assertIn("call npx --yes firebase-tools login", deploy)
        self.assertIn(
            "call npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting",
            deploy,
        )
        self.assertIn("Deployment complete!", deploy)
        self.assertIn("pause", deploy)

    def test_sync_hosting_config_script_writes_and_validates(self) -> None:
        sync_script = REPO_ROOT / "firebase" / "sync_hosting_config.py"
        self.assertTrue(sync_script.is_file())
        with tempfile.TemporaryDirectory() as tmpdir:
            root = Path(tmpdir)
            fb_dir = root / "firebase"
            cfg_path = root / ".portal_config.json"
            cfg_path.write_text(
                json.dumps(
                    {
                        "firebaseConfig": {
                            "apiKey": "fake-key",
                            "projectId": "wyhk-demo-2026",
                        },
                        "schoolDomain": "wahyan.edu.hk",
                    }
                ),
                encoding="utf-8",
            )
            proc = subprocess.run(
                [sys.executable, str(sync_script), str(cfg_path), str(fb_dir)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertEqual(proc.returncode, 0, msg=proc.stderr or proc.stdout)
            self.assertIn("Configured projectId: wyhk-demo-2026", proc.stdout)
            self.assertEqual(
                json.loads((fb_dir / ".firebaserc").read_text(encoding="utf-8")),
                {"projects": {"default": "wyhk-demo-2026"}},
            )
            cfg_js = (fb_dir / "public" / "firebase-config.js").read_text(encoding="utf-8")
            self.assertIn('"projectId": "wyhk-demo-2026"', cfg_js)
            self.assertIn('window.__PORTAL_SCHOOL_DOMAIN__ = "wahyan.edu.hk";', cfg_js)

            # Missing projectId exits non-zero cleanly
            cfg_path.write_text(json.dumps({"firebaseConfig": {}}), encoding="utf-8")
            bad = subprocess.run(
                [sys.executable, str(sync_script), str(cfg_path), str(fb_dir)],
                capture_output=True,
                text=True,
                timeout=10,
                check=False,
            )
            self.assertNotEqual(bad.returncode, 0)
            self.assertIn("No projectId found", bad.stderr)


if __name__ == "__main__":
    unittest.main()
