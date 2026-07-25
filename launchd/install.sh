#!/usr/bin/env bash
#
# Install the Work Tracker LaunchAgent so the daemon starts at login.
#
# Copies com.worktracker.agent.plist into ~/Library/LaunchAgents/ and loads it
# with the modern launchctl(1) domain syntax:
#   launchctl bootstrap gui/$UID <plist>   (load + RunAtLoad)
# See docs/doc.md §5 (launchd in ~/Library/LaunchAgents/ for auto-start).
set -euo pipefail

LABEL="com.worktracker.agent"
PLIST_NAME="${LABEL}.plist"

# Directory this script lives in, so it works regardless of caller cwd.
SCRIPT_DIR="$(cd "$(dirname "${BASH_SOURCE[0]}")" && pwd)"
SRC_PLIST="${SCRIPT_DIR}/${PLIST_NAME}"

LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
DEST_PLIST="${LAUNCH_AGENTS_DIR}/${PLIST_NAME}"

# Log/data directory referenced by the plist's StandardOut/ErrorPath.
mkdir -p "${HOME}/.worktracker"
mkdir -p "${LAUNCH_AGENTS_DIR}"

# Copy the plist into the per-user LaunchAgents directory.
cp "${SRC_PLIST}" "${DEST_PLIST}"

# If a previous instance is loaded, tear it down first so bootstrap succeeds.
if launchctl print "gui/${UID}/${LABEL}" >/dev/null 2>&1; then
    launchctl bootout "gui/${UID}/${LABEL}" 2>/dev/null || true
fi

# Load the agent into the user's GUI domain (honours RunAtLoad).
launchctl bootstrap "gui/${UID}" "${DEST_PLIST}"

# Bump it to the front of the queue so it starts now.
launchctl kickstart -k "gui/${UID}/${LABEL}" 2>/dev/null || true

echo "Installed ${LABEL} -> ${DEST_PLIST}"
echo "Logs: ${HOME}/.worktracker/agent.out.log, ${HOME}/.worktracker/agent.err.log"
