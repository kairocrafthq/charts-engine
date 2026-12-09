// Auto chart patterns (roadmap 33): triangles, wedges, channels, head and shoulders, double tops / bottoms, found from
// the swing highs / lows without look-ahead (like Smart Fib, smartfib.js): a swing of strength k is known k bars after
// it, a pattern on the bar where its last swing becomes known, its breakout on the bar that closes beyond its line.
// Used by the "Auto Chart Patterns" indicator (indicators.js). docs/PATTERNS.md.
//
// Lines: through the last two swing highs (upper) and the last two swing lows (lower), the first pair before the
// second, each line's swings 2k bars apart, every close of the pattern inside them, 2 to 10 ATRs apart. Their slopes over the pattern,
// in ATRs, and how the width changes name it:
//   parallel (width within ±25 %): range (both flat), ascending / descending channel
//   converging: ascending (flat top), descending (flat bottom), symmetrical triangle; rising / falling wedge
//   diverging (width +40 % or more; the upper line rising, the lower falling): broadening
// Head and shoulders: three swing highs, the middle one the highest by at least 0.5 ATR, the shoulders within 30 % of
// the head's height of each other, the neckline through the lows between them; double top: two swing highs within
// 0.5 ATR with a low at least 2 ATRs below between them (the neckline level). Inverse ones from the swing lows.
// A pattern lasts until its breakout (a close beyond a line or the neckline), its invalidation (past the head / the
// tops; converging lines meeting, diverging ones twice as far apart as when it was found) or half as long again as it
// took to form.

export const KINDS = {
  range: { label: 'Range', bias: 0 }, ascChannel: { label: 'Asc channel', bias: 1 }, descChannel: { label: 'Desc channel', bias: -1 },
  ascTriangle: { label: 'Asc triangle', bias: 1 }, descTriangle: { label: 'Desc triangle', bias: -1 }, symTriangle: { label: 'Sym triangle', bias: 0 },
  risingWedge: { label: 'Rising wedge', bias: -1 }, fallingWedge: { label: 'Falling wedge', bias: 1 }, broadening: { label: 'Broadening', bias: 0 },
  hs: { label: 'H&S', bias: -1 }, ihs: { label: 'Inv H&S', bias: 1 }, doubleTop: { label: 'Double top', bias: -1 }, doubleBottom: { label: 'Double bottom', bias: 1 },
};
const FLAT = 1;            // a line moving less than 1 ATR over the pattern is flat
const MIN_WIDTH = 2;       // ATRs between the lines at the pattern's start
const MAX_WIDTH = 10;      // ATRs: wider is not a pattern of these swings
const TOL = 0.3;           // ATRs a close may stray outside the lines while the pattern forms

function atrSeries(bars, n = 14) {
  const out = new Array(bars.length).fill(null);
  let a = null;
  for (let i = 0; i < bars.length; i++) {
    const b = bars[i], pc = i ? bars[i - 1].close : b.close;
    const tr = Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
    a = a == null ? tr : a + (tr - a) / n;
    out[i] = a;
  }
  return out;
}

const line = (p, q) => { const s = (q.price - p.price) / (q.i - p.i); return { s, at: (j) => p.price + s * (j - p.i) }; };

// the triangle / wedge / channel family from the last two swing highs and lows, known at bar e
function fitLines(bars, hs, ls, e, atr, maxLen, k) {
  if (hs.length < 2 || ls.length < 2) return null;
  const [h1, h2] = hs.slice(-2), [l1, l2] = ls.slice(-2);
  if (h2.i - h1.i < 2 * k || l2.i - l1.i < 2 * k) return null;   // each line's swings apart
  if (Math.max(h1.i, l1.i) >= Math.min(h2.i, l2.i)) return null;   // both first swings before both second ones
  const start = Math.min(h1.i, l1.i), span = e - start;
  if (span > maxLen) return null;
  const up = line(h1, h2), lo = line(l1, l2);
  const w0 = up.at(start) - lo.at(start), w1 = up.at(e) - lo.at(e);
  if (w0 < MIN_WIDTH * atr || w1 < 0.5 * atr || Math.max(w0, w1) > MAX_WIDTH * atr) return null;
  for (let j = start; j <= e; j++) {
    const c = bars[j].close;
    if (c > up.at(j) + TOL * atr || c < lo.at(j) - TOL * atr) return null;
  }
  const su = (up.s * span) / atr, sl = (lo.s * span) / atr, c = (w0 - w1) / w0;
  const fu = Math.abs(su) < FLAT, fl = Math.abs(sl) < FLAT;
  let kind = null;
  if (Math.abs(c) <= 0.25) kind = fu && fl ? 'range' : su + sl > 0 ? 'ascChannel' : 'descChannel';
  else if (c > 0.25) {
    if (fu && sl > 0) kind = 'ascTriangle';
    else if (fl && su < 0) kind = 'descTriangle';
    else if (su < 0 && sl > 0) kind = 'symTriangle';
    else if (su > 0 && sl > 0) kind = 'risingWedge';
    else if (su < 0 && sl < 0) kind = 'fallingWedge';
  } else if (c < -0.4 && su > 0 && sl < 0) kind = 'broadening';   // a megaphone: higher highs and lower lows
  return kind && { kind, start, e, up, lo, w: w1, key: `t${h1.i},${h2.i},${l1.i},${l2.i}` };
}

// head and shoulders / double top (top = true) or their inverse, known at bar e from the swing highs (lows)
function fitReversal(bars, piv, e, atr, maxLen, top) {
  const sgn = top ? 1 : -1, px = (p) => sgn * p.price;
  const ext = (a, b) => {   // the lowest low (highest high) between two swings: the neckline's point
    let k = a + 1;
    for (let j = a + 1; j < b; j++) if (sgn * (top ? bars[j].low : bars[j].high) < sgn * (top ? bars[k].low : bars[k].high)) k = j;
    return { i: k, price: top ? bars[k].low : bars[k].high };
  };
  const close = bars[e].close;
  if (piv.length >= 3) {
    const [a, b, c] = piv.slice(-3);
    if (e - a.i <= maxLen && b.i - a.i >= 3 && c.i - b.i >= 3) {
      const n1 = ext(a.i, b.i), n2 = ext(b.i, c.i), neck = line(n1, n2);
      const head = px(b) - sgn * neck.at(b.i), sh = Math.max(px(a), px(c));
      const ratio = (b.i - a.i) / (c.i - b.i);
      if (px(b) - sh >= 0.5 * atr && head >= MIN_WIDTH * atr && Math.abs(px(a) - px(c)) <= 0.3 * head
        && px(a) - sgn * neck.at(a.i) >= 0.3 * head && px(c) - sgn * neck.at(c.i) >= 0.3 * head
        && ratio > 0.4 && ratio < 2.5 && Math.abs(n1.price - n2.price) <= 0.5 * head && sgn * close > sgn * neck.at(e)) {
        return { kind: top ? 'hs' : 'ihs', start: a.i, e, neck, from: n1.i, limit: b.price, formed: e - a.i, key: `r${a.i},${b.i},${c.i}` };
      }
    }
  }
  if (piv.length >= 2) {
    const [a, c] = piv.slice(-2);
    if (e - a.i <= maxLen && c.i - a.i >= 5 && Math.abs(a.price - c.price) <= 0.5 * atr) {
      const n = ext(a.i, c.i);
      if (sgn * (Math.min(px(a), px(c)) - sgn * n.price) >= MIN_WIDTH * atr && sgn * close > sgn * n.price) {
        const lvl = { s: 0, at: () => n.price };
        return { kind: top ? 'doubleTop' : 'doubleBottom', start: a.i, e, neck: lvl, from: n.i, limit: top ? Math.max(a.price, c.price) : Math.min(a.price, c.price), formed: e - a.i, key: `r${a.i},${c.i}` };
      }
    }
  }
  return null;
}

/**
 * Patterns over the bars, each known at its bar `e` (no look-ahead).
 * @param {Array<{high, low, close}>} bars
 * @param {{pivot?: number, maxLen?: number, whole?: boolean}} o  pivot: the swings' strength (bars each side); maxLen: the
 *   longest pattern; whole: the lines from the pattern's first swing (false: from the bar it is known on)
 * @returns {{up, lo, neck: (number|null)[], patterns: {kind, start, e, end, breakout: 1|-1|0, level}[]}}
 *   level: the line's price the breakout closed beyond
 *   up / lo: the triangle / wedge / channel lines, neck: the reversal patterns' necklines, per bar (null: none)
 */
export function detectPatterns(bars, { pivot = 5, maxLen = 150, whole = true } = {}) {
  const n = bars.length, k = Math.max(2, pivot | 0);
  const up = new Array(n).fill(null), lo = new Array(n).fill(null), neck = new Array(n).fill(null);
  const patterns = [];
  if (n < 2 * k + 5) return { up, lo, neck, patterns };
  const atr = atrSeries(bars);
  const highs = [], lows = [];
  let tri = null, rev = null;
  const seen = new Set();   // the swings of every pattern found (one that ended is not found again)
  const isHigh = (i) => { for (let j = i - k; j <= i + k; j++) if (j !== i && (bars[j].high > bars[i].high || (j < i && bars[j].high === bars[i].high))) return false; return true; };
  const isLow = (i) => { for (let j = i - k; j <= i + k; j++) if (j !== i && (bars[j].low < bars[i].low || (j < i && bars[j].low === bars[i].low))) return false; return true; };
  // a new pattern's line from its first swing, but not over the previous pattern's line (a bar's gap after it)
  const lastEnd = { up: -1, lo: -1, neck: -1 }, outs = { up, lo, neck };
  const draw = (key, ln, from, to) => {
    from = Math.max(from, lastEnd[key] + 2);
    for (let j = from; j <= to; j++) outs[key][j] = ln.at(j);
  };
  const end = (p, j, breakout, keys, level = null) => {
    p.rec.end = j; p.rec.breakout = breakout; p.rec.level = level;
    for (const key of keys) lastEnd[key] = j;
  };

  for (let e = 0; e < n; e++) {
    const a = atr[e], c = bars[e].close;
    // the active patterns: their lines on this bar, a breakout or the end
    if (tri && e > tri.e) {
      const u = tri.up.at(e), l = tri.lo.at(e);
      if (e >= lastEnd.up + 2) { up[e] = u; lo[e] = l; }
      if (c > u) { end(tri, e, 1, ['up', 'lo'], u); tri = null; }
      else if (c < l) { end(tri, e, -1, ['up', 'lo'], l); tri = null; }
      else if (u <= l || u - l > 2 * tri.w || e - tri.e > (tri.e - tri.start) / 2) { end(tri, e, 0, ['up', 'lo']); tri = null; }
    }
    if (rev && e > rev.e) {
      const v = rev.neck.at(e), top = rev.kind === 'hs' || rev.kind === 'doubleTop';
      if (e >= lastEnd.neck + 2) neck[e] = v;
      if (top ? c < v : c > v) { end(rev, e, top ? -1 : 1, ['neck'], v); rev = null; }
      else if (top ? bars[e].high > rev.limit : bars[e].low < rev.limit) { end(rev, e, 0, ['neck']); rev = null; }
      else if (e - rev.e > rev.formed / 2) { end(rev, e, 0, ['neck']); rev = null; }
    }
    // the swing k bars back becomes known now
    const i = e - k;
    if (i < k) continue;
    const newHigh = isHigh(i), newLow = isLow(i);
    if (newHigh) highs.push({ i, price: bars[i].high });
    if (newLow) lows.push({ i, price: bars[i].low });
    if (!newHigh && !newLow) continue;
    if (!tri && e > lastEnd.up) {   // not on the bar the previous one ended
      const f = fitLines(bars, highs, lows, e, a, maxLen, k);
      if (f && !seen.has(f.key)) {
        seen.add(f.key);
        tri = f; f.rec = { kind: f.kind, start: f.start, e, end: null, breakout: 0 };
        patterns.push(f.rec);
        draw('up', f.up, whole ? f.start : e, e); draw('lo', f.lo, whole ? f.start : e, e);
      }
    }
    if (!rev && e > lastEnd.neck) {
      const f = (newHigh && fitReversal(bars, highs, e, a, maxLen, true)) || (newLow && fitReversal(bars, lows, e, a, maxLen, false));
      if (f && !seen.has(f.key)) {
        seen.add(f.key);
        rev = f; f.rec = { kind: f.kind, start: f.start, e, end: null, breakout: 0 };
        patterns.push(f.rec);
        draw('neck', f.neck, whole ? f.from : e, e);
      }
    }
  }
  return { up, lo, neck, patterns };
}
