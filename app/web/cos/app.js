/* Chief of Staff 2.0, the screens.
 *
 * Plain JS on purpose: no build step, served by the API at /cos/. Every screen is ONE call to
 * /api/v2; every change goes through the engine and comes back on the live stream, so whatever
 * anyone changes, anywhere (this page or the old one), every open screen shows it within a second.
 *
 * Safety: server data only ever reaches the page as text (textContent), never as HTML.
 */
'use strict';

const API = '/api/v2';
const TOKEN_KEY = 'cos2.token';
let DAY_START = 8 * 60, DAY_END = 21 * 60;             // the team timeline: 08:00 to 21:00, stretched to cover the day
/** Widen the window so early starts and late evenings still show. */
function fitDay() {
  let lo = 8 * 60, hi = 21 * 60;
  const now = minutesOfDay(new Date());
  hi = Math.max(hi, Math.min(24 * 60, Math.ceil((now + 30) / 60) * 60));
  for (const p of (S.team ? S.team.people : [])) for (const s of p.strip) {
    const a = ts(s.started_at);
    if (istDay(a) === S.me.today) lo = Math.min(lo, Math.floor(minutesOfDay(a) / 60) * 60);
  }
  DAY_START = lo; DAY_END = hi;
}
const STATES = { not_started: 'Not started', in_progress: 'In progress', paused: 'Paused', completed: 'Completed' };
const EVENT_TYPES = ['task.created', 'task.updated', 'task.started', 'task.paused', 'task.completed', 'task.reopened',
  'task.state', 'task.moved', 'task.handed_over', 'task.blocked', 'task.unblocked', 'task.deleted', 'task.priority',
  'task.priority_ack', 'task.private', 'task.shared', 'task.commented', 'session.added', 'session.edited',
  'session.deleted', 'session.removed', 'message.posted', 'message.read', 'message.withdrawn', 'runway.changed',
  'pin.changed', 'task.planned', 'task.linked', 'resync', 'bye'];

const S = {
  token: localStorage.getItem(TOKEN_KEY), me: null, view: 'day', person: null,
  team: null, prio: null, activity: [], messages: [], day: null, sheet: null, runway: null,
  panel: null, panelCode: null, live: 'off', lastEvent: null, fresh: new Set(),
  sheetFilter: { state: 'open', owner: '', q: '', late: false },
  foldPrio: localStorage.getItem('cos2.foldPrio') === '1', ahead: 12,
  dayDate: null, prioMine: null, planQ: '', drag: null, tree: null,
};

/* ================================================================== small tools */

const ICON = {
  play: '<svg viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><path d="M3 1.8v8.4c0 .5.5.8.9.5l6.3-4.2c.4-.3.4-.8 0-1.1L3.9 1.3c-.4-.3-.9 0-.9.5z"/></svg>',
  pause: '<svg viewBox="0 0 12 12" fill="currentColor" aria-hidden="true"><rect x="2.5" y="2" width="2.6" height="8" rx=".8"/><rect x="6.9" y="2" width="2.6" height="8" rx=".8"/></svg>',
  check: '<svg viewBox="0 0 12 12" fill="none" stroke="currentColor" stroke-width="1.8" aria-hidden="true"><path d="M2.5 6.3l2.3 2.3 4.7-5"/></svg>',
  search: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><circle cx="7" cy="7" r="4.6"/><path d="M10.4 10.4l3.3 3.3"/></svg>',
  close: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M4 4l8 8M12 4l-8 8"/></svg>',
  plus: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M8 3v10M3 8h10"/></svg>',
  mail: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="2" y="3.5" width="12" height="9" rx="1.5"/><path d="M2.5 4.5L8 8.6l5.5-4.1"/></svg>',
  lock: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.5" aria-hidden="true"><rect x="3.5" y="7" width="9" height="6.5" rx="1.2"/><path d="M5.5 7V5a2.5 2.5 0 015 0v2"/></svg>',
  menu: '<svg class="icon" viewBox="0 0 16 16" fill="none" stroke="currentColor" stroke-width="1.6" aria-hidden="true"><path d="M2.5 4.5h11M2.5 8h11M2.5 11.5h11"/></svg>',
};

/** h('div', {class: 'x', onclick: f}, 'text', child) -> element. Strings become text nodes. */
function h(tag, attrs, ...kids) {
  const el = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') el.className = v;
    else if (k === 'html') el.innerHTML = v;            // only ever our own constant icons
    else if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'dataset') Object.assign(el.dataset, v);
    else if (k === 'value') el.value = v;
    else el.setAttribute(k, v === true ? '' : v);
  }
  for (const kid of kids.flat()) if (kid != null && kid !== false) el.append(kid instanceof Node ? kid : String(kid));
  return el;
}
const $ = (sel, root = document) => root.querySelector(sel);
const $$ = (sel, root = document) => [...root.querySelectorAll(sel)];
/** replaceChildren that skips null/false (optional parts of a screen). */
const put = (el, ...kids) => el.replaceChildren(...kids.flat().filter(k => k != null && k !== false));
const initials = (name) => (name || '?').split(/\s+/).filter(Boolean).slice(0, 2).map(w => w[0].toUpperCase()).join('');
const firstName = (name) => (name || '').split(/\s+/)[0];

/** Old tables store UTC without a zone; treat a bare timestamp as UTC. */
function ts(s) { if (!s) return null; return new Date(/[zZ]|[+-]\d\d:?\d\d$/.test(s) ? s : s + 'Z'); }
const IST = 'Asia/Kolkata';
const timeOf = (d) => d.toLocaleTimeString('en-IN', { hour: '2-digit', minute: '2-digit', hour12: false, timeZone: IST });
function minutesOfDay(d) { const [hh, mm] = timeOf(d).split(':').map(Number); return hh * 60 + mm; }
function istDay(d) { return d.toLocaleDateString('en-CA', { timeZone: IST }); }
function ago(s) {
  const d = ts(s); if (!d) return '';
  const m = Math.round((Date.now() - d) / 60000);
  if (m < 1) return 'just now';
  if (m < 60) return `${m}m ago`;
  if (istDay(d) === S.me.today) return timeOf(d);
  return d.toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: IST });
}
function mins(m) {
  m = Math.max(0, Math.round(m || 0));
  const hh = Math.floor(m / 60), mm = m % 60;
  return hh ? `${hh}h ${String(mm).padStart(2, '0')}m` : `${mm}m`;
}
function addDays(iso, n) { const d = new Date(iso + 'T12:00:00Z'); d.setUTCDate(d.getUTCDate() + n); return d.toISOString().slice(0, 10); }
function dayLabel(iso) {
  if (!iso) return '';
  if (iso === S.me.today) return 'today';
  if (iso === addDays(S.me.today, 1)) return 'tomorrow';
  if (iso === addDays(S.me.today, -1)) return 'yesterday';
  return new Date(iso + 'T12:00:00Z').toLocaleDateString('en-IN', { day: 'numeric', month: 'short', timeZone: 'UTC' });
}
/** "1h30", "90m", "2h", "45" -> minutes */
function parseMins(t) {
  t = String(t || '').trim().toLowerCase().replace(/\s+/g, '');
  if (!t) return null;
  const m = /^(?:(\d+(?:\.\d+)?)h)?(?:(\d+)m?)?$/.exec(t);
  if (!m || (!m[1] && !m[2])) return NaN;
  return Math.round((parseFloat(m[1] || 0) * 60) + parseInt(m[2] || 0, 10));
}

function toast(text, bad) {
  const el = h('div', { class: 'toast' + (bad ? ' bad' : '') }, text);
  $('#toasts').append(el);
  setTimeout(() => el.remove(), bad ? 6000 : 3200);
}

/* ================================================================== the API */

class ApiError extends Error { constructor(msg, status, body) { super(msg); this.status = status; this.body = body; } }

async function api(method, path, body) {
  const res = await fetch(path.startsWith('/api/') ? path : API + path, {
    method, headers: { 'Content-Type': 'application/json', ...(S.token ? { Authorization: `Bearer ${S.token}` } : {}) },
    body: body === undefined ? undefined : JSON.stringify(body),
  });
  let data = null;
  try { data = await res.json(); } catch { /* empty body */ }
  if (res.ok) return data;
  const err = data && data.error;
  const msg = err ? err.message : (data && (data.detail?.[0]?.msg || data.detail)) || `Something went wrong (${res.status}).`;
  if (res.status === 401 && path !== '/auth/login') { signOutLocal(); throw new ApiError(msg, 401, data); }
  if (res.status === 403 && err && err.reason === 'password_change_required') { S.me.must_change_password = true; render(); }
  throw new ApiError(typeof msg === 'string' ? msg : 'That did not work.', res.status, data);
}

/** Run a change; on a clash show the latest, on anything else say what went wrong. */
async function act(fn, okText) {
  try {
    const r = await fn();
    if (okText) toast(okText);
    return r;
  } catch (e) {
    if (e.status === 409) { toast('Someone changed this just now. You are looking at the latest version.', true); refreshSoon(['stage', 'panel']); }
    else if (e.status !== 401) toast(e.message, true);
    return null;
  }
}

/* ================================================================== dialogs */

/** ask({title, text, fields:[{name,label,type,value,options,required}], ok}) -> values | null */
function ask({ title, text, fields = [], ok = 'Save', danger = false }) {
  const dlg = $('#ask');
  put(dlg, );
  const form = h('form', { method: 'dialog' });
  form.append(h('h2', {}, title));
  if (text) form.append(h('p', {}, text));
  for (const f of fields) {
    const id = 'f-' + f.name;
    form.append(h('label', { class: 'lbl', for: id }, f.label));
    let input;
    if (f.type === 'select') {
      input = h('select', { class: 'field', id, name: f.name }, f.options.map(o => h('option', { value: o.value, selected: String(o.value) === String(f.value ?? '') }, o.label)));
    } else if (f.type === 'textarea') {
      input = h('textarea', { class: 'field', id, name: f.name, required: f.required, placeholder: f.placeholder || '' });
      input.value = f.value || '';
    } else if (f.type === 'checks') {
      input = h('div', { id }, f.options.map(o => h('label', { class: 'check' }, h('input', { type: 'checkbox', name: f.name, value: o.value }), h('span', {}, o.label))));
    } else {
      input = h('input', { class: 'field', id, name: f.name, type: f.type || 'text', required: f.required, placeholder: f.placeholder || '', autocomplete: 'off' });
      input.value = f.value ?? '';
    }
    form.append(h('div', { style: 'margin-bottom:12px' }, input));
  }
  const cancel = h('button', { type: 'button', class: 'btn quiet' }, 'Cancel');
  form.append(h('div', { class: 'row' }, cancel, h('button', { type: 'submit', class: 'btn primary', style: danger ? 'background:var(--p1);border-color:var(--p1)' : '' }, ok)));
  dlg.append(form);
  return new Promise(resolve => {
    let done = false;
    const finish = (v) => { if (!done) { done = true; resolve(v); } };
    cancel.onclick = () => { dlg.close(); finish(null); };
    form.onsubmit = (e) => {
      e.preventDefault();
      const out = {};
      for (const f of fields) {
        if (f.type === 'checks') out[f.name] = [...form.querySelectorAll(`input[name="${f.name}"]:checked`)].map(i => i.value);
        else out[f.name] = form.elements[f.name].value.trim();
      }
      dlg.close(); finish(out);
    };
    dlg.addEventListener('close', () => finish(null), { once: true });
    dlg.showModal();
    const first = form.querySelector('input,select,textarea');
    if (first) first.focus();
  });
}
const askReason = (title, text) => ask({ title, text, fields: [{ name: 'reason', label: 'Reason', required: true, placeholder: 'A few words for Sir' }] }).then(v => v && v.reason);

/* ================================================================== sign in */

function signOutLocal() {
  S.token = null; S.me = null; localStorage.removeItem(TOKEN_KEY);
  if (S.es) { S.es.close(); S.es = null; }
  render();
}

function renderGate(root) {
  const err = h('div', { class: 'gate-err', role: 'alert' });
  const email = h('input', { class: 'field', id: 'email', type: 'email', autocomplete: 'username', required: true });
  const pw = h('input', { class: 'field', id: 'pw', type: 'password', autocomplete: 'current-password', required: true });
  const go = h('button', { class: 'btn primary', type: 'submit' }, 'Sign in');
  const form = h('form', { class: 'gate-form', onsubmit: async (e) => {
    e.preventDefault(); err.textContent = ''; go.disabled = true;
    try {
      const r = await api('POST', '/auth/login', { email: email.value, password: pw.value });
      S.token = r.access_token; localStorage.setItem(TOKEN_KEY, S.token);
      await boot();
    } catch (x) { err.textContent = x.message; go.disabled = false; pw.select(); }
  } },
    h('h2', {}, 'Sign in'),
    h('p', { class: 'muted', style: 'margin:0 0 6px' }, 'Use your Nurofin email.'),
    h('div', {}, h('label', { class: 'lbl', for: 'email' }, 'Email'), email),
    h('div', {}, h('label', { class: 'lbl', for: 'pw' }, 'Password'), pw),
    err, go,
    h('p', { class: 'muted', style: 'font-size:12.5px;margin:4px 0 0' }, 'Forgot it? Ask Sir to reset it. You will pick a new one when you sign in.'));
  const demo = h('div', { class: 'ribbon-demo', 'aria-hidden': 'true' },
    [[8, 30, 46, 70], [20, 52], [4, 22, 60, 88], [36, 64]].map((xs, i) => h('div', {}, xs.reduce((acc, x, j) => {
      if (j % 2 === 0) acc.push(h('span', { class: i === 2 && j === 2 ? 'on' : '', style: `left:${x}%;width:${(xs[j + 1] || 96) - x}%` }));
      return acc;
    }, []))));
  put(root, h('div', { class: 'gate' },
    h('div', { class: 'gate-side' },
      h('div', { class: 'mark' }, 'Chief of Staff', h('small', {}, 'Nurofin')),
      h('div', {}, h('h1', {}, 'One desk for the whole team.'),
        h('p', {}, 'What matters most, who is on it, and how the day is going. Every change shows up for everyone the moment it happens.')),
      demo),
    form));
  email.focus();
}

function renderChangePassword(root) {
  const err = h('div', { class: 'gate-err', role: 'alert' });
  const cur = h('input', { class: 'field', id: 'cur', type: 'password', autocomplete: 'current-password', required: true });
  const next = h('input', { class: 'field', id: 'next', type: 'password', autocomplete: 'new-password', required: true, minlength: 8 });
  const again = h('input', { class: 'field', id: 'again', type: 'password', autocomplete: 'new-password', required: true });
  put(root, h('div', { class: 'gate' },
    h('div', { class: 'gate-side' }, h('div', { class: 'mark' }, 'Chief of Staff', h('small', {}, 'Nurofin')),
      h('div', {}, h('h1', {}, 'Pick your own password.'),
        h('p', {}, 'You signed in with a temporary password. Choose one only you know, at least 8 characters.')), h('div')),
    h('form', { class: 'gate-form', onsubmit: async (e) => {
      e.preventDefault(); err.textContent = '';
      if (next.value !== again.value) { err.textContent = 'The two new passwords are different.'; return; }
      try {
        await api('POST', '/auth/password', { current_password: cur.value, new_password: next.value });
        toast('Password changed'); await boot();
      } catch (x) { err.textContent = x.message; }
    } },
      h('h2', {}, `Hi ${firstName(S.me.name)}`),
      h('div', {}, h('label', { class: 'lbl', for: 'cur' }, 'Temporary password'), cur),
      h('div', {}, h('label', { class: 'lbl', for: 'next' }, 'New password'), next),
      h('div', {}, h('label', { class: 'lbl', for: 'again' }, 'New password again'), again),
      err, h('button', { class: 'btn primary', type: 'submit' }, 'Change password'),
      h('button', { class: 'btn quiet', type: 'button', onclick: signOutLocal }, 'Sign out'))));
  cur.focus();
}

/* ================================================================== start */

async function boot() {
  if (!S.token) return render();
  try { S.me = await api('GET', '/me'); } catch { return render(); }
  if (S.me.must_change_password) return render();
  S.person = S.person ?? S.me.id;
  S.dayDate = S.dayDate || S.me.today;
  if (S.prioMine == null) S.prioMine = !(S.me.is_director || S.me.is_hod);   // a teammate plans from their own
  if (!S.booted) { S.booted = true; if (S.me.is_director) S.view = 'team'; }   // Sir lands on the whole team
  await Promise.all([loadTeam(), loadPrio(), loadActivity(), loadMessages()]);
  await loadStage();
  render();
  connect();
}

function render() {
  const root = $('#root');
  if (!S.token || !S.me) return renderGate(root);
  if (S.me.must_change_password) return renderChangePassword(root);
  if (!$('.desk', root)) buildDesk(root);
  renderRail(); renderBar(); renderNotice(); renderPrio(); renderStage(); renderPanel();
}

/* ================================================================== loads (one call each) */

async function loadTeam() { S.team = await api('GET', '/team/today'); }
async function loadPrio() { S.prio = await api('GET', `/priorities${S.prioMine ? '?mine=true' : ''}`); }
async function loadActivity() { S.activity = (await api('GET', '/activity?limit=30')).items; }
const asMsg = m => ({ ...m, author_id: m.author?.id, author_name: m.author?.name || '', to_all: !!m.to?.all, is_deleted: !!m.withdrawn });
async function loadMessages() { S.messages = (await api('GET', '/messages?limit=40')).messages.map(asMsg); }
async function loadStage() {
  if (S.view === 'day') {
    if (S.person === S.me.id) S.day = { mine: true, ...(await api('GET', `/me/day?date=${S.dayDate}`)) };
    else S.day = boardFromSheet(await api('GET', `/sheet?owner=${S.person}&limit=200`));
  } else if (S.view === 'sheet') {
    S.sheet = await api('GET', '/sheet?' + sheetQuery());
  } else if (S.view === 'runway') {
    S.runway = await api('GET', '/runway');
  }
}
async function loadPanel() {
  if (!S.panelCode) { S.panel = null; return; }
  try { S.panel = await api('GET', `/tasks/${encodeURIComponent(S.panelCode)}`); }
  catch (e) { if (e.status === 404) { S.panelCode = null; S.panel = null; toast('That task is no longer available to you.'); } else throw e; }
}

/** Someone else's board, built from their task list (same columns as My day). */
function boardFromSheet(sheet) {
  const t = S.me.today, tm = addDays(t, 1);
  const cols = { today: [], tomorrow: [], upcoming: [], someday: [] };
  for (const r of sheet.rows) {
    if (r.state === 'completed' && !(r.completed_at && istDay(ts(r.completed_at)) === t)) continue;
    const col = r.state === 'completed' || r.running_user_ids.length ? 'today'
      : !r.plan_date ? 'someday' : r.plan_date <= t ? 'today' : r.plan_date === tm ? 'tomorrow' : 'upcoming';
    cols[col].push(r);
  }
  const order = (a, b) => (a.priority || 'P9').localeCompare(b.priority || 'P9') || (a.sort_key ?? 1e12) - (b.sort_key ?? 1e12);
  Object.values(cols).forEach(c => c.sort(order));
  return { mine: false, columns: cols };
}

let refreshTimer = null; const refreshWant = new Set();
function refreshSoon(parts) {
  parts.forEach(p => refreshWant.add(p));
  clearTimeout(refreshTimer);
  refreshTimer = setTimeout(async () => {
    const want = new Set(refreshWant); refreshWant.clear();
    try {
      await Promise.all([
        want.has('team') && loadTeam(), want.has('prio') && loadPrio(), want.has('activity') && loadActivity(),
        want.has('messages') && loadMessages(), want.has('stage') && loadStage(),
        want.has('panel') && !panelBusy() && loadPanel(),
      ].filter(Boolean));
    } catch (e) { if (e.status !== 401) console.warn(e); }
    if (want.has('team') || want.has('activity')) renderRail();
    if (want.has('messages')) { renderNotice(); renderBar(); }
    if (want.has('prio')) renderPrio();
    if (want.has('stage') || want.has('team')) renderStage();
    if (want.has('panel') && !panelBusy()) renderPanel();
  }, 300);
}
/** Don't redraw the panel under someone's fingers. */
function panelBusy() { const a = document.activeElement; return a && a.closest && a.closest('.panel') && /INPUT|TEXTAREA|SELECT/.test(a.tagName); }

/* ================================================================== live */

async function connect() {
  if (S.es) S.es.close();
  try {
    const { ticket } = await api('POST', '/stream/ticket');
    const q = new URLSearchParams({ ticket });
    if (S.lastEvent) q.set('last', S.lastEvent);
    const es = new EventSource(`${API}/stream?${q}`);
    S.es = es;
    es.onopen = () => { S.live = 'on'; S.retry = 0; renderRail(); };
    es.onerror = () => {
      // tickets are single-use, so reconnect with a new one (the server replays what was missed)
      es.close(); if (S.es === es) S.es = null;
      S.live = 'off'; renderRail();
      if (S.token) setTimeout(connect, Math.min(30000, 1500 * 2 ** (S.retry = (S.retry || 0) + 1)));
    };
    for (const type of EVENT_TYPES) es.addEventListener(type, (e) => onEvent(JSON.parse(e.data), e.lastEventId));
  } catch (e) {
    S.live = 'off'; renderRail();
    if (S.token && e.status !== 401) setTimeout(connect, 5000);
  }
}

function onEvent(m, id) {
  if (id) S.lastEvent = id;
  if (m.type === 'resync') { refreshSoon(['team', 'prio', 'activity', 'messages', 'stage', 'panel']); return; }
  if (m.type === 'bye') { signOutLocal(); return; }
  if (m.type === 'runway.changed') { if (S.view === 'runway' && !S.rwSaving) refreshSoon(['stage']); refreshSoon(['activity']); return; }
  if (m.type.startsWith('message.')) {
    refreshSoon(['messages', 'activity']);
    if (m.type === 'message.posted' && m.message) { const mm = asMsg(m.message); if (mm.author_id !== S.me.id && !mm.parent_id) toast(`New message from ${firstName(mm.author_name)}`); }
    return;
  }
  if (m.type === 'pin.changed') return;
  const t = m.task;
  if (t && t.code) S.fresh.add(t.code);
  if (m.type === 'task.priority' && t && t.owner && t.owner.id === S.me.id && m.actor_id !== S.me.id && m.data && m.data.to) {
    const objKey = m.data.objective_id ? `o${m.data.objective_id}${m.data.to}` : null;   // one objective = one note, not one per task
    if (!objKey || S.lastPrioToast !== objKey)
      toast(objKey ? `Sir made ${t.objective?.code || 'an objective'} a ${m.data.to}. Your tasks under it carry it.` : `${m.data.by_sir ? 'Sir' : 'Your HOD'} made “${t.title}” a ${m.data.to}`);
    S.lastPrioToast = objKey;
  }
  const parts = ['team', 'prio', 'activity', 'stage'];
  if (t && t.code && S.panelCode && t.code.toUpperCase() === S.panelCode.toUpperCase()) parts.push('panel');
  refreshSoon(parts);
}

/* ================================================================== the desk */

function buildDesk(root) {
  put(root, h('div', { class: 'desk' },
    h('aside', { class: 'rail', 'aria-label': 'Team' }),
    h('main', { class: 'main' },
      h('div', { class: 'bar' }), h('div', { id: 'warn' }), h('div', { id: 'notice' }), h('section', { id: 'prio', 'aria-label': "Sir's priorities" }),
      h('div', { class: 'stage', id: 'stage' }), h('div', { id: 'qbar' })),
    h('aside', { class: 'panel', id: 'panel', hidden: true, 'aria-label': 'Task' })));
  document.addEventListener('keydown', onKey);
  renderQuickBar();
}

function onKey(e) {
  const typing = /INPUT|TEXTAREA|SELECT/.test(document.activeElement?.tagName || '') || document.activeElement?.isContentEditable;
  if (e.key === 'Escape' && S.panelCode && !$('#ask').open) { closePanel(); return; }
  if (typing || e.metaKey || e.ctrlKey || e.altKey || $('#ask').open) {
    if ((e.metaKey || e.ctrlKey) && e.key.toLowerCase() === 'k') { e.preventDefault(); $('#q')?.focus(); }
    return;
  }
  if (S.view === 'sheet' && sheetKey(e)) return;
  if (S.view === 'runway' && rwKey(e)) return;
  if (e.key === '/') { e.preventDefault(); $('#q')?.focus(); }
  else if (e.key === 'n') { e.preventDefault(); focusBar(); }
  else if (e.key === 'c') { e.preventDefault(); cameUp(); }
  else if (e.key === '1') setView('day');
  else if (e.key === '2') setView('team');
  else if (e.key === '3') setView('sheet');
  else if (e.key === '4' && S.me.can.runway) setView('runway');
}

function person(id) { return S.team && S.team.people.find(p => p.id === id); }
function directorIds() { return new Set(S.team ? S.team.org.directors : []); }

/* ------------------------------------------------------------------ rail */

function ribbon(p) {
  const el = h('div', { class: 'ribbon', 'aria-hidden': 'true' });
  const span = DAY_END - DAY_START;
  const now = new Date();
  for (const s of p.strip) {
    const a = ts(s.started_at), b = s.ended_at ? ts(s.ended_at) : now;
    if (istDay(b) !== S.me.today && istDay(a) !== S.me.today) continue;
    const from = istDay(a) === S.me.today ? minutesOfDay(a) : DAY_START;
    const to = istDay(b) === S.me.today ? minutesOfDay(b) : DAY_END;
    const l = Math.max(0, from - DAY_START), r = Math.min(span, to - DAY_START);
    if (r <= l) continue;
    el.append(h('i', { class: !s.ended_at ? 'on' : s.came_up ? 'cu' : '', style: `left:${(l / span) * 100}%;width:${Math.max(.8, ((r - l) / span) * 100)}%` }));
  }
  const nm = minutesOfDay(now) - DAY_START;
  if (nm > 0 && nm < span) el.append(h('b', { style: `left:${(nm / span) * 100}%` }));
  return el;
}

function whoRow(p) {
  const run = p.running[0];
  const p1 = p.priorities.filter(t => t.priority === 'P1').length;
  const now = run ? `On ${run.task_title}`
    : p.status === 'blocked' ? `Stuck on ${p.blocked[0]?.code || 'a task'}`
    : p.status === 'paused' ? (p.last_active_at ? `Last active ${ago(p.last_active_at)}` : 'Paused')
    : p.planned.length ? `${p.planned.length} planned, not started yet` : 'Nothing planned today';
  const row = h('button', { class: 'who', 'aria-pressed': S.view === 'day' && S.person === p.id ? 'true' : 'false',
    title: `${p.name}: ${now}${p.id !== S.me.id ? '\nDrop a task here to hand it over' : ''}`, onclick: () => { S.person = p.id; setView('day'); document.querySelector('.desk')?.classList.remove('show-rail'); } },
    h('span', { class: 'face', 'data-s': p.status }, initials(p.name)),
    h('span', { style: 'min-width:0' },
      h('span', { class: 'who-top' },
        h('span', { class: 'who-name' }, p.id === S.me.id ? `${p.name} (you)` : p.name, p1 ? h('span', { class: 'pmark', title: `${p1} P1` }, `P1×${p1}`) : null),
        h('span', { class: 'who-hours' }, p.worked_minutes ? mins(p.worked_minutes) : '')),
      h('span', { class: 'who-now' + (run ? ' on' : ''), style: 'display:block' }, now),
      ribbon(p)));
  dropTarget(row, (d) => !d.readOnly && (d.tasks || []).some(t => canChange(t) && t.owner?.id !== p.id), (d) => dropOnPerson(d, p));
  return row;
}

function renderRail() {
  const rail = $('.rail'); if (!rail || !S.team) return;
  fitDay();
  const org = S.team.org, seen = new Set();
  const groups = [];
  const pick = (ids) => ids.map(person).filter(p => p && !seen.has(p.id) && seen.add(p.id));
  const dirs = pick(org.directors);
  if (dirs.length) groups.push(['Leadership', dirs]);
  for (const d of org.departments) {
    const ids = [d.hod_id, ...d.member_ids].filter(Boolean);
    const ps = pick(ids);
    if (ps.length) groups.push([d.name, ps, d.hod_id]);
  }
  const rest = pick(org.no_department);
  if (rest.length) groups.push(['Others', rest]);
  const hl = S.team.headline;
  const scroll = h('div', { class: 'rail-scroll' },
    h('button', { class: 'who', style: 'grid-template-columns:1fr', 'aria-pressed': S.view === 'team' ? 'true' : 'false', onclick: () => setView('team') },
      h('span', {}, h('span', { class: 'who-top' }, h('span', { class: 'who-name' }, 'Whole team today'), h('span', { class: 'who-hours' }, mins(hl.worked_minutes))),
        h('span', { class: 'who-now', style: 'display:block' }, `${hl.on_something_now} of ${hl.people} working now, ${hl.done_today} done`))),
    h('div', { class: 'rail-hours', 'aria-hidden': 'true' }, [0, 1, 2, 3].map(i => h('span', {}, String(Math.round((DAY_START + (DAY_END - DAY_START) * i / 3) / 60) % 24)))),
    groups.map(([name, ps, hod]) => h('div', { class: 'group' },
      h('div', { class: 'group-name' }, name, hod ? h('span', {}, `led by ${firstName(person(hod)?.name)}`) : null),
      ps.map(whoRow))));
  const pulse = h('div', { class: 'pulse' }, h('h3', {}, 'What just happened'),
    h('ol', {}, S.activity.slice(0, 30).map(a => {
      const li = h('li', { class: S.fresh.has('a' + a.id) ? '' : '' },
        h('b', {}, a.actor ? firstName(a.actor.name) : 'The old app'), ' ', a.verb, ' ',
        a.task ? h('a', { href: '#', title: a.task.path_code || '', onclick: (e) => { e.preventDefault(); openTask(a.task.code); } },
          a.task.title.length > 52 ? a.task.title.slice(0, 50) + '…' : a.task.title) : null,
        a.type === 'task.moved' && a.data.reason ? h('span', { class: 'muted' }, ` (${a.data.reason})`) : null,
        a.type === 'task.priority' && a.data.to ? h('span', {}, ` to ${a.data.to}`) : null,
        h('time', {}, ago(a.at)));
      return li;
    })));
  put(rail, h('div', { class: 'rail-head' }, h('div', { class: 'mark' }, 'Chief of Staff', h('small', {}, 'Nurofin')),
    h('span', { class: 'live-state' + (S.live === 'on' ? ' ok' : ''), title: S.live === 'on' ? 'Live: changes appear as they happen' : 'Reconnecting' }, S.live === 'on' ? 'Live' : 'Offline')),
    scroll, pulse);
}

/* ------------------------------------------------------------------ top bar */

function setView(v) {
  S.view = v;
  if (v === 'day' && S.person == null) S.person = S.me.id;
  loadStage().then(() => { renderStage(); renderRail(); renderBar(); }).catch(e => toast(e.message, true));
  renderBar(); renderRail(); renderStage();
}

function renderBar() {
  const bar = $('.bar'); if (!bar) return;
  const unread = S.messages.filter(m => !m.seen && m.author_id !== S.me.id).length;
  const views = [['day', 'Day'], ['team', 'Team'], ['sheet', 'Sheet']];
  if (S.me.can.runway) views.push(['runway', 'Runway']);
  const q = h('input', { class: 'field', id: 'q', type: 'search', placeholder: 'Find a task or person', autocomplete: 'off', 'aria-label': 'Search' });
  dropTarget(q, (d) => refsOf(d).length > 0, (d) => d.objective ? showObjective(d.objective.code) : openTask(d.codes[0]));
  const results = h('div', { class: 'search-results', hidden: true });
  let timer;
  q.addEventListener('input', () => { clearTimeout(timer); timer = setTimeout(() => runSearch(q.value, results), 180); });
  q.addEventListener('keydown', (e) => {
    const items = [...results.querySelectorAll('button')];
    const at = items.findIndex(b => b.classList.contains('on'));
    if (e.key === 'ArrowDown' || e.key === 'ArrowUp') {
      e.preventDefault(); items.forEach(b => b.classList.remove('on'));
      const n = items[(at + (e.key === 'ArrowDown' ? 1 : -1) + items.length) % items.length]; n && n.classList.add('on');
    } else if (e.key === 'Enter') { e.preventDefault(); (items[at] || items[0])?.click(); }
    else if (e.key === 'Escape') { results.hidden = true; q.blur(); }
  });
  q.addEventListener('blur', () => setTimeout(() => { results.hidden = true; }, 150));
  put(bar, 
    h('button', { class: 'btn quiet menu-toggle', 'aria-label': 'Team', html: ICON.menu, onclick: () => $('.desk').classList.toggle('show-rail') }),
    h('div', { class: 'views', role: 'group', 'aria-label': 'View' }, views.map(([v, label], i) =>
      h('button', { 'aria-pressed': S.view === v ? 'true' : 'false', title: `${label} (${i + 1})`, onclick: () => setView(v) }, label))),
    h('div', { class: 'grow' }),
    h('div', { class: 'search' }, h('span', { html: ICON.search }), q, results),
    h('button', { class: 'btn', onclick: cameUp, title: 'Log something that came up (C)', 'aria-label': 'Something came up' }, h('span', { class: 'lbl-long' }, 'Something came up'), h('span', { class: 'lbl-short' }, 'Came up')),
    (() => { const b = h('button', { class: 'btn quiet', onclick: () => openMessages(), title: 'Messages. Drop a task here to write about it', 'aria-label': `Messages, ${unread} unread`, html: ICON.mail },
      unread ? h('span', { class: 'count-dot' }, unread) : null);
      dropTarget(b, (d) => refsOf(d).length > 0, (d) => openMessages(refsOf(d).join(' ')));
      return b; })(),
    h('button', { class: 'btn quiet', onclick: meMenu, title: 'Your account' }, h('span', { class: 'mini' }, initials(S.me.name))));
  renderWarn();
}

async function runSearch(text, box) {
  if (!text.trim()) { box.hidden = true; return; }
  const r = await api('GET', `/search?q=${encodeURIComponent(text)}`).catch(() => null);
  if (!r) return;
  put(box, 
    ...r.people.map(p => h('button', { type: 'button', onclick: () => { S.person = p.id; setView('day'); box.hidden = true; } },
      h('span', { class: 'mini' }, initials(p.name)), h('span', {}, p.name))),
    ...r.tasks.map(t => { const b = h('button', { type: 'button', draggable: 'true', title: 'Open it, or drag it into a message', onclick: () => { openTask(t.code); box.hidden = true; } },
      h('b', { style: 'min-width:72px' }, t.path_code || ''), h('span', { style: 'flex:1' }, t.title), h('span', { class: 'muted' }, STATES[t.state]));
      dragFrom(b, () => ({ codes: [t.code], tasks: [t], readOnly: true })); return b; }),
    (!r.people.length && !r.tasks.length) ? h('div', { class: 'muted', style: 'padding:8px' }, 'Nothing matches that.') : null);
  box.hidden = false;
}

function renderWarn() {
  const w = $('#warn'); if (!w) return;
  put(w, ...(S.me.warnings || []).map(t => h('div', { class: 'banner-warn' }, t)));
}

/* ------------------------------------------------------------------ Sir's message */

function renderNotice() {
  const box = $('#notice'); if (!box) return;
  const dirs = directorIds();
  const m = S.messages.find(x => !x.seen && x.author_id !== S.me.id && dirs.has(x.author_id) && !x.parent_id && !x.is_deleted);
  if (!m) { put(box, ); return; }
  put(box, h('div', { class: 'notice', role: 'status' },
    h('span', { class: 'from' }, firstName(m.author_name)),
    h('span', { class: 'text' }, richText(m.body)),
    h('time', {}, ago(m.created_at)),
    h('button', { class: 'btn small', onclick: async () => { await act(() => api('POST', `/messages/${m.id}/read`)); m.seen = true; renderNotice(); renderBar(); } }, 'Got it')));
}

/* ------------------------------------------------------------------ Sir's priorities */

function renderPrio() {
  const box = $('#prio'); if (!box || !S.prio) return;
  const objs = S.prio.objectives || { P1: [], P2: [], P3: [] };
  const setMine = (v) => { S.prioMine = v; loadPrio().then(renderPrio).catch(e => toast(e.message, true)); };
  const toggle = h('div', { class: 'seg tiny', role: 'group', 'aria-label': 'Whose priorities' },
    h('button', { 'aria-pressed': S.prioMine ? 'true' : 'false', onclick: () => setMine(true) }, 'Mine'),
    h('button', { 'aria-pressed': S.prioMine ? 'false' : 'true', onclick: () => setMine(false) }, 'Team'));
  const lane = (key, hint) => {
    const list = S.prio[key], ol = objs[key] || [];
    const count = list.length + ol.length;
    const laneEl = h('div', { class: 'lane', 'data-p': key },
      h('div', { class: 'lane-head' }, h('strong', {}, key), h('span', {}, count ? `${count} open` : hint),
        key === 'P1' ? h('span', { class: 'lane-tools' }, toggle,
          h('button', { class: 'btn quiet small', title: S.me.is_director ? 'Set priorities on objectives' : 'See the objectives', onclick: openObjectives }, 'Objectives'),
          h('button', { class: 'btn quiet small', onclick: () => {
            S.foldPrio = !S.foldPrio; localStorage.setItem('cos2.foldPrio', S.foldPrio ? '1' : '0'); renderPrio();
          } }, S.foldPrio ? 'Show' : 'Fold')) : null),
      count ? h('ul', {},
        ol.map(o => { const ob = h('button', { class: 'obj-item', draggable: 'true', title: `${o.code} ${o.title}: show its tasks, or drag it into a message`, onclick: () => showObjective(o.code) },
          h('span', { class: 'mini obj' }, o.code),
          h('span', { class: 't' }, o.title),
          h('span', { class: 's' + (o.working ? ' run' : '') }, o.working ? 'working now' : `${o.open} open${S.prioMine ? '' : `, ${o.owners.map(firstName).join(', ') || 'nobody yet'}`}`));
          dragFrom(ob, () => ({ codes: [], tasks: [], refs: [o.code], objective: o, readOnly: true }));
          return h('li', {}, ob); }),
        list.map(t => {
          const info = t.priority_info || {};
          const status = t.running_user_ids.length ? ['run', 'working now']
            : t.late_days ? ['wait', `${t.late_days}d late`]
            : !info.acknowledged_at && !info.inherited_from && t.owner ? ['wait', 'not seen yet']
            : t.blocked ? ['wait', 'stuck'] : t.slot && t.plan_date === S.me.today ? ['', `at ${t.slot.start}`] : ['', STATES[t.state].toLowerCase()];
          const can = canChange(t) && t.state !== 'completed';
          const btn = h('button', { onclick: () => openTask(t.code), draggable: 'true',
            title: `${shown(t) ? shown(t) + ' ' : ''}${t.title}${info.note ? '\n' + info.note : ''}${can ? '\nDrag onto your day to give it a time' : ''}` },
            h('span', { class: 'mini', title: t.owner?.name || 'Nobody yet' }, initials(t.owner?.name)),
            h('span', { class: 't' }, t.title),
            h('span', { class: 's ' + status[0] }, status[1]));
          dragFrom(btn, () => ({ codes: [t.code], tasks: [t], readOnly: !can }));
          return h('li', {}, btn);
        })) : h('div', { class: 'empty' }, hint));
    if (S.me.can.set_priority) dropTarget(laneEl, (d) => !d.readOnly && (d.tasks || []).some(t => t.priority !== key && t.state !== 'completed'), (d) => dropOnLane(d, key));
    return laneEl;
  };
  box.className = 'prio' + (S.foldPrio ? ' folded' : '');
  if (S.foldPrio) {
    const c = S.prio.counts;
    put(box, h('div', { class: 'lane', 'data-p': 'P1' }, h('div', { class: 'lane-head' },
      h('strong', {}, "Sir's priorities"), h('span', {}, `P1 ${c.P1 + objs.P1.length}, P2 ${c.P2 + objs.P2.length}, P3 ${c.P3 + objs.P3.length}${S.prio.not_acknowledged ? `, ${S.prio.not_acknowledged} not seen yet` : ''}`),
      h('span', { style: 'margin-left:auto' }, h('button', { class: 'btn quiet small', onclick: () => { S.foldPrio = false; localStorage.setItem('cos2.foldPrio', '0'); renderPrio(); } }, 'Show')))));
    return;
  }
  const none = S.prioMine ? 'Nothing for you' : 'Nothing set';
  put(box, lane('P1', S.prioMine ? 'Nothing urgent for you' : 'Nothing urgent right now'), lane('P2', none), lane('P3', none));
}

/* ================================================================== stage */

function renderStage() {
  const st = $('#stage'); if (!st) return;
  const keep = st.scrollTop;
  if (S.view === 'day') renderDay(st);
  else if (S.view === 'team') renderTeam(st);
  else if (S.view === 'sheet') renderSheet(st);
  else if (S.view === 'runway') renderRunway(st);
  st.scrollTop = keep;
  S.fresh.clear();
}

/* ------------------------------------------------------------------ day: what to plan, and the clock */

/* The day is two things side by side: the tasks still to place (left) and the clock (right).
   Drag a task onto the clock to give it a time, drop it on a block to do it together with those,
   pull a block's bottom edge to stretch it, drag it back to the list to take it off the clock. */

const GRID = { from: 6 * 60, to: 23 * 60, snap: 15, ppm: 1.1, open: 9 * 60 };
const hhmm = (m) => `${String(Math.floor(m / 60)).padStart(2, '0')}:${String(m % 60).padStart(2, '0')}`;
const toMin = (s) => { const [a, b] = String(s).split(':').map(Number); return a * 60 + (b || 0); };
const snapMin = (m) => Math.max(GRID.from, Math.min(GRID.to - GRID.snap, Math.round(m / GRID.snap) * GRID.snap));
const shown = (t) => t.path_code || '';                 // what people see and type; t.code is the internal key
const yOf = (m) => (m - GRID.from) * GRID.ppm;

function canChange(t) {
  if (S.me.is_director || (t.owner && t.owner.id === S.me.id)) return true;
  return t.dept && S.me.leads.includes(t.dept.id);
}

/** Start dragging tasks (from a card, a lane, the panel, or a block). */
function dragFrom(el, getDrag) {
  el.addEventListener('dragstart', (e) => {
    if (S.resizing) { e.preventDefault(); return; }
    e.stopPropagation();   // a task row inside a block drags itself, not the whole block
    S.drag = getDrag();
    e.dataTransfer.effectAllowed = 'copyMove';
    e.dataTransfer.setData('text/plain', refsOf(S.drag).join(' '));   // dropped outside the app, it is still the code
    el.classList.add('dragging');
    document.body.classList.add('is-dragging');
  });
  el.addEventListener('dragend', () => {
    el.classList.remove('dragging');
    document.body.classList.remove('is-dragging');
    S.drag = null;
    $$('.drop').forEach(x => x.classList.remove('drop'));
    $('.ghost')?.remove();
  });
}

/* ------------------------------------------------------------------ a task can be dropped wherever it means something */

const refOf = (t) => (t && (t.path_code || t.code)) || '';
const refsOf = (d) => (d.refs || (d.tasks && d.tasks.length ? d.tasks.map(refOf) : d.codes)).filter(Boolean);
// an objective: its tasks, in the planning list
function showObjective(code) { $('.drawer')?.remove(); S.planQ = code; S.person = S.me.id; setView('day'); }
// a code someone wrote: a task, or else an objective
async function openRef(code) {
  const tree = /^[A-Z]{2,8}-\d+(\.\d+)*$/.test(code) ? await loadTree().catch(() => null) : null;
  if (tree && tree.objectives.some(o => o.code === code)) showObjective(code); else openTask(code);
}

// a place that takes a dragged task: accept(drag) says whether it may, take(drag) does it
function dropTarget(el, accept, take) {
  el.addEventListener('dragover', (e) => {
    if (!S.drag || !accept(S.drag)) return;
    e.preventDefault(); e.stopPropagation();
    e.dataTransfer.dropEffect = 'copy';
    el.classList.add('drop');
  });
  el.addEventListener('dragleave', (e) => { if (!el.contains(e.relatedTarget)) el.classList.remove('drop'); });
  el.addEventListener('drop', (e) => {
    if (!S.drag || !accept(S.drag)) return;
    e.preventDefault(); e.stopPropagation();
    el.classList.remove('drop');
    const d = S.drag;
    take(d);
  });
}

// any text box: the code goes in where the cursor is, so "@Arjun please look at PROD-1.2 today" is one drag away
const isTextBox = (el) => el && el.matches && el.matches('textarea:not([disabled]):not([readonly]), input:not([type]):not([disabled]), input[type=text]:not([disabled])')
  && !el.closest('.toplan, #qbar');
function putText(el, text) {
  const v = el.value, at = el.selectionStart ?? v.length, end = el.selectionEnd ?? at;
  const before = v.slice(0, at), after = v.slice(end);
  const ins = (before && !/\s$/.test(before) ? ' ' : '') + text + (after && !/^\s/.test(after) ? ' ' : ' ');
  el.value = before + ins + after;
  el.focus();
  el.selectionStart = el.selectionEnd = (before + ins).length;
  el.dispatchEvent(new Event('input', { bubbles: true }));
}
document.addEventListener('dragover', (e) => {
  if (!S.drag || !isTextBox(e.target)) return;
  e.preventDefault(); e.dataTransfer.dropEffect = 'copy';
  e.target.classList.add('drop-text');
}, true);
document.addEventListener('dragleave', (e) => { if (isTextBox(e.target)) e.target.classList.remove('drop-text'); }, true);
document.addEventListener('drop', (e) => {
  if (!S.drag || !isTextBox(e.target)) return;
  e.preventDefault(); e.stopPropagation();
  e.target.classList.remove('drop-text');
  putText(e.target, refsOf(S.drag).join(' '));
}, true);

// handing work over by dropping it on a person
async function dropOnPerson(d, p) {
  const ts = (d.tasks || []).filter(t => canChange(t) && t.owner?.id !== p.id && t.state !== 'completed');
  if (!ts.length) { toast(d.tasks?.every(t => t.owner?.id === p.id) ? `Already ${firstName(p.name)}'s.` : "You can't hand that over.", true); return; }
  const what = ts.length === 1 ? `“${ts[0].title}”` : `these ${ts.length} tasks`;
  const reason = await askReason(`Hand ${what} to ${firstName(p.name)}?`, 'They see it on their day, with your reason.');
  if (!reason) return;
  for (const t of ts) await act(() => api('POST', `/tasks/${t.code}/handover`, { to_user_id: p.id, reason }));
  toast(`Handed to ${firstName(p.name)}`);
  refreshSoon(['team', 'prio', 'stage', 'panel']);
}

// setting P1-P3 by dropping on a lane (Sir anywhere, an HOD in their department; the server checks)
async function dropOnLane(d, key) {
  const ts = (d.tasks || []).filter(t => t.priority !== key);
  if (!ts.length) return;
  let note = null;
  if (S.me.is_director) {
    const a = await ask({ title: `Make ${ts.length === 1 ? 'it' : `these ${ts.length}`} a ${key}?`, text: 'The owner sees it at the top of their day.',
      fields: [{ name: 'note', label: 'A line for them (optional)', placeholder: 'Why it matters, by when' }], ok: `Set ${key}` });
    if (!a) return; note = a.note || null;
  }
  for (const t of ts) await act(() => api('POST', `/tasks/${t.code}/priority`, { priority: key, note, version: t.version }));
  toast(`Set ${key}`);
  refreshSoon(['prio', 'stage', 'panel', 'team']);
}

function card(t) {
  const running = t.running_user_ids.length > 0;
  const mineRunning = t.running_user_ids.includes(S.me.id);
  const meta = [];
  if (shown(t)) meta.push(h('span', { class: 'code' }, shown(t)));
  if (running) meta.push(h('span', { class: 'run' }, mineRunning ? 'running' : 'someone is on it'));
  if (t.taken_minutes) meta.push(h('span', {}, `${mins(t.taken_minutes)}${t.estimate_minutes ? ` of ${mins(t.estimate_minutes)}` : ''}`));
  else if (t.estimate_minutes) meta.push(h('span', {}, mins(t.estimate_minutes)));
  if (t.due_date && t.state !== 'completed') meta.push(h('span', { class: t.late_days ? 'late' : '' }, t.late_days ? `${t.late_days}d late` : `due ${dayLabel(t.due_date)}`));
  if (t.blocked) meta.push(h('span', { class: 'stuck' }, 'stuck'));
  if (t.moved && t.state !== 'completed') meta.push(h('span', { class: 'moved', title: t.moved.reason }, `moved ${t.moved.count}×`));
  if (t.private) meta.push(h('span', { html: ICON.lock, title: 'Private' }));
  const editable = canChange(t) && t.state !== 'completed';
  const el = h('article', { class: 'card' + (running ? ' on' : '') + (t.state === 'completed' ? ' done' : ''), 'data-p': t.priority || '',
    draggable: 'true', tabindex: '0', onclick: () => openTask(t.code),
    title: t.objective ? `${t.objective.code} ${t.objective.title}` : '',
    onkeydown: (e) => { if (e.key === 'Enter') openTask(t.code); } },
    h('div', { class: 'card-top' },
      t.priority ? h('span', { class: `tag ${t.priority}`, title: t.priority_info?.by_sir ? "Sir's priority" : 'Priority' }, t.priority) : null,
      h('span', { class: 'card-title' }, t.title),
      editable && (t.owner?.id === S.me.id || S.me.is_director) ? h('button', { class: 'go' + (mineRunning ? ' on' : ''), title: mineRunning ? 'Pause' : 'Start',
        'aria-label': mineRunning ? `Pause ${t.title}` : `Start ${t.title}`, html: mineRunning ? ICON.pause : ICON.play,
        onclick: (e) => { e.stopPropagation(); act(() => api('POST', `/tasks/${t.code}/${mineRunning ? 'pause' : 'start'}`)); } }) : null,
      editable ? h('button', { class: 'go', title: 'Mark completed', 'aria-label': `Complete ${t.title}`, html: ICON.check,
        onclick: (e) => { e.stopPropagation(); act(() => api('POST', `/tasks/${t.code}/complete`, {}), 'Completed'); } }) : null),
    meta.length ? h('div', { class: 'card-meta' }, meta) : null);
  dragFrom(el, () => ({ codes: [t.code], tasks: [t], readOnly: !editable }));   // read-only drags still copy the code
  return el;
}

/** Give tasks a time (or take them off the clock). Asks for a reason when the server needs one. */
async function plan(codes, start, end, date = S.dayDate) {
  const body = { codes, date, start: start == null ? null : hhmm(start), end: end == null ? null : hhmm(end) };
  try {
    await api('POST', '/plan', body);
  } catch (e) {
    if (e.status === 422 && e.body?.error?.field === 'reason') {
      const reason = await askReason('Move it to a later day?', 'It was planned for today or earlier. Sir sees the reason.');
      if (!reason) return;
      return act(() => api('POST', '/plan', { ...body, reason }));
    }
    if (e.status !== 401) toast(e.message, true);
  }
}

/** Move a task to a day (the panel's date field). Pushing today's work later needs a reason. */
async function planFor(t, date) {
  if ((t.plan_date || null) === date) return;
  const body = { version: t.version, plan_date: date };
  if (t.plan_date && t.plan_date <= S.me.today && (!date || date > t.plan_date) && t.state !== 'completed') {
    const reason = await askReason(`Move it to ${date ? dayLabel(date) : 'someday'}?`, 'It was planned for today. Sir sees the reason.');
    if (!reason) return;
    body.reason = reason;
  }
  await act(() => api('PATCH', `/tasks/${t.code}`, body));
}

function renderDay(st) {
  const d = S.day; if (!d) { put(st, h('p', { class: 'muted' }, 'Loading…')); return; }
  const who = person(S.person);
  const mine = S.person === S.me.id;
  const date = mine ? S.dayDate : S.me.today;
  const todays = d.columns.today;
  const onClock = todays.filter(t => t.slot && t.plan_date === date);
  const clockIds = new Set(onClock.map(t => t.code));
  const open = (t) => t.state !== 'completed' && !clockIds.has(t.code);
  const groups = [
    ['now', date === S.me.today ? 'Today, no time yet' : `${dayLabel(date)}, no time yet`, todays.filter(t => open(t) && (!t.plan_date || t.plan_date >= date))],
    ['late', 'Still open from before', todays.filter(t => open(t) && t.plan_date && t.plan_date < date)],
    ['tomorrow', dayLabel(addDays(date, 1)), d.columns.tomorrow],
    ['later', 'Later', d.columns.upcoming],
    ['someday', 'Someday', d.columns.someday],
    ['done', 'Done, no time given', todays.filter(t => t.state === 'completed' && !clockIds.has(t.code))],
  ];
  const done = todays.filter(t => t.state === 'completed').length;
  const worked = mine ? d.totals.worked_minutes : (who?.worked_minutes || 0);
  const plannedMin = onClock.filter(t => t.state !== 'completed').reduce((a, t) => a + (toMin(t.slot.end || t.slot.start) - toMin(t.slot.start)), 0);

  const head = h('div', { class: 'stage-head' },
    h('h1', {}, mine ? 'Your day' : `${firstName(who?.name || 'Their')}'s day`),
    mine ? h('div', { class: 'daynav', role: 'group', 'aria-label': 'Day' },
      h('button', { class: 'btn quiet small', 'aria-label': 'Previous day', onclick: () => goDay(-1) }, '‹'),
      h('button', { class: 'btn quiet small', onclick: () => goDay(0), disabled: date === S.me.today }, dayLabel(date)),
      h('button', { class: 'btn quiet small', 'aria-label': 'Next day', onclick: () => goDay(1) }, '›')) : null,
    h('span', { class: 'sum' }, `${done} of ${todays.length} done, ${mins(worked)} worked${plannedMin ? `, ${mins(plannedMin)} on the clock` : ''}`),
    mine && d.forgotten_timers && d.forgotten_timers.length ? h('span', { class: 'sum', style: 'color:var(--p2)' },
      `A timer has been running since ${dayLabel(istDay(ts(d.forgotten_timers[0].started_at)))}: ${d.forgotten_timers[0].task_title}`) : null);

  const editable = mine || S.me.is_director || (who && S.me.leads.some(x => (who.dept_ids || []).includes(x)));
  put(st, head, h('div', { class: 'plan' }, renderToPlan(groups, mine), renderClock(onClock, date, editable)));
  const sc = $('.clock-scroll', st);
  if (sc && !S.clockScrolled) { sc.scrollTop = yOf(GRID.open) - 8; S.clockScrolled = true; }
  else if (sc && S.clockTop != null) sc.scrollTop = S.clockTop;
}
function goDay(n) { S.dayDate = n === 0 ? S.me.today : addDays(S.dayDate, n); S.clockScrolled = false; refreshSoon(['stage']); }

/* the list on the left */
function renderToPlan(groups, mine) {
  const q = (S.planQ || '').trim().toLowerCase();
  const match = (t) => !q || t.title.toLowerCase().includes(q) || (t.path_code || '').toLowerCase().startsWith(q)
    || (t.objective && (t.objective.title.toLowerCase().includes(q) || t.objective.code.toLowerCase() === q));
  const input = h('input', { class: 'field', type: 'search', placeholder: 'Find a task to plan', 'aria-label': 'Find a task to plan', value: S.planQ || '' });
  let timer;
  input.addEventListener('input', () => {
    S.planQ = input.value; clearTimeout(timer);
    timer = setTimeout(async () => {
      S.planFound = input.value.trim().length >= 2 ? (await api('GET', `/search?q=${encodeURIComponent(input.value.trim())}`).catch(() => ({ tasks: [] }))).tasks : [];
      const pos = input.selectionStart; renderStage(); const again = $('.toplan input'); if (again) { again.focus(); again.setSelectionRange(pos, pos); }
    }, 200);
  });
  const seen = new Set(groups.flatMap(g => g[2].map(t => t.code)));
  const elsewhere = q ? (S.planFound || []).filter(t => !seen.has(t.code) && t.state !== 'completed' && canChange(t)) : [];
  const sections = [...groups, ['found', 'Elsewhere', elsewhere]].map(([key, label, list]) => {
    const items = list.filter(match);
    if (!items.length && (q || !['now'].includes(key))) return null;
    const folded = key === 'done' || (key === 'someday' && !q);
    const det = h('details', { class: 'grp', open: !folded || (q && items.length) },
      h('summary', {}, h('span', {}, label), h('span', { class: 'n' }, items.length || '')),
      items.length ? items.map(card) : h('div', { class: 'empty-col' }, mine ? 'Nothing waiting. Add one below, or drag one here from Sir\'s priorities.' : 'Nothing waiting.'));
    return det;
  });
  const box = h('section', { class: 'toplan', 'aria-label': 'To plan' },
    h('div', { class: 'toplan-head' }, h('h2', {}, 'To plan'), h('span', { class: 'muted' }, 'drag onto the clock')), input,
    h('div', { class: 'toplan-list' }, sections));
  // drop here = take off the clock (keeps the day)
  box.addEventListener('dragover', (e) => { if (S.drag && S.drag.fromClock) { e.preventDefault(); box.classList.add('drop'); } });
  box.addEventListener('dragleave', (e) => { if (!box.contains(e.relatedTarget)) box.classList.remove('drop'); });
  box.addEventListener('drop', (e) => { e.preventDefault(); box.classList.remove('drop'); const dr = S.drag; if (dr && dr.fromClock) plan(dr.codes, null, null); });
  return box;
}

/* the clock on the right */
function blocksOf(tasks) {
  const by = new Map();
  for (const t of tasks) {
    const s = toMin(t.slot.start), e = t.slot.end ? toMin(t.slot.end) : s + 60;
    const k = `${s}-${e}`;
    if (!by.has(k)) by.set(k, { start: s, end: Math.max(e, s + GRID.snap), tasks: [] });
    by.get(k).tasks.push(t);
  }
  const blocks = [...by.values()].sort((a, b) => a.start - b.start || b.end - a.end);
  // side by side when they overlap but aren't the same slot
  let cluster = [], clusterEnd = -1;
  const close = () => { const n = Math.max(...cluster.map(b => b.col)) + 1; cluster.forEach(b => { b.cols = n; }); cluster = []; };
  for (const b of blocks) {
    if (b.start >= clusterEnd && cluster.length) close();
    const used = new Set(cluster.filter(x => x.end > b.start).map(x => x.col));
    b.col = 0; while (used.has(b.col)) b.col++;
    cluster.push(b); clusterEnd = Math.max(clusterEnd, b.end);
  }
  if (cluster.length) close();
  return blocks;
}

function renderClock(tasks, date, editable) {
  const grid = h('div', { class: 'clock', style: `height:${yOf(GRID.to)}px` });
  for (let m = GRID.from; m <= GRID.to; m += 30) {
    grid.append(h('div', { class: 'tick' + (m % 60 ? ' half' : ''), style: `top:${yOf(m)}px` }, m % 60 ? null : h('span', {}, hhmm(m))));
  }
  if (date === S.me.today) {
    const now = minutesOfDay(new Date());
    if (now > GRID.from && now < GRID.to) grid.append(h('div', { class: 'now', style: `top:${yOf(now)}px`, 'aria-hidden': 'true' }));
  }
  for (const b of blocksOf(tasks)) grid.append(blockEl(b, editable));
  if (!tasks.length) grid.append(h('div', { class: 'clock-empty', style: `top:${yOf(GRID.open) + 40}px` }, editable ? 'Drag a task here to give it a time.' : 'Nothing on the clock yet.'));

  if (editable) {
    const minuteAt = (e) => snapMin(GRID.from + (e.clientY - grid.getBoundingClientRect().top) / GRID.ppm);
    grid.addEventListener('dragover', (e) => {
      if (!S.drag || S.drag.readOnly) return;
      e.preventDefault();
      const target = e.target.closest('.blk');
      $$('.blk.drop', grid).forEach(x => x !== target && x.classList.remove('drop'));
      if (target && !S.drag.codes.every(c => target.dataset.codes.split(',').includes(c))) { target.classList.add('drop'); $('.ghost', grid)?.remove(); return; }
      const m = minuteAt(e), len = S.drag.duration || Math.max(GRID.snap, Math.min(S.drag.tasks?.[0]?.estimate_minutes || 60, 8 * 60));
      let g = $('.ghost', grid);
      if (!g) { g = h('div', { class: 'ghost' }); grid.append(g); }
      g.style.top = `${yOf(m)}px`; g.style.height = `${len * GRID.ppm}px`;
      g.textContent = `${hhmm(m)} to ${hhmm(m + len)}`;
    });
    grid.addEventListener('dragleave', (e) => { if (!grid.contains(e.relatedTarget)) { $('.ghost', grid)?.remove(); $$('.blk.drop', grid).forEach(x => x.classList.remove('drop')); } });
    grid.addEventListener('drop', (e) => {
      e.preventDefault();
      const dr = S.drag; $('.ghost', grid)?.remove(); if (!dr || dr.readOnly) return;
      const target = e.target.closest('.blk');
      if (target) {
        target.classList.remove('drop');
        const codes = target.dataset.codes.split(',');
        if (dr.codes.every(c => codes.includes(c))) return;
        const [s, en] = target.dataset.slot.split('-').map(Number);
        plan([...new Set([...codes, ...dr.codes])], s, en, date);   // do them together
        return;
      }
      const m = minuteAt(e);
      plan(dr.codes, m, dr.duration ? m + dr.duration : null, date);
    });
  }
  const scroll = h('div', { class: 'clock-scroll' }, grid);
  scroll.addEventListener('scroll', () => { S.clockTop = scroll.scrollTop; });
  return h('section', { class: 'clock-box', 'aria-label': 'The clock' }, scroll);
}

function blockEl(b, editable) {
  const many = b.tasks.length > 1;
  const objs = new Set(b.tasks.map(t => t.objective?.code || ''));
  const top = b.tasks.reduce((p, t) => (t.priority && (!p || t.priority < p) ? t.priority : p), null);
  const allDone = b.tasks.every(t => t.state === 'completed');
  const running = b.tasks.some(t => t.running_user_ids.length);
  const short = (b.end - b.start) < 45;
  const codes = b.tasks.map(t => t.code);
  const label = many ? (objs.size === 1 && b.tasks[0].objective ? `${b.tasks[0].objective.title}, ${b.tasks.length} tasks` : `${b.tasks.length} tasks together`) : null;
  const row = (t) => {
    const mineRunning = t.running_user_ids.includes(S.me.id);
    const can = canChange(t) && t.state !== 'completed';
    const r = h('div', { class: 'blk-row' + (t.state === 'completed' ? ' done' : ''), draggable: can && many ? 'true' : 'false' },
      t.priority ? h('span', { class: `tag ${t.priority}` }, t.priority) : null,
      h('button', { class: 'blk-title', onclick: (e) => { e.stopPropagation(); openTask(t.code); }, title: [shown(t), t.title].filter(Boolean).join(' ') }, t.title),
      can && (t.owner?.id === S.me.id || S.me.is_director) ? h('button', { class: 'go' + (mineRunning ? ' on' : ''), title: mineRunning ? 'Pause' : 'Start', 'aria-label': `${mineRunning ? 'Pause' : 'Start'} ${t.title}`, html: mineRunning ? ICON.pause : ICON.play,
        onclick: (e) => { e.stopPropagation(); act(() => api('POST', `/tasks/${t.code}/${mineRunning ? 'pause' : 'start'}`)); } }) : null,
      can ? h('button', { class: 'go', title: 'Mark completed', 'aria-label': `Complete ${t.title}`, html: ICON.check,
        onclick: (e) => { e.stopPropagation(); act(() => api('POST', `/tasks/${t.code}/complete`, {}), 'Completed'); } }) : null);
    if (can && many) dragFrom(r, () => ({ codes: [t.code], tasks: [t], fromClock: true }));   // pull one out of the block
    return r;
  };
  const time = h('span', { class: 'blk-time' }, `${hhmm(b.start)} to ${hhmm(b.end)}`);
  const el = h('div', { class: 'blk' + (many ? ' many' : '') + (allDone ? ' done' : '') + (running ? ' on' : '') + (short ? ' short' : ''),
    'data-p': top || '', 'data-codes': codes.join(','), 'data-slot': `${b.start}-${b.end}`,
    style: `top:${yOf(b.start)}px;height:${(b.end - b.start) * GRID.ppm - 2}px;left:calc(var(--gut) + (100% - var(--gut)) * ${b.col} / ${b.cols});width:calc((100% - var(--gut)) / ${b.cols} - 6px)`,
    draggable: editable ? 'true' : 'false' },
    h('div', { class: 'blk-head' }, time, label ? h('span', { class: 'blk-label' }, label) : null),
    short && many ? h('div', { class: 'blk-row' }, h('button', { class: 'blk-title', onclick: () => openTask(b.tasks[0].code) }, `${b.tasks[0].title} and ${b.tasks.length - 1} more`)) : b.tasks.map(row));
  if (!editable) return el;
  dragFrom(el, () => ({ codes, tasks: b.tasks, duration: b.end - b.start, fromClock: true }));

  // stretch: pull the bottom edge
  const grip = h('div', { class: 'grip', title: 'Drag to change how long', 'aria-hidden': 'true' });
  grip.addEventListener('pointerdown', (e) => {
    e.preventDefault(); e.stopPropagation();
    S.resizing = true; grip.setPointerCapture(e.pointerId);
    const y0 = e.clientY; let end = b.end;
    const move = (ev) => {
      end = Math.max(b.start + GRID.snap, Math.min(GRID.to, Math.round((b.end + (ev.clientY - y0) / GRID.ppm) / GRID.snap) * GRID.snap));
      el.style.height = `${(end - b.start) * GRID.ppm - 2}px`;
      time.textContent = `${hhmm(b.start)} to ${hhmm(end)}`;
    };
    const up = () => {
      grip.removeEventListener('pointermove', move); grip.removeEventListener('pointerup', up); grip.removeEventListener('pointercancel', up);
      setTimeout(() => { S.resizing = false; }, 0);
      if (end !== b.end) plan(codes, b.start, end);
    };
    grip.addEventListener('pointermove', move); grip.addEventListener('pointerup', up); grip.addEventListener('pointercancel', up);
  });
  el.append(grip);
  return el;
}

/* ------------------------------------------------------------------ team timeline */

function renderTeam(st) {
  const T = S.team; if (!T) return;
  fitDay();
  const hl = T.headline;
  const span = DAY_END - DAY_START;
  const nowM = minutesOfDay(new Date()) - DAY_START;
  const hours = [];
  for (let m = DAY_START; m <= DAY_END; m += 60) hours.push(m);
  const row = (p) => {
    const track = h('div', { class: 'tl-track', style: `--hours:${(DAY_END - DAY_START) / 60}` });
    for (const s of p.strip) {
      const a = ts(s.started_at), b = s.ended_at ? ts(s.ended_at) : new Date();
      const from = istDay(a) === S.me.today ? minutesOfDay(a) : DAY_START;
      const to = istDay(b) === S.me.today ? minutesOfDay(b) : DAY_END;
      const l = Math.max(0, from - DAY_START), r = Math.min(span, to - DAY_START);
      if (r <= l) continue;
      track.append(h('button', { class: 'tl-block' + (!s.ended_at ? ' on' : s.came_up ? ' cu' : ''),
        style: `left:${(l / span) * 100}%;width:${Math.max(.6, ((r - l) / span) * 100)}%`,
        title: `${s.task_path_code ? s.task_path_code + ' ' : ''}${s.task_title}\n${timeOf(a)} to ${s.ended_at ? timeOf(b) : 'now'}`, onclick: () => openTask(s.task_code) },
      s.task_title));
    }
    if (nowM > 0 && nowM < span) track.append(h('span', { class: 'tl-now', style: `left:${(nowM / span) * 100}%` }));
    return h('div', { class: 'tl-row' },
      h('button', { class: 'tl-who', onclick: () => { S.person = p.id; setView('day'); } },
        h('span', { class: 'face', 'data-s': p.status }, initials(p.name)),
        h('span', { style: 'min-width:0' }, h('span', { class: 'who-name', style: 'display:block' }, p.name),
          h('span', { class: 'who-now' + (p.running.length ? ' on' : ''), style: 'display:block' },
            p.running.length ? `On ${p.running[0].task_title}` : p.status === 'not_started' ? 'Not started' : p.status === 'blocked' ? 'Stuck' : 'Paused'))),
      track,
      h('div', { class: 'tl-stats' },
        h('span', {}, h('b', {}, mins(p.worked_minutes)), ' worked'),
        h('span', {}, h('b', {}, p.done.length), ` of ${p.done.length + p.planned.length} done`),
        p.came_up.length ? h('span', { class: 'warn' }, `${p.came_up.length} came up`) : null,
        p.moved.length ? h('span', { class: 'warn', title: p.moved.map(m => `${m.code}: ${m.reason}`).join('\n') }, `${p.moved.length} moved`) : null,
        p.blocked.length ? h('span', { class: 'bad', title: p.blocked.map(t => `${t.title}: ${t.blocked_reason}`).join('\n') }, `${p.blocked.length} stuck`) : null));
  };
  const seen = new Set();
  const rows = [h('div', { class: 'tl-row head' }, h('span', { style: 'padding-left:14px' }, 'Person'),
    h('div', { class: 'tl-hours' }, hours.map(m => h('span', { style: `left:${((m - DAY_START) / span) * 100}%` }, String(m / 60)))),
    h('span', { style: 'padding-left:14px' }, 'Today')) ];
  const add = (label, ids) => {
    const ps = ids.map(person).filter(p => p && !seen.has(p.id) && seen.add(p.id));
    if (!ps.length) return;
    rows.push(h('div', { class: 'tl-row dept' }, label));
    ps.forEach(p => rows.push(row(p)));
  };
  add('Leadership', T.org.directors);
  T.org.departments.forEach(d => add(d.name, [d.hod_id, ...d.member_ids].filter(Boolean)));
  add('Others', T.org.no_department);
  put(st, 
    h('div', { class: 'stage-head' }, h('h1', {}, 'The team today')),
    h('div', { class: 'headline' },
      h('div', {}, h('b', {}, `${hl.on_something_now} of ${hl.people}`), 'working right now'),
      h('div', {}, h('b', {}, mins(hl.worked_minutes)), 'worked so far'),
      h('div', {}, h('b', {}, hl.done_today), 'finished today'),
      h('div', {}, h('b', {}, hl.came_up_today), 'came up'),
      h('div', {}, h('b', {}, hl.moved_today), 'moved to later'),
      h('div', {}, h('b', {}, hl.blocked), 'stuck'),
      h('div', {}, h('b', { style: hl.late ? 'color:var(--p1)' : '' }, hl.late), 'past their date')),
    h('div', { class: 'tl' }, rows),
    T.late.length ? h('div', { class: 'sect' }, h('h3', {}, 'Past their expected date'),
      h('div', { class: 'board', style: 'grid-template-columns:repeat(auto-fill,minmax(260px,1fr))' }, T.late.map(card))) : null);
}

/* ------------------------------------------------------------------ sheet (the Excel tracker) */

const SHEET_COLS = [
  { key: 'code', label: 'Code', w: 84 },
  { key: 'title', label: 'Task', w: 340, edit: 'text' },
  { key: 'owner', label: 'Owner', w: 130, edit: 'owner' },
  { key: 'state', label: 'Status', w: 120, edit: 'state' },
  { key: 'priority', label: 'Priority', w: 76 },
  { key: 'plan_date', label: 'Planned for', w: 110, edit: 'date' },
  { key: 'start_date', label: 'Start', w: 110, edit: 'date' },
  { key: 'due_date', label: 'Expected', w: 110, edit: 'date' },
  { key: 'completed_at', label: 'Completed', w: 110 },
  { key: 'estimate_minutes', label: 'Est.', w: 76, edit: 'mins', num: true },
  { key: 'taken_minutes', label: 'Taken', w: 76, num: true },
  { key: 'note', label: 'Current status', w: 260 },
];
function sheetQuery() {
  const f = S.sheetFilter, q = new URLSearchParams({ limit: '200' });
  if (f.state && f.state !== 'open' && f.state !== 'all') q.set('state', f.state);
  if (f.owner) q.set('owner', f.owner);
  if (f.q) q.set('q', f.q);
  if (f.late) q.set('late', 'true');
  return q.toString();
}
function sheetRows() {
  const rows = S.sheet ? S.sheet.rows : [];
  return S.sheetFilter.state === 'open' ? rows.filter(r => r.state !== 'completed') : rows;
}
function cellText(t, key) {
  switch (key) {
    case 'owner': return t.owner ? t.owner.name : '';
    case 'state': return STATES[t.state] + (t.blocked ? ', stuck' : '');
    case 'priority': return t.priority || '';
    case 'plan_date': case 'start_date': case 'due_date': return t[key] ? dayLabel(t[key]) : '';
    case 'completed_at': return t.completed_at ? dayLabel(istDay(ts(t.completed_at))) : '';
    case 'estimate_minutes': return t.estimate_minutes ? mins(t.estimate_minutes) : '';
    case 'taken_minutes': return t.taken_minutes ? mins(t.taken_minutes) : '';
    case 'note': return t.blocked ? `Stuck: ${t.blocked_reason || ''}` : t.moved ? `Moved: ${t.moved.reason}` : t.running_user_ids.length ? 'Being worked on now' : t.late_days ? `${t.late_days} days late` : '';
    default: return t[key] ?? '';
  }
}

function renderSheet(st) {
  const f = S.sheetFilter;
  const reload = () => loadStage().then(renderStage).catch(e => toast(e.message, true));
  const people = S.team ? S.team.people : [];
  const rows = sheetRows();
  S.sel = S.sel || { r: 0, c: 1 };
  S.sel.r = Math.min(S.sel.r, Math.max(rows.length - 1, 0));
  const table = h('table', { class: 'grid', role: 'grid', 'aria-label': 'Tasks' },
    h('thead', {}, h('tr', {}, SHEET_COLS.map((c, i) => h('th', { class: (c.num ? 'num ' : '') + (i === 0 ? 'rowhead' : ''), style: `min-width:${c.w}px;max-width:${c.w}px` }, c.label)))),
    h('tbody', {}, rows.map((t, r) => h('tr', {}, SHEET_COLS.map((c, ci) => {
      const td = h('td', { class: (c.num ? 'num ' : '') + (ci === 0 ? 'rowhead ' : '') + (S.sel.r === r && S.sel.c === ci ? 'sel' : ''),
        style: `min-width:${c.w}px;max-width:${c.w}px;overflow:hidden;text-overflow:ellipsis`,
        onclick: () => { S.sel = { r, c: ci }; markSel(table); if (ci === 0) openTask(t.code); },
        ondblclick: () => { S.sel = { r, c: ci }; editCell(table); } },
      c.key === 'state' ? h('span', { class: 'state', 'data-s': t.state }, cellText(t, c.key))
        : c.key === 'priority' && t.priority ? h('span', { class: `tag ${t.priority}` }, t.priority)
        : c.key === 'code' ? h('a', { href: '#', onclick: (e) => e.preventDefault() }, t.path_code || '')
        : cellText(t, c.key));
      return td;
    })))));
  S.sheetTable = table;
  put(st, 
    h('div', { class: 'stage-head' }, h('h1', {}, 'Sheet'), h('span', { class: 'sum' }, `${rows.length} tasks${S.sheet && S.sheet.next_cursor ? ' shown, more below' : ''}. Arrows to move, Enter to edit.`)),
    h('div', { class: 'filters', style: 'margin-bottom:10px' },
      h('select', { class: 'field', 'aria-label': 'Status', onchange: (e) => { f.state = e.target.value; reload(); } },
        [['open', 'Open'], ['all', 'All'], ...Object.entries(STATES)].map(([v, l]) => h('option', { value: v, selected: f.state === v }, l))),
      h('select', { class: 'field', 'aria-label': 'Person', onchange: (e) => { f.owner = e.target.value; reload(); } },
        h('option', { value: '' }, 'Everyone'), people.map(p => h('option', { value: p.id, selected: String(f.owner) === String(p.id) }, p.name))),
      h('label', { class: 'check' }, h('input', { type: 'checkbox', checked: f.late, onchange: (e) => { f.late = e.target.checked; reload(); } }), 'Only late'),
      h('input', { class: 'field', type: 'search', placeholder: 'Filter by words', value: f.q, style: 'width:220px', onchange: (e) => { f.q = e.target.value.trim(); reload(); } })),
    h('div', { class: 'grid-wrap' }, table),
    S.sheet && S.sheet.next_cursor ? h('button', { class: 'btn more', onclick: async () => {
      const more = await api('GET', '/sheet?' + sheetQuery() + '&cursor=' + encodeURIComponent(S.sheet.next_cursor));
      S.sheet = { rows: [...S.sheet.rows, ...more.rows], next_cursor: more.next_cursor }; renderStage();
    } }, 'Show more') : null);
}
function markSel(table) {
  table.querySelectorAll('td.sel').forEach(td => td.classList.remove('sel'));
  const tr = table.tBodies[0].rows[S.sel.r]; if (!tr) return;
  const td = tr.cells[S.sel.c]; td.classList.add('sel'); td.scrollIntoView({ block: 'nearest', inline: 'nearest' });
}
function sheetKey(e) {
  const rows = sheetRows(); if (!rows.length || !S.sheetTable) return false;
  const k = e.key;
  if (['ArrowDown', 'ArrowUp', 'ArrowLeft', 'ArrowRight', 'Tab'].includes(k)) {
    e.preventDefault();
    if (k === 'ArrowDown') S.sel.r = Math.min(rows.length - 1, S.sel.r + 1);
    if (k === 'ArrowUp') S.sel.r = Math.max(0, S.sel.r - 1);
    if (k === 'ArrowLeft' || (k === 'Tab' && e.shiftKey)) S.sel.c = Math.max(0, S.sel.c - 1);
    if (k === 'ArrowRight' || (k === 'Tab' && !e.shiftKey)) S.sel.c = Math.min(SHEET_COLS.length - 1, S.sel.c + 1);
    markSel(S.sheetTable); return true;
  }
  if (k === 'Enter' || k === 'F2') { e.preventDefault(); if (S.sel.c === 0) openTask(rows[S.sel.r].code); else editCell(S.sheetTable); return true; }
  if (k.length === 1 && SHEET_COLS[S.sel.c].edit === 'text') { editCell(S.sheetTable, k); e.preventDefault(); return true; }
  return false;
}
function editCell(table, firstKey) {
  const t = sheetRows()[S.sel.r], col = SHEET_COLS[S.sel.c];
  if (!t || !col.edit) return;
  if (!canChange(t)) { toast('Only the owner, their HOD or Sir can change this task.', true); return; }
  const td = table.tBodies[0].rows[S.sel.r].cells[S.sel.c];
  let input;
  if (col.edit === 'state') input = h('select', {}, Object.entries(STATES).map(([v, l]) => h('option', { value: v, selected: t.state === v }, l)));
  else if (col.edit === 'owner') input = h('select', {}, S.team.people.map(p => h('option', { value: p.id, selected: t.owner?.id === p.id }, p.name)));
  else if (col.edit === 'date') input = h('input', { type: 'date', value: t[col.key] || '' });
  else if (col.edit === 'mins') input = h('input', { value: t.estimate_minutes ? mins(t.estimate_minutes).replace(' ', '') : '', placeholder: '1h30' });
  else input = h('input', { value: firstKey != null ? firstKey : t.title });
  td.classList.add('edit'); put(td, input); input.focus();
  if (input.select && firstKey == null && input.type !== 'date') input.select();
  let closed = false;
  const close = (save) => {
    if (closed) return; closed = true;
    if (save) saveCell(t, col, input.value); else renderStage();
  };
  input.addEventListener('keydown', (e) => {
    e.stopPropagation();
    if (e.key === 'Enter') { e.preventDefault(); close(true); S.sel.r = Math.min(sheetRows().length - 1, S.sel.r + 1); }
    if (e.key === 'Escape') { e.preventDefault(); close(false); }
    if (e.key === 'Tab') { e.preventDefault(); close(true); }
  });
  input.addEventListener('blur', () => close(true));
  if (input.tagName === 'SELECT') input.addEventListener('change', () => close(true));
}
async function saveCell(t, col, raw) {
  let r = null;
  if (col.edit === 'state') {
    if (raw !== t.state) r = await act(() => api('POST', `/tasks/${t.code}/state`, { state: raw }));
  } else if (col.edit === 'owner') {
    if (Number(raw) !== t.owner?.id) {
      const reason = await askReason(`Hand it to ${person(Number(raw))?.name}?`, 'They will see it on their day.');
      if (reason) r = await act(() => api('POST', `/tasks/${t.code}/handover`, { to_user_id: Number(raw), reason }));
    }
  } else {
    let value = raw;
    if (col.edit === 'mins') { value = parseMins(raw); if (Number.isNaN(value)) { toast('Type the estimate like 45m, 2h or 1h30.', true); renderStage(); return; } }
    if (col.edit === 'date') value = raw || null;
    if (col.edit === 'text' && !value) { renderStage(); return; }
    const old = col.key === 'estimate_minutes' ? t.estimate_minutes : t[col.key];
    if ((old ?? null) !== (value ?? null)) {
      if (col.key === 'plan_date') { await planFor(t, value); r = true; }
      else {
        const body = { version: t.version, [col.key]: value };
        if (col.key === 'due_date' && t.due_date) {
          body.reason = await askReason('Change when it is expected?', 'Sir sees the reason.');
          if (!body.reason) { renderStage(); return; }
        }
        r = await act(() => api('PATCH', `/tasks/${t.code}`, body));
      }
    }
  }
  if (r && r !== true && r.code) {
    const i = S.sheet.rows.findIndex(x => x.code === r.code);
    if (i >= 0) S.sheet.rows[i] = r;
  }
  renderStage();
}

/* ------------------------------------------------------------------ runway (Sir's cash sheet) */

const UNIT = { k: 1e3, l: 1e5, lac: 1e5, lakh: 1e5, lakhs: 1e5, cr: 1e7, crore: 1e7, crores: 1e7 };
/** "1,50,000" "1.5L" "50k" "2 cr" "=150000*1.1" -> number; '' -> null (clear); bad -> NaN */
function parseAmount(raw) {
  let t = String(raw ?? '').trim().toLowerCase().replace(/[₹,\s]/g, '');
  if (t === '') return null;
  const formula = t.startsWith('=');
  if (formula) t = t.slice(1);
  t = t.replace(/(\d+(?:\.\d+)?)(crores|crore|cr|lakhs|lakh|lac|l|k)/g, (_, n, u) => `(${n}*${UNIT[u]})`);
  if (!formula && !/^\(?[\d.]+(\*\d+)?\)?$/.test(t)) return NaN;
  const v = calc(t);
  return isFinite(v) ? Math.round(v * 100) / 100 : NaN;
}
/** + - * / and brackets over plain numbers: nothing typed is ever run as code. */
function calc(src) {
  let i = 0;
  const num = () => {
    if (src[i] === '(') { i++; const v = sum(); if (src[i] !== ')') return NaN; i++; return v; }
    if (src[i] === '-') { i++; return -num(); }
    const m = /^\d+(\.\d+)?|^\.\d+/.exec(src.slice(i)); if (!m) return NaN; i += m[0].length; return +m[0];
  };
  const prod = () => { let v = num(); while (src[i] === '*' || src[i] === '/') { const op = src[i++]; const r = num(); v = op === '*' ? v * r : v / r; } return v; };
  const sum = () => { let v = prod(); while (src[i] === '+' || src[i] === '-') { const op = src[i++]; const r = prod(); v = op === '+' ? v + r : v - r; } return v; };
  const v = sum(); return i === src.length ? v : NaN;
}
const money = (v) => (v == null ? '' : (v < 0 ? '−' : '') + Math.round(Math.abs(v)).toLocaleString('en-IN'));
const MS = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
const addM = (m, n) => { const d = new Date(Date.UTC(+m.slice(0, 4), +m.slice(5) - 1 + n, 1)); return d.toISOString().slice(0, 7); };
const mRange = (a, b) => { const out = []; for (let m = a; m <= b; m = addM(m, 1)) out.push(m); return out; };
const mHead = (m) => `${MS[+m.slice(5) - 1]} ${m.slice(2, 4)}`;
const mLong = (m) => `${MS[+m.slice(5) - 1]} ${m.slice(0, 4)}`;
const PRODUCT_SUB = { billed: 'to come in this month, with GST', figures: 'changes month to month', fixed: 'same every month', once: 'only months typed in' };
const EXPENSE_SUB = { monthly: 'same every month', varies: 'repeats the last figure', once: 'one-off' };

/** Same rows, in the same order, as the Runway sheet Sir approved. */
function rwRows(rw, months) {
  const { data, summary: s } = rw, g = s.grid, rows = [];
  const total = (list) => Object.fromEntries(months.map(m => [m, { v: list.reduce((a, r) => a + (r.values[m]?.v || 0), 0), how: 'total' }]));
  rows.push({ key: 'h-inc', kind: 'section', label: 'Money coming in', values: {} });
  const inc = data.products.map(p => {
    const ps = s.products.find(x => x.id === p.id);
    return { key: `p${p.id}`, kind: 'line', label: p.name, sub: PRODUCT_SUB[p.tracking] + (p.pay_delay ? ', paid the month after' : ''), ref: `p:${p.id}`,
      values: Object.fromEntries(Object.entries(ps?.grid || {}).map(([m, c]) => [m, { v: c.v, how: c.how }])) };
  });
  for (const r of inc) {
    rows.push(r);
    const p = data.products.find(x => `p:${x.id}` === r.ref), ps = s.products.find(x => x.id === p.id);
    if (!ps?.cash) continue;
    const cash = Object.entries(ps.cash);
    rows.push({ key: `r${p.id}`, kind: 'line', label: 'Received', sub: 'came into the bank; blank = paid in full', ref: `r:${p.id}`,
      values: Object.fromEntries(cash.map(([m, c]) => [m, c.received != null ? { v: c.received, how: 'typed' }
        : { v: Math.max(c.expected - (c.tds || 0), 0), how: m < s.current_month ? 'rule' : 'forecast' }])) });
    if (p.tracking === 'billed' || Object.keys(p.tds || {}).length)
      rows.push({ key: `t${p.id}`, kind: 'line', label: 'TDS cut by client', sub: 'we get it back at tax time', ref: `t:${p.id}`,
        values: Object.fromEntries(Object.entries(p.tds || {}).map(([m, v]) => [m, { v, how: 'typed' }])) });
    if (cash.some(([, c]) => c.pending != null && Math.abs(c.pending) >= 1))
      rows.push({ key: `o${p.id}`, kind: 'calc', label: 'Yet to come in', sub: 'due − received − TDS',
        values: Object.fromEntries(cash.filter(([, c]) => c.pending != null).map(([m, c]) => [m, { v: Math.round(c.pending), how: 'total' }])) });
  }
  rows.push({ key: 't-inc', kind: 'total', label: 'Total to come in', values: total(inc) });
  rows.push({ key: 'c-recv', kind: 'calc', label: 'Money in the bank that month', sub: 'unpaid amounts are expected this month',
    values: Object.fromEntries(months.map(m => [m, { v: g.income_total[m] || 0, how: 'total' }])) });
  rows.push({ key: 'h-exp', kind: 'section', label: 'Money going out', values: {} });
  for (const c of data.categories) {
    const lines = data.expenses.filter(e => e.category_id === c.id).map(e => ({
      key: `e${e.id}`, kind: 'line', label: e.name, ref: `e:${e.id}`,
      sub: e.how === 'monthly' ? `same every month${e.raise ? `, +${e.raise}% each April` : ''}` : EXPENSE_SUB[e.how],
      values: Object.fromEntries(Object.entries(g.expenses[String(e.id)] || {}).map(([m, x]) => [m, { v: x.v, how: x.how }])) }));
    rows.push({ key: `c${c.id}`, kind: 'cat', label: c.name, values: total(lines) }, ...lines);
  }
  for (const p of data.products.filter(x => x.cost_label)) {
    const ps = s.products.find(x => x.id === p.id);
    rows.push({ key: `lc${p.id}`, kind: 'calc', label: `${p.name} ${p.cost_label.toLowerCase()}`, sub: 'grows with its income',
      values: Object.fromEntries(Object.entries(ps?.grid || {}).map(([m, c]) => [m, { v: c.cost, how: 'forecast' }])) });
  }
  rows.push({ key: 'buf', kind: 'calc', label: `Safety buffer (${data.settings.buffer_pct}%)`, sub: 'added to months ahead',
    values: Object.fromEntries(Object.entries(g.buffer).map(([m, v]) => [m, { v, how: 'forecast' }])) });
  rows.push({ key: 't-exp', kind: 'total', label: 'Total going out', values: Object.fromEntries(months.map(m => [m, { v: g.cost_total[m] || 0, how: 'total' }])) });
  rows.push({ key: 'net', kind: 'total', label: 'In minus out', values: Object.fromEntries(months.map(m => [m, { v: (g.income_total[m] || 0) - (g.cost_total[m] || 0), how: 'total' }])) });
  rows.push({ key: 'h-cap', kind: 'section', label: 'Money put in', values: {} });
  rows.push({ key: 'cap', kind: 'line', label: 'Capital', sub: 'type an amount into its month', ref: 'cap',
    values: Object.fromEntries(Object.entries(g.capital).filter(([, v]) => v).map(([m, v]) => [m, { v, how: 'typed' }])) });
  rows.push({ key: 'cash', kind: 'total', label: 'Cash at the end of the month', tone: 'cash',
    values: Object.fromEntries(months.map(m => [m, { v: g.cash[m] ?? 0, how: 'total' }])) });
  return rows;
}
const HOW = { typed: 'Typed in', rule: 'Worked out from the line’s rule', forecast: 'Forecast', estimated: 'Estimated from figures so far', so_far: 'So far this month', total: 'Worked out', missing: 'Nothing yet' };

function renderRunway(st) {
  const rw = S.runway; if (!rw) { put(st, h('p', { class: 'muted' }, 'Loading…')); return; }
  const s = rw.summary, cur = s.current_month;
  const months = mRange(s.start_month <= cur ? s.start_month : cur, addM(cur, S.ahead - 1));
  const rows = rwRows(rw, months);
  S.rw = { rows, months };
  const editable = (r) => r && r.kind === 'line' && r.ref;
  if (!S.rwSel) S.rwSel = { r: Math.max(rows.findIndex(editable), 0), c: Math.max(months.indexOf(cur), 0) };
  if (!S.rwAnchor) S.rwAnchor = { ...S.rwSel };
  const tone = s.state === 'green' ? 'good' : s.state === 'amber' ? 'mid' : s.state === 'red' ? 'bad' : '';
  const ex = s.expected || {};
  const fx = h('input', { id: 'fx', 'aria-label': 'Cell value', autocomplete: 'off' });
  const where = h('span', { class: 'where' }), how = h('span', { class: 'how' });
  const table = h('table', { class: 'grid rw' },
    h('thead', {}, h('tr', {}, h('th', { class: 'rowhead' }, 'Line'),
      months.map(m => h('th', { class: 'num' + (m === cur ? ' cur' : '') }, mHead(m), h('span', { class: 'when' }, m < cur ? 'actual' : m === cur ? 'now' : 'plan'))))),
    h('tbody', {}, rows.map((row, ri) => h('tr', { class: row.kind + (row.tone ? ' ' + row.tone : '') },
      h('td', { class: 'rowhead', title: row.sub ? `${row.label}: ${row.sub}` : row.label }, row.label, row.sub && row.kind !== 'section' ? h('span', { class: 'sub' }, row.sub) : null),
      row.kind === 'section' ? months.map(() => h('td', {})) : months.map((m, ci) => {
        const cell = row.values[m];
        const td = h('td', { class: 'v ' + (cell?.how || '') + (cell && cell.v < 0 ? ' neg' : ''), 'data-r': ri, 'data-c': ci }, cell ? money(cell.v) : '');
        td.addEventListener('mousedown', (e) => { e.preventDefault(); rwSelect({ r: ri, c: ci }, e.shiftKey); S.rwDrag = true; });
        td.addEventListener('mouseenter', () => { if (S.rwDrag) rwSelect({ r: ri, c: ci }, true); });
        td.addEventListener('dblclick', () => { fx.focus(); fx.select(); });
        return td;
      })))));
  document.addEventListener('mouseup', () => { S.rwDrag = false; }, { once: true });
  fx.addEventListener('keydown', (e) => {
    if (e.key === 'Enter' || e.key === 'Tab') { e.preventDefault(); rwWrite(fx.value); rwMove(e.key === 'Tab' ? 0 : 1, e.key === 'Tab' ? 1 : 0); fx.blur(); }
    if (e.key === 'Escape') { e.preventDefault(); rwShow(); fx.blur(); }
  });
  fx.addEventListener('paste', (e) => { const text = e.clipboardData.getData('text'); if (/[\t\n]/.test(text.trim())) { e.preventDefault(); rwPaste(text); fx.blur(); } });
  S.rwEls = { table, fx, where, how };
  put(st, 
    h('div', { class: 'stage-head' }, h('h1', {}, 'Runway'), h('span', { class: 'sum' }, 'Type into a cell, paste from Excel, Delete to clear, Ctrl+Z to undo. Amounts like 1.5L, 50k, 2cr or =150000*1.1.')),
    h('div', { class: 'rw-top' },
      h('div', { class: tone }, h('b', {}, ex.runway != null ? `${ex.runway} months` : 'Lasts'), 'the money lasts, expected'),
      h('div', {}, h('b', {}, money(s.cash_now)), `cash at end of ${mLong(s.last_month)}`),
      h('div', {}, h('b', {}, ex.be ? mLong(ex.be) : 'Not yet'), 'break-even, expected'),
      s.need ? h('div', { class: 'bad' }, h('b', {}, money(s.need)), 'more needed to stay above zero') : null,
      h('div', { style: 'margin-left:auto' }, h('span', { class: 'seg' }, [6, 12, 18, 24].map(n => h('button', { 'aria-pressed': S.ahead === n ? 'true' : 'false', onclick: () => { S.ahead = n; renderStage(); } }, `${n}m`))), h('span', { class: 'muted', style: 'display:block;font-size:12px;margin-top:4px' }, 'months ahead'))),
    h('div', { class: 'fx' }, where, fx, how),
    h('div', { class: 'grid-wrap', style: 'max-height:calc(100vh - 330px)' }, table));
  rwPaint();
}
function rwBox() { const a = S.rwAnchor, b = S.rwSel; return { r0: Math.min(a.r, b.r), r1: Math.max(a.r, b.r), c0: Math.min(a.c, b.c), c1: Math.max(a.c, b.c) }; }
function rwSelect(pos, extend) { S.rwSel = pos; if (!extend) S.rwAnchor = { ...pos }; rwPaint(); }
function rwMove(dr, dc, extend) {
  const { rows, months } = S.rw;
  let r = S.rwSel.r;
  if (dr) { do { r += dr; } while (r >= 0 && r < rows.length && rows[r].kind === 'section'); if (r < 0 || r >= rows.length) r = S.rwSel.r; }
  const c = Math.max(0, Math.min(months.length - 1, S.rwSel.c + dc));
  rwSelect({ r, c }, extend);
}
function rwPaint() {
  const { table } = S.rwEls || {}; if (!table) return;
  table.querySelectorAll('td.sel, td.in').forEach(td => td.classList.remove('sel', 'in'));
  const b = rwBox();
  for (let r = b.r0; r <= b.r1; r++) for (let c = b.c0; c <= b.c1; c++) {
    const td = table.querySelector(`td[data-r="${r}"][data-c="${c}"]`); if (td) td.classList.add('in');
  }
  const td = table.querySelector(`td[data-r="${S.rwSel.r}"][data-c="${S.rwSel.c}"]`);
  if (td) { td.classList.add('sel'); td.scrollIntoView({ block: 'nearest', inline: 'nearest' }); }
  rwShow();
}
function rwShow() {
  const { fx, where, how } = S.rwEls; const { rows, months } = S.rw;
  const row = rows[S.rwSel.r], m = months[S.rwSel.c], cell = row?.values[m];
  where.textContent = row ? `${row.label}, ${mLong(m)}` : '';
  fx.value = row && row.ref && cell && cell.how === 'typed' ? String(cell.v) : '';
  fx.placeholder = cell ? money(cell.v) : '';
  fx.disabled = !(row && row.kind === 'line' && row.ref);
  how.textContent = S.rwSaving ? 'Saving…' : !row?.ref ? 'Worked out, not typed' : HOW[cell?.how] || 'Empty';
}
function rwKey(e) {
  if (!S.rw) return false;
  const k = e.key;
  if ((e.metaKey || e.ctrlKey) && k.toLowerCase() === 'z') { e.preventDefault(); rwUndo(); return true; }
  const arrows = { ArrowDown: [1, 0], ArrowUp: [-1, 0], ArrowLeft: [0, -1], ArrowRight: [0, 1] };
  if (arrows[k]) { e.preventDefault(); rwMove(...arrows[k], e.shiftKey); return true; }
  if (k === 'Tab') { e.preventDefault(); rwMove(0, e.shiftKey ? -1 : 1); return true; }
  if (k === 'Delete' || k === 'Backspace') { e.preventDefault(); rwWrite(''); return true; }
  if (k === 'Enter' || k === 'F2') { e.preventDefault(); S.rwEls.fx.focus(); return true; }
  if (k.length === 1 && /[\d.=₹kKlLcC-]/.test(k)) { e.preventDefault(); const fx = S.rwEls.fx; if (!fx.disabled) { fx.focus(); fx.value = k; } return true; }
  return false;
}
document.addEventListener('paste', (e) => {
  if (S.view !== 'runway' || /INPUT|TEXTAREA/.test(document.activeElement?.tagName || '')) return;
  e.preventDefault(); rwPaste(e.clipboardData.getData('text'));
});
/** One value into every selected cell (Excel's "type once, fill the selection"). */
function rwWrite(text) {
  const amount = parseAmount(text);
  if (Number.isNaN(amount)) { toast('That is not an amount. Try 150000, 1.5L, 50k or =150000*1.1.', true); return; }
  const { rows, months } = S.rw, b = rwBox(), changes = [];
  for (let r = b.r0; r <= b.r1; r++) for (let c = b.c0; c <= b.c1; c++)
    if (rows[r].kind === 'line' && rows[r].ref) changes.push({ row: rows[r].ref, month: months[c], amount });
  rwSave(changes);
}
/** A block copied from Excel or Google Sheets, starting at the selected cell. */
function rwPaste(text) {
  const { rows, months } = S.rw, changes = [];
  const lines = text.replace(/\r/g, '').replace(/\n$/, '').split('\n');
  let bad = 0;
  lines.forEach((line, i) => line.split('\t').forEach((v, j) => {
    const row = rows[S.rwSel.r + i], m = months[S.rwSel.c + j];
    if (!row || !m || !(row.kind === 'line' && row.ref)) return;
    const amount = parseAmount(v);
    if (Number.isNaN(amount)) { bad++; return; }
    changes.push({ row: row.ref, month: m, amount });
  }));
  if (bad) toast(`${bad} pasted values were not amounts and were skipped.`, true);
  rwSave(changes);
}
async function rwSave(changes, isUndo) {
  if (!changes.length) return;
  const before = changes.map(c => {
    const row = S.rw.rows.find(r => r.ref === c.row), cell = row?.values[c.month];
    return { row: c.row, month: c.month, amount: cell && cell.how === 'typed' ? cell.v : null };
  });
  S.rwSaving = true; rwShow();
  const r = await act(() => api('POST', '/runway/cells', { changes }));
  S.rwSaving = false;
  if (r) {
    if (!isUndo) (S.rwUndo = S.rwUndo || []).push(before);
    S.runway = r; renderStage();
    toast(`Saved ${changes.length} cell${changes.length === 1 ? '' : 's'}`);
  } else rwShow();
}
function rwUndo() { const last = (S.rwUndo || []).pop(); if (last) rwSave(last, true); else toast('Nothing to undo.'); }

/* ================================================================== task panel */

async function openTask(code) {
  S.panelCode = code;
  await loadPanel().catch(e => toast(e.message, true));
  renderPanel();
}
function closePanel() { S.panelCode = null; S.panel = null; renderPanel(); }

function renderPanel() {
  const box = $('#panel'); if (!box) return;
  if (!S.panel) { box.hidden = true; put(box, ); return; }
  box.hidden = false;
  const { task: t, checklist, sessions, comments, history, subtasks } = S.panel;
  const can = t.can || {};
  const info = t.priority_info || {};
  const call = async (method, path, body, ok) => { const r = await act(() => api(method, path, body), ok); if (r) { await loadPanel(); renderPanel(); } return r; };
  const field = (label, el) => [h('dt', {}, label), h('dd', {}, el)];
  const dateIn = (key, label) => {
    const el = h('input', { class: 'field', type: 'date', value: t[key] || '', disabled: !can.edit });
    el.addEventListener('change', async () => {
      const v = el.value || null;
      if (key === 'plan_date') { await planFor(t, v); await loadPanel(); renderPanel(); return; }
      const body = { version: t.version, [key]: v };
      if (key === 'due_date' && t.due_date) { body.reason = await askReason('Change when it is expected?', 'Sir sees the reason.'); if (!body.reason) { renderPanel(); return; } }
      call('PATCH', `/tasks/${t.code}`, body);
    });
    return field(label, el);
  };
  const title = h('textarea', { class: 'title-in', rows: '2', 'aria-label': 'Title', disabled: !can.edit });
  title.value = t.title;
  title.addEventListener('keydown', (e) => { if (e.key === 'Enter') { e.preventDefault(); title.blur(); } });
  title.addEventListener('blur', () => { const v = title.value.trim(); if (v && v !== t.title) call('PATCH', `/tasks/${t.code}`, { version: t.version, title: v }); });
  const desc = h('textarea', { class: 'field', placeholder: can.edit ? 'Notes, links, what done looks like' : '', disabled: !can.edit, 'aria-label': 'Notes' });
  desc.value = t.description || '';
  desc.addEventListener('blur', () => { if ((desc.value || '') !== (t.description || '')) call('PATCH', `/tasks/${t.code}`, { version: t.version, description: desc.value }); });

  const states = h('div', { class: 'seg', role: 'group', 'aria-label': 'Status' }, Object.entries(STATES).map(([v, l]) =>
    h('button', { 'aria-pressed': t.state === v ? 'true' : 'false', disabled: !can.edit, onclick: () => {
      if (v === t.state) return;
      if (v === 'in_progress') call('POST', `/tasks/${t.code}/start`);
      else if (v === 'paused') call('POST', `/tasks/${t.code}/pause`);
      else if (v === 'completed') call('POST', `/tasks/${t.code}/complete`, {}, 'Completed');
      else call('POST', `/tasks/${t.code}/state`, { state: v });
    } }, l)));

  const prio = h('div', { class: 'sect' }, h('h3', {}, 'Priority'),
    can.set_priority ? h('div', { class: 'row' },
      h('div', { class: 'seg prio-seg', role: 'group', 'aria-label': 'Priority' }, ['P1', 'P2', 'P3', null].map(v =>
        h('button', { 'data-v': v || '', 'aria-pressed': (t.priority || null) === v ? 'true' : 'false', onclick: async () => {
          if ((t.priority || null) === v) return;
          let note = null;
          if (v && S.me.is_director) {
            const a = await ask({ title: `Make it a ${v}?`, text: `${t.owner ? firstName(t.owner.name) : 'The owner'} sees it at the top of their day.${subtasks.length ? ' Its open subtasks get it too.' : ''}`,
              fields: [{ name: 'note', label: 'A line for them (optional)', placeholder: 'Why it matters, by when' }], ok: `Set ${v}` });
            if (!a) return; note = a.note || null;
          }
          call('POST', `/tasks/${t.code}/priority`, { priority: v, note, version: t.version });
        } }, v || 'None')))) : h('div', {}, t.priority ? h('span', { class: `tag ${t.priority}` }, t.priority) : h('span', { class: 'muted' }, 'No priority. Sir or the department head sets it.')),
    t.priority ? h('div', { class: 'sir-note' + (t.priority === 'P2' ? ' p2' : t.priority === 'P3' ? ' p3' : '') },
      info.by_sir ? `Set by ${info.set_by ? firstName(info.set_by.name) : 'Sir'}${info.set_at ? ` ${ago(info.set_at)}` : ''}` : 'Set by the department head',
      info.from_objective ? `, through objective ${info.from_objective}` : info.inherited_from ? `, through "${info.inherited_title || info.inherited_from}"` : '', info.note ? h('div', { style: 'margin-top:4px;color:var(--ink)' }, info.note) : null,
      h('div', { style: 'margin-top:6px' }, info.acknowledged_at ? h('span', { class: 'muted' }, `${t.owner ? firstName(t.owner.name) : 'The owner'} acknowledged it ${ago(info.acknowledged_at)}`)
        : can.acknowledge ? h('button', { class: 'btn small', onclick: () => call('POST', `/tasks/${t.code}/priority/ack`, undefined, 'Sir can see you have it') }, 'Got it')
        : h('span', { style: 'color:var(--p2);font-weight:600' }, 'Not seen by the owner yet'))) : null);

  const owner = h('div', { class: 'row' }, h('span', {}, t.owner ? t.owner.name : 'Nobody'),
    can.edit ? h('button', { class: 'btn small', onclick: async () => {
      const a = await ask({ title: 'Hand it over', fields: [
        { name: 'to', label: 'To', type: 'select', value: '', options: S.team.people.filter(p => p.can_assign && p.id !== t.owner?.id).map(p => ({ value: p.id, label: p.name })) },
        { name: 'reason', label: 'Reason', required: true, placeholder: 'A few words for Sir' }], ok: 'Hand over' });
      if (a && a.to) call('POST', `/tasks/${t.code}/handover`, { to_user_id: Number(a.to), reason: a.reason }, 'Handed over');
    } }, 'Hand over') : null);
  const est = h('input', { class: 'field', value: t.estimate_minutes ? mins(t.estimate_minutes).replace(' ', '') : '', placeholder: '1h30', disabled: !can.edit, style: 'width:110px' });
  est.addEventListener('change', () => { const v = parseMins(est.value); if (Number.isNaN(v)) { toast('Type the estimate like 45m, 2h or 1h30.', true); return; } call('PATCH', `/tasks/${t.code}`, { version: t.version, estimate_minutes: v }); });

  const stuck = t.blocked ? h('div', { class: 'stuck-box' }, h('b', {}, 'Stuck: '), t.blocked_reason || '',
    can.edit ? h('div', { style: 'margin-top:6px' }, h('button', { class: 'btn small', onclick: () => call('POST', `/tasks/${t.code}/unblock`, {}) }, 'It’s moving again')) : null)
    : can.edit && t.state !== 'completed' ? h('button', { class: 'btn small quiet', onclick: async () => {
      const reason = await askReason("What's in the way?", 'Your HOD and Sir see this.'); if (reason) call('POST', `/tasks/${t.code}/block`, { reason });
    } }, "I'm stuck on this") : null;

  const newItem = h('input', { class: 'field', placeholder: 'Add a step', disabled: !can.edit });
  newItem.addEventListener('keydown', (e) => { if (e.key === 'Enter' && newItem.value.trim()) call('POST', `/tasks/${t.code}/checklist`, { title: newItem.value.trim() }); });
  const commentIn = h('textarea', { class: 'field', placeholder: 'Write a comment', 'aria-label': 'Comment', style: 'min-height:56px' });
  const mySessions = sessions.slice(0, 12);

  // its time on the clock
  const tFrom = h('input', { class: 'field', type: 'time', step: '900', value: t.slot?.start || '', disabled: !can.edit, 'aria-label': 'From', style: 'width:118px' });
  const tTo = h('input', { class: 'field', type: 'time', step: '900', value: t.slot?.end || '', disabled: !can.edit, 'aria-label': 'To', style: 'width:118px' });
  const saveSlot = async () => {
    if (!tFrom.value) return;
    await plan([t.code], toMin(tFrom.value), tTo.value ? toMin(tTo.value) : null, t.plan_date || S.me.today);
    await loadPanel(); renderPanel();
  };
  tFrom.addEventListener('change', saveSlot); tTo.addEventListener('change', saveSlot);
  const slotRow = h('div', { class: 'row' }, tFrom, h('span', { class: 'muted' }, 'to'), tTo,
    t.slot && can.edit ? h('button', { class: 'btn quiet small', onclick: async () => { await plan([t.code], null, null, t.plan_date || S.me.today); await loadPanel(); renderPanel(); } }, 'Clear') : null);

  // where it sits: an objective, or another task
  const partOf = h('div', { class: 'row', style: 'gap:6px' },
    t.parent ? h('a', { href: '#', onclick: (e) => { e.preventDefault(); openTask(t.parent.code); } }, [t.parent.path_code, t.parent.title].filter(Boolean).join(' '))
      : t.objective ? h('span', {}, h('b', { class: 'code' }, t.objective.code), ' ', t.objective.title)
      : h('span', { class: 'muted' }, 'Not under an objective'),
    can.edit && !t.parent ? h('button', { class: 'btn quiet small', onclick: async () => {
      const tree = await loadTree().catch(() => null); if (!tree) return;
      const a = await ask({ title: 'File it under an objective', text: 'It takes the next code there. Its subtasks move with it.', fields: [
        { name: 'o', label: 'Objective', type: 'select', value: t.objective?.id || '', options: [{ value: '', label: 'Not under an objective' },
          ...tree.objectives.map(o => ({ value: o.id, label: `${o.parent_id ? '   ' : ''}${o.code}  ${o.title}` }))] }], ok: 'Save' });
      if (a) call('POST', `/tasks/${t.code}/objective`, { objective_id: a.o ? Number(a.o) : null, version: t.version }, 'Filed');
    } }, t.objective ? 'Change' : 'Choose') : null);

  put(box, 
    h('div', { class: 'panel-head' }, shown(t) ? h('span', { class: 'code' }, shown(t)) : null,
      (() => { const plan = can.edit && t.state !== 'completed';
        const g = h('span', { class: 'drag-chip', draggable: 'true', title: plan ? 'Drag onto the clock, a person, a lane or a message' : 'Drag into a message or comment' }, plan ? '⠿ Drag' : '⠿ Drag to mention');
        dragFrom(g, () => ({ codes: [t.code], tasks: [t], readOnly: !plan })); return g; })(),
      t.dept ? h('span', { class: 'muted', style: 'font-size:13px' }, t.dept.name) : null,
      t.private ? h('span', { title: 'Private: only the owner, whoever made it and Sir see it', html: ICON.lock }) : null,
      h('span', { class: 'grow', style: 'flex:1' }),
      can.make_private ? h('button', { class: 'btn quiet small', onclick: () => call('POST', `/tasks/${t.code}/private`, { private: !t.private, version: t.version }, t.private ? 'Visible to the team again' : 'Now private') }, t.private ? 'Make visible' : 'Make private') : null,
      h('button', { class: 'btn quiet small', 'aria-label': 'Close', html: ICON.close, onclick: closePanel })),
    h('div', { class: 'panel-body' },
      title,
      h('div', { class: 'row', style: 'margin:6px 0 4px' }, states,
        t.state !== 'completed' && can.edit ? h('button', { class: 'go' + (t.running_user_ids.includes(S.me.id) ? ' on' : ''),
          title: t.running_user_ids.includes(S.me.id) ? 'Pause my timer' : 'Start my timer', html: t.running_user_ids.includes(S.me.id) ? ICON.pause : ICON.play,
          onclick: () => call('POST', `/tasks/${t.code}/${t.running_user_ids.includes(S.me.id) ? 'pause' : 'start'}`) }) : null),
      stuck ? h('div', { style: 'margin-top:8px' }, stuck) : null,
      prio,
      h('div', { class: 'sect' }, h('dl', { class: 'facts' },
        field('Owner', owner),
        field('Part of', partOf),
        dateIn('plan_date', 'Planned for'), field('Time', slotRow), dateIn('start_date', 'Start'), dateIn('due_date', 'Expected by'),
        field('Estimate', est),
        field('Time taken', h('span', {}, mins(t.taken_minutes), t.estimate_minutes && t.taken_minutes > t.estimate_minutes ? h('span', { style: 'color:var(--p2)' }, ` (${mins(t.taken_minutes - t.estimate_minutes)} over)`) : '')),
        t.moved ? field('Moved', h('span', {}, `${t.moved.count}× from ${dayLabel(t.moved.from)}: ${t.moved.reason}`)) : [],
        field('Made by', h('span', {}, t.created_by ? t.created_by.name : 'Unknown', h('span', { class: 'muted' }, ` ${ago(t.created_at)}`))))),
      h('div', { class: 'sect' }, h('h3', {}, 'Notes'), desc),
      h('div', { class: 'sect' }, h('h3', {}, `Steps${checklist.length ? ` (${checklist.filter(c => c.done).length} of ${checklist.length})` : ''}`),
        checklist.map(c => h('label', { class: 'check' + (c.done ? ' done' : '') },
          h('input', { type: 'checkbox', checked: c.done, disabled: !can.edit, onchange: (e) => call('PATCH', `/tasks/${t.code}/checklist/${c.id}`, { done: e.target.checked }) }),
          h('span', {}, c.title))), can.edit ? newItem : null),
      subtasks.length || can.edit ? h('div', { class: 'sect' }, h('h3', {}, 'Subtasks'),
        subtasks.map(s => h('div', { class: 'check' }, h('span', { class: 'state', 'data-s': s.state }), h('a', { href: '#', onclick: (e) => { e.preventDefault(); openTask(s.code); } }, s.path_code || 'open'), h('span', {}, s.title))),
        can.edit ? h('button', { class: 'btn small quiet', onclick: () => focusBar({ kind: 'task', code: t.code, label: shown(t) || t.title }) }, 'Add a subtask') : null) : null,
      h('div', { class: 'sect' }, h('div', { class: 'row', style: 'justify-content:space-between' }, h('h3', {}, 'Time'),
        can.edit ? h('button', { class: 'btn small quiet', onclick: async () => {
          const a = await ask({ title: 'I worked on it', text: 'For time you forgot to start a timer for.', fields: [
            { name: 'day', label: 'Day', type: 'date', value: S.me.today }, { name: 'from', label: 'From', type: 'time', value: '10:00' }, { name: 'to', label: 'To', type: 'time', value: '11:00' }], ok: 'Add time' });
          if (a) call('POST', `/tasks/${t.code}/sessions`, { started_at: `${a.day}T${a.from}:00+05:30`, ended_at: `${a.day}T${a.to}:00+05:30` }, 'Time added');
        } }, 'I worked on it…') : null),
        mySessions.length ? h('ul', { class: 'log' }, mySessions.map(s => h('li', {},
          h('span', {}, firstName(s.user_name), h('span', { class: 'muted' }, ` ${dayLabel(istDay(ts(s.started_at)))}`)),
          h('span', {}, `${timeOf(ts(s.started_at))} to ${s.ended_at ? timeOf(ts(s.ended_at)) : 'now'}`,
            s.can_edit ? h('button', { class: 'btn quiet small', 'aria-label': 'Remove this time', html: ICON.close, onclick: () => call('DELETE', `/sessions/${s.id}`) }) : null)))) : h('p', { class: 'muted', style: 'margin:0' }, 'No time logged yet.')),
      h('div', { class: 'sect' }, h('h3', {}, 'Comments'), commentIn,
        h('div', { class: 'row', style: 'justify-content:flex-end;margin:6px 0' }, h('button', { class: 'btn small', onclick: () => { if (commentIn.value.trim()) call('POST', `/tasks/${t.code}/comments`, { text: commentIn.value.trim() }); } }, 'Comment')),
        comments.map(c => h('div', { class: 'comment' }, h('b', {}, c.user_name), h('span', { class: 'muted' }, ` ${ago(c.created_at)}`), h('p', {}, richText(c.text))))),
      h('div', { class: 'sect' }, h('h3', {}, 'History'), h('ul', { class: 'log' }, history.slice(0, 25).map(e => h('li', {},
        h('span', {}, h('b', {}, e.actor_name ? firstName(e.actor_name) : 'Old app'), ' ', (ACT[e.type] || e.type), e.data && e.data.reason ? h('span', { class: 'muted' }, `: ${e.data.reason}`) : ''),
        h('span', { class: 'muted' }, ago(e.at)))))),
      can.delete ? h('div', { class: 'sect' }, h('button', { class: 'btn small quiet', style: 'color:var(--p1)', onclick: async () => {
        const a = await ask({ title: 'Remove this task?', text: 'It disappears from every list. Its history is kept.', ok: 'Remove', danger: true });
        if (a) { const r = await act(() => api('DELETE', `/tasks/${t.code}`), 'Removed'); if (r) closePanel(); }
      } }, 'Remove task')) : null));
}
const ACT = { 'task.created': 'added it', 'task.updated': 'edited it', 'task.started': 'started', 'task.paused': 'paused', 'task.completed': 'completed it',
  'task.reopened': 'reopened it', 'task.state': 'changed the status', 'task.moved': 'moved it', 'task.handed_over': 'handed it over', 'task.blocked': 'got stuck',
  'task.unblocked': 'got it moving', 'task.priority': 'changed the priority', 'task.priority_ack': 'acknowledged the priority', 'task.private': 'made it private',
  'task.shared': 'shared it', 'task.commented': 'commented', 'session.added': 'logged time', 'session.edited': 'corrected time', 'session.deleted': 'removed time', 'session.removed': 'removed time',
  'task.planned': 'gave it a time', 'task.linked': 'filed it under an objective' };

/* ================================================================== new task, came up */

async function newTask(preset = {}) {
  const people = S.team.people.filter(p => p.can_assign);
  const fields = [
    { name: 'title', label: 'Task', required: true, placeholder: 'What needs doing' },
    { name: 'owner', label: 'Who', type: 'select', value: preset.owner_id || S.me.id, options: people.map(p => ({ value: p.id, label: p.id === S.me.id ? `${p.name} (you)` : p.name })) },
    { name: 'plan', label: 'Planned for', type: 'date', value: S.me.today },
    { name: 'due', label: 'Expected by (optional)', type: 'date' },
    { name: 'est', label: 'Estimate (optional)', placeholder: '45m, 2h, 1h30' },
  ];
  if (S.me.can.set_priority) fields.push({ name: 'prio', label: 'Priority', type: 'select', value: '', options: [{ value: '', label: 'None' }, { value: 'P1', label: 'P1' }, { value: 'P2', label: 'P2' }, { value: 'P3', label: 'P3' }] });
  const a = await ask({ title: preset.parent_code ? `Subtask of ${preset.parent_code}` : 'New task', fields, ok: 'Add task' });
  if (!a) return;
  const est = parseMins(a.est);
  if (Number.isNaN(est)) { toast('Type the estimate like 45m, 2h or 1h30.', true); return; }
  const r = await act(() => api('POST', '/tasks', { title: a.title, owner_id: Number(a.owner), plan_date: a.plan || null, due_date: a.due || null,
    estimate_minutes: est, priority: a.prio || null, parent_code: preset.parent_code || null, client_key: crypto.randomUUID() }));
  if (r) { toast(`Added${r.path_code ? ` as ${r.path_code}` : ''}`); if (preset.parent_code) { await loadPanel(); renderPanel(); } }
}

async function cameUp() {
  const mine = S.day && S.day.mine ? S.day.columns.today.filter(t => t.state !== 'completed') : [];
  const now = timeOf(new Date());
  const a = await ask({ title: 'Something came up', text: 'Logs it with its time in one go. Tick what it pushed to tomorrow; Sir sees why.', fields: [
    { name: 'title', label: 'What came up', required: true, placeholder: 'Client call about settlement' },
    { name: 'since', label: 'Since', type: 'time', value: now },
    { name: 'still', label: 'Still going?', type: 'select', value: 'yes', options: [{ value: 'yes', label: 'Yes, still on it' }, { value: 'no', label: 'No, finished now' }] },
    ...(mine.length ? [{ name: 'move', label: 'Push to tomorrow', type: 'checks', options: mine.map(t => ({ value: t.code, label: `${t.code} ${t.title}` })) }] : []),
  ], ok: 'Log it' });
  if (!a) return;
  const since = `${S.me.today}T${a.since}:00+05:30`;
  const r = await act(() => api('POST', '/came-up', { title: a.title, since, until: a.still === 'no' ? new Date().toISOString() : null,
    move_codes: a.move || [], client_key: crypto.randomUUID() }));
  if (r) toast(`${r.task.code} logged${r.moved.length ? `, ${r.moved.length} moved to tomorrow` : ''}`);
}

/* ================================================================== the add bar (always at the bottom) */

/* One place to add a task, like main's quick-add bar:
     ##  where it goes: a department, or an objective (PROD-1.2)
     ~   under another task (a subtask)
     @   who does it
   and plain words: today, tomorrow, someday, 11am, 11:30, 11-12, 2pm-3:30, 30m, 2h, p1 (Sir and heads).
   What will happen is spelled out under the box before you press Enter. */

const QB = { chips: { where: null, under: null, who: null }, pick: null, items: [], at: 0 };

async function loadTree(force) {
  if (S.tree && !force && Date.now() - S.treeAt < 60000) return S.tree;
  S.tree = await api('GET', '/tree'); S.treeAt = Date.now();
  return S.tree;
}

function parseTime(tok) {
  const m = /^(\d{1,2})(?::(\d{2}))?(am|pm)?(?:-(\d{1,2})(?::(\d{2}))?(am|pm)?)?$/.exec(tok);
  if (!m || !(m[2] || m[3] || m[4])) return null;          // "3" alone is not a time
  const hour = (hh, mm, ap, guess) => {
    let x = Number(hh); if (x > 23 || Number(mm || 0) > 59) return NaN;
    if (ap === 'pm' && x < 12) x += 12; else if (ap === 'am' && x === 12) x = 0;
    else if (!ap && guess && x < 8) x += 12;                // "2-3" means the afternoon
    return x * 60 + Number(mm || 0);
  };
  const start = hour(m[1], m[2], m[3] || m[6], true);
  const end = m[4] ? hour(m[4], m[5], m[6] || m[3], true) : null;
  if (Number.isNaN(start) || Number.isNaN(end) || (end != null && end <= start)) return null;
  return { start, end };
}

/** Words -> the task that would be created (and a plain-English line saying so). */
function readBar(text) {
  const out = { body: { client_key: QB.key, plan_date: S.view === 'day' && S.person === S.me.id ? S.dayDate : S.me.today }, words: [], says: [] };
  const viewingOther = S.view === 'day' && S.person && S.person !== S.me.id;
  if (viewingOther) out.body.owner_id = S.person;
  for (const w of text.trim().split(/\s+/).filter(Boolean)) {
    const lw = w.toLowerCase();
    const time = parseTime(lw);
    if (/^p[123]$/.test(lw) && S.me.can.set_priority) out.body.priority = lw.toUpperCase();
    else if (lw === 'today') out.body.plan_date = S.me.today;
    else if (lw === 'tomorrow') out.body.plan_date = addDays(S.me.today, 1);
    else if (lw === 'someday') out.body.plan_date = null;
    else if (/^\d+(\.\d+)?h(\d+m?)?$|^\d+m$/.test(lw)) out.body.estimate_minutes = parseMins(lw);
    else if (time) { out.body.plan_start = hhmm(time.start); if (time.end != null) out.body.plan_end = hhmm(time.end); }
    else if (/^(##?|~|@)/.test(w)) { /* a picker word still being typed */ }
    else out.words.push(w);
  }
  const c = QB.chips;
  if (c.where?.kind === 'objective') out.body.objective_id = c.where.id;
  if (c.where?.kind === 'dept') out.body.dept_id = c.where.id;
  if (c.under) out.body.parent_code = c.under.code;
  if (c.who) out.body.owner_id = c.who.id;
  out.body.title = out.words.join(' ');
  if (out.body.plan_start && !out.body.plan_date) out.body.plan_date = S.me.today;

  const b = out.body;
  const whoName = c.who ? firstName(c.who.name) : viewingOther ? firstName(person(S.person)?.name) : c.where?.kind === 'dept' && !S.me.dept_ids?.includes(c.where.id) ? `${firstName(c.where.hod || '')} (head of ${c.where.name})`.trim() : 'you';
  if (c.under) out.says.push(`under ${c.under.label}`);
  else if (c.where) out.says.push(c.where.kind === 'objective' ? `in ${c.where.code} ${c.where.title}` : `in ${c.where.name}`);
  out.says.push(`for ${whoName}`);
  out.says.push(b.plan_date ? dayLabel(b.plan_date).toLowerCase() : 'someday');
  if (b.plan_start) out.says.push(`${b.plan_start}${b.plan_end ? ` to ${b.plan_end}` : b.estimate_minutes ? ` for ${mins(b.estimate_minutes)}` : ' for an hour'}`);
  else if (b.estimate_minutes) out.says.push(`about ${mins(b.estimate_minutes)}`);
  if (b.priority) out.says.push(b.priority);
  return out;
}

function renderQuickBar() {
  const box = $('#qbar'); if (!box) return;
  QB.key = QB.key || crypto.randomUUID();
  const input = h('input', { id: 'qb-in', class: 'qb-in', autocomplete: 'off', 'aria-label': 'Add a task',
    placeholder: 'Add a task' });
  const chips = h('div', { class: 'qb-chips' });
  const say = h('div', { class: 'qb-say', 'aria-live': 'polite' });
  const pop = h('div', { class: 'qb-pop', role: 'listbox', hidden: true });
  const add = h('button', { class: 'btn primary', type: 'button', disabled: true, onclick: () => submit() }, 'Add');

  const drawChips = () => put(chips, Object.entries(QB.chips).filter(([, v]) => v).map(([k, v]) =>
    h('span', { class: 'chip on' }, k === 'where' ? (v.kind === 'objective' ? `${v.code} ${v.title}` : v.name) : k === 'under' ? `under ${v.label}` : `@${firstName(v.name)}`,
      h('button', { type: 'button', 'aria-label': 'Remove', html: ICON.close, onclick: () => { QB.chips[k] = null; drawChips(); update(); input.focus(); } }))));
  const update = () => {
    const r = readBar(input.value);
    add.disabled = !r.body.title;
    put(say, r.body.title ? [h('b', {}, r.body.title), ' ', r.says.join(', ')] : null);
  };

  // the picker under the word being typed
  const currentWord = () => { const v = input.value.slice(0, input.selectionStart); const m = /(?:^|\s)(##?|~|@)([^\s]*)$/.exec(v); return m ? { trig: m[1], q: m[2].toLowerCase(), at: v.length - m[0].trimStart().length } : null; };
  const openPick = async () => {
    const w = currentWord();
    if (!w) { pop.hidden = true; QB.pick = null; return; }
    QB.pick = w; QB.at = 0;
    if (w.trig.startsWith('#')) {
      const tree = await loadTree().catch(() => null); if (!tree) return;
      const depts = new Map(tree.departments.map(d => [d.id, d]));
      QB.items = [
        ...tree.departments.map(d => ({ kind: 'dept', id: d.id, name: d.name, code: d.code, hod: d.hod?.name, text: `${d.code} ${d.name}`, sub: d.hod ? `head: ${firstName(d.hod.name)}` : '' })),
        ...tree.objectives.map(o => ({ kind: 'objective', id: o.id, code: o.code, title: o.title, priority: o.priority, text: `${o.code} ${o.title}`, depth: o.parent_id ? 2 : 1,
          sub: `${depts.get(o.dept_id)?.name || ''}${o.open ? `, ${o.open} open` : ''}` })),
      ].filter(x => !w.q || x.text.toLowerCase().includes(w.q) || x.code.toLowerCase().startsWith(w.q));
    } else if (w.trig === '@') {
      QB.items = (S.team?.people || []).filter(p => p.can_assign !== false && (!w.q || p.name.toLowerCase().includes(w.q)))
        .map(p => ({ kind: 'person', id: p.id, name: p.name, text: p.name, sub: p.id === S.me.id ? 'you' : '' }));
    } else {
      const local = [...(S.day ? Object.values(S.day.columns).flat() : []), ...(S.prio ? [...S.prio.P1, ...S.prio.P2, ...S.prio.P3] : [])];
      let list = local;
      if (w.q.length >= 2) list = [...((await api('GET', `/search?q=${encodeURIComponent(w.q)}`).catch(() => ({ tasks: [] }))).tasks), ...local];
      const seen = new Set();
      QB.items = list.filter(t => t.state !== 'completed' && !seen.has(t.code) && seen.add(t.code))
        .filter(t => !w.q || t.title.toLowerCase().includes(w.q) || (t.path_code || '').toLowerCase().startsWith(w.q))
        .slice(0, 30).map(t => ({ kind: 'task', code: t.code, label: t.path_code || t.title, text: t.title, sub: [t.path_code, t.owner ? firstName(t.owner.name) : ''].filter(Boolean).join(', ') }));
    }
    drawPick();
  };
  const drawPick = () => {
    if (!QB.items.length) { put(pop, h('div', { class: 'muted qb-none' }, QB.pick.trig === '@' ? 'Nobody by that name.' : 'Nothing matches.')); pop.hidden = false; return; }
    put(pop, QB.items.slice(0, 40).map((x, i) => h('button', { type: 'button', role: 'option', class: 'qb-item' + (i === QB.at ? ' on' : '') + (x.depth === 2 ? ' sub' : ''), 'aria-selected': i === QB.at ? 'true' : 'false',
      onmousedown: (e) => { e.preventDefault(); choose(x); } },
      x.kind === 'objective' || x.kind === 'dept' ? h('b', { class: 'code' }, x.code) : x.kind === 'person' ? h('span', { class: 'mini' }, initials(x.name)) : null,
      h('span', { class: 'qb-text' }, x.kind === 'objective' ? x.title : x.kind === 'dept' ? x.name : x.text),
      x.priority ? h('span', { class: `tag ${x.priority}` }, x.priority) : null,
      h('span', { class: 'muted qb-sub' }, x.sub || ''))));
    pop.hidden = false;
    pop.querySelector('.on')?.scrollIntoView({ block: 'nearest' });
  };
  const choose = (x) => {
    const w = QB.pick; if (!w) return;
    const v = input.value, end = input.selectionStart;
    input.value = (v.slice(0, w.at) + v.slice(end)).replace(/\s{2,}/g, ' ');
    input.setSelectionRange(w.at, w.at);
    if (x.kind === 'dept' || x.kind === 'objective') { QB.chips.where = x; QB.chips.under = null; }
    else if (x.kind === 'task') { QB.chips.under = x; QB.chips.where = null; }
    else QB.chips.who = x;
    pop.hidden = true; QB.pick = null; drawChips(); update(); input.focus();
  };
  const submit = async () => {
    const r = readBar(input.value);
    if (!r.body.title) { toast('Give the task a name.', true); return; }
    input.disabled = true;
    const t = await act(() => api('POST', '/tasks', r.body), null);
    input.disabled = false;
    if (t) {
      toast(`Added${t.path_code ? ` as ${t.path_code}` : ''}`);
      input.value = ''; QB.key = crypto.randomUUID(); QB.chips.under = null; drawChips(); update(); input.focus();
      if (S.panelCode && r.body.parent_code === S.panelCode) { await loadPanel(); renderPanel(); }
    }
  };

  input.addEventListener('input', () => { update(); openPick(); });
  input.addEventListener('click', openPick);
  input.addEventListener('keydown', (e) => {
    if (!pop.hidden && QB.items.length && (e.key === 'ArrowDown' || e.key === 'ArrowUp')) {
      e.preventDefault(); QB.at = (QB.at + (e.key === 'ArrowDown' ? 1 : -1) + Math.min(QB.items.length, 40)) % Math.min(QB.items.length, 40); drawPick(); return;
    }
    if (e.key === 'Enter') { e.preventDefault(); if (!pop.hidden && QB.items.length) choose(QB.items[QB.at]); else submit(); return; }
    if (e.key === 'Escape') { if (!pop.hidden) { pop.hidden = true; QB.pick = null; } else input.blur(); return; }
    if (e.key === 'Backspace' && !input.value && input.selectionStart === 0) {
      const last = ['who', 'under', 'where'].find(k => QB.chips[k]); if (last) { QB.chips[last] = null; drawChips(); update(); }
    }
  });
  input.addEventListener('blur', () => setTimeout(() => { pop.hidden = true; }, 120));
  const key = (k, what) => h('span', {}, h('kbd', {}, k), what);
  const legend = h('div', { class: 'qb-keys', 'aria-label': 'Shortcuts' },
    key('##', 'department or objective'), key('~', 'under a task'), key('@', 'who does it'), key('11-12', 'time'), key('30m', 'how long'), key('tomorrow', 'day'),
    h('span', { class: 'muted' }, 'or drop a task here to add under it'));
  const wrap = h('div', { class: 'qb' }, pop,
    h('div', { class: 'qb-row' }, h('span', { class: 'qb-plus', html: ICON.plus }), chips, input, add),
    h('div', { class: 'qb-foot' }, say, legend));
  dropTarget(wrap, (d) => d.tasks?.length === 1 || !!d.objective, (d) => {
    if (d.objective) { const o = d.objective; QB.chips.where = { kind: 'objective', id: o.id, code: o.code, title: o.title }; QB.chips.under = null; }
    else { const t = d.tasks[0]; QB.chips.under = { kind: 'task', code: t.code, label: shown(t) || t.title }; QB.chips.where = null; }
    drawChips(); update(); input.focus();
  });
  put(box, wrap);
  drawChips(); update();
}

/** Focus the bar, optionally ready to add a subtask of a task. */
function focusBar(under) {
  if (under) { QB.chips.under = under; QB.chips.where = null; }
  renderQuickBar();
  $('#qb-in')?.focus();
}

/* ================================================================== Sir: priorities on objectives */

async function openObjectives() {
  $('.drawer')?.remove();
  const tree = await loadTree(true).catch(e => { toast(e.message, true); return null; }); if (!tree) return;
  const drawer = h('aside', { class: 'drawer wide', 'aria-label': 'Objectives' });
  const draw = () => put(drawer,
    h('div', { class: 'panel-head' }, h('b', {}, 'Objectives this quarter'), h('span', { style: 'flex:1' }),
      h('button', { class: 'btn quiet small', 'aria-label': 'Close', html: ICON.close, onclick: () => drawer.remove() })),
    h('div', { class: 'panel-body' },
      h('p', { class: 'muted', style: 'margin-top:0' }, tree.can_set_priority
        ? 'A priority on an objective reaches every task under it, and their owners see it at the top of their day. A priority set on one task stays as it is.'
        : 'Sir sets these. Every task under a marked objective carries its priority.'),
      tree.departments.map(d => {
        const objs = tree.objectives.filter(o => o.dept_id === d.id);
        return h('section', { class: 'sect' }, h('h3', {}, `${d.name}`, h('span', { class: 'muted', style: 'font-weight:400' }, `  ${d.code}`)),
          objs.length ? objs.map(o => h('div', { class: 'obj' + (o.parent_id ? ' sub' : '') },
            h('button', { class: 'obj-title', title: 'Show its tasks', onclick: () => showObjective(o.code) },
              h('b', { class: 'code' }, o.code), h('span', {}, o.title), h('span', { class: 'muted' }, ` ${o.open} open${o.done ? `, ${o.done} done` : ''}`)),
            tree.can_set_priority ? h('div', { class: 'seg prio-seg', role: 'group', 'aria-label': `Priority of ${o.code}` }, ['P1', 'P2', 'P3', null].map(v =>
              h('button', { 'data-v': v || '', 'aria-pressed': (o.priority || null) === v ? 'true' : 'false', onclick: async () => {
                if ((o.priority || null) === v) return;
                const r = await act(() => api('POST', `/objectives/${o.id}/priority`, { priority: v }));
                if (r) { o.priority = v; toast(v ? `${o.code} is ${v}. ${r.tasks} task${r.tasks === 1 ? '' : 's'} carry it.` : `${o.code} has no priority now`); draw(); }
              } }, v || 'None'))) : o.priority ? h('span', { class: `tag ${o.priority}` }, o.priority) : null))
          : h('p', { class: 'muted', style: 'margin:0' }, 'No objectives this quarter.'));
      })));
  draw();
  document.body.append(drawer);
}

/* ================================================================== messages */

// people named with @First (or @First Last) in a piece of text
function mentioned(text) {
  const out = [];
  for (const m of (text || '').matchAll(/@([A-Za-z][A-Za-z.'-]*)(?:\s+([A-Z][A-Za-z.'-]*))?/g)) {
    const first = m[1].toLowerCase(), full = m[2] ? `${first} ${m[2].toLowerCase()}` : null;
    const hit = (full && (S.team?.people || []).find(p => p.name.toLowerCase() === full))
      || (S.team?.people || []).filter(p => firstName(p.name).toLowerCase() === first).sort((a, b) => a.id - b.id)[0];
    if (hit && !out.includes(hit)) out.push(hit);
  }
  return out;
}

// task codes become links to the task; @names stand out
const CODE_RE = /\b([A-Z]{2,8}-\d+(?:\.\d+)*|T\d+)\b|@([A-Za-z][A-Za-z.'-]*)/g;
function richText(text) {
  const out = []; let last = 0;
  const names = new Set((S.team?.people || []).map(p => firstName(p.name).toLowerCase()));
  for (const m of (text || '').matchAll(CODE_RE)) {
    if (m[2] && !names.has(m[2].toLowerCase())) continue;
    out.push(text.slice(last, m.index));
    out.push(m[1] ? h('a', { href: '#', class: 'code-link', title: 'Open this task', onclick: (e) => { e.preventDefault(); openRef(m[1]); } }, m[1])
      : h('b', { class: 'mention' }, m[0]));
    last = m.index + m[0].length;
  }
  out.push(text.slice(last));
  return out;
}

function openMessages(prefill) {
  const old = $('.drawer');
  if (old && old.getAttribute('aria-label') === 'Messages') {
    if (typeof prefill === 'string') putText(old.querySelector('textarea'), prefill); else old.remove();
    return;
  }
  old?.remove();
  const dirs = directorIds();
  const drawer = h('aside', { class: 'drawer', 'aria-label': 'Messages' });
  const to = { all: false, depts: new Set(), users: new Set() };
  const body = h('textarea', { class: 'field', placeholder: `${S.me.is_director ? 'Write to the team' : 'Write a message'}. @name adds someone; drop a task to mention it.`, 'aria-label': 'Message' });
  const chips = h('div', { class: 'chips' });
  const drawChips = () => put(chips, 
    S.me.can.message_everyone ? h('button', { class: 'chip', 'aria-pressed': to.all ? 'true' : 'false', onclick: () => { to.all = !to.all; drawChips(); } }, 'Everyone') : null,
    S.team.org.departments.map(d => h('button', { class: 'chip', 'aria-pressed': to.depts.has(d.id) ? 'true' : 'false', disabled: to.all,
      onclick: () => { to.depts.has(d.id) ? to.depts.delete(d.id) : to.depts.add(d.id); drawChips(); } }, d.name)),
    S.team.people.filter(p => p.id !== S.me.id).map(p => h('button', { class: 'chip', 'aria-pressed': to.users.has(p.id) ? 'true' : 'false', disabled: to.all,
      onclick: () => { to.users.has(p.id) ? to.users.delete(p.id) : to.users.add(p.id); drawChips(); } }, firstName(p.name))));
  drawChips();
  body.addEventListener('input', () => {
    let changed = false;
    for (const p of mentioned(body.value)) if (p.id !== S.me.id && !to.users.has(p.id) && !to.all) { to.users.add(p.id); changed = true; }
    if (changed) drawChips();
  });
  if (typeof prefill === 'string') setTimeout(() => putText(body, prefill));
  const list = h('div', {});
  const drawList = () => put(list, ...(S.messages.length ? S.messages.filter(m => !m.is_deleted).map(m => h('div', { class: 'msg' + (!m.seen && m.author_id !== S.me.id ? ' unread' : '') },
    h('div', { class: 'msg-top' }, h('span', {}, h('b', {}, m.author_name), dirs.has(m.author_id) ? '' : '',
      h('span', {}, m.to_all ? ' to everyone' : '')), h('span', {}, ago(m.created_at))),
    h('p', {}, richText(m.body)),
    m.author_id === S.me.id || S.me.is_director ? h('div', { class: 'muted', style: 'font-size:12px;margin-top:4px' },
      m.seen_by && m.seen_by.length ? `Seen by ${m.seen_by.map(s => firstName(s.name)).join(', ')}` : 'Not seen yet') : null)) : [h('p', { class: 'muted' }, 'No messages yet.')]));
  drawList();
  drawer.append(
    h('div', { class: 'panel-head' }, h('b', {}, 'Messages'), h('span', { style: 'flex:1' }), h('button', { class: 'btn quiet small', 'aria-label': 'Close', html: ICON.close, onclick: () => drawer.remove() })),
    h('div', { class: 'panel-body' },
      h('label', { class: 'lbl' }, 'To'), chips,
      h('div', { style: 'margin:10px 0' }, body),
      h('div', { class: 'row', style: 'justify-content:flex-end' }, h('button', { class: 'btn primary', onclick: async () => {
        if (!body.value.trim()) return;
        if (!to.all && !to.depts.size && !to.users.size) { toast('Pick who it is for.', true); return; }
        const r = await act(() => api('POST', '/messages', { body: body.value.trim(), to_all: to.all, dept_ids: [...to.depts], user_ids: [...to.users], important: S.me.is_director }), 'Sent');
        if (r) { body.value = ''; await loadMessages(); drawList(); }
      } }, 'Send')),
      h('div', { class: 'sect' }, list)));
  document.body.append(drawer);
  // opening the drawer counts as reading what is in it
  const unread = S.messages.filter(m => !m.seen && m.author_id !== S.me.id);
  Promise.all(unread.map(m => api('POST', `/messages/${m.id}/read`).catch(() => null))).then(() => { unread.forEach(m => { m.seen = true; }); renderBar(); renderNotice(); });
}

/* ================================================================== account */

async function meMenu() {
  const opts = [{ value: 'password', label: 'Change my password' }, { value: 'out', label: 'Sign out' }, { value: 'everywhere', label: 'Sign out on every device' }];
  if (S.me.can.reset_passwords) opts.push({ value: 'reset', label: "Reset a teammate's password" });
  const a = await ask({ title: S.me.name, text: S.me.email, fields: [{ name: 'do', label: 'What would you like to do?', type: 'select', value: 'password', options: opts }], ok: 'Continue' });
  if (!a) return;
  if (a.do === 'out' || a.do === 'everywhere') { await api('POST', '/auth/logout', { everywhere: a.do === 'everywhere' }).catch(() => null); signOutLocal(); }
  else if (a.do === 'password') {
    const p = await ask({ title: 'Change your password', fields: [{ name: 'cur', label: 'Current password', type: 'password', required: true },
      { name: 'next', label: 'New password (8 or more characters)', type: 'password', required: true }], ok: 'Change password' });
    if (p) await act(() => api('POST', '/auth/password', { current_password: p.cur, new_password: p.next }), 'Password changed. Other devices are signed out.');
  } else if (a.do === 'reset') {
    const p = await ask({ title: "Reset a teammate's password", text: 'They get a temporary password and choose their own when they sign in. Their other sign-ins end.',
      fields: [{ name: 'who', label: 'Who', type: 'select', value: '', options: S.team.people.filter(x => x.id !== S.me.id).map(x => ({ value: x.id, label: x.name })) }], ok: 'Reset password', danger: true });
    if (!p) return;
    const r = await act(() => api('POST', `/people/${p.who}/reset-password`));
    if (r) await ask({ title: 'Temporary password', text: `Give this to ${person(Number(p.who))?.name} in person or on a call. It is shown only once.`,
      fields: [{ name: 'temp', label: 'Temporary password', value: r.temporary_password }], ok: 'Done' });
  }
}

/* ================================================================== go */

setInterval(() => { if (S.me && !document.hidden) { renderRail(); if (S.view === 'team') renderStage(); } }, 60000);   // ribbons and "now" lines creep forward
document.addEventListener('visibilitychange', () => { if (!document.hidden && S.me && S.live !== 'on') connect(); });
boot();
