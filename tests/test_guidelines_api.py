"""Annual guideline HTTP workflows against a disposable local simulator."""

import io
import json
import threading
import unittest
import urllib.error
import urllib.request
import zipfile
from pathlib import Path
from tempfile import TemporaryDirectory

from allocator.firebase_sync import LocalPortalStore
from app import create_server


YEAR = "2026-2027"
NEXT = "2027-2028"
CONFIG = {
    "schoolYear": YEAR, "stage": "closed", "announcement": "Omit this from the handout",
    "mockOpens": "2026-10-05T00:30:00Z", "stage1Deadline": "2026-11-09T15:59:00Z",
    "officialOpens": "2027-05-16T16:00:00Z", "officialDeadline": "2027-05-31T09:00:00Z",
    "appealOpens": "2027-07-06T01:00:00Z", "stage2Deadline": "2027-07-10T06:30:00Z",
    "offeredSubjects": ["Phy", "Chem", "Bio", "Econ", "BAFS", "Geog", "Hist", "C.Hist", "ICT"],
    "external3rdOptions": ["Music", "ERS", "PE"], "external4thOptions": ["Music", "ERS", "PE"],
    "askMathModule": True, "m1Cap": 0, "m2Cap": 36,
}


class TestGuidelinesApi(unittest.TestCase):
    def setUp(self):
        directory = TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.config = Path(directory.name) / ".portal_config.json"
        self.store = LocalPortalStore()
        self.store.patch_doc("config/public", CONFIG)
        self.store.patch_doc("selection/2026-2027/submissions/demo", {"ranks": ["ICT", "Phy"]})
        server = create_server("127.0.0.1", 0, quiet=True, portal_config_path=self.config,
                               portal_backups_dir=Path(directory.name) / "backups", local_portal=self.store)
        self.addCleanup(server.server_close)
        threading.Thread(target=server.serve_forever, args=(0.02,), daemon=True).start()
        self.addCleanup(server.shutdown)
        self.url = f"http://127.0.0.1:{server.server_address[1]}/api/guidelines/"
        self.http = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def post(self, route, status=200, **fields):
        body = {"target": "simulator", "year": YEAR, **fields}
        request = urllib.request.Request(self.url + route, data=json.dumps(body).encode(),
                                         headers={"Content-Type": "application/json"})
        try:
            response = self.http.open(request, timeout=10)
        except urllib.error.HTTPError as exc:
            response = exc
        with response:
            data = response.read()
            self.assertEqual(response.status, status, data[:240])
            self.assertEqual(response.headers.get("Cache-Control"), "no-store")
            if status == 200 and route == "export":
                return response.headers, data
            return json.loads(data)

    def ready(self):
        draft = self.post("open")["initial"]
        dates = {"talk": "2026-10-02", "mock": "2027-01-11", "july": "2027-07-05", "final": "2027-07-15"}
        for event in draft["events"]:
            event.update(date=dates[event["kind"]], time="14:00")
        draft.update(portal=self.post("context")["portal"], reviewed=True)
        return draft

    def test_context_has_hong_kong_dates_and_distinct_prior_blocks_only(self):
        for n in (1, 2):
            self.store.patch_doc(f"selection/2025-2026/finalResults/{n}", {
                "name": "Private student", "finalAssignments": [
                    {"block": "X1", "subject": "Phy"}, {"block": "X2", "subject": "Bio"},
                    {"block": "X3", "subject": "Music", "isExternal": True},
                ],
            })
        self.assertEqual(self.post("context")["blocks"], [])
        context = self.post("context", blocks=True)
        self.assertEqual(context["blocks"], ["X1   Physics", "X2   Biology"])
        self.assertNotIn("Private student", json.dumps(context))
        self.assertNotIn(CONFIG["announcement"], json.dumps(context))
        portal = context["portal"]
        self.assertEqual(portal["dates"], {
            "mockOpens": "2026-10-05T08:30", "stage1Deadline": "2026-11-09T23:59",
            "officialOpens": "2027-05-17T00:00", "officialDeadline": "2027-05-31T17:00",
            "appealOpens": "2027-07-06T09:00", "stage2Deadline": "2027-07-10T14:30",
        })
        self.assertEqual(portal["subjects"], CONFIG["offeredSubjects"])
        self.assertEqual(portal["modules"], ["M2"])
        self.assertFalse(self.post("context", year=NEXT)["portal"]["saved"])
        self.assertEqual(self.store.get_doc("config/public"), CONFIG)

    def test_preview_and_draft_exports_before_settings_are_ready(self):
        self.store.reset()
        opened = self.post("open")
        self.assertEqual(opened["years"], [])
        self.assertIsNone(opened["current"])
        self.assertFalse(opened["carried"])
        draft = opened["initial"]
        preview = self.post("preview", draft=draft)
        self.assertTrue(preview["checks"])
        self.assertEqual(len(preview["layout"]["pages"]), 2)
        self.assertFalse(preview["layout"]["overflow"])
        for fmt in ("docx", "pdf"):
            headers, data = self.post("export", draft=draft, format=fmt)
            self.assertIn(f"{YEAR}_Draft.{fmt}", headers["Content-Disposition"])
            if fmt == "docx":
                with zipfile.ZipFile(io.BytesIO(data)) as doc:
                    self.assertIn(b"Draft for review", doc.read("word/footer.xml"))
            else:
                self.assertTrue(data.startswith(b"%PDF-"))
            self.assertTrue(self.post("export", 400, draft=draft, final=True, format=fmt)["error"])
        self.assertFalse(self.store.is_initialized)

    def test_final_exports_require_approval_and_current_portal_settings(self):
        draft = self.ready()
        self.assertEqual(self.post("preview", draft=draft, final=True)["checks"], [])
        self.post("export", 400, draft={**draft, "reviewed": False}, final=True, format="pdf")
        for fmt in ("docx", "pdf"):
            headers, data = self.post("export", draft=draft, final=True, format=fmt)
            self.assertIn(f"{YEAR}.{fmt}", headers["Content-Disposition"])
            if fmt == "docx":
                self.assertIn("wordprocessingml", headers["Content-Type"])
                with zipfile.ZipFile(io.BytesIO(data)) as doc:
                    self.assertNotIn(b"Draft for review", doc.read("word/footer.xml"))
                    self.assertIn(b"17 May 2027", doc.read("word/document.xml"))
            else:
                self.assertEqual(headers["Content-Type"], "application/pdf")
                self.assertTrue(data.startswith(b"%PDF-"))
        self.assertEqual(self.store.get_doc("config/public"), CONFIG)
        self.assertEqual(self.store.get_doc("selection/2026-2027/submissions/demo"), {"ranks": ["ICT", "Phy"]})
        self.store.patch_doc("config/public", {**CONFIG, "officialDeadline": "2027-05-31T12:00:00Z"})
        for fmt in ("docx", "pdf"):
            error = self.post("export", 400, draft=draft, final=True, format=fmt)
            self.assertIn("settings changed", error["error"])

    def test_local_and_shared_conflicts_history_and_rollover(self):
        draft = self.ready()
        edited = {**draft, "contact": "Updated contact"}
        for route, read in (("save", "open"), ("sync", "shared")):
            with self.subTest(route=route):
                shared = route == "sync"
                self.assertIsNone(self.post(read)["current"])
                first = self.post(route, draft=draft, version=0)["current"]
                self.assertEqual(first["cloudVersion"], int(shared))
                second = self.post(route, draft=edited, version=1)["current"]
                stale = self.post(route, draft={**draft, "contact": "Another tab"}, version=1)
                self.assertEqual(stale, {"conflict": True, "current": second})
                self.assertEqual(self.post(read)["current"], second)
                history = self.post("history", shared=shared)["versions"]
                self.assertEqual([v["version"] for v in history], [2, 1])
                self.assertEqual(self.post("version", shared=shared, version=1)["current"], first)
                upcoming = self.post(read, year=NEXT)
                self.assertIsNone(upcoming["current"])
                self.assertEqual(upcoming["years"], [YEAR])
                self.assertTrue(upcoming["carried"])
                carried = upcoming["initial"]
                self.assertEqual(carried["contact"], edited["contact"])
                self.assertFalse(carried["reviewed"] or carried["portal"]["saved"])
                self.assertFalse(any(carried["portal"]["dates"].values()))
                self.assertTrue(all(not e["date"] and not e["time"] for e in carried["events"]))
        self.assertEqual(self.store.get_doc("config/public"), CONFIG)
        self.assertEqual(self.store.get_doc("selection/2026-2027/submissions/demo"), {"ranks": ["ICT", "Phy"]})

    def test_invalid_fields_and_wrong_project_cannot_write(self):
        draft = self.ready()
        for route in ("save", "sync"):
            self.post(route, 400, draft={**draft, "students": []}, version=0)
            self.post(route, 400, draft=draft, version=0, year="../other")
            self.post(route, 400, draft=draft, version=0, target="firebase", project_id="demo-wrong")
        self.assertIsNone(self.post("open")["current"])
        self.assertIsNone(self.post("shared")["current"])
        self.assertFalse(self.config.exists())
