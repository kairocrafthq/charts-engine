// the engine's API next to this script: works behind a path prefix too (e.g. <app origin>/my-engine/)
const API = new URL('../api/', import.meta.url).href;
// The User Engine's setup page: its checks and pairing with a one-time code from the app.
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
  $('[data-testid=setup-version]').textContent = `API ${s.api} · build ${s.build || '?'}`;
}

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
