// Scripts in the v5 / v6 format of other charting platforms (`//@version=5` or `6` on the first lines): lexer,
// parser and compiler. The compiled code runs bar by bar on the runtime in compatrt.js, which returns the same
// result as a ChartScript run (plots, shapes, fills, inputs …), so the chart, the settings and the alerts do not
// need to know which language a script is written in. docs/SCRIPT_COMPAT_PLAN.md.
//
// Flat file without imports of its own: the engine's worker and the browser sandbox concatenate it with the runtime
// (compatrt.js), indicators.js and script.js. SIGS, CONSTS and VARS come from compatrt.js.
import { SIGS, CONSTS, VARS } from './compatrt.js';

export const COMPAT_RE = /^(?:\s*\/\/[^\n]*\n)*?\s*\/\/\s*@version\s*=\s*([56])\b/;
export const isCompat = (code) => COMPAT_RE.test(String(code || '').slice(0, 2000));

export class CompatError extends Error {
  constructor(message, line, col) {
    super(line ? `line ${line}: ${message}` : message);
    this.srcLine = line || null;
    this.col = col || null;
  }
}

// ------------------------------------------------------------------------------------------------ lexer
// method, type, enum and the qualifiers const / simple / series are keywords only where they start a definition or a
// type: elsewhere they are names (a parameter called type, plot(series = …), input.enum())
const KEYWORDS = new Set(['and', 'or', 'not', 'if', 'else', 'for', 'to', 'by', 'in', 'while', 'switch', 'var', 'varip',
  'true', 'false', 'break', 'continue', 'import', 'export']);
const QUALIFIERS = ['const', 'simple', 'series'];
const OPS3 = [];
const OPS2 = [':=', '=>', '==', '!=', '<=', '>=', '+=', '-=', '*=', '/=', '%='];
const OPS1 = '+-*/%<>=?:,.()[]';

export function lex(src) {
  const toks = [];
  // '''…''' / """…""" strings over several lines: one string token on the first line; the lines they took stay as
  // blank lines after it, so the line numbers do not move
  const text0 = String(src).replace(/\r\n?/g, '\n').replace(/('''|""")([\s\S]*?)\1([^\n]*)/g, (m, q, body, rest) => {
    const nl = (body.match(/\n/g) || []).length;
    return JSON.stringify(body.replace(/\n[ \t]*/g, ' ')).replace(/'/g, "\\'") + rest + '\n'.repeat(nl);
  });
  const lines = text0.split('\n');
  const stack = [0];
  let depth = 0;          // open ( and [ : newlines inside are ignored
  let started = false;    // a logical line was emitted (for continuation lines)
  let contComma = false;  // the previous line ended with a comma: this one continues it
  const push = (t, v, line, col) => toks.push({ t, v, line, col });
  for (let ln = 0; ln < lines.length; ln++) {
    let text = lines[ln];
    const line = ln + 1;
    let joinAt = ln + 1;   // the next line a wrapped string takes
    // the line's tokens first (to know if it is blank / a comment)
    const lt = [];
    let i = 0;
    let indent = 0;
    while (i < text.length && (text[i] === ' ' || text[i] === '\t')) { indent += text[i] === '\t' ? 4 : 1; i++; }
    while (i < text.length) {
      const c = text[i];
      if (c === ' ' || c === '\t') { i++; continue; }
      if (c === '/' && text[i + 1] === '/') break;
      const col = i + 1;
      if (c === '"' || c === "'") {
        let s = '', j = i + 1;
        for (; ; j++) {
          if (j >= text.length && joinAt < lines.length && /\S/.test(lines[joinAt])) {   // wrapped onto the next line
            text += lines[joinAt].replace(/^\s+/, '');
            lines[joinAt++] = '';
          }
          if (j >= text.length || text[j] === c) break;
          if (text[j] === '\\' && j + 1 < text.length) {
            const e = text[++j];
            s += e === 'n' ? '\n' : e === 't' ? '\t' : e;
          } else s += text[j];
        }
        if (j >= text.length) throw new CompatError('unterminated string', line, col);
        lt.push({ t: 'str', v: s, line, col });
        i = j + 1;
        continue;
      }
      if (c === '#') {
        const m = /^#([0-9a-fA-F]{8}|[0-9a-fA-F]{6})\b/.exec(text.slice(i));
        if (!m) throw new CompatError('invalid color literal (#rrggbb or #rrggbbaa)', line, col);
        lt.push({ t: 'color', v: m[0].toLowerCase(), line, col });
        i += m[0].length;
        continue;
      }
      if (/[0-9]/.test(c) || (c === '.' && /[0-9]/.test(text[i + 1] || ''))) {
        const m = /^(?:\d+\.?\d*|\.\d+)(?:[eE][+-]?\d+)?/.exec(text.slice(i));
        lt.push({ t: 'num', v: Number(m[0]), int: !/[.eE]/.test(m[0]), line, col });
        i += m[0].length;
        continue;
      }
      if (/[A-Za-z_]/.test(c)) {
        const m = /^[A-Za-z_][A-Za-z0-9_]*/.exec(text.slice(i));
        lt.push({ t: KEYWORDS.has(m[0]) ? 'kw' : 'id', v: m[0], line, col });
        i += m[0].length;
        continue;
      }
      const two = text.slice(i, i + 2);
      if (OPS2.includes(two)) { lt.push({ t: 'op', v: two, line, col }); i += 2; continue; }
      if (OPS3.length && false) continue;
      if (OPS1.includes(c)) { lt.push({ t: 'op', v: c, line, col }); i++; continue; }
      throw new CompatError(`unexpected character "${c}"`, line, col);
    }
    if (!lt.length) continue;   // blank or comment-only line
    if (!started || (stack.length === 1 && indent < stack[0])) stack[0] = indent;   // a script indented as a whole
    if (depth === 0) {
      if (started && (indent % 4 !== stack[0] % 4 || contComma)) {
        // a wrapped line (indented by a number of spaces that is not a multiple of 4): continues the previous one
      } else {
        if (started) push('nl', null, line, 1);
        const level = indent;
        if (level > stack[stack.length - 1]) {
          stack.push(level);
          push('indent', null, line, 1);
        } else {
          while (level < stack[stack.length - 1]) { stack.pop(); push('dedent', null, line, 1); }
          if (level !== stack[stack.length - 1]) throw new CompatError('inconsistent indentation', line, 1);
        }
      }
    }
    contComma = lt[lt.length - 1].t === 'op' && lt[lt.length - 1].v === ',';
    for (const t of lt) {
      if (t.t === 'op' && (t.v === '(' || t.v === '[')) depth++;
      if (t.t === 'op' && (t.v === ')' || t.v === ']')) depth = Math.max(0, depth - 1);
      toks.push(t);
    }
    started = true;
  }
  const end = lines.length + 1;
  if (started) push('nl', null, end, 1);
  while (stack.length > 1) { stack.pop(); push('dedent', null, end, 1); }
  push('eof', null, end, 1);
  return toks;
}

// ------------------------------------------------------------------------------------------------ parser
const TYPE_NAMES = new Set(['int', 'float', 'bool', 'color', 'string', 'line', 'label', 'box', 'table', 'linefill',
  'polyline', 'array', 'matrix', 'map', 'chart']);

export function parse(src) {
  const toks = lex(src);
  let p = 0;
  const userTypes = new Set();
  const peek = (o = 0) => toks[Math.min(p + o, toks.length - 1)];
  const next = () => toks[p++];
  const is = (t, v, o = 0) => { const k = peek(o); return k.t === t && (v === undefined || k.v === v); };
  const isOp = (v, o) => is('op', v, o);
  const isKw = (v, o) => is('kw', v, o);
  const fail = (msg, k = peek()) => { throw new CompatError(msg, k.line, k.col); };
  const expect = (t, v) => {
    const k = peek();
    if (k.t !== t || (v !== undefined && k.v !== v)) {
      const want = v !== undefined ? `"${v}"` : t === 'nl' ? 'the end of the line' : t === 'indent' ? 'an indented block' : t;
      const got = k.t === 'nl' ? 'the end of the line' : k.t === 'eof' ? 'the end of the script' : k.t === 'indent' ? 'an indented line' : k.t === 'dedent' ? 'the end of the block' : `"${k.v}"`;
      fail(`expected ${want}, found ${got}`, k);
    }
    return next();
  };
  const at = (k) => ({ line: k.line, col: k.col });

  function program() {
    const body = [];
    while (!is('eof')) {
      if (is('nl')) { next(); continue; }
      if (is('indent')) fail('unexpected indentation');
      body.push(...statementLine());
    }
    return { type: 'Program', body };
  }

  // one line may hold several statements separated by commas
  function statementLine() {
    const out = [statement()];
    while (isOp(',')) { next(); out.push(statement()); }
    if (!is('eof') && !is('dedent')) {
      if (is('nl')) next();
      else if (!blockEnded) fail(`unexpected "${peek().v}"`);
    }
    blockEnded = false;
    return out;
  }
  let blockEnded = false;   // a statement that ended with a block consumed its own line end

  function block() {
    expect('nl');
    expect('indent');
    const body = [];
    while (!is('dedent') && !is('eof')) {
      if (is('nl')) { next(); continue; }
      body.push(...statementLine());
    }
    expect('dedent');
    blockEnded = true;
    return { type: 'Block', body };
  }

  // a type at p (qualifiers, name, <args>, []): its length in tokens, or 0
  function typeLen(o = 0) {
    let k = o;
    while (QUALIFIERS.some(q => is('id', q, k)) && is('id', undefined, k + 1)) k++;
    if (!is('id', undefined, k)) return 0;
    const name = peek(k).v;
    if (!TYPE_NAMES.has(name) && !userTypes.has(name)) return 0;
    k++;
    if (name === 'chart' && isOp('.', k) && is('id', 'point', k + 1)) k += 2;
    if (isOp('<', k)) {
      let d = 0;
      for (;; k++) {
        if (isOp('<', k)) d++;
        else if (isOp('>', k)) { d--; if (d === 0) { k++; break; } }
        else if (!(is('id', undefined, k) || isOp(',', k) || isOp('.', k) || isOp('[', k) || isOp(']', k))) return 0;
      }
    }
    if (isOp('[', k) && isOp(']', k + 1)) k += 2;
    return k - o;
  }
  function parseType() {
    const n = typeLen();
    const parts = [];
    for (let i = 0; i < n; i++) parts.push(next().v);
    const t = parts.filter(x => !QUALIFIERS.includes(x)).join('');
    return t;
  }

  function funcDefAhead(o = 0) {
    // id ( ... ) =>
    if (!is('id', undefined, o) || !isOp('(', o + 1)) return false;
    let d = 0, k = o + 1;
    for (; peek(k).t !== 'eof'; k++) {
      if (isOp('(', k)) d++;
      else if (isOp(')', k)) { d--; if (d === 0) break; }
      else if (is('nl', undefined, k)) return false;
    }
    return isOp('=>', k + 1);
  }

  function params() {
    expect('op', '(');
    const ps = [];
    while (!isOp(')')) {
      const tl = typeLen();
      let type = '';
      if (tl && is('id', undefined, tl)) type = parseType();
      const name = expect('id').v;
      let def = null;
      if (isOp('=')) { next(); def = expr(); }
      ps.push({ name, type, def });
      if (isOp(',')) next(); else break;
    }
    expect('op', ')');
    return ps;
  }

  function funcDef(isMethod) {
    const k = peek();
    const name = expect('id').v;
    const ps = params();
    expect('op', '=>');
    const body = is('nl') ? block() : expr();
    return { type: 'FuncDef', name, params: ps, body, method: !!isMethod, ...at(k) };
  }

  function statement() {
    const k = peek();
    if (isKw('export')) { next(); return statement(); }
    if (isKw('import')) fail('libraries cannot be imported: paste the functions you use from the library into the script');
    if (isKw('if')) return ifNode();
    if (isKw('for')) return forNode();
    if (isKw('while')) return whileNode();
    if (isKw('switch')) return switchNode();
    if (isKw('break')) { next(); return { type: 'Break', ...at(k) }; }
    if (isKw('continue')) { next(); return { type: 'Continue', ...at(k) }; }
    if (is('id', 'method') && funcDefAhead(1)) { next(); return funcDef(true); }
    if (is('id', 'type') && is('id', undefined, 1) && (is('nl', undefined, 2) || is('eof', undefined, 2))) return typeDef();
    if (is('id', 'enum') && is('id', undefined, 1) && (is('nl', undefined, 2) || is('eof', undefined, 2))) return enumDef();
    if (isKw('var') || isKw('varip')) {
      const mode = next().v;
      const tl = typeLen();
      const type = tl && is('id', undefined, tl) ? parseType() : '';
      const name = expect('id').v;
      expect('op', '=');
      return { type: 'VarDecl', mode, vtype: type, name, init: expr(), ...at(k) };
    }
    if (isOp('[')) {
      // [a, b] = f()
      let d = 0, j = 0;
      for (;; j++) { if (isOp('[', j)) d++; else if (isOp(']', j)) { d--; if (!d) break; } else if (is('eof', undefined, j) || is('nl', undefined, j)) break; }
      if (isOp(']', j) && (isOp('=', j + 1) || isOp(':=', j + 1))) {
        next();
        const names = [];
        while (!isOp(']')) { names.push(is('id', '_') ? next().v : expect('id').v); if (isOp(',')) next(); else break; }
        expect('op', ']');
        const op = next().v;
        return { type: 'TupleDecl', names, init: expr(), reassign: op === ':=', ...at(k) };
      }
    }
    if (funcDefAhead()) return funcDef(false);
    const tl = typeLen();
    if (tl && is('id', undefined, tl) && isOp('=', tl + 1)) {
      const type = parseType();
      const name = expect('id').v;
      expect('op', '=');
      return { type: 'VarDecl', mode: '', vtype: type, name, init: expr(), ...at(k) };
    }
    if (is('id') && is('id', undefined, 1) && isOp('=', 2)) {   // a user type declared further down
      const type = next().v;
      const name = next().v;
      next();
      return { type: 'VarDecl', mode: '', vtype: type, name, init: expr(), ...at(k) };
    }
    if (is('id') && isOp('=', 1)) {
      const name = next().v;
      next();
      return { type: 'VarDecl', mode: '', vtype: '', name, init: expr(), ...at(k) };
    }
    const e = expr();
    if (is('op') && [':=', '+=', '-=', '*=', '/=', '%='].includes(peek().v)) {
      if (e.type !== 'Id' && e.type !== 'Member') fail('only a variable or a field can be assigned');
      const op = next().v;
      return { type: 'Assign', target: e, op, value: expr(), ...at(k) };
    }
    if (isOp('=')) fail('use := to change a variable that already exists (= declares a new one)');
    return { type: 'ExprStmt', expr: e, ...at(k) };
  }

  function typeDef() {
    const k = next();
    const name = expect('id').v;
    userTypes.add(name);
    expect('nl');
    expect('indent');
    const fields = [];
    while (!is('dedent') && !is('eof')) {
      if (is('nl')) { next(); continue; }
      if (isKw('varip')) next();
      const ftype = parseType();
      if (!ftype) fail('a field needs a type');
      const fname = expect('id').v;
      let def = null;
      if (isOp('=')) { next(); def = expr(); }
      fields.push({ name: fname, type: ftype, def });
      if (is('nl')) next();
    }
    expect('dedent');
    blockEnded = true;
    return { type: 'TypeDef', name, fields, ...at(k) };
  }

  function enumDef() {
    const k = next();
    const name = expect('id').v;
    userTypes.add(name);
    expect('nl');
    expect('indent');
    const fields = [];
    while (!is('dedent') && !is('eof')) {
      if (is('nl')) { next(); continue; }
      const fname = expect('id').v;
      let title = fname;
      if (isOp('=')) { next(); title = expect('str').v; }
      fields.push({ name: fname, title });
      if (is('nl')) next();
    }
    expect('dedent');
    blockEnded = true;
    return { type: 'EnumDef', name, fields, ...at(k) };
  }

  function ifNode() {
    const k = expect('kw', 'if');
    const cond = expr();
    const then = block();
    let els = null;
    if (isKw('else')) {
      next();
      if (isKw('if')) { blockEnded = false; els = ifNode(); } else els = block();
    }
    blockEnded = true;
    return { type: 'If', cond, then, else: els, ...at(k) };
  }

  function forNode() {
    const k = expect('kw', 'for');
    if (isOp('[')) {
      next();
      const a = expect('id').v; expect('op', ','); const b = expect('id').v;
      expect('op', ']'); expect('kw', 'in');
      const iter = expr();
      return { type: 'ForIn', index: a, name: b, iter, body: block(), ...at(k) };
    }
    const tl = typeLen();
    if (tl && is('id', undefined, tl)) parseType();   // for int i = …
    const name = expect('id').v;
    if (isKw('in')) { next(); const iter = expr(); return { type: 'ForIn', index: null, name, iter, body: block(), ...at(k) }; }
    expect('op', '=');
    const from = expr();
    expect('kw', 'to');
    const to = expr();
    let by = null;
    if (isKw('by')) { next(); by = expr(); }
    return { type: 'For', name, from, to, by, body: block(), ...at(k) };
  }

  function whileNode() {
    const k = expect('kw', 'while');
    const cond = expr();
    return { type: 'While', cond, body: block(), ...at(k) };
  }

  function switchNode() {
    const k = expect('kw', 'switch');
    const subject = is('nl') ? null : expr();
    expect('nl');
    expect('indent');
    const cases = [];
    while (!is('dedent') && !is('eof')) {
      if (is('nl')) { next(); continue; }
      const ck = peek();
      let cond = null;
      if (!isOp('=>')) cond = expr();
      expect('op', '=>');
      let body;
      if (is('nl')) body = block();
      else {
        const sts = [statement()];
        while (isOp(',')) { next(); sts.push(statement()); }
        body = { type: 'Block', body: sts };
        if (is('nl')) next();
      }
      blockEnded = false;
      cases.push({ cond, body, ...at(ck) });
    }
    expect('dedent');
    blockEnded = true;
    return { type: 'Switch', subject, cases, ...at(k) };
  }

  // -------------------------------------------------------------------------------------------- expressions
  function expr() { return ternary(); }
  function ternary() {
    const c = orExpr();
    if (isOp('?')) {
      const k = next();
      const a = ternary();
      expect('op', ':');
      const b = ternary();
      return { type: 'Ternary', cond: c, a, b, ...at(k) };
    }
    return c;
  }
  const binary = (sub, ops, kw = false) => () => {
    let l = sub();
    while ((kw ? is('kw') : is('op')) && ops.includes(peek().v)) {
      const k = next();
      l = { type: 'Binary', op: k.v, l, r: sub(), ...at(k) };
    }
    return l;
  };
  const mulExpr = () => binary(unary, ['*', '/', '%'])();
  const addExpr = () => binary(mulExpr, ['+', '-'])();
  const relExpr = () => binary(addExpr, ['<', '>', '<=', '>='])();
  const eqExpr = () => binary(relExpr, ['==', '!='])();
  const notExpr = () => {
    if (isKw('not')) { const k = next(); return { type: 'Unary', op: 'not', arg: notExpr(), ...at(k) }; }
    return eqExpr();
  };
  const andExpr = () => binary(notExpr, ['and'], true)();
  const orExpr = () => binary(andExpr, ['or'], true)();
  function unary() {
    if (isOp('-') || isOp('+')) { const k = next(); return { type: 'Unary', op: k.v, arg: unary(), ...at(k) }; }
    if (isKw('not')) { const k = next(); return { type: 'Unary', op: 'not', arg: unary(), ...at(k) }; }
    return postfix();
  }

  // id<type, …>( : a call with type arguments
  function typeArgsAhead() {
    if (!isOp('<')) return false;
    let d = 0, k = 0;
    for (;; k++) {
      if (isOp('<', k)) d++;
      else if (isOp('>', k)) { d--; if (!d) break; }
      else if (!(is('id', undefined, k) || isOp(',', k) || isOp('.', k) || isOp('[', k) || isOp(']', k))) return false;
    }
    return isOp('(', k + 1);
  }

  function args() {
    expect('op', '(');
    const pos = [], named = {};
    while (!isOp(')')) {
      if (is('id') && isOp('=', 1)) {
        const n = next().v; next();
        named[n] = expr();
      } else {
        if (Object.keys(named).length) fail('positional arguments must come before named ones');
        pos.push(expr());
      }
      if (isOp(',')) next(); else break;
    }
    expect('op', ')');
    return { pos, named };
  }

  function postfix() {
    let e = primary();
    if (['If', 'Switch', 'For', 'ForIn', 'While'].includes(e.type)) return e;   // its block ended the line
    for (;;) {
      const k = peek();
      if (isOp('(')) {
        const a = args();
        e = { type: 'Call', callee: e, args: a.pos, named: a.named, ...at(k) };
      } else if (typeArgsAhead()) {
        let d = 0;
        do { if (isOp('<')) d++; else if (isOp('>')) d--; next(); } while (d > 0);
      } else if (isOp('[')) {
        next();
        const idx = expr();
        expect('op', ']');
        e = { type: 'Index', obj: e, index: idx, ...at(k) };
      } else if (isOp('.')) {
        next();
        const prop = expect('id').v;
        e = { type: 'Member', obj: e, prop, ...at(k) };
      } else break;
    }
    return e;
  }

  function primary() {
    const k = peek();
    if (is('num')) { next(); return { type: 'Num', v: k.v, int: k.int, ...at(k) }; }
    if (is('str')) { next(); return { type: 'Str', v: k.v, ...at(k) }; }
    if (is('color')) { next(); return { type: 'Color', v: k.v, ...at(k) }; }
    if (isKw('true') || isKw('false')) { next(); return { type: 'Bool', v: k.v === 'true', ...at(k) }; }
    if (is('id')) { next(); return { type: 'Id', name: k.v, ...at(k) }; }
    if (isKw('if')) return ifNode();
    if (isKw('switch')) return switchNode();
    if (isKw('for')) return forNode();
    if (isKw('while')) return whileNode();
    if (isOp('(')) { next(); const e = expr(); expect('op', ')'); return e; }
    if (isOp('[')) {
      next();
      const items = [];
      while (!isOp(']')) { items.push(expr()); if (isOp(',')) next(); else break; }
      expect('op', ']');
      return { type: 'Tuple', items, ...at(k) };
    }
    if (is('nl') || is('eof')) fail('an expression is missing at the end of the line');
    fail(`unexpected "${k.v ?? k.t}"`);
  }

  return program();
}

// ------------------------------------------------------------------------------------------------ compiler
const HIST_FNS = new Set(['ta.highest', 'ta.lowest', 'ta.highestbars', 'ta.lowestbars']);
const SERIES_IDS = new Set(['open', 'high', 'low', 'close', 'volume', 'time', 'time_close', 'hl2', 'hlc3', 'ohlc4',
  'hlcc4', 'bar_index', 'time_tradingday']);

/** Compiles a script to the source of a JS factory: new Function('$', src)($) returns main(C). */
export function compile(src) {
  const ast = parse(src);
  // version 5 evaluates both sides of and / or (a ta.* call on the right keeps its history on every bar);
  // version 6 stops at the first side that decides
  const lazy = (COMPAT_RE.exec(String(src).slice(0, 2000)) || [])[1] === '6';
  let site = 0;               // call sites, history slots, … (unique in the whole script)
  const userTypes = new Map();     // name -> {fields}
  const enums = new Map();         // name -> Set(fields)
  const methods = new Map();       // name -> [js function names]
  let fnSeq = 0;
  const S = SIGS, K = CONSTS, V = VARS;
  const err = (msg, n) => { throw new CompatError(msg, n && n.line, n && n.col); };
  const J = JSON.stringify;

  // scopes: Map name -> {js, slot?:bool, fn?: {js, params}}
  class Scope {
    constructor(parent, fnScope = false) { this.parent = parent; this.vars = new Map(); this.fnScope = fnScope; }
    get(name) { return this.vars.get(name) || (this.parent && this.parent.get(name)); }
    set(name, v) { this.vars.set(name, v); }
  }

  // names used with the history operator (x[1]) in a function body (or the script): kept as series
  function historyNames(node, set = new Set()) {
    if (!node || typeof node !== 'object') return set;
    if (Array.isArray(node)) { for (const x of node) historyNames(x, set); return set; }
    if (node.type === 'FuncDef') return set;   // its own scope
    if (node.type === 'Index' && node.obj.type === 'Id') set.add(node.obj.name);
    // ta.highest(x, n) & co. read x's history (also when called only on some bars): x keeps it
    if (node.type === 'Call' && HIST_FNS.has(dotted(node.callee) ?? '') && node.args.length >= 2 && node.args[0].type === 'Id') set.add(node.args[0].name);
    for (const k in node) if (k !== 'type' && node[k] && typeof node[k] === 'object') historyNames(node[k], set);
    return set;
  }

  let hist = new Set();
  const out = [];
  const ctl = [];   // enclosing loops ('loop'), function wrappers of values ('wrap') and functions ('fn'), innermost last

  // ---------------------------------------------------------------- expressions
  function dotted(n) {   // Member chain on a free name -> 'a.b.c', else null
    if (n.type === 'Id') return n.name;
    if (n.type === 'Member') { const d = dotted(n.obj); return d == null ? null : `${d}.${n.prop}`; }
    return null;
  }
  const rootName = (n) => (n.type === 'Id' ? n.name : n.type === 'Member' ? rootName(n.obj) : null);

  function resolveArgs(name, sig, node, scope, extra = []) {
    const pos = node.args, named = node.named;
    // '@raw': a function with two forms (x, y … or a chart point …): the runtime gets [positional], {named} and
    // picks the form by its first argument; the names are still checked here
    if (sig[0] === '@raw') {
      for (const [k, v] of Object.entries(named)) if (!sig.includes(k)) err(`${name}() has no argument "${k}"`, v);
      const nm = Object.entries(named).map(([k, v]) => `${J(k)}: ${ex(v, scope, name, k)}`);
      return extra.concat([`[${pos.map(p => ex(p, scope, name)).join(', ')}]`, `{${nm.join(', ')}}`]).join(', ');
    }
    const vals = [];
    const variadic = sig.length && sig[sig.length - 1].startsWith('...');
    const fixed = variadic ? sig.length - 1 : sig.length;
    if (!variadic && pos.length > sig.length) err(`${name}() takes up to ${sig.length} arguments`, node);
    const arg = (node, an) => {
      const code = ex(node, scope, name, an);
      // request.security*(…, expression): evaluated by the runtime in the context it names
      return an === 'expression' && name.startsWith('request.security') ? `() => (${code})` : code;
    };
    for (let i = 0; i < fixed; i++) vals.push(i < pos.length ? arg(pos[i], sig[i].split('|')[0]) : 'undefined');
    for (const [k, v] of Object.entries(named)) {
      let i = sig.findIndex((p, j) => j >= pos.length && p.split('|').includes(k));
      if (i < 0) i = sig.findIndex(p => p.split('|').includes(k));
      if (i < 0 || i >= fixed) err(`${name}() has no argument "${k}"`, v);
      if (i < pos.length) err(`${name}(): "${k}" is given twice`, v);
      vals[i] = arg(v, sig[i].split('|')[0]);
    }
    if (variadic) for (let i = fixed; i < pos.length; i++) vals.push(ex(pos[i], scope, name, sig[fixed]));
    while (vals.length && vals[vals.length - 1] === 'undefined') vals.pop();
    return extra.concat(vals).join(', ');
  }

  function ex(n, scope, callName, argName) {
    switch (n.type) {
      case 'Num': return Number.isFinite(n.v) ? String(n.v) : 'NaN';
      case 'Str': return J(n.v);
      case 'Bool': return n.v ? 'true' : 'false';
      case 'Color': return J($color(n.v));
      case 'Tuple': return `[${n.items.map(x => ex(x, scope)).join(', ')}]`;
      case 'Id': {
        if (n.name === 'na') return 'NaN';
        const v = scope.get(n.name);
        if (v) return v.slot ? `${v.js}.c` : v.js;
        if (scope.get(FN + n.name)) err(`${n.name} is a function: call it with ()`, n);
        // a source as an input's default value: its name
        if ((callName === 'input.source' || callName === 'input') && argName === 'defval' && SERIES_IDS.has(n.name)) return J(n.name);
        if (V[n.name]) return `$.v.${V[n.name]}(C, ${++site})`;
        if (K[n.name] !== undefined) return J(K[n.name]);
        err(`"${n.name}" is not defined`, n);
      }
      case 'Member': {
        const root = rootName(n);
        const dd = root && dotted(n);
        if (dd && scope.get(root) && NS.has(root) && (K[dd] !== undefined || V[dd])) return K[dd] !== undefined ? J(K[dd]) : `$.v.${V[dd]}(C, ${++site})`;
        if (root && !scope.get(root)) {
          const d = dotted(n);
          if (d != null) {
            if (K[d] !== undefined) return J(K[d]);
            if (V[d]) return `$.v.${V[d]}(C, ${++site})`;
            const [en, ef] = [d.slice(0, d.lastIndexOf('.')), d.slice(d.lastIndexOf('.') + 1)];
            if (enums.has(en)) { if (!enums.get(en).has(ef)) err(`${en} has no member ${ef}`, n); return J(`${en}.${ef}`); }
            if (S[d]) err(`${d} is a function: call it with ()`, n);
            err(`"${d}" is not defined`, n);
          }
        }
        return `$.gf(${ex(n.obj, scope)}, ${J(n.prop)})`;
      }
      case 'Index': {
        const k = ex(n.index, scope);
        if (n.obj.type === 'Id') {
          const v = scope.get(n.obj.name);
          if (v && v.slot) return `$.H(${v.js}, ${k})`;
          if (!v && SERIES_IDS.has(n.obj.name)) return `$.BH(${J(n.obj.name)}, ${k})`;
        }
        return `$.EH(C, ${++site}, ${ex(n.obj, scope)}, ${k})`;
      }
      case 'Unary':
        // version 5: a bool can be na, and not na is na (false in a condition); version 6 has no na bool
        if (n.op === 'not') return lazy ? `!$.t(${ex(n.arg, scope)})` : `$.not(${ex(n.arg, scope)})`;
        return `(${n.op}${ex(n.arg, scope)})`;
      case 'Binary': {
        const l = ex(n.l, scope), r = ex(n.r, scope);
        switch (n.op) {
          case 'and': return lazy ? `($.t(${l}) && $.t(${r}))` : `$.and(${l}, ${r})`;
          case 'or': return lazy ? `($.t(${l}) || $.t(${r}))` : `$.or(${l}, ${r})`;
          case '/': return `$.div(${l}, ${r})`;
          case '%': return `$.mod(${l}, ${r})`;
          case '==': return `$.eq(${l}, ${r})`;
          case '!=': return `!$.eq(${l}, ${r})`;
          default: return `(${l} ${n.op} ${r})`;
        }
      }
      case 'Ternary': return `($.t(${ex(n.cond, scope)}) ? ${ex(n.a, scope)} : ${ex(n.b, scope)})`;
      case 'Call': return call(n, scope);
      case 'SubNA': return `($.sub ? NaN : ${ex(n.inner, scope)})`;
      case 'If': case 'Switch': case 'For': case 'ForIn': case 'While': {
        ctl.push({ kind: 'wrap' });
        const code = `(() => { ${valueOf({ type: 'Block', body: [n] }, new Scope(scope))} })()`;
        ctl.pop();
        return code;
      }
      default: err(`unsupported expression (${n.type})`, n);
    }
  }

  function call(n, scope) {
    const c = n.callee;
    const s = ++site;
    // a user function
    if (c.type === 'Id') {
      const f = scope.get(FN + c.name);
      if (f) return `${f.fn.js}($.kid(C, ${s}), ${userArgs(f.fn, n, scope)})`;
      if (scope.get(c.name) && !S[c.name]) err(`${c.name} is not a function`, n);
      if (c.name === 'na' && n.args.length === 1) return `$.isna(${ex(n.args[0], scope)})`;
    }
    const root = rootName(c);
    const shadowed = c.type === 'Member' && root && scope.get(root) && NS.has(root) && S[dotted(c) ?? ''] && (n.args.length || Object.keys(n.named).length);
    if (c.type === 'Id' || shadowed || (root && !scope.get(root) && dotted(c) != null)) {
      const d = dotted(c);
      // user type: T.new(…), T.copy(x)
      const tn = d.slice(0, d.lastIndexOf('.')), tm = d.slice(d.lastIndexOf('.') + 1);
      if (userTypes.has(tn)) {
        const t = userTypes.get(tn);
        if (tm === 'new') return `${t.js}.make(${resolveArgs(d, t.fields.map(f => f.name), n, scope, ['C'])})`;
        if (tm === 'copy') return `$.copy(${ex(n.args[0], scope)})`;
        err(`${tn}.${tm}() is not defined`, n);
      }
      // transp = 0…100 (the older form of a color's transparency) on the outputs: color.new(color, transp)
      if (TRANSP[d] !== undefined && n.named.transp) {
        const { transp, ...named } = n.named;
        const args = n.args.slice();
        const at0 = { line: transp.line, col: transp.col };
        const wrap = (c) => ({ type: 'Call', callee: { type: 'Member', obj: { type: 'Id', name: 'color', ...at0 }, prop: 'new', ...at0 }, args: [c, transp], named: {}, ...at0 });
        if (named.color) named.color = wrap(named.color);
        else if (args[TRANSP[d]]) args[TRANSP[d]] = wrap(args[TRANSP[d]]);
        return call({ ...n, args, named }, scope);
      }
      if (S[d] && d.startsWith('strategy.') && n.named.when) {
        const { when, ...rest } = n.named;
        return `($.t(${ex(when, scope)}) ? ${call({ ...n, named: rest }, scope)} : NaN)`;
      }
      // ta.highest / lowest / highestbars / lowestbars on a series with a history (a bar series, or a variable that keeps
      // one): read from that history, so a call made only on some bars (in an if, on the last bar) still sees the
      // source's last `length` bars, not only the bars it was called on
      if (HIST_FNS.has(d) && !Object.keys(n.named).length && n.args.length >= 1 && n.args.length <= 2) {
        const src = n.args.length === 2 ? n.args[0] : { type: 'Id', name: /lowest/.test(d) ? 'low' : 'high' };
        const len = n.args[n.args.length - 1];
        let h = null;
        if (src.type === 'Id') {
          const v = scope.get(src.name);
          if (v && v.slot) h = `$.HV(${v.js})`;
          else if (!v && SERIES_IDS.has(src.name)) h = `$.HB(${J(src.name)})`;
        }
        if (h) return `$.b.${fnName(d)}_h(C, ${s}, ${h}, ${ex(len, scope)})`;
      }
      if (S[d]) {
        const sig = S[d];
        // the series-name default of input.source() / input(source)
        return `$.b.${fnName(d)}(C, ${s}${sig.length || n.args.length ? ', ' : ''}${resolveArgs(d, sig, n, scope)})`;
      }
      if (methods.has(tm) && root && scope.get(root)) { /* falls through to method dispatch */ } else err(`unknown function ${d}()`, n);
    }
    // a method on a value: obj.name(args)
    if (c.type === 'Member') {
      const obj = ex(c.obj, scope);
      const um = methods.get(c.prop);
      const pos = n.args.map(x => ex(x, scope));
      const named = Object.entries(n.named).map(([k, v]) => `${J(k)}: ${ex(v, scope)}`);
      return `$.m(C, ${s}, ${obj}, ${J(c.prop)}, ${um ? `$.um(${um.join(', ')})` : 'null'}, [${pos.join(', ')}], {${named.join(', ')}})`;
    }
    err('this cannot be called', n);
  }

  function userArgs(fn, n, scope) {
    const names = fn.params.map(p => p.name);
    const vals = new Array(names.length).fill('undefined');
    if (n.args.length > names.length) err(`${fn.name}() takes ${names.length} arguments`, n);
    n.args.forEach((a, i) => { vals[i] = ex(a, scope); });
    for (const [k, v] of Object.entries(n.named)) {
      const i = names.indexOf(k);
      if (i < 0) err(`${fn.name}() has no argument "${k}"`, v);
      vals[i] = ex(v, scope);
    }
    while (vals.length && vals[vals.length - 1] === 'undefined') vals.pop();
    return vals.join(', ');
  }

  // ---------------------------------------------------------------- statements
  // the statements of a block; returns code
  function stmts(list, scope) { return list.map(x => st(x, scope)).join('\n'); }

  // a block whose value is used (if / switch as an expression, a function body): returns code with `return`
  function valueOf(blk, scope) {
    const body = blk.type === 'Block' ? blk.body : [blk];
    if (!body.length) return 'return NaN;';
    const head = stmts(body.slice(0, -1), scope);
    const last = body[body.length - 1];
    let tail;
    switch (last.type) {
      case 'ExprStmt': tail = `$.ln = ${last.line}; return ${ex(last.expr, scope)};`; break;
      case 'VarDecl': case 'Assign': {
        const name = last.type === 'VarDecl' ? last.name : last.target.type === 'Id' ? last.target.name : null;
        tail = st(last, scope);
        if (name) { const v = scope.get(name); tail += `\nreturn ${v.slot ? v.js + '.c' : v.js};`; } else tail += '\nreturn NaN;';
        break;
      }
      case 'TupleDecl': tail = st(last, scope) + `\nreturn [${last.names.map(x => { const v = scope.get(x); return v ? (v.slot ? v.js + '.c' : v.js) : 'NaN'; }).join(', ')}];`; break;
      case 'If': tail = ifCode(last, scope, true); break;
      case 'Switch': tail = switchCode(last, scope, true); break;
      case 'For': case 'ForIn': case 'While': tail = loopCode(last, scope, true); break;
      default: tail = st(last, scope) + '\nreturn NaN;';
    }
    return `${head}\n${tail}`;
  }

  function declare(name, scope, node, mode) {
    const id = ++site;
    const slot = !!mode || hist.has(name);
    const js = slot ? `s${id}_${name}` : `v${id}_${name}`;
    if (scope.vars.has(name)) err(`"${name}" is already declared in this block`, node);
    scope.set(name, { js, slot });
    return { js, slot, id };
  }

  function st(n, scope) {
    const ln = n.line ? `$.ln = ${n.line}; ` : '';
    switch (n.type) {
      case 'VarDecl': {
        let init = ex(n.init, scope, null, null, n);
        if (lazy && n.vtype && baseType(n.vtype) === 'bool') init = `$.t(${init})`;   // version 6: a bool is never na
        const d = declare(n.name, scope, n, n.mode);
        if (!d.slot) return `${ln}let ${d.js} = ${init};`;
        if (n.mode) return `${ln}const ${d.js} = $.slot(C, ${d.id}); if (!${d.js}.i) { ${d.js}.i = 1; ${d.js}.c = ${init}; } $.rec(C, ${d.js});`;
        return `${ln}const ${d.js} = $.slot(C, ${d.id}); ${d.js}.c = ${init}; $.rec(C, ${d.js});`;
      }
      case 'TupleDecl': {
        const t = `t${++site}`;
        let code = `${ln}const ${t} = $.tuple(${ex(n.init, scope)}, ${n.names.length});`;
        n.names.forEach((name, i) => {
          if (name === '_') return;
          if (n.reassign) {
            const v = scope.get(name);
            if (!v) err(`"${name}" is not declared`, n);
            code += v.slot ? ` ${v.js}.c = ${t}[${i}]; $.rec(C, ${v.js});` : ` ${v.js} = ${t}[${i}];`;
            return;
          }
          const d = declare(name, scope, n, '');
          code += d.slot ? ` const ${d.js} = $.slot(C, ${d.id}); ${d.js}.c = ${t}[${i}]; $.rec(C, ${d.js});` : ` let ${d.js} = ${t}[${i}];`;
        });
        return code;
      }
      case 'Assign': {
        const val = ex(n.value, scope);
        if (n.target.type === 'Member') {
          const obj = ex(n.target.obj, scope);
          const cur = `$.gf(${obj}, ${J(n.target.prop)})`;
          const v = n.op === ':=' ? val : n.op === '/=' ? `$.div(${cur}, ${val})` : n.op === '%=' ? `$.mod(${cur}, ${val})` : `(${cur} ${n.op[0]} ${val})`;
          return `${ln}$.sf(${obj}, ${J(n.target.prop)}, ${v});`;
        }
        const v = scope.get(n.target.name);
        if (!v || v.fn) err(`"${n.target.name}" is not declared (declare it with = first)`, n);
        const cur = v.slot ? `${v.js}.c` : v.js;
        const nv = n.op === ':=' ? val : n.op === '/=' ? `$.div(${cur}, ${val})` : n.op === '%=' ? `$.mod(${cur}, ${val})` : `(${cur} ${n.op[0]} ${val})`;
        return v.slot ? `${ln}${v.js}.c = ${nv}; $.rec(C, ${v.js});` : `${ln}${v.js} = ${nv};`;
      }
      case 'ExprStmt': return `${ln}${ex(n.expr, scope)};`;
      case 'If': return ifCode(n, scope, false);
      case 'Switch': return switchCode(n, scope, false);
      case 'For': case 'ForIn': case 'While': return loopCode(n, scope, false);
      case 'Break': case 'Continue': {
        let k = ctl.length - 1;
        if (k < 0 || ctl[k].kind === 'fn') err(`${n.type === 'Break' ? 'break' : 'continue'} outside a loop`, n);
        if (ctl[k].kind === 'loop') return n.type === 'Break' ? 'break;' : 'continue;';
        while (k >= 0 && ctl[k].kind !== 'loop') { if (ctl[k].kind === 'fn') err(`${n.type === 'Break' ? 'break' : 'continue'} outside a loop`, n); k--; }
        if (k < 0) err(`${n.type === 'Break' ? 'break' : 'continue'} outside a loop`, n);
        ctl[k].thrown = true;
        return n.type === 'Break' ? 'throw $.BRK;' : 'throw $.CNT;';
      }
      case 'FuncDef': return funcCode(n, scope);
      case 'TypeDef': {
        const js = `T${++site}_${n.name}`;
        userTypes.set(n.name, { js, fields: n.fields });
        const fields = n.fields.map(f => `[${J(f.name)}, (C) => ${f.def ? ex(f.def, scope) : (f.type === 'bool' ? 'false' : 'NaN')}]`);
        return `const ${js} = $.type(${J(n.name)}, [${fields.join(', ')}]);`;
      }
      case 'EnumDef': {
        enums.set(n.name, new Set(n.fields.map(f => f.name)));
        return `$.enumDef(${J(n.name)}, ${J(n.fields)});`;
      }
      default: err(`unsupported statement (${n.type})`, n);
    }
  }

  function ifCode(n, scope, value) {
    const body = (b) => (value ? valueOf(b, new Scope(scope)) : stmts(b.body, new Scope(scope)));
    let code = `$.ln = ${n.line}; if ($.t(${ex(n.cond, scope)})) {\n${body(n.then)}\n}`;
    if (n.else) code += n.else.type === 'If' ? ` else {\n${ifCode(n.else, scope, value)}\n}` : ` else {\n${body(n.else)}\n}`;
    if (value) code += '\nreturn NaN;';
    return code;
  }

  function switchCode(n, scope, value) {
    const sv = `w${++site}`;
    let code = `$.ln = ${n.line};`;
    if (n.subject) code += ` const ${sv} = ${ex(n.subject, scope)};`;
    const parts = [];
    let dflt = null;
    for (const c of n.cases) {
      const body = value ? valueOf(c.body, new Scope(scope)) : stmts(c.body.body, new Scope(scope));
      if (!c.cond) { dflt = body; continue; }
      const test = n.subject ? `$.eq(${sv}, ${ex(c.cond, scope)})` : `$.t(${ex(c.cond, scope)})`;
      parts.push(`if (${test}) {\n${body}\n}`);
    }
    if (dflt != null) parts.push(`{\n${dflt}\n}`);
    code += ' ' + parts.join(' else ');
    if (value) code += '\nreturn NaN;';
    return code;
  }

  function loopCode(n, scope, value) {
    const inner = new Scope(scope);
    const r = `r${++site}`;
    let head;
    if (n.type === 'For') {
      const i = declare(n.name, inner, n, '');
      const a = `a${site}`, b = `b${site}`, st = `d${site}`;
      const decl = `const ${a} = ${ex(n.from, scope)}, ${b} = ${ex(n.to, scope)}; const ${st} = $.step(${a}, ${b}, ${n.by ? ex(n.by, scope) : 'undefined'});\n`;
      head = `for (let ${i.js}${i.slot ? '_i' : ''} = ${a}; ${st} > 0 ? ${i.js}${i.slot ? '_i' : ''} <= ${b} : ${i.js}${i.slot ? '_i' : ''} >= ${b}; ${i.js}${i.slot ? '_i' : ''} += ${st}) {`
        + (i.slot ? ` const ${i.js} = $.slot(C, ${i.id}); ${i.js}.c = ${i.js}_i; $.rec(C, ${i.js});` : '');
      // na bounds: the loop does not run
      head = value ? decl + head : `${decl}if (Number.isFinite(${a}) && Number.isFinite(${b})) {\n${head}`;
    } else if (n.type === 'ForIn') {
      const it = `it${++site}`;
      const xv = declare(n.name, inner, n, '');
      const iv = n.index ? declare(n.index, inner, n, '') : null;
      const idx = `k${site}`;
      head = `const ${it} = $.iter(${ex(n.iter, scope)});\nfor (let ${idx} = 0; ${idx} < ${it}.length; ${idx}++) {`
        + (xv.slot ? ` const ${xv.js} = $.slot(C, ${xv.id}); ${xv.js}.c = ${it}[${idx}][1]; $.rec(C, ${xv.js});` : ` const ${xv.js} = ${it}[${idx}][1];`)
        + (iv ? (iv.slot ? ` const ${iv.js} = $.slot(C, ${iv.id}); ${iv.js}.c = ${it}[${idx}][0];` : ` const ${iv.js} = ${it}[${idx}][0];`) : '');
    } else {
      head = `while ($.t(${ex(n.cond, scope)})) {`;
    }
    const guard = `$.loop();`;
    // a break / continue inside a function wrapper of this loop's body comes out as an exception
    const me = { kind: 'loop', thrown: false };
    const caught = (code) => (me.thrown ? `try {\n${code}\n} catch (e) { if (e === $.BRK) break; if (e === $.CNT) continue; throw e; }` : code);
    if (!value) {
      ctl.push(me);
      const body = stmts(n.body.body, inner);
      ctl.pop();
      return `$.ln = ${n.line}; ${head}\n${guard}\n${caught(body)}\n}${n.type === 'For' ? '\n}' : ''}`;
    }
    // a loop as an expression: the value of the last statement of the last iteration
    const bodyScope = new Scope(inner);
    ctl.push(me, { kind: 'wrap' });
    const fnBody = valueOf(n.body, bodyScope);
    ctl.pop(); ctl.pop();
    return `$.ln = ${n.line}; let ${r} = NaN; ${head}\n${guard}\n${caught(`${r} = (() => { ${fnBody} })();`)}\n}\nreturn ${r};`;
  }

  const preNamed = new Map();   // method nodes -> their JS names (known before the code that calls them)
  function funcCode(n, scope) {
    const js = preNamed.get(n) || `F${++fnSeq}_${n.name}`;
    const fn = { js, params: n.params, name: n.name };
    if (!n.method) scope.set(FN + n.name, { js, fn });   // a later definition with the same name wins (overloads)
    const fscope = new Scope(scope, true);
    const prevHist = hist;
    hist = historyNames(n.body);
    for (const p of n.params) if (hist.has(p.name)) { /* kept as a series below */ }
    const pdecl = n.params.map(p => ({ p, d: declare(p.name, fscope, n, '') }));
    const pnames = pdecl.map(({ d }) => (d.slot ? `${d.js}_a` : d.js));
    let pro = '';
    for (const { p, d } of pdecl) {
      const a = d.slot ? `${d.js}_a` : d.js;
      if (p.def) pro += `if (${a} === undefined) ${a} = ${ex(p.def, scope)};\n`;
      if (d.slot) pro += `const ${d.js} = $.slot(C, ${d.id}); ${d.js}.c = ${a}; $.rec(C, ${d.js});\n`;
    }
    ctl.push({ kind: 'fn' });
    const body = n.body.type === 'Block' ? valueOf(n.body, fscope) : `$.ln = ${n.line}; return ${ex(n.body, fscope)};`;
    ctl.pop();
    hist = prevHist;
    let code = `function ${js}(C${pnames.length ? ', ' : ''}${pnames.join(', ')}) {\n$.enter(C);\n${pro}${body}\n}`;
    if (n.method) code += `\n${js}.self = ${J(baseType(n.params[0]?.type || ''))};`;
    return code;
  }

  // ---------------------------------------------------------------- the script
  hist = historyNames(ast.body);
  const top = new Scope(null, true);
  // methods: dispatched by name wherever they are called, so their JS names are fixed first
  for (const m of ast.body.filter(x => x.type === 'FuncDef' && x.method)) {
    const js = `F${++fnSeq}_${m.name}`;
    preNamed.set(m, js);
    methods.set(m.name, (methods.get(m.name) || []).concat(js));
  }
  const typeDefs = ast.body.filter(x => x.type === 'TypeDef' || x.type === 'EnumDef');
  const declCode = stmts(typeDefs, top);
  const units = ast.body.filter(x => x.type !== 'TypeDef' && x.type !== 'EnumDef');
  const forSub = subSlice(units);
  const mainCode = units.map((u) => {
    if (forSub.has(u) || u.type === 'FuncDef') return st(u, top);
    // a statement no request.security() expression depends on: skipped in the runs on other bars
    if (u.type === 'VarDecl') return st({ ...u, init: { type: 'SubNA', inner: u.init } }, top);
    if (u.type === 'TupleDecl') return st({ ...u, init: { type: 'SubNA', inner: u.init } }, top);
    return `if (!$.sub) {\n${st(u, top)}\n}`;
  }).join('\n');
  out.push('"use strict";');
  out.push(declCode);
  out.push(`return function main(C) {\n$.enter(C);\n${mainCode}\n};`);
  return out.join('\n');
}

// The top-level statements the request.security() expressions depend on (a run on another symbol / timeframe runs
// only these): those holding a request (directly or through a user function), then, to a fixed point, every
// statement that sets or may change (an argument of a call, the object of a method) a name one of them reads. User
// functions count with every name their bodies use (and the functions they call); script settings always run.
function subSlice(units) {
  const fns = new Map();   // name -> FuncDef nodes (functions and methods)
  for (const u of units) if (u.type === 'FuncDef') fns.set(u.name, (fns.get(u.name) || []).concat(u));
  const walk = (node, f) => {
    if (!node || typeof node !== 'object') return;
    if (Array.isArray(node)) { for (const x of node) walk(x, f); return; }
    f(node);
    for (const k in node) if (k !== 'type' && node[k] && typeof node[k] === 'object') walk(node[k], f);
  };
  const calls = (n) => (n.type === 'Call' ? (n.callee.type === 'Id' ? n.callee.name : n.callee.type === 'Member' ? n.callee.prop : null) : null);
  const isReq = (n) => n.type === 'Call' && /^request\.security/.test((function d(x) { return x.type === 'Id' ? x.name : x.type === 'Member' ? `${d(x.obj)}.${x.prop}` : ''; })(n.callee));
  // per function: the names it uses, whether it requests, closed over the functions it calls
  const fnInfo = new Map();
  for (const [name, defs] of fns) {
    const reads = new Set(), called = new Set();
    let req = false;
    walk(defs.map(d => d.body), (n) => {
      if (n.type === 'Id') reads.add(n.name);
      if (n.type === 'Member' && n.obj.type === 'Id') reads.add(n.obj.name);
      const c = calls(n); if (c && fns.has(c)) called.add(c);
      if (isReq(n)) req = true;
    });
    for (const d of defs) for (const p of d.params) if (p.def) walk(p.def, (n) => { if (n.type === 'Id') reads.add(n.name); });
    fnInfo.set(name, { reads, called, req });
  }
  for (let changed = true; changed;) {
    changed = false;
    for (const info of fnInfo.values()) {
      for (const c of info.called) {
        const o = fnInfo.get(c);
        for (const r of o.reads) if (!info.reads.has(r)) { info.reads.add(r); changed = true; }
        for (const cc of o.called) if (!info.called.has(cc)) { info.called.add(cc); changed = true; }
        if (o.req && !info.req) { info.req = true; changed = true; }
      }
    }
  }
  const info = units.map((u) => {
    const reads = new Set(), writes = new Set();
    let req = false;
    walk(u, (n) => {
      if (n.type === 'Id') reads.add(n.name);
      if (n.type === 'Member' && n.obj.type === 'Id') reads.add(n.obj.name);
      if (n.type === 'VarDecl') writes.add(n.name);
      if (n.type === 'TupleDecl') for (const x of n.names) writes.add(x);
      if (n.type === 'Assign') { let t = n.target; while (t.type === 'Member' || t.type === 'Index') t = t.obj; if (t.type === 'Id') writes.add(t.name); }
      if (n.type === 'Call') {
        if (n.args[0] && n.args[0].type === 'Id') writes.add(n.args[0].name);   // array.push(a, …) and the like
        if (n.callee.type === 'Member' && n.callee.obj.type === 'Id') writes.add(n.callee.obj.name);   // a.push(…)
        const c = calls(n), fi = c && fnInfo.get(c);
        if (fi) { for (const r of fi.reads) reads.add(r); if (fi.req) req = true; }
      }
      if (isReq(n)) req = true;
    });
    const settings = u.type === 'ExprStmt' && u.expr.type === 'Call' && u.expr.callee.type === 'Id' && ['indicator', 'strategy', 'library'].includes(u.expr.callee.name);
    return { u, reads, writes, need: req || settings };
  });
  const N = new Set();
  for (const x of info) if (x.need) for (const r of x.reads) N.add(r);
  for (let changed = true; changed;) {
    changed = false;
    for (const x of info) {
      if (x.need) continue;
      for (const w of x.writes) if (N.has(w)) { x.need = true; break; }
      if (x.need) { changed = true; for (const r of x.reads) N.add(r); }
    }
  }
  return new Set(info.filter(x => x.need).map(x => x.u));
}

// array<float> -> array, float[] -> array, chart.point -> chart.point
function baseType(t) { return /\[\]$/.test(t) ? 'array' : t.replace(/<.*$/, ''); }

const TRANSP = { plot: 2, bgcolor: 0, fill: 2, plotshape: 4, plotchar: 4, barcolor: 0, hline: 2 };
const FN = '\u0001';   // user functions live beside variables of the same name (adx = adx(14))
// the built-in namespaces: their constants and functions are found even when a variable has the namespace's name
const NS = new Set(['color', 'size', 'shape', 'location', 'line', 'label', 'box', 'table', 'text', 'position', 'extend',
  'xloc', 'yloc', 'plot', 'hline', 'display', 'format', 'scale', 'font', 'order', 'currency', 'math', 'str', 'ta',
  'array', 'map', 'matrix', 'input', 'timeframe', 'syminfo', 'barstate', 'session', 'dayofweek', 'alert', 'strategy',
  'request', 'ticker', 'chart', 'polyline', 'linefill', 'barmerge', 'adjustment', 'backadjustment', 'settlement_as_close',
  'splits', 'dividends', 'earnings', 'runtime', 'log', 'time']);

function fnName(d) { return d.replace(/\./g, '_'); }

function $color(hex) {
  const h = hex.slice(1);
  if (h.length === 6) return `#${h}`;
  const a = parseInt(h.slice(6), 16) / 255;
  return `rgba(${parseInt(h.slice(0, 2), 16)},${parseInt(h.slice(2, 4), 16)},${parseInt(h.slice(4, 6), 16)},${+a.toFixed(3)})`;
}
