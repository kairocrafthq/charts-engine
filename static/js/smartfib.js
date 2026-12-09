// Smart Fib: Fibonacci retracements from a known top (or bottom) with the other end found from the price action.
// Used by the "Smart Fib Retracement" drawing (drawings.js: one click on the top) and the "Auto Smart Fib" indicator
// (indicators.js: the highest high of the lookback). docs/SMARTFIB.md.
//
// No look-ahead: a result "at bar e" uses the bars up to e only (`upto`); the drawing shows the steps from the top on
// (smartFibSteps), the indicator the fib known at every bar (smartFibSeries), so nothing repaints.
//
// 1. Candidates: the starts of the leg into the top: going back from the top, every swing low that is the lowest
//    low between itself and the top (a new low of the leg), at least MIN_LEG ATRs below the top, prices at least
//    half an ATR apart; past the chart's window (or its loaded history) the higher timeframes' bars continue the
//    search. The nearest ones, the chart's lowest and the lowest, MAX_CAND at most; minor swing lows that fit better.
// 2. Evidence known at the top: past support / resistance (swing highs / lows before the top on the higher
//    timeframes and the chart) on the candidate's levels 0.236 … 0.786, corrected for chance (`past`).
//    Evidence after it: the reactions so far (swing highs / lows after the top, weighted by their move and decaying
//    with time) on the levels, corrected for chance (`react`, null until 2 reactions).
// 3. Score: the fit the reactions are expected to show: a prior learned from the hindsight choice (PRIOR: past S/R,
//    a nearer, smaller leg, not a minor low, not an HTF start), replaced by `react` as the reactions build up.
// 4. Zones: where levels of different candidates lie within the tolerance of each other (two or more candidates),
//    weighted by the candidates' scores: the strongest areas whichever start is right.

export const LEVELS = [0, 0.236, 0.382, 0.5, 0.618, 0.786, 1, 1.272, 1.618];
const MIN_LEG = 3;        // ATRs from the candidate's low to the top
const MAX_CAND = 6;
const MAX_FIT = 3;       // minor swing lows of the leg that fit better than its starts
const REACT_BARS = 200;   // reactions after the top that are scored
const DECAY_BARS = 60;    // a reaction's weight decays by e every 60 bars after the top (the first swings matter most)
const HTF_DECAY = 60;     // the same going back from the top on a higher timeframe (its bars)
const LOOKBACK = 600;     // bars before the top searched for candidates
const STABLE = REACT_BARS + 15;   // bars after the top past which the result no longer changes
const HTF_LOOKBACK = 300; // bars of each higher timeframe searched back past the chart's window
const SR_BARS = 300;      // bars of each higher timeframe before the top whose swings are past support / resistance
// calibration knobs (the no-look-ahead choice tuned against the hindsight choice: docs/SMARTFIB.md)
export const PRIOR = { c: 17.7, past: 0.16, pastNull: -2.7, logLeg: -2.1, eff: -0.5, minor: -6.2, htf: -1.5, rank: -1.0, k: 2 };
export const TUNE = { srTol: 3, chartSR: 1, chartStrength: 5, htfW: 2, htfStrength: 2, srMin: 3, useSR: true, srShrink: 10, srCluster: 0, srSingle: 1, srAll: false, userW: 3,
  guideW: 0, pfStrength: 5, pfBack: 200, pfMinReact: 40, backTol: 1, backHtf: 1, evBack: false, back: false };
const TOL_ATR = 0.25;     // a reaction "at" a level: within 0.25 of the typical ATR before the top (≥ 0.1 % of the price)

function atrAt(bars, i, n = 14) {
  let s = 0, k = 0;
  for (let j = Math.max(1, i - n + 1); j <= i; j++) {
    const b = bars[j], p = bars[j - 1];
    s += Math.max(b.high - b.low, Math.abs(b.high - p.close), Math.abs(b.low - p.close)); k++;
  }
  return k ? s / k : 0;
}

// pivots: only bars before `n` (the bars known at the evaluation bar n − 1) are looked at
const isLow = (bars, i, s, n = bars.length) => { if (i + s >= n) return false; for (let j = Math.max(0, i - s); j <= i + s; j++) if (j !== i && (bars[j].low < bars[i].low || (j < i && bars[j].low === bars[i].low))) return false; return true; };
const isHigh = (bars, i, s, n = bars.length) => { if (i + s >= n) return false; for (let j = Math.max(0, i - s); j <= i + s; j++) if (j !== i && (bars[j].high > bars[i].high || (j < i && bars[j].high === bars[i].high))) return false; return true; };

/** The bar with the highest high within ±w bars of i (the top a click near it means). */
export function snapTop(bars, i, w = 3) {
  let best = Math.max(0, Math.min(bars.length - 1, i));
  for (let j = Math.max(0, i - w); j <= Math.min(bars.length - 1, i + w); j++) if (bars[j].high > bars[best].high) best = j;
  return best;
}
export function snapBottom(bars, i, w = 3) {
  let best = Math.max(0, Math.min(bars.length - 1, i));
  for (let j = Math.max(0, i - w); j <= Math.min(bars.length - 1, i + w); j++) if (bars[j].low < bars[best].low) best = j;
  return best;
}

// mirrored bars: a bottom anchor is a top of the negated prices
const mirror = (bars) => bars.map(b => ({ time: b.time, open: -b.open, high: -b.low, low: -b.high, close: -b.close, volume: b.volume }));
const mirrorCache = new WeakMap();
const mirrored = (bars) => { let m = mirrorCache.get(bars); if (!m) { m = mirror(bars); mirrorCache.set(bars, m); } return m; };

/**
 * bars: chart bars; anchor: index of the top (dir 'top') or bottom (dir 'bottom'), snapped to the extreme nearby.
 * Returns { dir, anchor: {i, price}, atr, tol, candidates: [{i, price, legAtr, eff, score, hits, n, levels: [{r, price,
 * hits}]}] (best first), best, zones: [{lo, hi, mid, weight, count, labels}], reactions: [{i, price, w, kind}] }.
 */
export function smartFib(bars, anchorIdx, dir = 'top', upto = null, htf = [], lines = []) {
  if (!bars || bars.length < 20) return null;
  const b = dir === 'bottom' ? mirror(bars) : bars;
  const ti = dir === 'bottom' ? snapBottom(bars, anchorIdx) : snapTop(bars, anchorIdx);
  return core(b, ti, dir, upto == null ? bars.length : Math.min(bars.length, upto + 1), prepHtf(htf, dir), false, prepLines(lines, dir));
}

/** The higher timeframes searched back for leg starts past the chart's window: the first two at least 4× the chart's. */
export const HTF_STEPS = [['15m', 900], ['1h', 3600], ['4h', 14400], ['1D', 86400], ['1W', 604800]];
export function htfFor(sec) { return HTF_STEPS.filter(([, s]) => s >= 4 * sec).slice(0, 2).map(([tf]) => tf); }
// the user's horizontal lines (prices) as the engine sees them (negated for a bottom), sorted
const prepLines = (lines, dir) => (lines || []).filter(Number.isFinite).map(p => (dir === 'bottom' ? -p : p)).sort((x, y) => x - y);
// [{tf, bars}] → [{tf, sec, bars}] (mirrored for a bottom), ascending timeframe
function prepHtf(htf, dir) {
  return (htf || []).filter(h => h && h.bars && h.bars.length).map(h => ({ tf: h.tf, sec: (HTF_STEPS.find(x => x[0] === h.tf) || [0, h.sec])[1], bars: dir === 'bottom' ? mirrored(h.bars) : h.bars }))
    .filter(h => h.sec).sort((x, y) => x.sec - y.sec);
}

/**
 * No look-ahead: the Smart Fib of the top `ti` as it was known at each bar from the top on (only the bars up to that
 * bar used). Returns [{ from, r }]: the result from bar `from` until the next step (a step where the best start
 * changes; `r` the latest result of that step); the last one is the current state (bars up to `upto`, default the last bar).
 * Nothing changes after STABLE bars past the top (the reactions window and their moves are complete).
 */
export function smartFibSteps(bars, ti, dir = 'top', upto = null, htf = [], lines = []) {
  if (!bars || bars.length < 20 || ti < 0) return [];
  const b = dir === 'bottom' ? mirror(bars) : bars;
  const H = prepHtf(htf, dir), L = prepLines(lines, dir);
  const last = upto == null ? bars.length - 1 : Math.min(bars.length - 1, upto);
  const steps = [];
  let sig = null;
  for (let e = ti; e <= last; e++) {
    if (e > ti + STABLE) break;
    const r = core(b, ti, dir, e + 1, H, false, L);
    const s = r.best ? `${r.best.t}|${r.best.price}` : '-';
    if (s !== sig) { steps.push({ from: e, r }); sig = s; } else steps[steps.length - 1].r = r;
  }
  return steps;
}

// What depends on the top only (not on the bars after it): the ATRs, the leg-start candidates and the past
// support / resistance. Cached per bars array and top (the no-look-ahead loops call core() for every bar after a top).
const preCache = new WeakMap();
function prepare(b, ti, n, htf, lite = false, lines = []) {
  let m = preCache.get(b);
  if (!m) { m = new Map(); preCache.set(b, m); }
  const key = `${ti}|${lite ? 'l' : ''}|${lines.join(',')}|${htf.map(h => `${h.tf}:${h.bars.length}`).join(',')}`;
  let pre = m.get(key);
  if (pre) return pre;
  if (m.size > 2000) m.clear();
  const top = b[ti].high;
  const atr = atrAt(b, ti) || Math.abs(top) * 0.01;
  // the tolerance from the median ATR of the 100 bars before the top (the top's own bars are often a spike)
  const atrs = [];
  for (let i = Math.max(15, ti - 100); i <= ti; i++) atrs.push(atrAt(b, i));
  atrs.sort((x, y) => x - y);
  const typical = atrs.length ? atrs[atrs.length >> 1] : atr;
  const tol = Math.max(TOL_ATR * typical, Math.abs(top) * 0.001);

  // 1. candidates: new lows of the leg going back from the top. Chart bars first, then (older than the chart's search
  // window or its history) the higher timeframes' bars: the leg may start before the loaded history. Only HTF bars
  // closed before the first chart bar searched are used.
  const cands = [];
  let runMin = Infinity;
  const i0 = Math.max(1, ti - LOOKBACK);
  for (let i = ti - 1; i >= i0; i--) {
    if (b[i].low < runMin) {
      runMin = b[i].low;
      // (a start in the top's last 2 bars would need bars after the top to confirm: none)
      if (i <= ti - 3 && top - runMin >= MIN_LEG * typical && isLow(b, i, 3)) cands.push({ i, t: b[i].time, low: b[i].low });
    }
  }
  let edge = b[i0].time;   // HTF bars must close at or before this time
  for (const h of htf) {
    const hb = h.bars;
    let k = hb.length - 1;
    while (k >= 0 && hb[k].time + h.sec > edge) k--;
    const kEnd = k;
    for (let c = 0; k >= 2 && c < HTF_LOOKBACK; k--, c++) {
      if (hb[k].low < runMin) {
        runMin = hb[k].low;
        if (top - runMin >= MIN_LEG * typical && isLow(hb, k, 2, kEnd + 1)) cands.push({ i: null, t: hb[k].time, low: hb[k].low, tf: h.tf, h, k });
      }
    }
    if (k >= 0 && k < kEnd) edge = hb[k + 1].time;
  }
  // distinct prices (keep the earlier, lower one of two close lows); the nearest ones, the chart's lowest and the lowest
  const distinct = [];
  for (const c of cands) {
    const last = distinct[distinct.length - 1];
    if (last != null && Math.abs(last.low - c.low) < 0.5 * typical) distinct[distinct.length - 1] = c; else distinct.push(c);
  }
  const chartDistinct = distinct.filter(c => c.i != null);
  const pick = distinct.slice(0, MAX_CAND - 2);
  for (const c of [chartDistinct[chartDistinct.length - 1], distinct[distinct.length - 1]]) if (c && !pick.includes(c)) pick.push(c);
  // the minor lows are searched from the chart's oldest leg start on
  const minorFrom = chartDistinct.length ? chartDistinct[chartDistinct.length - 1].i + 1 : i0;

  // 2a. past support / resistance: swing highs and lows before the top on the higher timeframes (2 bars each side;
  // closed before the top's bar) and on the chart (5 bars each side, the chart's search window), weighted by the
  // timeframe (chart 1, the higher ones 2, 3) and by the move away from them (in that timeframe's typical ATR, 1 … 3)
  const sr = [];
  const pivots = (bars, from, to, s, w, unit, tf) => {
    for (let i = Math.max(s, from); i <= to - s; i++) {
      const lo = isLow(bars, i, s, to + 1), hi = isHigh(bars, i, s, to + 1);
      if (!lo && !hi) continue;
      let away = 0;
      for (let j = i + 1; j <= Math.min(to, i + 4 * s); j++) away = Math.max(away, lo ? bars[j].high - bars[i].low : bars[i].high - bars[j].low);
      const size = Math.min(away / unit, 3);
      if (size >= 1) sr.push({ price: lo ? bars[i].low : bars[i].high, w: w * size, kind: lo ? 'low' : 'high', tf, t: bars[i].time });
    }
  };
  // (lite: a proven fib's hindsight fit needs no past support / resistance)
  if (TUNE.chartSR && !lite) pivots(b, i0, ti - 1, TUNE.chartStrength, TUNE.chartSR, typical, null);
  if (TUNE.useSR) htf.forEach((h, hi) => {
    const hb = h.bars;
    let to = hb.length - 1;
    while (to >= 0 && hb[to].time + h.sec > b[ti].time) to--;
    if (to < 10) return;
    const ha = [];
    for (let i = Math.max(15, to - 100); i <= to; i++) ha.push(atrAt(hb, i));
    ha.sort((x, y) => x - y);
    pivots(hb, Math.max(0, to - SR_BARS), to, TUNE.htfStrength, TUNE.htfW + hi, ha[ha.length >> 1] || typical, h.tf);
  });
  // horizontal levels, as one draws them with horizontal rays (TUNE.srCluster): the swings clustered by price (a level
  // at most 2 × srCluster tolerances wide); a level touched twice or more keeps its swings' weight, a single swing
  // TUNE.srSingle of it
  if (TUNE.srCluster && sr.length) {
    const ps = sr.slice().sort((x, y) => x.price - y.price);
    const lv = [];
    let cur = null;
    for (const x of ps) {
      if (cur && x.price - cur.lo <= 2 * TUNE.srCluster * tol) cur.items.push(x); else { cur = { lo: x.price, items: [x] }; lv.push(cur); }
    }
    sr.length = 0;
    for (const c of lv) {
      const w = c.items.reduce((a, x) => a + x.w, 0);
      sr.push({ price: c.items.reduce((a, x) => a + x.price * x.w, 0) / w, w: c.items.length >= 2 ? w : w * TUNE.srSingle, kind: 'level', touches: c.items.length });
    }
  }
  // the user's own horizontal lines / rays (opts.lines, prices as in b): support / resistance of weight TUNE.userW
  for (const p of lines) sr.push({ price: p, w: TUNE.userW, kind: 'user', touches: 0 });
  // 2b. (TUNE.guideW; off: calibrated without gain) proven fibs of the higher timeframes (provenFibs: legs before the top whose reactions, all before the top,
  // fit their levels): their levels other than the leg's two ends as support / resistance, weighted by the fit
  if (TUNE.guideW) htf.forEach((h) => {
    let to = h.bars.length - 1;
    while (to >= 0 && h.bars[to].time + h.sec > b[ti].time) to--;
    for (const f of provenFibs(h.bars, to)) {
      for (const l of f.levels) if (l.r !== 0 && l.r !== 1) sr.push({ price: l.price, w: TUNE.guideW * f.react / 100 * (1 + Math.min(l.hits, 3)), kind: 'guide', tf: h.tf, t: f.t, r: l.r });
    }
  });
  // 2c. backward reactions (TUNE.back; off: calibrated without gain, docs/SMARTFIB.md): the forward fit mirrored in
  // time. The swing highs / lows of the chart's window before the top (3 bars each side; a start counts those inside
  // its leg only) weighted like the reactions after it (the move away from them, in typical ATRs, 1 … 4;
  // time decay going back from the top), and those of the higher timeframes before the top (2 bars each side,
  // TUNE.backHtf × the same, decaying per HTF_DECAY bars of that timeframe). All known at the top.
  const backR = [];
  if (!lite && TUNE.back) {
    for (let k = ti - 4; k >= Math.max(3, i0); k--) {
      const lo = isLow(b, k, 3), hi = isHigh(b, k, 3);
      if (!lo && !hi) continue;
      let away = 0;
      for (let j = k + 1; j <= Math.min(ti, k + 14); j++) away = Math.max(away, lo ? b[j].high - b[k].low : b[k].high - b[j].low);
      const size = Math.min(Math.floor(away / typical * 4) / 4, 4);
      if (size < 1) continue;
      backR.push({ price: lo ? b[k].low : b[k].high, w: size * Math.exp(-(ti - k) / DECAY_BARS), t0: b[k].time, t1: b[k].time + 1, kind: lo ? 'low' : 'high', tf: null });
    }
    if (TUNE.backHtf) for (const h of htf) {
      const hb = h.bars;
      let to = hb.length - 1;
      while (to >= 0 && hb[to].time + h.sec > b[ti].time) to--;
      for (let k = to - 2; k >= Math.max(2, to - 2 * HTF_DECAY); k--) {
        const lo = isLow(hb, k, 2, to + 1), hi = isHigh(hb, k, 2, to + 1);
        if (!lo && !hi) continue;
        let away = 0;
        for (let j = k + 1; j <= Math.min(to, k + 6); j++) away = Math.max(away, lo ? hb[j].high - hb[k].low : hb[k].high - hb[j].low);
        const size = Math.min(away / typical, 4);
        if (size < 1) continue;
        backR.push({ price: lo ? hb[k].low : hb[k].high, w: TUNE.backHtf * size * Math.exp(-(to - k) / HTF_DECAY), t0: hb[k].time, t1: hb[k].time + h.sec, kind: lo ? 'low' : 'high', tf: h.tf });
      }
    }
  }
  // the minor swing lows tried (2 bars each side, inside the leg, not at a leg start)
  const lowest = pick.length ? Math.min(...pick.map(c => c.low)) : Infinity;
  const minors = [];
  for (let i = minorFrom; i < ti - 2; i++) {
    const low = b[i].low;
    if (low < lowest - tol || top - low < MIN_LEG * typical || !isLow(b, i, 2)) continue;
    if (pick.some(c => Math.abs(c.low - low) <= tol)) continue;
    minors.push(i);
  }
  pre = { top, atr, typical, tol, i0, pick, minors, sr, backR, lines, pastMemo: new Map(), backMemo: new Map() };
  m.set(key, pre);
  return pre;
}

// b: bars (mirrored for a bottom); ti: the top; n: the bars known (indices < n)
function core(b, ti, dir, n, htf = [], lite = false, lines = []) {
  const pre = prepare(b, ti, n, htf, lite, lines);
  const { top, atr, typical, tol, i0, pick, sr, pastMemo, backR, backMemo } = pre;
  const sign = dir === 'bottom' ? -1 : 1;
  const out = (p) => sign * p;
  if (!pick.length) return { dir, anchor: { i: ti, price: out(top) }, atr, tol, candidates: [], best: null, zones: [], reactions: [], sr: [] };

  // 2. reactions after the top: swing highs / lows (3 bars each side) of the next REACT_BARS bars, weighted by the
  // move away from them in typical ATRs (capped at 4; under 1 ignored) and by their distance from the top in time
  const reactions = [];
  const end = Math.min(n, ti + 1 + REACT_BARS);
  for (let k = ti + 1; k < end - 3; k++) {
    const lo = isLow(b, k, 3, n), hi = isHigh(b, k, 3, n);
    if (!lo && !hi) continue;
    let away = 0;
    for (let j = k + 1; j < Math.min(n, k + 15); j++) away = Math.max(away, lo ? b[j].high - b[k].low : b[k].high - b[j].low);
    const size = Math.min(Math.floor(away / typical * 4) / 4, 4);   // in quarter ATRs (fewer recomputations)
    if (size < 1) continue;
    const w = size * Math.exp(-(k - ti) / DECAY_BARS);
    reactions.push({ i: k, price: lo ? b[k].low : b[k].high, w, kind: lo ? 'low' : 'high' });
  }
  // the same reactions as the previous call for this top: the same result
  const rKey = reactions.map(r => `${r.i}:${r.w}`).join(',');
  if (pre.last && pre.last.key === rKey) return pre.last.r;
  const totalW = reactions.reduce((s, r) => s + r.w, 0);
  const rLo = Math.min(...reactions.map(r => r.price)), rHi = Math.max(...reactions.map(r => r.price));

  // the fit of the retracement from `low` to the top: the chance-corrected share of the reactions at its levels
  const fit = (low, t = null) => {
    const range = top - low;
    const levels = LEVELS.map(r => ({ r, price: top - range * r, hits: 0, sr: 0 }));
    let hitW = 0, hits = 0;
    for (const re of reactions) {
      let near = null, d = Infinity;
      for (const lv of levels) { const x = Math.abs(re.price - lv.price); if (x < d) { d = x; near = lv; } }
      if (d <= tol) { hitW += re.w; hits++; near.hits++; }
    }
    // chance level: the share of the reactions' price span covered by the levels' tolerance bands
    let p0 = 0;
    if (rHi > rLo) {
      let cov = 0;
      for (const lv of levels) cov += Math.max(0, Math.min(rHi, lv.price + tol) - Math.max(rLo, lv.price - tol));
      p0 = Math.min(0.95, cov / (rHi - rLo + 2 * tol));
    }
    const share = totalW ? hitW / totalW : 0;
    const react = reactions.length >= 2 ? Math.max(0, Math.round((share - p0) / (1 - p0) * 100)) : null;
    // the past support / resistance inside the leg (its own low and the top left out) on the levels 0.236 … 0.786,
    // corrected for chance the same way: known at the top, no look-ahead
    let P = pastMemo.get(low);
    if (!P) {
      // srAll: the extensions too (0.236 … 1.618 but the leg's two ends), over the span down to the 1.618
      const inner = levels.filter(l => (TUNE.srAll ? l.r !== 0 && l.r !== 1 : l.r > 0 && l.r < 1));
      const spanLo = TUNE.srAll ? top - range * 1.618 - tol : low + tol, spanHi = top - tol;
      const counts = {};
      let srW = 0, srHitW = 0, srN = 0;
      for (const x of sr) {
        if (x.price <= spanLo || x.price >= spanHi || Math.abs(x.price - low) <= tol) continue;
        srW += x.w; srN++;
        let near = null, d = Infinity;
        for (const lv of inner) { const q = Math.abs(x.price - lv.price); if (q < d) { d = q; near = lv; } }
        if (d <= TUNE.srTol * tol) { srHitW += x.w; counts[near.r] = (counts[near.r] || 0) + 1; }
      }
      let past = null;
      if (TUNE.useSR && srN >= TUNE.srMin && spanHi - spanLo > 0) {
        let cov = 0;
        for (const lv of inner) cov += Math.max(0, Math.min(spanHi, lv.price + TUNE.srTol * tol) - Math.max(spanLo, lv.price - TUNE.srTol * tol));
        const q0 = Math.min(0.95, Math.max(0, cov / (spanHi - spanLo)));
        // the excess over chance, shrunk toward 0 when there is little support / resistance in the leg
        past = Math.max(0, Math.round((srHitW - q0 * srW) / ((1 - q0) * (srW + TUNE.srShrink)) * 100));
      }
      P = { past, counts };
      pastMemo.set(low, P);
    }
    const past = P.past;
    // the backward fit: the swings before the top on the levels (the start's own swing left out), as the forward one
    const bk = `${low}|${t}`;
    let back = backMemo.get(bk);
    if (back === undefined) {
      // only the swings inside the leg (after its start, before the top): the leg's own pullbacks and rallies
      let w = 0, hw = 0, cnt = 0, lo = Infinity, hi = -Infinity;
      const btol = TUNE.backTol * tol;
      for (const x of backR) {
        if (t != null && x.t0 <= t) continue;
        w += x.w; cnt++; lo = Math.min(lo, x.price); hi = Math.max(hi, x.price);
        let d = Infinity;
        for (const lv of levels) d = Math.min(d, Math.abs(x.price - lv.price));
        if (d <= btol) hw += x.w;
      }
      back = null;
      if (cnt >= 2 && w > 0) {
        let q0 = 0;
        if (hi > lo) {
          let cov = 0;
          for (const lv of levels) cov += Math.max(0, Math.min(hi, lv.price + btol) - Math.max(lo, lv.price - btol));
          q0 = Math.min(0.95, cov / (hi - lo + 2 * btol));
        }
        back = Math.max(0, Math.round((hw / w - q0) / (1 - q0) * 100));
      }
      backMemo.set(bk, back);
    }
    for (const lv of levels) lv.sr = P.counts[lv.r] || 0;
    // both: the reactions weigh more the more of them there are
    const prev = TUNE.evBack ? back : past;   // the evidence known at the top
    const wr = react == null ? 0 : prev == null ? 1 : totalW / (totalW + 2);
    const ev = react == null && prev == null ? null : Math.round(wr * (react ?? 0) + (1 - wr) * (prev ?? 0));
    // the user's horizontal lines on the levels (each line counted once, within 1.5 tolerances): how one picks the
    // fib by hand, moving its 1 until the levels meet the lines one drew
    let user = null;
    if (lines.length) {
      user = 0;
      for (const p of lines) {
        let near = null, d = Infinity;
        for (const lv of levels) { const q = Math.abs(p - lv.price); if (q < d) { d = q; near = lv; } }
        if (d <= 1.5 * tol) { user++; near.user = (near.user || 0) + 1; }
      }
    }
    return { ev, react, past, back, user, hits, levels, totalW };
  };
  const make = (c, kind) => {
    const f = fit(c.low, c.t);
    // the leg's efficiency (net move / path) as the structural tie-break; an HTF start: its HTF closes up to the
    // chart's search window, then the chart's
    let path = 0, from = c.i, c0;
    if (c.i == null) {
      const hb = c.h.bars;
      c0 = hb[c.k].close;
      let k = c.k;
      for (; k + 1 < hb.length && hb[k + 1].time + c.h.sec <= b[i0].time; k++) path += Math.abs(hb[k + 1].close - hb[k].close);
      path += Math.abs(b[i0].close - hb[k].close);
      from = i0;
    } else c0 = b[c.i].close;
    for (let j = from + 1; j <= ti; j++) path += Math.abs(b[j].close - b[j - 1].close);
    const eff = path ? Math.max(0, Math.min(1, (b[ti].close - c0) / path)) : 0;
    return { i: c.i, t: c.t, tf: c.tf || null, kind, price: out(c.low), legAtr: (top - c.low) / typical, eff, ev: f.ev, react: f.react, past: f.past, back: f.back, user: f.user, hits: f.hits, n: reactions.length,
      levels: f.levels.map(l => ({ r: l.r, price: out(l.price), hits: l.hits, sr: l.sr, user: l.user || 0 })) };
  };
  const candidates = pick.map(c => make(c, 'swing'));

  // minor swing lows inside the leg (2 bars each side, not new lows of the leg) whose fib fits the reactions better
  // than every leg start: what one tries when moving the fib's 1 by hand from low to low. Only swing lows are tried
  // (a fib anchored to an arbitrary price would fit a few reactions by chance).
  // (with the user's lines: also those on which more of the lines fall than on every leg start's levels)
  const byUser = lines.length >= 2;
  if (reactions.length >= 3 || sr.length >= 5 || byUser) {
    const swingBest = Math.max(...candidates.map(c => c.ev ?? 0));
    const userBest = Math.max(...candidates.map(c => c.user ?? 0));
    const minors = [];
    for (const i of pre.minors) {
      const low = b[i].low;
      const f = fit(low, b[i].time);
      const u = byUser && f.user >= 2 && f.user > userBest;
      if (u || (f.ev ?? 0) >= swingBest + 10) minors.push([i, low, f.ev ?? 0, u ? f.user : 0]);
    }
    minors.sort((x, y) => y[3] - x[3] || y[2] - x[2] || x[1] - y[1]);
    const chosen = [];
    for (const [i, low] of minors) {
      if (chosen.length >= MAX_FIT) break;
      if (chosen.some(x => Math.abs(x - low) <= 2 * tol)) continue;
      chosen.push(low);
      candidates.push(make({ i, t: b[i].time, low }, 'minor'));
    }
  }
  // the score: the fit the reactions are expected to show. Before them, the prior: learned from the hindsight choice
  // (the start the reactions of the next 200 bars fit best) over many tops (docs/SMARTFIB.md, Calibration): past
  // support / resistance on the levels, a nearer, smaller, cleaner leg. The reactions so far replace it gradually.
  let rank = 0;
  for (const c of candidates) {
    const P = PRIOR;
    c.prior = P.c + P.past * (c.past ?? 0) + P.pastNull * (c.past == null ? 1 : 0) + P.logLeg * Math.log(Math.max(c.legAtr, 1)) + P.eff * c.eff
      + P.minor * (c.kind === 'minor' ? 1 : 0) + P.htf * (c.tf ? 1 : 0) + P.rank * (c.kind === 'swing' ? rank++ : 0);
    const wr = c.react == null ? 0 : totalW / (totalW + PRIOR.k);
    c.value = wr * (c.react ?? 0) + (1 - wr) * c.prior;
    c.score = Math.max(0, Math.round(c.value));
  }
  // the user's lines first when there are two or more: the fib on most of them, then the score
  candidates.sort((x, y) => (byUser ? (y.user ?? 0) - (x.user ?? 0) : 0) || y.value - x.value);

  // 3. confluence zones of the levels 0.236 … 1 of all candidates
  const pts = [];
  candidates.forEach((c, ci) => c.levels.forEach(l => { if (l.r > 0 && l.r <= 1) pts.push({ p: sign * l.price, ci, r: l.r, w: 1 + (c.score ?? 0) / 50 }); }));
  pts.sort((x, y) => x.p - y.p);
  const zones = [];
  let cur = null;
  for (const x of pts) {
    // a zone is at most two tolerances wide
    if (cur && x.p - cur.lo <= 2 * tol) { cur.hi = x.p; cur.items.push(x); } else { if (cur) zones.push(cur); cur = { lo: x.p, hi: x.p, items: [x] }; }
  }
  if (cur) zones.push(cur);
  const zs = zones.map(z => {
    const cs = new Set(z.items.map(x => x.ci));
    return { lo: out(sign > 0 ? z.lo : z.hi), hi: out(sign > 0 ? z.hi : z.lo), mid: out((z.lo + z.hi) / 2), count: cs.size,
      weight: z.items.reduce((s, x) => s + x.w, 0), labels: z.items.map(x => `#${x.ci + 1} ${x.r}`) };
  }).filter(z => z.count >= 2).sort((a, c) => c.weight - a.weight);

  const result = { dir, anchor: { i: ti, price: out(top) }, atr: typical, tol, candidates, best: candidates[0] || null, zones: zs,
    reactions: reactions.map(r => ({ ...r, price: out(r.price) })), sr: sr.map(x => ({ ...x, price: out(x.price), kind: sign > 0 ? x.kind : x.kind === 'low' ? 'high' : 'low' })),
    fitOf: (price) => { const f = fit(sign * price); return { score: f.ev, react: f.react, past: f.past, hits: f.hits }; } };   // any start price
  pre.last = { key: rKey, r: result };
  return result;
}

// ---------------------------------------------------------------------------- proven fibs and fib guides
// Looking back, Smart Fib can fit a leg with hindsight that is all in the past: for a swing top (or bottom) before bar
// `last`, its reactions up to `last` are known. The legs whose reactions fit their levels well are "proven fibs";
// their levels extended to the right are the fib guides. No look-ahead: only bars up to `last` are used.
const finalCache = new WeakMap();   // bars → pivot and checkpoint → its proven fib
const PF_CHECKPOINTS = [0, 10, 30, 80];

/**
 * The proven fibs of `hb` known at bar `last`: for every swing high and low (TUNE.pfStrength bars each side) of the
 * TUNE.pfBack bars before it, the start whose levels its reactions (up to `last`) fit best, kept when that fit is at
 * least TUNE.pfMinReact with 3 reactions on the levels. Returns [{dir, i, t, top, start, react, hits, levels}]
 * (prices as in `hb`), the newest first.
 */
export function provenFibs(hb, last, opt = {}) {
  const S = opt.strength ?? TUNE.pfStrength, back = opt.back ?? TUNE.pfBack, minReact = opt.minReact ?? TUNE.pfMinReact;
  const res = [];
  if (!hb || last < 40) return res;
  let fc = finalCache.get(hb);
  if (!fc) { fc = new Map(); finalCache.set(hb, fc); }
  // pivots of the whole array: a pivot at i only looks at bars up to i + S ≤ last, the same with or without later bars
  const pk = `piv|${S}`;
  let piv = fc.get(pk);
  if (!piv) { piv = hb.map((_, i) => (isHigh(hb, i, S) ? 1 : 0) | (isLow(hb, i, S) ? 2 : 0)); fc.set(pk, piv); }
  for (let i = last - S; i >= Math.max(S + 15, last - back); i--) {
    if (!piv[i]) continue;
    for (const dir of ['top', 'bottom']) {
      if (!(piv[i] & (dir === 'top' ? 1 : 2))) continue;
      // recomputed at checkpoints only (S + 0, 10, 30, 80 bars and the end of the reactions window after the pivot); between
      // them the last checkpoint's fit is used: older information, never later bars
      const age = last - i - S;
      let cp = age >= STABLE - S ? STABLE - S : 0;
      if (!cp) for (const c of PF_CHECKPOINTS) if (c <= age) cp = c;
      const key = `${dir}|${i}|${minReact}|${S}|${cp}`;
      let f = fc.get(key);
      if (f === undefined) {
        const n = Math.min(last, i + S + cp) + 1;
        const r = core(dir === 'bottom' ? mirrored(hb) : hb, i, dir, n, [], true);
        let best = null;
        for (const c of r.candidates) if (c.react != null && c.hits >= 3 && (!best || c.react > best.react)) best = c;
        f = best && best.react >= minReact ? { dir, i, t: hb[i].time, top: r.anchor.price, start: best.price, react: best.react, hits: best.hits, levels: best.levels.map(l => ({ r: l.r, price: l.price, hits: l.hits })) } : null;
        fc.set(key, f);
      }
      if (f) res.push(f);
    }
  }
  return res;
}

/**
 * Fib guides at bar `last` of `hb`: the levels of its proven fibs clustered within `tol` (a zone at most 2 tol wide),
 * each weighted by its fib's fit × (1 + the reactions it took). [{price, lo, hi, w, n, items: [{r, tf, react}]}],
 * the strongest first.
 */
export function fibGuides(sets, tol) {
  const pts = [];
  for (const { tf, fibs } of sets) for (const f of fibs) for (const l of f.levels) pts.push({ p: l.price, w: f.react / 100 * (1 + Math.min(l.hits, 3)), r: l.r, tf, react: f.react });
  pts.sort((a, b) => a.p - b.p);
  const out = [];
  let cur = null;
  for (const x of pts) {
    if (cur && x.p - cur.lo <= 2 * tol) { cur.hi = x.p; cur.items.push(x); } else { if (cur) out.push(cur); cur = { lo: x.p, hi: x.p, items: [x] }; }
  }
  if (cur) out.push(cur);
  return out.map(c => {
    const w = c.items.reduce((s, x) => s + x.w, 0);
    return { price: c.items.reduce((s, x) => s + x.p * x.w, 0) / w, lo: c.lo, hi: c.hi, w, n: c.items.length, items: c.items.map(x => ({ r: x.r, tf: x.tf, react: x.react })) };
  }).sort((a, b) => b.w - a.w);
}

/** The tolerance of the guides on `hb` at bar `last`: 0.25 × the median ATR (14) of its 100 bars before. */
const tolCache = new WeakMap();
function guideTol(hb, last) {
  let c = tolCache.get(hb);
  if (!c) { c = new Map(); tolCache.set(hb, c); }
  if (!c.has(last)) c.set(last, guideTol0(hb, last));
  return c.get(last);
}
function guideTol0(hb, last) {
  const a = [];
  for (let i = Math.max(15, last - 100); i <= last; i++) a.push(atrAt(hb, i));
  a.sort((x, y) => x - y);
  return Math.max(TOL_ATR * (a[a.length >> 1] || 0), Math.abs(hb[last].close) * 0.001);
}

/** The fib guides known at the close of chart bar `e`: the proven fibs of the higher timeframes' bars closed by then. */
export function guidesAt(bars, e, htf, chartSec) {
  const sets = [];
  let tol = Infinity;
  for (const h of prepHtf(htf, 'top')) {
    let last = h.bars.length - 1;
    while (last >= 0 && h.bars[last].time + h.sec > bars[e].time + chartSec) last--;
    if (last < 40) continue;
    sets.push({ tf: h.tf, fibs: provenFibs(h.bars, last), last });
    tol = Math.min(tol, guideTol(h.bars, last));
  }
  return sets.length ? fibGuides(sets, tol) : [];
}

/**
 * Fib Guides indicator: at every bar the `each` nearest guides (weight ≥ minW) above and below the close, from the
 * guides known at that bar (recomputed when a higher-timeframe bar closes). Returns { up: [[…per bar]], down: […] }.
 */
export function guideSeries(bars, htf, chartSec, { each = 3, minW = 1 } = {}) {
  const len = bars ? bars.length : 0;
  const up = Array.from({ length: each }, () => new Array(len).fill(null)), down = Array.from({ length: each }, () => new Array(len).fill(null));
  const H = prepHtf(htf, 'top');
  if (!len || !H.length) return { up, down };
  let sig = null, guides = [];
  for (let e = 0; e < len; e++) {
    // the newest closed bar of every higher timeframe at e's close
    const lasts = H.map(h => { let k = h.cur ?? 0; while (k + 1 < h.bars.length && h.bars[k + 1].time + h.sec <= bars[e].time + chartSec) k++; h.cur = k; return h.bars[k].time + h.sec <= bars[e].time + chartSec ? k : -1; });
    const sg = lasts.join(',');
    if (sg !== sig) {
      sig = sg;
      const sets = [];
      let tol = Infinity;
      H.forEach((h, j) => { if (lasts[j] >= 40) { sets.push({ tf: h.tf, fibs: provenFibs(h.bars, lasts[j]) }); tol = Math.min(tol, guideTol(h.bars, lasts[j])); } });
      guides = sets.length ? fibGuides(sets, tol).filter(g => g.w >= minW).map(g => g.price).sort((a, b) => a - b) : [];
    }
    const c = bars[e].close;
    let k = guides.findIndex(p => p > c);
    if (k < 0) k = guides.length;
    for (let j = 0; j < each; j++) { up[j][e] = guides[k + j] ?? null; down[j][e] = guides[k - 1 - j] ?? null; }
  }
  H.forEach(h => { delete h.cur; });
  return { up, down };
}

/**
 * Auto Smart Fib without look-ahead: at every bar e the top is the highest high (dir 'bottom': lowest low) of the
 * `lookback` bars ending at e, and the fib is the one chosen at that top (bars up to it), extended until the next
 * top; `update`: the one known at e (the reactions after the top so far). Returns per bar the best start's
 * levels ([{r, price}]) or null. Closed bars are cached between calls (a live tick recomputes the last bar only).
 */
const seriesCache = new Map();
export function smartFibSeries(bars, lookback = 300, dir = 'top', htf = [], update = true) {
  const len = bars ? bars.length : 0;
  const out = new Array(len).fill(null);
  if (len < 20) return out;
  const H = prepHtf(htf, dir);
  const key = `${dir}|${lookback}|${update ? 'u' : 'f'}|${bars[0].time}|${H.map(h => `${h.tf}:${h.bars[0].time}`).join(',')}`;
  const c = seriesCache.get(key);
  let start = 0;
  // reuse the closed bars of the previous call when its bars are a prefix of these
  if (c && c.times.length <= len && c.times.length > 1 && bars[c.times.length - 2].time === c.times[c.times.length - 2]) {
    start = c.times.length - 1;
    for (let e = 0; e < start; e++) out[e] = c.out[e];
  }
  const b = dir === 'bottom' ? mirror(bars) : bars;
  // the extreme of the window ending at e: a deque of indices with falling highs (the earliest of equal highs kept)
  const dq = [];
  let head = 0;
  let memo = c && start ? c.memo : null;   // {ti, e, levels}: the result of a top is final STABLE bars after it
  for (let e = Math.max(0, start - lookback); e < len; e++) {
    while (dq.length > head && b[dq[dq.length - 1]].high < b[e].high) dq.pop();
    dq.push(e);
    while (dq[head] <= e - lookback) head++;
    if (e < start || e < 19) continue;
    const ti = dq[head];
    let levels;
    // update off: the fib chosen at the top (bars up to it) held until the next top; on: as known at e
    if (memo && memo.ti === ti && (!update || memo.e >= ti + STABLE)) levels = memo.levels;
    else {
      const r = core(b, ti, dir, (update ? e : ti) + 1, H);
      levels = r.best ? r.best.levels.map(l => ({ r: l.r, price: l.price })) : null;
      memo = { ti, e, levels };
    }
    out[e] = levels;
  }
  if (seriesCache.size > 20) seriesCache.clear();
  seriesCache.set(key, { times: bars.map(x => x.time), out, memo });
  return out;
}

/** The top an automatic Smart Fib anchors to: the highest high of the last `lookback` bars (dir 'bottom': lowest low). */
export function autoAnchor(bars, lookback = 300, dir = 'top') {
  let best = -1;
  for (let i = Math.max(0, bars.length - lookback); i < bars.length; i++) {
    if (best < 0 || (dir === 'bottom' ? bars[i].low < bars[best].low : bars[i].high > bars[best].high)) best = i;
  }
  return best;
}
