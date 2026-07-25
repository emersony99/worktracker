#!/usr/bin/env bash
#
# Uninstall the Work Tracker LaunchAgent.
#
# Unloads the agent with the modern launchctl(1) domain syntax:
#   launchctl bootout gui/$UID/<label>
# then removes the plist from ~/Library/LaunchAgents/.
# See docs/doc.md §5. Leaves ~/.worktracker/ (the user's data) untouched.
set -euo pipefail

LABEL="com.worktracker.agent"
PLIST_NAME="${LABEL}.plist"

LAUNCH_AGENTS_DIR="${HOME}/Library/LaunchAgents"
DEST_PLIST="${LAUNCH_AGENTS_DIR}/${PLIST_NAME}"

# Unload the agent if it is currently loaded. Tolerate "not loaded".
if launchctl print "gui/${UID}/${LABEL}" >/dev/null 2>&1; then
    launchctl bootout "gui/${UID}/${LABEL}" 2>/dev/null || true
fi

# Remove the installed plist.
if [ -f "${DEST_PLIST}" ]; then
    rm -f "${DEST_PLIST}"
    echo "Removed ${DEST_PLIST}"
else
    echo "No plist at ${DEST_PLIST}; nothing to remove."
fi

echo "Uninstalled ${LABEL}. Your data in ${HOME}/.worktracker/ was left intact."
