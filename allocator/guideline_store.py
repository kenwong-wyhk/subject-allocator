"""Append-only teacher guideline archives, separate from portal and cohort data.

The application validates the editable public fields before calling save_guideline.
A local version identifies a disk revision. Its cloudVersion records the remote
revision on which it was based, even across multiple offline edits.
"""

from __future__ import annotations

import json
import sqlite3
import threading
from contextlib import contextmanager
from pathlib import Path
from typing import Any
from urllib.parse import urlencode

from allocator.firebase_sync import (
    FirestoreError, FirestoreRestClient, LocalPortalStore, assert_outbound_safe,
    firestore_doc_to_py, py_to_firestore_fields, utc_now_iso,
)
from allocator.guidelines import start_year

Store = Path | FirestoreRestClient | LocalPortalStore
_MAX_BYTES = 125_000
_MAX_VERSION = 2_147_483_647
_SIM_LOCK = threading.Lock()


def _year(value: str) -> str:
    start_year(value)
    return value


def _version(value: int, *, allow_zero: bool = False) -> int:
    minimum = 0 if allow_zero else 1
    if type(value) is not int or not minimum <= value <= _MAX_VERSION:
        raise ValueError("Invalid guideline version. Reload the year and try again.")
    return value


def _encode(draft: dict[str, Any]) -> str:
    if not isinstance(draft, dict):
        raise ValueError("Expected a guideline draft.")
    # Apply the existing privacy check before nesting the document in a string.
    assert_outbound_safe(draft, context="guideline")
    payload = json.dumps(draft, ensure_ascii=False, allow_nan=False, separators=(",", ":"))
    if len(payload.encode("utf-8")) > _MAX_BYTES:
        raise ValueError("The guideline is too large to save. Shorten the text or reduce the number of events.")
    return payload


def _snapshot(year, row):
    if row is None:
        return None
    version = _version(row["version"])
    draft = json.loads(row["payload"])
    _encode(draft)
    return {"year": year, "version": version, "draft": draft, "savedAt": row["savedAt"],
            "cloudVersion": row.get("cloudVersion", version)}


@contextmanager
def _archive(directory: Path, *, write: bool = False):
    """Use a database transaction for simultaneous browser tabs and server processes."""
    path = directory / "guidelines.sqlite3"
    if not write and not path.exists():
        yield None
        return
    if write:
        directory.mkdir(parents=True, exist_ok=True)
    conn = sqlite3.connect(path, timeout=10)
    try:
        conn.row_factory = sqlite3.Row
        with conn:
            if write:
                conn.execute("BEGIN IMMEDIATE")
                conn.execute("""
                    CREATE TABLE IF NOT EXISTS revisions (
                        year TEXT NOT NULL, version INTEGER NOT NULL, savedAt TEXT NOT NULL,
                        cloudVersion INTEGER NOT NULL, payload TEXT NOT NULL,
                        PRIMARY KEY (year, version)
                    )
                """)
            elif not conn.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='revisions'").fetchone():
                # Another tab's first save may not have committed its schema yet.
                yield None
                return
            yield conn
    finally:
        conn.close()


def _local_row(conn, year, version=None):
    if conn is None:
        return None
    if version is None:
        row = conn.execute("SELECT * FROM revisions WHERE year=? ORDER BY version DESC LIMIT 1",
                           (year,)).fetchone()
    else:
        row = conn.execute("SELECT * FROM revisions WHERE year=? AND version=?", (year, version)).fetchone()
    return dict(row) if row else None


def list_years(store: Store) -> list[str]:
    """Return available academic years, newest first."""
    if isinstance(store, Path):
        with _archive(store) as conn:
            if conn is None:
                return []
            return [_year(r[0]) for r in conn.execute("SELECT DISTINCT year FROM revisions ORDER BY year DESC")]
    return sorted((_year(y) for y in store.list_doc_ids("guidelines")), reverse=True)


def load_guideline(store: Store, year: str, version: int | None = None) -> dict | None:
    """Read a specific revision, or the most recent revision when no number is supplied."""
    _year(year)
    if version is not None:
        _version(version)
    if isinstance(store, Path):
        with _archive(store) as conn:
            row = _local_row(conn, year, version)
    elif isinstance(store, LocalPortalStore):
        history = (store.get_doc(f"guidelines/{year}") or {}).get("history", [])
        index = version or len(history)
        row = history[index - 1] if 0 < index <= len(history) else None
    else:
        path = f"guidelines/{year}"
        row = store.get_doc(path if version is None else f"{path}/versions/{version}")
    return _snapshot(year, row)


def list_versions(store: Store, year: str) -> list[dict]:
    """Only fetch metadata when rendering a history menu."""
    _year(year)
    if isinstance(store, Path):
        with _archive(store) as conn:
            if conn is None:
                return []
            rows = conn.execute("SELECT version, savedAt, cloudVersion FROM revisions "
                                "WHERE year=? ORDER BY version DESC", (year,))
            return [dict(row) for row in rows]
    if isinstance(store, LocalPortalStore):
        records = (store.get_doc(f"guidelines/{year}") or {}).get("history", [])
    else:
        records = []
        url = store._doc_url(f"guidelines/{year}/versions")
        params = {"mask.fieldPaths": ["version", "savedAt"], "pageSize": 300}
        while True:
            page = store._request_json("GET", url + "?" + urlencode(params, doseq=True))
            records.extend(firestore_doc_to_py(doc) for doc in page.get("documents", []))
            if not page.get("nextPageToken"):
                break
            params["pageToken"] = page["nextPageToken"]
    return [{"version": r["version"], "savedAt": r["savedAt"], "cloudVersion": r["version"]}
            for r in sorted(records, key=lambda r: r["version"], reverse=True)]


def _save_cloud(store: FirestoreRestClient, year: str, payload: str, expected: int) -> dict:
    """Only the first writer can create version N+1. Never fall back to sequential PATCHes."""
    number = expected + 1
    path = f"{store.doc_name_prefix}/guidelines/{year}"
    fields = py_to_firestore_fields({"version": number, "payload": payload})
    writes = [
        {"update": {"name": name, "fields": fields},
         "currentDocument": {"exists": exists},
         "updateTransforms": [{"fieldPath": "savedAt", "setToServerValue": "REQUEST_TIME"}]}
        for name, exists in ((path, expected > 0), (f"{path}/versions/{number}", False))
    ]
    try:
        result = store._request_json("POST", f"{store.base_url}:commit", {"writes": writes})
    except FirestoreError as exc:
        # Depending on whether the rules or the create precondition rejects a
        # concurrent write first, Firestore may return PERMISSION_DENIED or ALREADY_EXISTS.
        if exc.status_code not in (400, 403, 404, 409, 412):
            raise
        current = load_guideline(store, year)
        if (current["version"] if current else 0) == expected:
            raise
        return {"conflict": True, "current": current}
    row = {"version": number, "payload": payload,
           "savedAt": result["writeResults"][0]["transformResults"][0]["timestampValue"]}
    return {"conflict": False, "current": _snapshot(year, row)}


def save_guideline(store: Store, year: str, draft: dict, expected_version: int, *,
                   cloud_version: int | None = None) -> dict:
    """Append a revision or return the conflicting head. Version zero means no prior revision."""
    _year(year)
    expected = _version(expected_version, allow_zero=True)
    number = _version(expected + 1)
    if cloud_version is not None:
        _version(cloud_version, allow_zero=True)
    payload = _encode(draft)
    if isinstance(store, FirestoreRestClient):
        return _save_cloud(store, year, payload, expected)

    if isinstance(store, Path):
        with _archive(store, write=True) as conn:
            previous = _local_row(conn, year)
            if (previous["version"] if previous else 0) != expected:
                return {"conflict": True, "current": _snapshot(year, previous)}
            if cloud_version is None:
                cloud_version = previous["cloudVersion"] if previous else 0
            row = {"version": number, "savedAt": utc_now_iso(), "payload": payload,
                   "cloudVersion": cloud_version}
            conn.execute("INSERT INTO revisions (year,version,savedAt,cloudVersion,payload) "
                         "VALUES (:year,:version,:savedAt,:cloudVersion,:payload)", {"year": year, **row})
    elif isinstance(store, LocalPortalStore):
        # One simulator document per year keeps the in-memory head and history together.
        with _SIM_LOCK:
            path = f"guidelines/{year}"
            history = (store.get_doc(path) or {}).get("history", [])
            if len(history) != expected:
                return {"conflict": True, "current": _snapshot(year, history[-1] if history else None)}
            row = {"version": number, "savedAt": utc_now_iso(), "payload": payload}
            store.patch_doc(path, {"history": [*history, row]})
    else:
        raise TypeError("Unknown guideline storage.")
    return {"conflict": False, "current": _snapshot(year, row)}
