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

from allocator.exporter import (
    build_comparison_csv_bytes,
    build_csv_zip_bytes,
    build_rosters_csv_bytes,
    build_students_csv_bytes,
    build_xlsx_bytes,
)
from allocator.parsers import parse_allocation_order, parse_student_choices
from allocator.sample_data import load_sample_cohort
from allocator.solver import solve_scenarios

APP_DIR = Path(__file__).resolve().parent
STATIC_DIR = APP_DIR / "static"

# Thread-safe LRU cache of recent solve runs so GET download links work cleanly
_RUN_CACHE_LOCK = threading.Lock()
_RUN_CACHE: OrderedDict[str, dict[str, Any]] = OrderedDict()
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
            elif path == "/api/solve":
                self._handle_solve()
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

    def _handle_solve(self) -> None:
        body = self._read_json_body()
        students = body.get("students") or []
        subjects = body.get("subjects") or []
        config = body.get("config") or {}
        order_data = body.get("order")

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
