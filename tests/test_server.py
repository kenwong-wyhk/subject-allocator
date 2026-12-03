"""End-to-end HTTP API tests for app.py."""

from __future__ import annotations

import base64
import json
import threading
import unittest
import urllib.error
import urllib.request

from allocator.exporter import verify_xlsx_bytes
from allocator.sample_data import generate_sample_csvs
from app import create_server


class TestHttpServer(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.server = create_server("127.0.0.1", 0, quiet=True)
        cls.port = cls.server.server_address[1]
        cls.base = f"http://127.0.0.1:{cls.port}"
        cls.thread = threading.Thread(target=cls.server.serve_forever, daemon=True)
        cls.thread.start()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.server.shutdown()
        cls.server.server_close()

    def _get(self, path: str) -> tuple[int, bytes, str]:
        with urllib.request.urlopen(f"{self.base}{path}") as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")

    def _post_json(self, path: str, payload: dict) -> tuple[int, bytes, str]:
        raw = json.dumps(payload).encode("utf-8")
        req = urllib.request.Request(
            f"{self.base}{path}",
            data=raw,
            headers={"Content-Type": "application/json"},
            method="POST",
        )
        with urllib.request.urlopen(req) as resp:
            return resp.status, resp.read(), resp.headers.get("Content-Type", "")

    def test_static_pages_and_health(self) -> None:
        status, body, ctype = self._get("/")
        self.assertEqual(status, 200)
        self.assertIn("text/html", ctype)
        self.assertIn(b"Subject Allocator", body)
        self.assertIn(b"exhaustiveProofCheck", body)
        self.assertIn(b"scoringTargetSelect", body)
        self.assertIn(b"btnStage1", body)
        self.assertIn(b"btnStage2", body)
        self.assertIn(b"btnProceedStage2", body)
        self.assertIn(b"btnS2LoadSample", body)
        self.assertIn(b"s2KpiRow", body)
        self.assertIn(b"master_marksheet", body)
        self.assertIn(b"repeatersDisclosure", body)
        self.assertIn(b"btnAddF4Repeater", body)

        status, css, ctype = self._get("/css/app.css")
        self.assertEqual(status, 200)
        self.assertIn("text/css", ctype)
        self.assertIn(b"Hallmark", css)

        status, body, _ = self._get("/api/health")
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(body)["status"], "ok")

    def test_parse_solve_and_export_pipeline(self) -> None:
        choices_bytes, order_bytes = generate_sample_csvs(seed=99, students_per_class=8)

        # 1. /api/parse
        status, body, _ = self._post_json(
            "/api/parse",
            {
                "filename": "synthetic.csv",
                "content_base64": base64.b64encode(choices_bytes).decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        cohort = json.loads(body)
        self.assertEqual(cohort["total_students"], 32)

        # 2. /api/parse-order
        status, body, _ = self._post_json(
            "/api/parse-order",
            {
                "filename": "synthetic_marks.csv",
                "content_base64": base64.b64encode(order_bytes).decode("ascii"),
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "format_hint": "matrix",
                "value_type": "mark",
            },
        )
        self.assertEqual(status, 200)
        order = json.loads(body)
        self.assertTrue(order["active"])
        self.assertEqual(order["total_matched_students"], 32)

        # 3. /api/solve (Mode 2 strict merit)
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 16, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        status, body, _ = self._post_json(
            "/api/solve",
            {
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "config": cfg,
                "order": order,
            },
        )
        self.assertEqual(status, 200)
        solved = json.loads(body)
        self.assertIn("run_id", solved)
        self.assertEqual(solved["scenarios"][0]["justified_envy_count"], 0)
        run_id = solved["run_id"]
        slug = solved["scenarios"][0]["slug"]

        # 4. /api/export/xlsx (GET via run_id AND POST stateless)
        status, xlsx_bytes, ctype = self._get(f"/api/export/xlsx?run_id={run_id}&scenario={slug}")
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", ctype)
        sheets = verify_xlsx_bytes(xlsx_bytes)
        self.assertGreaterEqual(len(sheets), 5)

        status, xlsx_post, _ = self._post_json(
            "/api/export/xlsx",
            {
                "scenario": solved["scenarios"][0],
                "subjects": cohort["subjects"],
                "scenarios": solved["scenarios"],
            },
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(verify_xlsx_bytes(xlsx_post)), 5)

        # 5. /api/export/csv and /api/export/zip
        status, csv_bytes, _ = self._get(f"/api/export/csv?run_id={run_id}&scenario={slug}&kind=students")
        self.assertEqual(status, 200)
        self.assertTrue(csv_bytes.startswith(b"\xef\xbb\xbf"))

        status, zip_bytes, ctype = self._get(f"/api/export/zip?run_id={run_id}&scenario={slug}")
        self.assertEqual(status, 200)
        self.assertIn("zip", ctype)
        self.assertTrue(zip_bytes[:2] == b"PK")

    def test_sample_endpoint(self) -> None:
        status, body, _ = self._get("/api/sample")
        self.assertEqual(status, 200)
        data = json.loads(body)
        self.assertEqual(data["cohort"]["total_students"], 120)
        self.assertGreater(data["cohort"]["reduced_load_students"], 0)
        self.assertGreater(data["cohort"]["extra_elective_students"], 0)
        self.assertTrue(data["order"]["active"])

    def test_stage2_api_workflow_and_exports(self) -> None:
        # 1. Stage 2 sample endpoint
        status, body, _ = self._get("/api/stage2/sample")
        self.assertEqual(status, 200)
        s2_sample = json.loads(body)
        self.assertEqual(s2_sample["baseline"]["total_students"], 120)
        self.assertGreaterEqual(len(s2_sample["appeals"]), 6)

        # 2. Build a fast 24-student Round 1 solve -> carry live to Stage 2 via /api/stage2/baseline-from-scenario
        choices_bytes, order_bytes = generate_sample_csvs(seed=101, students_per_class=6)
        _, p_body, _ = self._post_json(
            "/api/parse",
            {"filename": "s2_synth.csv", "content_base64": base64.b64encode(choices_bytes).decode("ascii")},
        )
        cohort = json.loads(p_body)
        _, o_body, _ = self._post_json(
            "/api/parse-order",
            {
                "filename": "s2_ord.csv",
                "content_base64": base64.b64encode(order_bytes).decode("ascii"),
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "format_hint": "matrix",
                "value_type": "mark",
            },
        )
        order = json.loads(o_body)
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 12, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        _, s_body, _ = self._post_json(
            "/api/solve",
            {"students": cohort["students"], "subjects": cohort["subjects"], "config": cfg, "order": order},
        )
        solved = json.loads(s_body)
        sc = solved["scenarios"][0]

        status, bl_body, _ = self._post_json(
            "/api/stage2/baseline-from-scenario",
            {"scenario": sc, "order": order, "cohort": cohort},
        )
        self.assertEqual(status, 200)
        baseline = json.loads(bl_body)["baseline"]
        self.assertEqual(baseline["total_students"], 24)
        self.assertTrue(baseline["merit_active"])

        # 3. Also test reloading Stage 1 .xlsx via /api/stage2/parse-round1
        _, r1_xlsx, _ = self._get(f"/api/export/xlsx?run_id={solved['run_id']}&scenario={sc['slug']}")
        status, r1_body, _ = self._post_json(
            "/api/stage2/parse-round1",
            {"filename": "round1_export.xlsx", "content_base64": base64.b64encode(r1_xlsx).decode("ascii")},
        )
        self.assertEqual(status, 200)
        reloaded_bl = json.loads(r1_body)["baseline"]
        self.assertEqual(reloaded_bl["total_students"], 24)

        # 4. /api/stage2/parse-appeals (1 valid row + 1 invalid row)
        st0 = baseline["students"][0]
        held0 = [a["subject"] for a in st0["round1_assignments"] if not a["is_external"]]
        target0 = next(s for s in baseline["subjects"] if s not in held0)
        appeals_text = (
            "ID,Drop,Add,Override,Note\n"
            f"{st0['id_str']},{held0[-1]},{target0},Auto,Valid test\n"
            "999999,Phy,Chem,Auto,Invalid student\n"
        )
        status, ap_body, _ = self._post_json(
            "/api/stage2/parse-appeals",
            {"baseline": baseline, "filename": "pasted.csv", "text": appeals_text},
        )
        self.assertEqual(status, 200)
        parsed_ap = json.loads(ap_body)
        self.assertEqual(parsed_ap["validation"]["valid_count"], 1)
        self.assertEqual(parsed_ap["validation"]["error_count"], 1)

        # 5. /api/stage2/solve
        status, s2_body, _ = self._post_json(
            "/api/stage2/solve",
            {
                "baseline": baseline,
                "appeals": parsed_ap["appeals"],
                "block_swap_mode": "allow_block_swaps",
                "appeal_priority_mode": "merit_priority",
            },
        )
        self.assertEqual(status, 200)
        s2_res = json.loads(s2_body)
        self.assertIn("run_id", s2_res)
        self.assertEqual(s2_res["summary"]["non_appealing_kept_pct"], 100.0)
        self.assertEqual(s2_res["summary"]["appellant_envy_count"], 0)
        run_id = s2_res["run_id"]

        # 6. Stage 2 exports (.xlsx, .zip, .csv)
        status, s2_xlsx, ctype = self._get(f"/api/stage2/export/xlsx?run_id={run_id}")
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", ctype)
        sheet_names = [n for n, _ in verify_xlsx_bytes(s2_xlsx)]
        self.assertIn("Appeal_Summary", sheet_names)
        self.assertIn("Appeal_Audit", sheet_names)
        self.assertIn("Timetable_Changes", sheet_names)
        self.assertIn("All_Students_Final", sheet_names)
        self.assertIn("Block_Rosters_Final", sheet_names)

        status, s2_zip, ctype = self._get(f"/api/stage2/export/zip?run_id={run_id}")
        self.assertEqual(status, 200)
        self.assertIn("zip", ctype)
        self.assertTrue(s2_zip[:2] == b"PK")

        status, s2_csv, _ = self._get(f"/api/stage2/export/csv?run_id={run_id}&kind=audit")
        self.assertEqual(status, 200)
        self.assertTrue(s2_csv.startswith(b"\xef\xbb\xbf"))

        # 7. Conflict HTTP 409 check on impossible Force Approve (cap squeezed so 2 forced compete for 0 open seats)
        # Find a subject held by 0 of first 2 students and force both into it with cap=1
        st1 = baseline["students"][1]
        held1 = [a["subject"] for a in st1["round1_assignments"] if not a["is_external"]]
        common_unheld = next((s for s in baseline["subjects"] if s not in held0 and s not in held1), None)
        if common_unheld:
            # Set cap of all classes of common_unheld to current enrolled (0 vacancies!) and force both students into it
            tight_caps = {
                f"{bc['block']}::{bc['subject']}": max(1, bc["enrolled"])
                for bc in baseline["block_classes"]
                if bc["subject"] == common_unheld
            }
            conflict_payload = json.dumps(
                {
                    "baseline": baseline,
                    "appeals": [
                        {"student_id": st0["id_str"], "drop_subject": held0[-1], "add_subject": common_unheld, "override": "force_approve"},
                        {"student_id": st1["id_str"], "drop_subject": held1[-1], "add_subject": common_unheld, "override": "force_approve"},
                    ],
                    "class_caps_override": tight_caps,
                }
            ).encode("utf-8")
            req = urllib.request.Request(
                f"{self.base}/api/stage2/solve",
                data=conflict_payload,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(req)
            try:
                self.assertEqual(http_err.exception.code, 409)
                err_json = json.loads(http_err.exception.read().decode("utf-8"))
                self.assertIn("conflicts", err_json)
                self.assertTrue(len(err_json["conflicts"]) >= 1)
            finally:
                http_err.exception.close()

    def test_master_marksheet_and_repeaters_http_api(self) -> None:
        from tests.test_repeaters_marksheet import (
            _build_synthetic_google_form_csv,
            _build_synthetic_master_marksheet_xlsx,
        )

        # 1. /api/parse with Google Form CSV
        status, body, _ = self._post_json(
            "/api/parse",
            {
                "filename": "google_form.csv",
                "content_base64": base64.b64encode(_build_synthetic_google_form_csv()).decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        cohort = json.loads(body)
        self.assertEqual(cohort["total_students"], 7)

        # 2. /api/parse-order with Master Marksheet .xlsx (auto-detected)
        status, body, _ = self._post_json(
            "/api/parse-order",
            {
                "filename": "F3_Master_Marksheet.xlsx",
                "content_base64": base64.b64encode(_build_synthetic_master_marksheet_xlsx()).decode("ascii"),
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "format_hint": "auto",
            },
        )
        self.assertEqual(status, 200)
        order = json.loads(body)
        self.assertEqual(order["detected_format"], "master_marksheet")
        self.assertEqual(order["missing_from_order_ids"], ["90007"])
        self.assertGreaterEqual(len(order["formula_rules"]), 9)

        # 3. /api/parse-repeaters
        f4_text = (
            "Class,#,ID,Name,Phy,Chem,Bio,Econ,BAFS,Geog,Hist,C.Hist,ICT\n"
            "4K,1,7801,API F4 Repeater,1st,2nd,3rd,4th,5th,6th,7th,8th,9th\n"
        )
        status, body, _ = self._post_json(
            "/api/parse-repeaters",
            {"filename": "f4.csv", "text": f4_text, "subjects": cohort["subjects"]},
        )
        self.assertEqual(status, 200)
        rep_res = json.loads(body)
        self.assertEqual(rep_res["count"], 1)

        # 4. /api/solve excluding 90007 and adding F4 repeater 7801
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 4, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
            "excluded_ids": order["missing_from_order_ids"],
            "f4_repeaters": rep_res["repeaters"],
        }
        status, body, _ = self._post_json(
            "/api/solve",
            {"students": cohort["students"], "subjects": cohort["subjects"], "config": cfg, "order": order},
        )
        self.assertEqual(status, 200)
        solved = json.loads(body)
        sc = solved["scenarios"][0]
        self.assertEqual(sc["n_students"], 7)  # 6 active F3 + 1 F4
        self.assertEqual(sc["f4_repeaters_count"], 1)
        self.assertEqual([e["id_str"] for e in sc["excluded_students"]], ["90007"])
        self.assertEqual(sc["justified_envy_count"], 0)
        self.assertEqual(solved["effective_order"]["order_ranks"]["7801"]["Phy"], 1)


if __name__ == "__main__":
    unittest.main()
