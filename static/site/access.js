// Access from other devices (roadmap 25.13, engine/access.py) on the engine's own page: this computer only, Tailscale
// (your tailnet only), Cloudflare Tunnel or the engine's own address; the address as a QR code that opens the app on a phone with
// this engine set (the app takes only an address one of the account's engines reported).
import { el, toast } from './datasources.js';
import { qrSvg } from '../js/qr.js';

export function accessPanel(body, api) {
  body.dataset.testid = 'access';
  let form = null, timer;
  const MODES = [
    ['local', 'This computer only', 'http://localhost on this machine. Enough for everything here; on other devices the app works without the engine\'s features (screener, backtests, its history).'],
    ['tailscale', 'Tailscale (your devices only)', 'No domain, no open port, not on the internet: https://<name>.<tailnet>.ts.net reaches the engine only from your devices signed in to your tailnet (install Tailscale on the phone too). Make an auth key in Tailscale (Settings → Keys) and turn on HTTPS certificates (DNS settings).'],
    ['cloudflare', 'Cloudflare Tunnel', 'Your domain on Cloudflare, no open port: create a tunnel (Zero Trust → Networks → Tunnels), add a public hostname with the service http://localhost:8080, paste its token.'],
    ['url', 'Its own address', 'A VPS with a domain (the caddy profile) or your own reverse proxy: enter the https address.'],
  ];

  const build = (s) => {
    const radios = MODES.map(([k, t, help]) => {
      const r = el('input', { type: 'radio', name: 'access-mode', value: k, checked: s.mode === k, 'data-testid': `acc-mode-${k}` });
      return [k, r, el('label', { style: { display: 'block', margin: '6px 0' } }, r, ' ', el('b', {}, t), el('div', { class: 'help', style: { marginLeft: '22px' } }, help))];
    });
    const f = {
      ts_authkey: el('input', { type: 'password', value: s.ts_authkey, placeholder: 'tskey-auth-…', autocomplete: 'off', 'data-testid': 'acc-ts-key', style: { width: '260px' } }),
      ts_hostname: el('input', { value: s.ts_hostname, placeholder: 'kairocraft-engine', 'data-testid': 'acc-ts-name', style: { width: '180px' } }),
      cf_token: el('input', { type: 'password', value: s.cf_token, placeholder: 'the tunnel token (eyJ…)', autocomplete: 'off', 'data-testid': 'acc-cf-token', style: { width: '260px' } }),
      cf_hostname: el('input', { value: s.cf_hostname, placeholder: 'engine.example.com', 'data-testid': 'acc-cf-host', style: { width: '220px' } }),
      url: el('input', { value: s.url, placeholder: 'https://engine.example.com', 'data-testid': 'acc-url', style: { width: '260px' } }),
    };
    const extra = {
      tailscale: el('div', { class: 'form-grid' }, el('label', {}, 'Auth key'), f.ts_authkey, el('label', {}, 'Machine name'), f.ts_hostname),
      cloudflare: el('div', { class: 'form-grid' }, el('label', {}, 'Tunnel token'), f.cf_token, el('label', {}, 'Public hostname'), f.cf_hostname),
      url: el('div', { class: 'form-grid' }, el('label', {}, 'Address'), f.url),
    };
    const sync = () => { const m = radios.find(([, r]) => r.checked)?.[0]; for (const [k, x] of Object.entries(extra)) x.style.display = k === m ? '' : 'none'; };   // style: .form-grid sets display
    radios.forEach(([, r]) => r.addEventListener('change', sync));
    sync();
    const save = el('button', { class: 'btn', 'data-testid': 'acc-save', onclick: async () => {
      const mode = radios.find(([, r]) => r.checked)?.[0] || 'local';
      try {
        await api.save({ mode, ...Object.fromEntries(Object.entries(f).map(([k, i]) => [k, i.value])) });
        toast('Access saved', 'ok'); form = null; render();
      } catch (e) { toast(e.message, 'error'); }
    } }, 'Save');
    return el('div', {}, ...radios.map(([k, , lab]) => el('div', {}, lab, extra[k] || '')), save);
  };

  async function render() {
    let st;
    try { st = await api.status(); } catch (e) { body.replaceChildren(el('div', { class: 'err-box' }, e.message)); return; }
    form ||= build(st.settings);
    const miss = (st.settings.mode === 'tailscale' && !st.available.tailscale) || (st.settings.mode === 'cloudflare' && !st.available.cloudflared);
    const line = st.settings.mode === 'local' ? 'This computer only.'
      : [st.state === 'on' ? 'Reachable' : st.state, st.url, st.error].filter(Boolean).join(' · ');
    body.replaceChildren(
      el('div', { class: 'help', 'data-testid': 'acc-state', 'data-state': st.settings.mode === 'local' ? 'local' : st.state }, line, miss ? ' (not in this engine\'s image)' : ''),
      st.url && st.state === 'on' && st.app_link ? el('div', { 'data-testid': 'acc-qr', style: { display: 'flex', gap: '14px', alignItems: 'center', margin: '8px 0' } },
        el('div', { style: { background: '#fff', padding: '8px', lineHeight: 0 } }, qrSvg(st.app_link, 4)),
        el('div', { class: 'help' }, 'Scan it with the phone: the app opens with this engine. Or open the app on the other device → User Engine… → the engine\'s "Use on this device".',
          el('div', {}, el('code', { 'data-testid': 'acc-link' }, st.app_link)))) : '',
      form,
      st.log.length ? el('details', {}, el('summary', {}, 'Log'), el('pre', { class: 'small', 'data-testid': 'acc-log', style: { whiteSpace: 'pre-wrap' } }, st.log.join('\n'))) : '');
  }
  render();
  const me = {};   // one refresh loop per panel (see collector.js)
  body._panel = me;
  timer = setInterval(() => { if (body._panel !== me || !document.body.contains(body)) { clearInterval(timer); return; } if (!body.contains(document.activeElement) || document.activeElement === document.body) render(); }, 5000);
}
