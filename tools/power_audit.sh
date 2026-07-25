#!/usr/bin/env bash
# worktracker power & footprint audit (Task 20) — RUN ON YOUR MAC.
#
# Samples the running daemon's CPU% and memory over a window and prints
# pass/fail against targets. For true energy impact, also run the powermetrics
# line printed at the end (needs sudo).
#
# Usage:  ./tools/power_audit.sh [duration_seconds]   (default 60)
set -euo pipefail

DURATION="${1:-60}"
INTERVAL=5
SAMPLES=$(( DURATION / INTERVAL ))
[ "$SAMPLES" -lt 1 ] && SAMPLES=1

echo "worktracker power audit — sampling every ${INTERVAL}s for ${DURATION}s"

PID="$(pgrep -f 'worktracker.daemon' | head -1 || true)"
if [ -z "${PID}" ]; then
  echo "✗ daemon not running. Start it with:  python3 -m worktracker.daemon"
  echo "  (or load the LaunchAgent: ./launchd/install.sh)"
  exit 1
fi
echo "daemon pid: ${PID}"

sum=0
for i in $(seq 1 "${SAMPLES}"); do
  cpu="$(ps -p "${PID}" -o %cpu= | tr -d ' ')"
  [ -z "${cpu}" ] && { echo "  daemon exited during sampling"; break; }
  printf '  t=%3ss  cpu=%s%%\n' "$(( i * INTERVAL ))" "${cpu}"
  sum="$(awk -v a="${sum}" -v b="${cpu}" 'BEGIN{print a+b}')"
  sleep "${INTERVAL}"
done

avg="$(awk -v s="${sum}" -v n="${SAMPLES}" 'BEGIN{printf "%.2f", s/n}')"
rss_kb="$(ps -p "${PID}" -o rss= | tr -d ' ' || echo 0)"
rss_mb="$(awk -v k="${rss_kb}" 'BEGIN{printf "%.1f", k/1024}')"

echo "----------------------------------------"
echo "average CPU: ${avg}%   |   RSS: ${rss_mb} MB"

# Targets (idle machine): event-driven design should sit near zero.
awk -v c="${avg}" 'BEGIN{ exit !(c < 1.0) }' \
  && echo "✓ CPU target met (< 1% idle avg)" \
  || echo "✗ CPU above 1% idle avg — raise backstop_interval_s / check the run loop isn't busy-spinning"
awk -v m="${rss_mb}" 'BEGIN{ exit !(m < 60.0) }' \
  && echo "✓ memory target met (< 60 MB)" \
  || echo "✗ RSS above 60 MB — investigate retained objects"

echo "----------------------------------------"
echo "Energy impact (run separately, needs sudo):"
echo "  sudo powermetrics --samplers tasks -n 1 | grep -i -A1 worktracker"
echo "Also check Activity Monitor → Energy tab → 'Energy Impact' for python (worktracker.daemon)."
