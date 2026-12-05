#!/bin/bash
# macOS double-click helper to deploy Firebase Hosting + Firestore Security Rules.
set -euo pipefail

FIREBASE_DIR="$(cd "$(dirname "$0")" && pwd)"
ROOT_DIR="$(cd "$FIREBASE_DIR/.." && pwd)"
cd "$FIREBASE_DIR"

echo "========================================================"
echo "  Subject Allocator — Deploy Firebase Student Portal"
echo "  Option A (Zero Exam Marks Online)"
echo "========================================================"
echo

if ! command -v npx >/dev/null 2>&1; then
  echo "Error: Node.js / npx was not found."
  echo "Install Node.js LTS from https://nodejs.org/ and run this script again."
  read -r -p "Press Enter to close..." || true
  exit 1
fi

if [[ ! -f "$FIREBASE_DIR/public/firebase-config.js" ]]; then
  if [[ -f "$ROOT_DIR/.portal_config.json" ]]; then
    echo "Generating firebase/public/firebase-config.js from local .portal_config.json..."
    python3 - "$ROOT_DIR/.portal_config.json" "$FIREBASE_DIR" <<'PY'
import json, pathlib, sys
cfg_path = pathlib.Path(sys.argv[1])
fb_dir = pathlib.Path(sys.argv[2])
data = json.loads(cfg_path.read_text(encoding="utf-8"))
fb = data.get("firebaseConfig") or {}
domain = data.get("schoolDomain") or "wahyan.edu.hk"
if not fb.get("projectId"):
    raise SystemExit("No projectId found in .portal_config.json")
(fb_dir / "public" / "firebase-config.js").write_text(
    "// Auto-generated from .portal_config.json (gitignored).\n"
    f"window.__FIREBASE_CONFIG__ = {json.dumps(fb, indent=2)};\n"
    f"window.__PORTAL_SCHOOL_DOMAIN__ = {json.dumps(domain)};\n",
    encoding="utf-8",
)
(fb_dir / ".firebaserc").write_text(
    json.dumps({"projects": {"default": fb["projectId"]}}, indent=2) + "\n",
    encoding="utf-8",
)
print(f"Configured projectId: {fb['projectId']}")
PY
  else
    echo "Error: Missing firebase/public/firebase-config.js (and no .portal_config.json found)."
    echo "Follow FIREBASE_SETUP.md or save your firebaseConfig in Subject Allocator first."
    read -r -p "Press Enter to close..." || true
    exit 1
  fi
fi

PROJECT_ID=""
if [[ -f "$FIREBASE_DIR/.firebaserc" ]]; then
  echo "Using project from firebase/.firebaserc."
else
  read -r -p "Enter your Firebase Project ID (e.g. wyhk-electives-2026): " PROJECT_ID || true
  PROJECT_ID="${PROJECT_ID:-}"
fi

echo
echo "Step 1: Sign in to Firebase CLI if needed..."
npx --yes firebase-tools login

echo
echo "Step 2: Deploying Firestore Rules, Indexes, and Hosting..."
if [[ -n "$PROJECT_ID" ]]; then
  npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting --project "$PROJECT_ID"
else
  npx --yes firebase-tools deploy --only firestore:rules,firestore:indexes,hosting
fi

echo
echo "Deployment complete!"
read -r -p "Press Enter to close..." || true
