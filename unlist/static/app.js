'use strict';

/* =========================================================================
 * unlist frontend — no build step, one file.
 * ========================================================================= */

const S = {
  state: null,
  token: '',
  onboarding: null,
  route: 'dashboard',
  brokers: { q: '', regime: '', channel: '', category: '', status: '', sort: 'priority',
             limit: 50, offset: 0, items: [], total: 0, total_available: 0, selected: new Set() },
  cases: { status: '', items: [], total: 0, loaded: false },
  outbox: [],
  replies: [],
  templates: { items: [], labels: {}, active: 'request_ccpa', drafts: {}, brokers: null },
  openCase: null,
  manualFollowup: null,
  ai: { caseId: null, messages: [], lastActions: null, lastError: '', busy: false,
        configured: false, enabled: true, model: '', base_url: '', cases: [], models: null },
  scan: null,
};

const SCAN_LABELS = { found: 'Listed — found', possible: 'Possible match — confirm', not_found: 'Not listed', blocked: 'Blocked (Cloudflare/WAF)', inconclusive: 'Inconclusive', override: 'Send anyway (override)', unscanned: 'Not scanned', no_lookup: 'No public lookup' };
const SCAN_CHIPS = { found: 'chip-rejected', possible: 'chip-warn', not_found: 'chip-ok', blocked: 'chip-skipped', inconclusive: 'chip-warn', override: 'chip-warn', unscanned: 'chip-skipped', no_lookup: 'chip-skipped' };

/* ------------------------------------------------------------------ utils */
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => Array.from(root.querySelectorAll(sel));
const esc = (s) => String(s ?? '').replace(/[&<>"']/g, (c) => ({ '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c]));

function fmtDate(d) {
  if (!d) return '—';
  const s = String(d);
  const dt = new Date(/^\d{4}-\d{2}-\d{2}$/.test(s) ? s + 'T00:00:00' : s);
  if (isNaN(dt.getTime())) return esc(s);
  return dt.toLocaleDateString(undefined, { day: 'numeric', month: 'short', year: 'numeric' });
}
function fmtDateTime(iso) {
  if (!iso) return '';
  const dt = new Date(iso);
  if (isNaN(dt.getTime())) return esc(iso);
  return dt.toLocaleString(undefined, { month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit' });
}
function daysUntil(dateStr) {
  const d = new Date(dateStr + 'T00:00:00');
  const t = new Date(); t.setHours(0, 0, 0, 0);
  return Math.round((d - t) / 86400000);
}
function statusLabel(key) {
  const s = (S.state?.statuses || []).find((x) => x.key === key);
  return s ? s.label : (key || '—');
}
function statusChip(key) {
  if (!key) return '';
  return `<span class="chip chip-${esc(key)}">${esc(statusLabel(key))}</span>`;
}
function classLabel(key) {
  const c = (S.state?.classifications || []).find((x) => x[0] === key);
  return c ? c[1] : (key || '');
}
function methodChip(method, hasEmail) {
  const m = method === 'both' ? 'both' : (method || 'email');
  const label = m === 'both' ? 'email + form' : (m === 'form' ? 'web form' : 'email');
  const cls = esc(m === 'both' ? 'both' : (m === 'form' ? 'form' : 'email'));
  return `<span class="chip chip-${cls}">${label}</span>`;
}
function linkLabel(url) {
  try {
    const u = new URL(url);
    const host = u.hostname.replace(/^www\./, '');
    const path = (u.pathname === '/' ? '' : u.pathname) + (u.search || '');
    const tail = path.length > 20 ? path.slice(0, 19) + '…' : path;
    return host + tail;
  } catch (e) { return url.replace(/^https?:\/\//, '').slice(0, 36); }
}
function replyLinks(items) {
  // Clickable links found in a broker reply. The server sends [{url, label, kind}, …]
  // where label describes what the link does ("Deletion request form", "Privacy policy",
  // "Facebook page"); older callers may pass plain URL strings.
  return (items || []).map((it) => {
    const u = typeof it === 'string' ? it : (it.url || '');
    const label = (typeof it === 'string' ? '' : (it.label || '')) || linkLabel(u);
    return `<a class="btn sm link-out" href="${esc(u)}" target="_blank" rel="noopener noreferrer" title="${esc(u)}">↗ ${esc(label)}</a>`;
  }).join('');
}

function debounce(fn, ms = 250) {
  let t; return (...a) => { clearTimeout(t); t = setTimeout(() => fn(...a), ms); };
}
function toast(msg, kind = '') {
  const root = $('#toast-root');
  const el = document.createElement('div');
  el.className = `toast ${kind}`;
  el.textContent = msg;
  root.appendChild(el);
  setTimeout(() => { el.style.opacity = '0'; el.style.transition = 'opacity .3s'; }, kind === 'err' ? 6500 : 3800);
  setTimeout(() => el.remove(), 7200);
}
const TOKEN_KEY = 'unlist.apiToken';
function apiToken() { try { return localStorage.getItem(TOKEN_KEY) || ''; } catch (e) { return ''; } }
function askApiToken() {
  const v = window.prompt('unlist API token required. Paste the token printed in the server startup log ' +
    '(or stored in api_token in the data folder; Settings → API access shows it once you are logged in):', '');
  if (!v || !v.trim()) return false;
  try { localStorage.setItem(TOKEN_KEY, v.trim()); } catch (e) { /* private mode: keep for this page only */ S.token = v.trim(); }
  return true;
}
async function api(path, opts = {}) {
  const init = { method: opts.method || 'GET', headers: {} };
  if (opts.body !== undefined) { init.headers['Content-Type'] = 'application/json'; init.body = JSON.stringify(opts.body); }
  let res;
  for (let attempt = 0; attempt < 2; attempt++) {
    init.headers['X-Unlist-Token'] = S.token || apiToken();
    res = await fetch(path, init);
    if (res.status !== 401 || attempt === 1) break;
    if (!askApiToken()) break;
  }
  let data = null;
  try { data = await res.json(); } catch (e) { /* non-JSON */ }
  if (!res.ok) {
    const err = new Error((data && data.error) || `Request failed (${res.status})`);
    if (res.status === 401) { err.auth = true; try { localStorage.removeItem(TOKEN_KEY); } catch (e) { /* ignore */ } }
    throw err;
  }
  return data;
}
async function withBusy(el, fn) {
  if (el) { el.disabled = true; el.dataset.oldText = el.textContent; el.textContent = 'Working…'; }
  try { return await fn(); }
  finally { if (el) { el.disabled = false; el.textContent = el.dataset.oldText || el.textContent; } }
}

/* -------------------------------------------------------------- bootstrap */
async function bootstrap() {
  try {
    S.state = await api('/api/state');
    S.brokers.regime = (S.state.profile && S.state.profile.regime) || '';
    await loadOnboarding();
    updateChrome();
    renderRoute();
  } catch (e) {
    $('#view').innerHTML = `<div class="card"><h2>Could not load unlist</h2><p class="muted">${esc(e.message)}</p>${e.auth ? '<p class="hint mt12">The API needs the token printed once in the server startup log (also saved as <code>api_token</code> in the data folder).</p><button class="btn primary mt12" data-action="set-token">Enter API token</button>' : ''}</div>`;
  }
}
async function refreshState() {
  S.state = await api('/api/state');
  updateChrome();
}
async function loadOnboarding() {
  try { S.onboarding = await api('/api/onboarding'); } catch (e) { S.onboarding = null; }
}
function onboardingHtml() {
  const ob = S.onboarding;
  if (!ob || ob.dismissed || ob.done) return '';
  const steps = (ob.steps || []).map((s) => `<li class="${s.done ? 'done' : ''}">${s.done ? '✓' : '○'} ${esc(s.label)}</li>`).join('');
  return `<div class="banner info mt12" id="onboarding"><span><strong>Getting started</strong><ul class="onboarding">${steps}</ul></span><span class="grow"></span><a class="btn sm" href="#/settings">Settings</a><button class="btn sm ghost" data-action="onboarding-dismiss">Hide checklist</button></div>`;
}
function updateChrome() {
  const st = S.state, d = st.dashboard, s = st.settings;
  $('#nav-brokers').textContent = st.dashboard.brokers.total;
  const attention = (d.attention || []).length;
  const navAtt = $('#nav-attention');
  navAtt.textContent = attention || '';
  navAtt.classList.toggle('hot', (d.overdue || 0) > 0);
  navAtt.classList.toggle('warn', (d.overdue || 0) === 0 && attention > 0);
  $('#nav-outbox').textContent = (d.outbox.queued + d.outbox.failed + (d.outbox.held || 0)) || '';
  const navScan = $('#nav-scan');
  if (navScan) {
    const qn = (d.privacy && d.privacy.possible) || 0;
    navScan.textContent = qn || '';
    navScan.classList.toggle('hot', qn > 0);
  }
  const pill = $('#mode-pill');
  if (s.worker_paused) { pill.className = 'mode-pill paused'; pill.textContent = 'SENDING PAUSED'; }
  else if (s.dry_run) { pill.className = 'mode-pill test'; pill.textContent = 'TEST MODE'; }
  else { pill.className = 'mode-pill live'; pill.textContent = 'LIVE — SENDING'; }
  renderBanner();
}
function renderBanner() {
  const st = S.state; if (!st) return;
  const s = st.settings, el = $('#banner');
  const h = (st.dashboard && st.dashboard.sending) || {};
  let html = '';
  if (h.auto_pause_reason) {
    html += `<div class="banner fail"><span>⛔ <strong>Sending auto-paused:</strong> ${esc(h.auto_pause_reason)}</span><span class="grow"></span><button class="btn sm" data-action="pause-worker">Resume</button><a class="btn sm" href="#/settings">Settings</a></div>`;
  } else if (s.dry_run) {
    html += `<div class="banner test"><span>🧪 <strong>Test mode:</strong> nothing is sent. Requests you queue wait in the outbox as drafts until you turn test mode off in Settings.</span><span class="grow"></span><a class="btn sm" href="#/settings">Open settings</a></div>`;
  } else if (s.worker_paused && h.consecutive_failures > 0) {
    html += `<div class="banner fail"><span>⏸ <strong>Sending is paused — the last ${h.consecutive_failures} attempt${h.consecutive_failures === 1 ? '' : 's'} failed.</strong> <span class="mono">${esc((h.last_error || '').slice(0, 240))}</span></span><span class="grow"></span><button class="btn sm" data-action="pause-worker">Resume</button><a class="btn sm" href="#/outbox">Outbox</a><a class="btn sm" href="#/settings">Settings</a></div>`;
  } else if (s.worker_paused) {
    html += `<div class="banner paused"><span>⏸ <strong>Sending paused.</strong> Queued emails stay in the outbox.</span><span class="grow"></span><button class="btn sm" data-action="pause-worker">Resume sending</button></div>`;
  } else if (h.consecutive_failures > 0) {
    html += `<div class="banner fail"><span>⚠ <strong>Emails are NOT sending:</strong> the last ${h.consecutive_failures} attempt${h.consecutive_failures === 1 ? '' : 's'} failed${h.last_error_to ? ' (to ' + esc(h.last_error_to) + ')' : ''}. <span class="mono">${esc((h.last_error || '').slice(0, 240))}</span></span><span class="grow"></span><button class="btn sm" data-action="pause-worker">Pause</button><a class="btn sm" href="#/outbox">Outbox</a><a class="btn sm" href="#/settings">Settings</a></div>`;
  } else if (h.daily_limit_reached) {
    html += `<div class="banner info"><span>📆 <strong>Daily send limit reached:</strong> ${h.sent_today}/${h.daily_limit} sent today. The queue continues after midnight UTC (or raise the limit in Settings).</span><span class="grow"></span><a class="btn sm" href="#/settings">Open settings</a></div>`;
  } else if (s.test_recipient) {
    html += `<div class="banner info"><span>📮 <strong>Test recipient is set:</strong> every email is redirected to ${esc(s.test_recipient)} and cases are not advanced.</span><span class="grow"></span><a class="btn sm" href="#/settings">Open settings</a></div>`;
  }
  el.innerHTML = html;
}

function sendingCardHtml() {
  const st = S.state, s = st.settings, h = (st.dashboard && st.dashboard.sending) || {};
  let mode, cls;
  if (h.auto_pause_reason) { mode = 'Auto-paused'; cls = 'chip-rejected'; }
  else if (s.dry_run) { mode = 'Test mode — nothing sends'; cls = 'chip-warn'; }
  else if (s.worker_paused) { mode = 'Paused'; cls = 'chip-skipped'; }
  else if (!s.smtp_configured) { mode = 'SMTP not configured'; cls = 'chip-warn'; }
  else if (h.consecutive_failures > 0) { mode = 'Live — FAILING'; cls = 'chip-rejected'; }
  else if (h.daily_limit_reached) { mode = 'Live — daily limit reached'; cls = 'chip-warn'; }
  else { mode = 'Live — sending'; cls = 'chip-ok'; }
  const attempt = h.last_attempt_at
    ? `${fmtDateTime(h.last_attempt_at)} · ${h.last_attempt_status === 'failed' ? '<span class="overdue-text">failed</span>' : esc(h.last_attempt_status)}${h.last_attempt_to ? ' → ' + esc(h.last_attempt_to) : ''}`
    : 'no attempts yet';
  return `<div class="card mt12" id="sending-card">
    <div class="row between">
      <h2>Sending status</h2>
      <div class="row">
        <span class="chip ${cls}">${esc(mode)}</span>
        <span class="pill-note">${h.sent_today || 0} sent today${h.daily_limit ? ' / ' + h.daily_limit : ''}</span>
      </div>
    </div>
    <div class="sending-grid mt12">
      <div><div class="lbl">Last successful send</div><div class="val">${h.last_success_at ? fmtDateTime(h.last_success_at) + (h.last_success_to ? ' → ' + esc(h.last_success_to) : '') : '<span class="muted">nothing sent yet</span>'}</div></div>
      <div><div class="lbl">Last attempt</div><div class="val">${attempt}</div></div>
      <div><div class="lbl">Queue</div><div class="val">${h.queued_total || 0} queued · ${(S.state.dashboard.outbox && S.state.dashboard.outbox.held) || 0} held · ${h.sent_total || 0} sent · ${h.failed_total || 0} failed</div>${h.daily_limit_reached ? '<div class="subline overdue-text">daily limit reached</div>' : ''}</div>
      <div><div class="lbl">Last error</div><div class="val ${h.failing && h.last_error ? 'overdue-text' : 'muted'}">${h.last_error ? esc(h.last_error.slice(0, 200)) : '—'}</div>${h.last_error_at ? `<div class="subline">${fmtDateTime(h.last_error_at)}${h.last_error_to ? ' · ' + esc(h.last_error_to) : ''}</div>` : ''}</div>
    </div>
  </div>`;
}

function outboxStatusHtml() {
  const st = S.state, s = st.settings, h = (st.dashboard && st.dashboard.sending) || {};
  const bad = h.consecutive_failures > 0 || !!h.auto_pause_reason;
  const mode = h.auto_pause_reason ? 'AUTO-PAUSED' : s.dry_run ? 'TEST MODE — nothing sends' : s.worker_paused ? 'PAUSED' : bad ? 'FAILING' : 'LIVE — sending';
  return `<div class="card mb12" id="outbox-status">
    <div class="row">
      <span class="chip ${h.auto_pause_reason || bad ? 'chip-rejected' : (s.dry_run || s.worker_paused ? 'chip-warn' : 'chip-ok')}">${esc(mode)}</span>
      <span class="chip ${s.smtp_configured ? 'chip-ok' : 'chip-warn'}">${s.smtp_configured ? 'SMTP configured' : 'SMTP not configured'}</span>
      ${s.test_recipient ? `<span class="chip chip-warn">Redirected to ${esc(s.test_recipient)}</span>` : ''}
      <span class="pill-note">${h.sent_today || 0} sent today${h.daily_limit ? ' / ' + h.daily_limit : ''}</span>
      <span class="grow"></span>
      ${h.failed_total ? `<button class="btn sm" data-action="retry-failed">↻ Retry all failed (${h.failed_total})</button>` : ''}
      <button class="btn sm ${s.worker_paused ? 'green' : 'ghost'}" data-action="pause-worker">${s.worker_paused ? '▶ Resume sending' : '⏸ Pause sending'}</button>
      <a class="btn sm" href="#/settings">Settings</a>
    </div>
    <div class="row mt8 small">
      <span class="muted">Last successful send:</span> <span>${h.last_success_at ? fmtDateTime(h.last_success_at) + (h.last_success_to ? ' → ' + esc(h.last_success_to) : '') : 'nothing sent yet'}</span>
      <span class="muted">· Last attempt:</span> <span>${h.last_attempt_at ? fmtDateTime(h.last_attempt_at) + ' (' + esc(h.last_attempt_status) + ')' : 'none'}</span>
      <span class="muted">· ${h.queued_total || 0} queued · ${(st.dashboard.outbox && st.dashboard.outbox.held) || 0} held · ${h.failed_total || 0} failed</span>
    </div>
    ${h.last_error ? `<div class="subline mt8 ${bad ? 'overdue-text' : ''}">Last error (${fmtDateTime(h.last_error_at)}${h.last_error_to ? ', ' + esc(h.last_error_to) : ''}): ${esc(h.last_error.slice(0, 300))}</div>` : ''}
    <p class="hint mt8">${s.dry_run
      ? 'Test mode is on: queued items stay drafts. When you are ready, set up SMTP in Settings, turn test mode off (optionally with yourself as test recipient first), and the sender drains the queue.'
      : 'One email goes out every ' + esc(s.send_interval) + ' seconds. Failed messages can be retried after fixing the cause.'}</p>
  </div>`;
}

/* ----------------------------------------------------------------- router */
function parseRoute() {
  const h = (location.hash || '#/dashboard').replace(/^#\/?/, '');
  return (h.split('?')[0] || 'dashboard').toLowerCase();
}
window.addEventListener('hashchange', () => { closeDrawer(); renderRoute(); });
window.addEventListener('keydown', (e) => { if (e.key === 'Escape') closeDrawer(); });

function renderRoute() {
  S.route = parseRoute();
  if (!S.state) return;
  $$('#nav a').forEach((a) => a.classList.toggle('active', a.dataset.route === S.route));
  const view = $('#view');
  renderBanner();
  window.scrollTo(0, 0);
  switch (S.route) {
    case 'brokers': renderBrokersPage(view); break;
    case 'scan': renderScanPage(view); break;
    case 'cases': renderCasesPage(view); break;
    case 'outbox': renderOutboxPage(view); break;
    case 'inbox': renderInboxPage(view); break;
    case 'ai': renderAiPage(view); break;
    case 'templates': renderTemplatesPage(view); break;
    case 'profile': renderProfilePage(view); break;
    case 'settings': renderSettingsPage(view); break;
    default: renderDashboard(view);
  }
}

/* -------------------------------------------------------------- dashboard */
function renderDashboard(view) {
  const st = S.state, d = st.dashboard, p = st.profile, prog = d.progress;
  const pct = (n) => (prog.relevant ? Math.max(0, Math.round((n * 100) / prog.relevant)) : 0);
  const attention = d.attention || [];
  const hasRegime = !!(p.regime && p.regime !== '');
  const coveredTodo = d.todo_covered || [];
  const ver = d.verification || {};
  const verBits = [];
  if (ver.removed_cases) {
    verBits.push(`${ver.absent || 0} verified not listed`);
    if (ver.pending || 0) verBits.push(`${ver.pending} check${ver.pending === 1 ? '' : 's'} pending`);
    if (ver.still_listed || 0) verBits.push(`${ver.still_listed} still listed`);
    if (ver.blocked || 0) verBits.push(`${ver.blocked} check${ver.blocked === 1 ? '' : 's'} blocked`);
  }
  const verNote = verBits.length ? ' · ' + verBits.join(' · ') : '';

  let html = `
  <div class="page-head">
    <div>
      <h1>Dashboard</h1>
      <p class="sub">${p.full_name ? `Welcome back, ${esc(p.full_name.split(' ')[0])}. ` : ''}${hasRegime ? `Removal progress under <strong>${esc(d.regime.label)}</strong> · ` : 'Removal progress · '}${fmtDate(d.today)}</p>
    </div>
    <div class="head-actions">
      <a class="btn" href="#/brokers">Browse brokers</a>
      <a class="btn" href="#/cases">All cases</a>
    </div>
  </div>${onboardingHtml()}`;

  if (!d.profile_ready) {
    html += `<div class="banner info"><span>👤 <strong>Finish setup:</strong> add your name, email and address so requests identify you correctly.</span><span class="grow"></span><a class="btn sm primary" href="#/profile">Open profile</a></div>`;
  }

  html += `
  <div class="card">
    <div class="row between">
      <h2>Your removal progress</h2>
      <div class="row">
        <span class="pill-note">${hasRegime ? `${prog.relevant} brokers cover ${esc(d.regime.label)} · ${d.brokers.total} in registry` : `${d.brokers.total} brokers in registry — set your location in Profile to filter by law`}</span>
        <a class="pill-note" href="#/scan" style="text-decoration:none" title="Privacy health from the latest data-presence scan">🩺 Privacy health: ${d.privacy && d.privacy.score !== null && d.privacy.score !== undefined ? `${d.privacy.score}/100 · ${esc(d.privacy.grade)}` : 'not scanned yet — open Scan'}${d.privacy && d.privacy.possible ? ` · ${d.privacy.possible} to confirm` : ''}</a>
      </div>
    </div>
    <div class="progress-wrap">
      <div class="progress" role="img" aria-label="Removal progress">
        <span class="p-removed" style="width:${pct(prog.removed)}%"></span>
        <span class="p-flight" style="width:${pct(prog.in_flight)}%"></span>
        <span class="p-todo" style="width:${pct(prog.todo)}%"></span>
        <span class="p-none" style="width:${pct(prog.not_started)}%"></span>
      </div>
      <div class="legend">
        <span><i style="background:var(--green)"></i>Removed <strong>${prog.removed}</strong></span>
        <span><i style="background:var(--accent)"></i>In progress <strong>${prog.in_flight}</strong></span>
        <span><i style="background:var(--amber)"></i>Manual to-do <strong>${prog.todo}</strong></span>
        <span><i style="background:#2a3648"></i>Not started <strong>${prog.not_started}</strong></span>
      </div>
    </div>
  </div>

  ${sendingCardHtml()}

  <div class="grid cols-4 mt12">
    <div class="card stat blue"><div class="label">Awaiting reply</div><div class="value">${d.counts.sent + d.counts.replied}</div><div class="note">${d.overdue} overdue · ${d.outbox.queued} queued to send</div></div>
    <div class="card stat ${attention.length ? 'amber' : ''}"><div class="label">Needs your attention</div><div class="value">${attention.length}</div><div class="note">${d.replies} replies received · ${d.outbox.failed} failed sends</div></div>
    <div class="card stat green"><div class="label">Confirmed removed</div><div class="value">${d.counts.removed}</div><div class="note">${d.counts.rejected} refused · ${d.counts.skipped} skipped${verNote}</div></div>
    <div class="card stat"><div class="label">Drafts &amp; to-dos</div><div class="value">${d.counts.queued + d.counts.new}</div><div class="note">${d.counts.queued} queued emails · ${d.counts.new} manual opt-outs</div></div>
  </div>`;

  html += `<div class="grid cols-2 mt12">`;
  // Needs attention
  html += `<div class="card">
    <h2>Needs attention</h2>`;
  if (!attention.length) {
    html += `<div class="empty"><strong>Nothing needs you right now</strong>${prog.removed + prog.in_flight ? 'Queue more brokers or check back when deadlines approach.' : 'Start by queuing removal requests from the Brokers page.'}</div>`;
  } else {
    html += `<div class="list">`;
    for (const a of attention) {
      let desc = '';
      if (a.status === 'action_needed') desc = a.last_reply ? `“${esc(a.last_reply.slice(0, 180))}”` : 'The broker asked you to confirm or verify your request.';
      else if (a.overdue) desc = `Deadline passed on ${fmtDate(a.due_at)} — send a follow-up.`;
      else if (a.status === 'replied') desc = a.last_reply ? `“${esc(a.last_reply.slice(0, 180))}”` : 'A reply is waiting for your review.';
      else desc = 'Follow-up due.';
      html += `<div class="list-item">
        <div class="grow">
          <div class="title">${esc(a.broker_name)} ${statusChip(a.status)} ${a.overdue ? '<span class="chip chip-overdue">overdue</span>' : ''}</div>
          <div class="desc">${desc}</div>
        </div>
        <button class="btn sm" data-action="quick-removed" data-id="${a.case_id}" title="Mark as confirmed removed">Removed ✓</button>
        <button class="btn sm primary" data-action="open-case" data-id="${a.case_id}">Open</button>
      </div>`;
    }
    html += `</div>`;
  }
  html += `</div>`;

  // Manual to-dos + activity
  html += `<div class="stack">
    <div class="card">
      <h2>Manual opt-outs to do <span class="pill-note">${(d.todo || []).length} to do${coveredTodo.length ? ` · ${coveredTodo.length} covered by a parent email` : ''}</span></h2>`;
  if (!(d.todo || []).length) {
    html += `<p class="hint">${coveredTodo.length ? 'Nothing left to do by hand right now — the remaining brands are covered by a parent-company email request below.' : 'No manual opt-outs waiting. People-search sites (Spokeo, BeenVerified…) need a form filled on their site — queue them from Brokers and they land here.'}</p>`;
  } else {
    html += `<div class="list">`;
    for (const t of d.todo) {
      const link = t.opt_out_url
        ? `<a class="btn sm primary" href="${esc(t.opt_out_url)}" target="_blank" rel="noopener">Open opt-out ↗</a>`
        : `<span class="chip">no link</span>`;
      html += `<div class="list-item">
        <div class="grow"><div class="title">${esc(t.broker_name)}</div><div class="desc">${t.broker_email ? 'Also accepts email: ' + esc(t.broker_email) : 'Web form opt-out'}</div></div>
        ${link}
        <button class="btn sm green" data-action="submit-form-optout" data-id="${t.case_id}">Mark submitted</button>
        <button class="btn sm ghost" data-action="open-case" data-id="${t.case_id}">Details</button>
      </div>`;
    }
    html += `</div>`;
  }
  html += `<p class="hint mt8">🚧 <strong>Blocked at the site?</strong> Many people-search opt-out pages sit behind Cloudflare / AWS WAF bot checks (“Attention Required”, “Just a moment…”, error pages). Try a normal browser window (not private mode) with cookies + JavaScript enabled, turn off VPN/ad-blockers, or switch network (home vs mobile data). If it still blocks you, use the <strong>printable letter</strong> in the case drawer or rely on the parent company’s email request.</p>`;
  if (coveredTodo.length) {
    html += `<hr class="rule"><h3>Covered by a parent-company email request <span class="pill-note">${coveredTodo.length}</span></h3>
      <p class="hint">These sites are brands of a company that already has a removal email in your tracker — you can skip their (often bot-blocked) opt-out forms.</p>
      <div class="list">`;
    for (const t of coveredTodo) {
      const cov = t.covered_by || {};
      const st = cov.parent_case_status ? statusChip(cov.parent_case_status) : '<span class="chip chip-warn">no email request yet</span>';
      html += `<div class="list-item">
        <div class="grow"><div class="title">${esc(t.broker_name)} ${st}</div>
          <div class="desc">Operated by ${esc(cov.parent_name || 'parent company')}${cov.parent_email ? ' · ' + esc(cov.parent_email) : ''}</div></div>
        ${cov.parent_case_id ? `<button class="btn sm primary" data-action="open-case" data-id="${cov.parent_case_id}">Open parent case</button>` : ''}
        <button class="btn sm ghost" data-action="open-case" data-id="${t.case_id}">Details</button>
        <button class="btn sm ghost" data-action="skip-case" data-id="${t.case_id}">Dismiss</button>
      </div>`;
    }
    html += `</div>`;
  }
  html += `</div>
    <div class="card">
      <h2>Activity</h2>`;
  if (!(d.events || []).length) html += `<p class="hint">Nothing yet.</p>`;
  else {
    html += `<div>`;
    for (const e of d.events) {
      html += `<div class="feed-item"><span class="when">${fmtDateTime(e.at)}</span><span class="what"><span class="kind">[${esc(e.kind)}]</span> ${esc(e.detail)}</span></div>`;
    }
    html += `</div>`;
  }
  html += `</div></div></div>`;

  view.innerHTML = html;
}

/* ---------------------------------------------------------------- brokers */
function renderBrokersPage(view) {
  const b = S.brokers;
  const regimes = S.state.regimes || [];
  const profileRegime = (S.state.profile && S.state.profile.regime) || '';
  const cats = (S.state.facets && S.state.facets.categories) || [];
  const statusOpts = S.state.statuses || [];
  const opt = (v, label, cur) => `<option value="${esc(v)}" ${String(cur) === String(v) ? 'selected' : ''}>${esc(label)}</option>`;

  view.innerHTML = `
  <div class="page-head">
    <div>
      <h1>Brokers</h1>
      <p class="sub">Every broker in your local registry. Queue one or select many — email-ready brokers get a drafted request, people-search sites go to your manual to-do list.</p>
    </div>
    <div class="head-actions"><button class="btn ghost" data-action="refresh-registry">↻ Refresh CPPA registry</button></div>
  </div>
  <div class="card toolbar">
    <input id="broker-q" class="input search" type="search" placeholder="Search name, email, website, notes…" value="${esc(b.q)}">
    <select id="broker-regime" class="input">
      ${opt('', 'All regions', b.regime)}
      ${opt(profileRegime, `My region — ${(S.state.regime || {}).label || 'my regime'}`, b.regime)}
      ${regimes.filter((r) => r.key !== profileRegime).map((r) => opt(r.key, r.label, b.regime)).join('')}
    </select>
    <select id="broker-channel" class="input">
      ${opt('', 'Any method', b.channel)}
      ${opt('email', 'Email-ready', b.channel)}
      ${opt('form', 'Web form / manual', b.channel)}
    </select>
    <select id="broker-category" class="input">
      ${opt('', 'Any type', b.category)}
      ${cats.map((c) => opt(c, c, b.category)).join('')}
    </select>
    <select id="broker-status" class="input">
      ${opt('', 'Any status', b.status)}
      ${opt('none', 'Not started', b.status)}
      ${opt('todo', 'Needs you', b.status)}
      ${opt('active', 'In progress', b.status)}
      ${opt('done', 'Done', b.status)}
      ${statusOpts.map((s) => opt(s.key, s.label, b.status)).join('')}
    </select>
    <select id="broker-sort" class="input">
      ${opt('priority', 'Sort: priority', b.sort)}
      ${opt('default', 'Sort: name', b.sort)}
      ${opt('status', 'Sort: case status', b.sort)}
      ${opt('deletions', 'Sort: deletion track record', b.sort)}
    </select>
  </div>
  <div id="bulkbar"></div>
  <div id="broker-results"><div class="card"><div class="loading">Loading brokers…</div></div></div>`;
  loadBrokers();
}

function brokerParams(extra = {}) {
  const b = S.brokers;
  const p = new URLSearchParams();
  if (b.q) p.set('q', b.q);
  if (b.regime) p.set('regime', b.regime);
  if (b.channel) p.set('channel', b.channel);
  if (b.category) p.set('category', b.category);
  if (b.status) p.set('status', b.status);
  if (b.sort) p.set('sort', b.sort);
  for (const [k, v] of Object.entries(extra)) p.set(k, v);
  return p;
}

let brokerReqSeq = 0;
async function loadBrokers(append = false) {
  const b = S.brokers;
  if (!append) b.offset = 0;
  const seq = ++brokerReqSeq;
  try {
    const data = await api('/api/brokers?' + brokerParams({ limit: b.limit, offset: append ? b.items.length : 0 }));
    if (seq !== brokerReqSeq) return; // a newer filter/query won the race
    b.items = append ? b.items.concat(data.items) : data.items;
    b.total = data.total;
    b.total_available = data.total_available;
    renderBrokerResults();
  } catch (e) { if (seq === brokerReqSeq) toast(e.message, 'err'); }
}

function renderBulkbar() {
  const bar = $('#bulkbar'); if (!bar) return;
  const b = S.brokers, n = b.selected.size;
  if (!b.items.length) { bar.innerHTML = ''; return; }
  bar.className = 'bulkbar';
  bar.innerHTML = `
    <span>${n ? `<strong>${n}</strong> selected` : `<strong>${b.total}</strong> broker${b.total === 1 ? '' : 's'} match`}</span>
    ${n < b.total ? `<button class="btn sm ghost" data-action="select-all-matching">Select all ${b.total} matching</button>` : ''}
    ${n ? `<button class="btn sm ghost" data-action="clear-selection">Clear</button><span class="grow"></span><button class="btn sm primary" data-action="queue-selected">Queue ${n} selected →</button>` : '<span class="grow"></span><span class="hint">Tick brokers to queue them, or select all matching.</span>'}`;
}

function renderBrokerResults() {
  const b = S.brokers;
  const wrap = $('#broker-results'); if (!wrap) return;
  if (!b.items.length) {
    wrap.innerHTML = `<div class="card"><div class="empty"><strong>No brokers match these filters</strong>Try widening the region or clearing the search.</div></div>`;
    renderBulkbar();
    return;
  }
  const allChecked = b.items.every((x) => b.selected.has(x.id));
  let rows = '';
  for (const x of b.items) {
    const track = x.ca_delete_total
      ? `<span title="CPPA registry: deletion requests received vs. complied">${esc(x.ca_delete_complied ?? 0)}/${esc(x.ca_delete_total)}</span>${x.ca_delete_median_days != null ? `<div class="subline">median ${esc(Math.round(x.ca_delete_median_days))} days</div>` : ''}`
      : `<span class="dim">no registry data</span>`;
    const contact = x.email
      ? `<span class="mono">${esc(x.email)}</span>`
      : (x.opt_out_url || x.privacy_url ? `<a class="mono" href="${esc(x.opt_out_url || x.privacy_url)}" target="_blank" rel="noopener">${esc(x.opt_out_url || x.privacy_url)}</a>` : '<span class="dim">—</span>');
    const url = x.opt_out_url || x.privacy_url;
    const notes = [x.aka ? `Also: ${x.aka}` : '', x.notes || ''].filter(Boolean).join(' · ');
    const action = x.case_id
      ? `<button class="btn sm" data-action="open-case" data-id="${x.case_id}">Open case</button>`
      : `<button class="btn sm primary" data-action="queue" data-id="${x.id}">${x.method === 'form' ? 'Add to to-do' : 'Queue email'}</button>`;
    rows += `<tr>
      <td><input type="checkbox" class="row-check" data-id="${x.id}" ${b.selected.has(x.id) ? 'checked' : ''} aria-label="Select ${esc(x.name)}"></td>
      <td>
        <div class="b-name">${esc(x.name)} ${x.priority >= 2 ? '<span class="chip chip-crit">critical</span>' : ''}</div>
        ${x.website ? `<div class="subline"><a href="${esc(x.website)}" target="_blank" rel="noopener">${esc(x.website.replace(/^https?:\/\/(www\.)?/, ''))}</a></div>` : ''}
        ${notes ? `<div class="subline">${esc(notes.slice(0, 170))}</div>` : ''}
        ${x.exemptions ? `<div class="subline">Claims exemption: ${esc(x.exemptions)}</div>` : ''}
      </td>
      <td><span class="chip chip-${esc(x.category)}">${esc(x.category)}</span></td>
      <td>${methodChip(x.method, !!x.email)}${url ? `<div class="subline"><a href="${esc(url)}" target="_blank" rel="noopener">opt-out ↗</a></div>` : ''}</td>
      <td>${contact}</td>
      <td class="num small">${track}</td>
      <td>${x.case_status ? statusChip(x.case_status) : '<span class="dim">not started</span>'}</td>
      <td class="right">${action}</td>
    </tr>`;
  }
  const shown = b.items.length;
  wrap.innerHTML = `<div class="card table-wrap">
    <table class="table">
      <thead><tr>
        <th><input type="checkbox" id="check-page" ${allChecked ? 'checked' : ''} aria-label="Select all shown"></th>
        <th>Broker</th><th>Type</th><th>Method</th><th>Contact</th><th>Track record</th><th>Case</th><th></th>
      </tr></thead>
      <tbody>${rows}</tbody>
    </table>
    <div class="table-foot">
      <span>Showing <strong>${shown}</strong> of <strong>${b.total}</strong> matching (${b.total_available} in registry before region filter)</span>
      <span class="row">${shown < b.total ? `<button class="btn sm" data-action="load-more">Load more</button>` : ''}</span>
    </div>
  </div>`;
  renderBulkbar();
}

async function queueIds(ids, btn) {
  if (!ids.length) return;
  if (!S.state.profile_ready) { toast('Complete your profile first (name, email, address).', 'warn'); location.hash = '#/profile'; return; }
  await withBusy(btn, async () => {
    try {
      const res = await api('/api/brokers/queue', { method: 'POST', body: { ids } });
      const s = res.summary;
      const parts = [];
      if (s.queued_email) parts.push(`${s.queued_email} email request${s.queued_email > 1 ? 's' : ''} queued`);
      if (s.queued_form) parts.push(`${s.queued_form} manual opt-out${s.queued_form > 1 ? 's' : ''} added to to-do`);
      if (s.held_possible) parts.push(`${s.held_possible} held — possible match, confirm on Scan`);
      if (s.held_not_found) parts.push(`${s.held_not_found} held — no listing found`);
      if (s.already_active) parts.push(`${s.already_active} already in progress`);
      if (s.already_done) parts.push(`${s.already_done} already done`);
      if (s.error) parts.push(`${s.error} failed`);
      toast(parts.join(' · ') || 'Nothing queued', (s.error || s.held_possible || s.held_not_found) ? 'warn' : 'ok');
      if (s.held_possible || s.held_not_found) toast('Pre-send scan held some requests — open the Scan page to confirm matches or choose “Send anyway”.', 'warn');
      if (S.state.settings.dry_run && s.queued_email) toast('Test mode is on — drafts wait in the outbox. Turn it off in Settings to send.', 'warn');
      S.brokers.selected.clear();
      await refreshState();
      if (S.route === 'brokers') await loadBrokers(); else renderRoute();
      if (S.openCase) await openCaseDrawer(S.openCase.id, true);
    } catch (e) { toast(e.message, 'err'); }
  });
}

/* ------------------------------------------------------------------ cases */
function renderCasesPage(view) {
  const c = S.cases, d = S.state.dashboard;
  const tabs = [
    ['', 'All'],
    ['attention', `Needs attention${d.attention.length ? ' (' + d.attention.length + ')' : ''}`],
    ['new', `To do (${d.counts.new})`],
    ['sent', `Sent (${d.counts.sent})`],
    ['replied', `Replied (${d.counts.replied})`],
    ['action_needed', `Action needed (${d.counts.action_needed})`],
    ['removed', `Removed (${d.counts.removed})`],
    ['rejected', `Rejected (${d.counts.rejected})`],
    ['done', 'Done'],
  ];
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Cases</h1><p class="sub">Every request you have started. Open a case to see the conversation, the deadline, and what to do next.</p></div>
  </div>
  <div class="row mb12" id="case-tabs">
    ${tabs.map(([k, label]) => `<button class="btn sm ${c.status === k ? 'primary' : 'ghost'}" data-action="case-filter" data-status="${k}">${esc(label)}</button>`).join('')}
  </div>
  <div id="case-results"><div class="card"><div class="loading">Loading cases…</div></div></div>`;
  loadCases();
}

async function loadCases() {
  const wrap = $('#case-results');
  try {
    const data = await api('/api/cases?' + new URLSearchParams({ status: S.cases.status || '', limit: 300 }));
    S.cases.items = data.items; S.cases.total = data.total;
    if (!wrap) return;
    if (!data.items.length) {
      wrap.innerHTML = `<div class="card"><div class="empty"><strong>No cases here</strong>Head to the Brokers page and queue some removal requests.</div></div>`;
      return;
    }
    let rows = '';
    for (const x of data.items) {
      const reply = x.last_reply ? `<div class="quote">${esc(x.last_reply.slice(0, 160))}</div>` : '';
      const cls = x.last_classification ? `<span class="chip chip-${esc(x.last_classification === 'action_needed' ? 'action_needed' : x.last_classification === 'removed' ? 'removed' : x.last_classification === 'rejected' ? 'rejected' : 'replied')}">${esc(classLabel(x.last_classification))}</span>` : '';
      const due = !x.due_at ? '<span class="dim">—</span>'
        : x.overdue ? `<span class="overdue-text">Overdue ${Math.abs(daysUntil(x.due_at))}d</span><div class="subline">was due ${fmtDate(x.due_at)}</div>`
        : `${fmtDate(x.due_at)}<div class="subline">${daysUntil(x.due_at) === 0 ? 'due today' : 'in ' + daysUntil(x.due_at) + 'd'}</div>`;
      rows += `<tr>
        <td><span class="b-name">${esc(x.broker_name)}</span><div class="subline">${esc(x.broker_email || x.broker_opt_out_url || '')}</div></td>
        <td>${statusChip(x.status)}${x.overdue ? ' <span class="chip chip-overdue">overdue</span>' : ''}${x.followup_due ? ' <span class="chip chip-warn">follow up</span>' : ''}</td>
        <td><span class="chip chip-${esc(x.channel)}">${esc(x.channel === 'form' ? 'web form' : x.channel)}</span></td>
        <td class="num">${x.sent_at ? fmtDate(x.sent_at) : '<span class="dim">not yet</span>'}</td>
        <td class="num">${due}</td>
        <td>${cls}${reply}</td>
        <td class="right"><button class="btn sm" data-action="open-case" data-id="${x.id}">Open</button></td>
      </tr>`;
    }
    wrap.innerHTML = `<div class="card table-wrap"><table class="table">
      <thead><tr><th>Broker</th><th>Status</th><th>Channel</th><th>Sent</th><th>Deadline</th><th>Latest reply</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table>
      <div class="table-foot"><span>${data.total} case${data.total === 1 ? '' : 's'}</span></div></div>`;
  } catch (e) { toast(e.message, 'err'); }
}

/* ------------------------------------------------------------ case drawer */
async function openCaseDrawer(caseId, keepScroll = false) {
  try {
    let scroll = 0;
    if (keepScroll) { const b = $('.drawer-body'); if (b) scroll = b.scrollTop; }
    S.openCase = await api('/api/cases/' + caseId);
    if (!keepScroll) S.manualFollowup = null; // keep a manual follow-up draft when refreshing the same case
    renderDrawer();
    const root = $('#drawer-root');
    root.classList.add('open');
    if (keepScroll) { const b = $('.drawer-body'); if (b) b.scrollTop = scroll; }
  } catch (e) { toast(e.message, 'err'); }
}
function closeDrawer() {
  const root = $('#drawer-root');
  if (!root) return;
  root.classList.remove('open');
  setTimeout(() => { if (!root.classList.contains('open')) root.innerHTML = ''; }, 200);
  S.openCase = null;
}

function renderDrawer() {
  const c = S.openCase; if (!c) return;
  const root = $('#drawer-root');
  const isForm = c.channel === 'form';
  const hasEmail = !!c.broker_email;
  const done = ['removed', 'rejected', 'skipped'].includes(c.status);
  const statusOpts = (S.state.statuses || []).map((s) => `<option value="${s.key}" ${s.key === c.status ? 'selected' : ''}>${esc(s.label)} — ${esc(s.hint)}</option>`).join('');

  // actions
  let actions = '';
  if (isForm && c.status === 'new') {
    const link = c.broker_opt_out_url
      ? `<a class="btn primary" href="${esc(c.broker_opt_out_url)}" target="_blank" rel="noopener">Open opt-out page ↗</a>`
      : `<span class="chip">no opt-out link on file</span>`;
    actions += `${link}
      <button class="btn" data-action="copy-identity">Copy my details</button>
      <button class="btn green" data-action="submit-form-optout" data-id="${c.id}">Mark submitted</button>`;
    if (hasEmail) actions += `<span class="hint">This broker also accepts email: <span class="mono">${esc(c.broker_email)}</span></span>`;
  } else if (isForm && c.status !== 'new' && !done) {
    if (c.broker_opt_out_url) actions += `<a class="btn" href="${esc(c.broker_opt_out_url)}" target="_blank" rel="noopener">Open opt-out page ↗</a>`;
    actions += `<button class="btn primary" data-action="queue-followup" data-id="${c.id}">Follow up</button>`;
  } else if (!done) {
    actions += `<button class="btn primary" data-action="queue-followup" data-id="${c.id}">Send follow-up</button>`;
    actions += `<button class="btn green" data-action="quick-removed" data-id="${c.id}">Mark removed ✓</button>`;
  } else if (c.status === 'removed') {
    actions += `<span class="chip chip-removed">Confirmed removed / opted out</span>`;
  } else if (c.status === 'rejected') {
    actions += `<span class="chip chip-rejected">Refused — consider following up or complaining</span>`;
  }
  if (!isForm && c.status === 'queued') {
    actions += `<span class="hint">Request is drafted in the outbox and will send automatically when test mode is off and sending is not paused.</span>`;
  }
  actions += `<button class="btn ghost" data-action="ask-ai" data-id="${c.id}">Ask AI about this case</button>`;
  actions += `<a class="btn ghost" href="/api/cases/${c.id}/letter" target="_blank" rel="noopener">Printable letter ↗</a>`;

  const cov = c.covered_by;
  const coverBlock = cov ? `<div class="section" style="border-color:rgba(52,211,153,.35)">
      <h3>Covered by a parent-company email request</h3>
      <p class="hint">${esc(cov.note || '')}</p>
      <div class="row mt8">
        <span class="chip ${cov.parent_case_status ? 'chip-queued' : 'chip-warn'}">${esc(cov.parent_name || 'Parent company')} — ${esc(cov.parent_case_status ? statusLabel(cov.parent_case_status) : 'no email request yet')}</span>
        ${cov.parent_case_id ? `<button class="btn sm primary" data-action="open-case" data-id="${cov.parent_case_id}">Open parent case</button>` : ''}
        <button class="btn sm ghost" data-action="skip-case" data-id="${c.id}">Dismiss this brand</button>
      </div>
    </div>` : '';

  const v = c.verification;
  const vLabels = { pending: 'Check scheduled', confirmed: 'Confirmed in writing', absent: 'Not found in search', still_listed: 'Still listed — action needed', blocked: 'Auto-check blocked', manual_needed: 'No automated lookup', inconclusive: 'Inconclusive' };
  const vChips = { pending: 'chip-warn', confirmed: 'chip-ok', absent: 'chip-ok', still_listed: 'chip-rejected', blocked: 'chip-warn', manual_needed: 'chip-warn', inconclusive: 'chip-warn' };
  let verifyBlock = '';
  if (c.status === 'removed' || v) {
    let inner;
    if (!v) {
      inner = `<p class="hint">No removal check recorded yet.</p>`;
    } else {
      const methodLabel = v.method === 'manual' ? 'manual check' : v.method === 'broker_confirmation' ? 'broker confirmation' : 'automated check';
      inner = `<div class="row">
          <span class="chip ${vChips[v.status] || ''}">${esc(vLabels[v.status] || v.status)}</span>
          <span class="pill-note">${esc(methodLabel)}</span>
          ${v.status === 'pending' && v.due_at ? `<span class="pill-note">due ${fmtDate(v.due_at)}</span>` : ''}
          ${v.checked_at ? `<span class="muted small">${fmtDateTime(v.checked_at)}</span>` : ''}
        </div>
        ${v.note ? `<p class="hint mt8">${esc(v.note)}</p>` : ''}
        ${v.url ? `<div class="msg-links"><a class="btn sm link-out" href="${esc(v.url)}" target="_blank" rel="noopener noreferrer" title="${esc(v.url)}">↗ Open search page</a></div>` : ''}`;
    }
    const checkBtns = c.status === 'removed' ? `
        <div class="row mt8">
          <button class="btn sm primary" data-action="verify-case" data-id="${c.id}" data-mode="auto">${v && v.status !== 'pending' ? '↻ Run check now' : 'Check now'}</button>
          <button class="btn sm green" data-action="verify-case" data-id="${c.id}" data-mode="absent">I checked — not listed</button>
          <button class="btn sm red" data-action="verify-case" data-id="${c.id}" data-mode="still_listed">Still listed</button>
        </div>` : '';
    verifyBlock = `<div class="section" id="verify-section">
        <h3>Removal verification</h3>
        <p class="hint">When a broker confirms removal, unlist schedules a re-check of its public search for your name. People-search sites usually block automated checks (Cloudflare), so you can also open the search page and record what you see.</p>
        ${inner}${checkBtns}
      </div>`;
  }

  const messages = (c.messages || []).map((m) => {
    const cls = m.direction === 'in' ? 'in' : (m.kind === 'note' ? 'note' : 'out');
    let head = '';
    if (m.direction === 'in') {
      head = `Reply · ${fmtDateTime(m.created_at)} · from ${esc(m.from_addr || 'unknown')} ${m.classification ? `<span class="chip chip-${m.classification === 'action_needed' ? 'action_needed' : m.classification === 'removed' ? 'removed' : m.classification === 'rejected' ? 'rejected' : 'replied'}">${esc(classLabel(m.classification))}</span>` : ''}`;
    } else if (m.kind === 'note') {
      head = `Note · ${fmtDateTime(m.created_at)}`;
    } else {
      head = `${m.kind === 'form' ? 'Manual submission' : m.kind === 'followup' ? 'Follow-up sent' : 'Request sent'} · ${fmtDateTime(m.created_at)}${m.to_addr ? ' → ' + esc(m.to_addr) : ''}`;
    }
    return `<div class="msg ${cls}">
      <div class="msg-head">${head}</div>
      ${m.subject ? `<div class="small" style="font-weight:600;margin-bottom:4px">${esc(m.subject)}</div>` : ''}
      <div class="msg-body">${esc(m.body)}</div>
      ${m.direction === 'in' && (m.links || m.urls || []).length ? `<div class="msg-links">${replyLinks(m.links || m.urls)}</div>` : ''}
    </div>`;
  }).join('') || '<p class="hint">No messages yet.</p>';

  const events = (c.events || []).map((e) => `<div class="feed-item"><span class="when">${fmtDateTime(e.at)}</span><span class="what"><span class="kind">[${esc(e.kind)}]</span> ${esc(e.detail)}</span></div>`).join('');

  const preview = c.preview && !c.preview.error
    ? `<details class="fold"><summary>Preview the request this case will send</summary><pre>Subject: ${esc(c.preview.subject)}\n\n${esc(c.preview.body)}</pre></details>`
    : (c.preview && c.preview.error ? `<div class="banner test">${esc(c.preview.error)}</div>` : '');

  let followupBlock = '';
  if (S.manualFollowup) {
    followupBlock = `<div class="section">
      <h3>Follow-up message to send yourself</h3>
      <p class="hint mb8">This broker takes opt-outs by form or post, so copy this into their contact form (or print it). Then record it below so the clock resets.</p>
      <details class="fold" open><summary>Subject: ${esc(S.manualFollowup.subject)}</summary><pre>${esc(S.manualFollowup.body)}</pre></details>
      <div class="row mt8">
        <button class="btn" data-action="copy-text" data-text="${esc(S.manualFollowup.subject + '\n\n' + S.manualFollowup.body)}">Copy message</button>
        <button class="btn green" data-action="followup-done" data-id="${c.id}">Mark follow-up sent</button>
      </div>
    </div>`;
  }

  root.innerHTML = `
    <div class="drawer-overlay" data-action="close-drawer"></div>
    <aside class="drawer" role="dialog" aria-label="Case details">
      <div class="drawer-head">
        <div class="grow">
          <h2>${esc(c.broker_name)}</h2>
          <div class="row mt8">
            ${statusChip(c.status)}
            ${c.overdue ? '<span class="chip chip-overdue">overdue</span>' : ''}
            <span class="chip chip-${esc(c.broker_category)}">${esc(c.broker_category)}</span>
            <span class="chip chip-${esc(c.channel)}">${esc(c.channel === 'form' ? 'web form' : c.channel)}</span>
            ${c.broker_website ? `<a class="small" href="${esc(c.broker_website)}" target="_blank" rel="noopener">website ↗</a>` : ''}
            ${c.broker_opt_out_url ? `<a class="small" href="${esc(c.broker_opt_out_url)}" target="_blank" rel="noopener">opt-out page ↗</a>` : ''}
          </div>
        </div>
        <button class="close" data-action="close-drawer" aria-label="Close">×</button>
      </div>
      <div class="drawer-body">
        <div class="section">
          <dl class="kv">
            <dt>Email</dt><dd class="mono">${esc(c.broker_email || '—')}</dd>
            <dt>Coverage</dt><dd>${esc(c.broker_coverage || '—')}</dd>
            <dt>Sent</dt><dd>${c.sent_at ? fmtDate(c.sent_at) : 'not yet'}${c.followups ? ` · ${c.followups} follow-up${c.followups > 1 ? 's' : ''}` : ''}</dd>
            <dt>Deadline</dt><dd>${!c.due_at ? '—' : c.overdue ? `<span class="overdue-text">overdue since ${fmtDate(c.due_at)}</span>` : `${fmtDate(c.due_at)} (${daysUntil(c.due_at)} days left)`}</dd>
            <dt>Next follow-up</dt><dd>${c.next_followup_at ? fmtDate(c.next_followup_at) : '—'}</dd>
          </dl>
        </div>

        ${coverBlock}
        ${verifyBlock}

        <div class="section">
          <h3>Actions</h3>
          <div class="row">${actions}</div>
          ${isForm && c.status === 'new' ? `<p class="hint mt8">🚧 Blocked by “Attention Required” or a captcha loop? Turn off VPN and ad-blockers, allow cookies + JavaScript and open it in a normal browser window — or post the <strong>printable letter</strong> instead.</p>` : ''}
        </div>

        ${followupBlock}

        <div class="section">
          <h3>Update status</h3>
          <div class="stack">
            <select id="case-status-select" class="input">${statusOpts}</select>
            <input id="case-status-note" class="input" placeholder="Optional note (saved with the status change)">
            <div class="row"><button class="btn primary" data-action="update-status" data-id="${c.id}">Update status</button>
            <button class="btn ghost" data-action="cancel-case" data-id="${c.id}">Skip this broker</button></div>
          </div>
        </div>

        ${preview}

        <div class="section">
          <h3>Conversation</h3>
          <div class="stack">${messages}</div>
          <hr class="rule">
          <details class="fold" ${c.messages && c.messages.length ? '' : 'open'}>
            <summary>Add a note or paste a reply you received</summary>
            <form id="note-form" data-case-id="${c.id}" class="stack mt8">
              <textarea name="text" class="input" rows="2" placeholder="Note for yourself…"></textarea>
              <div class="row end"><button class="btn sm" type="submit">Add note</button></div>
            </form>
            <form id="reply-form" data-case-id="${c.id}" class="stack mt8">
              <div class="hint">Paste a reply the broker sent you (email reply, form confirmation…). It is classified automatically.</div>
              <input name="subject" class="input" placeholder="Subject (optional)">
              <textarea name="body" class="input" rows="5" placeholder="Paste the reply text here…"></textarea>
              <div class="row end"><button class="btn sm primary" type="submit">Log reply</button></div>
            </form>
          </details>
        </div>

        <details class="fold"><summary>History (${(c.events || []).length} events)</summary><div class="mt8">${events || '<span class="hint">none</span>'}</div></details>
      </div>
    </aside>`;
}

/* ----------------------------------------------------------------- outbox */
function renderOutboxPage(view) {
  const s = S.state.settings, d = S.state.dashboard;
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Outbox</h1><p class="sub">Drafted emails wait here. The sender works through them one at a time with a delay between messages (default ${esc(s.send_interval)}s).</p></div>
    <div class="head-actions">
      <button class="btn ${s.worker_paused ? 'green' : 'ghost'}" data-action="pause-worker">${s.worker_paused ? '▶ Resume sending' : '⏸ Pause sending'}</button>
    </div>
  </div>
  ${outboxStatusHtml()}
  <div id="outbox-results"><div class="card"><div class="loading">Loading outbox…</div></div></div>`;
  loadOutbox();
}

async function loadOutbox() {
  const wrap = $('#outbox-results');
  try {
    const data = await api('/api/outbox');
    S.outbox = data.items;
    if (!wrap) return;
    if (!data.items.length) { wrap.innerHTML = `<div class="card"><div class="empty"><strong>Outbox is empty</strong>Queue email-ready brokers from the Brokers page and their requests appear here.</div></div>`; return; }
    const badge = (st) => {
      const map = { queued: 'queued', sent: 'removed', failed: 'rejected', cancelled: 'skipped', test: 'action_needed', held: 'warn' };
      return `<span class="chip chip-${map[st] || 'replied'}">${esc(st)}</span>`;
    };
    let rows = '';
    for (const o of data.items) {
      const canCancel = ['queued', 'failed', 'test', 'held'].includes(o.status);
      const canRetry = ['failed', 'held'].includes(o.status);
      rows += `<tr>
        <td class="num dim">#${o.id}</td>
        <td><span class="b-name">${esc(o.broker_name || '—')}</span><div class="subline">${esc(o.kind)}</div></td>
        <td class="mono">${esc(o.test_to || o.to_addr)}${o.test_to ? `<div class="subline">for ${esc(o.to_addr)}</div>` : ''}</td>
        <td>${esc(o.subject)}${o.error ? `<div class="subline overdue-text">${esc(o.error)}</div>` : ''}
          <details class="fold mt8"><summary>View message</summary><pre>${esc(o.body)}</pre></details></td>
        <td>${badge(o.status)}<div class="subline">${o.processed_at ? fmtDateTime(o.processed_at) : 'waiting'}</div></td>
        <td class="right nowrap">
          ${o.status === 'held' ? `<a class="btn sm" href="#/scan">Scan page</a>` : ''}
          ${canRetry ? `<button class="btn sm" data-action="retry-outbox" data-id="${o.id}">Retry</button>` : ''}
          ${canCancel ? `<button class="btn sm ghost" data-action="cancel-outbox" data-id="${o.id}">Cancel</button>` : ''}
        </td>
      </tr>`;
    }
    wrap.innerHTML = `<div class="card table-wrap"><table class="table">
      <thead><tr><th>#</th><th>Broker</th><th>To</th><th>Message</th><th>Status</th><th></th></tr></thead>
      <tbody>${rows}</tbody></table>
      <div class="table-foot"><span>${data.items.length} message${data.items.length === 1 ? '' : 's'} shown · ${S.state.dashboard.outbox.queued} queued · ${S.state.dashboard.outbox.held || 0} held · ${S.state.dashboard.outbox.failed} failed</span></div></div>`;
  } catch (e) { toast(e.message, 'err'); }
}

/* ------------------------------------------------------------------ inbox */
function renderInboxPage(view) {
  const s = S.state.settings;
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Inbox</h1><p class="sub">Broker replies, matched to their cases and classified. Poll your mailbox with IMAP, or paste replies from a case's drawer.</p></div>
    <div class="head-actions"><button class="btn primary" data-action="poll-inbox">Check inbox now</button></div>
  </div>
  ${s.imap_configured ? '' : `<div class="banner info"><span>📥 IMAP is not configured yet. Add your mailbox in <a href="#/settings">Settings</a> to pull replies automatically, or paste replies into a case from the Cases page.</span></div>`}
  <div id="reply-results"><div class="card"><div class="loading">Loading replies…</div></div></div>`;
  loadReplies();
}

async function loadReplies() {
  const wrap = $('#reply-results'); if (!wrap) return;
  try {
    const data = await api('/api/replies');
    S.replies = data.items;
    if (!data.items.length) { wrap.innerHTML = `<div class="card"><div class="empty"><strong>No replies yet</strong>When a broker answers, it shows up here with a suggested classification.</div></div>`; return; }
    let html = `<div class="stack">`;
    for (const m of data.items) {
      const clsChip = m.classification ? `<span class="chip chip-${m.classification === 'action_needed' ? 'action_needed' : m.classification === 'removed' ? 'removed' : m.classification === 'rejected' ? 'rejected' : m.classification === 'acknowledged' ? 'queued' : 'replied'}">${esc(classLabel(m.classification))}</span>` : '';
      html += `<div class="card">
        <div class="row between">
          <div>
            <div class="b-name">${esc(m.broker_name || m.from_addr || 'Unknown sender')} ${clsChip}</div>
            <div class="subline">${esc(m.from_addr || '')} · ${fmtDateTime(m.created_at)} · ${esc(m.subject || '(no subject)')}</div>
          </div>
          <div class="row">
            ${replyLinks(m.links || m.urls)}
            ${m.case_id ? `<button class="btn sm" data-action="open-case" data-id="${m.case_id}">Open case</button>` : `<span class="chip">no matching case</span>`}
            ${m.case_id && !['removed', 'skipped'].includes(m.case_status) ? `<button class="btn sm green" data-action="quick-removed" data-id="${m.case_id}">Mark removed ✓</button>` : ''}
          </div>
        </div>
        <details class="fold mt8" ${data.items.indexOf(m) === 0 ? 'open' : ''}><summary>Read reply</summary><pre>${esc(m.body)}</pre></details>
      </div>`;
    }
    html += `</div>`;
    wrap.innerHTML = html;
  } catch (e) { toast(e.message, 'err'); }
}

/* -------------------------------------------------------------------- scan */
async function renderScanPage(view) {
  view.innerHTML = `<div class="card"><div class="loading">Loading scan…</div></div>`;
  try {
    S.scan = await api('/api/scan');
  } catch (e) {
    view.innerHTML = `<div class="card"><p class="muted">${esc(e.message)}</p></div>`;
    return;
  }
  drawScanPage(view);
}

function drawScanPage(view) {
  const data = S.scan; const s = data.summary || {};
  const score = s.score;
  const hasScore = score !== null && score !== undefined;
  const scoreColor = !hasScore ? 'var(--muted)' : score >= 85 ? 'var(--green)' : score >= 70 ? 'var(--amber)' : score >= 50 ? '#fb923c' : 'var(--red)';
  const gradeChip = !hasScore ? 'chip-skipped' : score >= 85 ? 'chip-ok' : score >= 70 ? 'chip-warn' : score >= 50 ? 'chip-warn' : 'chip-crit';
  const qs = data.questions || [];
  const items = data.searchable || [];
  const net = data.network || {};
  const netVia = net.via === 'solver' ? 'FlareSolverr (in-app solver setting)'
    : net.via === 'proxy' ? 'the proxy set in Settings → Removal verification — network'
    : 'direct from this container (no in-app proxy or solver)';
  let html = `
  <div class="page-head">
    <div>
      <h1>Scan</h1>
      <p class="sub">Check whether searchable sites actually list your data <strong>before</strong> any request email goes out — and see your privacy health on the open web.</p>
    </div>
    <div class="head-actions"><button class="btn primary" data-action="scan-all">↻ Scan all searchable sites</button></div>
  </div>
  <div class="grid cols-2">
    <div class="card">
      <h2>Privacy health</h2>
      <div class="score-row">
        <div class="score-num" style="color:${scoreColor}">${hasScore ? score : '—'}<span>/100</span></div>
        <div class="grow">
          <div class="row">
            <span class="chip ${gradeChip}">${esc(s.grade || 'Not scanned')}</span>
            <span class="muted small">${s.checked || 0} of ${s.checkable || 0} searchable sites checked${s.last_scan_at ? ' · last ' + fmtDateTime(s.last_scan_at) : ''}</span>
          </div>
          <div class="progress mt8" style="height:8px"><span style="width:${hasScore ? score : 0}%;background:${scoreColor}"></span></div>
          <p class="hint mt8">The more sites list your data, the lower the score: 100 = nothing found, 30 = listed everywhere we can check. Unconfirmed “possible” matches count ¾ until you answer them. Blocked or unscanned sites count neither way — the coverage line above tells you how complete the picture is.</p>
        </div>
      </div>
    </div>
    <div class="card">
      <h2>Breakdown</h2>
      <div class="sending-grid mt8">
        <div><div class="lbl">Listed (found)</div><div class="val">${s.found || 0}</div></div>
        <div><div class="lbl">Possible — ask me</div><div class="val">${s.possible || 0}</div></div>
        <div><div class="lbl">Not listed</div><div class="val">${s.not_found || 0}</div></div>
        <div><div class="lbl">Blocked / inconclusive</div><div class="val">${(s.blocked || 0) + (s.inconclusive || 0)}</div></div>
        <div><div class="lbl">Override (send anyway)</div><div class="val">${s.override || 0}</div></div>
        <div><div class="lbl">Not scanned yet</div><div class="val">${s.unscanned || 0}</div></div>
        <div><div class="lbl">Searchable sites</div><div class="val">${s.checkable || 0}</div></div>
        <div><div class="lbl">Other brokers (no lookup)</div><div class="val">${data.no_lookup || 0}</div></div>
      </div>
    </div>
  </div>
  <div class="card mt12">
    <div class="row between">
      <div>
        <h2 style="margin:0">Verification network</h2>
        <p class="hint" style="margin:4px 0 0">Scans and removal checks leave <strong>${esc(netVia)}</strong>. Test the exit IP to see what people-search sites see — e.g. confirm a VPN sidecar (gluetun) is carrying this container's traffic. A US exit gets past most geo-blocks; anything else will keep answering Blocked.</p>
      </div>
      <button class="btn sm" data-action="netcheck">Test exit IP</button>
    </div>
    <div id="netcheck-box" class="small mt8"></div>
  </div>`;

  if (qs.length) {
    html += `<div class="card mt12">
      <h2>Needs your answer <span class="pill-note">${qs.length}</span></h2>
      <p class="hint">The scan found name matches it can't safely attribute to you. Tell unlist whether each is you — the score updates and any held email request is released as soon as you confirm one.</p>
      <div class="stack mt12">`;
    for (const q of qs) {
      const sc = q.scan || {};
      html += `<div class="card" style="background:var(--bg-2)">
        <div class="row between">
          <div><span class="b-name">${esc(q.name)}</span> <span class="chip chip-warn">possible match</span></div>
          <div class="row">${sc.url ? `<a class="btn sm link-out" href="${esc(sc.url)}" target="_blank" rel="noopener noreferrer" title="${esc(sc.url)}">↗ Open search page</a>` : ''}</div>
        </div>`;
      (sc.matches || []).forEach((m, i) => {
        html += `<div class="msg mt8">
          <div class="msg-body">${esc(m.snippet)}</div>
          <div class="row mt8">
            <span class="muted small">${esc((m.reasons || []).join(' · ') || 'name match only')}</span><span class="grow"></span>
            ${m.verdict === 'me' ? '<span class="chip chip-rejected">you said: that’s me</span>' : m.verdict === 'not_me' ? '<span class="chip chip-ok">you said: not me</span>' :
              `<button class="btn sm red" data-action="scan-match" data-id="${q.broker_id}" data-index="${i}" data-verdict="me">Yes, that’s me</button>
               <button class="btn sm green" data-action="scan-match" data-id="${q.broker_id}" data-index="${i}" data-verdict="not_me">Not me</button>`}
          </div>
        </div>`;
      });
      html += `</div>`;
    }
    html += `</div></div>`;
  }

  html += `<div class="card mt12">
    <h2>Searchable sites <span class="pill-note">${items.length}</span></h2>
    <p class="hint">These brokers have a public people-search that can be checked automatically. <strong>Before any request email is sent</strong>, unlist checks here first: a found listing goes out normally · a <em>possible</em> match is held until you answer above · <em>not listed</em> is held unless you choose “Send anyway”. Blocked / inconclusive checks can't verify anything, so those requests go out as before.</p>
    <div class="list mt12">`;
  for (const it of items) {
    const sc = it.scan; const st = sc ? sc.status : 'unscanned';
    html += `<div class="list-item">
      <div class="grow">
        <div class="title">${esc(it.name)} <span class="chip ${SCAN_CHIPS[st] || ''}">${esc(SCAN_LABELS[st] || st)}</span>${it.case_id ? ' ' + statusChip(it.case_status) : ''}</div>
        <div class="desc">${sc ? esc(sc.summary || '') + (sc.checked_at ? ' · ' + fmtDateTime(sc.checked_at) : '') : 'Not scanned yet — run a scan to check this site.'}</div>
        ${sc && sc.url ? `<div class="subline"><a class="mono" href="${esc(sc.url)}" target="_blank" rel="noopener noreferrer">${esc(sc.url)}</a></div>` : ''}
        ${sc && sc.matches && sc.matches.length && st !== 'possible' ? (sc.matches || []).slice(0, 2).map((m) => `<div class="quote">${esc(m.snippet)}</div>`).join('') : ''}
      </div>
      <div class="row">
        <button class="btn sm" data-action="scan-one" data-id="${it.broker_id}">Scan now</button>
        ${['not_found', 'possible', 'inconclusive'].includes(st) ? `<button class="btn sm ghost" data-action="scan-override" data-id="${it.broker_id}" title="Queue / release a request even though the scan did not confirm your data is there">Send anyway</button>` : ''}
      </div>
    </div>`;
  }
  html += `</div>
    <p class="hint mt8">The other ${data.no_lookup || 0} brokers in the registry have no public people-search to check (marketing data brokers, credit bureaus, platforms) — requests to those go out as before. Sites that answer with Cloudflare/WAF/geo blocks show as <em>Blocked</em>: open their search link from an unblocked connection (e.g. a US VPN) and use Yes / Not me above, or set a US proxy in Settings → Removal verification — network, then Scan now.</p>
  </div>`;
  view.innerHTML = html;
}

/* ---------------------------------------------------------------- AI help */
function aiEscape(text) {
  let html = esc(text || '');
  html = html.replace(/\*\*([^*]+)\*\*/g, '<strong>$1</strong>');
  html = html.replace(/(https?:\/\/[^\s<]+)/g, '<a href="$1" target="_blank" rel="noopener noreferrer">$1</a>');
  return html.split('\n').map((line) => {
    const t = line.trim();
    if (/^[-*•]\s+/.test(t)) return '<div class="ai-li">• ' + t.replace(/^[-*•]\s+/, '') + '</div>';
    if (/^#{1,3}\s+/.test(t)) return '<div class="ai-h">' + t.replace(/^#{1,3}\s+/, '') + '</div>';
    return line ? '<div>' + line + '</div>' : '<div class="ai-gap"></div>';
  }).join('');
}

async function renderAiPage(view) {
  view.innerHTML = `<div class="card"><div class="loading">Loading AI help…</div></div>`;
  try {
    const data = await api('/api/ai/chat');
    S.ai.configured = !!data.configured; S.ai.enabled = !!data.enabled;
    S.ai.model = data.model || ''; S.ai.base_url = data.base_url || '';
    S.ai.messages = data.messages || [];
    S.ai.lastActions = null; S.ai.lastError = '';
    const cs = await api('/api/cases?limit=200');
    S.ai.cases = cs.items || [];
    if (S.ai.caseId && !S.ai.cases.some((c) => c.id === S.ai.caseId)) S.ai.caseId = null;
    // a run still in progress from before a reload is resumed once the page is drawn
    if (!S.ai.busy && sessionStorage.getItem('unlist.aiJob')) setTimeout(aiResume, 0);
  } catch (e) {
    view.innerHTML = `<div class="card"><p class="muted">${esc(e.message)}</p></div>`;
    return;
  }
  drawAiPage(view);
}

function drawAiPage(view) {
  const ai = S.ai;
  const opts = ['<option value="" ' + (!ai.caseId ? 'selected' : '') + '>Whole tracker — dashboard + needs-attention list</option>']
    .concat((ai.cases || []).map((c) => `<option value="${c.id}" ${String(ai.caseId) === String(c.id) ? 'selected' : ''}>#${c.id} ${esc((c.broker_name || '').slice(0, 42))} — ${esc(statusLabel(c.status))}</option>`)).join('');
  const bubbles = (ai.messages || []).map((m) => {
    if (m.role === 'user') return `<div class="chat-msg user"><div class="chat-who">You</div><div class="chat-body">${aiEscape(m.content)}</div></div>`;
    return `<div class="chat-msg assistant"><div class="chat-who">AI${ai.model ? ' · ' + esc(ai.model) : ''}</div><div class="chat-body">${aiEscape(m.content)}</div></div>`;
  }).join('');
  const thinking = ai.busy ? `<div class="chat-msg assistant"><div class="chat-who">AI${ai.model ? ' · ' + esc(ai.model) : ''}</div><div class="chat-body muted">Working… (the assistant can take a few minutes; you can leave this page)</div></div>` : '';
  const pending = (ai.lastActions || []).filter((a) => a.confirmation);
  const actions = (ai.lastActions && ai.lastActions.length)
    ? `<div class="chat-actions"><span class="muted small">Actions taken in the last answer:</span>${ai.lastActions.map((a) => `<span class="chip ${a.ok ? 'chip-ok' : a.ok === false ? 'chip-rejected' : 'chip-warn'}" title="${esc(a.args || '')}">${a.ok ? '✓' : a.ok === false ? '✗' : '⏳'} ${esc(a.tool)}</span>`).join('')}
        ${pending.map((a) => `<button class="btn sm green" data-action="ai-confirm" data-token="${esc(a.confirmation)}" data-tool="${esc(a.tool)}" data-case="${esc(String(a.case_id || ''))}" title="${esc(a.summary || '')}">Confirm: ${esc(a.tool)} #${esc(String(a.case_id || ''))}</button>`).join('')}
        ${pending.length ? '<span class="hint">Nothing was changed yet — these records need your confirmation. Confirm, then the assistant completes the step.</span>' : ''}</div>`
    : '';
  const err = ai.lastError ? `<div class="banner fail mt12"><span>${esc(ai.lastError)}</span></div>` : '';
  const disabled = !ai.configured || ai.busy;
  const quickCase = ai.caseId ? `<button class="btn sm" data-action="ai-quick" data-text="Look at the selected case and tell me exactly what to do next.">Explain this case</button>` : '';
  view.innerHTML = `
  <div class="page-head">
    <div>
      <h1>AI help</h1>
      <p class="sub">An assistant that can read your tracker and <strong>act</strong> on items that need attention — triage replies, change case statuses with notes, queue follow-ups. It runs on Ollama Cloud and only does what its tools allow: no web browsing, no direct email — outgoing mail goes through the outbox.</p>
    </div>
    <div class="head-actions"><button class="btn ghost" data-action="ai-clear" ${ai.messages.length ? '' : 'disabled'}>Clear conversation</button></div>
  </div>
  ${ai.configured ? '' : `<div class="banner test"><span>🔑 <strong>AI help isn't connected yet.</strong> Add your Ollama Cloud API key in Settings → AI help (or set <code>OLLAMA_API_KEY</code> in the environment), then load and pick a model.</span><span class="grow"></span><a class="btn sm" href="#/settings">Open settings</a></div>`}
  <div class="card">
    <div class="row between">
      <label class="field grow" style="flex:1;min-width:240px">Context for the assistant
        <select id="ai-case" class="input">${opts}</select>
      </label>
      <span class="chip ${ai.busy ? 'chip-warn' : ai.configured ? 'chip-ok' : 'chip-rejected'}">${ai.busy ? 'Thinking…' : ai.configured ? esc(ai.model || 'model set') : 'not connected'}</span>
    </div>
    <div id="ai-chat" class="chat mt12">${bubbles || `<div class="empty"><strong>Ask the assistant to work through what needs attention</strong>It can read every case, quote replies, mark clear outcomes (auto-acks, “no data held”, refusals, bounces), note web-form links, and queue follow-ups. It never invents facts and never emails brokers directly.</div>`}${thinking}</div>
    ${actions}${err}
    <div class="row mt12">
      <button class="btn sm" data-action="ai-quick" data-text="Review everything that needs attention. Action the clear cases (auto-acknowledgements, no-data confirmations, refusals, bounced/blocked mailboxes) and add notes for anything that needs a web form or missing information. Then summarise what you changed and what still needs me.">Handle needs-attention items</button>
      <button class="btn sm" data-action="ai-quick" data-text="What needs my attention right now? Give me a short, prioritised list.">What needs attention?</button>
      ${quickCase}
    </div>
    <form id="ai-form" class="mt12">
      <textarea id="ai-input" class="input" rows="3" placeholder="Ask the assistant… e.g. “triage case 130”, “queue follow-ups for anything overdue”, “mark case 175 as no data held”"></textarea>
      <div class="form-actions">
        <button class="btn primary" type="submit" ${disabled ? 'disabled' : ''}>Send</button>
        <span class="hint">Messages and the tracker data the assistant reads (broker replies, case details, counts) are sent to Ollama Cloud. Nothing is sent to brokers except follow-ups queued through the outbox (test mode and daily limit apply).</span>
      </div>
    </form>
  </div>`;
  const chat = $('#ai-chat');
  if (chat) chat.scrollTop = chat.scrollHeight;
}

async function aiPoll(jobId) {
  // The agent loop runs as a server-side job (it can take minutes); poll like a status feed.
  for (;;) {
    await new Promise((r) => setTimeout(r, 1500));
    const st = await api('/api/ai/chat/status?job_id=' + encodeURIComponent(jobId));
    if (st.status === 'running') continue;
    if (st.status === 'error') { const err = new Error(st.error || 'The assistant run failed'); throw err; }
    return st;
  }
}
async function aiResume() {
  // A job left running by a page reload is picked up again.
  const id = S.ai.jobId || sessionStorage.getItem('unlist.aiJob') || '';
  if (!id || S.ai.busy) return;
  S.ai.busy = true; S.ai.jobId = id;
  drawAiPage($('#view'));
  try {
    const fin = await aiPoll(id);
    if (fin.history) S.ai.messages = fin.history;
    if (fin.actions) S.ai.lastActions = fin.actions;
    if (fin.dashboard) { S.state.dashboard = fin.dashboard; await refreshState(); }
  } catch (e) {
    if (!/unknown or expired job/.test(e.message || '')) S.ai.lastError = e.message || String(e);
  } finally {
    S.ai.busy = false; S.ai.jobId = ''; sessionStorage.removeItem('unlist.aiJob');
    if (S.route === 'ai') drawAiPage($('#view'));
  }
}
async function aiSend(text) {
  const msg = (text || '').trim();
  if (!msg || S.ai.busy) return;
  if (!S.ai.configured) { toast('Connect Ollama Cloud first: Settings → AI help (API key + model).', 'warn'); return; }
  S.ai.busy = true; S.ai.lastError = ''; S.ai.lastActions = null;
  sessionStorage.removeItem('unlist.aiJob');
  S.ai.messages.push({ role: 'user', content: msg });
  drawAiPage($('#view'));
  try {
    const res = await api('/api/ai/chat', { method: 'POST', body: { message: msg, case_id: S.ai.caseId || null } });
    S.ai.jobId = res.job_id || '';
    try { sessionStorage.setItem('unlist.aiJob', S.ai.jobId); } catch (e) { /* ignore */ }
    const fin = await aiPoll(S.ai.jobId);
    S.ai.jobId = '';
    if (fin.history) S.ai.messages = fin.history;
    if (fin.actions) S.ai.lastActions = fin.actions;
    if (fin.dashboard) { S.state.dashboard = fin.dashboard; await refreshState(); }
  } catch (e) {
    S.ai.messages.pop();
    S.ai.lastError = e.message || String(e);
    toast(S.ai.lastError, 'err');
  } finally {
    S.ai.busy = false;
    if (S.route === 'ai') drawAiPage($('#view'));
  }
}

/* -------------------------------------------------------------- templates */
async function renderTemplatesPage(view) {
  view.innerHTML = `<div class="card"><div class="loading">Loading templates…</div></div>`;
  try {
    if (!S.templates.items.length) {
      const data = await api('/api/templates');
      S.templates.items = data.items;
      S.templates.labels = data.labels || {};
      S.templates.defaults = data.defaults || {};
    }
  } catch (e) { view.innerHTML = `<div class="card"><p class="muted">${esc(e.message)}</p></div>`; return; }
  drawTemplatesPage(view);
}

function tplDraft(key) {
  if (!S.templates.drafts[key]) {
    const t = S.templates.items.find((x) => x.key === key) || { subject: '', body: '' };
    S.templates.drafts[key] = { subject: t.subject, body: t.body, dirty: false };
  }
  return S.templates.drafts[key];
}

function drawTemplatesPage(view) {
  const keys = S.state.template_keys || [];
  if (!keys.find((k) => k.key === S.templates.active)) S.templates.active = keys[0]?.key || 'request_ccpa';
  const d = tplDraft(S.templates.active);
  const label = (S.templates.labels || {})[S.templates.active] || S.templates.active;
  const tabs = keys.map((k) => `<button class="btn sm ${k.key === S.templates.active ? 'primary' : 'ghost'}" data-action="template-tab" data-key="${esc(k.key)}">${esc(k.label)}${tplDraft(k.key).dirty ? ' •' : ''}</button>`).join('');
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Templates</h1><p class="sub">Every request is rendered from these templates (Jinja syntax). Change the wording, add your own paragraphs, or reset to the built-in legal text.</p></div>
  </div>
  <div class="row mb12">${tabs}</div>
  <div class="card">
    <h2>${esc(label)} ${d.dirty ? '<span class="pill-note">unsaved changes</span>' : ''}</h2>
    <form id="template-form" data-key="${esc(S.templates.active)}" class="stack mt12">
      <label class="field">Subject
        <input name="subject" class="input" value="${esc(d.subject)}">
      </label>
      <label class="field">Body
        <textarea name="body" class="input code" rows="20" spellcheck="false">${esc(d.body)}</textarea>
      </label>
      <div class="form-actions">
        <button class="btn primary" type="submit">Save template</button>
        <button class="btn" type="button" data-action="preview-template" data-key="${esc(S.templates.active)}">Preview with a broker</button>
        <button class="btn ghost" type="button" data-action="reset-template" data-key="${esc(S.templates.active)}">Reset to default</button>
      </div>
    </form>
    <hr class="rule">
    <details class="fold">
      <summary>Placeholders you can use</summary>
      <div class="grid cols-2 mt8 small muted">
        <div><code>{{ p.full_name }}</code>, <code>{{ p.identity_block }}</code>, <code>{{ p.email }}</code>, <code>{{ p.address_block }}</code>, <code>{{ p.region }}</code>, <code>{{ p.country }}</code></div>
        <div><code>{{ broker.name }}</code>, <code>{{ broker.email }}</code>, <code>{{ broker.website }}</code>, <code>{{ regime.citations }}</code>, <code>{{ regime.deadline_days }}</code>, <code>{{ regime.complaint }}</code>, <code>{{ case.sent_at }}</code>, <code>{{ case.due_at }}</code>, <code>{{ date }}</code></div>
      </div>
    </details>
  </div>
  <div id="tpl-preview" class="mt12"></div>`;
}

async function previewTemplate(btn) {
  const key = btn.dataset.key;
  const d = tplDraft(key);
  await withBusy(btn, async () => {
    try {
      if (S.templates.sampleBroker === undefined) {
        try {
          const sample = await api('/api/brokers?limit=1&sort=priority&regime=' + encodeURIComponent(S.state.profile.regime || ''));
          S.templates.sampleBroker = sample.items[0] ? sample.items[0].id : null;
        } catch (err) { S.templates.sampleBroker = null; }
      }
      const body = { key, subject: d.subject, body: d.body };
      if (S.templates.sampleBroker) body.broker_id = S.templates.sampleBroker;
      const res = await api('/api/templates/preview', { method: 'POST', body });
      const wrap = $('#tpl-preview'); if (!wrap) return;
      wrap.innerHTML = `<div class="card">
        <h2>Preview for ${esc(res.broker)}</h2>
        ${res.error ? `<div class="banner test">${esc(res.error)}</div>` : ''}
        <div class="small muted mt8">Subject</div>
        <pre class="block">${esc(res.subject)}</pre>
        <div class="small muted mt12">Body</div>
        <pre class="block">${esc(res.body)}</pre>
      </div>`;
      wrap.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
    } catch (e) { toast(e.message, 'err'); }
  });
}

/* ---------------------------------------------------------------- profile */
function renderProfilePage(view) {
  const p = S.state.profile;
  const regimes = S.state.regimes || [];
  const opt = (v, label, cur) => `<option value="${esc(v)}" ${cur === v ? 'selected' : ''}>${esc(label)}</option>`;
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Profile</h1><p class="sub">These details go into every removal request so brokers can find your records. They never leave your machine except inside the emails you choose to send.</p></div>
  </div>
  <div class="card">
    <form id="profile-form" class="form-grid">
      <label class="field span2">Full name
        <input name="full_name" class="input" value="${esc(p.full_name)}" placeholder="Jane A. Doe" autocomplete="off">
      </label>
      <label class="field">Other names / aliases <span class="tip">One per line — maiden name, nicknames, initials</span>
        <textarea name="aliases" class="input" rows="3" placeholder="Jane A. Smith&#10;J. Doe">${esc(p.aliases)}</textarea>
      </label>
      <label class="field">Date of birth <span class="tip">Optional, but helps brokers match records</span>
        <input name="dob" class="input" value="${esc(p.dob)}" placeholder="1985-03-14">
      </label>
      <label class="field">Email address
        <input name="email" class="input" type="email" value="${esc(p.email)}" placeholder="you@example.com" autocomplete="off">
      </label>
      <label class="field">Other emails <span class="tip">One per line</span>
        <textarea name="alt_emails" class="input" rows="2">${esc(p.alt_emails)}</textarea>
      </label>
      <label class="field">Phone <span class="tip">One per line</span>
        <textarea name="phone" class="input" rows="2">${esc(p.phone)}</textarea>
      </label>
      <label class="field">Street address
        <input name="address" class="input" value="${esc(p.address)}" placeholder="123 Main St" autocomplete="off">
      </label>
      <label class="field">City
        <input name="city" class="input" value="${esc(p.city)}">
      </label>
      <label class="field">State / region
        <input name="region" class="input" value="${esc(p.region)}" placeholder="CA">
      </label>
      <label class="field">Postal code
        <input name="postal" class="input" value="${esc(p.postal)}">
      </label>
      <label class="field">Country
        <input name="country" class="input" value="${esc(p.country)}" placeholder="US">
      </label>
      <label class="field span2">Legal regime <span class="tip">Which law your request cites. Leave on auto to detect from country + state.</span>
        <select name="regime" class="input">
          ${opt('', 'Auto-detect from location', p.regime)}
          ${regimes.map((r) => opt(r.key, `${r.label} — ${r.deadline_days}-day deadline, +${r.extension_days} extension`, p.regime)).join('')}
        </select>
      </label>
      <div class="span2">
        <div class="form-actions">
          <button class="btn primary" type="submit">Save profile</button>
          <span class="hint">Current regime: <strong>${esc(S.state.regime.label)}</strong> · ${esc(S.state.regime.citations)}</span>
        </div>
      </div>
    </form>
  </div>
  <div class="card">
    <h2>How your details appear in a request</h2>
    <p class="hint">This block is inserted as <code>{{ p.identity_block }}</code> in every template.</p>
    <pre class="block" id="identity-preview">${esc(S.state.identity_block || '(complete your profile to see this)')}</pre>
  </div>`;
}

async function saveProfile(form) {
  const fd = new FormData(form);
  const data = Object.fromEntries(fd.entries());
  try {
    const res = await api('/api/profile', { method: 'PUT', body: data });
    S.state.profile = res.profile;
    S.state.profile_ready = res.profile_ready;
    S.state.regime = res.regime;
    S.state.dashboard = res.dashboard;
    await refreshState();
    toast(res.rerendered ? `Profile saved — ${res.rerendered} queued draft${res.rerendered === 1 ? '' : 's'} re-rendered` : 'Profile saved', 'ok');
    renderRoute();
  } catch (e) { toast(e.message, 'err'); }
}

/* --------------------------------------------------------------- settings */
function renderSettingsPage(view) {
  const s = S.state.settings;
  const chk = (v) => (v ? 'checked' : '');
  view.innerHTML = `
  <div class="page-head">
    <div><h1>Settings</h1><p class="sub">Mailbox credentials stay in your local database (file mode 600) and are only used to send your requests and read replies.</p></div>
  </div>
  <form id="settings-form" class="stack">
    <div class="card">
      <h2>Sending mode</h2>
      <div class="stack mt12">
        <label class="check"><input type="checkbox" name="dry_run" ${chk(s.dry_run)}>
          <span>Test mode — never send; queue drafts only <small>Recommended until SMTP is verified. While on, the sender does nothing and cases stay queued.</small></span></label>
        <label class="check"><input type="checkbox" name="worker_paused" ${chk(s.worker_paused)}>
          <span>Pause sending <small>Freezes the outbox without changing test mode.</small></span></label>
        <div class="form-grid">
          <label class="field">Test recipient <span class="tip">If set, every email is redirected to this address and cases are not advanced. Use it to test the whole pipeline safely.</span>
            <input name="test_recipient" class="input" type="email" value="${esc(s.test_recipient)}" placeholder="you@example.com">
          </label>
          <label class="field">Seconds between emails <span class="tip">Be polite to mailboxes and SMTP providers. Default 4.</span>
            <input name="send_interval" class="input" type="number" min="0" max="600" value="${esc(s.send_interval)}">
          </label>
          <label class="field">Daily send limit <span class="tip">Real emails per UTC day; 0 = unlimited. Gmail free accounts allow roughly 500 recipients/day — 75 is conservative and protects your account. The queue resumes automatically the next day.</span>
            <input name="daily_limit" class="input" type="number" min="0" max="100000" value="${esc(s.daily_limit ?? 75)}">
          </label>
          <label class="field">Auto-pause after N failures in a row <span class="tip">If sending keeps failing, the worker stops instead of burning through the queue. A banner explains why; resume after fixing SMTP.</span>
            <input name="max_consecutive_failures" class="input" type="number" min="1" max="100" value="${esc(s.max_consecutive_failures ?? 5)}">
          </label>
          <label class="field">Verify removals after (days) <span class="tip">When a broker confirms removal, schedule a re-check of its public search for your name after this many days (0 = same day). People-search sites usually block automated checks; you can always run or record one manually in the case drawer.</span>
            <input name="verify_delay_days" class="input" type="number" min="0" max="60" value="${esc(s.verify_delay_days ?? 7)}">
          </label>
        </div>
      </div>
    </div>

    <div class="card">
      <h2>Removal verification — network (optional)</h2>
      <div class="form-grid mt12">
        <label class="field">Verification proxy URL <span class="tip">Optional HTTP/SOCKS proxy used only for automated removal checks (never for mail). People-search sites often block or geo-block the connection (Cloudflare “Sorry, you have been blocked”) — a US-based proxy or VPN egress fixes that; no browser trick can. Env: UNLIST_VERIFY_PROXY.</span>
          <input name="verify_proxy" class="input" type="password" value="" placeholder="${s.verify_proxy_set ? '•••••••• saved — leave blank to keep' : 'e.g. socks5://user:pass@us-host:1080'}" autocomplete="new-password">
          ${s.verify_proxy_set ? '<button class="btn sm ghost mt8" type="button" data-action="secret-delete" data-key="verify_proxy">Delete saved proxy</button>' : ''}
        </label>
        <label class="field">FlareSolverr / Byparr URL <span class="tip">Optional headless-browser solver (e.g. http://flaresolverr:8191) for automated checks. It can pass JavaScript challenges (“Just a moment…”), but not IP/geo blocks, and each check can take 30–60 s. Env: UNLIST_VERIFY_SOLVER.</span>
          <input name="verify_solver_url" class="input" value="${esc(s.verify_solver_url || '')}" placeholder="http://flaresolverr:8191">
        </label>
      </div>
      <p class="hint mt8">Automated checks already impersonate a real Chrome TLS/HTTP2 fingerprint (curl_cffi, bundled in the Docker image) and fall back to plain HTTP. <strong>cloudflared is not a Cloudflare bypass</strong> (it only tunnels traffic to your own services), so it isn't used here.</p>
    </div>

    <div class="card">
      <h2>SMTP — sending</h2>
      <div class="form-grid mt12">
        <label class="field">Sender name
          <input name="smtp_from_name" class="input" value="${esc(s.smtp_from_name)}" placeholder="Jane Doe">
        </label>
        <label class="field">Sender email
          <input name="smtp_from_email" class="input" type="email" value="${esc(s.smtp_from_email)}" placeholder="you@example.com">
        </label>
        <label class="field">Reply-to <span class="tip">Optional; defaults to sender email</span>
          <input name="reply_to" class="input" type="email" value="${esc(s.reply_to)}">
        </label>
        <label class="field">SMTP host
          <input name="smtp_host" class="input" value="${esc(s.smtp_host)}" placeholder="smtp.gmail.com">
        </label>
        <label class="field">Port
          <input name="smtp_port" class="input" type="number" value="${esc(s.smtp_port)}">
        </label>
        <label class="field">Security
          <select name="smtp_security" class="input">
            <option value="starttls" ${s.smtp_security === 'starttls' ? 'selected' : ''}>STARTTLS (port 587)</option>
            <option value="ssl" ${s.smtp_security === 'ssl' ? 'selected' : ''}>SSL/TLS (port 465)</option>
            <option value="none" ${s.smtp_security === 'none' ? 'selected' : ''}>None (localhost only)</option>
          </select>
        </label>
        <label class="field">Username
          <input name="smtp_user" class="input" value="${esc(s.smtp_user)}" placeholder="you@example.com" autocomplete="off">
        </label>
        <label class="field">Password / app password
          <input name="smtp_password" class="input" type="password" value="" placeholder="${s.smtp_password_set ? '•••••••• saved — leave blank to keep' : 'App password (not your normal password)'}" autocomplete="new-password">
          ${s.smtp_password_set ? '<button class="btn sm ghost mt8" type="button" data-action="secret-delete" data-key="smtp_password">Delete saved password</button>' : ''}
        </label>
      </div>
      <p class="hint mt8">Gmail rejects your normal account password for SMTP: enable 2-Step Verification, then create a 16-letter <strong>App Password</strong> (Google Account → Security → 2-Step Verification → App passwords) and paste it above. If sending fails, click <strong>Diagnose SMTP</strong> below — it shows the server's exact reply. Fastmail, Proton Bridge, Mailcow, etc. work the same way.</p>
    </div>
    <div id="smtp-probe"></div>

    <div class="card">
      <h2>IMAP — reading replies (optional)</h2>
      <div class="form-grid mt12">
        <label class="field">IMAP host
          <input name="imap_host" class="input" value="${esc(s.imap_host)}" placeholder="imap.gmail.com">
        </label>
        <label class="field">Port
          <input name="imap_port" class="input" type="number" value="${esc(s.imap_port)}">
        </label>
        <label class="field">Username
          <input name="imap_user" class="input" value="${esc(s.imap_user)}" autocomplete="off">
        </label>
        <label class="field">Password / app password
          <input name="imap_password" class="input" type="password" value="" placeholder="${s.imap_password_set ? '•••••••• saved — leave blank to keep' : 'App password'}" autocomplete="new-password">
          ${s.imap_password_set ? '<button class="btn sm ghost mt8" type="button" data-action="secret-delete" data-key="imap_password">Delete saved password</button>' : ''}
        </label>
        <label class="field">Mailbox
          <input name="imap_mailbox" class="input" value="${esc(s.imap_mailbox || 'INBOX')}">
        </label>
      </div>
      <p class="hint mt8">Replies are fetched read-only and matched by In-Reply-To header, broker address, or subject. Already-read mail is still fetched once (tracked by UID), so it is fine to peek in your normal mail app first.</p>
    </div>

    <div class="card">
      <h2>AI help — Ollama Cloud</h2>
      <div class="stack mt12">
        <label class="check"><input type="checkbox" name="ai_enabled" ${chk(s.ai_enabled)}>
          <span>Enable AI help <small>Adds an “AI help” page whose assistant can read your tracker and take actions on cases that need attention. Stays inactive until an API key is present.</small></span></label>
        <div class="form-grid">
          <label class="field">Ollama Cloud API key <span class="tip">Create one at ollama.com → API keys. Stored locally like the SMTP password; the environment variables OLLAMA_API_KEY / OLLAMA_MODEL / OLLAMA_BASE_URL also work (values saved here win).</span>
            <input name="ai_api_key" class="input" type="password" value="" placeholder="${s.ai_api_key_set ? '•••••••• saved — leave blank to keep' : 'Ollama Cloud API key'}" autocomplete="new-password">
            ${s.ai_api_key_set ? '<button class="btn sm ghost mt8" type="button" data-action="secret-delete" data-key="ai_api_key">Delete saved API key</button>' : ''}
          </label>
          <label class="field">Base URL <span class="tip">Ollama Cloud's hosted API (it serves /api/chat and /api/tags).</span>
            <input name="ai_base_url" class="input" value="${esc(s.ai_base_url || 'https://ollama.com')}">
          </label>
          <label class="field">Model <span class="tip">Save the key first, then “Load models” lists what it can call.</span>
            <input name="ai_model" class="input" list="ai-models-list" value="${esc(s.ai_model || '')}" placeholder="gpt-oss:120b">
            <datalist id="ai-models-list">${(S.ai.models || []).map((m) => `<option value="${esc(m)}"></option>`).join('')}</datalist>
          </label>
          <div class="field">Connection
            <div class="row"><button class="btn" type="button" data-action="ai-load-models">Load models</button><span class="hint" id="ai-models-hint">${S.ai.models ? esc(S.ai.models.length + ' model(s) found — pick one above') : ''}</span></div>
          </div>
        </div>
      </div>
      <p class="hint mt8">Get a key at ollama.com → API keys, paste it above and Save settings, then Load models, choose one and Save again. The assistant sends your messages plus the tracker data it reads to Ollama Cloud; it never receives your SMTP/IMAP passwords or the API key itself.</p>
    </div>

    <div class="card">
      <div class="row between">
        <div><h2>Registry</h2><p class="hint">The California registry is the live source for US broker contacts and their deletion track records. ${S.state.seed ? `Seed imported ${fmtDateTime(S.state.seed.at)} (${S.state.seed.ca} registry rows, ${S.state.seed.people_search} people-search, ${S.state.seed.intl} international).` : ''}</p></div>
        <button class="btn" type="button" data-action="refresh-registry">↻ Refresh CPPA registry</button>
      </div>
    </div>

    <div class="form-actions">
      <button class="btn primary" type="submit">Save settings</button>
      <button class="btn" type="button" data-action="probe-smtp">Diagnose SMTP</button>
      <button class="btn" type="button" data-action="test-email">Send test email</button>
      <span class="hint">Diagnose checks connect → EHLO → STARTTLS → login and shows the server's reply. Passwords are never shown again after saving.</span>
    </div>
  </form>
  <div class="card">
    <h2>API access</h2>
    <p class="hint">Every request to this app's API must carry the token below (the UI stores it in this browser). It was printed once in the server startup log and is kept in <code>api_token</code> (0600) in the data folder, or set with <code>UNLIST_API_TOKEN</code>. Show it only on a screen you trust — anyone with it can change your settings.</p>
    <pre class="block" id="api-token-box">loading…</pre>
  </div>`;
  api('/api/token').then((r) => {
    const box = $('#api-token-box');
    if (box) box.textContent = r.token + '   (file: ' + r.token_file + ')';
  }).catch(() => {});
}

async function saveSettings(form) {
  const fd = new FormData(form);
  const data = Object.fromEntries(fd.entries());
  data.dry_run = form.querySelector('[name=dry_run]').checked;
  data.worker_paused = form.querySelector('[name=worker_paused]').checked;
  data.smtp_password = form.querySelector('[name=smtp_password]').value;
  data.imap_password = form.querySelector('[name=imap_password]').value;
  data.ai_enabled = form.querySelector('[name=ai_enabled]').checked;
  data.ai_api_key = form.querySelector('[name=ai_api_key]').value;
  data.verify_proxy = form.querySelector('[name=verify_proxy]').value;
  try {
    const res = await api('/api/settings', { method: 'PUT', body: data });
    S.state.settings = res.settings;
    S.state = await api('/api/state');
    updateChrome();
    toast('Settings saved', 'ok');
    renderRoute();
  } catch (e) { toast(e.message, 'err'); }
}

/* ---------------------------------------------------------- global events */
document.addEventListener('click', async (e) => {
  const el = e.target.closest('[data-action]');
  if (!el) return;
  const act = el.dataset.action;
  const id = el.dataset.id;
  try {
    switch (act) {
      case 'open-case': openCaseDrawer(Number(id)); break;
      case 'close-drawer': closeDrawer(); break;
      case 'queue': await queueIds([Number(id)], el); break;
      case 'queue-selected': await queueIds(Array.from(S.brokers.selected), el); break;
      case 'clear-selection': S.brokers.selected.clear(); renderBrokerResults(); break;
      case 'select-all-matching': {
        await withBusy(el, async () => {
          const data = await api('/api/brokers/ids?' + brokerParams());
          data.ids.forEach((x) => S.brokers.selected.add(x));
          renderBrokerResults();
          toast(`Selected ${data.ids.length} brokers`, 'ok');
        });
        break;
      }
      case 'load-more': await loadBrokers(true); break;
      case 'refresh-registry': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/brokers/refresh', { method: 'POST' });
            toast(`Registry refreshed: ${res.counts.added} added, ${res.counts.updated} updated · ${res.broker_count} brokers`, 'ok');
            await refreshState();
            if (S.route === 'brokers') await loadBrokers(); else renderRoute();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'case-filter': S.cases.status = el.dataset.status || ''; renderCasesPage($('#view')); break;
      case 'quick-removed': {
        await withBusy(el, async () => {
          await api(`/api/cases/${id}/status`, { method: 'POST', body: { status: 'removed' } });
          toast('Marked as removed', 'ok');
          await refreshState();
          if (S.openCase) await openCaseDrawer(Number(id), true);
          await rerenderList();
          if (S.route === 'dashboard' || S.route === 'inbox') renderRoute();
        });
        break;
      }
      case 'update-status': {
        const c = S.openCase; if (!c) break;
        const sel = $('#case-status-select'), note = $('#case-status-note');
        await withBusy(el, async () => {
          const res = await api(`/api/cases/${c.id}/status`, { method: 'POST', body: { status: sel.value, note: note ? note.value : '' } });
          S.openCase = res.case; S.state.dashboard = res.dashboard;
          await refreshState();
          renderDrawer();
          await rerenderList();
          toast(`Status set to ${statusLabel(sel.value)}`, 'ok');
        });
        break;
      }
      case 'cancel-case': {
        const c = S.openCase; if (!c) break;
        await withBusy(el, async () => {
          await api(`/api/cases/${c.id}/status`, { method: 'POST', body: { status: 'skipped', note: 'Skipped by user' } });
          toast('Marked as skipped', 'ok');
          await refreshState(); closeDrawer(); await rerenderList();
        });
        break;
      }
      case 'submit-form-optout': {
        await withBusy(el, async () => {
          await api(`/api/cases/${id}/submit`, { method: 'POST', body: {} });
          toast('Marked as submitted — the response deadline now runs', 'ok');
          await refreshState();
          if (S.openCase) await openCaseDrawer(Number(id), true);
          await rerenderList();
        });
        break;
      }
      case 'queue-followup': {
        await withBusy(el, async () => {
          const res = await api(`/api/cases/${id}/followup`, { method: 'POST', body: {} });
          if (res.mode === 'manual') {
            S.manualFollowup = { subject: res.subject, body: res.body };
            toast('Copy the follow-up text to the broker, then mark it sent', 'ok');
          } else {
            S.manualFollowup = null;
            toast(res.already ? 'Follow-up is already queued' : 'Follow-up queued in the outbox', 'ok');
            if (S.state.settings.dry_run) toast('Test mode is on — the follow-up waits in the outbox.', 'warn');
          }
          await refreshState();
          await openCaseDrawer(Number(id), true);
          await rerenderList();
        });
        break;
      }
      case 'followup-done': {
        await withBusy(el, async () => {
          await api(`/api/cases/${id}/followup_done`, { method: 'POST', body: {} });
          S.manualFollowup = null;
          toast('Follow-up recorded', 'ok');
          await refreshState();
          await openCaseDrawer(Number(id), true);
          await rerenderList();
        });
        break;
      }
      case 'copy-identity': {
        try { await navigator.clipboard.writeText(S.state.identity_block || ''); toast('Your details copied to the clipboard', 'ok'); }
        catch (err) { toast('Could not copy — select the text from the Profile page instead', 'err'); }
        break;
      }
      case 'copy-text': {
        try { await navigator.clipboard.writeText(el.dataset.text || ''); toast('Copied to the clipboard', 'ok'); }
        catch (err) { toast('Could not copy automatically', 'err'); }
        break;
      }
      case 'poll-inbox': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/inbox/poll', { method: 'POST' });
            toast(`Fetched ${res.fetched} message(s): ${res.matched} matched to cases, ${res.new} unmatched, ${res.duplicates} duplicate(s)`, 'ok');
            await refreshState(); await loadReplies();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'cancel-outbox': {
        await withBusy(el, async () => {
          await api(`/api/outbox/${id}/cancel`, { method: 'POST' });
          toast('Draft cancelled', 'ok');
          await refreshState(); await loadOutbox();
        });
        break;
      }
      case 'retry-outbox': {
        await withBusy(el, async () => {
          await api(`/api/outbox/${id}/retry`, { method: 'POST' });
          toast('Requeued — the sender will retry it', 'ok');
          await refreshState(); await loadOutbox();
        });
        break;
      }
      case 'retry-failed': {
        const h = S.state.dashboard.sending || {};
        if (!h.failed_total) break;
        if (!confirm(`Requeue all ${h.failed_total} failed messages? They will be sent again with the current SMTP settings.`)) break;
        await withBusy(el, async () => {
          try {
            const res = await api('/api/outbox/retry_failed', { method: 'POST' });
            toast(`Requeued ${res.requeued} failed message${res.requeued === 1 ? '' : 's'}`, 'ok');
            await refreshState();
            if (S.route === 'outbox') renderOutboxPage($('#view')); else renderRoute();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'pause-worker': {
        await withBusy(el, async () => {
          const res = await api('/api/worker/pause', { method: 'POST', body: { paused: !S.state.settings.worker_paused } });
          S.state.settings = res.settings;
          S.state = await api('/api/state');
          updateChrome();
          toast(S.state.settings.worker_paused ? 'Sending paused' : 'Sending resumed', 'ok');
          if (S.route === 'outbox') renderOutboxPage($('#view'));
          else renderRoute();
        });
        break;
      }
      case 'probe-smtp': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/settings/probe-smtp', { method: 'POST' });
            const rows = (res.steps || []).map((st) => `<div class="feed-item"><span class="when">${st.ok ? '✓ ok' : '✗ FAILED'}</span><span class="what ${st.ok ? '' : 'overdue-text'}"><strong>${esc(st.name)}</strong> — ${esc(st.detail || '')}</span></div>`).join('');
            const box = $('#smtp-probe');
            if (box) {
              box.innerHTML = `<div class="card mt12">
                <div class="row between"><h2>SMTP diagnosis</h2><span class="chip ${res.ok ? 'chip-ok' : 'chip-rejected'}">${res.ok ? 'login accepted' : 'not working'}</span></div>
                <div class="mt8">${rows}</div>
                ${res.server_reply ? `<div class="small muted mt8">Server reply</div><pre class="block">${esc(res.server_reply)}</pre>` : ''}
                ${res.hint ? `<div class="banner ${res.ok ? 'info' : 'fail'} mt12"><span>${esc(res.hint)}</span></div>` : ''}
                ${!res.ok && !res.hint ? `<div class="banner fail mt12"><span>${esc(res.error || 'SMTP check failed')}</span></div>` : ''}
              </div>`;
              box.scrollIntoView({ behavior: 'smooth', block: 'nearest' });
            }
            toast(res.ok ? 'SMTP login accepted — sending should work' : (res.error || 'SMTP check failed'), res.ok ? 'ok' : 'err');
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'test-email': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/settings/test-email', { method: 'POST' });
            toast(`Test email sent to ${res.to} — check that mailbox`, 'ok');
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'netcheck': {
        await withBusy(el, async () => {
          try {
            const r = await api('/api/scan/netcheck', { method: 'POST' });
            const box = $('#netcheck-box');
            if (box) {
              if (r.ok) {
                box.innerHTML = `<div class="banner ${r.is_us ? 'info' : 'fail'}" style="margin:0"><span><strong>Exit IP ${esc(r.ip)}</strong> · ${esc(r.country || r.country_code)}${r.city ? ' · ' + esc(r.city) : ''}${r.isp ? ' · ' + esc(r.isp) : ''} — via ${esc(r.via)} · ${r.is_us ? 'US exit ✓' : 'not a US IP: people-search sites will keep answering Blocked'}</span></div>`;
              } else {
                box.innerHTML = `<div class="banner fail" style="margin:0"><span>${esc(r.error || 'Network check failed')}</span></div>`;
              }
            }
            toast(r.ok ? `Exit IP ${r.ip} (${r.country || r.country_code})` : (r.error || 'Network check failed'), r.ok && r.is_us ? 'ok' : 'warn');
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'scan-all': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/scan/run', { method: 'POST', body: {} });
            const counts = {};
            (res.results || []).forEach((r) => { counts[r.status] = (counts[r.status] || 0) + 1; });
            toast((res.results || []).length ? `Scanned ${res.results.length} site(s): ` + Object.entries(counts).map(([k, v]) => `${v} ${SCAN_LABELS[k] || k}`).join(' · ') : 'No searchable sites to scan', 'ok');
            if (res.dashboard) { S.state.dashboard = res.dashboard; await refreshState(); }
            await renderScanPage($('#view'));
            await rerenderList();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'scan-one': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/scan/run', { method: 'POST', body: { broker_ids: [Number(id)] } });
            const r = (res.results || [])[0];
            toast(r ? `${r.name}: ${SCAN_LABELS[r.status] || r.status}` : 'Nothing scanned', r && r.status === 'found' ? 'warn' : 'ok');
            if (res.dashboard) { S.state.dashboard = res.dashboard; await refreshState(); }
            await renderScanPage($('#view'));
            await rerenderList();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'scan-match': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/scan/match', { method: 'POST', body: { broker_id: Number(id), index: Number(el.dataset.index), verdict: el.dataset.verdict } });
            const st = (res.scan || {}).status;
            toast(st === 'found' ? 'Confirmed — marked as listed; held requests released' : st === 'not_found' ? 'Noted — marked as not listed for you' : 'Answer saved', 'ok');
            if (res.dashboard) { S.state.dashboard = res.dashboard; await refreshState(); }
            await renderScanPage($('#view'));
            await rerenderList();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'scan-override': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/scan/override', { method: 'POST', body: { broker_id: Number(id) } });
            toast(res.queued ? 'Override saved — request queued despite the scan' : 'Override saved — held requests released', 'ok');
            if (res.dashboard) { S.state.dashboard = res.dashboard; await refreshState(); }
            await renderScanPage($('#view'));
            await rerenderList();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'verify-case': {
        const mode = el.dataset.mode || 'auto';
        await withBusy(el, async () => {
          try {
            const res = await api(`/api/cases/${id}/verify`, { method: 'POST', body: { mode } });
            const st = (res.verification || {}).status;
            const msgs = {
              absent: 'Recorded: not found in the search — looks removed',
              still_listed: 'Recorded: still listed — case reopened for a follow-up',
              blocked: 'Automated check was blocked — open the search page and record what you see',
              manual_needed: 'No automated lookup for this broker — check it manually',
              inconclusive: 'Check was inconclusive — open the search page and record what you see',
              confirmed: 'Confirmed in writing',
              pending: 'Check scheduled',
            };
            toast(msgs[st] || 'Verification recorded', st === 'still_listed' ? 'warn' : 'ok');
            if (res.dashboard) { S.state.dashboard = res.dashboard; await refreshState(); }
            await openCaseDrawer(Number(id), true);
            await rerenderList();
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'skip-case': {
        await withBusy(el, async () => {
          await api(`/api/cases/${id}/status`, { method: 'POST', body: { status: 'skipped', note: 'Covered by parent company email request' } });
          toast('Dismissed — covered by the parent company email request', 'ok');
          closeDrawer();
          await refreshState();
          if (S.route === 'cases') renderCasesPage($('#view')); else renderRoute();
        });
        break;
      }
      case 'ai-quick': await aiSend(el.dataset.text || ''); break;
      case 'ask-ai': {
        S.ai.caseId = Number(id); closeDrawer();
        if (location.hash === '#/ai') renderRoute(); else location.hash = '#/ai';
        break;
      }
      case 'set-token': { if (askApiToken()) bootstrap(); break; }
      case 'onboarding-dismiss': {
        try { await api('/api/onboarding/dismiss', { method: 'POST' }); if (S.onboarding) S.onboarding.dismissed = true; renderRoute(); } catch (err) { toast(err.message, 'err'); }
        break;
      }
      case 'secret-delete': {
        const key = el.dataset.key;
        if (!confirm(`Delete the saved ${key.replace(/_/g, ' ')} from this server? (Blank in the form keeps it.)`)) break;
        await withBusy(el, async () => {
          try {
            const res = await api('/api/settings', { method: 'PUT', body: { [key]: null } });
            S.state.settings = res.settings; S.state = await api('/api/state'); updateChrome(); renderRoute();
            toast('Saved secret deleted', 'ok');
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'ai-confirm': {
        await withBusy(el, async () => {
          try {
            const r = await api('/api/ai/confirm', { method: 'POST', body: { confirmation: el.dataset.token } });
            toast('Confirmed — asking the assistant to complete it', 'ok');
            await aiSend(`The user confirmed the pending ${r.tool} for case #${r.case_id} in the app (confirmation ${r.confirmation}). Complete that one recorded step now.`);
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'ai-clear': {
        if (!confirm('Clear the AI conversation history?')) break;
        try {
          await api('/api/ai/clear', { method: 'POST' });
          S.ai.messages = []; S.ai.lastActions = null; S.ai.lastError = '';
          if (S.route === 'ai') drawAiPage($('#view'));
          toast('Conversation cleared', 'ok');
        } catch (err) { toast(err.message, 'err'); }
        break;
      }
      case 'ai-load-models': {
        await withBusy(el, async () => {
          try {
            const res = await api('/api/ai/models', { method: 'POST' });
            S.ai.models = res.models || [];
            toast(res.count ? `${res.count} model(s) available: ${S.ai.models.slice(0, 5).join(', ')}${res.count > 5 ? ' …' : ''}` : 'No models returned by this key', res.count ? 'ok' : 'warn');
            const dl = $('#ai-models-list'); if (dl) dl.innerHTML = S.ai.models.map((m) => `<option value="${esc(m)}"></option>`).join('');
            const hint = $('#ai-models-hint'); if (hint) hint.textContent = res.count ? `${res.count} model(s) found — pick one above` : 'no models found';
          } catch (err) { toast(err.message, 'err'); }
        });
        break;
      }
      case 'template-tab': {
        S.templates.active = el.dataset.key;
        drawTemplatesPage($('#view'));
        break;
      }
      case 'preview-template': await previewTemplate(el); break;
      case 'reset-template': {
        const key = el.dataset.key;
        if (!confirm('Reset this template to the built-in wording? Your edits for this template will be lost.')) break;
        try {
          const tpl = await api(`/api/templates/${key}/reset`, { method: 'POST' });
          const idx = S.templates.items.findIndex((x) => x.key === key);
          if (idx >= 0) S.templates.items[idx] = tpl;
          delete S.templates.drafts[key];
          const rer = tpl.rerendered || 0;
          toast(rer ? `Template reset — ${rer} queued draft${rer === 1 ? '' : 's'} re-rendered` : 'Template reset to default', 'ok');
          drawTemplatesPage($('#view'));
        } catch (err) { toast(err.message, 'err'); }
        break;
      }
      default: break;
    }
  } catch (err) {
    toast(err.message || String(err), 'err');
  }
});

document.addEventListener('submit', async (e) => {
  const form = e.target;
  try {
    if (form.id === 'profile-form') { e.preventDefault(); await saveProfile(form); }
    else if (form.id === 'settings-form') { e.preventDefault(); await saveSettings(form); }
    else if (form.id === 'template-form') {
      e.preventDefault();
      const key = form.dataset.key;
      const subject = form.querySelector('[name=subject]').value;
      const bodyText = form.querySelector('[name=body]').value;
      const tpl = await api(`/api/templates/${key}`, { method: 'PUT', body: { subject, body: bodyText } });
      const idx = S.templates.items.findIndex((x) => x.key === key);
      if (idx >= 0) S.templates.items[idx] = tpl;
      S.templates.drafts[key] = { subject, body: bodyText, dirty: false };
      const rer = tpl.rerendered || 0;
      toast(rer ? `Template saved — ${rer} queued draft${rer === 1 ? '' : 's'} re-rendered` : 'Template saved', 'ok');
      drawTemplatesPage($('#view'));
    }
    else if (form.id === 'ai-form') {
      e.preventDefault();
      const input = $('#ai-input');
      const text = input ? input.value : '';
      if (text.trim()) { if (input) input.value = ''; await aiSend(text); }
    }
    else if (form.id === 'note-form') {
      e.preventDefault();
      const id = form.dataset.caseId;
      const text = form.querySelector('[name=text]').value.trim();
      if (!text) return;
      await api(`/api/cases/${id}/note`, { method: 'POST', body: { text } });
      toast('Note added', 'ok');
      await openCaseDrawer(Number(id), false);
    }
    else if (form.id === 'reply-form') {
      e.preventDefault();
      const id = form.dataset.caseId;
      const subject = form.querySelector('[name=subject]').value;
      const body = form.querySelector('[name=body]').value.trim();
      if (!body) { toast('Paste the reply text first', 'warn'); return; }
      const res = await api(`/api/cases/${id}/reply`, { method: 'POST', body: { subject, body } });
      const r = res.result || {};
      S.state.dashboard = res.dashboard;
      toast(`Reply logged — classified as “${classLabel(r.classification)}”${r.status ? ', case is now ' + statusLabel(r.status) : ''}`, 'ok');
      await refreshState();
      await openCaseDrawer(Number(id), true);
      await rerenderList();
    }
  } catch (err) { toast(err.message || String(err), 'err'); }
});

document.addEventListener('change', (e) => {
  const t = e.target;
  if (t.classList.contains('row-check')) {
    const bid = Number(t.dataset.id);
    if (t.checked) S.brokers.selected.add(bid); else S.brokers.selected.delete(bid);
    renderBulkbar();
    return;
  }
  if (t.id === 'check-page') {
    S.brokers.items.forEach((x) => { if (t.checked) S.brokers.selected.add(x.id); else S.brokers.selected.delete(x.id); });
    renderBrokerResults();
    return;
  }
  if (t.id === 'ai-case') { S.ai.caseId = t.value ? Number(t.value) : null; drawAiPage($('#view')); return; }
  const filterMap = { 'broker-regime': 'regime', 'broker-channel': 'channel', 'broker-category': 'category', 'broker-status': 'status', 'broker-sort': 'sort' };
  if (filterMap[t.id]) {
    S.brokers[filterMap[t.id]] = t.value;
    loadBrokers();
  }
});

document.addEventListener('input', (e) => {
  const t = e.target;
  if (t.id === 'broker-q') {
    const run = debounce(() => { S.brokers.q = t.value.trim(); loadBrokers(); }, 280);
    run();
    return;
  }
  if (t.closest && t.closest('#template-form')) {
    const form = t.closest('#template-form');
    const key = form.dataset.key;
    const d = tplDraft(key);
    if (t.name === 'subject') d.subject = t.value;
    if (t.name === 'body') d.body = t.value;
    d.dirty = true;
  }
});

/* helper: re-render the list behind the drawer (cases page etc.) */
async function rerenderList() {
  if (S.route === 'cases' && $('#case-results')) { renderCasesPage($('#view')); }
  else if (S.route === 'outbox' && $('#outbox-results')) { await loadOutbox(); }
  else if (S.route === 'inbox' && $('#reply-results')) { await loadReplies(); }
  else if (S.route === 'brokers' && $('#broker-results')) { await loadBrokers(); }
}

/* keep "is it sending?" live: refresh the sending card / outbox status every few seconds */
async function pollSending() {
  if (!S.state || document.hidden) return;
  if (!['dashboard', 'outbox'].includes(S.route)) return;
  try {
    const sig = (d) => JSON.stringify([d.counts, d.outbox, d.sending && d.sending.failed_total, d.sending && d.sending.sent_total, d.attention && d.attention.length]);
    const before = sig(S.state.dashboard);
    const st = await api('/api/state');
    const after = sig(st.dashboard);
    S.state = st;
    updateChrome();
    if (S.route === 'dashboard') {
      if (before !== after) renderDashboard($('#view'));
      else { const el = $('#sending-card'); if (el) el.outerHTML = sendingCardHtml(); }
    } else if (S.route === 'outbox') {
      const el = $('#outbox-status'); if (el) el.outerHTML = outboxStatusHtml();
      if (before !== after) loadOutbox();
    }
  } catch (e) { /* polling failures are not worth a toast */ }
}
setInterval(pollSending, 4000);

bootstrap();
