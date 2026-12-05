#!/usr/bin/env python3
"""Generate gitignored firebase/public/firebase-config.js and firebase/.firebaserc from .portal_config.json."""

from __future__ import annotations

import json
import pathlib
import sys


def sync_hosting_config(cfg_path: pathlib.Path, fb_dir: pathlib.Path) -> str:
    """Write Firebase Hosting config files from local .portal_config.json and return projectId."""
    try:
        data = json.loads(cfg_path.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError) as exc:
        raise SystemExit(f"Could not read {cfg_path}: {exc}") from exc

    if not isinstance(data, dict):
        raise SystemExit(f"Invalid config structure in {cfg_path}: expected a JSON object.")

    fb = data.get("firebaseConfig") or {}
    if not isinstance(fb, dict):
        raise SystemExit("Invalid firebaseConfig in .portal_config.json.")

    project_id = str(fb.get("projectId") or "").strip()
    if not project_id:
        raise SystemExit("No projectId found in .portal_config.json")

    raw_domain = str(data.get("schoolDomain") or "wahyan.edu.hk").strip().lower()
    domain = raw_domain or "wahyan.edu.hk"

    public_dir = fb_dir / "public"
    public_dir.mkdir(parents=True, exist_ok=True)
    with (public_dir / "firebase-config.js").open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(
            "// Auto-generated from .portal_config.json (gitignored).\n"
            f"window.__FIREBASE_CONFIG__ = {json.dumps(fb, indent=2)};\n"
            f"window.__PORTAL_SCHOOL_DOMAIN__ = {json.dumps(domain)};\n"
        )
    with (fb_dir / ".firebaserc").open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(json.dumps({"projects": {"default": project_id}}, indent=2) + "\n")

    return project_id


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        raise SystemExit("Usage: sync_hosting_config.py <portal_config.json> <firebase_dir>")
    project_id = sync_hosting_config(pathlib.Path(args[0]), pathlib.Path(args[1]))
    print(f"Configured projectId: {project_id}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
