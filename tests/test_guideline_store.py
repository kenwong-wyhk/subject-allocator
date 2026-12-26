"""Local and remote revision checks using synthetic guideline text only."""
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import Mock

from allocator.firebase_sync import (
    FirestoreError, FirestoreRestClient, LocalPortalStore, PrivacyViolationError,
    py_to_firestore_fields,
)
from allocator.guideline_store import list_versions, list_years, load_guideline, save_guideline


YEAR = "2026-2027"
DRAFT = {"events": [{"label": "選科", "date": "2027-05-17"}], "policy": "Apply by Friday"}


class TestGuidelineStore(unittest.TestCase):
    def setUp(self):
        temp = TemporaryDirectory()
        self.addCleanup(temp.cleanup)
        self.local = Path(temp.name) / "archive"
        self.sim = LocalPortalStore()

    def test_annual_archive_and_conflict_preserves_both_sides(self):
        for store in (self.local, self.sim):
            with self.subTest(store=store):
                self.assertIsNone(load_guideline(store, YEAR))
                self.assertEqual(list_years(store), [])
                self.assertEqual(list_versions(store, YEAR), [])
                initial = save_guideline(store, YEAR, DRAFT, 0)["current"]
                self.assertEqual(initial["version"], 1)
                other = save_guideline(store, YEAR, {"policy": "Monday"}, 1)["current"]
                stale = save_guideline(store, YEAR, {"policy": "Wednesday"}, 1)
                self.assertEqual(stale, {"conflict": True, "current": other})
                self.assertEqual(load_guideline(store, YEAR, 1), initial)
                self.assertIsNone(load_guideline(store, YEAR, 3))
                self.assertEqual(load_guideline(store, YEAR), other)
                save_guideline(store, "2027-2028", DRAFT, 0)
                self.assertEqual(list_years(store), ["2027-2028", YEAR])
                versions = list_versions(store, YEAR)
                self.assertEqual([r["version"] for r in versions], [2, 1])
                self.assertTrue(all(set(r) == {"savedAt", "version", "cloudVersion"} for r in versions))
                restored = save_guideline(store, YEAR, initial["draft"], 2)
                self.assertEqual(restored["current"]["version"], 3)
                self.assertEqual(load_guideline(store, YEAR, 2), other)
                self.assertEqual(load_guideline(store, YEAR)["draft"], DRAFT)
        self.assertFalse(self.sim.is_initialized, "Guidelines alone cannot initialise a portal.")

    def test_offline_edits_keep_last_synced_base_and_project_isolation(self):
        self.assertIsNone(load_guideline(self.local, YEAR))
        self.assertFalse(self.local.exists())
        local = save_guideline(self.local, YEAR, DRAFT, 0)["current"]
        self.assertEqual(local["cloudVersion"], 0)
        save_guideline(self.local, YEAR, DRAFT, 1, cloud_version=5)
        save_guideline(self.local, YEAR, {"policy": "Changed offline"}, 2)
        self.assertEqual(load_guideline(self.local, YEAR)["cloudVersion"], 5)
        self.assertEqual(load_guideline(self.local, YEAR, 1)["cloudVersion"], 0)
        self.assertIsNone(load_guideline(self.local.parent / "another-project", YEAR))

    def test_concurrent_first_save_has_one_winner(self):
        for store in (self.local, self.sim):
            with self.subTest(store=store), ThreadPoolExecutor(max_workers=4) as pool:
                results = list(pool.map(lambda n: save_guideline(store, YEAR, {"note": str(n)}, 0), range(8)))
                self.assertEqual(sum(r["conflict"] for r in results), 7)
                self.assertTrue(all(r["current"] == results[0]["current"] for r in results))
                self.assertEqual(len(list_versions(store, YEAR)), 1)

    def test_open_during_first_save_can_read_empty_archive(self):
        self.local.mkdir()
        (self.local / "guidelines.sqlite3").touch()
        self.assertIsNone(load_guideline(self.local, YEAR))
        self.assertEqual(list_versions(self.local, YEAR), [])
        self.assertEqual(list_years(self.local), [])
        self.assertFalse(save_guideline(self.local, YEAR, DRAFT, 0)["conflict"])

    def test_invalid_values_never_create_records(self):
        for bad in ("2026-28", "2026-2029", "1999-2000", "2026-2027/", "../students", "", None):
            with self.assertRaises(ValueError):
                save_guideline(self.local, bad, DRAFT, 0)
        for bad in (-1, True, 0.5, "1", None, 2147483647):
            with self.assertRaises(ValueError):
                save_guideline(self.local, YEAR, DRAFT, bad)
        for bad in (0, False, -1):
            with self.assertRaises(ValueError):
                load_guideline(self.local, YEAR, bad)
        for bad in ({"text": "校" * 42000}, {"e": float("nan")}, []):
            with self.assertRaises(ValueError):
                save_guideline(self.local, YEAR, bad, 0)
        self.assertFalse(self.local.exists())
        cloud = Mock(spec=FirestoreRestClient)
        for store in (self.sim, self.local, cloud):
            with self.assertRaises(PrivacyViolationError):
                save_guideline(store, YEAR, {"events": [{"marks": [80]}]}, 0)
        cloud._request_json.assert_not_called()


class TestGuidelineCloud(unittest.TestCase):
    def setUp(self):
        self.cloud = Mock(spec=FirestoreRestClient)
        self.cloud.base_url = "http://127.0.0.1:8080/v1/projects/demo/databases/(default)/documents"
        self.cloud.doc_name_prefix = "projects/demo/databases/(default)/documents"
        self.stamp = "2027-01-01T00:00:00Z"
        self.record = {"version": 2, "savedAt": self.stamp, "payload": '{"policy":"Monday"}'}

    def test_commit_is_atomic_and_revision_is_create_only(self):
        self.cloud._request_json.return_value = {"writeResults": [
            {"transformResults": [{"timestampValue": self.stamp}]}]}
        for expected in (0, 3):
            saved = save_guideline(self.cloud, YEAR, DRAFT, expected)
            self.assertEqual(saved["current"], {
                "year": YEAR, "draft": DRAFT, "version": expected + 1,
                "cloudVersion": expected + 1, "savedAt": self.stamp,
            })
            method, url, body = self.cloud._request_json.call_args.args
            self.assertEqual((method, url), ("POST", self.cloud.base_url + ":commit"))
            head, revision = body["writes"]
            self.assertEqual(head["currentDocument"], {"exists": expected > 0})
            self.assertEqual(revision["currentDocument"], {"exists": False})
            self.assertEqual(revision["update"]["fields"], head["update"]["fields"])
            self.assertEqual(revision["update"]["name"], head["update"]["name"] + f"/versions/{expected + 1}")
            self.assertEqual(head["updateTransforms"], [
                {"fieldPath": "savedAt", "setToServerValue": "REQUEST_TIME"}])

    def test_revision_conflict_is_distinct_from_service_or_permission_errors(self):
        for status in (403, 409, 412):
            self.cloud._request_json.side_effect = FirestoreError("Error", status)
            self.cloud.get_doc.return_value = self.record
            stale = save_guideline(self.cloud, YEAR, DRAFT, 1)
            self.assertTrue(stale["conflict"])
            self.assertEqual(stale["current"]["draft"], {"policy": "Monday"})
            with self.assertRaises(FirestoreError):
                save_guideline(self.cloud, YEAR, DRAFT, 2)
        self.cloud._request_json.side_effect = FirestoreError("Offline", 503)
        with self.assertRaises(FirestoreError):
            save_guideline(self.cloud, YEAR, DRAFT, 1)
        self.cloud.patch_doc.assert_not_called()

    def test_paginated_history_fetches_metadata_only(self):
        self.cloud._doc_url.return_value = self.cloud.base_url + f"/guidelines/{YEAR}/versions"
        self.cloud._request_json.side_effect = [
            {"documents": [{"fields": py_to_firestore_fields({"version": 1, "savedAt": self.stamp})}],
             "nextPageToken": "more"},
            {"documents": [{"fields": py_to_firestore_fields(self.record)}]},
        ]
        history = list_versions(self.cloud, YEAR)
        self.assertEqual([r["cloudVersion"] for r in history], [2, 1])
        self.assertNotIn("payload", history[0])
        url = self.cloud._request_json.call_args.args[1]
        self.assertIn("mask.fieldPaths=version", url)
        self.assertIn("pageToken=more", url)
