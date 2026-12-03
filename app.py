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

from allocator.appeals import AppealConflictError, solve_appeals
from allocator.exporter import (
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
)
from allocator.parsers import (
    attach_choices_to_baseline,
    attach_order_to_baseline,
    baseline_from_stage1_scenario,
    parse_allocation_order,
    parse_appeals,
    parse_f4_repeaters,
    parse_round1_result,
    parse_student_choices,
    validate_appeals,
)
from allocator.sample_data import load_sample_cohort, load_sample_stage2_appeals
from allocator.solver import solve_scenarios

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

# Thread-safe LRU cache of recent solve runs so GET download links work cleanly
_RUN_CACHE_LOCK = threading.Lock()
_RUN_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_STAGE2_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
_MAX_CACHED_RUNS = 12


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

    def _serve_static(self, rel_path: str) -> None:
        if not rel_path or rel_path == "/":
            target = STATIC_DIR / "index.html"
        else:
            clean = rel_path.lstrip("/")
            if clean.startswith("static/"):
                clean = clean[len("static/") :]
            target = (STATIC_DIR / clean).resolve()
            if not str(target).startswith(str(STATIC_DIR.resolve())) or not target.is_file():
                self._send_json({"error": "File not found."}, status=HTTPStatus.NOT_FOUND)
                return

        mime, _ = mimetypes.guess_type(str(target))
        if target.suffix == ".css":
            mime = "text/css; charset=utf-8"
        elif target.suffix == ".js":
            mime = "application/javascript; charset=utf-8"
        elif target.suffix == ".html":
            mime = "text/html; charset=utf-8"
        elif target.suffix == ".svg":
            mime = "image/svg+xml"
        elif not mime:
            mime = "application/octet-stream"

        self._send_bytes(target.read_bytes(), mime)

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
            if path == "/api/parse":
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
            elif path in ("/api/export/xlsx", "/api/export/csv", "/api/export/zip"):
                body = self._read_json_body()
                if "run_id" in body and body["run_id"]:
                    cached = _get_run(str(body["run_id"]))
                    if cached is None:
                        raise ValueError("Run expired or not found.")
                    self._dispatch_export(
                        path,
                        cached,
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
                    payload = {"subjects": subjects, "scenarios": all_scenarios}
                    self._dispatch_export(
                        path,
                        payload,
                        str(scenario.get("slug", "")),
                        str(body.get("kind", "students")),
                    )
            else:
                self._send_json({"error": f"Unknown endpoint: {path}"}, status=HTTPStatus.NOT_FOUND)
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

        raw: bytes | None = None
        if body.get("content_base64"):
            raw = base64.b64decode(body["content_base64"])
        elif body.get("text"):
            raw = str(body["text"]).encode("utf-8")

        result = parse_allocation_order(
            data=raw,
            filename=filename,
            students=students,
            subjects=subjects,
            format_hint=format_hint,
            value_type=value_type,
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
        order_data = body.get("order")
        if "excluded_ids" in body and "excluded_ids" not in config:
            config["excluded_ids"] = body["excluded_ids"]
        if "excluded_reasons" in body and "excluded_reasons" not in config:
            config["excluded_reasons"] = body["excluded_reasons"]
        if "f4_repeaters" in body and "f4_repeaters" not in config:
            config["f4_repeaters"] = body["f4_repeaters"]

        result = solve_scenarios(
            students=students,
            subjects=subjects,
            config=config,
            order_data=order_data,
        )
        run_id = _store_run(result)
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
                filename=f"Subject_Allocation_{safe_slug}.xlsx",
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
        raw: bytes | None = None
        if format_hint != "blank":
            if body.get("content_base64"):
                raw = base64.b64decode(body["content_base64"])
            elif body.get("text"):
                raw = str(body["text"]).encode("utf-8")
        order_info = parse_allocation_order(
            data=raw,
            filename=filename,
            students=baseline["students"],
            subjects=baseline["subjects"],
            format_hint=format_hint,
            value_type=value_type,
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
        appeals = body.get("appeals") or []
        block_swap_mode = str(body.get("block_swap_mode") or "allow_block_swaps")
        appeal_priority_mode = str(body.get("appeal_priority_mode") or "max_appeals")
        class_caps_override = body.get("class_caps_override")
        result = solve_appeals(
            baseline=baseline,
            appeals=appeals,
            block_swap_mode=block_swap_mode,
            appeal_priority_mode=appeal_priority_mode,
            class_caps_override=class_caps_override,
        )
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
                filename=f"Stage2_Appeals_{tag}.xlsx",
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


def create_server(host: str = "127.0.0.1", port: int = 8765, quiet: bool = False) -> ThreadingHTTPServer:
    """Create a configured ThreadingHTTPServer instance."""
    ThreadingHTTPServer.allow_reuse_address = True
    srv = ThreadingHTTPServer((host, port), SubjectAllocatorHandler)
    srv.quiet = quiet  # type: ignore[attr-defined]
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
