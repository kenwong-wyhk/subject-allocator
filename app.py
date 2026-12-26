#!/usr/bin/env python3
"""Subject Allocator Web App — pure Python 3 standard library HTTP server."""

from __future__ import annotations

import argparse
import base64
import json
import mimetypes
import re
import socket
import threading
import urllib.parse
import uuid
import webbrowser
from collections import OrderedDict
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path
from typing import Any

from allocator import selection_cycle as cycle
from allocator.appeals import AppealConflictError, solve_appeals
from allocator.exporter import (
    class_reports, staffing_report,
    build_comparison_csv_bytes,
    build_csv_zip_bytes,
    build_rosters_csv_bytes,
    build_stage2_audit_csv_bytes,
    build_stage2_changes_csv_bytes,
    build_stage2_csv_zip_bytes,
    build_stage2_enrollment_csv_bytes,
    build_stage2_rosters_csv_bytes,
    build_stage2_students_csv_bytes,
    build_stage2_xlsx_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
    export_next_year_roster_xlsx,
    export_next_year_roster_zip,
)
from allocator.firebase_sync import (
    check_portal_appeal_decisions,
    DEFAULT_EXTERNAL_3RD_OPTIONS,
    DEFAULT_EXTERNAL_4TH_OPTIONS,
    DEFAULT_OFFERED_SUBJECTS,
    DEFAULT_SCHOOL_DOMAIN,
    VALID_PORTAL_STAGES,
    FirestoreError,
    FirestoreRestClient,
    LocalPortalStore,
    PrivacyViolationError,
    assert_outbound_safe,
    clear_portal_data,
    derive_offered_subjects,
    fetch_submission_status,
    load_local_portal_config,
    normalize_offered_subjects,
    publish_final_results,
    publish_round1_results,
    pull_stage1_submissions,
    pull_stage2_appeals,
    push_portal_config,
    push_roster,
    push_submissions_from_cohort,
    remap_ranks_for_offered_subjects,
    sanitize_public_config_doc,
    sanitize_result_doc,
    save_local_portal_config,
    strip_for_json,
    utc_now_iso,
)
from allocator.parsers import (
    attach_choices_to_baseline,
    attach_order_to_baseline,
    baseline_from_stage1_scenario,
    is_default_zero_class_subject,
    parse_allocation_order,
    parse_appeals,
    parse_f4_repeaters,
    parse_round1_result,
    parse_student_choices,
    parse_student_roster,
    validate_appeals,
)
from allocator.sample_data import load_sample_cohort, load_sample_stage2_appeals
from allocator.publication import parse_saved_result
from allocator.solver import align_rank_weights, parse_bool_flag, solve_scenarios, validate_rank_weights

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"
FIREBASE_PUBLIC_DIR = APP_DIR / "firebase" / "public"
PORTAL_CONFIG_PATH = APP_DIR / ".portal_config.json"
PORTAL_BACKUPS_DIR = APP_DIR / "portal_backups"

# Thread-safe LRU cache of recent solve runs so GET download links work cleanly
_RUN_CACHE_LOCK = threading.Lock()
_RUN_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_RUN_INPUT_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_STAGE2_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_ORDER_SOURCE_CACHE: OrderedDict[str, tuple[str, bytes, str, str]] = OrderedDict()
_PORTAL_BACKUP_CACHE: OrderedDict[str, tuple[str, bytes]] = OrderedDict()
_MAX_CACHED_RUNS = 12
_MAX_CACHED_ORDER_SOURCES = 16
_DEFAULT_LOCAL_PORTAL = LocalPortalStore()
_SIM_SEED_LOCK = threading.Lock()


def _store_order_source(filename: str, raw: bytes, format_hint: str, value_type: str, existing_id: str | None = None) -> str:
    source_id = existing_id or uuid.uuid4().hex[:12]
    with _RUN_CACHE_LOCK:
        _ORDER_SOURCE_CACHE[source_id] = (filename, raw, format_hint, value_type)
        _ORDER_SOURCE_CACHE.move_to_end(source_id)
        while len(_ORDER_SOURCE_CACHE) > _MAX_CACHED_ORDER_SOURCES:
            _ORDER_SOURCE_CACHE.popitem(last=False)
    return source_id


def _get_order_source(source_id: str | None) -> tuple[str, bytes, str, str] | None:
    if not source_id:
        return None
    with _RUN_CACHE_LOCK:
        item = _ORDER_SOURCE_CACHE.get(str(source_id))
        if item is not None:
            _ORDER_SOURCE_CACHE.move_to_end(str(source_id))
        return item


def _store_run_inputs(run_id: str, payload: dict[str, Any]) -> None:
    with _RUN_CACHE_LOCK:
        _RUN_INPUT_CACHE[run_id] = payload
        _RUN_INPUT_CACHE.move_to_end(run_id)
        while len(_RUN_INPUT_CACHE) > _MAX_CACHED_RUNS:
            _RUN_INPUT_CACHE.popitem(last=False)


def _get_run_inputs(run_id: str) -> dict[str, Any] | None:
    with _RUN_CACHE_LOCK:
        return _RUN_INPUT_CACHE.get(run_id)


def _extract_formula_params(
    body: dict[str, Any],
    fallback: dict[str, Any] | None = None,
) -> tuple[dict[str, str] | None, str | None, bool]:
    """Extract and validate optional formula_overrides and tie_breaker from a request payload."""
    fb = fallback if isinstance(fallback, dict) else {}
    has_overrides = "formula_overrides" in body or "formula_overrides" in fb
    has_tie = "tie_breaker" in body or "tie_breaker" in fb
    raw_ov = body["formula_overrides"] if "formula_overrides" in body else fb.get("formula_overrides")
    raw_tb = body["tie_breaker"] if "tie_breaker" in body else fb.get("tie_breaker")

    overrides: dict[str, str] | None = None
    if raw_ov is not None:
        if not isinstance(raw_ov, dict):
            raise ValueError("formula_overrides must be an object mapping subject names to formula expressions.")
        overrides = {}
        for k, v in raw_ov.items():
            if not isinstance(k, str) or not k.strip():
                raise ValueError("formula_overrides keys must be non-empty subject names.")
            if not isinstance(v, str):
                raise ValueError(f"{k.strip()}: Formula must be a text string.")
            overrides[k] = v

    tie_breaker: str | None = None
    if raw_tb is not None:
        if not isinstance(raw_tb, str):
            raise ValueError("tie_breaker must be a column token string or 'none'.")
        tie_breaker = raw_tb

    has_explicit = bool((has_overrides and raw_ov is not None) or (has_tie and raw_tb is not None))
    return overrides, tie_breaker, has_explicit


def _extract_custom_weights_params(
    body: dict[str, Any],
    fallback: dict[str, Any] | None = None,
) -> tuple[list[int | float] | None, bool | None, bool]:
    """Extract and validate optional rank_weights and custom_weights_shift_ext3 from a request payload."""
    fb = fallback if isinstance(fallback, dict) else {}
    raw_rw = body["rank_weights"] if "rank_weights" in body else fb.get("rank_weights")
    raw_shift = (
        body["custom_weights_shift_ext3"]
        if "custom_weights_shift_ext3" in body
        else fb.get("custom_weights_shift_ext3")
    )
    rw = validate_rank_weights(raw_rw) if raw_rw is not None else None
    shift = (
        parse_bool_flag(raw_shift, default=True, field_name="custom_weights_shift_ext3")
        if raw_shift is not None
        else None
    )
    has_explicit = rw is not None or shift is not None
    return rw, shift, has_explicit


def _parse_rank_weights_text(raw: str) -> list[int | float]:
    """Parse rank weights from a comma-separated string or JSON list string."""
    txt = str(raw).strip()
    if not txt:
        raise ValueError("rank_weights cannot be empty.")
    if txt.startswith("["):
        return validate_rank_weights(json.loads(txt))
    items: list[float] = []
    for idx, tok in enumerate(txt.split(",")):
        part = tok.strip()
        if not part:
            raise ValueError(f"rank_weights[{idx}] cannot be empty.")
        try:
            items.append(float(part))
        except ValueError as exc:
            raise ValueError(f"rank_weights[{idx}] ('{part}') must be a finite number.") from exc
    return validate_rank_weights(items)


def _custom_weights_match_existing(
    existing_weights: list[Any] | None,
    existing_shift: bool | None,
    req_weights: list[int | float] | None,
    req_shift: bool | None,
    m_offered: int | None = None,
) -> bool:
    if req_weights is not None:
        if existing_weights is None:
            return False
        target_len = m_offered if (m_offered is not None and m_offered > 0) else len(existing_weights)
        if align_rank_weights(req_weights, target_len) != align_rank_weights(validate_rank_weights(existing_weights), target_len):
            return False
    if req_shift is not None:
        eff_existing = True if existing_shift is None else bool(existing_shift)
        if eff_existing != bool(req_shift):
            return False
    return True


def _extract_raw_order_source(
    body: dict[str, Any],
    order_data: dict[str, Any] | None,
) -> tuple[bytes | None, str, str, str, str | None]:
    """Return (raw_bytes, filename, format_hint, value_type, cached_source_id) when available."""
    order_file = body.get("order_file") if isinstance(body.get("order_file"), dict) else None
    if order_file:
        fname = str(order_file.get("filename") or "order.csv")
        fmt = str(order_file.get("format_hint") or body.get("order_format") or "auto")
        vtype = str(order_file.get("value_type") or body.get("order_value_type") or "rank")
        if order_file.get("content_base64"):
            return base64.b64decode(order_file["content_base64"]), fname, fmt, vtype, None
        if order_file.get("text") is not None:
            return str(order_file["text"]).encode("utf-8"), fname, fmt, vtype, None

    if body.get("order_content_base64"):
        return (
            base64.b64decode(body["order_content_base64"]),
            str(body.get("order_filename") or (order_data.get("filename") if isinstance(order_data, dict) else "") or "order.csv"),
            str(body.get("order_format") or "auto"),
            str(body.get("order_value_type") or "rank"),
            None,
        )
    if body.get("order_text") is not None:
        return (
            str(body["order_text"]).encode("utf-8"),
            str(body.get("order_filename") or (order_data.get("filename") if isinstance(order_data, dict) else "") or "order.csv"),
            str(body.get("order_format") or "auto"),
            str(body.get("order_value_type") or "rank"),
            None,
        )
    if isinstance(order_data, dict):
        if order_data.get("content_base64"):
            return (
                base64.b64decode(order_data["content_base64"]),
                str(order_data.get("filename") or "order.csv"),
                str(order_data.get("format_hint") or "auto"),
                str(order_data.get("value_type") or "rank"),
                None,
            )
        if order_data.get("text") is not None:
            return (
                str(order_data["text"]).encode("utf-8"),
                str(order_data.get("filename") or "order.csv"),
                str(order_data.get("format_hint") or "auto"),
                str(order_data.get("value_type") or "rank"),
                None,
            )

    source_id = body.get("order_source_id") or (order_data.get("order_source_id") if isinstance(order_data, dict) else None)
    cached = _get_order_source(str(source_id)) if source_id else None
    if cached is not None:
        c_fname, c_raw, c_fmt, c_vtype = cached
        return c_raw, c_fname, c_fmt, c_vtype, str(source_id)
    return None, "order.csv", "auto", "rank", None


def _formula_params_match_existing(
    existing_active: dict[str, Any] | None,
    existing_tie: str | None,
    formula_overrides: dict[str, str] | None,
    tie_breaker: str | None,
) -> bool:
    act = existing_active or {}
    if formula_overrides:
        for k, v in formula_overrides.items():
            if not v.strip():
                return False
            if str(act.get(k, "")).strip() != v.strip():
                return False
    if tie_breaker is not None and tie_breaker.strip():
        if str(existing_tie or "none").strip().lower() != tie_breaker.strip().lower():
            return False
    return True


def _resolve_order_with_formulas(
    body: dict[str, Any],
    students: list[dict[str, Any]],
    subjects: list[str],
    order_data: dict[str, Any] | None,
    fallback_params: dict[str, Any] | None = None,
) -> dict[str, Any] | None:
    """Re-parse a Master Marksheet order when raw bytes or formula overrides are provided."""
    formula_overrides, tie_breaker, has_explicit = _extract_formula_params(body, fallback=fallback_params)
    has_inline_raw = bool(
        isinstance(body.get("order_file"), dict)
        or body.get("order_content_base64")
        or body.get("order_text") is not None
        or (isinstance(order_data, dict) and (order_data.get("content_base64") or order_data.get("text") is not None))
    )
    if not has_inline_raw and not has_explicit:
        return order_data

    raw, fname, fmt, vtype, cached_id = _extract_raw_order_source(body, order_data)
    if raw is not None:
        eff_fmt = "master_marksheet" if (
            isinstance(order_data, dict) and order_data.get("detected_format") == "master_marksheet" and fmt == "auto"
        ) else fmt
        parsed = parse_allocation_order(
            data=raw,
            filename=fname,
            students=students,
            subjects=subjects,
            format_hint=eff_fmt,
            value_type=vtype,
            formula_overrides=formula_overrides,
            tie_breaker=tie_breaker,
        )
        if parsed.get("detected_format") == "master_marksheet":
            parsed["order_source_id"] = _store_order_source(fname, raw, fmt, vtype, existing_id=cached_id)
        return parsed

    if has_explicit:
        if formula_overrides:
            for k, v in formula_overrides.items():
                if not v.strip():
                    raise ValueError(f"{k.strip()}: Formula cannot be empty.")
        if isinstance(order_data, dict) and order_data.get("detected_format") == "master_marksheet":
            if _formula_params_match_existing(
                order_data.get("active_formulas"),
                order_data.get("tie_breaker"),
                formula_overrides,
                tie_breaker,
            ):
                return order_data
            raise ValueError(
                "Cannot recompute Master Marksheet formulas without the source file; pass order_content_base64/order_text or re-parse via /api/parse-order."
            )
    return order_data


def _store_portal_backup(filename: str, raw: bytes) -> str:
    backup_id = uuid.uuid4().hex[:12]
    with _RUN_CACHE_LOCK:
        _PORTAL_BACKUP_CACHE[backup_id] = (filename, raw)
        while len(_PORTAL_BACKUP_CACHE) > _MAX_CACHED_RUNS:
            _PORTAL_BACKUP_CACHE.popitem(last=False)
    return backup_id


def _get_portal_backup(backup_id: str) -> tuple[str, bytes] | None:
    with _RUN_CACHE_LOCK:
        return _PORTAL_BACKUP_CACHE.get(backup_id)


def _default_sample_offered_subjects(cohort: dict[str, Any]) -> list[str]:
    """Derive initial default offered subjects (max_classes > 0) for the sample cohort."""
    fallback = [
        s for s in (cohort.get("subjects") or []) if not is_default_zero_class_subject(s)
    ] or list(DEFAULT_OFFERED_SUBJECTS)
    return derive_offered_subjects(
        cohort.get("suggested_config") or [],
        fallback_subjects=fallback,
    )


def _seed_local_portal_sample(
    store: LocalPortalStore,
    include_results: bool = False,
    include_final: bool = False,
    offered_subjects: list[str] | None = None,
) -> None:
    """Seed the local simulator with strictly sanitized sample roster/config (zero marks)."""
    with _SIM_SEED_LOCK:
        existing_cfg = store.get_doc("config/public")
        has_students = bool(store.list_docs("students"))
        if existing_cfg is None or not has_students:
            sample = load_sample_cohort(include_order=False)
            cohort = sample["cohort"]
            if existing_cfg is None:
                initial_offered = (
                    normalize_offered_subjects(offered_subjects)
                    if offered_subjects is not None
                    else _default_sample_offered_subjects(cohort)
                )
                push_portal_config(
                    store,
                    {
                        "schoolYear": "2026-2027",
                        "offeredSubjects": initial_offered,
                        "external3rdOptions": list(DEFAULT_EXTERNAL_3RD_OPTIONS),
                        "external4thOptions": list(DEFAULT_EXTERNAL_4TH_OPTIONS),
                        "askMathModule": True,
                        "stage": "stage1_open",
                        "stage1Deadline": None,
                        "stage2Deadline": None,
                        "announcement": "",
                    },
                )
            elif offered_subjects is not None:
                store.sync_offered_subjects(offered_subjects)
            if not has_students:
                push_roster(store, cohort["students"], domain=DEFAULT_SCHOOL_DOMAIN)
        elif offered_subjects is not None:
            store.sync_offered_subjects(offered_subjects)

        if include_results and not store.list_docs("results"):
            s2_sample = load_sample_stage2_appeals()
            bl = s2_sample["baseline"]
            pub_ts = utc_now_iso()
            items = []
            for st in bl["students"]:
                clean = sanitize_result_doc(st, is_final=False, published_at=pub_ts)
                items.append((f"results/{clean['studentId']}", clean))
            store.batch_write_docs(items)

            # Exclude 0-class unoffered subjects missing from the Round 1 baseline (e.g. VA = 0)
            cur_cfg = store.get_doc("config/public") or {}
            bl_subjects = normalize_offered_subjects(bl.get("subjects") or [])
            bl_lower = {s.lower() for s in bl_subjects}
            cur_offered = normalize_offered_subjects(cur_cfg.get("offeredSubjects") or [])
            aligned = [s for s in cur_offered if s.lower() in bl_lower] or bl_subjects
            if aligned and aligned != cur_offered:
                store.sync_offered_subjects(aligned)

        if include_final:
            existing_res = store.list_docs("results")
            has_final = any(r.get("finalAssignments") for r in existing_res)
            if not has_final:
                s2_sample = load_sample_stage2_appeals()
                bl = s2_sample["baseline"]
                s2_res = solve_appeals(bl, s2_sample["appeals"][:6])
                publish_final_results(store, s2_res, baseline=bl, flip_stage=None)


def _store_run(payload: dict[str, Any]) -> str:
    run_id = uuid.uuid4().hex[:12]
    with _RUN_CACHE_LOCK:
        _RUN_CACHE[run_id] = payload
        while len(_RUN_CACHE) > _MAX_CACHED_RUNS:
            _RUN_CACHE.popitem(last=False)
    return run_id


def _get_run(run_id: str) -> dict[str, Any] | None:
    with _RUN_CACHE_LOCK:
        return _RUN_CACHE.get(run_id)


def _store_stage2_run(payload: dict[str, Any]) -> str:
    run_id = uuid.uuid4().hex[:12]
    with _RUN_CACHE_LOCK:
        _STAGE2_CACHE[run_id] = payload
        while len(_STAGE2_CACHE) > _MAX_CACHED_RUNS:
            _STAGE2_CACHE.popitem(last=False)
    return run_id


def _get_stage2_run(run_id: str) -> dict[str, Any] | None:
    with _RUN_CACHE_LOCK:
        return _STAGE2_CACHE.get(run_id)


def _safe_filename(name: str, fallback: str = "allocation") -> str:
    cleaned = re.sub(r"[^A-Za-z0-9._-]+", "_", name).strip("._-")
    return cleaned or fallback


class SubjectAllocatorHandler(BaseHTTPRequestHandler):
    """HTTP request handler serving static UI assets and JSON/binary API endpoints."""

    server_version = "SubjectAllocator/1.0"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        # Suppress noisy access logs during automated tests unless verbose
        if getattr(self.server, "quiet", False):
            return
        super().log_message(format, *args)

    def _send_json(self, data: Any, status: int = HTTPStatus.OK) -> None:
        raw = json.dumps(data, ensure_ascii=False).encode("utf-8")
        self.send_response(status)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _send_bytes(
        self,
        raw: bytes,
        content_type: str,
        filename: str | None = None,
        status: int = HTTPStatus.OK,
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(raw)))
        if filename:
            safe_ascii = _safe_filename(filename)
            quoted = urllib.parse.quote(filename)
            self.send_header(
                "Content-Disposition",
                f'attachment; filename="{safe_ascii}"; filename*=UTF-8\'\'{quoted}',
            )
            self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(raw)

    def _read_json_body(self) -> dict[str, Any]:
        length = int(self.headers.get("Content-Length", "0"))
        if length <= 0:
            return {}
        if length > 40 * 1024 * 1024:
            raise ValueError("Request body exceeds 40 MB limit.")
        raw = self.rfile.read(length)
        return json.loads(raw.decode("utf-8"))

    def _portal_store(self) -> LocalPortalStore:
        store = getattr(self.server, "local_portal", None)
        return store if isinstance(store, LocalPortalStore) else _DEFAULT_LOCAL_PORTAL

    def _portal_config_path(self) -> Path:
        p = getattr(self.server, "portal_config_path", None)
        return Path(p) if p is not None else PORTAL_CONFIG_PATH

    def _portal_backups_dir(self) -> Path:
        p = getattr(self.server, "portal_backups_dir", None)
        return Path(p) if p is not None else PORTAL_BACKUPS_DIR

    def _serve_file_from_dir(self, base_dir: Path, rel_path: str, security_headers: bool = False) -> None:
        if not rel_path or rel_path == "/":
            target = base_dir / "index.html"
        else:
            clean = rel_path.lstrip("/")
            target = (base_dir / clean).resolve()
            if not str(target).startswith(str(base_dir.resolve())) or not target.is_file():
                self._send_json({"error": "File not found."}, status=HTTPStatus.NOT_FOUND)
                return

        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".css":
            mime = "text/css; charset=utf-8"
        elif target.suffix == ".js":
            mime = "application/javascript; charset=utf-8"
        elif target.suffix == ".html":
            mime = "text/html; charset=utf-8"
        elif target.suffix == ".json":
            mime = "application/json; charset=utf-8"
        elif target.suffix == ".svg":
            mime = "image/svg+xml"
        elif not mime:
            mime = "application/octet-stream"

        raw = target.read_bytes()
        self.send_response(HTTPStatus.OK)
        self.send_header("Content-Type", mime)
        self.send_header("Content-Length", str(len(raw)))
        if security_headers:
            self.send_header("X-Frame-Options", "DENY")
            self.send_header("X-Content-Type-Options", "nosniff")
            self.send_header("Referrer-Policy", "strict-origin-when-cross-origin")
        self.end_headers()
        self.wfile.write(raw)

    def _serve_static(self, rel_path: str) -> None:
        clean = rel_path.lstrip("/")
        if clean.startswith("static/"):
            clean = clean[len("static/") :]
        self._serve_file_from_dir(STATIC_DIR, clean or "index.html")

    def _serve_student_portal(self, path: str) -> None:
        if path in ("/student", "/student/"):
            rel = "index.html"
        elif path.startswith("/student/"):
            rel = path[len("/student/") :]
        else:
            rel = path.lstrip("/")
        self._serve_file_from_dir(FIREBASE_PUBLIC_DIR, rel, security_headers=True)

    def do_GET(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        qs = urllib.parse.parse_qs(parsed.query)

        if path == "/api/health":
            self._send_json({"status": "ok", "version": "1.0.0"})
            return

        if path == "/api/sample":
            include_order = qs.get("include_order", ["1"])[0] != "0"
            self._send_json(load_sample_cohort(include_order=include_order))
            return

        if path == "/api/stage2/sample":
            self._send_json(load_sample_stage2_appeals())
            return

        # --- Teacher Firebase Sync GET endpoints ---
        if path == "/api/portal/config":
            cfg = load_local_portal_config(self._portal_config_path())
            store = self._portal_store()
            self._send_json(
                {
                    **cfg,
                    "scheduleVersion": 1,  # All six annual dates, including the optional appeal opening.
                    "hasConfigFile": self._portal_config_path().is_file(),
                    "hasHostingConfigJs": (FIREBASE_PUBLIC_DIR / "firebase-config.js").is_file(),
                    "simulatorInitialized": store.is_initialized,
                    "simulatorRosterCount": len(store.list_docs("students")),
                    "simulatorSubmissionsCount": len(store.list_docs("submissions")),
                    "simulatorAppealsCount": len(store.list_docs("appeals")),
                    "simulatorResultsCount": len(store.list_docs("results")),
                    "simulatorStage": (store.get_doc("config/public") or {}).get("stage", "closed"),
                    "simulatorOfferedSubjects": list((store.get_doc("config/public") or {}).get("offeredSubjects") or []),
                }
            )
            return

        if path == "/api/portal/backup-csv":
            backup_id = qs.get("id", [""])[0]
            cached_bk = _get_portal_backup(backup_id)
            if cached_bk is None:
                self._send_json({"error": "Backup CSV not found or expired."}, status=HTTPStatus.NOT_FOUND)
                return
            fname, raw = cached_bk
            self._send_bytes(raw, "text/csv; charset=utf-8", filename=fname)
            return

        # --- Local Student Portal Simulator GET endpoints ---
        if path == "/api/student-portal/roster-picker":
            store = self._portal_store()
            students = sorted(
                store.list_docs("students"),
                key=lambda s: (str(s.get("class") or ""), int(s.get("num") or 0), str(s.get("studentId") or "")),
            )
            payload = {
                "config": strip_for_json(store.get_doc("config/public")),
                "students": students,
                "is_initialized": store.is_initialized,
            }
            assert_outbound_safe(payload, context="student-portal/roster-picker")
            self._send_json(payload)
            return

        if path == "/api/student-portal/me":
            store = self._portal_store()
            sid = str(qs.get("student_id", [""])[0]).strip()
            if not sid:
                self._send_json({"error": "Missing student_id query parameter."}, status=HTTPStatus.BAD_REQUEST)
                return
            stu = store.get_doc(f"students/{sid}")
            if stu is None:
                self._send_json({"error": f"Student '{sid}' not found on portal roster."}, status=HTTPStatus.NOT_FOUND)
                return
            payload = {
                "config": strip_for_json(store.get_doc("config/public")),
                "student": stu,
                **cycle.student_records(store, store.get_doc("config/public"), sid),
            }
            assert_outbound_safe(payload, context=f"student-portal/me/{sid}")
            self._send_json(payload)
            return

        # --- Local Student Portal GUI static files ---
        if path == "/student" or path.startswith("/student/") or path in ("/css/student.css", "/js/student.js"):
            self._serve_student_portal(path)
            return

        if path in ("/api/stage2/export/xlsx", "/api/stage2/export/csv", "/api/stage2/export/zip"):
            try:
                run_id = qs.get("run_id", [""])[0]
                kind = qs.get("kind", ["audit"])[0]
                cached = _get_stage2_run(run_id)
                if cached is None:
                    self._send_json(
                        {"error": "Stage 2 run expired or not found. Please run Stage 2 optimization again."},
                        status=HTTPStatus.NOT_FOUND,
                    )
                    return
                self._dispatch_stage2_export(path, cached, kind)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path in ("/api/rosters/export", "/api/rosters/export/xlsx", "/api/rosters/export/zip"):
            try:
                fmt = "zip" if path.endswith("/zip") else str(qs.get("format", ["xlsx"])[0]).strip().lower()
                s2_run_id = qs.get("stage2_run_id", [""])[0]
                run_id = qs.get("run_id", [""])[0]
                slug = qs.get("scenario", [""])[0]
                school_year = qs.get("school_year", ["2026-2027"])[0]
                school_domain = qs.get("school_domain", [DEFAULT_SCHOOL_DOMAIN])[0]
                payload: dict[str, Any] | None = None
                src_label: str | None = None
                email_map: dict[str, str] = {}
                if s2_run_id:
                    payload = _get_stage2_run(s2_run_id)
                    if payload is None:
                        self._send_json({"error": "Final run expired or not found."}, status=HTTPStatus.NOT_FOUND)
                        return
                    src_label = "Final result"
                elif run_id:
                    cached = _get_run(run_id)
                    if cached is None:
                        self._send_json({"error": "Round 1 run expired or not found."}, status=HTTPStatus.NOT_FOUND)
                        return
                    scenarios = cached.get("scenarios") or []
                    if not scenarios:
                        raise ValueError("No scenarios available to export.")
                    payload = next((s for s in scenarios if s.get("slug") == slug), scenarios[0])
                    src_label = "Round 1 result (no appeals)"
                    cached_inputs = _get_run_inputs(run_id)
                    if cached_inputs and isinstance(cached_inputs.get("students"), list):
                        for st in cached_inputs["students"]:
                            sid = str(st.get("id_str") or st.get("id") or "").strip()
                            em = str(st.get("email") or "").strip()
                            if sid and em and "@" in em:
                                email_map[sid] = em
                else:
                    raise ValueError("Provide 'stage2_run_id' or 'run_id' to download clean rosters.")
                self._dispatch_rosters_export(
                    payload,
                    fmt=fmt,
                    email_map=email_map,
                    school_domain=school_domain,
                    school_year=school_year,
                    source_label=src_label,
                )
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path in ("/api/export/xlsx", "/api/export/csv", "/api/export/zip"):
            try:
                run_id = qs.get("run_id", [""])[0]
                slug = qs.get("scenario", [""])[0]
                kind = qs.get("kind", ["students"])[0]
                cached = _get_run(run_id)
                if cached is None:
                    self._send_json(
                        {"error": "Run expired or not found. Please run optimization again."},
                        status=HTTPStatus.NOT_FOUND,
                    )
                    return
                req_rw = _parse_rank_weights_text(qs["rank_weights"][0]) if "rank_weights" in qs else None
                req_shift = (
                    parse_bool_flag(qs["custom_weights_shift_ext3"][0], default=True, field_name="custom_weights_shift_ext3")
                    if "custom_weights_shift_ext3" in qs
                    else None
                )
                if req_rw is not None or req_shift is not None:
                    if not _custom_weights_match_existing(
                        cached.get("rank_weights"),
                        cached.get("custom_weights_shift_ext3"),
                        req_rw,
                        req_shift,
                    ):
                        cached_inputs = _get_run_inputs(run_id)
                        if cached_inputs is None:
                            raise ValueError("Run inputs expired; re-run allocation with updated rank_weights before exporting.")
                        upd_cfg = dict(cached_inputs["config"])
                        if req_rw is not None:
                            upd_cfg["rank_weights"] = req_rw
                        if req_shift is not None:
                            upd_cfg["custom_weights_shift_ext3"] = req_shift
                        if "scoring_target" in qs and qs["scoring_target"][0].strip():
                            upd_cfg["scoring_target"] = qs["scoring_target"][0].strip()
                        cached = solve_scenarios(
                            students=cached_inputs["students"],
                            subjects=cached_inputs["subjects"],
                            config=upd_cfg,
                            order_data=cached_inputs["order_data"],
                        )
                self._dispatch_export(path, cached, slug, kind)
            except Exception as exc:
                self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
            return

        if path == "/" or path.startswith("/static/") or path.startswith("/css/") or path.startswith("/js/") or path in ("/index.html", "/favicon.ico"):
            if path == "/favicon.ico":
                self.send_response(HTTPStatus.NO_CONTENT)
                self.end_headers()
                return
            self._serve_static(path)
            return

        self._send_json({"error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)

    def do_POST(self) -> None:
        parsed = urllib.parse.urlparse(self.path)
        path = parsed.path
        try:
            if path.startswith("/api/guidelines/"):
                self._handle_guideline(path.removeprefix("/api/guidelines/"))
            elif path == "/api/parse":
                self._handle_parse_choices()
            elif path == "/api/parse-order":
                self._handle_parse_order()
            elif path == "/api/parse-repeaters":
                self._handle_parse_repeaters()
            elif path == "/api/solve":
                self._handle_solve()
            elif path == "/api/stage2/baseline-from-scenario":
                self._handle_stage2_baseline_from_scenario()
            elif path == "/api/stage2/parse-round1":
                self._handle_stage2_parse_round1()
            elif path == "/api/rosters/parse-result":
                raw, filename = self._extract_body_bytes(self._read_json_body(), "result.xlsx")
                self._send_json(parse_saved_result(raw, filename))
            elif path == "/api/stage2/attach-choices":
                self._handle_stage2_attach_choices()
            elif path == "/api/stage2/attach-order":
                self._handle_stage2_attach_order()
            elif path == "/api/stage2/parse-appeals":
                self._handle_stage2_parse_appeals()
            elif path == "/api/stage2/validate-appeals":
                self._handle_stage2_validate_appeals()
            elif path == "/api/stage2/solve":
                self._handle_stage2_solve()
            # --- Teacher Firebase Sync POST endpoints ---
            elif path == "/api/portal/config":
                self._handle_portal_save_config()
            elif path == "/api/portal/local-offered-subjects":
                self._handle_portal_sync_local_offered_subjects()
            elif path == "/api/portal/push-config":
                self._handle_portal_push_config()
            elif path == "/api/portal/push-roster":
                self._handle_portal_push_roster()
            elif path == "/api/portal/parse-roster":
                self._handle_portal_parse_roster()
            elif path == "/api/portal/clear":
                self._handle_portal_clear()
            elif path == "/api/portal/status":
                self._handle_portal_status()
            elif path == "/api/portal/pull-stage1":
                self._handle_portal_pull_stage1()
            elif path == "/api/portal/publish-round1":
                self._handle_portal_publish_round1()
            elif path == "/api/portal/pull-stage2":
                self._handle_portal_pull_stage2()
            elif path == "/api/portal/publish-final":
                self._handle_portal_publish_final()
            elif path == "/api/portal/audit-logs":
                self._handle_portal_audit_logs()
            elif path == "/api/portal/seed-simulator-demo":
                self._handle_portal_seed_simulator_demo()
            # --- Local Student Portal Simulator POST endpoints ---
            elif path == "/api/student-portal/stage":
                self._handle_student_portal_stage()
            elif path == "/api/student-portal/submit-stage1":
                self._handle_student_portal_submit_stage1()
            elif path == "/api/student-portal/submit-appeal":
                self._handle_student_portal_submit_appeal()
            elif path == "/api/student-portal/withdraw-appeal":
                self._handle_student_portal_withdraw_appeal()
            elif path == "/api/student-portal/reset-sample":
                self._handle_student_portal_reset_sample()
            elif path in ("/api/rosters/export", "/api/rosters/export/xlsx", "/api/rosters/export/zip"):
                self._handle_rosters_export(path)
            elif path in ("/api/stage2/export/xlsx", "/api/stage2/export/csv", "/api/stage2/export/zip"):
                body = self._read_json_body()
                kind = str(body.get("kind", "audit"))
                if body.get("run_id"):
                    cached = _get_stage2_run(str(body["run_id"]))
                    if cached is None:
                        raise ValueError("Stage 2 run expired or not found.")
                    self._dispatch_stage2_export(path, cached, kind)
                elif body.get("result"):
                    self._dispatch_stage2_export(path, body["result"], kind)
                else:
                    raise ValueError("Missing 'run_id' or 'result' in Stage 2 export request.")
            elif path == "/api/export/school":
                body = self._read_json_body()
                result = body["result"]
                if result.get("planning_only"):
                    self._send_bytes(staffing_report(result), "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                                     filename="Staffing_forecast.xlsx")
                else:
                    final = "appeal_priority_mode" in result
                    cycle.check_merit(result, changes=final)
                    title = "Confirmed allocation" if final else (
                        "Mock allocation" if result.get("selection_phase") in cycle.MOCK else "July allocation")
                    self._send_bytes(class_reports(result, title), "application/zip",
                                     filename=title.replace(" ", "_") + "_by_class.zip")
            elif path in ("/api/export/xlsx", "/api/export/csv", "/api/export/zip"):
                body = self._read_json_body()
                body_cfg = body.get("config") if isinstance(body.get("config"), dict) else None
                formula_overrides, tie_breaker, has_explicit_f = _extract_formula_params(body, fallback=body_cfg)
                req_rw, req_shift, has_explicit_w = _extract_custom_weights_params(body, fallback=body_cfg)
                if "run_id" in body and body["run_id"]:
                    run_id_s = str(body["run_id"])
                    cached = _get_run(run_id_s)
                    if cached is None:
                        raise ValueError("Run expired or not found.")
                    needs_w_resolve = has_explicit_w and not _custom_weights_match_existing(
                        cached.get("rank_weights"),
                        cached.get("custom_weights_shift_ext3"),
                        req_rw,
                        req_shift,
                    )
                    if has_explicit_f or needs_w_resolve:
                        cached_inputs = _get_run_inputs(run_id_s)
                        if cached_inputs is not None:
                            updated_order = (
                                _resolve_order_with_formulas(
                                    body,
                                    cached_inputs["students"],
                                    cached_inputs["subjects"],
                                    cached_inputs["order_data"],
                                    fallback_params=body_cfg,
                                )
                                if has_explicit_f
                                else cached_inputs["order_data"]
                            )
                            upd_cfg = dict(cached_inputs["config"])
                            if req_rw is not None:
                                upd_cfg["rank_weights"] = req_rw
                            if req_shift is not None:
                                upd_cfg["custom_weights_shift_ext3"] = req_shift
                            if body_cfg and body_cfg.get("scoring_target"):
                                upd_cfg["scoring_target"] = body_cfg["scoring_target"]
                            elif body.get("scoring_target"):
                                upd_cfg["scoring_target"] = body["scoring_target"]
                            cached = solve_scenarios(
                                students=cached_inputs["students"],
                                subjects=cached_inputs["subjects"],
                                config=upd_cfg,
                                order_data=updated_order,
                            )
                        else:
                            first_sc = (cached.get("scenarios") or [{}])[0]
                            if has_explicit_f and not _formula_params_match_existing(
                                first_sc.get("active_formulas"),
                                first_sc.get("tie_breaker"),
                                formula_overrides,
                                tie_breaker,
                            ):
                                raise ValueError("Run inputs expired; re-run allocation with updated formula_overrides before exporting.")
                            if needs_w_resolve:
                                raise ValueError("Run inputs expired; re-run allocation with updated rank_weights before exporting.")
                    self._dispatch_export(
                        path,
                        cached,
                        str(body.get("scenario", "")),
                        str(body.get("kind", "students")),
                    )
                elif (has_explicit_f or has_explicit_w) and body.get("students") and body.get("subjects"):
                    cfg_exp = dict(body_cfg or {})
                    if req_rw is not None:
                        cfg_exp["rank_weights"] = req_rw
                    if req_shift is not None:
                        cfg_exp["custom_weights_shift_ext3"] = req_shift
                    if body.get("scoring_target") and "scoring_target" not in cfg_exp:
                        cfg_exp["scoring_target"] = body["scoring_target"]
                    ord_exp = _resolve_order_with_formulas(
                        body,
                        body["students"],
                        body["subjects"],
                        body.get("order"),
                        fallback_params=cfg_exp,
                    )
                    solved_exp = solve_scenarios(
                        students=body["students"],
                        subjects=body["subjects"],
                        config=cfg_exp,
                        order_data=ord_exp,
                    )
                    self._dispatch_export(
                        path,
                        solved_exp,
                        str(body.get("scenario", "")),
                        str(body.get("kind", "students")),
                    )
                else:
                    # Stateless export payload containing scenario + subjects (+ optional scenarios)
                    scenario = body.get("scenario")
                    subjects = body.get("subjects") or []
                    all_scenarios = body.get("scenarios") or ([scenario] if scenario else [])
                    if not scenario and all_scenarios:
                        scenario = all_scenarios[0]
                    if not scenario:
                        raise ValueError("Missing 'scenario' or 'run_id' in export request.")
                    if has_explicit_f and not _formula_params_match_existing(
                        scenario.get("active_formulas"),
                        scenario.get("tie_breaker"),
                        formula_overrides,
                        tie_breaker,
                    ):
                        raise ValueError(
                            "Cannot apply new formula_overrides during stateless scenario export; pass run_id or students/subjects/order."
                        )
                    if has_explicit_w and not _custom_weights_match_existing(
                        scenario.get("rank_weights"),
                        scenario.get("custom_weights_shift_ext3"),
                        req_rw,
                        req_shift,
                        m_offered=scenario.get("m_offered"),
                    ):
                        raise ValueError(
                            "Cannot apply new rank_weights during stateless scenario export; pass run_id or students/subjects."
                        )
                    payload = {"subjects": subjects, "scenarios": all_scenarios}
                    self._dispatch_export(
                        path,
                        payload,
                        str(scenario.get("slug", "")),
                        str(body.get("kind", "students")),
                    )
            else:
                self._send_json({"error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)
        except PermissionError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.FORBIDDEN)
        except PrivacyViolationError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except FirestoreError as exc:
            code = exc.status_code if exc.status_code in (400, 401, 403, 404, 409) else HTTPStatus.BAD_GATEWAY
            self._send_json({"error": str(exc)}, status=code)
        except AppealConflictError as exc:
            self._send_json(
                {"error": str(exc), "conflicts": exc.conflicts},
                status=HTTPStatus.CONFLICT,
            )
        except ValueError as exc:
            self._send_json({"error": str(exc)}, status=HTTPStatus.BAD_REQUEST)
        except Exception as exc:
            self._send_json({"error": f"Server error: {exc}"}, status=HTTPStatus.INTERNAL_SERVER_ERROR)

    def _handle_parse_choices(self) -> None:
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            body = self._read_json_body()
            filename = str(body.get("filename") or "choices.csv")
            if body.get("content_base64"):
                raw = base64.b64decode(body["content_base64"])
            elif body.get("text") is not None:
                raw = str(body["text"]).encode("utf-8")
            else:
                raise ValueError("Expected 'content_base64' or 'text' in request body.")
        else:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            filename = urllib.parse.unquote(self.headers.get("X-Filename", "upload.csv"))

        result = parse_student_choices(raw, filename)
        self._send_json(result)

    def _handle_parse_order(self) -> None:
        body = self._read_json_body()
        students = body.get("students") or []
        subjects = body.get("subjects") or []
        if not students or not subjects:
            raise ValueError("Load student subject choices before uploading an allocation order.")
        format_hint = str(body.get("format_hint") or "auto")
        value_type = str(body.get("value_type") or "rank")
        filename = str(body.get("filename") or "order.csv")
        formula_overrides, tie_breaker, _ = _extract_formula_params(body)

        raw: bytes | None = None
        existing_source_id: str | None = None
        if body.get("content_base64"):
            raw = base64.b64decode(body["content_base64"])
        elif body.get("text"):
            raw = str(body["text"]).encode("utf-8")
        elif body.get("order_source_id") and format_hint != "blank":
            cached = _get_order_source(str(body["order_source_id"]))
            if cached is None:
                raise ValueError("Cached allocation order file expired. Please upload the marksheet again.")
            c_fname, raw, c_fmt, c_vtype = cached
            filename = str(body.get("filename") or c_fname)
            if "format_hint" not in body:
                format_hint = c_fmt
            if "value_type" not in body:
                value_type = c_vtype
            existing_source_id = str(body["order_source_id"])

        result = parse_allocation_order(
            data=raw,
            filename=filename,
            students=students,
            subjects=subjects,
            format_hint=format_hint,
            value_type=value_type,
            formula_overrides=formula_overrides,
            tie_breaker=tie_breaker,
        )
        if raw is not None and result.get("detected_format") == "master_marksheet":
            result["order_source_id"] = _store_order_source(
                filename, raw, format_hint, value_type, existing_id=existing_source_id
            )
        self._send_json(result)

    def _handle_parse_repeaters(self) -> None:
        body = self._read_json_body()
        subjects = body.get("subjects") or []
        if not subjects:
            raise ValueError("Load student subject choices before importing F4 repeaters.")
        raw, filename = self._extract_body_bytes(body, "f4_repeaters.csv")
        result = parse_f4_repeaters(raw, filename, subjects)
        self._send_json(result)

    def _handle_solve(self) -> None:
        body = self._read_json_body()
        students = body.get("students") or []
        subjects = body.get("subjects") or []
        config = dict(body.get("config") or {})
        order_data = _resolve_order_with_formulas(
            body,
            students,
            subjects,
            body.get("order"),
            fallback_params=config,
        )
        if "excluded_ids" in body and "excluded_ids" not in config:
            config["excluded_ids"] = body["excluded_ids"]
        if "excluded_reasons" in body and "excluded_reasons" not in config:
            config["excluded_reasons"] = body["excluded_reasons"]
        if "f4_repeaters" in body and "f4_repeaters" not in config:
            config["f4_repeaters"] = body["f4_repeaters"]
        if "rank_weights" in body and "rank_weights" not in config:
            config["rank_weights"] = body["rank_weights"]
        if "custom_weights_shift_ext3" in body and "custom_weights_shift_ext3" not in config:
            config["custom_weights_shift_ext3"] = body["custom_weights_shift_ext3"]
        if "m1_cap" in body and "m1_cap" not in config:
            config["m1_cap"] = body["m1_cap"]
        elif "m1Cap" in body and "m1_cap" not in config and "m1Cap" not in config:
            config["m1_cap"] = body["m1Cap"]
        if "m2_cap" in body and "m2_cap" not in config:
            config["m2_cap"] = body["m2_cap"]
        elif "m2Cap" in body and "m2_cap" not in config and "m2Cap" not in config:
            config["m2_cap"] = body["m2Cap"]

        scheduled = bool(body.get("scheduled") and body.get("selection_version"))
        planning = scheduled and body.get("selection_phase") in cycle.MOCK and not (order_data or {}).get("active")
        if scheduled:
            config["allocation_mode"] = "cohort_satisfaction" if planning else "strict_merit"
            if planning:
                order_data = None
                config["f4_repeaters"] = []
        result = solve_scenarios(
            students=students,
            subjects=subjects,
            config=config,
            order_data=order_data,
        )
        if body.get("selection_version"):
            for scenario in result["scenarios"]:
                if scheduled:
                    scenario["planning_only"] = planning
                if body.get("selection_phase") not in cycle.MOCK or (scheduled and not planning):
                    cycle.check_order(order_data, scenario["students"], scenario["offered_subjects"])
                    cycle.check_merit(scenario)
                scenario["selection_version"] = body["selection_version"]
                scenario["selection_phase"] = body.get("selection_phase")
        run_id = _store_run(result)
        _store_run_inputs(
            run_id,
            {
                "students": students,
                "subjects": subjects,
                "config": config,
                "order_data": order_data,
            },
        )
        result["run_id"] = run_id
        self._send_json(result)

    def _dispatch_export(self, path: str, run_data: dict[str, Any], slug: str, kind: str) -> None:
        scenarios = run_data.get("scenarios") or []
        if not scenarios:
            raise ValueError("No scenarios available to export.")
        subjects = run_data.get("subjects") or []
        scenario = next((s for s in scenarios if s.get("slug") == slug), scenarios[0])
        safe_slug = _safe_filename(str(scenario.get("slug", "allocation")))

        if path == "/api/export/xlsx":
            raw = build_xlsx_bytes(scenario, subjects, all_scenarios=scenarios)
            self._send_bytes(
                raw,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=f"Committee_Round1_Audit_{safe_slug}.xlsx",
            )
        elif path == "/api/export/zip":
            raw = build_csv_zip_bytes(scenario, subjects, scenarios)
            self._send_bytes(
                raw,
                "application/zip",
                filename=f"Subject_Allocation_{safe_slug}_CSV.zip",
            )
        elif path == "/api/export/csv":
            if kind == "rosters":
                raw = build_rosters_csv_bytes(scenario)
                fname = f"{safe_slug}_rosters.csv"
            elif kind == "comparison":
                raw = build_comparison_csv_bytes(scenarios)
                fname = "comparison_summary.csv"
            else:
                raw = build_students_csv_bytes(scenario, subjects)
                fname = f"{safe_slug}_students.csv"
            self._send_bytes(raw, "text/csv; charset=utf-8", filename=fname)

    # --- Stage 2 Post-Result Appeals handlers ---

    def _extract_body_bytes(self, body: dict[str, Any], default_name: str) -> tuple[bytes, str]:
        filename = str(body.get("filename") or default_name)
        if body.get("content_base64"):
            return base64.b64decode(body["content_base64"]), filename
        if body.get("text") is not None:
            return str(body["text"]).encode("utf-8"), filename
        raise ValueError("Expected 'content_base64' or 'text' in request body.")

    def _handle_stage2_baseline_from_scenario(self) -> None:
        body = self._read_json_body()
        scenario = body.get("scenario")
        if not scenario:
            raise ValueError("Missing 'scenario' in request body.")
        baseline = baseline_from_stage1_scenario(
            scenario=scenario,
            order_data=body.get("order"),
            cohort_data=body.get("cohort"),
        )
        if scenario.get("selection_phase"):
            baseline["selection_phase"] = scenario["selection_phase"]
            baseline["selection_version"] = scenario.get("selection_version")
        self._send_json({"baseline": baseline})

    def _handle_stage2_parse_round1(self) -> None:
        body = self._read_json_body()
        raw, filename = self._extract_body_bytes(body, "round1.xlsx")
        default_cap = int(body.get("default_cap") or 32)
        baseline = parse_round1_result(
            data=raw,
            filename=filename,
            default_cap=default_cap,
            choices_data=body.get("choices"),
            order_data=body.get("order"),
        )
        self._send_json({"baseline": baseline})

    def _handle_stage2_attach_choices(self) -> None:
        body = self._read_json_body()
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Load a Round 1 baseline before attaching student choices.")
        raw, filename = self._extract_body_bytes(body, "choices.csv")
        choices = parse_student_choices(raw, filename)
        updated = attach_choices_to_baseline(baseline, choices)
        self._send_json({"baseline": updated})

    def _handle_stage2_attach_order(self) -> None:
        body = self._read_json_body()
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Load a Round 1 baseline before attaching an allocation order.")
        format_hint = str(body.get("format_hint") or "auto")
        value_type = str(body.get("value_type") or "rank")
        filename = str(body.get("filename") or "order.csv")
        formula_overrides, tie_breaker, _ = _extract_formula_params(body)
        raw: bytes | None = None
        existing_source_id: str | None = None
        if format_hint != "blank":
            if body.get("content_base64"):
                raw = base64.b64decode(body["content_base64"])
            elif body.get("text"):
                raw = str(body["text"]).encode("utf-8")
            else:
                src_id = body.get("order_source_id") or (
                    (baseline.get("order") or {}).get("order_source_id")
                    if isinstance(baseline.get("order"), dict)
                    else None
                )
                if src_id:
                    cached = _get_order_source(str(src_id))
                    if cached is None:
                        raise ValueError("Cached allocation order file expired. Please upload the marksheet again.")
                    c_fname, raw, c_fmt, c_vtype = cached
                    filename = str(body.get("filename") or c_fname)
                    if "format_hint" not in body:
                        format_hint = c_fmt
                    if "value_type" not in body:
                        value_type = c_vtype
                    existing_source_id = str(src_id)
        order_info = parse_allocation_order(
            data=raw,
            filename=filename,
            students=baseline["students"],
            subjects=baseline["subjects"],
            format_hint=format_hint,
            value_type=value_type,
            formula_overrides=formula_overrides,
            tie_breaker=tie_breaker,
        )
        if raw is not None and order_info.get("detected_format") == "master_marksheet":
            order_info["order_source_id"] = _store_order_source(
                filename, raw, format_hint, value_type, existing_id=existing_source_id
            )
        updated = attach_order_to_baseline(baseline, order_info)
        self._send_json({"baseline": updated, "order": order_info})

    def _handle_stage2_parse_appeals(self) -> None:
        body = self._read_json_body()
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Load a Round 1 baseline before importing student appeals.")
        raw, filename = self._extract_body_bytes(body, "appeals.csv")
        result = parse_appeals(raw, filename, baseline)
        self._send_json(result)

    def _handle_stage2_validate_appeals(self) -> None:
        body = self._read_json_body()
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Missing 'baseline' in validation request.")
        appeals = body.get("appeals") or []
        result = validate_appeals(appeals, baseline)
        self._send_json(result)

    def _handle_stage2_solve(self) -> None:
        body = self._read_json_body()
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Load a Round 1 baseline before running Stage 2 appeal optimization.")
        _, _, has_explicit_f = _extract_formula_params(body)
        has_inline_raw = bool(
            isinstance(body.get("order_file"), dict)
            or body.get("order_content_base64")
            or body.get("order_text") is not None
        )
        if has_explicit_f or has_inline_raw:
            baseline = dict(baseline)
            updated_order = _resolve_order_with_formulas(
                body,
                baseline["students"],
                baseline["subjects"],
                body.get("order") if "order" in body else baseline.get("order"),
            )
            baseline = attach_order_to_baseline(baseline, updated_order)
        appeals = body.get("appeals") or []
        block_swap_mode = str(body.get("block_swap_mode") or "allow_block_swaps")
        appeal_priority_mode = str(body.get("appeal_priority_mode") or "max_appeals")
        if baseline.get("selection_phase") in cycle.PHASES and baseline["selection_phase"] not in cycle.MOCK:
            if any(a.get(k) not in (None, "", "auto") for a in appeals for k in ("override", "math_override")):
                raise ValueError("Official appeals use academic merit. Reset manual overrides before generating.")
            cycle.check_order(baseline.get("order"), baseline["students"], baseline["subjects"])
            appeal_priority_mode = "merit_priority"
        class_caps_override = body.get("class_caps_override")
        raw_m1_cap = body.get("m1_cap") if "m1_cap" in body else body.get("m1Cap")
        raw_m2_cap = body.get("m2_cap") if "m2_cap" in body else body.get("m2Cap")
        result = solve_appeals(
            baseline=baseline,
            appeals=appeals,
            block_swap_mode=block_swap_mode,
            appeal_priority_mode=appeal_priority_mode,
            class_caps_override=class_caps_override,
            m1_cap=raw_m1_cap,
            m2_cap=raw_m2_cap,
        )
        if baseline.get("selection_version"):
            result["selection_version"] = baseline["selection_version"]
        run_id = _store_stage2_run(result)
        result["run_id"] = run_id
        self._send_json(result)

    def _dispatch_stage2_export(self, path: str, result: dict[str, Any], kind: str) -> None:
        tag = _safe_filename(str(result.get("scenario_label", "stage2_appeals")), fallback="stage2_appeals")
        if path == "/api/stage2/export/xlsx":
            raw = build_stage2_xlsx_bytes(result)
            self._send_bytes(
                raw,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=f"Committee_Final_Audit_{tag}.xlsx",
            )
        elif path == "/api/stage2/export/zip":
            raw = build_stage2_csv_zip_bytes(result)
            self._send_bytes(
                raw,
                "application/zip",
                filename=f"Stage2_Appeals_{tag}_CSV.zip",
            )
        elif path == "/api/stage2/export/csv":
            if kind == "changes":
                raw = build_stage2_changes_csv_bytes(result)
                fname = f"{tag}_timetable_changes.csv"
            elif kind == "students":
                raw = build_stage2_students_csv_bytes(result)
                fname = f"{tag}_students_final.csv"
            elif kind == "rosters":
                raw = build_stage2_rosters_csv_bytes(result)
                fname = f"{tag}_rosters_final.csv"
            elif kind == "enrollment":
                raw = build_stage2_enrollment_csv_bytes(result)
                fname = f"{tag}_class_enrollment.csv"
            else:
                raw = build_stage2_audit_csv_bytes(result)
                fname = f"{tag}_appeal_audit.csv"
            self._send_bytes(raw, "text/csv; charset=utf-8", filename=fname)

    def _dispatch_rosters_export(
        self,
        payload: dict[str, Any],
        *,
        fmt: str = "xlsx",
        email_map: dict[str, str] | None = None,
        school_domain: str = DEFAULT_SCHOOL_DOMAIN,
        school_year: str = "2026-2027",
        source_label: str | None = None,
    ) -> None:
        safe_year = _safe_filename(str(school_year or "2026-2027"), fallback="next_year")
        if fmt == "zip":
            raw = export_next_year_roster_zip(
                payload,
                email_map=email_map,
                school_domain=school_domain,
                source_label=source_label,
                school_year=school_year,
            )
            self._send_bytes(
                raw,
                "application/zip",
                filename=f"Next_Year_Teaching_Groups_{safe_year}_CSV.zip",
            )
        elif fmt == "xlsx":
            raw = export_next_year_roster_xlsx(
                payload,
                email_map=email_map,
                school_domain=school_domain,
                source_label=source_label,
                school_year=school_year,
            )
            self._send_bytes(
                raw,
                "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
                filename=f"Next_Year_Roster_Pack_{safe_year}.xlsx",
            )
        else:
            raise ValueError(f"Unsupported roster export format '{fmt}'. Expected 'xlsx' or 'zip'.")

    def _handle_rosters_export(self, path: str) -> None:
        body = self._read_json_body()
        if path.endswith("/zip"):
            fmt = "zip"
        elif path.endswith("/xlsx"):
            fmt = "xlsx"
        else:
            fmt = str(body.get("format") or "xlsx").strip().lower()

        school_year = str(body.get("school_year") or body.get("schoolYear") or "2026-2027").strip() or "2026-2027"
        school_domain = str(body.get("school_domain") or body.get("schoolDomain") or DEFAULT_SCHOOL_DOMAIN).strip()
        source_label = body.get("source_label")
        email_map: dict[str, str] = {}
        if isinstance(body.get("emails"), dict):
            for k, v in body["emails"].items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs and "@" in vs:
                    email_map[ks] = vs
        cohort_obj = body.get("cohort")
        if isinstance(cohort_obj, dict) and isinstance(cohort_obj.get("students"), list):
            for st in cohort_obj["students"]:
                sid = str(st.get("id_str") or st.get("id") or "").strip()
                em = str(st.get("email") or "").strip()
                if sid and em and "@" in em and sid not in email_map:
                    email_map[sid] = em

        payload: dict[str, Any] | None = None
        if isinstance(body.get("stage2_result"), dict):
            payload = body["stage2_result"]
            source_label = source_label or "Final result"
        elif isinstance(body.get("result"), dict):
            payload = body["result"]
            source_label = source_label or "Final result"
        elif body.get("stage2_run_id"):
            payload = _get_stage2_run(str(body["stage2_run_id"]))
            if payload is None:
                raise ValueError("Final run expired or not found.")
            source_label = source_label or "Final result"
        elif isinstance(body.get("scenario"), dict):
            payload = body["scenario"]
            source_label = source_label or "Round 1 result (no appeals)"
        elif body.get("run_id"):
            run_id_s = str(body["run_id"])
            cached = _get_run(run_id_s)
            if cached is None:
                raise ValueError("Round 1 run expired or not found.")
            scenarios = cached.get("scenarios") or []
            if not scenarios:
                raise ValueError("No scenarios available to export.")
            slug = str(body.get("scenario_slug") or body.get("slug") or "")
            payload = next((s for s in scenarios if s.get("slug") == slug), scenarios[0])
            source_label = source_label or "Round 1 result (no appeals)"
            cached_inputs = _get_run_inputs(run_id_s)
            if cached_inputs and isinstance(cached_inputs.get("students"), list):
                for st in cached_inputs["students"]:
                    sid = str(st.get("id_str") or st.get("id") or "").strip()
                    em = str(st.get("email") or "").strip()
                    if sid and em and "@" in em and sid not in email_map:
                        email_map[sid] = em
        elif isinstance(body.get("baseline"), dict):
            payload = body["baseline"]
            source_label = source_label or "Round 1 result (no appeals)"

        if payload is None:
            raise ValueError("Missing final result, Round 1 scenario, or baseline for roster export.")

        self._dispatch_rosters_export(
            payload,
            fmt=fmt,
            email_map=email_map,
            school_domain=school_domain,
            school_year=school_year,
            source_label=str(source_label) if source_label else None,
        )

    def _handle_guideline(self, action: str) -> None:
        from allocator import guideline_store as store, guidelines as guide

        if self.headers.get_content_type() != "application/json":
            raise ValueError("Expected JSON.")
        body = self._read_json_body()
        year = body.get("year")
        previous = guide.school_year(guide.start_year(year) - 1)
        target = body.get("target", "simulator")
        if target not in ("firebase", "simulator"):
            raise ValueError("Invalid portal target.")
        archive = self._portal_config_path().parent / "guideline_archive"
        if target == "firebase":
            project = (load_local_portal_config(self._portal_config_path()).get("firebaseConfig") or {}).get("projectId")
            if not project or not re.fullmatch(r"[a-z0-9-]{1,63}", project) or body.get("project_id") != project:
                raise ValueError("Check the project in Portal settings and reopen Student guidelines.")
            archive /= "firebase-" + project
        else:
            archive /= "simulator"

        def remote():
            # Only use the configured project and the teacher's bearer token.
            return self._resolve_portal_client({"target": target})

        def read(storage, key, version=None):
            record = store.load_guideline(storage, key, version)
            if record:
                record["draft"] = guide.current_wording(guide.validate_draft(record["draft"]))
            return record

        if action in ("open", "shared"):
            storage = archive if action == "open" else remote()
            current = read(storage, year)
            prior = read(storage, previous) if not current and previous >= "2000-2001" else None
            result = {"current": current, "years": store.list_years(storage)}
            if not current:
                result["initial"] = guide.new_draft(year, prior["draft"] if prior else None)
                result["carried"] = bool(prior)
            self._send_json(result)
        elif action == "context":
            client = remote()
            cfg = client.get_doc("config/public") or {}
            blocks = guide.confirmed_blocks(client, year) if body.get("blocks") else []
            result = {"portal": guide.portal_snapshot(cfg, year), "blocks": blocks}
            if blocks and "draft" in body:
                draft = guide.validate_draft(body["draft"])
                guide.replace_blocks(draft, blocks, year)
                result["timetable"] = draft["timetable"]
            self._send_json(result)
        elif action in ("history", "version"):
            storage = remote() if body.get("shared") is True else archive
            if action == "history":
                self._send_json({"versions": store.list_versions(storage, year)})
            else:
                self._send_json({"current": read(storage, year, body.get("version"))})
        elif action in ("save", "sync"):
            draft = guide.validate_draft(body.get("draft"))
            local = action == "save"
            result = store.save_guideline(archive if local else remote(), year, draft, body.get("version"),
                                          **({"cloud_version": body.get("cloudVersion")} if local else {}))
            if result["current"]:
                guide.validate_draft(result["current"]["draft"])
            self._send_json(result)
        elif action in ("preview", "export"):
            from allocator import guideline_export as render
            draft = body.get("draft")
            is_draft = body.get("final") is not True
            data, issues = guide.content(year, draft, is_draft)
            if action == "preview":
                layout = render.build_preview(data)
                self._send_json({"layout": layout, "checks": issues})
                return
            fmt = body.get("format")
            if fmt not in ("pdf", "docx"):
                raise ValueError("Choose Word or PDF.")
            if not is_draft:
                if issues:
                    raise ValueError(" ".join(issues))
                actual = guide.portal_snapshot(remote().get_doc("config/public"), year)
                if actual != draft["portal"] or not actual["saved"]:
                    raise ValueError("Portal settings changed. Refresh and check the guideline before exporting.")
            suffix = "_Draft" if is_draft else ""
            mime = "application/pdf" if fmt == "pdf" else "application/vnd.openxmlformats-officedocument.wordprocessingml.document"
            binary = render.build_pdf(data) if fmt == "pdf" else render.build_docx(data)
            self._send_bytes(binary, mime, f"F4_Guidelines_{year}{suffix}.{fmt}")
        else:
            self._send_json({"error": "Unknown guideline action."}, status=HTTPStatus.NOT_FOUND)

    # --- Teacher Firebase Sync & Student Simulator handlers ---

    def _resolve_portal_client(self, body: dict[str, Any]) -> FirestoreRestClient | LocalPortalStore:
        target = str(body.get("target") or "simulator").strip().lower()
        if target == "simulator":
            return self._portal_store()
        if target != "firebase":
            raise ValueError(f"Unknown portal target '{target}'. Expected 'firebase' or 'simulator'.")

        saved = load_local_portal_config(self._portal_config_path())
        fb_cfg = saved.get("firebaseConfig") or {}
        project_id = str(body.get("project_id") or body.get("projectId") or fb_cfg.get("projectId") or "").strip()
        if not project_id:
            raise ValueError("Missing Firebase projectId. Paste and save your firebaseConfig first.")

        auth_hdr = str(self.headers.get("Authorization") or "").strip()
        bearer = auth_hdr[7:].strip() if auth_hdr.lower().startswith("bearer ") else ""
        id_token = str(body.get("id_token") or body.get("idToken") or bearer or "").strip()
        base_url = body.get("firestore_base_url")
        if not id_token and not base_url:
            raise PermissionError("Teacher Google Sign-In required to sync with live Cloud Firestore.")
        return FirestoreRestClient(
            project_id=project_id,
            id_token=id_token,
            base_url=str(base_url) if base_url else None,
        )

    def _handle_portal_save_config(self) -> None:
        body = self._read_json_body()
        saved = save_local_portal_config(
            self._portal_config_path(),
            body,
            firebase_public_dir=FIREBASE_PUBLIC_DIR,
        )
        self._send_json(
            {
                "ok": True,
                **saved,
                "hasConfigFile": self._portal_config_path().is_file(),
                "hasHostingConfigJs": (FIREBASE_PUBLIC_DIR / "firebase-config.js").is_file(),
            }
        )

    def _handle_portal_sync_local_offered_subjects(self) -> None:
        """Strictly local-only sync of Stage 1 offeredSubjects (max_classes > 0) into LocalPortalStore.

        Never touches remote Cloud Firestore regardless of active portal target.
        """
        body = self._read_json_body()
        store = self._portal_store()
        if "subjects_config" in body or "subjectsConfig" in body:
            raw_cfg = body.get("subjects_config") if "subjects_config" in body else body.get("subjectsConfig")
            if not isinstance(raw_cfg, list):
                raise ValueError("subjects_config must be a list.")
            offered = derive_offered_subjects(raw_cfg)
        elif "offeredSubjects" in body or "offered_subjects" in body:
            raw_list = body.get("offeredSubjects") if "offeredSubjects" in body else body.get("offered_subjects")
            if not isinstance(raw_list, list):
                raise ValueError("offeredSubjects must be a list.")
            offered = normalize_offered_subjects(raw_list)
        else:
            raise ValueError("Missing offeredSubjects or subjects_config.")

        school_year = body.get("schoolYear") if "schoolYear" in body else body.get("school_year")
        res = store.sync_offered_subjects(
            offered,
            school_year=str(school_year) if school_year is not None else None,
        )
        self._send_json(res)

    def _handle_portal_push_config(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        cfg = body.get("config") or {}
        admin_emails = body.get("admin_emails") if "admin_emails" in body else body.get("adminEmails")
        res = push_portal_config(client, cfg, admin_emails=admin_emails)
        self._send_json(res)

    def _handle_portal_parse_roster(self) -> None:
        ctype = (self.headers.get("Content-Type") or "").lower()
        if "application/json" in ctype:
            body = self._read_json_body()
            raw, filename = self._extract_body_bytes(body, "roster.csv")
        else:
            length = int(self.headers.get("Content-Length", "0"))
            raw = self.rfile.read(length)
            filename = urllib.parse.unquote(self.headers.get("X-Filename", "roster.csv"))
        result = parse_student_roster(raw, filename)
        self._send_json(result)

    def _handle_portal_clear(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        clear_results = bool(body.get("clear_results", True))
        close_stage = bool(body.get("close_stage", False))
        res = clear_portal_data(client, clear_results=clear_results, close_stage=close_stage)
        status = fetch_submission_status(client)
        self._send_json({**res, "status": status})

    def _handle_portal_push_roster(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        students = body.get("students") or []
        if not students:
            raise ValueError("Load a student roster or cohort before pushing.")
        saved_cfg = load_local_portal_config(self._portal_config_path())
        domain = str(body.get("school_domain") or saved_cfg.get("schoolDomain") or DEFAULT_SCHOOL_DOMAIN).strip()
        excluded_ids = body.get("excluded_ids") or []
        include_excluded = bool(body.get("include_excluded", False))
        include_choices = bool(body.get("include_choices", False))
        overwrite_choices = bool(body.get("overwrite_choices", False))

        cfg_res = None
        if body.get("config"):
            admin_emails = body.get("admin_emails") if "admin_emails" in body else body.get("adminEmails")
            cfg_res = push_portal_config(client, body["config"], admin_emails=admin_emails)

        roster_res = push_roster(
            client,
            students,
            excluded_ids=excluded_ids,
            domain=domain,
            include_excluded=include_excluded,
        )

        choices_res: dict[str, Any] | None = None
        if include_choices:
            all_subjects = (
                body.get("all_subjects")
                if "all_subjects" in body
                else body.get("allSubjects")
            )
            raw_offered = (
                body.get("offered_subjects")
                if "offered_subjects" in body
                else body.get("offeredSubjects")
            )
            if raw_offered is None and cfg_res and isinstance(cfg_res.get("config"), dict):
                raw_offered = cfg_res["config"].get("offeredSubjects")
            if raw_offered is None and isinstance(body.get("config"), dict):
                raw_offered = (
                    body["config"].get("offeredSubjects")
                    if "offeredSubjects" in body["config"]
                    else body["config"].get("offered_subjects")
                )
            if raw_offered is None:
                pub_doc = client.get_doc("config/public") or {}
                raw_offered = pub_doc.get("offeredSubjects")
            if raw_offered is None:
                raw_offered = (
                    [s for s in all_subjects if not is_default_zero_class_subject(s)]
                    if isinstance(all_subjects, list) and all_subjects
                    else list(DEFAULT_OFFERED_SUBJECTS)
                )
            offered = normalize_offered_subjects(raw_offered)
            choices_res = push_submissions_from_cohort(
                client,
                students,
                offered_subjects=offered,
                all_subjects=list(all_subjects) if isinstance(all_subjects, list) else None,
                excluded_ids=excluded_ids,
                domain=domain,
                overwrite_existing=overwrite_choices,
            )

        self._send_json(
            {
                **roster_res,
                "config_result": cfg_res,
                "choices_result": choices_res,
                "choices_pushed_count": choices_res["pushed_count"] if choices_res else 0,
                "choices_skipped_existing": choices_res["skipped_existing"] if choices_res else 0,
                "choices_skipped_invalid": choices_res["skipped_invalid"] if choices_res else 0,
            }
        )

    def _handle_portal_status(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        auto_seed_sample = body.get("auto_seed_sample", False) is True
        if isinstance(client, LocalPortalStore) and not client.is_initialized and auto_seed_sample:
            _seed_local_portal_sample(client)
        roster_students = body.get("students")
        res = fetch_submission_status(client, roster_students=roster_students)
        self._send_json(res)

    def _handle_portal_pull_stage1(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        save_backup = bool(body.get("save_backup", True))
        res = pull_stage1_submissions(
            client,
            subjects=body.get("subjects"),
            roster_students=body.get("students"),
            filename=body.get("filename"),
            backup_dir=self._portal_backups_dir() if save_backup else None,
        )
        raw_csv = base64.b64decode(res["backup_csv_base64"])
        backup_id = _store_portal_backup(res["backup_filename"], raw_csv)
        res["backup_download_url"] = f"/api/portal/backup-csv?id={backup_id}"
        self._send_json(res)

    def _extract_publish_roster_meta(self, body: dict[str, Any]) -> tuple[dict[str, str], str]:
        saved = load_local_portal_config(self._portal_config_path())
        school_domain = (
            str(
                body.get("school_domain")
                or body.get("schoolDomain")
                or saved.get("schoolDomain")
                or DEFAULT_SCHOOL_DOMAIN
            ).strip()
            or DEFAULT_SCHOOL_DOMAIN
        )
        email_map: dict[str, str] = {}
        if isinstance(body.get("emails"), dict):
            for k, v in body["emails"].items():
                ks = str(k or "").strip()
                vs = str(v or "").strip()
                if ks and vs and "@" in vs:
                    email_map[ks] = vs
        cohort_obj = body.get("cohort")
        if isinstance(cohort_obj, dict) and isinstance(cohort_obj.get("students"), list):
            for st in cohort_obj["students"]:
                sid = str(st.get("id_str") or st.get("id") or "").strip()
                em = str(st.get("email") or "").strip()
                if sid and em and "@" in em and sid not in email_map:
                    email_map[sid] = em
        return email_map, school_domain

    def _patch_optional_publish_config(
        self,
        client: FirestoreRestClient | LocalPortalStore,
        body: dict[str, Any],
    ) -> None:
        extra_deadline = body.get("stage2_deadline") if "stage2_deadline" in body else body.get("stage2Deadline")
        has_announce = "announcement" in body
        school_year = str(body.get("school_year") or body.get("schoolYear") or "").strip()
        has_ask_math = "ask_math_module" in body or "askMathModule" in body
        ext3 = body.get("external_3rd_options") if "external_3rd_options" in body else body.get("external3rdOptions")
        ext4 = body.get("external_4th_options") if "external_4th_options" in body else body.get("external4thOptions")
        if (
            extra_deadline is None
            and not has_announce
            and not school_year
            and not has_ask_math
            and ext3 is None
            and ext4 is None
        ):
            return
        cur_cfg = client.get_doc("config/public") or {}
        if cycle.is_cycle(cur_cfg):
            if has_announce:
                cur_cfg["announcement"] = str(body.get("announcement") or "").strip()[:600]
                cur_cfg["announcementPhase"] = cur_cfg["stage"]
                client.patch_doc("config/public", sanitize_public_config_doc(cur_cfg))
            return
        if extra_deadline is not None:
            cur_cfg["stage2Deadline"] = extra_deadline or None
        if has_announce:
            cur_cfg["announcement"] = str(body.get("announcement") or "").strip()[:600]
        if school_year:
            cur_cfg["schoolYear"] = school_year
        if has_ask_math:
            raw_am = body.get("ask_math_module") if "ask_math_module" in body else body.get("askMathModule")
            cur_cfg["askMathModule"] = bool(raw_am)
        if isinstance(ext3, list):
            cur_cfg["external3rdOptions"] = ext3
        if isinstance(ext4, list):
            cur_cfg["external4thOptions"] = ext4
        client.patch_doc("config/public", sanitize_public_config_doc(cur_cfg))

    def _handle_portal_publish_round1(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        scenario = body.get("scenario")
        if not scenario and isinstance(body.get("baseline"), dict):
            bl = body["baseline"]
            scenario = {
                **bl,
                "label": bl.get("scenario_label") or bl.get("filename") or "Round 1",
                "offered_subjects": bl.get("offered_subjects") or bl.get("subjects") or [],
            }
        if not scenario:
            raise ValueError("Solve Stage 1 and select a scenario before publishing Round 1 results.")
        flip_stage = body.get("flip_stage", "round1_published")
        email_map, school_domain = self._extract_publish_roster_meta(body)
        ensure_roster = bool(body.get("ensure_roster", True))
        res = publish_round1_results(
            client,
            scenario,
            flip_stage=flip_stage,
            ensure_roster=ensure_roster,
            email_map=email_map,
            school_domain=school_domain,
        )
        self._patch_optional_publish_config(client, body)
        self._send_json(res)

    def _handle_portal_pull_stage2(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        baseline = body.get("baseline")
        if not baseline:
            raise ValueError("Load a Round 1 baseline in Stage 2 before pulling appeals.")
        res = pull_stage2_appeals(client, baseline)
        self._send_json(res)

    def _handle_portal_publish_final(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        s2_result = body.get("stage2_result") or body.get("result")
        baseline_for_pub = body.get("baseline")
        if (baseline_for_pub or {}).get("roster_only"):
            raise ValueError("This file can be used for roster export only. Generate Final before publishing.")
        decisions = (s2_result or {}).get("appeal_audit") or []
        if int(body.get("queued_appeals") or 0) > len(decisions):
            raise ValueError("There are appeals in the queue. Generate Final before publishing.")
        expected = ((s2_result or {}).get("summary") or {}).get("total_appeals")
        if expected is not None and expected != len(decisions):
            raise ValueError("Some appeal decisions are missing. Generate Final before publishing.")
        if not s2_result:
            fallback_src = body.get("scenario") if isinstance(body.get("scenario"), dict) else (
                body.get("baseline") if isinstance(body.get("baseline"), dict) else None
            )
            if fallback_src and (fallback_src.get("students") or []):
                norm_students = [
                    {
                        **st,
                        "assignments": st.get("assignments") or st.get("round1_assignments") or [],
                    }
                    for st in fallback_src["students"]
                ]
                s2_result = {
                    "students": norm_students,
                    "subjects": fallback_src.get("offered_subjects") or fallback_src.get("subjects") or [],
                    "appeal_audit": [],
                }
                if baseline_for_pub is None:
                    baseline_for_pub = fallback_src
        if not s2_result:
            raise ValueError("Run Stage 2 appeal optimization before publishing final results.")
        check_portal_appeal_decisions(client, baseline_for_pub, decisions)
        flip_stage = body.get("flip_stage", "final_published")
        email_map, school_domain = self._extract_publish_roster_meta(body)
        ensure_roster = bool(body.get("ensure_roster", True))
        res = publish_final_results(
            client,
            s2_result,
            baseline=baseline_for_pub,
            flip_stage=flip_stage,
            ensure_roster=ensure_roster,
            email_map=email_map,
            school_domain=school_domain,
        )
        self._patch_optional_publish_config(client, body)
        self._send_json(res)

    def _handle_portal_audit_logs(self) -> None:
        body = self._read_json_body()
        client = self._resolve_portal_client(body)
        limit = max(1, min(200, int(body.get("limit") or 40)))
        logs = client.list_docs("auditLogs")
        logs.sort(key=lambda x: str(x.get("createdAt") or ""), reverse=True)
        self._send_json({"ok": True, "logs": logs[:limit], "total": len(logs)})

    def _handle_portal_seed_simulator_demo(self) -> None:
        """Offline testing helper: simulate sample Stage 1 submissions or Stage 2 appeals."""
        body = self._read_json_body()
        store = self._portal_store()
        kind = str(body.get("kind") or "stage1").strip().lower()
        if kind == "stage1":
            students = body.get("students")
            subjects_cfg = body.get("subjects_config") if "subjects_config" in body else body.get("subjectsConfig")
            all_subjects = body.get("all_subjects") if "all_subjects" in body else body.get("allSubjects")
            subjects = (
                derive_offered_subjects(subjects_cfg)
                if isinstance(subjects_cfg, list) and len(subjects_cfg) > 0
                else body.get("subjects")
            )
            if not students:
                sample = load_sample_cohort(include_order=False)
                students = sample["cohort"]["students"]
                if not all_subjects:
                    all_subjects = list(sample["cohort"]["subjects"])
                if subjects is None:
                    subjects = _default_sample_offered_subjects(sample["cohort"])
            elif subjects is None:
                if isinstance(all_subjects, list) and all_subjects:
                    subjects = [s for s in all_subjects if not is_default_zero_class_subject(s)]
                else:
                    subjects = list(
                        (store.get_doc("config/public") or {}).get("offeredSubjects")
                        or DEFAULT_OFFERED_SUBJECTS
                    )
            offered = normalize_offered_subjects(subjects)
            if not offered:
                raise ValueError("At least one offered subject (max classes > 0) is required to seed choices.")
            source_subjects = normalize_offered_subjects(all_subjects) if all_subjects else offered
            count_ratio = float(body.get("ratio", 0.85))
            count_ratio = max(0.05, min(1.0, count_ratio))

            push_portal_config(
                store,
                {
                    "schoolYear": str(body.get("schoolYear") or "2026-2027"),
                    "offeredSubjects": offered,
                    "external3rdOptions": list(DEFAULT_EXTERNAL_3RD_OPTIONS),
                    "external4thOptions": list(DEFAULT_EXTERNAL_4TH_OPTIONS),
                    "askMathModule": True,
                    "stage": "stage1_open",
                    "announcement": "",
                },
            )
            push_roster(store, students, domain=DEFAULT_SCHOOL_DOMAIN)
            active = [s for s in students if not s.get("excluded")]
            n_submit = max(1, int(round(len(active) * count_ratio)))
            math_cycle = ["", "M1", "M2", "M1>M2", "M2>M1"]
            for idx, st in enumerate(active[:n_submit]):
                raw_ranks = [int(r) for r in st["ranks"]]
                if len(raw_ranks) != len(offered):
                    remapped = remap_ranks_for_offered_subjects(raw_ranks, source_subjects, offered)
                    if remapped is None:
                        continue
                    raw_ranks = remapped
                ext3 = st["external_3rd"][0] if st.get("external_3rd") else ""
                ext4 = st["external_4th"][0] if st.get("external_4th") else ""
                raw_st_math = str(st.get("math_module_choice") or st.get("math_module") or "").strip()
                math_choice = raw_st_math if raw_st_math in math_cycle else math_cycle[idx % len(math_cycle)]
                store.student_submit_stage1(
                    st["id_str"],
                    {
                        "ranks": raw_ranks,
                        "mathModule": math_choice,
                        "external3rd": ext3,
                        "external4th": ext4,
                        "parentDiscussed": True,
                    },
                )
            self._send_json(fetch_submission_status(store))
        elif kind == "stage2":
            baseline = body.get("baseline")
            if baseline:
                from allocator.sample_data import generate_sample_appeals_for_baseline

                sample_appeals = generate_sample_appeals_for_baseline(baseline)
                cur_cfg = store.get_doc("config/public") or {
                    "schoolYear": "2026-2027",
                    "offeredSubjects": list(baseline.get("subjects") or []),
                }
                cur_cfg["offeredSubjects"] = list(baseline.get("subjects") or cur_cfg.get("offeredSubjects") or [])
                cur_cfg["stage"] = "stage2_open"
                push_portal_config(store, cur_cfg)
                if not store.list_docs("students"):
                    push_roster(store, baseline["students"], domain=DEFAULT_SCHOOL_DOMAIN)
                if not store.list_docs("results"):
                    items = [
                        (f"results/{sanitize_result_doc(st, is_final=False)['studentId']}", sanitize_result_doc(st, is_final=False))
                        for st in baseline["students"]
                    ]
                    store.batch_write_docs(items)
            else:
                _seed_local_portal_sample(store, include_results=True)
                s2_sample = load_sample_stage2_appeals()
                sample_appeals = s2_sample["appeals"]
                cur_cfg = store.get_doc("config/public") or {}
                cur_cfg["stage"] = "stage2_open"
                cur_cfg["offeredSubjects"] = list(s2_sample["baseline"]["subjects"])
                push_portal_config(store, cur_cfg)

            created = 0
            for ap in sample_appeals:
                try:
                    store.student_submit_appeal(
                        ap["student_id"],
                        {
                            "dropSubject": ap["drop_subject"],
                            "addSubject": ap["add_subject"],
                            "backupAdd": ap.get("backup_add"),
                            "dropSubject2": ap.get("drop_subject_2"),
                            "addSubject2": ap.get("add_subject_2"),
                            "mathAppeal": ap.get("math_appeal") or "",
                            "note": str(ap.get("note") or "").strip() or "Sample appeal justification",
                            "parentDiscussed": True,
                        },
                    )
                    created += 1
                except (PermissionError, ValueError):
                    continue
            self._send_json({"ok": True, "seeded_appeals": created, "status": fetch_submission_status(store)})
        else:
            raise ValueError("Expected kind='stage1' or kind='stage2'.")

    def _handle_student_portal_stage(self) -> None:
        body = self._read_json_body()
        stage = str(body.get("stage") or "").strip()
        if stage not in VALID_PORTAL_STAGES:
            raise ValueError(f"Invalid stage '{stage}'.")
        store = self._portal_store()
        cfg = store.get_doc("config/public") or {}
        cfg["stage"] = stage
        clean = sanitize_public_config_doc(cfg)
        cycle.prepare_phase(store, clean)
        saved = store.patch_doc("config/public", clean)
        self._send_json({"ok": True, "config": strip_for_json(saved)})

    def _handle_student_portal_submit_stage1(self) -> None:
        body = self._read_json_body()
        store = self._portal_store()
        sid = str(body.get("student_id") or body.get("studentId") or "").strip()
        email = body.get("email")
        doc = store.student_submit_stage1(sid, body, email=str(email) if email else None)
        self._send_json({"ok": True, "submission": doc})

    def _handle_student_portal_submit_appeal(self) -> None:
        body = self._read_json_body()
        store = self._portal_store()
        sid = str(body.get("student_id") or body.get("studentId") or "").strip()
        email = body.get("email")
        doc = store.student_submit_appeal(sid, body, email=str(email) if email else None)
        self._send_json({"ok": True, "appeal": doc})

    def _handle_student_portal_withdraw_appeal(self) -> None:
        body = self._read_json_body()
        store = self._portal_store()
        sid = str(body.get("student_id") or body.get("studentId") or "").strip()
        email = body.get("email")
        deleted = store.student_withdraw_appeal(sid, email=str(email) if email else None)
        self._send_json({"ok": True, "withdrawn": deleted})

    def _handle_student_portal_reset_sample(self) -> None:
        body = self._read_json_body()
        store = self._portal_store()
        store.reset()
        if body.get("seed_sample", False) is True:
            raw_offered = body.get("offeredSubjects") if "offeredSubjects" in body else body.get("offered_subjects")
            offered_override = normalize_offered_subjects(raw_offered) if isinstance(raw_offered, list) else None
            _seed_local_portal_sample(
                store,
                include_results=bool(body.get("include_results", False)),
                include_final=bool(body.get("include_final", False)),
                offered_subjects=offered_override,
            )
        self._send_json({"ok": True, "status": fetch_submission_status(store)})


def create_server(
    host: str = "127.0.0.1",
    port: int = 8765,
    quiet: bool = False,
    *,
    portal_config_path: Path | None = None,
    portal_backups_dir: Path | None = None,
    local_portal: LocalPortalStore | None = None,
) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer((host, port), SubjectAllocatorHandler)
    srv.quiet = quiet  # type: ignore[attr-defined]
    if portal_config_path is not None:
        srv.portal_config_path = portal_config_path  # type: ignore[attr-defined]
    if portal_backups_dir is not None:
        srv.portal_backups_dir = portal_backups_dir  # type: ignore[attr-defined]
    if local_portal is not None:
        srv.local_portal = local_portal  # type: ignore[attr-defined]
    return srv


def _find_free_port(host: str, preferred: int) -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        try:
            s.bind((host, preferred))
            return preferred
        except OSError:
            s.bind((host, 0))
            return int(s.getsockname()[1])


def main(argv: list[str] | None = None) -> None:
    parser = argparse.ArgumentParser(description="Subject Allocator Web App")
    parser.add_argument("--host", default="127.0.0.1", help="Bind host (default: 127.0.0.1)")
    parser.add_argument("--port", type=int, default=8765, help="Bind port (default: 8765)")
    parser.add_argument("--no-browser", action="store_true", help="Do not open a browser automatically")
    parser.add_argument("--quiet", action="store_true", help="Suppress HTTP request log lines")
    args = parser.parse_args(argv)

    port = _find_free_port(args.host, args.port) if args.port != 0 else 0
    server = create_server(args.host, port, quiet=args.quiet)
    actual_port = server.server_address[1]
    url = f"http://{args.host}:{actual_port}"
    print(f"Subject Allocator running at {url}", flush=True)
    print("Press Ctrl+C to stop.", flush=True)

    if not args.no_browser:
        threading.Timer(0.6, lambda: webbrowser.open(url)).start()

    try:
        server.serve_forever()
    except KeyboardInterrupt:
        print("\nShutting down Subject Allocator.", flush=True)
    finally:
        server.server_close()


if __name__ == "__main__":
    main()
