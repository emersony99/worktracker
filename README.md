# hourly

**Track your work by the hour — and bill it with proof.**

<p>
  <img alt="platform: macOS" src="https://img.shields.io/badge/platform-macOS-black">
  <img alt="python: 3.10+" src="https://img.shields.io/badge/python-3.10%2B-blue">
  <img alt="license: MIT" src="https://img.shields.io/badge/license-MIT-green">
  <img alt="tests: 266 passing" src="https://img.shields.io/badge/tests-266%20passing-brightgreen">
  <img alt="dependencies: 1" src="https://img.shields.io/badge/runtime%20deps-flask%20only-lightgrey">
</p>

<!-- DEMO — the dimmed teaser and CTA are baked into the GIF so they render
     consistently on GitHub. The whole image opens the full interactive demo. -->
<p align="center">
  <a href="https://emersonzyu.ca/hourly" title="Watch the full hourly demo">
    <img src="docs/hourly-demo.gif" alt="hourly demo teaser — click to view the demo" width="600">
  </a>
</p>
<p align="center">
  <b><a href="https://emersonzyu.ca/hourly">Watch the full interactive demo →</a></b>
</p>

A private, low-power macOS work tracker — automatic, metadata-only, local-only.
It runs quietly in the background, records which app/site is in focus, and shows
**where your time goes by app and category**, **how many hours you worked each
day**, and — for contractors — **billable hours ready to invoice**.

Everything stays in one local SQLite file. No account, no cloud, no telemetry.
An optional one-paste LLM step configures your categories in seconds, and an
on-device classifier (≈100 KB, no dependencies) learns what's productive for
_you_.

Module contracts are documented in `INTERFACES.md`.

## What you get

| | |
|---|---|
| 🖥️ **A real Mac app** | `tracker app`, or build a double-clickable `hourly.app`. Native chromeless window, no browser tab, no localhost URL to remember. |
| 📊 **Automatic tracking** | Event-driven capture of the foreground app, window title, and browser domain. No timers to start, no buttons to press. |
| 🗂️ **Categories** | Time bucketed into Coding / Comms / Focus / Meetings / Design / Browsing / Distraction, with work vs. non-work totals. |
| 🤖 **On-device classifier** | A ≈100 KB logistic model (pure stdlib) learns from your labelled history and generalizes to sites no rule mentions — retrains daily, never guesses when unsure. |
| ✨ **One-paste setup** | Copy a summary of your own activity into any LLM, paste the JSON back, done. No API key, no network calls from the app. |
| 🎯 **Calibrate** | A guided pass that asks about your biggest blocks of unexplained time, largest first. |
| 🧾 **Billing** | Billable-hours timesheet for remote/contract work, grouped into clock-in/out sessions, with rounding, an hourly rate, and invoice CSV export. |
| 🔒 **Private by design** | Metadata only — no screenshots, keystrokes, or document contents. One local SQLite file. Dashboard binds to `127.0.0.1`. |

## Architecture

```
daemon (event-driven) → segments (SQLite, WAL) → categorize → aggregate
        ↑ NSWorkspace app-switch + idle + backstop timer        ↓
   mac sensors (frontmost / window title / browser URL / idle)  menubar + dashboard + report
```

- **Capture is metadata-only**: app name, window title, domain. No screenshots,
  no keystrokes, no document contents. Everything stays in one local SQLite file.

## Install

**One command (macOS)** — creates a venv, installs deps, seeds the database, and
starts tracking at login:

```bash
./setup.sh
```

**Or as a package:**

```bash
python3 -m pip install "hourly[mac] @ git+https://github.com/emersony99/hourly.git"
tracker init
```

On Linux/CI, omit `[mac]` to install the dashboard and testable core only.
Both methods give you the `tracker` command. First run prompts for **Accessibility**
(window titles) and **Automation** (browser URL) in System Settings → Privacy &
Security; app + category time works without either.

## Quick start

```bash
tracker init                  # create and seed the database
tracker start                 # run the collector (or ./launchd/install.sh for login start)
tracker app                   # open the dashboard in a native macOS window
tracker dashboard             # or serve it to a browser at http://127.0.0.1:5037
tracker status                # today's totals and setup state
```

## Desktop app

`tracker app` runs the same dashboard in a real macOS window — no browser, no
URL to type. The title bar is hidden and the traffic lights sit directly over
the page. It serves on `127.0.0.1` exactly as before; the window is a WKWebView
pointed at it, and links to anywhere else open in your default browser.

To get a double-clickable `hourly.app`:

```bash
./build_app.sh                # -> dist/hourly.app
open dist/hourly.app
```

The bundle is a plain directory with an `Info.plist` and a launcher script —
no py2app, no PyInstaller, no new build tooling. It runs the Python in your
project's `.venv`, so keep the project around; you can move `hourly.app` itself
anywhere, including `/Applications`.

> **If the app dies instantly on launch**, check `open --stderr /tmp/h.log
> dist/hourly.app` for `Operation not permitted` reading `.venv/pyvenv.cfg`.
> That is macOS TCC, not a bug: a bundle whose project lives in `~/Desktop`,
> `~/Documents` or `~/Downloads` is denied access to those protected folders and
> is killed before it starts. Launching from a terminal hides this completely,
> because the app inherits the terminal's permission. **Move the project
> somewhere unprotected** (`~/hourly`, `~/src/hourly`) and rebuild. Granting the
> app Files and Folders access in System Settings → Privacy & Security can also
> work, but is unreliable for an ad-hoc-signed bundle.

## Onboarding: teach it your tools in one round trip

The shipped keyword lists don't know your stack, so a new install classifies a
lot of time as "Miscellaneous". Rather than making you write rules, hourly
hands you a prompt describing your own activity, you paste it into whatever LLM
you already use, and you paste the answer back:

```bash
tracker onboard prompt --copy          # summary of your apps/sites → clipboard
#   ... paste into ChatGPT / Claude / any model, copy its reply ...
tracker onboard apply                  # paste the reply, Ctrl-D
```

Or do the same thing in the dashboard with the **Set up** button, which shows
the prompt, takes the reply, and applies it in place.

**The app makes no network calls.** You carry the text both ways, which is why
this works with any model and needs no API key. The prompt contains only
aggregates — app names, domains, and time totals. Window titles are excluded by
default because they are the most revealing thing the tracker stores; add
`--include-titles` to trade privacy for better suggestions. You see the exact
text before you send it anywhere.

Preview without writing anything:

```bash
tracker onboard apply reply.txt --dry-run
```

## Refining it

Three mechanisms, in increasing order of authority — later ones always win:

| | what it is | when |
|---|---|---|
| **Detector** | on-device classifier (~100KB, no dependencies) that learns from your labelled history and generalizes to sites no rule mentions | automatic, retrains daily |
| **Onboard** | the LLM round trip above | once, at setup |
| **Calibrate** | dashboard button: answers questions about your biggest blocks of unexplained time, largest first | when you want a nudge |
| **Corrections** | marking a single app or site productive/distracting | anytime |

The detector fills in only what rules leave unexplained, and only when
confident — uncertain time stays "Uncategorized" rather than being guessed at.

```bash
tracker train                 # force a retrain now
tracker rules list            # inspect every rule and where it came from
```

## Billing (remote / contract work)

If you invoice by the hour, the **Billing** tab (and `tracker bill`) turns your
tracked time into a timesheet you can hand a client. It counts only active time
in your *work* categories, groups it into clock-in/clock-out sessions, and
multiplies by your rate:

```bash
tracker bill --days 7                       # this week's billable hours
tracker bill --days 14 --rate 85 --round 15 # 2 weeks, $85/hr, rounded to 15 min
tracker bill --days 30 --out invoice.csv    # invoice-ready CSV
```

In the dashboard, open **Billing**, set your hourly rate and rounding once
(**Save rate**), and export the CSV per period. Sessions merge gaps shorter
than `session_gap_min` (default 5 min) so a quick coffee doesn't fragment your
day, but that gap time is **not** billed — the total is the conservative number
you can defend to a client. Idle time, breaks, and non-work categories are
never billed.

The billed figure is only as good as your categories and idle detection, so run
onboarding/calibration first, and make sure work vs. non-work is set correctly
in your rules.

## Your data

```bash
tracker export out.csv --format csv
tracker wipe                  # delete recorded activity, keep your rules
```

Everything lives in one SQLite file at `~/.worktracker/worktracker.db`. Capture
is metadata-only: app name, window title, domain. No screenshots, no keystrokes,
no document contents. The dashboard binds to 127.0.0.1 only.

## Configure

Edit `~/.worktracker/config.json` (see `worktracker/config.py` for defaults):
`idle_threshold_s` (120), `backstop_interval_s` (8), `daily_goal_hours` (6.0),
`dashboard_port` (5037), `capture_url` ("domain" | "full" | "off"),
`excluded_bundles`.

## Test

```bash
PYTHONPATH=. python3 -m pytest -q        # 266 passing on Linux/CI (frameworks mocked)
```

Pure-logic modules (segmenter, categorize, aggregate, stats, db, privacy) are
fully tested. macOS-bound modules import on any OS and degrade gracefully; their
framework paths need on-Mac validation — and run `tools/power_audit.sh` on your
Mac to confirm the daemon's CPU/energy footprint.

## Status

MVP complete: all modules built and integrated (`tests/test_integration.py`
exercises the full pipeline). Remaining: on-Mac validation of the live sensors,
run loop, menu bar, and power audit. Phase 2 ideas (focus score, AI
auto-categorization, reminders) are in the development plan.
