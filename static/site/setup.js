import { datasourceEditor, toast } from './datasources.js';
import { collectorPanel } from './collector.js';
import { accessPanel } from './access.js';
// the engine's API next to this script: works behind a path prefix too (e.g. <app origin>/my-engine/)
const API = new URL('../api/', import.meta.url).href;
// The User Engine's setup page: its checks, pairing with a one-time code from the app, and its settings (the data
// sources) after signing in with the cloud account: the cloud's app asks the user, then sends back a token bound to
// this engine (#token=…), kept in this tab only.
const $ = (s) => document.querySelector(s);
const set = (check, ok, text) => {
  const li = document.querySelector(`[data-check=${check}]`);
  li.classList.toggle('ok', ok === true); li.classList.toggle('bad', ok === false);
  li.querySelector('.muted').textContent = text;
};

async function load() {
  let s;
  try { s = await (await fetch(API + 'setup/status')).json(); } catch (e) { set('cloud', false, `The engine did not answer: ${e.message}`); return; }
  set('cloud', !s.cloud_error || !/not reachable/.test(s.cloud_error), !s.cloud_url ? 'CLOUD_URL is not set' : s.cloud_error && /not reachable/.test(s.cloud_error) ? `Not reachable (${s.cloud_url})` : `Reachable (${s.cloud_url})`);
  set('paired', s.paired, s.paired ? (s.env_key ? 'Paired (ENGINE_KEY in the environment)' : 'Paired') : s.cloud_error ? `Not paired: ${s.cloud_error}` : 'Not paired yet');
  const l = s.licence || {};
  set('licence', !!l.ok, l.ok ? `${l.plan}, valid until ${new Date(l.exp * 1000).toLocaleString()} (renewed hourly)` : (l.error || 'No licence'));
  const c = s.clickhouse || {};
  set('clickhouse', !!c.ok, c.ok ? `Connected, ${c.tables} market tables` : `Not reachable: ${c.error || ''}. Start the bundled ClickHouse (docker compose up -d clickhouse) or set CH_URL.`);
  $('#pair').hidden = s.paired || s.env_key;
  $('#token-note').hidden = !s.setup_token || !!new URLSearchParams(location.search).get('token');
  set('sources', s.sources > 0, s.sources > 0 ? `${s.sources} enabled` : 'None yet: add one under Settings (signed in)');
  // engine/secretbox.py: SECRET_KEY / SECRET_KEY_FILE (outside the data volume), or an older engine's key in the volume
  const k = s.secrets || {};
  set('secrets', k.key === 'env' || k.key === 'file', k.key === 'env' ? 'SECRET_KEY (outside the data volume)' : k.key === 'file' ? 'SECRET_KEY_FILE (outside the data volume)' : (k.warning || ''));
  $('[data-testid=setup-version]').textContent = `API ${s.api} · build ${s.build || '?'}`;
  updateNote(s.update, s.build);
  // the app is the cloud's (this engine answers no /app)
  if (s.cloud_public_url) $('[data-testid=setup-open-app]').href = `${s.cloud_public_url}/app`;
  status = s;
  settings();
}

// ---- a newer release (the cloud names it with each licence renewal): what changed and how to update, step by step
function updateNote(u, build) {
  const box = $('#update');
  box.hidden = !u;
  if (!u) return;
  const h = (tag, props = {}, ...kids) => { const e = Object.assign(document.createElement(tag), props); e.append(...kids); return e; };
  const steps = h('ol', { className: 'update-steps' }, ...u.steps.map((st) => h('li', {}, h('div', {}, st.text),
    ...(st.cmd ? [h('div', { className: 'update-cmd' }, h('pre', {}, h('code', {}, st.cmd)),
      h('button', { className: 'btn small', type: 'button', textContent: 'Copy', onclick: async (e) => {
        try { await navigator.clipboard.writeText(st.cmd); e.target.textContent = 'Copied'; } catch { e.target.textContent = 'Select and copy'; }
      } }))] : []))));
  box.replaceChildren(
    h('h2', { textContent: `User Engine ${u.latest} is available` }),
    h('p', { className: 'muted', textContent: `This engine runs ${build || u.current || 'an older build'}.${u.note ? ' What changed: ' + u.note : ''}` }),
    h('p', {}, h('a', { href: u.notes_url, target: '_blank', rel: 'noopener', textContent: `Release notes of ${u.latest}` })),
    h('h3', { textContent: 'How to update' }), steps,
    h('p', { className: 'small muted', textContent: u.warning || '' }));
}

// ---- settings: signed in with the cloud account (the engine's owner)
let status = null;
const TOKEN_KEY = 'engine.settings.token';
const claims = (t) => { try { return JSON.parse(atob(t.split('.')[1].replace(/-/g, '+').replace(/_/g, '/'))); } catch { return null; } };
function token() {
  const t = sessionStorage.getItem(TOKEN_KEY);
  const c = t && claims(t);
  if (!c || c.exp * 1000 < Date.now() + 10_000 || (status?.engine_id && c.eng !== status.engine_id)) { sessionStorage.removeItem(TOKEN_KEY); return null; }
  return t;
}
{   // back from the cloud's sign-in: the token in the fragment (never sent to a server), then out of the address bar
  const m = /[#&]token=([^&]+)/.exec(location.hash);
  if (m) { sessionStorage.setItem(TOKEN_KEY, decodeURIComponent(m[1])); history.replaceState(null, '', location.pathname + location.search); }
}
// signed out (the button, an expired sign-in, a refused token): the panels close and their refresh loops end, so an
// open tab never keeps asking with a token the engine refuses (that locks this address out: 429)
function signOut(why = '') {
  sessionStorage.removeItem(TOKEN_KEY);
  for (const id of ['#ds', '#collector', '#access']) { $(id)._panel = null; $(id).replaceChildren(); }
  shown = false;
  $('[data-testid=setup-signed-out-why]').textContent = why;
  settings();
}
async function call(method, path, body) {
  const t = token();
  if (!t) { signOut('Your sign-in on this page ended (it lasts 15 minutes): sign in again.'); throw new Error('Signed out'); }
  const r = await fetch(API + path, { method, headers: { Authorization: 'Bearer ' + t, ...(body ? { 'Content-Type': 'application/json' } : {}) },
    body: body ? JSON.stringify(body) : undefined });
  const j = await r.json().catch(() => ({}));
  if (r.status === 401) { signOut(`The engine refused the sign-in (${j.error || 401}): sign in again.`); throw new Error('Signed out'); }
  if (!r.ok) throw new Error(j.error || `Error ${r.status}`);
  return j;
}
const dsApi = {
  list: () => call('GET', 'admin/datasources'),
  test: (cfg) => call('POST', 'admin/datasources/test', cfg),
  discover: (cfg) => call('POST', 'admin/datasources/discover', cfg),
  save: async (cfg) => { const r = await call('POST', 'admin/datasources', cfg); load(); return r; },
  remove: async (id) => { const r = await call('DELETE', 'admin/datasources/' + encodeURIComponent(id)); load(); return r; },
};
const colApi = {
  status: () => call('GET', 'admin/collector'),
  save: (st) => call('PUT', 'admin/collector', st),
  acceptTerms: () => call('POST', 'admin/collector/terms', { accept: true }),
  start: () => call('POST', 'admin/collector/start', {}),
  pause: () => call('POST', 'admin/collector/pause', {}),
  coverage: (symbol, days = 90, source = '') => call('GET', `admin/collector/coverage?symbol=${encodeURIComponent(symbol)}&days=${days}&source=${encodeURIComponent(source)}`),
  repair: (source, symbol = '') => call('POST', 'admin/collector/repair', { source, symbol }),
  refetch: (symbol, from, to) => call('POST', 'admin/collector/refetch', { symbol, from, to }),
  dropData: () => call('DELETE', 'admin/collector/data'),
  rangeDelete: (b) => call('POST', 'admin/collector/range/delete', b),
  rangeFill: (b) => call('POST', 'admin/collector/range/fill', b),
  rangeCancel: () => call('POST', 'admin/collector/range/cancel', {}),
};
const accApi = { status: () => call('GET', 'admin/access'), save: (s) => call('PUT', 'admin/access', s) };
let shown = false;
function settings() {
  const ready = !!(status && status.paired && status.licence?.ok && status.engine_id);
  $('#settings').hidden = !ready;
  if (!ready) return;
  const t = token();
  $('#signed-out').hidden = !!t;
  $('#signed-in').hidden = !t;
  if (!t) { shown = false; return; }
  $('[data-testid=setup-signed-out-why]').textContent = '';
  const c = claims(t);
  $('[data-testid=setup-signed-in]').textContent = `Signed in as ${c.dn || c.name}, until ${new Date(c.exp * 1000).toLocaleTimeString()}`;
  if (!shown) {
    shown = true;
    datasourceEditor($('#ds'), dsApi); collectorPanel($('#collector'), colApi); accessPanel($('#access'), accApi);
    // the data sources are optional: folded unless this browser left them open
    const fold = $('#ds-panel');
    fold.open = localStorage.getItem('engine.ds-open') === '1';
    fold.addEventListener('toggle', () => localStorage.setItem('engine.ds-open', fold.open ? '1' : '0'));
  }
}
$('#signin').addEventListener('click', () => {
  if (!status?.cloud_public_url) { toast('CLOUD_PUBLIC_URL is not set on this engine', 'error'); return; }
  const back = location.href.split('#')[0];
  location.href = `${status.cloud_public_url}/app?engine_signin=${encodeURIComponent(status.engine_id)}&return=${encodeURIComponent(back)}`;
});
$('#signout').addEventListener('click', (e) => { e.preventDefault(); signOut(); });

$('#pair-form').addEventListener('submit', async (ev) => {
  ev.preventDefault();
  const msg = $('[data-testid=setup-msg]');
  msg.textContent = 'Pairing…';
  const r = await fetch(API + 'setup/pair', { method: 'POST', headers: { 'Content-Type': 'application/json' },
    body: JSON.stringify({ code: $('#code').value, name: $('#name').value, token: new URLSearchParams(location.search).get('token') || '' }) });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { msg.textContent = j.error || `Error ${r.status}`; return; }
  msg.textContent = 'Paired. Open the app and set this engine\'s address in User Engine….';
  $('#code').value = '';
  load();
});
load();
