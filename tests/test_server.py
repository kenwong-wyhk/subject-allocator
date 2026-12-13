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
        self.assertIn(b'data-target-val="all"', body)
        self.assertIn(b'data-target-val="tail_penalty"', body)
        self.assertIn(b'data-target-val="custom_weights"', body)
        self.assertIn(b"customWeightsBand", body)
        self.assertIn(b"customWeightsShiftExt3", body)
        self.assertIn(b"btnResetCustomWeights", body)
        self.assertIn(b"Compare all", body)
        self.assertIn(b"Tail penalty", body)
        self.assertIn(b"Top choices", body)
        self.assertIn(b"btnStage1", body)
        self.assertIn(b"btnStage2", body)
        self.assertIn(b"btnProceedStage2", body)
        self.assertIn(b"btnS2LoadSample", body)
        self.assertIn(b"s2KpiRow", body)
        self.assertIn(b"master_marksheet", body)
        self.assertIn(b'role="tablist" aria-label="Collect choices"', body)
        self.assertIn(b'aria-controls="s1RepeatersPanel"', body)
        self.assertIn(b"btnAddF4Repeater", body)
        self.assertIn(
            b'id="portalSubjectsInput" class="input" type="text" '
            b'value="Phy, Chem, Bio, Econ, BAFS, Geog, Hist, C.Hist, ICT" '
            b'placeholder="Phy, Chem, Bio, Econ, BAFS, Geog, Hist, C.Hist, ICT"',
            body,
        )
        self.assertIn(b'id="portalExt4Input" class="input" type="text" value="VA, Music, ERS, PE"', body)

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
        sugg = data["cohort"]["suggested_config"]
        va_cfg = next(c for c in sugg if c["subject"] == "VA")
        self.assertEqual((va_cfg["min_classes"], va_cfg["max_classes"]), (0, 0))
        total_seats = sum(c["min_classes"] * c["max_class_size"] for c in sugg)
        self.assertGreaterEqual(total_seats, data["cohort"]["required_in_school_seats"])

    def test_sample_default_va_zero_stage1_to_stage2_appeals_e2e(self) -> None:
        from allocator.sample_data import generate_sample_appeals_for_baseline

        # 1. Load sample cohort -> VA defaults to 0..0 while remaining editable
        status, raw, _ = self._get("/api/sample")
        self.assertEqual(status, 200)
        sample = json.loads(raw)
        cohort = sample["cohort"]
        order = sample["order"]
        sugg = cohort["suggested_config"]
        self.assertIn("VA", cohort["subjects"])
        self.assertEqual(
            next((c["min_classes"], c["max_classes"]) for c in sugg if c["subject"] == "VA"),
            (0, 0),
        )

        # 2. Solve Stage 1 out of the box (VA = 0)
        status, s1_raw, _ = self._post_json(
            "/api/solve",
            {
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "config": {
                    "block_names": ["X1", "X2", "X3"],
                    "allocation_mode": "cohort_satisfaction",
                    "scoring_target": "linear",
                    "subjects_config": sugg,
                },
                "order": order,
            },
        )
        self.assertEqual(status, 200)
        sc = json.loads(s1_raw)["scenarios"][0]
        self.assertEqual(sc["excluded_subjects"], ["VA"])
        self.assertEqual(sc["m_offered"], 9)
        self.assertNotIn("VA", sc["offered_subjects"])

        # 3. Proceed to Stage 2 appeals on the solved VA = 0 baseline -> generate & solve appeals
        status, bl_raw, _ = self._post_json(
            "/api/stage2/baseline-from-scenario",
            {"scenario": sc, "order": order, "cohort": cohort},
        )
        self.assertEqual(status, 200)
        baseline = json.loads(bl_raw)["baseline"]
        self.assertNotIn("VA", baseline["subjects"])
        self.assertEqual(baseline["excluded_subjects"], ["VA"])
        appeals = generate_sample_appeals_for_baseline(baseline)
        self.assertGreaterEqual(len(appeals), 6)
        status, s2_raw, _ = self._post_json(
            "/api/stage2/solve",
            {
                "baseline": baseline,
                "appeals": appeals,
                "block_swap_mode": "allow_block_swaps",
                "appeal_priority_mode": "max_appeals",
            },
        )
        self.assertEqual(status, 200)
        s2_res = json.loads(s2_raw)
        self.assertEqual(s2_res["summary"]["non_appealing_kept_pct"], 100.0)
        self.assertGreater(s2_res["summary"]["granted_appeals"], 0)

        # 4. Also verify GET /api/stage2/sample ("Sample appeals") solves cleanly with VA = 0
        status, samp_s2_raw, _ = self._get("/api/stage2/sample")
        self.assertEqual(status, 200)
        samp_s2 = json.loads(samp_s2_raw)
        self.assertNotIn("VA", samp_s2["baseline"]["subjects"])
        status, samp_s2_solve_raw, _ = self._post_json(
            "/api/stage2/solve",
            {
                "baseline": samp_s2["baseline"],
                "appeals": samp_s2["appeals"],
            },
        )
        self.assertEqual(status, 200)
        self.assertEqual(json.loads(samp_s2_solve_raw)["summary"]["non_appealing_kept_pct"], 100.0)

        # 5. Explicitly raising VA to 1 still solves cleanly with all 10 offered subjects
        va1_cfg = [
            {**c, "min_classes": 1, "max_classes": 1} if c["subject"] == "VA" else c
            for c in sugg
        ]
        status, va1_raw, _ = self._post_json(
            "/api/solve",
            {
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "config": {
                    "block_names": ["X1", "X2", "X3"],
                    "allocation_mode": "cohort_satisfaction",
                    "scoring_target": "linear",
                    "subjects_config": va1_cfg,
                },
                "order": order,
            },
        )
        self.assertEqual(status, 200)
        sc_va1 = json.loads(va1_raw)["scenarios"][0]
        self.assertEqual(sc_va1["excluded_subjects"], [])
        self.assertEqual(sc_va1["m_offered"], 10)
        self.assertIn("VA", sc_va1["offered_subjects"])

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

    def test_marksheet_custom_formulas_http_roundtrip_and_stage2_handoff(self) -> None:
        from allocator.exporter import verify_xlsx_bytes
        from allocator.parsers import read_xlsx_sheets
        from tests.test_repeaters_marksheet import (
            _build_synthetic_google_form_csv,
            _build_synthetic_master_marksheet_xlsx,
        )

        # 1. Load choices (7 students; 90007 missing from marksheet)
        status, body, _ = self._post_json(
            "/api/parse",
            {
                "filename": "google_form.csv",
                "content_base64": base64.b64encode(_build_synthetic_google_form_csv()).decode("ascii"),
            },
        )
        self.assertEqual(status, 200)
        cohort = json.loads(body)
        mm_b64 = base64.b64encode(_build_synthetic_master_marksheet_xlsx()).decode("ascii")

        # 2. Invalid formula & injection attempts return HTTP 400 naming subject
        for bad_expr in ("UNKNOWN_COL + ENG", "ENG / 0", "__import__('os')", "(1).__class__"):
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                self._post_json(
                    "/api/parse-order",
                    {
                        "filename": "mm.xlsx",
                        "content_base64": mm_b64,
                        "students": cohort["students"],
                        "subjects": cohort["subjects"],
                        "formula_overrides": {"Econ": bad_expr},
                    },
                )
            try:
                self.assertEqual(http_err.exception.code, 400)
                err_payload = json.loads(http_err.exception.read().decode("utf-8"))
                self.assertIn("Econ", err_payload["error"])
            finally:
                http_err.exception.close()

        # 3. Default /api/parse-order (Econ tie: 90004 & 90005 both 300; AVG breaks tie -> 90005 #3, 90004 #4)
        status, body, _ = self._post_json(
            "/api/parse-order",
            {
                "filename": "mm.xlsx",
                "content_base64": mm_b64,
                "students": cohort["students"],
                "subjects": cohort["subjects"],
            },
        )
        self.assertEqual(status, 200)
        def_order = json.loads(body)
        self.assertFalse(def_order["is_customized"])
        self.assertEqual(def_order["tie_breaker"], "AVG")
        self.assertIn("CHIN", [c["token"] for c in def_order["available_columns"]])
        self.assertLess(def_order["order_ranks"]["90005"]["Econ"], def_order["order_ranks"]["90004"]["Econ"])

        # 4. Solve Stage 1 with fixed block layout (Phy/Econ/Geog in X1, Chem/BAFS/Hist in X2, Bio/ICT/C.Hist in X3)
        # and Econ cap=1 so ONLY 90004 and 90005 (both rank Econ 1st, tied at 300) compete for the Econ seat!
        # With default AVG tie-break, 90005 (Avg=80) wins over 90004 (Avg=75).
        block_slot = {
            "Phy": [0], "Econ": [0], "Geog": [0],
            "Chem": [1], "BAFS": [1], "Hist": [1],
            "Bio": [2], "ICT": [2], "C.Hist": [2],
        }
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "strict_merit",
            "scoring_target": "linear",
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 1,
                    "max_classes": 1,
                    "max_class_size": 1 if s == "Econ" else 6,
                    "block_rule": "any",
                    "allowed_blocks": block_slot[s],
                }
                for s in cohort["subjects"]
            ],
            "excluded_ids": def_order["missing_from_order_ids"],
        }
        status, body, _ = self._post_json(
            "/api/solve",
            {"students": cohort["students"], "subjects": cohort["subjects"], "config": cfg, "order": def_order},
        )
        self.assertEqual(status, 200)
        def_solved = json.loads(body)
        def_econ_winners = sorted(
            st["id_str"]
            for st in def_solved["scenarios"][0]["students"]
            if any(a["subject"] == "Econ" for a in st["assignments"])
        )
        self.assertEqual(def_econ_winners, ["90005"])

        # 5. Now re-solve with formula_overrides directly on /api/solve (re-parsing via cached order_source_id):
        # Econ = PHY -> 90004 (Phy=72) beats 90005 (Phy=68), flipping the Econ seat & cut-off!
        status, body, _ = self._post_json(
            "/api/solve",
            {
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "config": cfg,
                "order": def_order,
                "formula_overrides": {"Econ": "PHY", "ICT": "2 * CL + ENG + MATH"},
                "tie_breaker": "none",
            },
        )
        self.assertEqual(status, 200)
        cust_solved = json.loads(body)
        cust_sc = cust_solved["scenarios"][0]
        self.assertTrue(cust_sc["formula_customized"])
        self.assertEqual(cust_sc["tie_breaker"], "none")
        self.assertEqual(cust_sc["active_formulas"]["Econ"], "PHY")
        cust_econ_winners = sorted(
            st["id_str"]
            for st in cust_sc["students"]
            if any(a["subject"] == "Econ" for a in st["assignments"])
        )
        self.assertEqual(cust_econ_winners, ["90004"])
        econ_cut = next(c for c in cust_sc["subject_cutoffs"] if c["subject"] == "Econ")
        self.assertEqual(econ_cut["cutoff_raw"], 72)

        # Invalid formula_overrides on /api/solve returns 400
        with self.assertRaises(urllib.error.HTTPError) as solve_err:
            self._post_json(
                "/api/solve",
                {
                    "students": cohort["students"],
                    "subjects": cohort["subjects"],
                    "config": cfg,
                    "order": def_order,
                    "formula_overrides": {"Econ": "BAD_TOKEN + 1"},
                },
            )
        try:
            self.assertEqual(solve_err.exception.code, 400)
        finally:
            solve_err.exception.close()

        # 6. Export Stage 1 .xlsx via GET run_id and verify custom formulas recorded in Summary sheet
        status, xlsx_bytes, _ = self._get(f"/api/export/xlsx?run_id={cust_solved['run_id']}&scenario={cust_sc['slug']}")
        self.assertEqual(status, 200)
        self.assertTrue(verify_xlsx_bytes(xlsx_bytes))
        sheets = dict(read_xlsx_sheets(xlsx_bytes))
        flat_sum = "\n".join(str(c) for row in sheets["Summary"] for c in row if c is not None)
        self.assertIn("Marksheet Formula Rules (Custom)", flat_sum)
        self.assertIn("2 * CL + ENG + MATH", flat_sum)
        self.assertIn("None (row order)", flat_sum)

        # POST /api/export/xlsx with new formula_overrides also works & updates Summary
        status, xlsx_override, _ = self._post_json(
            "/api/export/xlsx",
            {
                "run_id": cust_solved["run_id"],
                "scenario": cust_sc["slug"],
                "formula_overrides": {"ICT": "AVG(CL, ENG) + MATH"},
            },
        )
        self.assertEqual(status, 200)
        sheets_ov = dict(read_xlsx_sheets(xlsx_override))
        flat_ov = "\n".join(str(c) for row in sheets_ov["Summary"] for c in row if c is not None)
        self.assertIn("AVG(CL, ENG) + MATH", flat_ov)

        # 7. Stage 1 -> Stage 2 live handoff retains custom priority ranks & formulas automatically
        status, body, _ = self._post_json(
            "/api/stage2/baseline-from-scenario",
            {"scenario": cust_sc, "order": cust_solved["effective_order"], "cohort": cohort},
        )
        self.assertEqual(status, 200)
        baseline = json.loads(body)["baseline"]
        self.assertTrue(baseline["merit_active"])
        self.assertTrue(baseline["order"]["is_customized"])
        self.assertEqual(baseline["order"]["active_formulas"]["Econ"], "PHY")
        self.assertLess(baseline["order"]["order_ranks"]["90004"]["Econ"], baseline["order"]["order_ranks"]["90005"]["Econ"])

        # 8. Stage 2 standalone /api/stage2/attach-order with custom formula & /api/stage2/solve
        status, body, _ = self._post_json(
            "/api/stage2/attach-order",
            {
                "baseline": baseline,
                "filename": "mm.xlsx",
                "content_base64": mm_b64,
                "formula_overrides": {"Econ": "CHIN"},
                "tie_breaker": "AVG",
            },
        )
        self.assertEqual(status, 200)
        s2_att = json.loads(body)
        self.assertTrue(s2_att["order"]["is_customized"])
        self.assertEqual(s2_att["order"]["active_formulas"]["Econ"], "CHIN")
        # With Econ = CHIN, 90005 (Chin=145) is rank #1!
        self.assertEqual(s2_att["order"]["order_ranks"]["90005"]["Econ"], 1)

        # Stage 2 /api/stage2/solve with formula_overrides updates Stage 2 merit & exports formulas
        status, body, _ = self._post_json(
            "/api/stage2/solve",
            {
                "baseline": s2_att["baseline"],
                "appeals": [],
                "appeal_priority_mode": "merit_priority",
                "formula_overrides": {"ICT": "3 * CL + ENG"},
                "tie_breaker": "CHIN",
            },
        )
        self.assertEqual(status, 200)
        s2_res = json.loads(body)
        self.assertTrue(s2_res["formula_customized"])
        self.assertEqual(s2_res["tie_breaker"], "CHIN")
        self.assertEqual(s2_res["active_formulas"]["ICT"], "3 * CL + ENG")

        status, s2_xlsx, _ = self._get(f"/api/stage2/export/xlsx?run_id={s2_res['run_id']}")
        self.assertEqual(status, 200)
        self.assertTrue(verify_xlsx_bytes(s2_xlsx))
        s2_sheets = dict(read_xlsx_sheets(s2_xlsx))
        flat_s2 = "\n".join(str(c) for row in s2_sheets["Appeal_Summary"] for c in row if c is not None)
        self.assertIn("Marksheet Formula Rules (Custom)", flat_s2)
        self.assertIn("3 * CL + ENG", flat_s2)

    def test_solve_scoring_target_all_and_export(self) -> None:
        choices_bytes, _ = generate_sample_csvs(seed=77, students_per_class=6)
        status, p_body, _ = self._post_json(
            "/api/parse",
            {"filename": "all_targets.csv", "content_base64": base64.b64encode(choices_bytes).decode("ascii")},
        )
        self.assertEqual(status, 200)
        cohort = json.loads(p_body)
        # Verify per-student primary demand sums to required_in_school_seats
        self.assertEqual(
            sum(cohort["demand"][s]["top_3"] for s in cohort["subjects"]),
            cohort["required_in_school_seats"],
        )

        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "all",
            "subjects_config": [
                {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 14, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
                for s in cohort["subjects"]
            ],
        }
        status, s_body, _ = self._post_json(
            "/api/solve",
            {"students": cohort["students"], "subjects": cohort["subjects"], "config": cfg},
        )
        self.assertEqual(status, 200)
        solved = json.loads(s_body)
        self.assertEqual(
            [sc["scoring_target"] for sc in solved["scenarios"]],
            ["tail_penalty", "flat_top3_linear", "linear"],
        )
        tail_sc = solved["scenarios"][0]
        self.assertIn("tail_penalty_units", tail_sc)
        self.assertIn("multi_miss_students", tail_sc)
        self.assertIn("miss_1_seats", tail_sc)
        self.assertIn("worst_miss", tail_sc)
        self.assertIn("worst_rank", tail_sc)
        self.assertIn("miss_count", tail_sc["students"][0])
        self.assertIn("max_miss_depth", tail_sc["students"][0])

        status, xlsx_bytes, _ = self._get(
            f"/api/export/xlsx?run_id={solved['run_id']}&scenario={tail_sc['slug']}"
        )
        self.assertEqual(status, 200)
        self.assertGreaterEqual(len(verify_xlsx_bytes(xlsx_bytes)), 5)

        status, comp_csv, _ = self._get(
            f"/api/export/csv?run_id={solved['run_id']}&scenario={tail_sc['slug']}&kind=comparison"
        )
        self.assertEqual(status, 200)
        self.assertIn(b"tail_penalty", comp_csv)
        self.assertIn(b"Tail_Penalty_Units", comp_csv)

    def test_custom_weights_http_solve_validation_export_and_cli(self) -> None:
        import io
        import tempfile
        import zipfile
        from pathlib import Path

        from allocator.parsers import read_xlsx_sheets
        from cli import main as cli_main

        choices_bytes, _ = generate_sample_csvs(seed=88, students_per_class=6)
        status, p_body, _ = self._post_json(
            "/api/parse",
            {"filename": "cw_api.csv", "content_base64": base64.b64encode(choices_bytes).decode("ascii")},
        )
        self.assertEqual(status, 200)
        cohort = json.loads(p_body)
        subjs_cfg = [
            {"subject": s, "min_classes": 1, "max_classes": 1, "max_class_size": 14, "block_rule": "spread", "allowed_blocks": [0, 1, 2]}
            for s in cohort["subjects"]
        ]
        base_cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "custom_weights",
            "subjects_config": subjs_cfg,
        }

        # 1. Invalid rank_weights payloads return clean HTTP 400
        bad_raw_bodies = [
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": base_cfg}).encode("utf-8"),
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": {**base_cfg, "rank_weights": []}}).encode("utf-8"),
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": {**base_cfg, "rank_weights": ["abc", 5, 1]}}).encode("utf-8"),
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": {**base_cfg, "rank_weights": [True, 5, 1]}}).encode("utf-8"),
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": {**base_cfg, "rank_weights": [10001, 5, 1]}}).encode("utf-8"),
            json.dumps({"students": cohort["students"], "subjects": cohort["subjects"], "config": {**base_cfg, "rank_weights": [-10001, 5, 1]}}).encode("utf-8"),
            (
                '{"students":' + json.dumps(cohort["students"])
                + ',"subjects":' + json.dumps(cohort["subjects"])
                + ',"config":' + json.dumps(base_cfg)[:-1]
                + ',"rank_weights":[10,NaN,1]}}'
            ).encode("utf-8"),
            (
                '{"students":' + json.dumps(cohort["students"])
                + ',"subjects":' + json.dumps(cohort["subjects"])
                + ',"config":' + json.dumps(base_cfg)[:-1]
                + ',"rank_weights":[10,Infinity,1]}}'
            ).encode("utf-8"),
        ]
        for raw_body in bad_raw_bodies:
            req = urllib.request.Request(
                f"{self.base}/api/solve",
                data=raw_body,
                headers={"Content-Type": "application/json"},
                method="POST",
            )
            with self.assertRaises(urllib.error.HTTPError) as http_err:
                urllib.request.urlopen(req)
            try:
                self.assertEqual(http_err.exception.code, 400)
                err_data = json.loads(http_err.exception.read().decode("utf-8"))
                self.assertIn("error", err_data)
            finally:
                http_err.exception.close()

        # 2. Valid Compare all with rank_weights returns 4 scenarios starting with custom_weights
        weights = [10, 9, 8, 5, 1, -5, -15, -35, -75, -155]
        status, s_body, _ = self._post_json(
            "/api/solve",
            {
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "config": {
                    **base_cfg,
                    "scoring_target": "all",
                    "rank_weights": weights,
                    "custom_weights_shift_ext3": True,
                },
            },
        )
        self.assertEqual(status, 200)
        solved = json.loads(s_body)
        self.assertEqual(
            [sc["scoring_target"] for sc in solved["scenarios"]],
            ["custom_weights", "tail_penalty", "flat_top3_linear", "linear"],
        )
        cw_sc = solved["scenarios"][0]
        self.assertEqual(cw_sc["scoring_points"], cw_sc["custom_points"])
        self.assertEqual(cw_sc["rank_weights"], weights)
        self.assertTrue(cw_sc["custom_weights_shift_ext3"])

        # 3. Export .xlsx, .zip, and POST /api/export/xlsx with updated rank_weights + shift=False
        status, xlsx_bytes, _ = self._get(f"/api/export/xlsx?run_id={solved['run_id']}&scenario={cw_sc['slug']}")
        self.assertEqual(status, 200)
        self.assertTrue(verify_xlsx_bytes(xlsx_bytes))
        sum_text = "\n".join(str(c) for row in dict(read_xlsx_sheets(xlsx_bytes))["Summary"] for c in row if c is not None)
        self.assertIn("Custom Point Weights", sum_text)
        self.assertIn("Ext-3rd backup shift: On", sum_text)

        alt_weights = [12, 10, 8, 4, 0, -4, -8, -12, -16, -20]
        status, xlsx_alt, _ = self._post_json(
            "/api/export/xlsx",
            {
                "run_id": solved["run_id"],
                "scenario": cw_sc["slug"],
                "rank_weights": alt_weights,
                "custom_weights_shift_ext3": False,
            },
        )
        self.assertEqual(status, 200)
        alt_text = "\n".join(str(c) for row in dict(read_xlsx_sheets(xlsx_alt))["Summary"] for c in row if c is not None)
        self.assertIn("1st=12, 2nd=10, 3rd=8, 4th=4", alt_text)
        self.assertIn("Ext-3rd backup shift: Off", alt_text)

        status, zip_bytes, _ = self._get(f"/api/export/zip?run_id={solved['run_id']}&scenario={cw_sc['slug']}")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(zip_bytes), "r") as zf:
            comp_txt = zf.read("comparison_summary.csv").decode("utf-8-sig")
        self.assertIn("Rank_Weights", comp_txt)
        self.assertIn("custom_weights", comp_txt)

        # Invalid rank_weights on /api/export/xlsx returns HTTP 400
        with self.assertRaises(urllib.error.HTTPError) as exp_err:
            self._post_json(
                "/api/export/xlsx",
                {"run_id": solved["run_id"], "rank_weights": ["nope"]},
            )
        try:
            self.assertEqual(exp_err.exception.code, 400)
        finally:
            exp_err.exception.close()

        # 4. CLI --scoring-target custom_weights --rank-weights
        with tempfile.TemporaryDirectory() as tmp:
            in_csv = Path(tmp) / "choices.csv"
            out_dir = Path(tmp) / "out"
            in_csv.write_bytes(choices_bytes)
            rc = cli_main(
                [
                    str(in_csv),
                    "--scoring-target",
                    "custom_weights",
                    "--rank-weights",
                    "10,9,8,5,1,-5,-15,-35,-75,-155",
                    "--cap",
                    "14",
                    "--out-dir",
                    str(out_dir),
                ]
            )
            self.assertEqual(rc, 0)
            summary = json.loads((out_dir / "summary.json").read_text(encoding="utf-8"))
            self.assertGreaterEqual(len(summary["scenarios"]), 1)
            self.assertTrue(all(s["scoring_target"] == "custom_weights" for s in summary["scenarios"]))
            for sc_cli in summary["scenarios"]:
                self.assertEqual(len(sc_cli["rank_weights"]), sc_cli["m_offered"])
                self.assertEqual(sc_cli["scoring_points"], sc_cli["custom_points"])
            bad_rc = cli_main([str(in_csv), "--scoring-target", "custom_weights", "--rank-weights", "10,bad,1"])
            self.assertEqual(bad_rc, 1)

    def test_five_stage_shell_and_clean_rosters_export_endpoint(self) -> None:
        import io
        import zipfile
        from allocator.parsers import read_xlsx_sheets

        # 1. Verify 5-stage navigation shell and Portal settings <dialog> markers
        status, html, _ = self._get("/")
        self.assertEqual(status, 200)
        for token in (
            b"1. Collect choices",
            b"2. Plan &amp; allocate",
            b"3. Review appeals",
            b"4. Finalise results",
            b"5. Publish &amp; export",
            b"btnStage3",
            b"btnStage4",
            b"btnStage5",
            b'<dialog id="portalWorkspace"',
            b"Portal settings",
            b"btnS5DownloadRosterXlsx",
            b"btnS5DownloadRosterZip",
            b"btnS5DownloadFullAudit",
            b"r1OfferingsBar",
            b"s4OverridesBody",
        ):
            self.assertIn(token, html)

        # 2. Solve Stage 1 Round 1 and Stage 2 Final via HTTP
        choices_bytes, order_bytes = generate_sample_csvs(seed=77, students_per_class=6)
        _, parsed_raw, _ = self._post_json(
            "/api/parse",
            {"filename": "choices.csv", "content_base64": base64.b64encode(choices_bytes).decode("ascii")},
        )
        cohort = json.loads(parsed_raw)
        _, ord_raw, _ = self._post_json(
            "/api/parse-order",
            {
                "filename": "order.csv",
                "content_base64": base64.b64encode(order_bytes).decode("ascii"),
                "students": cohort["students"],
                "subjects": cohort["subjects"],
                "format_hint": "matrix",
                "value_type": "mark",
            },
        )
        order = json.loads(ord_raw)
        cfg = {
            "block_names": ["X1", "X2", "X3"],
            "allocation_mode": "cohort_satisfaction",
            "scoring_target": "linear",
            "m1_cap": 36,
            "m2_cap": 36,
            "subjects_config": [
                {
                    "subject": s,
                    "min_classes": 0 if s == "VA" else 1,
                    "max_classes": 0 if s == "VA" else 1,
                    "max_class_size": 16,
                    "block_rule": "spread",
                    "allowed_blocks": [0, 1, 2],
                }
                for s in cohort["subjects"]
            ],
        }
        status, solved_raw, _ = self._post_json(
            "/api/solve",
            {"students": cohort["students"], "subjects": cohort["subjects"], "config": cfg, "order": order},
        )
        self.assertEqual(status, 200)
        solved = json.loads(solved_raw)
        sc = solved["scenarios"][0]

        # POST /api/rosters/export (.xlsx) with Round 1 fallback (no appeals)
        status, r1_xlsx, ctype = self._post_json(
            "/api/rosters/export",
            {"format": "xlsx", "scenario": sc, "cohort": cohort, "school_year": "2026-2027"},
        )
        self.assertEqual(status, 200)
        self.assertIn("spreadsheetml", ctype)
        r1_sheets = dict(read_xlsx_sheets(r1_xlsx))
        self.assertIn("Overview", r1_sheets)
        self.assertIn("Master_Student_List", r1_sheets)
        self.assertEqual(
            r1_sheets["Master_Student_List"][0],
            ["Class", "#", "ID", "Name", "姓名", "Email", "X1", "X2", "X3", "Mathematics_Module", "External"],
        )
        self.assertEqual(len(r1_sheets["Master_Student_List"]), len(cohort["students"]) + 1)

        # POST /api/rosters/export (.zip) with Round 1 run_id
        status, r1_zip, ztype = self._post_json(
            "/api/rosters/export",
            {"format": "zip", "run_id": solved["run_id"], "scenario_slug": sc["slug"], "school_year": "2026-2027"},
        )
        self.assertEqual(status, 200)
        self.assertIn("zip", ztype)
        with zipfile.ZipFile(io.BytesIO(r1_zip), "r") as zf:
            znames = zf.namelist()
            self.assertIn("overview.csv", znames)
            self.assertIn("master_student_list.csv", znames)
            self.assertTrue(any(n.startswith("teaching_groups/X1_") for n in znames))

        # Solve Stage 2 Final and test Stage 4 Final export via POST + GET
        _, bl_raw, _ = self._post_json(
            "/api/stage2/baseline-from-scenario",
            {"scenario": sc, "order": order, "cohort": cohort},
        )
        bl = json.loads(bl_raw)["baseline"]
        _, s2_raw, _ = self._post_json(
            "/api/stage2/solve",
            {"baseline": bl, "appeals": [], "block_swap_mode": "allow_block_swaps", "appeal_priority_mode": "max_appeals"},
        )
        s2_res = json.loads(s2_raw)
        status, fin_xlsx, _ = self._post_json(
            "/api/rosters/export",
            {"format": "xlsx", "stage2_result": s2_res, "school_year": "2026-2027"},
        )
        self.assertEqual(status, 200)
        fin_sheets = dict(read_xlsx_sheets(fin_xlsx))
        ov_text = "\n".join(str(c) for row in fin_sheets["Overview"] for c in row if c is not None)
        self.assertIn("Final result", ov_text)
        for sname, rows in fin_sheets.items():
            hdr_low = " ".join(str(c).lower() for c in (rows[7] if sname == "Overview" else rows[0]))
            for bad in ("rank", "order", "merit", "score", "cutoff", "choice"):
                self.assertNotIn(bad, hdr_low)

        status, get_zip, _ = self._get(f"/api/rosters/export/zip?stage2_run_id={s2_res['run_id']}&school_year=2026-2027")
        self.assertEqual(status, 200)
        with zipfile.ZipFile(io.BytesIO(get_zip), "r") as zf:
            self.assertIn("master_student_list.csv", zf.namelist())

        # Clear portal first to verify publish-round1 auto-syncs missing /students roster docs
        self._post_json("/api/portal/clear", {"target": "simulator", "confirm": True})
        custom_sid = str(cohort["students"][0]["id_str"])
        status, pub_r1_raw, _ = self._post_json(
            "/api/portal/publish-round1",
            {
                "target": "simulator",
                "baseline": bl,
                "flip_stage": "stage2_open",
                "announcement": "Appeals open",
                "emails": {custom_sid: "first.student@wahyan.edu.hk"},
                "school_domain": "wahyan.edu.hk",
                "school_year": "2026-2027",
            },
        )
        self.assertEqual(status, 200)
        pub_r1 = json.loads(pub_r1_raw)
        self.assertEqual(pub_r1["stage"], "stage2_open")
        self.assertEqual(pub_r1["roster_synced_count"], len(cohort["students"]))

        _, st_raw, _ = self._post_json("/api/portal/status", {"target": "simulator"})
        st_after_r1 = json.loads(st_raw)
        self.assertEqual(st_after_r1["total_roster"], len(cohort["students"]))

        # Publishing again does not overwrite existing roster docs (roster_synced_count == 0)
        _, pub_r1_again_raw, _ = self._post_json(
            "/api/portal/publish-round1",
            {"target": "simulator", "baseline": bl, "flip_stage": "stage2_open"},
        )
        self.assertEqual(json.loads(pub_r1_again_raw)["roster_synced_count"], 0)

        # Student picker now returns students including preserved custom email, zero marks/ranks
        _, picker_raw, _ = self._get("/api/student-portal/roster-picker")
        picker_students = json.loads(picker_raw)["students"]
        self.assertEqual(len(picker_students), len(cohort["students"]))
        by_sid = {s["studentId"]: s for s in picker_students}
        self.assertEqual(by_sid[custom_sid]["email"], "first.student@wahyan.edu.hk")

        # Clear portal again to verify Round 1 (0 appeals) fallback on /api/portal/publish-final auto-syncs roster
        self._post_json("/api/portal/clear", {"target": "simulator", "confirm": True})
        status, pub_fin_raw, _ = self._post_json(
            "/api/portal/publish-final",
            {
                "target": "simulator",
                "scenario": sc,
                "flip_stage": "final_published",
                "announcement": "Confirmed",
                "emails": {custom_sid: "first.student@wahyan.edu.hk"},
            },
        )
        self.assertEqual(status, 200)
        pub_fin = json.loads(pub_fin_raw)
        self.assertEqual(pub_fin["stage"], "final_published")
        self.assertEqual(pub_fin["published_count"], len(cohort["students"]))
        self.assertEqual(pub_fin["roster_synced_count"], len(cohort["students"]))
        _, st_fin_raw, _ = self._post_json("/api/portal/status", {"target": "simulator"})
        self.assertEqual(json.loads(st_fin_raw)["total_roster"], len(cohort["students"]))


if __name__ == "__main__":
    unittest.main()
