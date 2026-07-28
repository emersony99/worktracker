// hourly dashboard. Plain fetch against the Flask JSON API; hand-drawn
// SVG ribbon + CSS bars + a day×hour heatmap. No chart library.
// The one idea: activity is coloured by the hour of day it happened.

'use strict';

// --- time-of-day colour ramp (the signature) -------------------------------
// Muted anchors around the 24h clock: night indigo -> dawn rose -> morning
// blue -> midday sage-gold -> afternoon amber -> evening ember -> dusk plum.
const ANCHORS = [
  [0, [46, 58, 92]], [3, [52, 64, 106]], [6, [154, 110, 126]],
  [8, [185, 138, 90]], [10, [94, 138, 166]], [13, [169, 192, 180]],
  [16, [199, 160, 106]], [19, [176, 107, 98]], [21, [122, 94, 134]],
  [24, [46, 58, 92]],
];
function hourColor(h) {
  h = ((h % 24) + 24) % 24;
  for (let i = 0; i < ANCHORS.length - 1; i++) {
    const [h0, c0] = ANCHORS[i], [h1, c1] = ANCHORS[i + 1];
    if (h >= h0 && h <= h1) {
      const t = (h - h0) / (h1 - h0 || 1);
      return [0, 1, 2].map((k) => Math.round(c0[k] + (c1[k] - c0[k]) * t));
    }
  }
  return ANCHORS[0][1];
}
const rgb = (h, a) => {
  const [r, g, b] = hourColor(h);
  return a == null ? `rgb(${r},${g},${b})` : `rgba(${r},${g},${b},${a})`;
};

// --- formatting ------------------------------------------------------------
function fmtDur(sec) {
  sec = Math.round(sec || 0);
  if (sec < 60) return sec + 's';
  const m = Math.round(sec / 60);
  if (m < 60) return m + 'm';
  const h = Math.floor(m / 60), mm = m % 60;
  return mm ? `${h}h ${mm}m` : `${h}h`;
}
function clock(min) {
  if (min == null) return '—';
  const h = Math.floor(min / 60), m = Math.floor(min % 60);
  return String(h).padStart(2, '0') + ':' + String(m).padStart(2, '0');
}
const esc = (s) => String(s == null ? '' : s).replace(/[&<>"]/g,
  (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;' }[c]));

function todayStr() {
  const d = new Date();
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
    '-' + String(d.getDate()).padStart(2, '0');
}
function parseDate(s) { return new Date(s + 'T00:00:00'); }
function shiftDate(s, delta) {
  const d = parseDate(s); d.setDate(d.getDate() + delta);
  return d.getFullYear() + '-' + String(d.getMonth() + 1).padStart(2, '0') +
    '-' + String(d.getDate()).padStart(2, '0');
}
const fmtDay = (s) => parseDate(s).toLocaleDateString('en-US',
  { weekday: 'short', day: '2-digit', month: 'short' });

async function getJSON(url) {
  const r = await fetch(url);
  if (!r.ok) throw new Error(url + ' ' + r.status);
  return r.json();
}
const $ = (id) => document.getElementById(id);

// weighted-average hour per key from a day's segments (for bar colouring)
function domHour(segments, key) {
  const acc = {};
  for (const s of segments) {
    if (s.is_idle) continue;
    const w = s.end_min - s.start_min;
    const hr = (s.start_min + w / 2) / 60;
    acc[s[key]] = acc[s[key]] || [0, 0];
    acc[s[key]][0] += hr * w; acc[s[key]][1] += w;
  }
  const out = {};
  for (const k in acc) out[k] = acc[k][1] ? acc[k][0] / acc[k][1] : 12;
  return out;
}

function statCell(k, v, small, note) {
  return `<div class="stat"><div class="k">${k}</div>` +
    `<div class="v">${v}${small ? `<small>${small}</small>` : ''}</div>` +
    `${note ? `<div class="note">${esc(note)}</div>` : ''}</div>`;
}

// bar list: items = [{label, sec, hour|null}]. mono = uncoloured (--dim).
function renderBars(el, items, maxSec, opts = {}) {
  if (!items.length) { el.innerHTML = '<div class="empty">no activity</div>'; return; }
  const max = maxSec || Math.max(...items.map((i) => i.sec), 1);
  el.innerHTML = items.map((it) => {
    const color = it.hour == null ? 'var(--dim)' : rgb(it.hour);
    const dot = it.hour == null ? '' : `<span class="cdot" style="background:${color}"></span>`;
    return `<div class="bar"><div class="lbl">${dot}${esc(it.label)}</div>` +
      `<div class="amt">${fmtDur(it.sec)}</div>` +
      `<div class="track"><div class="fill" data-pct="${Math.max(2, it.sec / max * 100)}" ` +
      `style="width:0;background:${color}"></div></div></div>`;
  }).join('');
  requestAnimationFrame(() => el.querySelectorAll('.fill').forEach(
    (f) => { f.style.width = f.dataset.pct + '%'; }));
}

// per-day category -> apps map, for the hover breakdown
let DAY_CATS = [];
let DAY_CATAPPS = {};

// minimal animated donut: one thin arc per category (fixed category colour),
// each drawn in via stroke-dashoffset. Hovering a slice or legend row reveals
// that category's apps (see showCatApps).
function renderDonut(svg, legendEl, cats, productivePct) {
  const total = cats.reduce((s, c) => s + c.active_sec, 0);
  if (!total) {
    svg.innerHTML = '';
    legendEl.innerHTML = '<div class="empty">no activity</div>';
    return;
  }
  const R = 52, C = 2 * Math.PI * R, cx = 60, cy = 60, GAP = 2.4, SW = 13;
  let cum = 0;
  const arcs = cats.map((c, i) => {
    const frac = c.active_sec / total;
    const len = Math.max(0.4, frac * C - GAP);
    const rot = -90 + cum * 360;
    cum += frac;
    return `<circle data-cat="${esc(c.name)}" cx="${cx}" cy="${cy}" r="${R}" ` +
      `fill="none" stroke="${c.color}" stroke-width="${SW}" ` +
      `stroke-dasharray="${len} ${C}" transform="rotate(${rot} ${cx} ${cy})" ` +
      `style="stroke-dashoffset:${len};transition-delay:${i * 40}ms"/>`;
  }).join('');
  svg.innerHTML =
    `<circle cx="${cx}" cy="${cy}" r="${R}" fill="none" stroke="var(--hair)" stroke-width="${SW}"/>` +
    arcs +
    `<text x="60" y="57" text-anchor="middle" class="donut-pct">${productivePct}%</text>` +
    `<text x="60" y="72" text-anchor="middle" class="donut-lbl">PRODUCTIVE</text>`;
  requestAnimationFrame(() => svg.querySelectorAll('circle[data-cat]').forEach(
    (c) => { c.style.strokeDashoffset = '0'; }));
  legendEl.innerHTML = cats.map((c) =>
    `<div class="lg" data-cat="${esc(c.name)}"><span class="cdot" style="background:${c.color}"></span>` +
    `<span class="lg-n">${esc(c.name)}</span>` +
    `<span class="lg-a">${fmtDur(c.active_sec)}</span>` +
    `<span class="lg-p">${Math.round(c.active_sec / total * 100)}%</span></div>`).join('');

  const bind = (el) => {
    const cat = el.dataset.cat;
    el.addEventListener('mouseenter', () => showCatApps(cat));
    el.addEventListener('click', () => showCatApps(cat));
  };
  svg.querySelectorAll('circle[data-cat]').forEach(bind);
  legendEl.querySelectorAll('.lg[data-cat]').forEach(bind);
}

// reveal one category's apps, tinted in that category's colour; dim the rest
function showCatApps(name) {
  const cat = DAY_CATS.find((c) => c.name === name);
  if (!cat) return;
  const apps = Object.entries(DAY_CATAPPS[name] || {})
    .map(([app, sec]) => ({ app, sec })).sort((a, b) => b.sec - a.sec);

  const head = $('apps-head');
  head.hidden = false;
  head.innerHTML = `<span class="cdot" style="background:${cat.color}"></span>` +
    `${esc(name)}<em>${apps.length} app${apps.length === 1 ? '' : 's'}</em>`;

  const max = Math.max(...apps.map((a) => a.sec), 1);
  $('d-apps').innerHTML = apps.slice(0, 9).map((a) =>
    `<div class="bar"><div class="lbl">${esc(a.app)}</div>` +
    `<div class="amt">${fmtDur(a.sec)}</div>` +
    `<div class="track"><div class="fill" data-pct="${Math.max(2, a.sec / max * 100)}" ` +
    `style="width:0;background:${cat.color}"></div></div></div>`).join('');
  requestAnimationFrame(() => $('d-apps').querySelectorAll('.fill').forEach(
    (f) => { f.style.width = f.dataset.pct + '%'; }));

  document.querySelectorAll('#d-donut circle[data-cat]').forEach(
    (c) => { c.style.opacity = c.dataset.cat === name ? '1' : '0.22'; });
  document.querySelectorAll('#d-legend .lg[data-cat]').forEach(
    (r) => { r.style.opacity = r.dataset.cat === name ? '1' : '0.4'; });
}

function resetApps() {
  const head = $('apps-head'), apps = $('d-apps');
  if (head) head.hidden = true;
  if (apps) apps.innerHTML = '';
  document.querySelectorAll('#d-donut circle[data-cat]').forEach((c) => { c.style.opacity = '1'; });
  document.querySelectorAll('#d-legend .lg[data-cat]').forEach((r) => { r.style.opacity = '1'; });
}

// --- DAY VIEW --------------------------------------------------------------
async function renderDay(date) {
  let data;
  try { data = await getJSON('/api/day?date=' + date); }
  catch (e) { $('d-active').textContent = 'no data'; return; }
  const s = data.summary, segs = data.segments;
  const isToday = date === todayStr();

  $('d-active').textContent = fmtDur(s.active_sec);
  $('d-sub').innerHTML = s.active_sec
    ? `<b>active</b> &nbsp;&middot;&nbsp; ${clock(s.first_min)}→${clock(s.last_min)}` +
      ` &nbsp;&middot;&nbsp; ${fmtDur(s.idle_sec)} away`
    : 'nothing tracked yet';

  // ribbon — one sliver per minute tinted by category, coalesced into runs so
  // the day reads as a single unbroken band; the live edge marks now
  const W = 1440, H = 84, band = 48, y = 14;
  const catColor = {};
  for (const c of data.categories) catColor[c.name] = c.color;
  const mins = new Array(W).fill(null);
  for (const seg of segs) {
    const a = Math.max(0, Math.floor(seg.start_min));
    const b = Math.min(W, Math.ceil(seg.end_min));
    for (let m = a; m < b; m++)
      mins[m] = seg.is_idle ? 'idle' : (catColor[seg.category] || 'var(--dim)');
  }
  let svg = `<rect x="0" y="${y}" width="${W}" height="${band}" rx="2" fill="var(--ribbon-track)"/>`;
  let m = 0;
  while (m < W) {
    const c = mins[m];
    let n = m + 1;
    while (n < W && mins[n] === c) n++;
    if (c === 'idle')
      svg += `<rect x="${m}" y="${y + band + 6}" width="${n - m + 0.4}" height="3" fill="var(--ribbon-idle)"/>`;
    else if (c)
      svg += `<rect x="${m}" y="${y}" width="${n - m + 0.4}" height="${band}" fill="${c}"/>`;
    m = n;
  }
  if (isToday) {
    const now = new Date(), nm = now.getHours() * 60 + now.getMinutes();
    svg += `<rect x="${nm - 2.5}" y="4" width="5" height="${H - 8}" fill="var(--accent)" opacity="0.16"/>` +
      `<rect x="${nm - 0.6}" y="4" width="1.2" height="${H - 8}" fill="var(--accent)"/>`;
  }
  $('day-ribbon').innerHTML = svg;

  // stats
  $('d-stats').innerHTML = [
    statCell('Focus work', fmtDur(s.work_sec), null, 'of active time'),
    statCell('Longest block', fmtDur(s.longest_focus_sec), null,
      s.longest_focus_app || 'uninterrupted'),
    statCell('Context switches', s.switches, null, 'app changes'),
    statCell('Peak hour', s.peak_hour == null ? '—' : clock(s.peak_hour * 60),
      null, 'busiest'),
  ].join('');

  // categories -> animated donut (hero); apps revealed per category on hover
  const cats = data.categories.filter((c) => c.active_sec > 0);
  DAY_CATS = cats;
  DAY_CATAPPS = {};
  for (const seg of segs) {
    if (seg.is_idle) continue;
    const w = (seg.end_min - seg.start_min) * 60;
    if (!DAY_CATAPPS[seg.category]) DAY_CATAPPS[seg.category] = {};
    DAY_CATAPPS[seg.category][seg.app] =
      (DAY_CATAPPS[seg.category][seg.app] || 0) + w;
  }
  const pct = s.active_sec ? Math.round(s.work_sec / s.active_sec * 100) : 0;
  renderDonut($('d-donut'), $('d-legend'), cats, pct);
  resetApps();
  renderClaude(date);
}

// Claude engagement panel: time in the Claude app + claude.ai, sessions,
// share of active time, and a 7-day purple sparkline.
async function renderClaude(date) {
  let d;
  try { d = await getJSON('/api/claude?date=' + date); }
  catch (e) { return; }
  $('cl-time').textContent = fmtDur(d.today_sec);
  const share = Math.round(d.today_share * 100);
  const sess = `${d.today_sessions} session${d.today_sessions === 1 ? '' : 's'}`;
  $('cl-sub').textContent = d.today_sec
    ? `${sess} · ${share}% of active`
    : 'no Claude time yet';
  $('cl-week').textContent = `${fmtDur(d.week_total_sec)} this week`;
  const max = Math.max(...d.week.map((w) => w.sec), 1);
  $('cl-spark').innerHTML = d.week.map((w) =>
    `<div class="cs ${w.date === date ? 'today' : ''}" ` +
    `data-h="${Math.max(2, w.sec / max * 100)}" style="height:2px" ` +
    `title="${esc(w.date)}: ${fmtDur(w.sec)}"></div>`).join('');
  requestAnimationFrame(() => document.querySelectorAll('#cl-spark .cs')
    .forEach((b) => { b.style.height = b.dataset.h + '%'; }));
}

// --- WEEK VIEW -------------------------------------------------------------
async function renderWeek() {
  let data;
  try { data = await getJSON('/api/range?days=7'); }
  catch (e) { $('w-active').textContent = 'no data'; return; }
  const days = data.days;

  $('w-active').textContent = fmtDur(data.active_total_sec);
  $('w-sub').innerHTML = `<b>active</b> &nbsp;&middot;&nbsp; 7 days ` +
    `&nbsp;&middot;&nbsp; avg ${fmtDur(data.avg_active_sec)}/day`;
  $('w-goal').textContent = `${data.days_hit_goal}/7 over ${data.goal_hours}h`;

  // heatmap: rows = days, cols = 24 hours. Near-monochrome, intensity by
  // opacity — the grid position already says *when*, so fill just says
  // *how much*. The ink comes from the active color scheme (--heat-rgb).
  const ACC = getComputedStyle(document.documentElement)
    .getPropertyValue('--heat-rgb').trim() || '139,126,200';
  let maxCell = 0;
  for (const d of days) for (const v of d.by_hour) if (v > maxCell) maxCell = v;
  let html = '';
  for (const d of days) {
    html += `<div class="rl">${esc(parseDate(d.date).toLocaleDateString(
      'en-US', { weekday: 'short' }))} ${parseDate(d.date).getDate()}</div>`;
    for (let h = 0; h < 24; h++) {
      const v = d.by_hour[h];
      const a = v > 0 && maxCell ? 0.14 + 0.86 * (v / maxCell) : 0;
      html += `<div class="cell${a ? ' on' : ''}"${a ? ` style="opacity:${a.toFixed(2)}"` : ''} title="${esc(d.date)} ${String(h).padStart(2, '0')}:00 · ${fmtDur(v)}"></div>`;
    }
  }
  $('w-heat').innerHTML = html;

  // week stats
  const busyDay = parseDate(data.busiest_date).toLocaleDateString('en-US', { weekday: 'short' });
  $('w-stats').innerHTML = [
    statCell('Total active', fmtDur(data.active_total_sec), null, '7 days'),
    statCell('Daily average', fmtDur(data.avg_active_sec), null, 'per tracked day'),
    statCell('Busiest day', busyDay, null, fmtDur(data.busiest_active_sec)),
    statCell('Peak hour', data.peak_hour == null ? '—' : clock(data.peak_hour * 60),
      null, 'across the week'),
  ].join('');

  // daily bars, coloured by that day's dominant hour
  const maxDay = Math.max(...days.map((d) => d.active_sec), 1);
  $('week-bars').innerHTML = days.map((d) => {
    const color = d.active_sec > 0 ? `rgba(${ACC},0.9)` : 'var(--dim)';
    return `<div class="wbar" data-pct="${Math.max(2, d.active_sec / maxDay * 100)}" ` +
      `style="height:2px;background:${color}"></div>`;
  }).join('');
  requestAnimationFrame(() => document.querySelectorAll('#week-bars .wbar')
    .forEach((b) => { b.style.height = b.dataset.pct + '%'; }));
  $('w-days').innerHTML = days.map((d) =>
    `<div><b>${esc(parseDate(d.date).toLocaleDateString('en-US', { weekday: 'narrow' }))}</b>` +
    `${fmtDur(d.active_sec).replace(' ', '')}</div>`).join('');

  // top apps this week (quiet — the heatmap owns the colour here)
  const apps = (data.top_apps || []).map((a) => ({ label: a.app, sec: a.seconds, hour: null }));
  renderBars($('w-apps'), apps.slice(0, 8));
}

// --- view + date state -----------------------------------------------------
let view = 'day';
let date = todayStr();

function refresh() {
  if (view === 'day') renderDay(date);
  else if (view === 'week') renderWeek();
  else renderBilling();
}
function setDateLabel() {
  $('datelabel').textContent =
    view === 'week' ? 'last 7 days' :
    view === 'bill' ? 'billable hours' : fmtDay(date);
  const atToday = date === todayStr();
  $('next').disabled = view !== 'day' || atToday;
  $('prev').disabled = view !== 'day';
}
function setView(v) {
  view = v;
  document.body.dataset.view = v;
  $('view-day').hidden = v !== 'day';
  $('view-week').hidden = v !== 'week';
  $('view-bill').hidden = v !== 'bill';
  $('tab-day').setAttribute('aria-selected', v === 'day');
  $('tab-week').setAttribute('aria-selected', v === 'week');
  $('tab-bill').setAttribute('aria-selected', v === 'bill');
  $('subtitle').textContent =
    v === 'week' ? 'seven days, hour by hour' :
    v === 'bill' ? 'billable hours, ready to invoice' :
    'a day, coloured by the hour';
  setDateLabel();
  refresh();
}

$('tab-day').onclick = () => setView('day');
$('tab-week').onclick = () => setView('week');
$('tab-bill').onclick = () => setView('bill');
$('prev').onclick = () => { date = shiftDate(date, -1); setDateLabel(); renderDay(date); };
$('next').onclick = () => {
  if (date === todayStr()) return;
  date = shiftDate(date, 1); setDateLabel(); renderDay(date);
};
$('reload').onclick = (e) => { e.preventDefault(); refresh(); };

// hover the donut -> expand (pie slides left, category details appear, largest
// category shown by default); leaving the section collapses to the big pie.
const _catsHero = document.getElementById('cats-hero');
const _donutEl = document.getElementById('d-donut');
if (_donutEl) _donutEl.addEventListener('mouseenter', () => {
  _catsHero.classList.add('active');
  if (DAY_CATS.length) showCatApps(DAY_CATS[0].name);
});
if (_catsHero) _catsHero.addEventListener('mouseleave', () => {
  _catsHero.classList.remove('active');
  resetApps();
});

// --- calibrate -------------------------------------------------------------
// The server ranks candidates by unexplained time and only ever returns ones
// that are still unresolved, so after each answer we simply re-fetch: answered
// signals disappear, and answers that made other candidates redundant re-rank
// the rest. Skips are held locally for the session (the server writes nothing).

const CAL = { queue: [], skipped: new Set(), answered: 0, open: false };

function calSet(id, text) { const el = $(id); if (el) el.textContent = text; }

function calShow(q) {
  const body = $('cal-body');
  if (!q) {
    body.innerHTML = '<div class="cal-done">Nothing left worth asking about.<br>'
      + 'Come back after a few more days of tracking.</div>';
    $('cal-bad').disabled = $('cal-good').disabled = $('cal-skip').disabled = true;
    return;
  }
  $('cal-bad').disabled = $('cal-good').disabled = $('cal-skip').disabled = false;
  body.innerHTML = '<div class="cal-time mono" id="cal-time"></div>'
    + '<div class="cal-label" id="cal-label"></div>'
    + '<div class="cal-kind eyebrow" id="cal-kind"></div>'
    + '<ul class="cal-eg" id="cal-eg"></ul>';
  calSet('cal-time', fmtDur(q.seconds) + ' unclassified');
  calSet('cal-label', q.label);
  calSet('cal-kind',
    q.kind === 'url' ? 'website' :
    q.kind === 'app' ? 'application' :
    'pages in ' + (q.app || 'this browser') + ' whose title contains this');
  const eg = $('cal-eg');
  (q.examples || []).forEach((e) => {
    const li = document.createElement('li');
    li.textContent = e;             // textContent: titles are untrusted text
    eg.appendChild(li);
  });
}

function calNext() {
  const q = CAL.queue.find((c) => !CAL.skipped.has(c.key));
  calShow(q || null);
  return q;
}

async function calLoad() {
  const r = await fetch('/api/calibrate/questions?limit=30');
  const data = await r.json();
  CAL.queue = data.questions || [];
  calProgress(data.coverage);
  calNext();
}

function calProgress(cov) {
  if (!cov) return;
  $('cal-fill').style.width = (cov.percent || 0) + '%';
  calSet('cal-progress', (cov.percent || 0).toFixed(0) + '% of your time classified');
  const remaining = CAL.queue.filter((c) => !CAL.skipped.has(c.key)).length;
  calSet('cal-left', remaining ? remaining + ' left' : '');
}

async function calAnswer(verdict) {
  const q = CAL.queue.find((c) => !CAL.skipped.has(c.key));
  if (!q) return;
  if (verdict === 'skip') { CAL.skipped.add(q.key); calNext(); calProgress(); return; }

  $('cal-bad').disabled = $('cal-good').disabled = true;
  const r = await fetch('/api/calibrate/answer', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ kind: q.kind, pattern: q.pattern, app: q.app, verdict }),
  });
  const res = await r.json();
  CAL.answered++;
  calSet('cal-status', res.changed
    ? `${CAL.answered} taught · ${res.changed} segments reclassified`
    : `${CAL.answered} taught`);
  await calLoad();
}

function calOpen() {
  CAL.open = true;
  $('cal-scrim').hidden = false;
  calSet('cal-status', '');
  calLoad();
}
function calClose() {
  CAL.open = false;
  $('cal-scrim').hidden = true;
  refresh();          // answers change categories — repaint the dashboard
}

$('calibrate').onclick = calOpen;
$('cal-close').onclick = calClose;
$('cal-scrim').onclick = (e) => { if (e.target === $('cal-scrim')) calClose(); };
$('cal-good').onclick = () => calAnswer('productive');
$('cal-bad').onclick = () => calAnswer('distracting');
$('cal-skip').onclick = () => calAnswer('skip');
$('cal-reset').onclick = async (e) => {
  e.preventDefault();
  if (!confirm('Delete every rule calibration has learned?')) return;
  await fetch('/api/calibrate/reset', { method: 'POST' });
  CAL.skipped.clear(); CAL.answered = 0;
  calSet('cal-status', 'reset');
  calLoad();
};
document.addEventListener('keydown', (e) => {
  if (!CAL.open) return;
  if (e.key === 'Escape') calClose();
  else if (e.key === 'ArrowRight') calAnswer('productive');
  else if (e.key === 'ArrowLeft') calAnswer('distracting');
  else if (e.key === ' ') { e.preventDefault(); calAnswer('skip'); }
});

// --- onboarding ------------------------------------------------------------
// Step 1 hands the user text; step 3 takes the model's reply. The browser
// never contacts the LLM — the user is the transport, which is what keeps the
// app's no-network promise intact.

async function obLoadPrompt() {
  const titles = $('ob-titles').checked ? '1' : '0';
  const r = await fetch(`/api/onboard/prompt?days=30&titles=${titles}`);
  const d = await r.json();
  const ta = $('ob-prompt');
  ta.value = d.prompt;
  ta.scrollTop = 0;              // show the start, not wherever the box landed
  $('ob-summary').textContent =
    `${d.apps} applications and ${d.domains} websites from the last 30 days`;
}

function obOpen() {
  $('ob-scrim').hidden = false;
  $('ob-result').textContent = '';
  obLoadPrompt();
}
function obClose() { $('ob-scrim').hidden = true; refresh(); }

$('setup').onclick = obOpen;
$('ob-close').onclick = obClose;
$('ob-scrim').onclick = (e) => { if (e.target === $('ob-scrim')) obClose(); };
$('ob-titles').onchange = obLoadPrompt;
$('ob-copy').onclick = async () => {
  const ta = $('ob-prompt');
  try {
    await navigator.clipboard.writeText(ta.value);
  } catch (_) {
    ta.select();                     // clipboard API needs a secure context
    document.execCommand('copy');
  }
  $('ob-copy').textContent = 'Copied ✓';
  setTimeout(() => { $('ob-copy').textContent = 'Copy prompt'; }, 1600);
};
$('ob-apply').onclick = async () => {
  const text = $('ob-reply').value.trim();
  const out = $('ob-result');
  if (!text) { out.textContent = 'paste the reply first'; return; }
  out.textContent = 'applying…';
  const r = await fetch('/api/onboard/apply', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ text }),
  });
  const d = await r.json();
  if (!r.ok) { out.textContent = d.error || 'could not read that reply'; return; }
  out.textContent =
    `${d.added} rules · ${d.changed} segments recategorized · ` +
    `${d.coverage.percent}% classified`;
  detectorStatus();
};

// --- billing ---------------------------------------------------------------
// Remote-work timesheet: billable hours grouped into clock-in/out sessions,
// with an optional hourly rate. The rate/round controls read from stored
// settings but preview instantly via query params before the user saves.

const CURSYM = { USD: '$', EUR: '€', GBP: '£', CAD: 'C$', AUD: 'A$', INR: '₹' };
let billSettingsLoaded = false;

function fmtMoney(amount, currency) {
  const sym = CURSYM[currency] || (currency + ' ');
  return sym + Number(amount || 0).toLocaleString(undefined,
    { minimumFractionDigits: 2, maximumFractionDigits: 2 });
}

async function loadBillSettings() {
  const s = await (await fetch('/api/billing/settings')).json();
  if (s.hourly_rate) $('b-rate').value = s.hourly_rate;
  $('b-round').value = String(s.billing_round_min || 0);
  if (s.currency) $('b-currency').value = s.currency;
  $('b-cursym').textContent = CURSYM[s.currency] || s.currency;
  billSettingsLoaded = true;
}

async function renderBilling() {
  if (!billSettingsLoaded) await loadBillSettings();
  $('b-cursym').textContent = CURSYM[$('b-currency').value] || $('b-currency').value;

  const rate = $('b-rate').value || '';
  const days = $('b-days').value;
  const round = $('b-round').value;
  const q = new URLSearchParams({ days, round });
  if (rate !== '') q.set('rate', rate);

  const d = await (await fetch('/api/billing?' + q.toString())).json();
  const hasRate = d.hourly_rate > 0;
  const cur = $('b-currency').value;

  $('b-hours').textContent = fmtDur(d.total_sec);
  $('b-sub').innerHTML = `billable across <b>${d.worked_days}</b> ` +
    `day${d.worked_days === 1 ? '' : 's'}`;

  $('b-total').innerHTML = hasRate
    ? `<span class="amt">${fmtMoney(d.total_amount, cur)}</span>` +
      `<span class="meta">${d.total_hours.toFixed(2)} h × ` +
      `${fmtMoney(d.hourly_rate, cur)}/hr</span>`
    : `<span class="amt">${d.total_hours.toFixed(2)} h</span>` +
      `<span class="meta">set a rate above to see the amount</span>`;

  const rows = $('b-rows');
  if (!d.days.length) {
    rows.innerHTML = '<div class="bill-empty">No billable work in this period.</div>';
    return;
  }
  rows.innerHTML = d.days.map((r) => {
    const full = r.sessions.map((s) => `${s.start}–${s.end}`).join('  ·  ');
    const n = r.sessions.length;
    // Compact summary: how many sessions and the working window they span,
    // with every session time available on hover for a client to verify.
    const window = n ? `${r.sessions[0].start}–${r.sessions[n - 1].end}` : '';
    const summary = n === 1 ? window
      : `${n} sessions · ${window}`;
    const dateLabel = new Date(r.date + 'T00:00').toLocaleDateString(undefined,
      { weekday: 'short', month: 'short', day: 'numeric' });
    return `<div class="bill-day">
      <span class="d-date">${dateLabel}</span>
      <span class="d-sessions" title="${full}">${summary}</span>
      <span class="d-hours">${r.billable_hours.toFixed(2)} h</span>
      <span class="d-amt">${hasRate ? fmtMoney(r.amount, cur) : ''}</span>
    </div>`;
  }).join('');
}

['b-rate', 'b-days', 'b-round', 'b-currency'].forEach((id) => {
  const el = $(id);
  const ev = id === 'b-rate' ? 'input' : 'change';
  el.addEventListener(ev, renderBilling);
});
$('b-save').onclick = async () => {
  await fetch('/api/billing/settings', {
    method: 'POST',
    headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({
      hourly_rate: Number($('b-rate').value || 0),
      currency: $('b-currency').value,
      billing_round_min: Number($('b-round').value || 0),
    }),
  });
  $('b-save').textContent = 'Saved ✓';
  setTimeout(() => { $('b-save').textContent = 'Save rate'; }, 1500);
};
$('b-export').onclick = (e) => {
  e.preventDefault();
  const q = new URLSearchParams({ days: $('b-days').value, round: $('b-round').value });
  if ($('b-rate').value) q.set('rate', $('b-rate').value);
  window.location = '/api/billing/export?' + q.toString();
};

// --- detector status -------------------------------------------------------
// The classifier runs in the daemon, so the dashboard only reports on it.
// Clicking forces a retrain (normally automatic, once a day).
async function detectorStatus() {
  const el = $('detector-status');
  if (!el) return;
  try {
    const s = await (await fetch('/api/detector')).json();
    el.textContent = s.trained
      ? `detector · ${s.examples} examples · ${Math.round((s.accuracy || 0) * 100)}% holdout`
      : 'detector · learning (needs more history)';
    el.style.cursor = 'pointer';
    el.onclick = async () => {
      el.textContent = 'detector · training…';
      const r = await (await fetch('/api/detector/train', { method: 'POST' })).json();
      el.textContent = r.trained
        ? `detector · retrained · ${r.changed} segments relabelled`
        : 'detector · not enough labelled history yet';
      refresh();
    };
  } catch (_) {
    el.textContent = 'detector · unavailable';
  }
}

setDateLabel();
renderDay(date);
detectorStatus();
