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
    python3 "$FIREBASE_DIR/sync_hosting_config.py" "$ROOT_DIR/.portal_config.json" "$FIREBASE_DIR"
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
