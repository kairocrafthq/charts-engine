import { datasourceEditor, toast } from './datasources.js';
import { collectorPanel } from './collector.js';
import { accessPanel } from './access.js';
import { activityPanel } from './activity.js';
// the engine's API next to this script: works behind a path prefix too (e.g. <app origin>/my-engine/)
const API = new URL('../api/', import.meta.url).href;
// The User Engine's setup page: its checks, pairing with a one-time code from the app, and its settings (the data
// sources) after signing in with the cloud account: the cloud's app asks the user, then sends back a token bound to
// this engine (#token=…), kept in this tab only.
const $ = (s) => document.querySelector(s);
const h = (tag, { dataset, ...props } = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  Object.assign(e.dataset, dataset || {});
  e.append(...kids.filter(k => k != null));
  return e;
};
// the user guide's section for a light that is amber or red (guide.html)
const FIX = { cloud: 'fix-cloud', paired: 'pair', licence: 'fix-licence', clickhouse: 'fix-clickhouse', sources: 'collect', secrets: 'install' };
const fixLink = (anchor) => h('a', { className: 'fix small', href: `guide#${anchor}`, textContent: 'How to fix' });
const set = (check, ok, text) => {
  const li = document.querySelector(`[data-check=${check}]`);
  li.classList.toggle('ok', ok === true); li.classList.toggle('bad', ok === false);
  li.querySelector('.muted').textContent = text;
  li.querySelector('.fix')?.remove();
  if (ok === false && FIX[check]) li.querySelector('div').append(fixLink(FIX[check]));
};

async function load() {
  let s;
  try { s = await (await fetch(API + 'setup/status')).json(); } catch (e) { set('cloud', false, `The engine did not answer: ${e.message}`); overall(); return; }
  set('cloud', !s.cloud_error || !/not reachable/.test(s.cloud_error), !s.cloud_url ? 'CLOUD_URL is not set' : s.cloud_error && /not reachable/.test(s.cloud_error) ? `Not reachable (${s.cloud_url})` : `Reachable (${s.cloud_url})`);
  set('paired', s.paired, s.paired ? (s.env_key ? 'Paired (ENGINE_KEY in the environment)' : 'Paired') : s.cloud_error ? `Not paired: ${s.cloud_error}` : 'Not paired yet');
  const l = s.licence || {};
  set('licence', !!l.ok, l.ok ? `${(l.plan || '').replace(/^./, c => c.toUpperCase())}, valid until ${new Date(l.exp * 1000).toLocaleString()} (renewed hourly)` : (l.error || 'No licence'));
  const c = s.clickhouse || {};
  set('clickhouse', !!c.ok, c.ok ? `Connected, ${c.tables} market tables` : `Not reachable: ${c.error || ''}. Start the bundled ClickHouse (docker compose up -d clickhouse) or set CH_URL.`);
  $('#pair').hidden = s.paired || s.env_key;
  $('#side-pair').hidden = $('#pair').hidden;
  $('#token-note').hidden = !s.setup_token || !!new URLSearchParams(location.search).get('token');
  set('sources', s.sources > 0, s.sources > 0 ? `${s.sources} enabled` : 'None yet: add one under Settings (signed in)');
  // engine/secretbox.py: SECRET_KEY / SECRET_KEY_FILE (outside the data volume), or an older engine's key in the volume
  const k = s.secrets || {};
  set('secrets', k.key === 'env' || k.key === 'file', k.key === 'env' ? 'SECRET_KEY (outside the data volume)' : k.key === 'file' ? 'SECRET_KEY_FILE (outside the data volume)' : (k.warning || ''));
  $('#engine-line').textContent = `Build ${s.build || '?'}, API ${s.api}`;
  updateNote(s.update, s.build);
  // the app is the cloud's (this engine answers no /app)
  if (s.cloud_public_url) $('[data-testid=setup-open-app]').href = `${s.cloud_public_url}/app`;
  status = s;
  settings();
  overall();
}

// ---- the live status (GET setup/health, every 10 s while the tab is visible): services and market data
let health = null;
const row = (it) => h('li', { className: ['ok', 'warn', 'off'].includes(it.state) ? it.state : 'bad', dataset: { item: it.id } },
  h('span', { className: 'lamp' }), h('div', {}, h('strong', { textContent: it.name }), h('div', { className: 'muted small', textContent: it.text }),
    ['warn', 'bad'].includes(it.state) && it.help ? fixLink(it.help) : null));
async function loadHealth() {
  try { health = await (await fetch(API + 'setup/health')).json(); } catch { health = null; }
  const items = health?.items || [];
  const engine = items.filter(i => i.group === 'engine' && !['cloud', 'licence'].includes(i.id));   // those two: the Setup checks
  const data = items.filter(i => i.group === 'data');
  $('#h-engine').replaceChildren(...(health ? engine.map(row) : [h('li', { className: 'bad' }, h('span', { className: 'lamp' }), h('div', {}, h('strong', { textContent: 'The engine' }), h('div', { className: 'muted small', textContent: 'Did not answer' })))]));
  $('#h-data').replaceChildren(...(data.length ? data.map(row) : [h('li', { className: 'rows-empty muted small', textContent: health ? 'No data source runs yet: start the collector or add your ClickHouse under Settings.' : '' })]));
  $('#checked').textContent = health ? `Checked ${new Date(health.at * 1000).toLocaleTimeString()}, refreshed every 10 seconds` : '';
  devices();
  mlBlock();
  overall();
}

// ---- the headline: the engine's state in one sentence, from every light on the board
function overall() {
  const lis = [...document.querySelectorAll('.board .rows > li:not(.rows-empty)')];
  const name = (li) => li.querySelector('strong')?.textContent || '';
  const bad = lis.filter(li => li.classList.contains('bad')), warn = lis.filter(li => li.classList.contains('warn'));
  const ok = lis.filter(li => li.classList.contains('ok'));
  const state = bad.length ? 'bad' : warn.length ? 'warn' : ok.length ? 'ok' : '';
  const head = $('#headline'), top = $('#top-state');
  head.dataset.state = state; top.dataset.state = state;
  const list = (a) => a.slice(0, 3).map(name).join(', ') + (a.length > 3 ? ` and ${a.length - 3} more` : '');
  head.textContent = !state ? 'Checking this engine…' : state === 'ok' ? 'Running.' : state === 'warn' ? 'Running, with warnings.' : 'Needs attention.';
  $('#subline').textContent = !state ? 'The engine serves your market data, screener, backtests and 24/7 alerts from this machine.'
    : state === 'ok' ? `All ${ok.length} parts are healthy: your market data, screener, backtests and 24/7 alerts are served from this machine.`
    : state === 'warn' ? `Check ${list(warn)}. The other ${ok.length} parts are healthy.`
    : `Not working: ${list(bad)}.${warn.length ? ` Also check ${list(warn)}.` : ''} Each line below says why.`;
  top.querySelector('.top-state-text').textContent = !state ? 'Checking…' : state === 'ok' ? 'All healthy' : state === 'warn' ? `${warn.length} warning${warn.length > 1 ? 's' : ''}` : `${bad.length} not working`;
}

// ---- other devices: HTTPS on the network (the lan-https profile) and its root certificate
const OS = {
  Windows: ['As administrator (Command Prompt or PowerShell):', 'certutil -addstore -f Root kairocraft-engine-root.crt', 'Chrome and Edge use it after a restart of the browser. Firefox has its own store (see Firefox).'],
  macOS: ['In Terminal:', 'sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain kairocraft-engine-root.crt', 'Or open the file, add it to the System keychain, then set it to Always Trust. Safari and Chrome use it; Firefox has its own store.'],
  Linux: ['In a terminal:', 'sudo cp kairocraft-engine-root.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates', 'Chrome on Linux keeps its own list too: Settings → Privacy and security → Security → Manage certificates → Authorities → Import.'],
  Firefox: ['On any system, Firefox has its own store:', null, 'Settings → Privacy & Security → Certificates → View Certificates → Authorities → Import, tick "Trust this CA to identify websites". Then reload the app\'s page.'],
  iPhone: ['On iPhone and iPad:', null, 'Open the file (AirDrop or mail) → Settings → General → VPN & Device Management → install the profile; then Settings → General → About → Certificate Trust Settings → turn it on.'],
  Android: ['On Android:', null, 'Settings → Security → More security settings → Encryption & credentials → Install a certificate → CA certificate, then pick the file.'],
};
function guessOs() {
  const u = navigator.userAgent;
  return /Firefox\//.test(u) ? 'Firefox' : /iPhone|iPad/.test(u) ? 'iPhone' : /Android/.test(u) ? 'Android' : /Mac OS X/.test(u) ? 'macOS' : /Windows/.test(u) ? 'Windows' : 'Linux';
}
let osPick = localStorage.getItem('engine.cert-os') || guessOs();
function osTabs() {
  $('#os-tabs').replaceChildren(...Object.keys(OS).map(k => h('button', { type: 'button', role: 'tab', className: 'seg-btn', textContent: k,
    tabIndex: k === osPick ? 0 : -1, dataset: { os: k },
    onclick: () => { osPick = k; localStorage.setItem('engine.cert-os', k); osTabs(); } })));
  for (const b of $('#os-tabs').children) b.setAttribute('aria-selected', String(b.dataset.os === osPick));
  const [lead, cmd, note] = OS[osPick];
  $('#os-panel').replaceChildren(h('p', { className: 'small', textContent: lead }),
    cmd ? h('div', { className: 'update-cmd' }, h('pre', {}, h('code', { textContent: cmd })), h('button', { className: 'btn small', type: 'button', textContent: 'Copy', onclick: async (e) => {
      try { await navigator.clipboard.writeText(cmd); e.target.textContent = 'Copied'; } catch { e.target.textContent = 'Select and copy'; } } })) : null,
    h('p', { className: 'small muted', textContent: note }));
}
let fpDone = false;
async function fingerprint() {   // the root's SHA-256, to compare with the installer's (only on the https address itself)
  if (fpDone) return;
  fpDone = true;
  try {
    const pem = await (await fetch('/kairocraft-engine-root.crt', { cache: 'no-store' })).text();
    const b64 = pem.replace(/-----[^-]+-----/g, '').replace(/\s+/g, '');
    const der = Uint8Array.from(atob(b64), ch => ch.charCodeAt(0));
    const d = new Uint8Array(await crypto.subtle.digest('SHA-256', der));
    $('#root-fp').textContent = ` SHA-256 fingerprint: ${[...d].map(b => b.toString(16).padStart(2, '0').toUpperCase()).join(':')}`;
  } catch { /* not served here */ }
}
function devices() {
  const lan = health?.lan;
  const box = $('#devices-state');
  if (!lan) {
    $('#cert-guide').hidden = true;
    box.dataset.state = '';
    box.replaceChildren(h('p', { className: 'measure' }, 'On this computer the app reaches the engine at ', h('code', { textContent: 'http://localhost:8090' }), ': nothing to set up.'),
      h('p', { className: 'measure muted small' }, 'To open the app on another device of your network (a laptop, a phone) with this engine, turn on HTTPS on your network: run the installer again with this computer\'s address, ',
        h('code', { textContent: 'ENGINE_LAN_IP=192.168.1.50 sh install.sh' }), ' (it keeps your settings), then come back here for the root certificate. Away from home: ', h('a', { href: '#settings', textContent: 'Access from Other Devices' }), ' under Settings.'));
    return;
  }
  const url = `https://${lan.ip}${lan.port === 443 ? '' : ':' + lan.port}`;
  const here = location.protocol === 'https:' && location.hostname === lan.ip;
  $('#lan-url').textContent = url; $('#lan-url-2').textContent = url;
  $('#root-link').href = here ? '/kairocraft-engine-root.crt' : `${url}/kairocraft-engine-root.crt`;
  $('#cert-guide').hidden = false;
  box.dataset.state = here ? 'ok' : '';
  box.replaceChildren(here
    ? h('p', {}, h('strong', { textContent: 'This browser opened the engine at its network address. ' }), 'If it showed no warning, it trusts the certificate and the app on this device can use the engine too.')
    : h('p', {}, h('strong', { textContent: `HTTPS on your network is on: ${url}. ` }), 'Other devices open the app with the engine there once they trust its certificate (below). Downloading the certificate from another device shows the browser\'s warning once: expected, the certificate is not trusted yet.'));
  if (here) fingerprint();
  if (!$('#os-tabs').childElementCount) osTabs();
}
// ---- machine learning (optional, its own service and image): installed or how to install (a command to paste)
function mlCommand() {
  const v = /^\d+\.\d+\.\d+$/.test(status?.build || '') ? status.build : null;   // this engine's own release
  const url = v ? `https://github.com/kairocrafthq/charts-engine/releases/download/v${v}/install.sh`
    : 'https://github.com/kairocrafthq/charts-engine/releases/latest/download/install.sh';
  return `curl -fsSLO ${url}\nENGINE_ML=1 sh install.sh`;
}
function mlBlock() {
  const it = (health?.items || []).find(i => i.id === 'ml');
  const box = $('#ml-state');
  if (!health) return;
  const on = it?.state === 'ok';
  box.dataset.state = on ? 'ok' : '';
  box.replaceChildren(on
    ? h('p', { dataset: { testid: 'setup-ml-on' } }, h('strong', { textContent: 'Machine learning: running. ' }), 'Train models in the app\'s Machine Learning tab; they are stored on this machine.')
    : h('p', { className: 'measure' }, h('strong', { textContent: 'Not installed. ' }),
      'Train models on your indicators (gradient boosting, LSTM, Transformer, reinforcement learning agents and more) on this machine. It adds a service of its own: about 450 MB to download, 1.4 GB on disk.'),
    on ? null : h('button', { className: 'btn primary small', type: 'button', textContent: 'Install machine learning…', dataset: { testid: 'setup-ml-install' }, onclick: () => {
      $('#ml-cmd').textContent = mlCommand();
      $('#ml-copy').textContent = 'Copy';
      $('#ml-dialog').showModal();
    } }));
}
$('#ml-copy').onclick = async (e) => {
  try { await navigator.clipboard.writeText($('#ml-cmd').textContent); e.target.textContent = 'Copied'; } catch { e.target.textContent = 'Select and copy'; }
};
setInterval(() => { if (!document.hidden) loadHealth(); }, 10_000);
setInterval(() => { if (!document.hidden) load(); }, 60_000);
document.addEventListener('visibilitychange', () => { if (!document.hidden) loadHealth(); });

// ---- a newer release (the cloud names it with each licence renewal): what changed and how to update, step by step
function updateNote(u, build) {
  const box = $('#update');
  box.hidden = !u;
  if (!u) return;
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
  for (const id of ['#ds', '#collector', '#access', '#activity']) { $(id)._panel = null; $(id).replaceChildren(); }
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
const actApi = {
  activity: ({ level = '', limit = 100, before = 0 } = {}) => call('GET', `admin/activity?level=${level}&limit=${limit}&before=${before}`),
  diagnostics: async () => {
    const t = token();
    if (!t) { signOut('Your sign-in on this page ended (it lasts 15 minutes): sign in again.'); throw new Error('Signed out'); }
    const r = await fetch(API + 'admin/diagnostics', { headers: { Authorization: 'Bearer ' + t } });
    if (!r.ok) throw new Error((await r.json().catch(() => ({}))).error || `Error ${r.status}`);
    return r.blob();
  },
};
let shown = false;
function settings() {
  const ready = !!(status && status.paired && status.licence?.ok && status.engine_id);
  $('#settings').hidden = !ready;
  $('#side-settings').hidden = !ready;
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
    datasourceEditor($('#ds'), dsApi); collectorPanel($('#collector'), colApi); accessPanel($('#access'), accApi); activityPanel($('#activity'), actApi);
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
loadHealth();
