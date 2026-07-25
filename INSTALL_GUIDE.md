# worktracker — Installation & User Guide

A private, low-power macOS work tracker. It runs in the background, records which
app/site is in focus (metadata only — no screenshots, no keystrokes), and shows
where your time goes by app and category plus how many hours you work each day.
Everything stays in one local SQLite file on your Mac.

---

## 1. Prerequisites

- **macOS** (Apple Silicon or Intel).
- **Python 3.10+**. Check with `python3 --version`. If missing: `xcode-select --install` (gives you python3) or install from python.org.
- ~2 min and a network connection (to download the Python packages once).

No admin password or `sudo` is required.

---

## 2. Install (one command)

The project lives at `~/Desktop/productivity/worktracker`. In Terminal:

```bash
cd ~/Desktop/productivity/worktracker
bash setup.sh
```

`setup.sh` is idempotent (safe to re-run). It will:

1. verify Python 3.10+,
2. create a virtualenv in `.venv/`,
3. install dependencies (`pyobjc`, `rumps`, `flask`),
4. create and seed the database at `~/.worktracker/worktracker.db`,
5. install a **LaunchAgent** so the tracker auto-starts at login (background priority),
6. start it immediately.

When it finishes you'll see an "installed and tracking now" banner.

---

## 3. Grant permissions (you must do this — macOS requires it)

**App and category tracking works the moment install finishes — no permission
needed.** Two optional extras need your approval, because macOS only lets *you*
grant them:

| Permission | Unlocks | Where |
|---|---|---|
| **Accessibility** | the focused **window title** | System Settings ▸ Privacy & Security ▸ Accessibility |
| **Automation** | the active **browser tab URL** | System Settings ▸ Privacy & Security ▸ Automation (prompt appears on first browser read) |

To grant Accessibility: open the pane above, click **+**, navigate to
`~/Desktop/productivity/worktracker/.venv/bin/` and add **python3**, then toggle it on.
(Background agents don't always pop the prompt automatically, so adding it
manually is the reliable route.) Restart the agent afterward:

```bash
launchctl kickstart -k gui/$(id -u)/com.worktracker.agent
```

If you skip these, the tracker still records app + category time perfectly — you
just won't get per-window titles or URLs.

---

## 4. Using it

### Menu bar (optional, foreground)
Shows today's worked time with Pause/Resume and Open Dashboard:
```bash
cd ~/Desktop/productivity/worktracker
.venv/bin/python3 -m worktracker.menubar
```

### Dashboard (app/category charts)
```bash
cd ~/Desktop/productivity/worktracker
.venv/bin/python3 run_dashboard.py
# then open http://127.0.0.1:5037  (localhost only)
```
You'll see hours-per-app (bar), category split (doughnut), and daily/weekly totals + streak.

### Categories & rules
```bash
cd ~/Desktop/productivity/worktracker
.venv/bin/python3 -m worktracker.categorize.rules_cli list
.venv/bin/python3 -m worktracker.categorize.rules_cli add --type app --pattern Xcode --category Coding
.venv/bin/python3 -m worktracker.categorize.rules_cli recategorize   # re-apply to history
```
Default categories: Coding, Comms, Browsing, Design, Meetings, Miscellaneous.

---

## 5. Configure

Edit `~/.worktracker/config.json` (created on first run), then restart the agent
(`launchctl kickstart -k gui/$(id -u)/com.worktracker.agent`):

| Key | Default | Meaning |
|---|---|---|
| `idle_threshold_s` | 120 | seconds of no input before you're "away" |
| `backstop_interval_s` | 8 | slow sampler interval (event-driven is primary) |
| `daily_goal_hours` | 6.0 | target for the streak/goal |
| `dashboard_port` | 5037 | localhost dashboard port |
| `capture_url` | "domain" | `domain` (host only) · `full` · `off` |
| `excluded_bundles` | [] | app bundle ids to never track |

---

## 6. Everyday life

- It runs automatically at login. Nothing to start.
- Check progress anytime via the dashboard or menu bar.
- Data lives only at `~/.worktracker/`. Export or wipe via `worktracker/privacy.py`.
- Verify it's healthy: `launchctl list | grep worktracker` and `tail ~/.worktracker/agent.err.log`.

---

## 7. Troubleshooting

- **Nothing tracked / agent not running:** `launchctl list | grep worktracker` (should show the label). Check `~/.worktracker/agent.err.log`. Re-run `bash setup.sh`.
- **No window titles:** grant Accessibility (§3) and kickstart the agent.
- **No browser URL:** approve the Automation prompt, or set `capture_url` to `domain`/`off` if you don't want URLs.
- **Dashboard won't open:** make sure you ran it with `.venv/bin/python3`; confirm the port isn't taken.
- **Check footprint:** `bash tools/power_audit.sh` (samples CPU/memory; targets <1% idle CPU, <60 MB).

---

## 8. Uninstall

```bash
cd ~/Desktop/productivity/worktracker
./launchd/uninstall.sh          # stops + removes the LaunchAgent (keeps your data)
rm -rf ~/.worktracker           # optional: delete all tracked data
rm -rf .venv                    # optional: remove the virtualenv
```

---

## 9. Privacy

Metadata only — app name, window title, domain. Never screenshots, keystrokes,
or document contents. No network calls except the dashboard serving localhost
and its Chart.js CDN tag. All data is local and yours.
