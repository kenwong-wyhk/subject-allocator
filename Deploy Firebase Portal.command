#!/bin/bash
# macOS double-click launcher to deploy the Firebase Student Portal.
set -euo pipefail
SCRIPT_DIR="$(cd "$(dirname "$0")" && pwd)"
exec "$SCRIPT_DIR/firebase/deploy_firebase.command"
