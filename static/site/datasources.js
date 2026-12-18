// The engine's data sources (ClickHouse): its owner edits them here, signed in with the cloud account (setup.js).
// Ported from the app's former Admin → Data sources dialog; the engine checks everything on save.
export function el(tag, attrs = {}, ...children) {
  const e = document.createElement(tag);
  for (const [k, v] of Object.entries(attrs || {})) {
    if (v == null || v === false) continue;
    if (k === 'class') e.className = v;
    else if (k === 'style' && typeof v === 'object') Object.assign(e.style, v);
    else if (k.startsWith('on') && typeof v === 'function') e.addEventListener(k.slice(2), v);
    else if (k === 'html') e.innerHTML = v;
    else if (k in e && typeof v !== 'string') e[k] = v;
    else e.setAttribute(k, v === true ? '' : v);
  }
  for (const c of children.flat()) {
    if (c == null || c === false) continue;
    e.append(c instanceof Node ? c : document.createTextNode(String(c)));
  }
  return e;
}

let toastTimer = 0;
export function toast(text, kind = '') {
  let t = document.querySelector('.toast');
  if (!t) { t = el('div', { class: 'toast', role: 'status' }); document.body.append(t); }
  t.textContent = text;
  t.className = `toast ${kind}`;
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.remove(), 6000);
}

// order flow / derivatives tables (engine/datasources.py FLOW_TABLES / FLOW_COLUMNS)
const FLOW_KINDS = [
  ['taker', 'Taker buy volume (CVD, Volume Delta, Taker Buy/Sell Ratio)', 'klines_1m_flow', 'symbol, timestamp, taker_buy_volume (1m rows)'],
  ['metrics', 'Open interest, long / short ratios', 'futures_metrics_5m', 'symbol, timestamp, oi, oi_usd, top_account_lsr, top_position_lsr, global_lsr (5m snapshots)'],
  ['funding', 'Funding rates', 'funding_rates', 'symbol, funding_time, funding_rate, mark_price'],
  ['liq', 'Liquidations', 'liquidations_1m', 'symbol, timestamp, long_usd, long_count, short_usd, short_count (per minute)'],
  ['depth', 'Order book depth (±1 / 2 / 5 %)', 'book_depth', 'symbol, timestamp, percentage, notional (snapshots; the collector\'s book dataset)'],
  ['footprint', 'Footprint on history (takers\' volume per minute and price)', 'footprint_1m', 'symbol, timestamp, price, buy, sell (per minute and price; the collector\'s trades)'],
];
const MAX_ADDRESSES = 4;   // engine/datasources.py: one ClickHouse on the local network, over a VPN, ...
const host = (u) => u.replace(/^https?:\/\//, '');
/** A source's addresses for the list: the one in use marked when there are several. */
function addrText(d) {
  const a = d.addresses?.length ? d.addresses : [{ url: d.url, label: '' }];
  if (a.length === 1) return a[0].url;
  return a.map(x => `${x.label ? x.label + ' ' : ''}${host(x.url)}${x.url === d.active ? ' (in use)' : ''}`).join(', ');
}

export function datasourceEditor(body, api) {
  const renderList = async () => {
    body.innerHTML = '';
    let data;
    try { data = await api.list(); } catch (e) { body.append(el('div', { class: 'err-box' }, e.message)); return; }
    // the collector's own sources are shown with the collector (it registers and keeps them): here the user's own
    const mine = data.datasources.filter((d) => !d.collector);
    body.append(el('div', { class: 'help' }, 'Market data you already keep in ClickHouse servers of your own, next to the collector\'s. Symbols appear as PREFIX:SYMBOL (e.g. MYDATA:BTCUSDT). With a live provider, the latest bars and realtime updates come from the exchange.'));
    const list = el('div', { class: 'ds-list' });
    for (const d of mine) {
      list.append(el('div', { class: 'ds-item' },
        el('span', { class: 'ds-pfx' }, d.prefix),
        el('div', { style: { flex: 1, minWidth: 0 } }, el('div', {}, d.name, d.enabled ? '' : el('span', { class: 'muted' }, ' (disabled)')),
          el('div', { class: 'muted', style: { fontSize: '12px', overflowWrap: 'anywhere' }, 'data-testid': 'ds-item-meta' }, `${addrText(d)} · ${d.user} · db: ${d.database} · ${Object.keys(d.tables).length} tables · live: ${d.live || 'none'}`)),
        el('button', { class: 'btn small', onclick: () => renderForm(d, data.timeframes) }, 'Edit'),
        el('button', { class: 'btn small danger', onclick: async () => {
          if (!window.confirm(`Delete source ${d.prefix}?`)) return;
          await api.remove(d.id); renderList();
        } }, 'Delete')));
    }
    if (!mine.length) list.append(el('div', { class: 'wl-empty', 'data-testid': 'ds-none' }, 'None. The collector\'s data is shown under Market Data Collector.'));
    body.append(list, el('button', { class: 'btn primary', 'data-testid': 'ds-new', onclick: () => renderForm(null, data.timeframes) }, '+ New source'));
  };

  const renderForm = (d, tfs) => {
    body.innerHTML = '';
    const isNew = !d;
    d = d || { name: '', prefix: '', url: '', user: 'default', database: '', tables: {}, columns: {}, live: '', enabled: true };
    // the server's addresses: the first preferred, the others tried in order when it does not answer (LAN, VPN, ...)
    const addrs = (d.addresses?.length ? d.addresses : [{ url: d.url, label: '' }]).map(a => ({
      scheme: a.url.startsWith('https') ? 'https' : 'http', host: host(a.url).replace(/:\d+\/?$/, ''),
      port: (/:(\d+)\/?$/.exec(a.url) || [])[1] || '8123', label: a.label || '' }));
    const addrBox = el('div', { class: 'ds-addrs', 'data-testid': 'ds-addresses', style: { display: 'flex', flexDirection: 'column', alignItems: 'flex-start', gap: '6px', minWidth: 0 } });
    const renderAddrs = () => {
      addrBox.innerHTML = '';
      addrs.forEach((a, i) => {
        const set = (k) => (e) => { a[k] = e.target.value; };
        addrBox.append(el('div', { class: 'ds-addr', style: { display: 'flex', gap: '6px', alignItems: 'center', width: '100%' } },
          el('select', { onchange: set('scheme'), 'aria-label': 'Scheme' }, ['http', 'https'].map(s => el('option', { value: s, selected: a.scheme === s }, s))),
          el('input', { value: a.host, placeholder: i ? 'another address, e.g. the VPN one' : '10.0.0.5 or clickhouse.local', oninput: set('host'),
            'data-testid': i ? `ds-host-${i}` : 'ds-host', 'aria-label': `Address ${i + 1}` }),
          el('input', { value: a.port, style: { maxWidth: '80px' }, oninput: set('port'), 'aria-label': 'Port', 'data-testid': `ds-port-${i}` }),
          el('input', { value: a.label, placeholder: i ? 'VPN' : 'LAN', maxlength: 30, style: { maxWidth: '110px' }, oninput: set('label'),
            title: 'A name for this address (optional): the status says which one is in use', 'data-testid': `ds-label-${i}` }),
          addrs.length > 1 ? el('button', { class: 'btn ghost icon', title: 'Remove this address', html: '&times;', 'data-testid': `ds-addr-remove-${i}`,
            onclick: () => { addrs.splice(i, 1); renderAddrs(); } }) : null));
      });
      if (addrs.length < MAX_ADDRESSES) addrBox.append(el('button', { class: 'btn small ghost', 'data-testid': 'ds-addr-add',
        onclick: () => { addrs.push({ scheme: 'http', host: '', port: '8123', label: '' }); renderAddrs(); addrBox.querySelector(`[data-testid=ds-host-${addrs.length - 1}]`)?.focus(); } }, '+ Add address'));
      addrBox.append(el('div', { class: 'help' }, `The same ClickHouse at up to ${MAX_ADDRESSES} addresses (e.g. on your local network and over a VPN): the first that answers is used, an earlier one again when it answers. Adding an address asks for the password again.`));
    };
    renderAddrs();
    const f = {
      name: el('input', { value: d.name, placeholder: 'Binance Futures' }),
      prefix: el('input', { value: d.prefix, placeholder: 'BINANCE', style: { textTransform: 'uppercase' }, 'data-testid': 'ds-prefix' }),
      user: el('input', { value: d.user, 'data-testid': 'ds-user' }),
      password: el('input', { type: 'password', placeholder: d.has_password ? '•••••• (type to change)' : '', autocomplete: 'new-password', 'data-testid': 'ds-password' }),
      live: el('select', {}, [['', 'None (ClickHouse only)'], ['binance-futures', 'Binance USDT-M Futures'], ['binance-spot', 'Binance Spot'], ['binance-coinm', 'Binance COIN-M Futures']].map(([v, l]) => el('option', { value: v, selected: v === (d.live || '') }, l))),
      recent: el('input', { value: d.recent || '', list: 'ds-table-list', placeholder: 'optional, e.g. live_1m_klines', spellcheck: 'false', 'data-testid': 'ds-recent' }),
      enabled: el('input', { type: 'checkbox', checked: d.enabled !== false }),
      database: el('select', { 'data-testid': 'ds-database' }, d.database ? el('option', { value: d.database }, d.database) : null),
    };
    const status = el('div');
    const tablesBox = el('div');
    const colInputs = {};
    const COLS = ['symbol', 'time', 'open', 'high', 'low', 'close', 'volume'];
    const colsBox = el('div', { class: 'form-grid', style: { marginTop: '10px' } });
    for (const c of COLS) { colInputs[c] = el('input', { value: d.columns?.[c] || c }); colsBox.append(el('label', {}, `Column: ${c}`), colInputs[c]); }
    let tableRows = Object.entries(d.tables).map(([tf, table]) => ({ table, tf, use: true }));
    // order flow tables: one input per kind (empty = off); a default name is used only when it exists
    const flowInputs = {}, flowState = {};
    const flowBox = el('div');
    const flowStatus = (k) => {
      const t = flowInputs[k].value.trim(), def = FLOW_KINDS.find(x => x[0] === k)[2];
      if (!t) return ['off', 'muted'];
      if (!allTables) return ['', 'muted'];
      const hit = allTables.find(x => x.table === t);
      if (!hit) return t === def ? ['not in the database (off)', 'muted'] : ['not in the database', 'down'];
      return (hit.flow || []).includes(k) ? ['✓ found', 'up'] : ['missing columns', 'down'];
    };
    const renderFlowStatus = () => { for (const [k] of FLOW_KINDS) { const [txt, cls] = flowStatus(k); flowState[k].textContent = txt; flowState[k].className = cls; } };
    {
      const tb = el('table', { class: 'ds-tables' }, el('tr', {}, el('th', {}, 'Data'), el('th', {}, 'Table or view'), el('th', {}, 'Status')));
      for (const [k, label, def, cols] of FLOW_KINDS) {
        flowInputs[k] = el('input', { value: d.flow && k in d.flow ? d.flow[k] : def, list: 'ds-table-list', placeholder: 'off', spellcheck: 'false',
          'data-testid': `ds-flow-${k}`, style: { width: '100%', minWidth: '180px' },
          onfocus: () => { if (!allTables && f.database.value) discover(true); }, oninput: renderFlowStatus });
        flowState[k] = el('span', { 'data-testid': `ds-flow-status-${k}` });
        tb.append(el('tr', {}, el('td', { title: `Columns: ${cols}` }, label), el('td', {}, flowInputs[k]), el('td', {}, flowState[k])));
      }
      flowBox.append(el('div', { class: 'table-wrap' }, tb));
    }

    const conn = () => {
      const list = addrs.filter(a => a.host.trim()).map(a => ({ url: `${a.scheme}://${a.host.trim()}:${String(a.port).trim() || 8123}`, label: a.label.trim() }));
      return { id: d.id, url: list[0]?.url || '', addresses: list, user: f.user.value,
      password: f.password.value || (d.id ? undefined : ''), database: f.database.value };
    };
    let allTables = null; // [{table, kind, ohlc}] from the last scan: suggestions for the table inputs
    const tableList = el('datalist', { id: 'ds-table-list' });
    const fillTableList = () => {
      tableList.innerHTML = '';
      for (const t of allTables || []) tableList.append(el('option', { value: t.table }, `${t.kind}${t.ohlc ? '' : ' · no OHLC columns found'}`));
    };
    const kindOf = (name) => (allTables || []).find(t => t.table === name)?.kind || '';
    const renderTables = () => {
      tablesBox.innerHTML = '';
      const tb = el('table', { class: 'ds-tables' }, el('tr', {}, el('th', {}, 'Use'), el('th', {}, 'Table or view'), el('th', {}, 'Type'), el('th', {}, 'Timeframe'), el('th', {}, 'Columns'), el('th', {})));
      tableRows.forEach((r, i) => {
        const use = el('input', { type: 'checkbox', checked: r.use, onchange: (e) => { r.use = e.target.checked; } });
        const kind = el('td', { class: 'muted' }, kindOf(r.table));
        const name = el('input', { value: r.table, list: 'ds-table-list', placeholder: 'table or view name', spellcheck: 'false',
          'data-testid': `ds-table-${i}`, style: { width: '100%', minWidth: '180px' },
          onfocus: () => { if (!allTables && f.database.value) discover(true); },
          oninput: (e) => { r.table = e.target.value.trim(); kind.textContent = kindOf(r.table); } });
        const tf = el('select', { 'data-testid': `ds-tf-${i}`, onchange: (e) => { r.tf = e.target.value; } }, el('option', { value: '' }, '—'), tfs.map(t => el('option', { value: t, selected: t === r.tf }, t)));
        const del = el('button', { class: 'btn ghost icon', title: 'Remove row', html: '&times;', onclick: () => { tableRows.splice(i, 1); renderTables(); } });
        tb.append(el('tr', {}, el('td', {}, use), el('td', {}, name), kind, el('td', {}, tf),
          el('td', { class: 'muted' }, r.ohlc === false ? 'no OHLC' : r.mapping ? Object.values(r.mapping).filter(Boolean).join(', ') : ''), el('td', {}, del)));
      });
      if (!tableRows.length) tablesBox.append(el('div', { class: 'help' }, 'No tables selected. Use "Scan tables" to find OHLCV tables, or add a table or view by name.'));
      else tablesBox.append(el('div', { class: 'table-wrap' }, tb));
      tablesBox.append(tableList, el('button', { class: 'btn', style: { marginTop: '6px' }, 'data-testid': 'ds-add-table',
        onclick: () => { tableRows.push({ table: '', tf: '', use: true }); renderTables(); tablesBox.querySelector(`[data-testid="ds-table-${tableRows.length - 1}"]`)?.focus(); } }, '+ Add table or view'));
    };
    const test = async () => {
      status.innerHTML = ''; status.append(el('span', { class: 'muted' }, 'Connecting…'));
      try {
        const r = await api.test(conn());
        status.innerHTML = '';
        status.append(el('div', { class: 'ok-box' }, `✓ Connected · ClickHouse ${r.version} · ${r.databases.length} databases`));
        if ((r.addresses || []).length > 1) status.append(el('ul', { class: 'ds-reach', 'data-testid': 'ds-reach' }, r.addresses.map(a =>
          el('li', { class: a.ok ? 'up' : 'muted' }, `${a.ok ? '✓' : '✗'} ${a.label ? a.label + ' ' : ''}${host(a.url)}: ${a.ok ? 'answers from here' : `does not answer from here (${a.error})`}`))));
        // a data source only reads (not the engine's own ClickHouse, where the collector writes)
        if (r.can_write) status.append(el('div', { class: 'warn-box', 'data-testid': 'ds-can-write' }, 'This user can also write to this ClickHouse. A data source only reads: a read-only user (readonly = 1, or SELECT grants only) limits the harm if its password leaks.'));
        const cur = f.database.value;
        f.database.innerHTML = '';
        f.database.append(el('option', { value: '' }, '— select —'), ...r.databases.map(x => el('option', { value: x }, x)));
        if (r.databases.includes(cur)) f.database.value = cur;
      } catch (e) { status.innerHTML = ''; status.append(el('div', { class: 'err-box' }, e.message)); }
    };
    // quiet: only load the suggestions for the table inputs, keep the rows as they are
    const discover = async (quiet = false) => {
      if (!f.database.value) return quiet ? null : toast('Select a database first', 'error');
      if (!quiet) { status.innerHTML = ''; status.append(el('span', { class: 'muted' }, 'Scanning tables…')); }
      try {
        const r = await api.discover(conn());
        allTables = r.tables.map(t => ({ table: t.table, kind: t.kind || 'table', ohlc: t.ohlc, flow: t.flow }));
        fillTableList();
        renderFlowStatus();
        if (quiet) { renderTables(); return; }
        const ohlc = r.tables.filter(t => t.ohlc);
        const prev = Object.fromEntries(tableRows.map(x => [x.table, x]));
        const found = new Set(ohlc.map(t => t.table));
        tableRows = ohlc.map(t => ({ table: t.table, tf: prev[t.table]?.tf || t.tf_guess || '', use: prev[t.table] ? prev[t.table].use : !!t.tf_guess, mapping: t.mapping }))
          // rows added by name (e.g. a view with other column names) stay
          .concat(tableRows.filter(x => x.table && !found.has(x.table)));
        const first = ohlc.find(t => t.tf_guess) || ohlc[0];
        if (first && isNew) for (const c of COLS) if (first.mapping[c]) colInputs[c].value = first.mapping[c];
        status.innerHTML = '';
        status.append(el('div', { class: 'ok-box' }, `${r.tables.length} tables, ${ohlc.length} look like OHLC.`));
        renderTables();
      } catch (e) { status.innerHTML = ''; status.append(el('div', { class: 'err-box' }, e.message)); }
    };
    f.database.addEventListener('change', () => { allTables = null; discover(); });
    body.append(
      el('div', { class: 'form-grid' },
        el('label', {}, 'Name'), f.name,
        el('label', {}, 'Symbol prefix'), f.prefix,
        el('label', {}, 'Server addresses'), addrBox,
        el('label', {}, 'User'), f.user,
        el('label', {}, 'Password'), f.password,
        el('label', {}, ''), el('div', {}, el('button', { class: 'btn', 'data-testid': 'ds-test', onclick: test }, 'Test connection')),
        el('label', {}, 'Database'), el('div', { style: { display: 'flex', gap: '6px' } }, f.database, el('button', { class: 'btn', 'data-testid': 'ds-discover', onclick: () => discover() }, 'Scan tables')),
        el('label', {}, 'Live data'), f.live,
        el('label', { title: 'A table of the latest 1m bars with the same columns, merged after the history tables. The screener, strategy tester and paper trading then run on today\'s bars.' }, 'Recent 1m table'), f.recent,
        el('label', {}, 'Enabled'), f.enabled),
      el('div', { style: { margin: '10px 0' } }, status),
      el('b', {}, 'Timeframe tables'),
      el('div', { class: 'help' }, 'Pick one table or view per timeframe; names can be typed (suggestions come from the database). Timeframes without a table (e.g. 30m, 2h, 1W) are aggregated inside ClickHouse from smaller ones. All tables use the column mapping below; a view can rename columns with AS.'),
      tablesBox, colsBox,
      el('b', { style: { display: 'block', marginTop: '14px' } }, 'Order flow / derivatives tables'),
      el('div', { class: 'help' }, 'Used by Volume Delta / CVD on history bars, Open Interest, Long/Short Ratio, Funding Rate and Liquidations (chart, alerts, screener, strategies), and the footprint layer on history bars. Leave a name empty to turn that data off. Hover a row for the columns it needs; these tables use their own column names, not the mapping above.'),
      flowBox,
      el('div', { style: { display: 'flex', gap: '8px', marginTop: '14px', justifyContent: 'flex-end' } },
        el('button', { class: 'btn ghost', onclick: renderList }, 'Back'),
        el('button', { class: 'btn primary', 'data-testid': 'ds-save', onclick: async () => {
          const tables = {};
          for (const r of tableRows) {
            if (!r.use || !r.tf || !r.table) continue;
            if (tables[r.tf]) return toast(`Two tables are set for ${r.tf}: ${tables[r.tf]} and ${r.table}. Pick one.`, 'error');
            tables[r.tf] = r.table;
          }
          const cfg = { ...conn(), name: f.name.value, prefix: f.prefix.value.toUpperCase(), live: f.live.value, recent: f.recent.value.trim(), enabled: f.enabled.checked, tables,
            flow: Object.fromEntries(FLOW_KINDS.map(([k]) => [k, flowInputs[k].value.trim()])), columns: Object.fromEntries(COLS.map(c => [c, colInputs[c].value.trim()])) };
          try {
            await api.save(cfg);
            toast('Source saved', 'ok');
            renderList();
          } catch (e) { toast(e.message, 'error'); }
        } }, 'Save')));
    renderTables();
    renderFlowStatus();
    if (d.id && d.database) discover(true); // table types and suggestions for an existing source
  };
  renderList();
}
