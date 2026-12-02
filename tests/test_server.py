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


if __name__ == "__main__":
    unittest.main()
