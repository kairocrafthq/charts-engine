// The engine's market data collector (roadmap 25.10, docs/COLLECTOR_PLAN.md) on its own page: its terms, settings,
// the backfill, the live streams, the API budget, the tables and a symbol's coverage. Its owner, signed in with the
// cloud account (setup.js). Moved from the app's former "Market data collector…" dialog.
import { el, toast } from './datasources.js';

export function collectorPanel(body, api) {
  body.dataset.testid = 'collector';
  const DS = [['klines', '1m klines with taker volume (+ 1h, 4h, 1D)'], ['funding', 'Funding rates'], ['metrics', 'Open interest and long / short ratios (5m)'], ['liquidations', 'Liquidations (live only)'], ['trades', 'Trades: footprint on history and 1-second bars (aggTrades of the symbols below)'], ['book', 'Order book depth within ±5 % (Vision, a day behind; the symbols below)']];
  const fmtT = (s) => s ? new Date(s * 1000).toISOString().slice(0, 16).replace('T', ' ') : '–';
  // a duration in words: "about 1 h 20 min", "about 4 min", "under a minute"
  const dur = (s) => s < 60 ? 'under a minute' : s < 3600 ? `about ${Math.round(s / 60)} min`
    : s < 86400 ? `about ${Math.floor(s / 3600)} h ${Math.round((s % 3600) / 60)} min` : `about ${Math.floor(s / 86400)} d ${Math.round((s % 86400) / 3600)} h`;
  // the running backfill pass: a bar of its files, the symbols still loading and about when it ends
  const passBar = (p, l) => {
    if (!p && l) {   // planning: Vision's files listed for each symbol and dataset first
      const pct = l.total ? l.done / l.total * 100 : 0;
      return el('div', { class: 'col-pass', 'data-testid': 'col-listing' },
        el('div', { class: 'col-bar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(Math.round(pct)),
          'aria-label': 'Planning progress' }, el('span', { style: { width: `${pct.toFixed(1)}%` } })),
        el('div', { class: 'col-stats' }, `Planning: listing Vision's files, ${l.done.toLocaleString()} of ${l.total.toLocaleString()} symbol and dataset pairs; the download starts after`));
    }
    if (!p) return '';
    // the whole history, not only this pass: the files loaded before it (kept across restarts) count as done
    const before = p.loaded_before || 0, all = before + p.files;
    const pct = all ? (before + p.files - p.files_left) / all * 100 : 0;
    const complete = (p.universe || p.symbols) - p.symbols_left;
    const now = Date.now() / 1000;
    const end = p.eta ? `${dur(Math.max(0, p.eta - now))} left (ends around ${new Date(p.eta * 1000).toLocaleTimeString([], { hour: '2-digit', minute: '2-digit', ...(p.eta - now > 86400 ? { weekday: 'short' } : {}) })})`
      : 'estimating the time left…';
    return el('div', { class: 'col-pass', 'data-testid': 'col-pass' },
      el('div', { class: 'col-bar', role: 'progressbar', 'aria-valuemin': '0', 'aria-valuemax': '100', 'aria-valuenow': String(Math.round(pct)),
        'aria-label': 'Backfill progress' }, el('span', { style: { width: `${pct.toFixed(1)}%` } })),
      el('div', { class: 'col-stats', 'data-testid': 'col-pass-text' },
        `${Math.floor(pct)} % of the history loaded · ${complete.toLocaleString()} of ${(p.universe || p.symbols).toLocaleString()} symbols complete · ${p.files_left.toLocaleString()} files left · ${end}`));
  };
  const mb = (b) => b >= 1e9 ? `${(b / 1e9).toFixed(2)} GB` : `${(b / 1e6).toFixed(1)} MB`;
  const ago = (s) => s == null ? '–' : s < 120 ? `${s} s` : s < 7200 ? `${Math.round(s / 60)} min` : `${Math.round(s / 3600)} h`;
  let timer, form = null, cov = null, plugBox = null, info = {};
  const plugState = {};   // plugin id -> its status line
  // gap repair (engine/collector/repair.py): holes inside the history filled from the source's REST API
  const repairSelect = (v, testid) => el('select', { 'data-testid': testid },
    el('option', { value: 'auto', selected: (v || 'auto') === 'auto' }, 'Automatic (recommended)'),
    el('option', { value: 'manual', selected: v === 'manual' }, 'Manual: from Coverage → Repair'));
  const REPAIR_HELP = 'Finds the minutes missing inside the history (a file without them, a stream that reconnected) and fills them from the source\'s REST API; the minutes the source does not have either are recorded and not asked again. Automatic: every hour, within the API share.';
  const repairLine = (r) => {
    if (!r) return '';
    if (r.state === 'running') return `repairing${r.current ? ' ' + r.current : ''} · ${r.filled.toLocaleString()} minutes filled`;
    if (r.state === 'error') return `repair error: ${r.error}`;
    return `last repair ${fmtT(r.at)}: ${r.holes} hole(s), ${r.filled.toLocaleString()} minutes filled, ${r.unfillable.toLocaleString()} the source does not have${r.more ? ' · continues next pass' : ''}`;
  };

  // Sources beyond Binance (phase 5, engine/collector/plugins): each its own database and data source
  const PLUG_HELP = {
    bybit: 'USDT perpetuals (BTCUSDT …); empty: the top N by volume',
    okx: 'USDT swaps (BTC-USDT-SWAP …); empty: the top N by volume',
    hyperliquid: 'perpetuals by coin (BTC ETH …); empty: the top N by volume',
    ccxt: 'unified symbols of the exchange (BTC/USDT ETH/USD:USD …)',
    alpaca: 'US stocks (AAPL MSFT …); your Alpaca account\'s key: the iex feed is free',
    polygon: 'stocks (AAPL), forex (C:EURUSD), crypto (X:BTCUSD); your key; requests a minute = your plan\'s limit (free: 5)',
    yahoo: 'Yahoo tickers: AAPL ^GSPC EURUSD=X GC=F BTC-USD',
  };
  const plugins = (s, info) => {
    const box = el('div', { 'data-testid': 'col-plugins' });
    for (const [pid, P] of Object.entries(info)) {
      const c = (s.plugins || {})[pid] || {};
      const needs = P.needs || [];
      const f = {
        enabled: el('input', { type: 'checkbox', checked: !!c.enabled, 'data-testid': `col-pl-${pid}-on` }),
        symbols: el('input', { value: (c.symbols || []).join(' '), placeholder: PLUG_HELP[pid] || '', 'data-testid': `col-pl-${pid}-symbols`, style: { width: '320px' } }),
        top_n: el('input', { type: 'number', min: 1, max: 200, value: c.top_n || 20, style: { width: '60px' }, 'data-testid': `col-pl-${pid}-topn` }),
        start: el('input', { type: 'date', value: c.start || '', 'data-testid': `col-pl-${pid}-from` }),
        live: el('input', { type: 'checkbox', checked: c.live !== false, 'data-testid': `col-pl-${pid}-live` }),
        exchange: needs.includes('exchange') ? el('input', { value: c.exchange || '', placeholder: 'CCXT id: kraken', 'data-testid': `col-pl-${pid}-exchange`, style: { width: '120px' } }) : null,
        key: needs.includes('key') ? el('input', { type: 'password', value: c.key || '', placeholder: 'API key', autocomplete: 'off', 'data-testid': `col-pl-${pid}-key`, style: { width: '160px' } }) : null,
        secret: needs.includes('secret') ? el('input', { type: 'password', value: c.secret || '', placeholder: 'secret', autocomplete: 'off', 'data-testid': `col-pl-${pid}-secret`, style: { width: '160px' } }) : null,
        feed: pid === 'alpaca' ? el('select', {}, ...['iex', 'sip'].map((v) => el('option', { value: v, selected: (c.feed || 'iex') === v }, v))) : null,
        rate: pid === 'polygon' ? el('input', { type: 'number', min: 1, value: c.rate || 5, style: { width: '70px' }, 'data-testid': `col-pl-${pid}-rate` }) : null,
        repair: P.repairable ? repairSelect(c.repair, `col-pl-${pid}-repair`) : null,
      };
      const save = el('button', { class: 'btn small', 'data-testid': `col-pl-${pid}-save`, onclick: async () => {
        const v = { enabled: f.enabled.checked, symbols: f.symbols.value, top_n: +f.top_n.value, start: f.start.value, live: f.live.checked };
        for (const k of ['exchange', 'key', 'secret', 'feed', 'rate', 'repair']) if (f[k]) v[k] = k === 'rate' ? +f[k].value : f[k].value;
        try { await api.save({ plugins: { [pid]: v } }); toast(`${P.name} saved`, 'ok'); plugBox = null; render(); } catch (e) { toast(e.message, 'error'); }
      } }, 'Save');
      plugState[pid] = el('span', { class: 'help', 'data-testid': `col-pl-${pid}-state` });
      const cap = P.capabilities || {};
      box.append(el('details', { class: 'col-plugin', 'data-plugin': pid, open: !!c.enabled },
        el('summary', {}, el('b', {}, P.name), ' ', plugState[pid]),
        el('div', { class: 'help' }, `History: ${cap.history || '–'} · live: ${cap.live === 'ws' ? 'websocket' : 'polled every minute'}${cap.funding ? ' · funding' : ''}`),
        cap.unofficial ? el('div', { class: 'help', 'data-testid': `col-pl-${pid}-unofficial`, style: { color: '#f0b90b' } }, 'Unofficial: the yfinance library reads Yahoo\'s website, not a licensed API. Yahoo\'s terms allow personal use only; it may stop working or be rate-limited at any time.') : '',
        el('div', { class: 'form-grid' },
          el('label', {}, 'On'), el('label', {}, f.enabled, ' collect into ', el('code', {}, `<database>_${pid}`)),
          ...(f.exchange ? [el('label', {}, 'Exchange'), f.exchange] : []),
          ...(f.key ? [el('label', {}, 'API key'), el('div', {}, f.key, ' ', f.secret || '', ' ', f.feed || '', el('div', { class: 'help' }, 'Stored encrypted in the engine; your account with the vendor, its terms and data licence.'))] : []),
          ...(f.rate ? [el('label', {}, 'Requests / min'), f.rate] : []),
          el('label', {}, 'Symbols'), el('div', {}, f.symbols, ' ', ['ccxt', 'alpaca', 'polygon', 'yahoo'].includes(pid) ? '' : el('span', {}, 'or top ', f.top_n)),
          el('label', {}, 'History from'), el('div', {}, f.start, el('span', { class: 'help' }, ' empty: the collector\'s')),
          el('label', {}, 'Live'), el('label', {}, f.live, ' keep current'),
          el('label', {}, 'Gap repair'), f.repair ? el('div', {}, f.repair, el('div', { class: 'help' }, REPAIR_HELP))
            : el('div', { class: 'help', 'data-testid': `col-pl-${pid}-norepair` }, 'Not for this source: its markets have sessions, so closed hours and minutes without trades look like gaps.')),
        save));
    }
    return box;
  };
  const plugLine = (p, r) => {
    if (!p || p.state === 'off') return 'off';
    return [p.state, p.symbols?.length ? `${p.symbols.length} symbols` : '', p.bars ? `${p.bars.toLocaleString()} bars` : '',
      p.live_bars ? `${p.live_bars.toLocaleString()} live` : '', p.funding ? `${p.funding} funding` : '', p.source || '', repairLine(r), p.error ? `error: ${p.error}` : '']
      .filter(Boolean).join(' · ');
  };

  const terms = (st) => {
    const box = el('input', { type: 'checkbox', 'data-testid': 'col-terms-check' });
    const ok = el('button', { class: 'btn primary', 'data-testid': 'col-terms-accept', disabled: true, onclick: async () => {
      try { await api.acceptTerms(); render(); } catch (e) { toast(e.message, 'error'); }
    } }, 'Accept');
    box.onchange = () => { ok.disabled = !box.checked; };
    return el('div', { class: 'col-terms', 'data-testid': 'col-terms' },
      el('h4', {}, `The collector's terms (version ${st.terms_version})`),
      el('ol', {}, ...st.terms_text.map((t) => el('li', {}, t))),
      el('label', { style: { display: 'flex', gap: '8px', alignItems: 'center', margin: '8px 0' } }, box,
        'I accept these terms and the sources\' own terms (Binance Vision data terms, Binance API terms).'), ok);
  };

  const settingsForm = (s) => {
    const f = {
      database: el('input', { value: s.database, 'data-testid': 'col-db', style: { width: '160px' } }),
      start: el('input', { type: 'date', value: s.start, 'data-testid': 'col-from' }),
      universe: el('select', { 'data-testid': 'col-universe' }, ...[['top', 'Top N by 24h volume'], ['all', 'All USDT perpetuals (crypto and TradFi)'], ['list', 'A list']].map(([v, t]) => el('option', { value: v, selected: s.universe === v }, t))),
      top_n: el('input', { type: 'number', min: 1, max: 1000, value: s.top_n, 'data-testid': 'col-topn', style: { width: '70px' } }),
      symbols: el('input', { value: (s.symbols || []).join(' '), placeholder: 'BTCUSDT ETHUSDT', 'data-testid': 'col-symbols', style: { width: '260px' } }),
      live: el('input', { type: 'checkbox', checked: s.live, 'data-testid': 'col-live' }),
      // markets (phase 4): USDT-M, COIN-M (a list or every perpetual), options (the BVOL volatility index)
      mk: [['um', 'USDT-M futures (the symbols above)'], ['cm', 'COIN-M futures'], ['options', 'Options: the BVOL volatility index (BTCBVOLUSDT, ETHBVOLUSDT; Vision, a day behind)']]
        .map(([k, t]) => [k, el('input', { type: 'checkbox', checked: (s.markets || ['um']).includes(k), 'data-testid': `col-mk-${k}` }), t]),
      cm: el('input', { value: (s.cm_symbols || []).join(' '), placeholder: 'empty: every perpetual (BTCUSD_PERP …)', 'data-testid': 'col-cm-symbols', style: { width: '260px' } }),
      ds: DS.map(([k, t]) => [k, el('input', { type: 'checkbox', checked: s.datasets.includes(k), 'data-testid': `col-ds-${k}` }), t]),
      trades: el('input', { value: (s.trades_symbols || []).join(' '), placeholder: 'BTCUSDT ETHUSDT', 'data-testid': 'col-trades-symbols', style: { width: '260px' } }),
      tdays: el('input', { type: 'number', min: 1, max: 365, value: s.trades_days, 'data-testid': 'col-trades-days', style: { width: '60px' } }),
      busy: el('input', { type: 'number', min: 5, max: 80, value: Math.round(s.ceiling_busy * 100), style: { width: '60px' } }),
      idle: el('input', { type: 'number', min: 5, max: 80, value: Math.round(s.ceiling_idle * 100), style: { width: '60px' } }),
      repair: repairSelect(s.repair, 'col-repair'),
      parallel: el('select', { 'data-testid': 'col-parallel' }, ...[1, 2, 3, 4, 5, 6, 7, 8].map((n) => el('option', { value: n, selected: (s.parallel || 3) === n }, String(n)))),
    };
    const save = el('button', { class: 'btn', 'data-testid': 'col-save', onclick: async () => {
      try {
        await api.save({ database: f.database.value, start: f.start.value, universe: f.universe.value, top_n: +f.top_n.value,
          symbols: f.symbols.value, live: f.live.checked, datasets: f.ds.filter(([, c]) => c.checked).map(([k]) => k),
          trades_symbols: f.trades.value, trades_days: +f.tdays.value,
          markets: f.mk.filter(([, c]) => c.checked).map(([k]) => k), cm_symbols: f.cm.value,
          ceiling_busy: +f.busy.value / 100, ceiling_idle: +f.idle.value / 100, repair: f.repair.value, parallel: +f.parallel.value });
        toast('Collector settings saved', 'ok'); form = null; render();
      } catch (e) { toast(e.message, 'error'); }
    } }, 'Save settings');
    return el('details', { class: 'col-settings', open: !s.enabled },
      el('summary', {}, 'Settings'),
      el('div', { class: 'form-grid' },
        el('label', {}, 'Database'), el('div', {}, f.database, el('span', { class: 'help' }, ' in the engine\'s ClickHouse; tables of another ingestion are left alone')),
        el('label', {}, 'Symbols'), el('div', {}, f.universe, ' ', f.top_n, ' ', f.symbols),
        el('label', {}, 'Markets'), el('div', {}, ...f.mk.map(([k, c, t]) => el('label', { style: { display: 'block' } }, c, ' ', t, k === 'cm' ? el('span', {}, ' ', f.cm) : '')),
          el('div', { class: 'help' }, 'Each market has its own database (<database>_cm, <database>_options) and data source (BINANCECM, BVOL). COIN-M volume is in contracts (100 USD for BTC, 10 USD for the others).')),
        el('label', {}, 'History from'), f.start,
        el('label', {}, 'Parallel downloads'), el('div', {}, f.parallel, el('span', { class: 'help' }, ' Vision files at a time (3 by default, up to 8: faster with many symbols). When Vision pushes back, the collector waits and asks again, and runs fewer at a time for a while.')),
        el('label', {}, 'Datasets'), el('div', {}, ...f.ds.map(([, c, t]) => el('label', { style: { display: 'block' } }, c, ' ', t))),
        el('label', {}, 'Trades'), el('div', {}, f.trades, ' kept ', f.tdays, ' days',
          el('div', { class: 'help' }, 'At most 20 symbols (USDT-M, or COIN-M contracts with COIN-M on): BTCUSDT\'s aggTrades are 20–160 MB a day to download; stored summed per minute and price level.')),
        el('label', {}, 'Live streams'), el('label', {}, f.live, ' keep the data current from the exchange\'s streams'),
        el('label', {}, 'API share'), el('div', {}, f.busy, ' % of the IP\'s weight while the engine is in use, ', f.idle, ' % when idle'),
        el('label', {}, 'Gap repair'), el('div', {}, f.repair, el('div', { class: 'help' }, REPAIR_HELP + ' It starts once the backfill has loaded Vision\'s files.'))),
      save);
  };

  // ---- a time range of chosen tables: deleted (left empty or filled again, chosen each time) or filled
  const AGG = ['backtest_1h_klines', 'backtest_4h_klines', 'backtest_1d_klines'];
  const rangeTool = () => {
    const box = el('details', { class: 'col-range', 'data-testid': 'col-range' });
    const day = (d) => d.toISOString().slice(0, 10);
    const market = el('select', { 'data-testid': 'col-range-market' });
    const tablesBox = el('div', { class: 'col-range-tables' });
    const symbols = el('input', { placeholder: 'empty: every symbol; or BTCUSDT ETHUSDT', 'data-testid': 'col-range-symbols', style: { width: '300px' } });
    const from = el('input', { type: 'date', value: day(new Date(Date.now() - 7 * 86400e3)), 'data-testid': 'col-range-from' });
    const to = el('input', { type: 'date', value: day(new Date(Date.now() - 86400e3)), 'data-testid': 'col-range-to' });
    const after = [['empty', 'leave it empty (the gap repair does not fill it again)'], ['refill', 'fill it again from Vision now']]
      .map(([v, txt], i) => [v, el('input', { type: 'radio', name: 'col-range-after', value: v, checked: i === 0, 'data-testid': `col-range-after-${v}` }), txt]);
    const warn = el('div', { class: 'help', 'data-testid': 'col-range-warn' });
    const job = el('div', { class: 'col-stats', 'data-testid': 'col-range-job' });
    let checks = [], shownFor = '';
    const chosen = () => checks.filter(([, c]) => c.checked).map(([n]) => n);
    const check = () => {
      const c = chosen(), m1 = c.includes('backtest_1m_klines'), agg = AGG.filter((x) => c.includes(x));
      warn.textContent = (m1 && agg.length < 3) || (!m1 && agg.length)
        ? '1h / 4h / 1D are built from the 1m bars: deleted alone they no longer match the 1m bars; filled alone they are built from the 1m bars there are.' : '';
    };
    const body = () => {
      const syms = symbols.value.split(/[\s,]+/).map((x) => x.trim().toUpperCase()).filter(Boolean);
      return { market: market.value || 'um', tables: chosen(), symbols: syms, from: from.value, to: to.value };
    };
    const run = async (fn, what) => { try { await fn(); toast(what, 'ok'); render(); } catch (e) { toast(e.message, 'error'); } };
    const del = el('button', { class: 'btn danger', 'data-testid': 'col-range-delete', onclick: () => {
      const b = body(), refill = after.find(([, r]) => r.checked)[0] === 'refill';
      if (!b.tables.length) { toast('Choose at least one table', 'error'); return; }
      if (!window.confirm(`Delete ${b.tables.join(', ')} from ${b.from} to ${b.to} (UTC days, both included) for ${b.symbols.length ? b.symbols.join(', ') : 'every symbol'}? ${refill ? 'Then filled again from Vision.' : 'It stays empty.'}`)) return;
      run(() => api.rangeDelete({ ...b, refill }), 'Deleting');
    } }, 'Delete…');
    const fillBtn = el('button', { class: 'btn primary', 'data-testid': 'col-range-fill', onclick: () => {
      const b = body();
      if (!b.tables.length) { toast('Choose at least one table', 'error'); return; }
      run(() => api.rangeFill(b), 'Filling');
    } }, 'Fill');
    const cancel = el('button', { class: 'btn small', 'data-testid': 'col-range-cancel', onclick: () => run(() => api.rangeCancel(), 'Cancelled') }, 'Cancel');
    box.append(el('summary', {}, 'Delete or fill a time range'),
      el('div', { class: 'help' }, 'Whole UTC days, both included. Fill loads only the days the chosen tables do not have, from Binance Vision, whatever History from and Datasets say. Liquidations come from the live streams only: they can be deleted, not filled.'),
      el('div', { class: 'form-grid' },
        el('label', {}, 'Market'), market,
        el('label', {}, 'Tables'), el('div', {}, tablesBox, warn),
        el('label', {}, 'Symbols'), symbols,
        el('label', {}, 'Days'), el('div', {}, from, ' to ', to),
        el('label', {}, 'After a delete'), el('div', {}, ...after.map(([, r, txt]) => el('label', { style: { display: 'block' } }, r, ' ', txt)))),
      el('div', { style: { display: 'flex', gap: '8px', marginTop: '8px' } }, fillBtn, del), job);
    box.fill = (st) => {
      const ms = Object.keys(st.range_tables || {});
      const key = ms.join(',') + '|' + (market.value || 'um');
      if (key !== shownFor) {   // the market's tables (made again only when the markets change)
        const cur = market.value || 'um';
        market.replaceChildren(...ms.map((m) => el('option', { value: m, selected: m === cur }, { um: 'USDT-M', cm: 'COIN-M', options: 'Options (BVOL)' }[m] || m)));
        market.parentElement && (market.disabled = ms.length < 2);
        const ts = (st.range_tables || {})[market.value || 'um'] || [];
        checks = ts.map((x) => [x.table, el('input', { type: 'checkbox', 'data-testid': `col-range-t-${x.table}`, onchange: check }), x.from]);
        tablesBox.replaceChildren(...checks.map(([n, c, src]) => el('label', { style: { display: 'block' } }, c, ' ', n, el('span', { class: 'help' }, ` (${src})`))));
        market.onchange = () => { shownFor = ''; box.fill(info); };
        shownFor = ms.join(',') + '|' + (market.value || 'um');
        check();
      }
      const j = st.job;
      if (!j) { job.replaceChildren(); return; }
      const running = !['done', 'error', 'cancelled'].includes(j.state);
      const what = `${j.kind === 'delete' ? 'Delete' : 'Fill'} ${j.tables.join(', ')} ${j.start} to ${j.end}${j.symbols.length ? ' for ' + j.symbols.join(', ') : ''}`;
      const files = j.files ? ` · files ${j.files_done.toLocaleString()} / ${j.files.toLocaleString()}${j.files_failed ? `, ${j.files_failed} failed` : ''}` : '';
      const del = j.kind === 'delete' ? ` · ${j.rows_deleted.toLocaleString()} rows deleted` : '';
      const eta = running && j.eta ? ` · ${dur(Math.max(0, j.eta - Date.now() / 1000))} left` : '';
      const state = j.state === 'listing' ? `listing Vision's files (${j.listed || 0} / ${j.to_list || 0})` : j.state === 'error' ? `error: ${j.error}` : j.state;
      job.replaceChildren(el('span', {}, `${what}: ${state}${del}${files}${eta}`), running ? el('span', {}, ' ', cancel) : '');
    };
    return box;
  };

  const coverage = () => {
    const sym = el('input', { value: cov?.symbol || 'BTCUSDT', 'data-testid': 'col-cov-symbol', style: { width: '120px' } });
    const src = el('select', { 'data-testid': 'col-cov-source' }, el('option', { value: 'binance' }, 'Binance'));
    const fillSources = () => {   // the sources that are on
      const on = Object.entries(info.plugins || {}).filter(([pid]) => ((info.settings?.plugins || {})[pid] || {}).enabled);
      const want = ['binance', ...on.map(([pid]) => pid)].join();
      if ([...src.options].map((o) => o.value).join() === want) return;
      const v = src.value;
      src.replaceChildren(el('option', { value: 'binance' }, 'Binance'), ...on.map(([pid, P]) => el('option', { value: pid }, P.name)));
      if (want.split(',').includes(v)) src.value = v;
    };
    src.fill = fillSources;
    const out = el('div', { 'data-testid': 'col-coverage' });
    const show = async () => {
      try {
        const c = cov = await api.coverage(src.value === 'hyperliquid' ? sym.value.trim() : sym.value.trim().toUpperCase(), 90, src.value);
        out.replaceChildren(
          el('div', { class: 'col-days' }, ...c.days.map((d) => el('span', { class: 'col-day', title: `${d.day}: ${d.bars} / 1440`, style: { opacity: String(0.25 + 0.75 * Math.min(1, d.bars / 1440)), background: d.bars >= 1440 ? 'var(--up, #089981)' : d.bars ? '#f0b90b' : 'var(--down, #f23645)' } }))),
          el('div', { class: 'help', 'data-testid': 'col-gaps' }, c.days.length ? (c.gaps.length ? `${c.gaps.length} day(s) with missing minutes: ${c.gaps.slice(-8).join(', ')}` : 'No gaps.') : 'No data for this symbol yet.'),
          c.days.length ? el('div', { class: 'help', 'data-testid': 'col-holes' },
            c.repairable ? `Gap repair: ${c.holes ? `${c.holes} hole(s), ${c.missing.toLocaleString()} minutes to fill` : 'nothing to fill'}` +
              (c.unfillable ? ` · ${c.unfillable.toLocaleString()} minutes the source does not have either (an outage, minutes without trades)` : '')
              : 'No gap repair for this source (market sessions).') : '',
          el('div', {},
            c.repairable && c.holes ? el('button', { class: 'btn small', 'data-testid': 'col-repair-now', onclick: async () => {
              try { await api.repair(c.source, c.symbol); toast(`Repairing ${c.symbol}: see the status above`, 'ok'); render(); } catch (e) { toast(e.message, 'error'); }
            } }, 'Repair') : '', ' ',
            c.gaps.length && c.source === 'binance' ? el('button', { class: 'btn small', 'data-testid': 'col-refetch', onclick: async () => {
              const r = await api.refetch(c.symbol, c.gaps[0], c.gaps.at(-1));
              toast(`${r.files} file(s) queued again`, 'ok');
            } }, 'Load Vision\'s files again') : ''));
      } catch (e) { out.textContent = e.message; }
    };
    const box = el('div', {}, el('h4', {}, 'Coverage'), el('div', {}, src, ' ', sym, ' ', el('button', { class: 'btn small', 'data-testid': 'col-cov-show', onclick: show }, 'Show')), out);
    box.fill = fillSources;
    return box;
  };

  async function render() {
    let st;
    try { st = await api.status(); } catch (e) { body.replaceChildren(el('div', { class: 'err-box' }, e.message)); return; }
    const s = st.settings;
    info = st;
    covBox.fill();
    rangeBox.fill(st);
    const running = s.enabled;
    form ||= settingsForm(s);
    plugBox ||= plugins(s, st.plugins || {});
    for (const [pid, line] of Object.entries(plugState)) line.textContent = plugLine((st.plugins || {})[pid], (st.repair || {})[pid]);
    const L = st.live, b = st.budget;
    body.replaceChildren(
      el('div', { class: 'col-head' },
        el('span', { class: `col-state col-${st.state.replace(/\s/g, '-')}`, 'data-testid': 'col-state' }, st.state),
        el('span', { class: 'help', 'data-testid': 'col-error' }, st.error || (st.source && /not registered/.test(st.source) ? `Data source: ${st.source}` : '')),
        el('span', { style: { flex: 1 } }),
        running ? el('button', { class: 'btn', 'data-testid': 'col-pause', onclick: async () => { await api.pause(); render(); } }, 'Pause')
          : el('button', { class: 'btn primary', 'data-testid': 'col-start', disabled: !st.terms, onclick: async () => { try { await api.start(); render(); } catch (e) { toast(e.message, 'error'); } } }, 'Start')),
      // where its data is: the sources it registered (the app reads them as PREFIX:SYMBOL), kept by the collector
      (st.sources || []).length ? el('div', { class: 'col-sources', 'data-testid': 'col-sources' },
        ...st.sources.map((x) => el('div', { class: 'col-source', 'data-testid': `col-source-${x.prefix}` },
          el('span', { class: 'ds-pfx' }, x.prefix),
          el('span', { class: 'help' }, `${x.bundled ? "the engine's bundled ClickHouse" : 'ClickHouse'} (${x.url.replace(/^https?:\/\//, '')}, db ${x.database}) · ${x.tables} tables${x.live ? ` · live: ${x.live}` : ''}${x.enabled ? '' : ' · disabled'}`)))) : '',
      // the terms box is kept across the 4 s refresh (its "I accept" box stays ticked)
      st.terms ? el('div', { class: 'help', 'data-testid': 'col-terms-ok' }, `Terms version ${st.terms.version} accepted ${fmtT(st.terms.at)}.`) : (termsBox ||= terms(st)),
      form,
      el('h4', {}, 'Other Sources'),
      el('div', { class: 'help' }, 'Exchanges and data vendors beyond Binance, collected while the collector runs (1m bars; 1h / 4h / 1D from them). Each in its own database with its own data source.'),
      plugBox,
      el('h4', {}, 'Backfill (Binance Vision)'),
      passBar(st.pass, st.listing),
      el('div', { class: 'col-stats', 'data-testid': 'col-jobs' },
        `Since the engine started: files ${st.files_done.toLocaleString()} / ${st.files_total.toLocaleString()}`, st.files_failed ? ` · ${st.files_failed} failed` : '', ` · ${mb(st.bytes)} downloaded · ${st.rows.toLocaleString()} rows`,
        st.current.length ? ` · now: ${st.current.join(', ')}` : '', st.catchup ? ` · REST catch-up ${st.catchup}` : '',
        ` · ${st.symbols.length} symbols`),
      el('div', { class: 'col-stats', 'data-testid': 'col-repair-state' },
        `Gap repair (${s.repair === 'manual' ? 'manual' : 'automatic'}): `, repairLine((st.repair || {}).binance) || (s.repair === 'manual' ? 'from Coverage → Repair' : 'after the backfill, every hour')),
      el('h4', {}, 'Live'),
      el('div', { class: 'col-stats', 'data-testid': 'col-live-stats' },
        `${L.connections} connection(s), ${L.streams} streams · ${L.messages.toLocaleString()} messages · last ${L.last_message ? ago(Math.round(Date.now() / 1000) - L.last_message) + ' ago' : '–'} · ${L.bars} bars, ${L.liqs} liquidations, ${(L.trades || 0).toLocaleString()} trades · ${L.reconnects} reconnects`),
      el('h4', {}, 'API Budget'),
      el('div', { class: 'col-stats', 'data-testid': 'col-budget' },
        `IP weight ${b.used} / ${b.limit} (the collector waits above ${Math.round(b.ceiling * 100)} %) · ${st.rest.calls} REST calls, ${st.rest.refused} waits`,
        b.backoff_until * 1000 > Date.now() ? ` · backing off until ${new Date(b.backoff_until * 1000).toLocaleTimeString()}` : ''),
      el('h4', {}, 'Tables'),
      el('table', { class: 'col-table', 'data-testid': 'col-overview' },
        el('tr', {}, ...['Table', 'Symbols', 'From', 'To', 'Lag', 'Rows', 'Disk'].map((h) => el('th', {}, h))),
        ...st.overview.filter((r) => !r.error).map((r) => el('tr', { 'data-table': r.table }, el('td', {}, r.table + (r.ours ? '' : ' (not ours)')), el('td', {}, r.symbols),
          el('td', {}, fmtT(r.first)), el('td', {}, fmtT(r.last)), el('td', {}, ago(r.lag)), el('td', {}, r.rows.toLocaleString()), el('td', {}, mb(r.bytes))))),
      covBox,
      rangeBox,
      st.errors.length ? el('details', {}, el('summary', {}, `Recent errors (${st.errors.length})`), el('ul', { 'data-testid': 'col-errors' }, ...st.errors.map((e) => el('li', {}, `${fmtT(e.at)} ${e.msg}`)))) : '');
  }
  const covBox = coverage();
  const rangeBox = rangeTool();
  let termsBox = null;
  render();
  // no refresh while something is typed or chosen in this panel (it would take the focus away)
  const busy = () => { const a = document.activeElement; return body.contains(a) && /^(INPUT|SELECT|TEXTAREA)$/.test(a.tagName); };
  // one refresh loop per panel: it ends when the panel is closed (signed out: setup.js) or made again (signed in again)
  const me = {};
  body._panel = me;
  timer = setInterval(() => { if (body._panel !== me || !document.body.contains(body)) { clearInterval(timer); return; } if (!busy()) render(); }, 4000);
}

