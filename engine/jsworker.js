// Indicator worker for server-side alert evaluation. One JSON request per stdin line, one JSON
// response per stdout line. Uses the exact same JS as the browser.
//
// Isolation layers for user code (custom indicators):
//  1. The whole indicator runtime is evaluated *inside* a fresh vm context per request; only strings
//     cross the boundary, so no host-realm object (and thus no host Function/process) is reachable.
//  2. vm timeout + microtaskMode 'afterEvaluate' bound sync loops and promise loops; wasm disabled.
//  3. The process runs with Node's permission model (fs read limited to code, no fs write, no child
//     processes, no worker threads; from Node 25 no network either) and an empty environment.
//  4. In Docker it runs in its own container without any network, read-only, as nobody, started per
//     connection by jsgate.js. Locally (jsrunner.py) it runs as nobody, in an empty network
//     namespace when possible, with a memory cap.
import fs from 'node:fs';
import path from 'node:path';
import readline from 'node:readline';
import vm from 'node:vm';
import { fileURLToPath } from 'node:url';
import { INDICATORS } from '../static/js/indicators.js';
import { smartFibSteps, snapTop, snapBottom } from '../static/js/smartfib.js';

const TIMEOUT_MS = 3000;
const here = path.dirname(fileURLToPath(import.meta.url));

// Classic-script bundle of indicators.js, the v5 / v6 format's compiler and runtime, script.js (imports/exports stripped)
function toClassic(src) {
  return src.replace(/^import .*$/gm, '').replace(/^export (?=(async )?function|const|let|class)/gm, '');
}
const bundleSrc =
  ['indicators.js', 'compat.js', 'compatrt.js', 'script.js']
    .map(f => toClassic(fs.readFileSync(path.join(here, '../static/js', f), 'utf8'))).join('\n') + '\n' +
  `globalThis.__run = function (code, barsJson, inputsJson, envJson) {
     const r = runScript(code, JSON.parse(barsJson), JSON.parse(inputsJson), undefined, JSON.parse(envJson));
     return JSON.stringify(r);
   };`;
const bundle = new vm.Script(bundleSrc, { filename: 'chartscript-runtime.js' });

function runCustom(code, bars, params, env) {
  // a null-prototype global: a {} of this realm would hand user code this process (globalThis.constructor.constructor)
  const ctx = vm.createContext(Object.create(null), {
    codeGeneration: { strings: true, wasm: false },
    microtaskMode: 'afterEvaluate',
  });
  bundle.runInContext(ctx, { timeout: TIMEOUT_MS });
  ctx.__code = String(code);
  ctx.__bars = JSON.stringify(bars);
  ctx.__inputs = JSON.stringify(params || {});
  ctx.__env = JSON.stringify(env || {});
  const out = vm.runInContext('__run(__code, __bars, __inputs, __env)', ctx, { timeout: TIMEOUT_MS, filename: 'custom.js' });
  if (typeof out !== 'string') throw new Error('invalid script result');
  return JSON.parse(out);
}

// A Smart Fib drawing's levels for its alerts (engine/alerts.py), with the chart's code: the top kept with the
// drawing (anchor {t, p, sec, dir}; drawings.js anchorOf), the higher timeframes, the user's horizontal lines.
// Returns {levels: [{r, price}], from: the bar time it was chosen on (levels count from it), dir}.
function smartFibLevels(req, bars, tz) {
  const a = req.anchor || {};
  const n = bars.length;
  if (n < 20 || a.t == null) return { levels: [], from: null };
  const t0 = a.t + tz;
  let lo = 0, hi = n - 1;
  if (bars[0].time > t0) return { levels: [], from: null };
  while (lo < hi) { const m = (lo + hi + 1) >> 1; if (bars[m].time <= t0) lo = m; else hi = m - 1; }
  let ti = lo, dir = a.dir || 'top';
  if (!a.sec) {   // never drawn with an anchor: as when it is placed
    dir = a.p < (bars[lo].high + bars[lo].low) / 2 ? 'bottom' : 'top';
    ti = dir === 'bottom' ? snapBottom(bars, lo) : snapTop(bars, lo);
  } else if ((req.tfSec || 0) < a.sec) {
    for (let j = lo; j < n && bars[j].time < t0 + a.sec; j++) if (dir === 'bottom' ? bars[j].low < bars[ti].low : bars[j].high > bars[ti].high) ti = j;
  }
  const htf = Object.entries(req.htf || {}).map(([tf, rows]) => ({ tf, bars: rows.map(r => ({ time: r[0] + tz, open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] })) }));
  const lines = (req.lines || []).filter(Number.isFinite);
  const steps = req.update === false ? smartFibSteps(bars, ti, dir, ti, htf, lines) : smartFibSteps(bars, ti, dir, null, htf, lines);
  const last = steps[steps.length - 1];
  if (!last?.r?.best) return { levels: [], from: null, dir };
  return { levels: last.r.best.levels.map(l => ({ r: l.r, price: l.price })), from: bars[req.update === false ? ti : last.from].time - tz, dir };
}

function handle(req) {
  const tz = req.tz || 0;
  // r[6]: taker buy volume (exchange klines only), for volume delta / CVD
  const bars = req.bars.map(r => ({ time: r[0] + tz, open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5], ...(r[6] != null ? { tbv: r[6] } : {}) }));
  // derivatives (engine/flow.py columns()): {field: values per bar} for the indicators with `data`
  for (const [k, vals] of Object.entries(req.flow || {})) {
    if (!/^[a-zA-Z]+$/.test(k) || !Array.isArray(vals)) continue;
    for (let i = 0; i < bars.length; i++) bars[i][k] = vals[i] ?? null;
  }
  if (req.kind === 'smartfib') return smartFibLevels(req, bars, tz);
  if (req.kind === 'custom') {
    const env = req.env || {};
    for (const [tf, rows] of Object.entries(env.htf || {})) {
      env.htf[tf] = rows.map(r => ({ time: r[0] + tz, open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] }));
    }
    const res = runCustom(req.code, bars, req.params, env);
    if (res.requests && res.requests.length) return { requests: res.requests, plots: {}, shapes: [] };
    const plots = {};
    for (const p of res.plots) plots[p.k] = p.data;
    for (const s of res.shapes) plots[s.k] = s.data.map(v => (v ? 1 : 0));
    return { plots, shapes: res.shapes.map(s => s.k), meta: res.meta };
  }
  const def = INDICATORS[req.type];
  if (!def) throw new Error('unknown indicator ' + req.type);
  const params = {};
  for (const p of def.params) params[p.k] = req.params?.[p.k] ?? p.d;
  // higher timeframes' bars for the indicators that use them (Auto Smart Fib): {tf: rows}
  const htf = Object.entries(req.htf || {}).map(([tf, rows]) => ({ tf, bars: rows.map(r => ({ time: r[0] + tz, open: r[1], high: r[2], low: r[3], close: r[4], volume: r[5] })) }));
  // another indicator's plot as the source (roadmap 30: engine/alerts.py computes it first, on the same bars)
  if (Array.isArray(req.source) && typeof params.source === 'string' && params.source.startsWith('ind:')) bars.src = { [params.source]: req.source };
  const plots = def.calc(bars, params, { htf });
  delete plots._up;
  return { plots, shapes: [] };
}

const rl = readline.createInterface({ input: process.stdin });
rl.on('line', line => {
  let id = null;
  try {
    const req = JSON.parse(line);
    id = req.id;
    process.stdout.write(JSON.stringify({ id, ok: true, ...handle(req) }) + '\n');
  } catch (e) {
    process.stdout.write(JSON.stringify({ id, ok: false, error: String((e && e.message) || e).slice(0, 500) }) + '\n');
  }
});
