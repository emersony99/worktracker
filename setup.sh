#!/usr/bin/env bash
# worktracker one-command installer (macOS). Idempotent — safe to re-run.
# Creates a venv, installs deps, seeds the DB, and installs a login LaunchAgent.
# No sudo required. Uninstall: ./launchd/uninstall.sh
set -euo pipefail

PROJECT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
VENV="$PROJECT_DIR/.venv"
PY="$VENV/bin/python3"
DATA="$HOME/.worktracker"
LABEL="com.worktracker.agent"
PLIST="$HOME/Library/LaunchAgents/$LABEL.plist"

echo "[1/6] selecting a Python >= 3.10..."
PYBIN=""
for cand in python3.13 python3.12 python3.11 python3.10 /usr/local/bin/python3 /opt/homebrew/bin/python3 python3.14 python3; do
  c="$(command -v "$cand" 2>/dev/null || true)"; { [ -z "$c" ] && [ -x "$cand" ]; } && c="$cand"
  [ -z "$c" ] && continue
  if "$c" -c 'import sys; raise SystemExit(0 if sys.version_info[:2] >= (3,10) else 1)' 2>/dev/null; then
    PYBIN="$c"; break
  fi
done
[ -z "$PYBIN" ] && { echo "ERROR: need Python >= 3.10 (the default python3 is too old). Install via 'brew install python' or python.org, then re-run."; exit 1; }
echo "  using $PYBIN ($("$PYBIN" --version 2>&1))"

echo "[2/6] creating virtualenv at .venv ..."
"$PYBIN" -m venv "$VENV"
"$PY" -m pip install --quiet --upgrade pip

echo "[3/6] installing dependencies (pyobjc, rumps, flask) — may take a couple minutes..."
"$PY" -m pip install --quiet \
  pyobjc-framework-Cocoa pyobjc-framework-Quartz pyobjc-framework-ApplicationServices \
  rumps flask
echo "  dependencies installed"

echo "[4/6] initializing database + seeding default categories..."
mkdir -p "$DATA"
( cd "$PROJECT_DIR" && "$PY" -c "from worktracker import db; from worktracker.categorize import defaults, productivity; c=db.connect(); db.init_db(c); defaults.seed_defaults(c); productivity.seed(c); print('  database ready: ~/.worktracker/worktracker.db')" )

echo "[5/6] installing LaunchAgent (auto-start at login, background priority)..."
mkdir -p "$HOME/Library/LaunchAgents"
cat > "$PLIST" <<PLISTEOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>$LABEL</string>
  <key>ProgramArguments</key>
  <array>
    <string>$PY</string>
    <string>-m</string>
    <string>worktracker.daemon</string>
  </array>
  <key>WorkingDirectory</key><string>$PROJECT_DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><dict><key>SuccessfulExit</key><false/></dict>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>ProcessType</key><string>Background</string>
  <key>LowPriorityIO</key><true/>
  <key>StandardOutPath</key><string>$DATA/agent.out.log</string>
  <key>StandardErrorPath</key><string>$DATA/agent.err.log</string>
</dict>
</plist>
PLISTEOF
launchctl bootout "gui/$(id -u)/$LABEL" 2>/dev/null || true
if launchctl bootstrap "gui/$(id -u)" "$PLIST" 2>/dev/null; then
  echo "  LaunchAgent bootstrapped"
elif launchctl load -w "$PLIST" 2>/dev/null; then
  echo "  LaunchAgent loaded (legacy loader)"
else
  echo "  NOTE: couldn't load now (run from a full login shell); it will auto-load at next login."
fi
launchctl kickstart -k "gui/$(id -u)/$LABEL" 2>/dev/null || true
echo "  LaunchAgent installed"

echo "[6/6] done."
echo ""
echo "================================================================"
echo " worktracker is installed and tracking now."
echo " App + category time works immediately (no permission needed)."
echo ""
echo " To enable the extras, grant these in System Settings ▸ Privacy"
echo " & Security (macOS requires you to toggle them yourself):"
echo "   • Accessibility → window titles"
echo "   • Automation    → active browser-tab URL"
echo ""
echo " Dashboard:  \"$PY\" \"$PROJECT_DIR/run_dashboard.py\"  → http://127.0.0.1:5037"
echo " Menu bar:   (cd \"$PROJECT_DIR\" && \"$PY\" -m worktracker.menubar)"
echo " Uninstall:  \"$PROJECT_DIR/launchd/uninstall.sh\""
echo "================================================================"
