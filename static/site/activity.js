// The engine's Activity (signed in on its page): its events as sentences, newest first (GET admin/activity), a level
// filter, older ones on demand, and "Download diagnostics" (GET admin/diagnostics: one file, no secrets).
const h = (tag, { dataset, ...props } = {}, ...kids) => {
  const e = Object.assign(document.createElement(tag), props);
  Object.assign(e.dataset, dataset || {});
  e.append(...kids.filter(k => k != null));
  return e;
};
const LEVEL = { info: 'ok', warn: 'warn', error: 'bad', debug: 'off' };
const when = (t) => {
  const d = new Date(t * 1000), today = new Date().toDateString() === d.toDateString();
  return today ? d.toLocaleTimeString() : d.toLocaleString();
};

export function activityPanel(root, api) {
  let level = '', events = [], more = false, timer = null;
  const list = h('ol', { className: 'rows activity', ariaLive: 'off' });
  const foot = h('div', { className: 'activity-foot' });
  const note = h('p', { className: 'help' });
  const filter = h('div', { className: 'seg', role: 'tablist', ariaLabel: 'Show' });
  const dl = h('button', { className: 'btn small', type: 'button', textContent: 'Download diagnostics', dataset: { testid: 'activity-diagnostics' } });
  for (const [v, label] of [['', 'All'], ['warn', 'Warnings and errors'], ['error', 'Errors']]) {
    filter.append(h('button', { type: 'button', role: 'tab', className: 'seg-btn', textContent: label, dataset: { level: v },
      onclick: () => { level = v; load(); } }));
  }
  const tabs = () => { for (const b of filter.children) b.setAttribute('aria-selected', String(b.dataset.level === level)); };

  function render() {
    tabs();
    list.replaceChildren(...(events.length ? events.map(e => h('li', { className: LEVEL[e.level] || 'ok', dataset: { event: e.event } },
      h('span', { className: 'lamp' }),
      h('div', {}, h('div', { className: 'activity-msg', textContent: e.msg || e.event }),
        h('div', { className: 'muted small' }, h('time', { dateTime: new Date(e.t * 1000).toISOString(), textContent: when(e.t) }), ' ', h('code', { className: 'activity-ev', textContent: e.event })))))
      : [h('li', { className: 'rows-empty muted small', textContent: level ? 'Nothing at this level in the kept events.' : 'No events yet.' })]));
    foot.replaceChildren(...(more ? [h('button', { className: 'btn small ghost', type: 'button', textContent: 'Show older', onclick: older })] : []));
  }
  async function load() {
    try {
      const r = await api.activity({ level, limit: 100 });
      events = r.events; more = r.events.length >= 100;
      note.textContent = `What the engine did, newest first. Kept for ${r.retention_days} days (LOG_RETENTION_DAYS in .env).`;
      render();
    } catch (e) { note.textContent = e.message; }
  }
  async function older() {
    const last = events[events.length - 1];
    const r = await api.activity({ level, limit: 100, before: last.t });
    events = events.concat(r.events); more = r.events.length >= 100;
    render();
  }
  dl.addEventListener('click', async () => {
    dl.disabled = true; dl.textContent = 'Preparing…';
    try {
      const blob = await api.diagnostics();
      const a = h('a', { href: URL.createObjectURL(blob), download: `kairocraft-engine-diagnostics-${new Date().toISOString().slice(0, 16).replace(/[:T]/g, '')}.json` });
      document.body.append(a); a.click(); a.remove();
      setTimeout(() => URL.revokeObjectURL(a.href), 10_000);
    } catch (e) { note.textContent = `Diagnostics: ${e.message}`; }
    dl.disabled = false; dl.textContent = 'Download diagnostics';
  });
  root.replaceChildren(note, h('div', { className: 'activity-head' }, filter, dl),
    h('p', { className: 'help small' }, 'Diagnostics: the version, the status, the settings and these events in one file, passwords and keys removed. Look through it before you send it with a support request.'),
    list, foot);
  load();
  timer = setInterval(() => { if (!document.hidden && root.isConnected && root._panel) load(); else if (!root._panel) clearInterval(timer); }, 15_000);
  root._panel = true;
}
