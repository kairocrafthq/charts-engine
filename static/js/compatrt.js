// The bar-by-bar runtime of scripts in the v5 / v6 format (compiled by compat.js). It returns what a ChartScript run
// returns (static/js/script.js runScript: meta, inputs, plots, hlines, shapes, fills, requests) plus the kinds only
// these scripts have (background and bar colors, candles, drawing objects, tables, a strategy's trades), so the
// chart, the settings dialog and the alerts use it unchanged. docs/SCRIPT_COMPAT_PLAN.md.
//
// Series model: the script runs once per bar. A variable used with the history operator (x[1]) or declared with var
// keeps its value per execution of its scope (a slot); each call site of a ta.* or user function keeps its own state,
// as the language defines. na is NaN for numbers, null for colors, objects and strings.
//
// Flat file without imports of its own besides compat.js (the bundles concatenate it).
import { compile, CompatError } from './compat.js';

// ------------------------------------------------------------------------------------------------ signatures
// name: parameters (in the language's order; "a|b" = two names for one position; "...x" = any number)
const SPEC = `
indicator: title, shorttitle, overlay, format, precision, scale, max_bars_back, timeframe, timeframe_gaps, explicit_plot_zorder, max_lines_count, max_labels_count, max_boxes_count, calc_bars_count, max_polylines_count, dynamic_requests, behind_chart
strategy: title, shorttitle, overlay, format, precision, scale, pyramiding, calc_on_order_fills, calc_on_every_tick, max_bars_back, backtest_fill_limits_assumption, default_qty_type, default_qty_value, initial_capital, currency, slippage, commission_type, commission_value, process_orders_on_close, close_entries_rule, margin_long, margin_short, explicit_plot_zorder, max_lines_count, max_labels_count, max_boxes_count, calc_bars_count, risk_free_rate, use_bar_magnifier, fill_orders_on_standard_ohlc, max_polylines_count, dynamic_requests, behind_chart
library: title, overlay, dynamic_requests
plot: series, title, color, linewidth, style, trackprice, histbase, offset, join, editable, show_last, display, format, precision, force_overlay, linestyle
plotshape: series, title, style, location, color, offset, text, textcolor, editable, size, show_last, display, format, precision, force_overlay
plotchar: series, title, char, location, color, offset, text, textcolor, editable, size, show_last, display, format, precision, force_overlay
plotarrow: series, title, colorup, colordown, offset, minheight, maxheight, editable, show_last, display, format, precision, force_overlay
plotcandle: open, high, low, close, title, color, wickcolor, editable, show_last, bordercolor, display, format, precision, force_overlay
plotbar: open, high, low, close, title, color, editable, show_last, display, format, precision, force_overlay
hline: price, title, color, linestyle, linewidth, editable, display
fill: plot1|hline1, plot2|hline2, color|top_value, title|bottom_value, editable|top_color, show_last|bottom_color, fillgaps|title, display|editable, x8|show_last, x9|fillgaps, x10|display
bgcolor: color, offset, editable, show_last, title, display, force_overlay
barcolor: color, offset, editable, show_last, title, display
alertcondition: condition, title, message
alert: message, freq
max_bars_back: var, num
input: defval, title, tooltip, inline, group, display, confirm, active
input.int: defval, title, minval|options, maxval|tooltip, step|inline, tooltip|group, inline|confirm, group|display, confirm, display, active
input.float: defval, title, minval|options, maxval|tooltip, step|inline, tooltip|group, inline|confirm, group|display, confirm, display, active
input.bool: defval, title, tooltip, inline, group, confirm, display, active
input.string: defval, title, options, tooltip, inline, group, confirm, display, active
input.color: defval, title, tooltip, inline, group, confirm, display, active
input.source: defval, title, tooltip, inline, group, display, confirm, active
input.timeframe: defval, title, options, tooltip, inline, group, confirm, display, active
input.symbol: defval, title, tooltip, inline, group, confirm, display, active
input.session: defval, title, options, tooltip, inline, group, confirm, display, active
input.price: defval, title, tooltip, inline, group, confirm, display, active
input.time: defval, title, tooltip, inline, group, confirm, display, active
input.text_area: defval, title, tooltip, group, confirm, display, active
input.enum: defval, title, options, tooltip, inline, group, confirm, display, active
nz: source, replacement
fixnan: source
int: x
float: x
bool: x
string: x
color: x
label: x
line: x
box: x
table: x
linefill: x
polyline: x
timestamp: ...args
year: time, timezone
month: time, timezone
weekofyear: time, timezone
dayofmonth: time, timezone
dayofweek: time, timezone
hour: time, timezone
minute: time, timezone
second: time, timezone
time: timeframe, session, timezone, bars_back, timeframe_bars_back
time_close: timeframe, session, timezone, bars_back, timeframe_bars_back
timeframe.change: timeframe
timeframe.in_seconds: timeframe
timeframe.from_seconds: seconds
ticker.new: prefix, ticker, session, adjustment, backadjustment, settlement_as_close
ticker.standard: symbol
ticker.modify: tickerid, session, adjustment, backadjustment, settlement_as_close
ta.sma: source, length
ta.ema: source, length
ta.rma: source, length
ta.wma: source, length
ta.vwma: source, length
ta.hma: source, length
ta.swma: source
ta.alma: series, length, offset, sigma, floor
ta.rsi: source, length
ta.atr: length
ta.tr: handle_na
ta.stdev: source, length, biased
ta.variance: source, length, biased
ta.dev: source, length
ta.highest: source, length
ta.lowest: source, length
ta.highestbars: source, length
ta.lowestbars: source, length
ta.change: source, length
ta.mom: source, length
ta.roc: source, length
ta.cum: source
ta.cross: source1, source2
ta.crossover: source1, source2
ta.crossunder: source1, source2
ta.valuewhen: condition, source, occurrence
ta.barssince: condition
ta.pivothigh: source, leftbars, rightbars
ta.pivotlow: source, leftbars, rightbars
ta.macd: source, fastlen, slowlen, siglen
ta.bb: series, length, mult
ta.bbw: series, length, mult
ta.kc: series, length, mult, useTrueRange
ta.kcw: series, length, mult, useTrueRange
ta.stoch: source, high, low, length
ta.cci: source, length
ta.mfi: series, length
ta.cmo: series, length
ta.tsi: source, short_length, long_length
ta.wpr: length
ta.vwap: source, anchor, stdev_mult
ta.supertrend: factor, atrPeriod
ta.dmi: diLength, adxSmoothing
ta.sar: start, inc, max
ta.linreg: source, length, offset
ta.correlation: source1, source2, length
ta.median: source, length
ta.mode: source, length
ta.percentrank: source, length
ta.percentile_linear_interpolation: source, length, percentage
ta.percentile_nearest_rank: source, length, percentage
ta.range: source, length
ta.rising: source, length
ta.falling: source, length
ta.max: source
ta.min: source
ta.cog: source, length
math.abs: number
math.acos: angle
math.asin: angle
math.atan: angle
math.ceil: number
math.cos: angle
math.exp: number
math.floor: number
math.log: number
math.log10: number
math.pow: base, exponent
math.round: number, precision
math.round_to_mintick: number
math.sign: number
math.sin: angle
math.sqrt: number
math.tan: angle
math.tanh: number
math.sinh: number
math.cosh: number
math.atan2: y, x
runtime.error: message
log.info: message, ...args
log.warning: message, ...args
log.error: message, ...args
ticker.inherit: from_tickerid, symbol
ticker.heikinashi: symbol
math.todegrees: radians
math.toradians: degrees
math.max: ...number
math.min: ...number
math.avg: ...number
math.sum: source, length
math.random: min, max, seed
str.tostring: value, format
str.tonumber: string
str.format: formatString, ...arguments
str.format_time: time, format, timezone
str.length: string
str.contains: source, str
str.startswith: source, str
str.endswith: source, str
str.pos: source, str
str.replace: source, target, replacement, occurrence
str.replace_all: source, target, replacement
str.split: string, separator
str.substring: source, begin_pos, end_pos
str.lower: source
str.upper: source
str.trim: source
str.repeat: source, repeat, separator
str.match: source, regex
color.new: color, transp
color.rgb: red, green, blue, transp
color.r: color
color.g: color
color.b: color
color.t: color
color.from_gradient: value, bottom_value, top_value, bottom_color, top_color
array.new: size, initial_value
array.new_float: size, initial_value
array.new_int: size, initial_value
array.new_bool: size, initial_value
array.new_string: size, initial_value
array.new_color: size, initial_value
array.new_line: size, initial_value
array.new_label: size, initial_value
array.new_box: size, initial_value
array.new_table: size, initial_value
array.new_linefill: size, initial_value
array.from: ...arg
array.push: id, value
array.pop: id
array.shift: id
array.unshift: id, value
array.get: id, index
array.set: id, index, value
array.size: id
array.clear: id
array.insert: id, index, value
array.remove: id, index
array.slice: id, index_from, index_to
array.concat: id1, id2
array.copy: id
array.fill: id, value, index_from, index_to
array.includes: id, value
array.indexof: id, value
array.lastindexof: id, value
array.sum: id
array.avg: id
array.min: id, nth
array.max: id, nth
array.median: id
array.mode: id
array.stdev: id, biased
array.variance: id, biased
array.range: id
array.sort: id, order
array.sort_indices: id, order
array.reverse: id
array.first: id
array.last: id
array.join: id, separator
array.every: id
array.some: id
array.abs: id
array.standardize: id
array.covariance: id1, id2, biased
array.percentrank: id, index
array.percentile_linear_interpolation: id, percentage
array.percentile_nearest_rank: id, percentage
array.binary_search: id, val
array.binary_search_leftmost: id, val
array.binary_search_rightmost: id, val
map.new: x
map.put: id, key, value
map.get: id, key
map.contains: id, key
map.remove: id, key
map.size: id
map.clear: id
map.keys: id
map.values: id
map.copy: id
map.put_all: id, id2
matrix.new: rows, columns, initial_value
matrix.get: id, row, column
matrix.set: id, row, column, value
matrix.rows: id
matrix.columns: id
matrix.elements_count: id
matrix.row: id, row
matrix.col: id, column
matrix.add_row: id, row, array_id
matrix.add_col: id, column, array_id
matrix.remove_row: id, row
matrix.remove_col: id, column
matrix.fill: id, value, from_row, to_row, from_column, to_column
matrix.copy: id
matrix.transpose: id
matrix.reverse: id
matrix.swap_rows: id, row1, row2
matrix.swap_columns: id, column1, column2
matrix.reshape: id, rows, columns
matrix.avg: id
matrix.min: id
matrix.max: id
matrix.median: id
matrix.sum: id1, id2
matrix.diff: id1, id2
matrix.mult: id1, id2
label.new: @raw, x, point, y, text, xloc, yloc, color, style, textcolor, size, textalign, tooltip, text_font_family, force_overlay, text_formatting
label.set_x: id, x
label.set_y: id, y
label.set_xy: id, x, y
label.set_point: id, point
label.set_text: id, text
label.set_color: id, color
label.set_textcolor: id, textcolor
label.set_style: id, style
label.set_size: id, size
label.set_textalign: id, textalign
label.set_tooltip: id, tooltip
label.set_xloc: id, x, xloc
label.set_yloc: id, yloc
label.set_text_font_family: id, text_font_family
label.set_text_formatting: id, text_formatting
label.get_x: id
label.get_y: id
label.get_text: id
label.copy: id
label.delete: id
line.new: @raw, x1, first_point, y1, second_point, x2, xloc, y2, extend, color, style, width, force_overlay
line.set_x1: id, x
line.set_y1: id, y
line.set_x2: id, x
line.set_y2: id, y
line.set_xy1: id, x, y
line.set_xy2: id, x, y
line.set_first_point: id, point
line.set_second_point: id, point
line.set_color: id, color
line.set_width: id, width
line.set_style: id, style
line.set_extend: id, extend
line.set_xloc: id, x1, x2, xloc
line.get_x1: id
line.get_y1: id
line.get_x2: id
line.get_y2: id
line.get_price: id, x
line.copy: id
line.delete: id
box.new: @raw, left, top_left, top, bottom_right, right, border_color, bottom, border_width, border_style, extend, xloc, bgcolor, text, text_size, text_color, text_halign, text_valign, text_wrap, text_font_family, force_overlay, text_formatting
box.set_left: id, left
box.set_top: id, top
box.set_right: id, right
box.set_bottom: id, bottom
box.set_lefttop: id, left, top
box.set_rightbottom: id, right, bottom
box.set_top_left_point: id, point
box.set_bottom_right_point: id, point
box.set_border_color: id, color
box.set_border_width: id, width
box.set_border_style: id, style
box.set_bgcolor: id, color
box.set_extend: id, extend
box.set_text: id, text
box.set_text_color: id, text_color
box.set_text_size: id, text_size
box.set_text_halign: id, text_halign
box.set_text_valign: id, text_valign
box.set_text_wrap: id, text_wrap
box.set_text_font_family: id, text_font_family
box.set_text_formatting: id, text_formatting
box.set_xloc: id, left, right, xloc
box.get_left: id
box.get_top: id
box.get_right: id
box.get_bottom: id
box.copy: id
box.delete: id
table.new: position, columns, rows, bgcolor, frame_color, frame_width, border_color, border_width, force_overlay
table.cell: table_id, column, row, text, width, height, text_color, text_halign, text_valign, text_size, bgcolor, tooltip, text_font_family, text_formatting
table.cell_set_text: table_id, column, row, text
table.cell_set_bgcolor: table_id, column, row, bgcolor
table.cell_set_text_color: table_id, column, row, text_color
table.cell_set_text_size: table_id, column, row, text_size
table.cell_set_text_halign: table_id, column, row, text_halign
table.cell_set_text_valign: table_id, column, row, text_valign
table.cell_set_width: table_id, column, row, width
table.cell_set_height: table_id, column, row, height
table.cell_set_tooltip: table_id, column, row, tooltip
table.cell_set_text_font_family: table_id, column, row, text_font_family
table.cell_set_text_formatting: table_id, column, row, text_formatting
table.merge_cells: table_id, start_column, start_row, end_column, end_row
table.clear: table_id, start_column, start_row, end_column, end_row
table.delete: table_id
table.set_position: table_id, position
table.set_bgcolor: table_id, bgcolor
table.set_frame_color: table_id, frame_color
table.set_frame_width: table_id, frame_width
table.set_border_color: table_id, border_color
table.set_border_width: table_id, border_width
linefill.new: line1, line2, color
linefill.set_color: id, color
linefill.get_line1: id
linefill.get_line2: id
linefill.delete: id
polyline.new: points, curved, closed, xloc, line_color, fill_color, line_style, line_width, force_overlay
polyline.delete: id
chart.point.new: time, index, price
chart.point.from_index: index, price
chart.point.from_time: time, price
chart.point.now: price
chart.point.copy: id
request.security: symbol, timeframe, expression, gaps, lookahead, ignore_invalid_symbol, currency, calc_bars_count
request.security_lower_tf: symbol, timeframe, expression, ignore_invalid_symbol, currency, ignore_invalid_timeframe, calc_bars_count
strategy.entry: id, direction, qty, limit, stop, oca_name, oca_type, comment, alert_message, disable_alert
strategy.order: id, direction, qty, limit, stop, oca_name, oca_type, comment, alert_message, disable_alert
strategy.exit: id, from_entry, qty, qty_percent, profit, limit, loss, stop, trail_price, trail_points, trail_offset, oca_name, comment, comment_profit, comment_loss, comment_trailing, alert_message, alert_profit, alert_loss, alert_trailing, disable_alert
strategy.close: id, comment, qty, qty_percent, alert_message, immediately, disable_alert
strategy.close_all: comment, alert_message, immediately, disable_alert
strategy.cancel: id
strategy.cancel_all: x
strategy.closedtrades.entry_price: trade_num
strategy.closedtrades.exit_price: trade_num
strategy.closedtrades.entry_time: trade_num
strategy.closedtrades.exit_time: trade_num
strategy.closedtrades.entry_bar_index: trade_num
strategy.closedtrades.exit_bar_index: trade_num
strategy.closedtrades.profit: trade_num
strategy.closedtrades.profit_percent: trade_num
strategy.closedtrades.size: trade_num
strategy.closedtrades.entry_id: trade_num
strategy.closedtrades.exit_id: trade_num
strategy.closedtrades.entry_comment: trade_num
strategy.closedtrades.exit_comment: trade_num
strategy.closedtrades.commission: trade_num
strategy.closedtrades.max_runup: trade_num
strategy.closedtrades.max_drawdown: trade_num
strategy.opentrades.entry_price: trade_num
strategy.opentrades.entry_time: trade_num
strategy.opentrades.entry_bar_index: trade_num
strategy.opentrades.profit: trade_num
strategy.opentrades.profit_percent: trade_num
strategy.opentrades.size: trade_num
strategy.opentrades.entry_id: trade_num
strategy.opentrades.entry_comment: trade_num
strategy.opentrades.commission: trade_num
strategy.convert_to_account: value
strategy.convert_to_symbol: value
strategy.risk.allow_entry_in: value
strategy.risk.max_drawdown: value, type, alert_message
strategy.risk.max_intraday_loss: value, type, alert_message
strategy.risk.max_cons_loss_days: count, alert_message
strategy.risk.max_intraday_filled_orders: count, alert_message
strategy.risk.max_position_size: contracts
`;
export const SIGS = {};
for (const line of SPEC.split('\n')) {
  const m = /^([\w.]+):\s*(.*)$/.exec(line.trim());
  if (m) SIGS[m[1]] = m[2] ? m[2].split(',').map(s => s.trim()) : [];
}

// ------------------------------------------------------------------------------------------------ constants
const CR_COLORS = {
  aqua: '#00bcd4', black: '#363a45', blue: '#2962ff', fuchsia: '#e040fb', gray: '#787b86', green: '#4caf50',
  lime: '#00e676', maroon: '#880e4f', navy: '#311b92', olive: '#808000', orange: '#ff9800', purple: '#9c27b0',
  red: '#ff5252', silver: '#b2b5be', teal: '#00897b', white: '#ffffff', yellow: '#ffeb3b',
};
export const CONSTS = {};
const crK = (ns, names, f = (x) => x) => { for (const n of names.split(/\s+/).filter(Boolean)) CONSTS[`${ns}.${n}`] = f(n); };
for (const [k, v] of Object.entries(CR_COLORS)) CONSTS[`color.${k}`] = v;
crK('shape', 'xcross cross triangleup triangledown flag circle arrowup arrowdown labelup labeldown square diamond');
crK('location', 'abovebar belowbar top bottom absolute');
crK('size', 'auto tiny small normal large huge');
crK('plot', 'style_line style_linebr style_stepline style_stepline_diamond style_steplinebr style_histogram style_cross style_area style_areabr style_columns style_circles', n => n.slice(6));
crK('plot', 'linestyle_solid linestyle_dashed linestyle_dotted', n => n.slice(10));
crK('hline', 'style_solid style_dotted style_dashed', n => n.slice(6));
crK('line', 'style_solid style_dotted style_dashed style_arrow_left style_arrow_right style_arrow_both', n => n.slice(6));
crK('label', 'style_none style_xcross style_cross style_triangleup style_triangledown style_flag style_circle style_arrowup style_arrowdown style_label_up style_label_down style_label_left style_label_right style_label_lower_left style_label_lower_right style_label_upper_left style_label_upper_right style_label_center style_square style_diamond style_text_outline', n => n.slice(6));
crK('extend', 'none left right both');
crK('xloc', 'bar_index bar_time');
crK('yloc', 'price abovebar belowbar');
crK('position', 'top_left top_center top_right middle_left middle_center middle_right bottom_left bottom_center bottom_right');
crK('text', 'align_left align_center align_right align_top align_bottom wrap_auto wrap_none format_bold format_italic format_none');
crK('font', 'family_default family_monospace');
crK('format', 'inherit price volume percent mintick');
crK('scale', 'right left none');
crK('barmerge', 'gaps_on gaps_off lookahead_on lookahead_off');
crK('order', 'ascending descending');
crK('alert', 'freq_all freq_once_per_bar freq_once_per_bar_close');
crK('adjustment', 'none splits dividends');
crK('session', 'regular extended');
crK('currency', 'NONE USD EUR USDT BTC ETH TRY GBP JPY');
crK('dayofweek', 'sunday monday tuesday wednesday thursday friday saturday', n => ['sunday', 'monday', 'tuesday', 'wednesday', 'thursday', 'friday', 'saturday'].indexOf(n) + 1);
Object.assign(CONSTS, {
  'display.none': 0, 'display.pane': 1, 'display.data_window': 2, 'display.price_scale': 4, 'display.status_line': 8,
  'display.all': 15,
  'math.pi': Math.PI, 'math.e': Math.E, 'math.phi': 1.618033988749895, 'math.rphi': 0.6180339887498948,
  'strategy.long': 'long', 'strategy.short': 'short',
  'strategy.fixed': 'fixed', 'strategy.cash': 'cash', 'strategy.percent_of_equity': 'percent_of_equity',
  'strategy.commission.percent': 'percent', 'strategy.commission.cash_per_contract': 'cash_per_contract',
  'strategy.commission.cash_per_order': 'cash_per_order',
  'strategy.oca.none': 'none', 'strategy.oca.cancel': 'cancel', 'strategy.oca.reduce': 'reduce',
  'strategy.direction.all': 'all', 'strategy.direction.long': 'long', 'strategy.direction.short': 'short',
  'strategy.closedtrades.first_index': 0,
});

// builtin variables -> runtime getter names ($.v.<name>(C, site))
export const VARS = {};
for (const n of ['open', 'high', 'low', 'close', 'volume', 'time', 'time_close', 'hl2', 'hlc3', 'ohlc4', 'hlcc4',
  'bar_index', 'last_bar_index', 'last_bar_time', 'timenow', 'time_tradingday', 'year', 'month', 'weekofyear',
  'dayofmonth', 'dayofweek', 'hour', 'minute', 'second']) VARS[n] = n;
for (const d of ['barstate.isfirst', 'barstate.islast', 'barstate.ishistory', 'barstate.isrealtime', 'barstate.isnew',
  'barstate.isconfirmed', 'barstate.islastconfirmedhistory',
  'syminfo.ticker', 'syminfo.tickerid', 'syminfo.prefix', 'syminfo.mintick', 'syminfo.pointvalue', 'syminfo.type',
  'syminfo.timezone', 'syminfo.session', 'syminfo.currency', 'syminfo.basecurrency', 'syminfo.description',
  'syminfo.root', 'syminfo.volumetype', 'syminfo.minmove', 'syminfo.pricescale', 'syminfo.industry', 'syminfo.sector',
  'syminfo.country', 'syminfo.main_tickerid', 'syminfo.expiration_date', 'syminfo.shares_outstanding_total',
  'syminfo.shares_outstanding_float', 'syminfo.employees', 'syminfo.shareholders',
  'timeframe.period', 'timeframe.multiplier', 'timeframe.isintraday', 'timeframe.isdaily', 'timeframe.isweekly',
  'timeframe.ismonthly', 'timeframe.isminutes', 'timeframe.isseconds', 'timeframe.isdwm', 'timeframe.isticks',
  'timeframe.main_period',
  'ta.tr', 'ta.vwap', 'ta.obv', 'ta.accdist', 'ta.pvt', 'ta.iii', 'ta.wad', 'ta.wvad', 'ta.nvi', 'ta.pvi',
  'chart.bg_color', 'chart.fg_color', 'chart.is_standard', 'chart.is_heikinashi', 'chart.is_renko',
  'chart.is_linebreak', 'chart.is_kagi', 'chart.is_pnf', 'chart.is_range', 'chart.left_visible_bar_time',
  'chart.right_visible_bar_time',
  'label.all', 'line.all', 'box.all', 'table.all', 'linefill.all', 'polyline.all',
  'strategy.position_size', 'strategy.position_avg_price', 'strategy.position_entry_name', 'strategy.equity',
  'strategy.netprofit', 'strategy.netprofit_percent', 'strategy.openprofit', 'strategy.openprofit_percent',
  'strategy.grossprofit', 'strategy.grossloss', 'strategy.closedtrades', 'strategy.opentrades', 'strategy.wintrades',
  'strategy.losstrades', 'strategy.eventrades', 'strategy.initial_capital', 'strategy.max_drawdown',
  'strategy.max_runup', 'strategy.account_currency', 'strategy.avg_trade', 'strategy.avg_winning_trade',
  'strategy.avg_losing_trade', 'strategy.max_contracts_held_all', 'strategy.max_contracts_held_long',
  'strategy.max_contracts_held_short', 'strategy.margin_liquidation_price', 'strategy.max_drawdown_percent',
  'strategy.max_runup_percent', 'strategy.netprofit_percent', 'strategy.grossprofit_percent', 'strategy.grossloss_percent']) VARS[d] = d.replace(/\./g, '_');

// ------------------------------------------------------------------------------------------------ values
const crNA = (x) => x === undefined || x === null || (typeof x === 'number' && x !== x);
const crNum = (x) => (typeof x === 'number' ? x : x === true ? 1 : x === false ? 0 : NaN);
const CR_NA_COLOR = 'rgba(0,0,0,0)';

function crParseColor(c) {
  if (crNA(c)) return null;
  c = String(c);
  let m = /^rgba?\((\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?),\s*(\d+(?:\.\d+)?)(?:,\s*([\d.]+))?\)$/.exec(c);
  if (m) return [+m[1], +m[2], +m[3], m[4] == null ? 1 : +m[4]];
  m = /^#([0-9a-f]{6})([0-9a-f]{2})?$/i.exec(c);
  if (m) { const v = parseInt(m[1], 16); return [(v >> 16) & 255, (v >> 8) & 255, v & 255, m[2] ? parseInt(m[2], 16) / 255 : 1]; }
  return null;
}
const crRgba = (r, g, b, a) => (a >= 1 ? `#${[r, g, b].map(x => Math.round(Math.max(0, Math.min(255, x))).toString(16).padStart(2, '0')).join('')}`
  : `rgba(${Math.round(r)},${Math.round(g)},${Math.round(b)},${+Math.max(0, a).toFixed(3)})`);

class CrArray { constructor(a = []) { this.a = a; } }
class CrMap { constructor(m = new Map()) { this.m = m; } }
class CrMatrix { constructor(r, c, v) { this.d = Array.from({ length: r }, () => new Array(c).fill(v)); } }
class CrPoint { constructor(time, index, price) { this.time = time; this.index = index; this.price = price; } }

// ------------------------------------------------------------------------------------------------ run
// the names of the runtime's functions and variables (the tests check every signature has one)
export function compatBuiltinNames() {
  const R = crRuntime(() => () => {}, [{ time: 0, open: 1, high: 1, low: 1, close: 1, volume: 0 }], {}, {}, null);
  return { b: Object.keys(R.b), v: Object.keys(R.v) };
}
const crCache = new Map();
function crCompiled(code) {
  let f = crCache.get(code);
  if (!f) {
    const src = compile(code);
    // eslint-disable-next-line no-new-func
    f = new Function('$', src);
    crCache.set(code, f);
    if (crCache.size > 50) crCache.delete(crCache.keys().next().value);
  }
  return f;
}

/**
 * Runs a script on the bars: the result of a ChartScript run (runScript) plus the kinds of these scripts.
 * env: as runScript's ({ tf, tfSec, tfSecs, htf, flow }) and { tzOffset (s added to bar times), symbol, mintick,
 * sym: {'<symbol>@<tf>': bars} }.
 */
export function compatRun(code, bars, inputValues = {}, env = {}) {
  const factory = crCompiled(code);
  const R = crRuntime(factory, bars, inputValues || {}, env || {}, null);
  return R.run();
}

// One run of the script on a set of bars. parent: the run that requested these bars (request.security).
function crRuntime(factory, bars, inputValues, env, parent) {
  const n = bars.length;
  const tz = env.tzOffset || 0;
  const tfId = env.tf || '';
  const tfSec = env.tfSec || (n > 1 ? bars[1].time - bars[0].time : 60);
  const mintick = env.mintick || crMintick(bars);
  const out = {
    meta: { name: 'Custom', overlay: false }, inputs: [], plots: [], hlines: [], shapes: [], fills: [], requests: [],
    bgcolors: [], barcolors: [], candles: [], objects: null, strategy: null,
  };
  const R = { n, i: 0, ln: 0, loops: 0, bars, env, out, sub: !!parent, mintick, tfSec, tfId };
  const usedKeys = new Set();
  const keyFor = (title, prefix) => {
    const base = String(title || prefix).toLowerCase().replace(/[^\p{L}\p{N}]+/gu, '_').replace(/^_|_$/g, '') || prefix;
    let k = base, j = 2;
    while (usedKeys.has(k)) k = `${base}_${j++}`;
    usedKeys.add(k);
    return k;
  };
  const err = (msg) => { throw new CompatError(msg, R.ln); };
  const bar = (i) => bars[i];
  const utcMs = (i) => (bars[i].time - tz) * 1000;

  // -------------------------------------------------------------------------------------------- core
  const newCtx = () => ({ k: -1, bar: -1, s: [], t: [], f: [] });
  R.enter = (C) => { if (C.bar !== R.i) { C.bar = R.i; C.k++; } };
  R.kid = (C, site) => C.f[site] || (C.f[site] = newCtx());
  R.slot = (C, id) => C.s[id] || (C.s[id] = { c: NaN, h: [], i: 0, C });
  R.rec = (C, s) => { s.h[C.k] = s.c; };
  const histAt = (h, k, n2) => {
    n2 = Math.trunc(crNum(n2));
    if (!(n2 >= 0)) return NaN;
    const v = h[k - n2];
    return v === undefined ? NaN : v;
  };
  R.H = (s, n2) => histAt(s.h, s.C.k, n2);
  R.EH = (C, id, v, n2) => { const s = C.t[id] || (C.t[id] = { h: [] }); s.h[C.k] = v; return histAt(s.h, C.k, n2); };
  R.BH = (name, n2) => {
    n2 = Math.trunc(crNum(n2));
    const j = R.i - n2;
    if (!(n2 >= 0) || j < 0 || j >= n) return NaN;
    return seriesAt(name, j);
  };
  // a series' history for the functions that look back over it: value j bars ago, and how many bars it has
  R.HB = (name) => ({ at: (j) => R.BH(name, j), n: R.i + 1 });
  R.HV = (s) => ({ at: (j) => R.H(s, j), n: s.C.k + 1 });
  R.t = (x) => x === true || (typeof x === 'number' && x !== 0 && x === x) || (typeof x === 'string' && x !== '') || (x !== null && typeof x === 'object');
  R.not = (a) => (crNA(a) ? NaN : !R.t(a));
  R.and = (a, b) => R.t(a) && R.t(b);   // both sides already evaluated (version 5)
  R.or = (a, b) => R.t(a) || R.t(b);
  R.div = (a, b) => (b === 0 ? NaN : a / b);
  R.mod = (a, b) => (b === 0 ? NaN : a % b);
  R.eq = (a, b) => a === b || (typeof a === 'number' && typeof b === 'number' && a === b);
  R.isna = crNA;
  R.tuple = (v, k) => {
    if (crNA(v)) return new Array(k).fill(NaN);   // na for a tuple (request.security() before its data)
    if (v instanceof CrArray && !v.a.length) return Array.from({ length: k }, () => new CrArray([]));   // lower timeframes: none
    if (!Array.isArray(v)) err(`expected ${k} values (a tuple) on the right side`);
    return v;
  };
  R.step = (a, b, by) => {
    const s = by === undefined || crNA(by) ? 1 : Math.abs(by) || 1;
    return a <= b ? s : -s;
  };
  R.iter = (x) => {
    if (x instanceof CrArray) return x.a.map((v, i) => [i, v]);
    if (x instanceof CrMap) return [...x.m.entries()];
    if (x instanceof CrMatrix) return x.d.map((r, i) => [i, new CrArray(r.slice())]);
    if (Array.isArray(x)) return x.map((v, i) => [i, v]);
    if (crNA(x)) return [];
    err('a for … in loop needs an array, a map or a matrix');
  };
  R.loop = () => { if (++R.loops > 5e7) err('a loop runs too long'); };
  R.BRK = { brk: 1 }; R.CNT = { cnt: 1 };   // break / continue thrown out of a function wrapper of a loop's body
  R.gf = (o, f) => {
    if (crNA(o)) return NaN;
    if (o instanceof CrPoint || (o && o.__t)) return Object.hasOwn(o, f) ? o[f] : NaN;   // own fields only
    err(`cannot read the field "${f}" of this value`);
  };
  R.sf = (o, f, v) => {
    if (crNA(o)) err(`cannot set the field "${f}" of na`);
    if ((o instanceof CrPoint || (o && o.__t)) && Object.hasOwn(o, f)) { o[f] = v; return v; }
    err(`cannot set the field "${f}" of this value`);
  };
  R.copy = (o) => (crNA(o) ? NaN : Object.assign(Object.create(Object.getPrototypeOf(o)), o));
  R.type = (name, fields) => ({
    name,
    make: (C, ...args) => {
      const o = { __t: name };
      fields.forEach(([f, def], i) => { o[f] = args[i] === undefined ? def(C) : args[i]; });
      return o;
    },
  });
  const enums = {};
  R.enumDef = (name, fields) => { enums[name] = fields; };
  R.um = (...fns) => fns;
  const kindOf = (o) => (o instanceof CrArray ? 'array' : o instanceof CrMap ? 'map' : o instanceof CrMatrix ? 'matrix'
    : o instanceof CrPoint ? 'chart.point' : o && o.__kind ? o.__kind : o && o.__t ? o.__t : typeof o === 'string' ? 'str' : '');
  R.m = (C, site, obj, name, um, pos, named) => {
    if (um && um.length) {
      const k = kindOf(obj);
      const f = um.find(fn => fn.self === k) || um.find(fn => !fn.self) || (um.length === 1 ? um[0] : null);
      if (f) return f(R.kid(C, site), obj, ...pos);
    }
    if (crNA(obj)) return NaN;   // a method of an na object (a deleted drawing): nothing
    const kind = kindOf(obj);
    let mk = methodCache.get(kind);
    if (!mk) methodCache.set(kind, mk = new Map());
    let hit = mk.get(name);
    if (!hit) {
      const fq = `${kind}.${name}`;
      hit = { fq, fn: R.b[fq.replace(/\./g, '_')], sig: (SIGS[fq] || []).slice(1) };
      mk.set(name, hit);
    }
    if (!hit.fn) err(`${kind || 'this value'} has no method ${name}()`);
    let args = pos;
    for (const k in named) {
      const i = hit.sig.findIndex(p => p.split('|').includes(k));
      if (i < 0) err(`${hit.fq}() has no argument "${k}"`);
      if (args === pos) args = pos.slice();
      args[i] = named[k];
    }
    return hit.fn(C, site, obj, ...args);
  };
  const methodCache = new Map();   // kind -> name -> {fq, fn, sig}

  // -------------------------------------------------------------------------------------------- series
  function seriesAt(name, i) {
    const b = bars[i];
    switch (name) {
      case 'open': return b.open;
      case 'high': return b.high;
      case 'low': return b.low;
      case 'close': return b.close;
      case 'volume': return b.volume;
      case 'time': return utcMs(i);
      case 'time_close': return utcMs(i) + tfSec * 1000;
      case 'time_tradingday': return Math.floor(utcMs(i) / 864e5) * 864e5;
      case 'hl2': return (b.high + b.low) / 2;
      case 'hlc3': return (b.high + b.low + b.close) / 3;
      case 'ohlc4': return (b.open + b.high + b.low + b.close) / 4;
      case 'hlcc4': return (b.high + b.low + b.close + b.close) / 4;
      case 'bar_index': return i;
      default: return NaN;
    }
  }
  const SRC_NAMES = ['open', 'high', 'low', 'close', 'hl2', 'hlc3', 'ohlc4', 'hlcc4', 'volume'];
  const V = {};
  for (const nme of ['open', 'high', 'low', 'close', 'volume', 'time', 'time_close', 'hl2', 'hlc3', 'ohlc4', 'hlcc4', 'bar_index', 'time_tradingday']) {
    V[nme] = () => seriesAt(nme, R.i);
  }
  const dateOf = (ms, tzArg) => new Date(ms + crTzOffset(tzArg, ms) * 1000);
  Object.assign(V, {
    last_bar_index: () => n - 1,
    last_bar_time: () => utcMs(n - 1),
    timenow: () => Date.now(),
    year: () => dateOf(utcMs(R.i)).getUTCFullYear(),
    month: () => dateOf(utcMs(R.i)).getUTCMonth() + 1,
    weekofyear: () => crWeek(dateOf(utcMs(R.i))),
    dayofmonth: () => dateOf(utcMs(R.i)).getUTCDate(),
    dayofweek: () => dateOf(utcMs(R.i)).getUTCDay() + 1,
    hour: () => dateOf(utcMs(R.i)).getUTCHours(),
    minute: () => dateOf(utcMs(R.i)).getUTCMinutes(),
    second: () => dateOf(utcMs(R.i)).getUTCSeconds(),
    barstate_isfirst: () => R.i === 0,
    barstate_islast: () => R.i === n - 1,
    barstate_ishistory: () => R.i < n - 1 || !env.live,
    barstate_isrealtime: () => R.i === n - 1 && !!env.live,
    barstate_isnew: () => true,
    barstate_isconfirmed: () => R.i < n - 1 || !env.live,
    barstate_islastconfirmedhistory: () => (env.live ? R.i === n - 2 : R.i === n - 1),
    syminfo_ticker: () => crTicker(env.symbol),
    syminfo_tickerid: () => env.symbol || '',
    syminfo_prefix: () => (String(env.symbol || '').includes(':') ? String(env.symbol).split(':')[0] : ''),
    syminfo_root: () => crTicker(env.symbol),
    syminfo_mintick: () => mintick,
    syminfo_minmove: () => 1,
    syminfo_pricescale: () => Math.round(1 / mintick),
    syminfo_pointvalue: () => 1,
    syminfo_type: () => 'crypto',
    syminfo_timezone: () => 'Etc/UTC',
    syminfo_session: () => '24x7',
    syminfo_currency: () => crQuote(crTicker(env.symbol)),
    syminfo_basecurrency: () => crBase(crTicker(env.symbol)),
    syminfo_description: () => crTicker(env.symbol),
    syminfo_volumetype: () => 'base',
    syminfo_industry: () => '', syminfo_sector: () => '', syminfo_country: () => '', syminfo_main_tickerid: () => env.symbol || '',
    syminfo_expiration_date: () => NaN, syminfo_shares_outstanding_total: () => NaN, syminfo_shares_outstanding_float: () => NaN,
    syminfo_employees: () => NaN, syminfo_shareholders: () => NaN,
    timeframe_period: () => crPeriod(tfId, tfSec),
    timeframe_main_period: () => crPeriod(tfId, tfSec),
    timeframe_multiplier: () => crMult(tfSec),
    timeframe_isintraday: () => tfSec < 86400,
    timeframe_isdaily: () => tfSec >= 86400 && tfSec < 7 * 86400,
    timeframe_isweekly: () => tfSec >= 7 * 86400 && tfSec < 28 * 86400,
    timeframe_ismonthly: () => tfSec >= 28 * 86400,
    timeframe_isminutes: () => tfSec >= 60 && tfSec < 86400,
    timeframe_isseconds: () => tfSec < 60,
    timeframe_isdwm: () => tfSec >= 86400,
    timeframe_isticks: () => false,
    chart_bg_color: () => '#131722',
    chart_fg_color: () => '#d1d4dc',
    chart_is_standard: () => true,
    chart_is_heikinashi: () => false, chart_is_renko: () => false, chart_is_linebreak: () => false,
    chart_is_kagi: () => false, chart_is_pnf: () => false, chart_is_range: () => false,
    chart_left_visible_bar_time: () => utcMs(0),
    chart_right_visible_bar_time: () => utcMs(n - 1),
  });
  R.v = V;
  R.series = seriesAt;

  // -------------------------------------------------------------------------------------------- builtins
  const B = {};
  R.b = B;
  const st = (C, site) => C.t[site] || (C.t[site] = {});
  const put = (s, key, k, v) => { const a = s[key] || (s[key] = []); a[k] = v; return a; };
  const get = (a, k) => { if (!a || k < 0) return NaN; const v = a[k]; return v === undefined ? NaN : v; };
  const len0 = (l) => { l = Math.round(crNum(l)); return l >= 1 ? l : NaN; };
  const sub = (s, name) => s[name] || (s[name] = {});

  // a window of the last `len` values of v (per execution k); null when not full or an na inside
  const windowOf = (s, k, v, len, key = 'x') => {
    const a = put(s, key, k, crNum(v));
    if (!(len >= 1) || k < len - 1) return null;
    const w = new Array(len);
    for (let j = 0; j < len; j++) { const x = a[k - len + 1 + j]; if (x === undefined || x !== x) return null; w[j] = x; }
    return w;
  };
  const smaK = (s, k, v, len) => { const w = windowOf(s, k, v, len); if (!w) return NaN; let t = 0; for (const x of w) t += x; return t / len; };
  const emaLike = (s, k, v, len, alpha) => {
    v = crNum(v);
    const seed = smaK(sub(s, 'seed'), k, v, len);
    const prev = get(s.o, k - 1);
    const r = prev !== prev ? seed : alpha * v + (1 - alpha) * prev;
    put(s, 'o', k, r);
    return r;
  };
  const emaK = (s, k, v, len) => emaLike(s, k, v, len, 2 / (len + 1));
  const rmaK = (s, k, v, len) => emaLike(s, k, v, len, 1 / len);
  const wmaK = (s, k, v, len) => {
    const w = windowOf(s, k, v, len);
    if (!w) return NaN;
    let t = 0, norm = 0;
    for (let j = 0; j < len; j++) { const wt = j + 1; t += w[j] * wt; norm += wt; }
    return t / norm;
  };
  const stdevK = (s, k, v, len, biased = true) => {
    const w = windowOf(s, k, v, len);
    if (!w) return NaN;
    const m = w.reduce((a, b) => a + b, 0) / len;
    const ss = w.reduce((a, b) => a + (b - m) ** 2, 0);
    return Math.sqrt(ss / (biased ? len : len - 1));
  };
  const trAt = (i, handleNa) => {
    const b = bars[i];
    if (i === 0) return handleNa ? b.high - b.low : NaN;
    const pc = bars[i - 1].close;
    return Math.max(b.high - b.low, Math.abs(b.high - pc), Math.abs(b.low - pc));
  };
  const extreme = (s, k, v, len, max) => {
    const a = put(s, 'x', k, crNum(v));
    if (!(len >= 1) || k < len - 1) return [NaN, NaN];
    let best = NaN, at2 = 0;
    for (let j = 0; j < len; j++) {
      const x = a[k - j];
      if (x === undefined || x !== x) continue;
      if (best !== best || (max ? x > best : x < best)) { best = x; at2 = -j; }
    }
    return [best, best === best ? at2 : NaN];
  };
  const extremeH = (h, len, max) => {
    if (!(len >= 1) || h.n < len) return [NaN, NaN];
    let best = NaN, at2 = 0;
    for (let j = 0; j < len; j++) {
      const x = crNum(h.at(j));
      if (x !== x) continue;
      if (best !== best || (max ? x > best : x < best)) { best = x; at2 = -j; }
    }
    return [best, best === best ? at2 : NaN];
  };
  const hiLoArgs = (src, len, which) => (len === undefined ? [which === 'max' ? bars[R.i].high : bars[R.i].low, len0(src)] : [src, len0(len)]);
  const changeK = (s, k, v, len = 1) => {
    const a = put(s, 'x', k, v);
    len = Math.round(crNum(len));
    if (!(len >= 0)) return NaN;
    const p = a[k - len];
    if (typeof v === 'boolean') return typeof p === 'boolean' && v !== p;   // from or to na: no change
    return p === undefined ? NaN : crNum(v) - crNum(p);
  };
  const crossK = (s, k, a, b) => {
    put(s, 'a', k, crNum(a)); put(s, 'b', k, crNum(b));
    const a0 = get(s.a, k - 1), b0 = get(s.b, k - 1);
    return [a0, b0, crNum(a), crNum(b)];
  };
  const sumWin = (s, k, v, len, key) => { const w = windowOf(s, k, v, len, key); return w ? w.reduce((x, y) => x + y, 0) : NaN; };

  Object.assign(B, {
    ta_sma: (C, site, src, len) => smaK(st(C, site), C.k, src, len0(len)),
    ta_ema: (C, site, src, len) => { len = len0(len); return emaK(st(C, site), C.k, src, len); },
    ta_rma: (C, site, src, len) => { len = len0(len); return rmaK(st(C, site), C.k, src, len); },
    ta_wma: (C, site, src, len) => wmaK(st(C, site), C.k, src, len0(len)),
    ta_vwma: (C, site, src, len) => {
      const s = st(C, site), v = bars[R.i].volume;
      len = len0(len);
      return smaK(sub(s, 'a'), C.k, crNum(src) * v, len) / smaK(sub(s, 'b'), C.k, v, len);
    },
    ta_hma: (C, site, src, len) => {
      const s = st(C, site);
      len = len0(len);
      const half = wmaK(sub(s, 'h'), C.k, src, Math.floor(len / 2)), full = wmaK(sub(s, 'f'), C.k, src, len);
      return wmaK(sub(s, 'r'), C.k, 2 * half - full, Math.floor(Math.sqrt(len)));
    },
    ta_swma: (C, site, src) => {
      const w = windowOf(st(C, site), C.k, src, 4);
      return w ? w[0] / 6 + w[1] * 2 / 6 + w[2] * 2 / 6 + w[3] / 6 : NaN;
    },
    ta_alma: (C, site, src, len, offset = 0.85, sigma = 6, floor = false) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len);
      if (!w) return NaN;
      const m = floor ? Math.floor(offset * (len - 1)) : offset * (len - 1), sd = len / sigma;
      let norm = 0, sum = 0;
      for (let i = 0; i < len; i++) {
        const wt = Math.exp(-((i - m) ** 2) / (2 * sd * sd));
        norm += wt; sum += w[i] * wt;   // w[i]: oldest first, so w[i] = series[len - 1 - i]
      }
      return sum / norm;
    },
    ta_rsi: (C, site, src, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      src = crNum(src);
      put(s, 'x', k, src);
      const p = get(s.x, k - 1);
      const u = p !== p || src !== src ? NaN : Math.max(src - p, 0), d = p !== p || src !== src ? NaN : Math.max(p - src, 0);
      const ru = rmaK(sub(s, 'u'), k, u, len), rd = rmaK(sub(s, 'd'), k, d, len);
      if (ru !== ru || rd !== rd) return NaN;
      return rd === 0 ? 100 : ru === 0 ? 0 : 100 - 100 / (1 + ru / rd);
    },
    ta_atr: (C, site, len) => rmaK(st(C, site), C.k, trAt(R.i, true), len0(len)),
    ta_tr: (C, site, handleNa = false) => trAt(R.i, !!handleNa),
    ta_stdev: (C, site, src, len, biased = true) => stdevK(st(C, site), C.k, src, len0(len), biased !== false),
    ta_variance: (C, site, src, len, biased = true) => { const d = stdevK(st(C, site), C.k, src, len0(len), biased !== false); return d * d; },
    ta_dev: (C, site, src, len) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len);
      if (!w) return NaN;
      const m = w.reduce((a, b) => a + b, 0) / len;
      return w.reduce((a, b) => a + Math.abs(b - m), 0) / len;
    },
    ta_highest: (C, site, src, len) => { const [v, l] = hiLoArgs(src, len, 'max'); return extreme(st(C, site), C.k, v, l, true)[0]; },
    ta_lowest: (C, site, src, len) => { const [v, l] = hiLoArgs(src, len, 'min'); return extreme(st(C, site), C.k, v, l, false)[0]; },
    ta_highestbars: (C, site, src, len) => { const [v, l] = hiLoArgs(src, len, 'max'); return extreme(st(C, site), C.k, v, l, true)[1]; },
    ta_lowestbars: (C, site, src, len) => { const [v, l] = hiLoArgs(src, len, 'min'); return extreme(st(C, site), C.k, v, l, false)[1]; },
    ta_highest_h: (C, site, h, len) => extremeH(h, len0(len), true)[0],
    ta_lowest_h: (C, site, h, len) => extremeH(h, len0(len), false)[0],
    ta_highestbars_h: (C, site, h, len) => extremeH(h, len0(len), true)[1],
    ta_lowestbars_h: (C, site, h, len) => extremeH(h, len0(len), false)[1],
    ta_change: (C, site, src, len = 1) => changeK(st(C, site), C.k, src, len),
    ta_mom: (C, site, src, len = 1) => changeK(st(C, site), C.k, crNum(src), len),
    ta_roc: (C, site, src, len = 1) => {
      const s = st(C, site), a = put(s, 'x', C.k, crNum(src));
      const p = get(a, C.k - Math.round(len));
      return p === 0 ? NaN : 100 * (crNum(src) - p) / p;
    },
    ta_cum: (C, site, src) => {
      const s = st(C, site), k = C.k;
      const prev = k > 0 ? get(s.c, k - 1) : 0;
      return put(s, 'c', k, (prev === prev ? prev : 0) + (crNA(src) ? 0 : crNum(src)))[k];
    },
    ta_crossover: (C, site, a, b) => { const [a0, b0, a1, b1] = crossK(st(C, site), C.k, a, b); return a1 > b1 && a0 <= b0; },
    ta_crossunder: (C, site, a, b) => { const [a0, b0, a1, b1] = crossK(st(C, site), C.k, a, b); return a1 < b1 && a0 >= b0; },
    ta_cross: (C, site, a, b) => { const [a0, b0, a1, b1] = crossK(st(C, site), C.k, a, b); return (a1 > b1 && a0 <= b0) || (a1 < b1 && a0 >= b0); },
    ta_valuewhen: (C, site, cond, src, occ = 0) => {
      const s = st(C, site), k = C.k;
      if (!s.hits) { s.hits = []; s.hk = []; }
      if (s.hk.length && s.hk[s.hk.length - 1] === k) { s.hits.pop(); s.hk.pop(); }   // the same execution again
      if (R.t(cond)) { s.hits.push(src); s.hk.push(k); }
      const j = s.hits.length - 1 - Math.round(crNum(occ));
      return j >= 0 ? s.hits[j] : NaN;
    },
    ta_barssince: (C, site, cond) => {
      const s = st(C, site), k = C.k;
      const last = put(s, 'l', k, R.t(cond) ? k : (k > 0 ? get(s.l, k - 1) : NaN))[k];
      return last === last ? k - last : NaN;
    },
    ta_pivothigh: (C, site, a, b, c) => pivot(st(C, site), C.k, a, b, c, true),
    ta_pivotlow: (C, site, a, b, c) => pivot(st(C, site), C.k, a, b, c, false),
    ta_macd: (C, site, src, fast, slow, sig) => {
      const s = st(C, site), k = C.k;
      const m = emaK(sub(s, 'f'), k, src, len0(fast)) - emaK(sub(s, 's'), k, src, len0(slow));
      const g = emaK(sub(s, 'g'), k, m, len0(sig));
      return [m, g, m - g];
    },
    ta_bb: (C, site, src, len, mult) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const basis = smaK(sub(s, 'm'), k, src, len), dev = crNum(mult) * stdevK(sub(s, 'd'), k, src, len);
      return [basis, basis + dev, basis - dev];
    },
    ta_bbw: (C, site, src, len, mult) => {
      const [m, u, l] = B.ta_bb(C, site, src, len, mult);
      return (u - l) / m * 100;
    },
    ta_kc: (C, site, src, len, mult, useTr = true) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const basis = emaK(sub(s, 'm'), k, src, len);
      const range = useTr ? trAt(R.i, false) : bars[R.i].high - bars[R.i].low;
      const r = emaK(sub(s, 'r'), k, range, len);
      return [basis, basis + crNum(mult) * r, basis - crNum(mult) * r];
    },
    ta_kcw: (C, site, src, len, mult, useTr = true) => {
      const [m, u, l] = B.ta_kc(C, site, src, len, mult, useTr);
      return (u - l) / m;
    },
    ta_stoch: (C, site, src, hi, lo, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const h = extreme(sub(s, 'h'), k, hi, len, true)[0], l = extreme(sub(s, 'l'), k, lo, len, false)[0];
      return h === l ? NaN : 100 * (crNum(src) - l) / (h - l);
    },
    ta_cci: (C, site, src, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const w = windowOf(sub(s, 'w'), k, src, len);
      if (!w) return NaN;
      const m = w.reduce((a, b) => a + b, 0) / len;
      const md = w.reduce((a, b) => a + Math.abs(b - m), 0) / len;
      return md === 0 ? 0 : (crNum(src) - m) / (0.015 * md);
    },
    ta_mfi: (C, site, src, len) => {
      const s = st(C, site), k = C.k, vol = bars[R.i].volume;
      len = len0(len);
      src = crNum(src);
      const ch = changeK(sub(s, 'c'), k, src, 1);
      const up = sumWin(s, k, ch !== ch ? NaN : ch <= 0 ? 0 : vol * src, len, 'u');
      const dn = sumWin(s, k, ch !== ch ? NaN : ch >= 0 ? 0 : vol * src, len, 'd');
      if (up !== up || dn !== dn) return NaN;
      return dn === 0 ? 100 : 100 - 100 / (1 + up / dn);
    },
    ta_cmo: (C, site, src, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const m = changeK(sub(s, 'c'), k, crNum(src), 1);
      const a = sumWin(s, k, m !== m ? NaN : m >= 0 ? m : 0, len, 'u'), b = sumWin(s, k, m !== m ? NaN : m >= 0 ? 0 : -m, len, 'd');
      return a + b === 0 ? 0 : 100 * (a - b) / (a + b);
    },
    ta_tsi: (C, site, src, short, long) => {
      const s = st(C, site), k = C.k;
      const pc = changeK(sub(s, 'c'), k, crNum(src), 1);
      const ds = (key, v) => emaK(sub(s, key + '2'), k, emaK(sub(s, key + '1'), k, v, len0(long)), len0(short));
      return ds('a', pc) / ds('b', Math.abs(pc));
    },
    ta_wpr: (C, site, len) => {
      const s = st(C, site), k = C.k, b = bars[R.i];
      len = len0(len);
      const h = extreme(sub(s, 'h'), k, b.high, len, true)[0], l = extreme(sub(s, 'l'), k, b.low, len, false)[0];
      return h === l ? NaN : 100 * (b.close - h) / (h - l);
    },
    ta_vwap: (C, site, src, anchor, mult) => vwapK(st(C, site), C.k, src === undefined ? seriesAt('hlc3', R.i) : src, anchor, mult),
    ta_supertrend: (C, site, factor, period) => {
      const s = st(C, site), k = C.k, b = bars[R.i];
      const atr = rmaK(sub(s, 'atr'), k, trAt(R.i, true), len0(period));
      put(s, 'atr', k, atr);
      const hl2 = (b.high + b.low) / 2;
      let ub = hl2 + factor * atr, lb = hl2 - factor * atr;
      const plb = get(s.lb, k - 1), pub = get(s.ub, k - 1), pclose = R.i > 0 ? bars[R.i - 1].close : NaN;
      const plb0 = plb === plb ? plb : 0, pub0 = pub === pub ? pub : 0;
      lb = lb > plb0 || pclose < plb0 ? lb : plb0;
      ub = ub < pub0 || pclose > pub0 ? ub : pub0;
      put(s, 'lb', k, lb); put(s, 'ub', k, ub);
      const pst = get(s.st, k - 1);
      let dir;
      if (get(s.atr, k - 1) !== get(s.atr, k - 1)) dir = 1;
      else if (pst === pub) dir = b.close > ub ? -1 : 1;
      else dir = b.close < lb ? 1 : -1;
      const v = dir === -1 ? lb : ub;
      put(s, 'st', k, v);
      return [v, dir];
    },
    ta_dmi: (C, site, diLen, adxLen) => {
      const s = st(C, site), k = C.k, b = bars[R.i];
      const up = R.i > 0 ? b.high - bars[R.i - 1].high : NaN, down = R.i > 0 ? -(b.low - bars[R.i - 1].low) : NaN;
      const pdm = up !== up ? NaN : up > down && up > 0 ? up : 0, mdm = down !== down ? NaN : down > up && down > 0 ? down : 0;
      diLen = len0(diLen);
      const trur = rmaK(sub(s, 't'), k, trAt(R.i, false), diLen);
      const fix = (key, v) => { const r = v === v ? v : get(s[key], k - 1); put(s, key, k, r); return r; };
      const plus = fix('p', 100 * rmaK(sub(s, 'pp'), k, pdm, diLen) / trur), minus = fix('m', 100 * rmaK(sub(s, 'mm'), k, mdm, diLen) / trur);
      const sum = plus + minus;
      const adx = 100 * rmaK(sub(s, 'a'), k, Math.abs(plus - minus) / (sum === 0 ? 1 : sum), len0(adxLen));
      return [plus, minus, adx];
    },
    ta_sar: (C, site, start, inc, max) => sarK(st(C, site), C.k, start, inc, max),
    ta_linreg: (C, site, src, len, offset = 0) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len);
      if (!w) return NaN;
      let sx = 0, sy = 0, sxy = 0, sxx = 0;
      for (let x = 0; x < len; x++) { sx += x; sy += w[x]; sxy += x * w[x]; sxx += x * x; }
      const slope = (len * sxy - sx * sy) / (len * sxx - sx * sx || 1);
      const icpt = (sy - slope * sx) / len;
      return icpt + slope * (len - 1 - crNum(offset));
    },
    ta_correlation: (C, site, a, b, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      const x = windowOf(sub(s, 'a'), k, a, len), y = windowOf(sub(s, 'b'), k, b, len);
      if (!x || !y) return NaN;
      const mx = x.reduce((p, q) => p + q, 0) / len, my = y.reduce((p, q) => p + q, 0) / len;
      let sxy = 0, sxx = 0, syy = 0;
      for (let i = 0; i < len; i++) { sxy += (x[i] - mx) * (y[i] - my); sxx += (x[i] - mx) ** 2; syy += (y[i] - my) ** 2; }
      return sxx && syy ? sxy / Math.sqrt(sxx * syy) : NaN;
    },
    ta_median: (C, site, src, len) => { const w = windowOf(st(C, site), C.k, src, len0(len)); return w ? crMedian(w) : NaN; },
    ta_mode: (C, site, src, len) => { const w = windowOf(st(C, site), C.k, src, len0(len)); return w ? crMode(w) : NaN; },
    ta_percentrank: (C, site, src, len) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len + 1);
      if (!w) return NaN;
      const cur = w[len];
      let c = 0;
      for (let i = 0; i < len; i++) if (w[i] <= cur) c++;
      return 100 * c / len;
    },
    ta_percentile_linear_interpolation: (C, site, src, len, p) => { const w = windowOf(st(C, site), C.k, src, len0(len)); return w ? crPctLin(w, p) : NaN; },
    ta_percentile_nearest_rank: (C, site, src, len, p) => { const w = windowOf(st(C, site), C.k, src, len0(len)); return w ? crPctRank(w, p) : NaN; },
    ta_range: (C, site, src, len) => {
      const s = st(C, site), k = C.k;
      len = len0(len);
      return extreme(sub(s, 'h'), k, src, len, true)[0] - extreme(sub(s, 'l'), k, src, len, false)[0];
    },
    ta_rising: (C, site, src, len) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len + 1);
      if (!w) return false;
      for (let i = 0; i < len; i++) if (!(w[len] > w[i])) return false;
      return true;
    },
    ta_falling: (C, site, src, len) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len + 1);
      if (!w) return false;
      for (let i = 0; i < len; i++) if (!(w[len] < w[i])) return false;
      return true;
    },
    ta_max: (C, site, src) => { const s = st(C, site), p = get(s.m, C.k - 1), v = crNum(src); return put(s, 'm', C.k, p !== p ? v : v !== v ? p : Math.max(p, v))[C.k]; },
    ta_min: (C, site, src) => { const s = st(C, site), p = get(s.m, C.k - 1), v = crNum(src); return put(s, 'm', C.k, p !== p ? v : v !== v ? p : Math.min(p, v))[C.k]; },
    ta_cog: (C, site, src, len) => {
      len = len0(len);
      const w = windowOf(st(C, site), C.k, src, len);
      if (!w) return NaN;
      let num = 0, den = 0;
      for (let i = 0; i < len; i++) { const x = w[len - 1 - i]; num += x * (i + 1); den += x; }
      return den ? -num / den : NaN;
    },
  });

  function pivot(s, k, a, b, c, high) {
    // (source, left, right) or (left, right) on high / low
    let src, left, right;
    if (c === undefined) { src = high ? bars[R.i].high : bars[R.i].low; left = a; right = b; } else { src = a; left = b; right = c; }
    left = Math.round(crNum(left)); right = Math.round(crNum(right));
    const x = put(s, 'x', k, crNum(src));
    const ci = k - right;
    if (!(left >= 0 && right >= 0) || ci - left < 0) return NaN;
    const cv = x[ci];
    if (cv === undefined || cv !== cv) return NaN;
    for (let j = ci - left; j <= k; j++) {
      if (j === ci) continue;
      const v = x[j];
      if (v === undefined || v !== v) return NaN;
      if (high ? v >= cv : v <= cv) return NaN;
    }
    return cv;
  }

  function vwapK(s, k, src, anchor, mult) {
    const t = utcMs(R.i);
    const day = Math.floor(t / 864e5);
    const reset = anchor === undefined ? (k === 0 || day !== get(s.day, k - 1)) : (k === 0 || R.t(anchor));
    put(s, 'day', k, day);
    const v = bars[R.i].volume, x = crNum(src);
    const pv = (reset ? 0 : get(s.pv, k - 1)) + x * v, vv = (reset ? 0 : get(s.vv, k - 1)) + v, p2 = (reset ? 0 : get(s.p2, k - 1)) + x * x * v;
    put(s, 'pv', k, pv); put(s, 'vv', k, vv); put(s, 'p2', k, p2);
    const vw = vv ? pv / vv : NaN;
    if (mult === undefined) return vw;
    const sd = Math.sqrt(Math.max(0, p2 / vv - vw * vw));
    return [vw, vw + mult * sd, vw - mult * sd];
  }

  function sarK(s, k, start, inc, max) {
    const i = R.i, b = bars[i];
    const prev = s.p && s.pk === k - 1 ? s.p : (s.hist && s.hist[k - 1]) || null;
    let { result, maxMin, acc, below } = prev || { result: NaN, maxMin: NaN, acc: NaN, below: null };
    let first = false;
    if (k === 1 && i >= 1) {
      if (b.close > bars[i - 1].close) { below = true; maxMin = b.high; result = bars[i - 1].low; } else { below = false; maxMin = b.low; result = bars[i - 1].high; }
      first = true;
      acc = start;
    }
    if (below === null) { (s.hist || (s.hist = []))[k] = { result, maxMin, acc, below }; return NaN; }
    result = result + acc * (maxMin - result);
    if (below) {
      if (result > b.low) { first = true; below = false; result = Math.max(b.high, maxMin); maxMin = b.low; acc = start; }
    } else if (result < b.high) { first = true; below = true; result = Math.min(b.low, maxMin); maxMin = b.high; acc = start; }
    if (!first) {
      if (below) { if (b.high > maxMin) { maxMin = b.high; acc = Math.min(acc + inc, max); } } else if (b.low < maxMin) { maxMin = b.low; acc = Math.min(acc + inc, max); }
    }
    if (below) { result = Math.min(result, bars[i - 1].low); if (k > 1 && i > 1) result = Math.min(result, bars[i - 2].low); } else { result = Math.max(result, bars[i - 1].high); if (k > 1 && i > 1) result = Math.max(result, bars[i - 2].high); }
    (s.hist || (s.hist = []))[k] = { result, maxMin, acc, below };
    return result;
  }

  // builtin variables with a state (ta.vwap, ta.obv …): per call site
  Object.assign(V, {
    ta_tr: () => trAt(R.i, false),
    ta_vwap: (C, site) => vwapK(st(C, site), C.k, seriesAt('hlc3', R.i)),
    ta_obv: (C, site) => {
      const s = st(C, site), k = C.k, ch = R.i > 0 ? bars[R.i].close - bars[R.i - 1].close : NaN;
      const p = k > 0 ? get(s.c, k - 1) : 0;
      return put(s, 'c', k, (p === p ? p : 0) + (ch === ch ? Math.sign(ch) * bars[R.i].volume : 0))[k];
    },
    ta_accdist: (C, site) => {
      const s = st(C, site), k = C.k, b = bars[R.i];
      const mfm = b.high === b.low ? 0 : ((b.close - b.low) - (b.high - b.close)) / (b.high - b.low);
      const p = k > 0 ? get(s.c, k - 1) : 0;
      return put(s, 'c', k, (p === p ? p : 0) + mfm * b.volume)[k];
    },
    ta_pvt: (C, site) => {
      const s = st(C, site), k = C.k, b = bars[R.i], pc = R.i > 0 ? bars[R.i - 1].close : NaN;
      const p = k > 0 ? get(s.c, k - 1) : 0;
      return put(s, 'c', k, (p === p ? p : 0) + (pc === pc && pc ? (b.close - pc) / pc * b.volume : 0))[k];
    },
    ta_iii: () => { const b = bars[R.i]; return b.high === b.low || !b.volume ? NaN : (2 * b.close - b.high - b.low) / ((b.high - b.low) * b.volume); },
    ta_wad: (C, site) => {
      const s = st(C, site), k = C.k, b = bars[R.i], pc = R.i > 0 ? bars[R.i - 1].close : NaN;
      const trh = Math.max(pc, b.high), trl = Math.min(pc, b.low);
      const ad = pc !== pc ? 0 : b.close > pc ? b.close - trl : b.close < pc ? b.close - trh : 0;
      const p = k > 0 ? get(s.c, k - 1) : 0;
      return put(s, 'c', k, (p === p ? p : 0) + ad)[k];
    },
    ta_wvad: () => { const b = bars[R.i]; return b.high === b.low ? 0 : (b.close - b.open) / (b.high - b.low) * b.volume; },
    ta_nvi: (C, site) => {
      const s = st(C, site), k = C.k, i = R.i;
      const p = k > 0 ? get(s.c, k - 1) : 1;
      const v = i > 0 && bars[i].volume < bars[i - 1].volume ? p + (bars[i].close - bars[i - 1].close) / bars[i - 1].close * p : p;
      return put(s, 'c', k, v === v ? v : 1)[k];
    },
    ta_pvi: (C, site) => {
      const s = st(C, site), k = C.k, i = R.i;
      const p = k > 0 ? get(s.c, k - 1) : 1;
      const v = i > 0 && bars[i].volume > bars[i - 1].volume ? p + (bars[i].close - bars[i - 1].close) / bars[i - 1].close * p : p;
      return put(s, 'c', k, v === v ? v : 1)[k];
    },
  });

  // -------------------------------------------------------------------------------------------- math, casts
  const mathFns = ['abs', 'acos', 'asin', 'atan', 'ceil', 'cos', 'exp', 'floor', 'log', 'log10', 'sign', 'sin', 'sqrt', 'tan', 'tanh', 'sinh', 'cosh'];
  for (const f of mathFns) B[`math_${f}`] = (C, site, x) => Math[f](crNum(x));
  Object.assign(B, {
    math_pow: (C, site, a, b) => Math.pow(crNum(a), crNum(b)),
    math_atan2: (C, site, y, x) => Math.atan2(crNum(y), crNum(x)),
    // the script stops with its own message; log.* lines are not shown (no log panel)
    runtime_error: (C, site, msg) => err(String(msg)),
    log_info: () => {}, log_warning: () => {}, log_error: () => {},
    math_round: (C, site, x, p) => {
      x = crNum(x);
      if (x !== x) return NaN;
      if (p === undefined || crNA(p)) return Math.sign(x) * Math.round(Math.abs(x));
      const f = 10 ** Math.round(p);
      return Math.sign(x) * Math.round(Math.abs(x) * f + 1e-9) / f;
    },
    math_round_to_mintick: (C, site, x) => Math.round(crNum(x) / mintick) * mintick,
    math_todegrees: (C, site, x) => crNum(x) * 180 / Math.PI,
    math_toradians: (C, site, x) => crNum(x) * Math.PI / 180,
    math_max: (C, site, ...xs) => (xs.some(crNA) ? NaN : Math.max(...xs.map(crNum))),
    math_min: (C, site, ...xs) => (xs.some(crNA) ? NaN : Math.min(...xs.map(crNum))),
    math_avg: (C, site, ...xs) => (xs.some(crNA) ? NaN : xs.reduce((a, b) => a + crNum(b), 0) / xs.length),
    math_sum: (C, site, src, len) => sumWin(st(C, site), C.k, src, len0(len), 'x'),
    math_random: (C, site, min = 0, max = 1, seed) => {
      const s = st(C, site);
      if (s.r === undefined) s.r = seed === undefined || crNA(seed) ? 12345 : Math.round(seed);
      s.r = (s.r * 1103515245 + 12345) % 2147483648;
      return min + (s.r / 2147483648) * (max - min);
    },
    nz: (C, site, x, y) => (crNA(x) ? (y === undefined ? (typeof x === 'string' ? '' : 0) : y) : x),
    fixnan: (C, site, x) => { const s = st(C, site); if (!crNA(x)) s.last = x; return crNA(x) ? (s.last === undefined ? NaN : s.last) : x; },
    int: (C, site, x) => (crNA(x) ? NaN : Math.trunc(crNum(x))),
    float: (C, site, x) => (crNA(x) ? NaN : crNum(x)),
    bool: (C, site, x) => R.t(x),
    string: (C, site, x) => x,
    color: (C, site, x) => x,
    label: (C, site, x) => x, line: (C, site, x) => x, box: (C, site, x) => x, table: (C, site, x) => x,
    linefill: (C, site, x) => x, polyline: (C, site, x) => x,
    max_bars_back: () => NaN,
  });

  // -------------------------------------------------------------------------------------------- time
  const timeArg = (t) => (t === undefined ? utcMs(R.i) : crNum(t));
  for (const [f, get2] of [['year', d => d.getUTCFullYear()], ['month', d => d.getUTCMonth() + 1], ['dayofmonth', d => d.getUTCDate()],
    ['dayofweek', d => d.getUTCDay() + 1], ['hour', d => d.getUTCHours()], ['minute', d => d.getUTCMinutes()],
    ['second', d => d.getUTCSeconds()], ['weekofyear', d => crWeek(d)]]) {
    B[f] = (C, site, t, tzArg) => { t = timeArg(t); return t !== t ? NaN : get2(dateOf(t, tzArg)); };
  }
  const tfSecOf = (tf) => {
    if (tf === undefined || tf === '' || crNA(tf)) return tfSec;
    const s = crTfSeconds(String(tf));
    if (!s) err(`unknown timeframe "${tf}"`);
    return s;
  };
  // the start of the period of `sec` seconds that contains UTC ms t (weeks start on Monday, months on the 1st)
  const periodStart = (t, sec) => {
    if (sec >= 28 * 86400) { const d = new Date(t); const mo = Math.round(sec / (30 * 86400)) || 1; const m = d.getUTCFullYear() * 12 + d.getUTCMonth(); const s0 = m - (m % mo); return Date.UTC(Math.floor(s0 / 12), s0 % 12, 1); }
    if (sec >= 7 * 86400 && sec % (7 * 86400) === 0) { const w = sec * 1000, mon = 4 * 864e5; return Math.floor((t - mon) / w) * w + mon; }
    return Math.floor(t / (sec * 1000)) * sec * 1000;
  };
  Object.assign(B, {
    timestamp: (C, site, ...a) => {
      if (a.length === 1 && typeof a[0] === 'string') { const t = Date.parse(a[0]); return t === t ? t : NaN; }
      let off = 0;
      let tz = null;
      if (typeof a[0] === 'string') tz = a.shift();
      const [y, mo, d = 1, h = 0, mi = 0, s = 0] = a.map(crNum);
      const local = Date.UTC(y, mo - 1, d, h, mi, s);
      if (tz !== null) { off = crTzOffset(tz, local); off = crTzOffset(tz, local - off * 1000); }   // the zone's offset at that local time
      return local - off * 1000;
    },
    time: (C, site, tf, session, tzArg, back = 0) => {
      const sec = tfSecOf(tf);
      const j = R.i - Math.round(crNum(back) || 0);
      if (j < 0) return NaN;
      const t = utcMs(j);
      if (session !== undefined && !crNA(session) && !crInSession(t, String(session), tzArg)) return NaN;
      return periodStart(t, sec);
    },
    time_close: (C, site, tf, session, tzArg, back = 0) => {
      const sec = tfSecOf(tf);
      const j = R.i - Math.round(crNum(back) || 0);
      if (j < 0) return NaN;
      const t = utcMs(j);
      if (session !== undefined && !crNA(session) && !crInSession(t, String(session), tzArg)) return NaN;
      return sec >= 28 * 86400 ? (() => { const d = new Date(periodStart(t, sec)); return Date.UTC(d.getUTCFullYear(), d.getUTCMonth() + (Math.round(sec / (30 * 86400)) || 1), 1); })() : periodStart(t, sec) + sec * 1000;
    },
    timeframe_change: (C, site, tf) => {
      if (R.i === 0) return true;
      const sec = tfSecOf(tf);
      return periodStart(utcMs(R.i), sec) !== periodStart(utcMs(R.i - 1), sec);
    },
    timeframe_in_seconds: (C, site, tf) => tfSecOf(tf),
    timeframe_from_seconds: (C, site, s) => crPeriod('', crNum(s)),
    ticker_new: (C, site, prefix, ticker) => `${prefix}:${ticker}`,
    ticker_standard: (C, site, sym) => (sym === undefined ? env.symbol || '' : sym),
    ticker_modify: (C, site, id) => id,
    ticker_inherit: (C, site, from, sym) => sym,
    ticker_heikinashi: (C, site, sym) => `${sym}${HA_MARK}`,
  });

  // -------------------------------------------------------------------------------------------- strings
  Object.assign(B, {
    str_tostring: (C, site, v, fmt) => crToString(v, fmt, mintick),
    str_tonumber: (C, site, s) => { const x = Number(String(s).trim()); return String(s).trim() === '' ? NaN : x; },
    str_format: (C, site, f, ...a) => crFormat(String(f), a, mintick),
    str_format_time: (C, site, t, f = "yyyy-MM-dd'T'HH:mm:ssZ", tzArg) => crFormatTime(crNum(t), String(f), tzArg),
    str_length: (C, site, s) => (crNA(s) ? NaN : String(s).length),
    str_contains: (C, site, s, x) => String(s).includes(String(x)),
    str_startswith: (C, site, s, x) => String(s).startsWith(String(x)),
    str_endswith: (C, site, s, x) => String(s).endsWith(String(x)),
    str_pos: (C, site, s, x) => { const i = String(s).indexOf(String(x)); return i < 0 ? NaN : i; },
    str_replace: (C, site, s, a, b, occ = 0) => {
      s = String(s); a = String(a);
      let i = -1;
      for (let c = 0; c <= occ; c++) { i = s.indexOf(a, i + 1); if (i < 0) return s; }
      return s.slice(0, i) + String(b) + s.slice(i + a.length);
    },
    str_replace_all: (C, site, s, a, b) => String(s).split(String(a)).join(String(b)),
    str_split: (C, site, s, sep) => new CrArray(String(s).split(String(sep))),
    str_substring: (C, site, s, a, b) => String(s).substring(a, b === undefined ? undefined : b),
    str_lower: (C, site, s) => String(s).toLowerCase(),
    str_upper: (C, site, s) => String(s).toUpperCase(),
    str_trim: (C, site, s) => String(s).trim(),
    str_repeat: (C, site, s, k, sep = '') => Array(Math.max(0, Math.round(crNum(k)) || 0)).fill(String(s)).join(String(sep)),
    str_match: (C, site, s, re) => { try { const m = new RegExp(String(re)).exec(String(s)); return m ? m[0] : ''; } catch { return ''; } },
  });

  // -------------------------------------------------------------------------------------------- colors
  Object.assign(B, {
    color_new: (C, site, c, transp = 0) => {
      const p = crParseColor(c);
      if (!p) return null;
      return crRgba(p[0], p[1], p[2], crNA(transp) ? p[3] : 1 - crNum(transp) / 100);
    },
    color_rgb: (C, site, r, g, b, transp = 0) => (crNA(r) || crNA(g) || crNA(b) ? null : crRgba(r, g, b, 1 - (crNA(transp) ? 0 : transp) / 100)),
    color_r: (C, site, c) => (crParseColor(c) || [NaN])[0],
    color_g: (C, site, c) => (crParseColor(c) || [NaN, NaN])[1],
    color_b: (C, site, c) => (crParseColor(c) || [NaN, NaN, NaN])[2],
    color_t: (C, site, c) => { const p = crParseColor(c); return p ? Math.round((1 - p[3]) * 100) : NaN; },
    color_from_gradient: (C, site, v, lo, hi, cl, ch) => {
      const a = crParseColor(cl), b = crParseColor(ch);
      if (!a || !b || crNA(v)) return null;
      const f = hi === lo ? 0 : Math.max(0, Math.min(1, (v - lo) / (hi - lo)));
      return crRgba(a[0] + (b[0] - a[0]) * f, a[1] + (b[1] - a[1]) * f, a[2] + (b[2] - a[2]) * f, a[3] + (b[3] - a[3]) * f);
    },
  });

  // -------------------------------------------------------------------------------------------- inputs
  const inputOnce = (C, site, kind, def, title, opts = {}) => {
    const s = st(C, site);
    if (s.done) return s.v;
    s.done = true;
    const k = 'in_' + keyFor(title, 'input');
    let v = inputValues[k] !== undefined ? inputValues[k] : def;
    const e = { k, l: String(title || `Input ${out.inputs.length + 1}`), d: def };
    if (opts.options) e.opts = opts.options;
    if (kind === 'color') e.type = 'color';
    if (kind === 'source') e.opts = SRC_NAMES;
    if (opts.min !== undefined && !crNA(opts.min)) e.min = opts.min;
    if (opts.max !== undefined && !crNA(opts.max)) e.max = opts.max;
    if (opts.step !== undefined && !crNA(opts.step)) e.step = opts.step;
    if (kind === 'int' || kind === 'float') v = Number(v);
    if (kind === 'int') v = Math.round(v);
    if (kind === 'bool') v = v === true || v === 'true';
    if (kind === 'enum') { e.opts = opts.options; e.labels = opts.labels; }
    if (!R.sub) out.inputs.push(e);
    s.v = v;
    return v;
  };
  const optsOf = (a) => (Array.isArray(a) ? a : a instanceof CrArray ? a.a : null);
  const numInput = (kind) => (C, site, def, title, minval, maxval, step, tooltip, inline, group, confirm, display, options) => {
    const o = optsOf(minval) || optsOf(options);
    return inputOnce(C, site, kind, def, title, o ? { options: o } : { min: minval, max: maxval, step });
  };
  Object.assign(B, {
    input: (C, site, def, title) => {
      if (typeof def === 'string' && SRC_NAMES.includes(def)) return B.input_source(C, site, def, title);
      const kind = typeof def === 'boolean' ? 'bool' : typeof def === 'number' ? 'float' : crParseColor(def) && /^#|^rgb/.test(def) ? 'color' : 'string';
      return inputOnce(C, site, kind, def, title);
    },
    input_int: numInput('int'),
    input_float: numInput('float'),
    input_bool: (C, site, def, title) => inputOnce(C, site, 'bool', !!def, title),
    input_string: (C, site, def, title, options) => inputOnce(C, site, 'string', def, title, { options: optsOf(options) }),
    input_color: (C, site, def, title) => inputOnce(C, site, 'color', def, title),
    input_source: (C, site, def, title) => {
      const name = typeof def === 'string' && SRC_NAMES.includes(def) ? def : 'close';
      const v = inputOnce(C, site, 'source', name, title);
      return seriesAt(SRC_NAMES.includes(v) ? v : name, R.i);
    },
    input_timeframe: (C, site, def, title, options) => inputOnce(C, site, 'string', def ?? '', title, { options: optsOf(options) }),
    input_symbol: (C, site, def, title) => inputOnce(C, site, 'string', def ?? '', title),
    input_session: (C, site, def, title, options) => inputOnce(C, site, 'string', def ?? '', title, { options: optsOf(options) }),
    input_price: (C, site, def, title) => inputOnce(C, site, 'float', def, title),
    input_time: (C, site, def, title) => inputOnce(C, site, 'float', def, title),
    input_text_area: (C, site, def, title) => inputOnce(C, site, 'string', def ?? '', title),
    input_enum: (C, site, def, title, options) => {
      const en = String(def).split('.')[0];
      const fields = enums[en] || [];
      const vals = optsOf(options) || fields.map(f => `${en}.${f.name}`);
      const labels = vals.map(v => (fields.find(f => `${en}.${f.name}` === v) || {}).title || v);
      const chosen = inputOnce(C, site, 'enum', (fields.find(f => `${en}.${f.name}` === def) || {}).title || def, title, { options: labels, labels });
      const i = labels.indexOf(chosen);
      return i >= 0 ? vals[i] : def;
    },
  });

  // -------------------------------------------------------------------------------------------- outputs
  const PALETTE = ['#2962ff', '#ff6d00', '#26a69a', '#e040fb', '#ffeb3b'];
  const plotAt = [], shapeAt = [], fillAt = [], bgAt = [], barAt = [], candleAt = [], hlineAt = [];
  const order = [];   // outputs in the order their calls appear (first bar)
  const colorOf = (c) => (crNA(c) || c === false ? null : String(c));
  const num = (v) => { const x = crNum(v); return x === x && Number.isFinite(x) ? x : null; };
  const shown = (display) => display === undefined || crNA(display) || (crNum(display) & 1) === 1;
  const series = () => new Array(n).fill(null);

  Object.assign(B, {
    indicator: (C, site, title, shorttitle, overlay, format, precision, scale, mbb, timeframe, gaps, z, maxLines, maxLabels, maxBoxes, calcBars, maxPolys) => {
      if (R.i > 0 || R.sub) return;
      out.meta.name = String(title ?? 'Custom');
      out.meta.overlay = !!overlay;
      if (precision !== undefined && Number.isFinite(+precision)) out.meta.precision = +precision;
      if (format === 'volume') out.meta.format = 'volume';
      R.max = { lines: maxLines, labels: maxLabels, boxes: maxBoxes, polylines: maxPolys };
    },
    library: () => err('a library cannot be added to the chart: paste the functions you use into a script'),
    plot: (C, site, v, title, color, width, style, trackprice, histbase, offset, join, editable, showLast, display) => {
      let p = plotAt[site];
      if (!p) {
        const i = order.filter(x => x.kind === 'plot').length;
        p = plotAt[site] = {
          kind: 'plot', k: keyFor(title, 'plot'), title: title || `Plot ${i + 1}`, colorsArr: series(), data: series(),
          width: crNum(width) || 1, style: crStyle(style), offset: Math.round(crNum(offset) || 0),
          showLast: crNA(showLast) ? null : showLast, shown: shown(display), fallback: PALETTE[i % PALETTE.length],
        };
        order.push(p);
      }
      p.data[R.i] = num(v);
      p.colorsArr[R.i] = color === undefined ? p.fallback : colorOf(color);
      return p;
    },
    hline: (C, site, price, title, color, linestyle, linewidth, editable, display) => {
      let h = hlineAt[site];
      if (!h) {
        h = hlineAt[site] = { kind: 'hline', value: crNum(price), color: color === undefined ? '#787b86' : colorOf(color), title: title || String(price), style: linestyle || 'dashed', width: crNum(linewidth) || 1, shown: shown(display) };
        order.push(h);
      }
      return h;
    },
    fill: (C, site, a, b, c3, c4, c5, c6, c7, c8, c9, c10, c11) => {
      let f = fillAt[site];
      const grad = typeof c3 === 'number' || (typeof c4 === 'number' && !crNA(c4) && typeof c5 !== 'boolean');
      if (!f) {
        if (!a || !b || !(a.kind === 'plot' || a.kind === 'hline') || !(b.kind === 'plot' || b.kind === 'hline')) err('fill() needs two plots or two hlines');
        const title = grad ? c7 : c4;
        f = fillAt[site] = { kind: 'fill', a, b, k: keyFor(title, 'fill'), title: title || `Fill${fillAt.filter(Boolean).length ? ` ${fillAt.filter(Boolean).length + 1}` : ''}`, gradient: grad, colorsArr: series(), top: series(), bottom: series(), topArr: series(), bottomArr: series() };
        order.push(f);
      }
      if (grad) {
        f.top[R.i] = num(c3); f.bottom[R.i] = num(c4);
        f.topArr[R.i] = colorOf(c5); f.bottomArr[R.i] = colorOf(c6);
      } else f.colorsArr[R.i] = c3 === undefined ? 'rgba(41,98,255,0.15)' : colorOf(c3);
      return f;
    },
    plotshape: (C, site, v, title, style, location, color, offset, text, textcolor, editable, size, showLast, display) => shapeOut(site, {
      v, title, shape: style || 'xcross', location, color, offset, text, textcolor, size, showLast, display,
    }),
    plotchar: (C, site, v, title, ch, location, color, offset, text, textcolor, editable, size, showLast, display) => shapeOut(site, {
      v, title, shape: 'char', char: ch === undefined ? '★' : String(ch), location, color, offset, text, textcolor, size, showLast, display,
    }),
    plotarrow: (C, site, v, title, up, down, offset) => {
      const x = crNum(v);
      shapeOut(site * 2, { v: x > 0, title: (title || 'Arrow') + ' up', shape: 'arrowup', location: 'belowbar', color: up === undefined ? '#4caf50' : up, offset });
      shapeOut(site * 2 + 1, { v: x < 0, title: (title || 'Arrow') + ' down', shape: 'arrowdown', location: 'abovebar', color: down === undefined ? '#ff5252' : down, offset });
    },
    plotcandle: (C, site, o, h, l, c, title, color, wick, editable, showLast, border, display) => candleOut(site, { o, h, l, c, title, color, wick, border, display, bar: false }),
    plotbar: (C, site, o, h, l, c, title, color, editable, showLast, display) => candleOut(site, { o, h, l, c, title, color, wick: color, border: color, display, bar: true }),
    bgcolor: (C, site, color, offset, editable, showLast, title) => {
      let g = bgAt[site];
      if (!g) { g = bgAt[site] = { kind: 'bg', title: title || 'Background', colorsArr: series(), offset: Math.round(crNum(offset) || 0) }; order.push(g); }
      g.colorsArr[R.i] = colorOf(color);
    },
    barcolor: (C, site, color, offset, editable, showLast, title) => {
      let g = barAt[site];
      if (!g) { g = barAt[site] = { kind: 'bar', title: title || 'Bar color', colorsArr: series(), offset: Math.round(crNum(offset) || 0) }; order.push(g); }
      g.colorsArr[R.i] = colorOf(color);
    },
    alertcondition: (C, site, cond, title, message) => {
      let a = shapeAt[site];
      if (!a) {
        a = shapeAt[site] = { kind: 'shape', hidden: true, k: keyFor(title, 'alert'), title: title || 'Alert condition', message: message || '', data: series(), shape: 'circle', location: 'abovebar', colorsArr: series() };
        order.push(a);
      }
      a.data[R.i] = R.t(cond);
    },
    alert: (C, site, message) => {
      let a = R.alertOut;
      if (!a) {
        a = R.alertOut = { kind: 'shape', hidden: true, k: keyFor('alert calls', 'alert'), title: 'Alert function calls', data: series(), shape: 'circle', location: 'abovebar', colorsArr: series(), messages: [] };
        order.push(a);
      }
      a.data[R.i] = true;
      a.last = String(message ?? '');
    },
  });

  function shapeOut(site, o) {
    let s = shapeAt[site];
    const loc = String(o.location || 'abovebar');
    if (!s) {
      s = shapeAt[site] = {
        kind: 'shape', k: keyFor(o.title, 'shape'), title: o.title || 'Shape', shape: String(o.shape), char: o.char,
        location: loc, text: crNA(o.text) ? '' : String(o.text ?? ''), textColor: crNA(o.textcolor) ? null : o.textcolor ?? null,
        size: String(o.size || 'auto'), data: series(), values: loc === 'absolute' ? series() : null, colorsArr: series(),
        offset: Math.round(crNum(o.offset) || 0), showLast: crNA(o.showLast) ? null : o.showLast, shown: shown(o.display),
      };
      order.push(s);
    }
    if (loc === 'absolute') { const x = num(o.v); s.data[R.i] = x !== null; s.values[R.i] = x; } else s.data[R.i] = R.t(o.v);
    s.colorsArr[R.i] = o.color === undefined ? '#2962ff' : colorOf(o.color);
  }

  function candleOut(site, o) {
    let c = candleAt[site];
    if (!c) {
      c = candleAt[site] = { kind: 'candle', title: o.title || 'Candles', bar: o.bar, o: series(), h: series(), l: series(), c: series(), colorsArr: series(), wickArr: series(), borderArr: series(), shown: shown(o.display) };
      order.push(c);
    }
    c.o[R.i] = num(o.o); c.h[R.i] = num(o.h); c.l[R.i] = num(o.l); c.c[R.i] = num(o.c);
    const up = num(o.c) >= num(o.o);
    const dflt = up ? '#26a69a' : '#ef5350';
    c.colorsArr[R.i] = o.color === undefined ? dflt : colorOf(o.color);
    c.wickArr[R.i] = o.wick === undefined ? (o.color === undefined ? dflt : colorOf(o.color)) : colorOf(o.wick);
    c.borderArr[R.i] = o.border === undefined ? c.colorsArr[R.i] : colorOf(o.border);
  }

  // per-bar colors -> one color, or the array (na = transparent)
  const colors = (arr, fallback) => {
    let first, same = true;
    for (let i = 0; i < arr.length; i++) {
      const c = arr[i];
      if (first === undefined) first = c;
      else if (c !== first) { same = false; break; }
    }
    if (same) return { color: first || CR_NA_COLOR, colors: first ? null : null, allNa: !first };
    return { color: fallback || first || CR_NA_COLOR, colors: arr.map(c => c || CR_NA_COLOR) };
  };
  const shift = (arr, off) => {
    if (!off) return arr;
    const r = new Array(arr.length).fill(null);
    for (let i = 0; i < arr.length; i++) { const j = i + off; if (j >= 0 && j < arr.length) r[j] = arr[i]; }
    return r;
  };
  const lastOnly = (arr, k) => (k == null || !(k > 0) ? arr : arr.map((v, i) => (i >= arr.length - k ? v : null)));

  function finish() {
    for (const o of order) {
      if (o.kind === 'plot') {
        const c = colors(o.colorsArr);
        o.out = {
          k: o.k, title: o.title, color: c.color, colors: c.colors, width: o.width, style: o.style,
          data: lastOnly(shift(o.data, o.offset), o.showLast),
        };
        if (c.colors) o.out.colors = shift(c.colors, o.offset).map(x => x || CR_NA_COLOR);
        if (o.shown) out.plots.push(o.out);
      } else if (o.kind === 'hline') {
        if (o.shown) out.hlines.push({ value: o.value, color: o.color || CR_NA_COLOR, title: o.title, style: o.style, width: o.width });
      } else if (o.kind === 'fill') {
        const side = (x) => (x.kind === 'hline' ? new Array(n).fill(x.value) : (x.out ? x.out.data : x.data));
        if (o.gradient) {
          const tc = colors(o.topArr), bc = colors(o.bottomArr);
          out.fills.push({ k: o.k, title: o.title, a: side(o.a), b: side(o.b), gradient: true, top: o.top, bottom: o.bottom, topColor: tc.color, topColors: tc.colors, bottomColor: bc.color, bottomColors: bc.colors });
        } else {
          const c = colors(o.colorsArr);
          out.fills.push({ k: o.k, title: o.title, a: side(o.a), b: side(o.b), color: c.color, colors: c.colors });
        }
      } else if (o.kind === 'shape') {
        const c = colors(o.colorsArr);
        const sh = {
          k: o.k, title: o.title, location: o.location, color: c.color, colors: c.colors, shape: o.shape, text: o.text || '',
          textColor: o.textColor || null, size: o.size || 'auto', data: lastOnly(shift(o.data, o.offset || 0), o.showLast).map(Boolean),
        };
        if (o.values) sh.values = shift(o.values, o.offset || 0);
        if (o.char) sh.char = o.char;
        if (o.hidden || o.shown === false) sh.hidden = true;
        if (o.message) sh.message = o.message;
        out.shapes.push(sh);
      } else if (o.kind === 'bg') {
        out.bgcolors.push({ title: o.title, colors: shift(o.colorsArr, o.offset).map(x => x || null) });
      } else if (o.kind === 'bar') {
        out.barcolors.push({ title: o.title, colors: shift(o.colorsArr, o.offset).map(x => x || null) });
      } else if (o.kind === 'candle' && o.shown) {
        out.candles.push({ title: o.title, bar: o.bar, o: o.o, h: o.h, l: o.l, c: o.c, colors: o.colorsArr, wickColors: o.wickArr, borderColors: o.borderArr });
      }
    }
    if (R.finishObjects) R.finishObjects();
    if (R.finishStrategy) R.finishStrategy();
    for (const k of ['bgcolors', 'barcolors', 'candles']) if (!out[k].length) delete out[k];
    if (!out.objects) delete out.objects;
    if (!out.strategy) delete out.strategy;
    return out;
  }

  // -------------------------------------------------------------------------------------------- collections
  crCollections(R, B, err, CrArray, CrMap, CrMatrix);

  // -------------------------------------------------------------------------------------------- drawings, other data
  if (typeof crDrawings === 'function') crDrawings(R, B, V, err, { CrArray, CrPoint, utcMs, colorOf, n, tz, tfSec });
  if (typeof crSecurity === 'function') crSecurity(R, B, err, { factory, inputValues, env, utcMs, tfSec, newCtx, crRuntime });
  if (typeof crStrategy === 'function') crStrategy(R, B, V, err, { utcMs, n, mintick });

  R.run = () => {
    const main = factory(R);
    const C0 = newCtx();
    R.C0 = C0;
    try {
      for (let i = 0; i < n; i++) {
        R.i = i;
        if (R.beforeBar) R.beforeBar(i);
        main(C0);
        if (R.afterBar) R.afterBar(i);
      }
    } catch (e) {
      if (e instanceof CompatError) throw e;
      throw new CompatError(String(e && e.message || e), R.ln);
    }
    return finish();
  };
  return R;
}

// ------------------------------------------------------------------------------------------------ collections
function crCollections(R, B, err, CrArray, CrMap, CrMatrix) {
  const arr = (id) => { if (!(id instanceof CrArray)) err('this is not an array (na or another type)'); return id.a; };
  const idx = (a, i) => {
    i = Math.trunc(i);
    if (i < 0) i += a.length;
    if (!(i >= 0 && i < a.length)) err(`array index ${i} is out of bounds (size ${a.length})`);
    return i;
  };
  const nums = (a) => a.filter(x => typeof x === 'number' && x === x);
  const make = (C, site, size = 0, v = NaN) => new CrArray(new Array(Math.max(0, Math.round(size) || 0)).fill(v === undefined ? NaN : v));
  for (const t of ['', '_float', '_int', '_bool', '_string', '_color', '_line', '_label', '_box', '_table', '_linefill']) {
    B[`array_new${t}`] = (C, site, size, v) => make(C, site, size, v === undefined ? (t === '_bool' ? false : NaN) : v);
  }
  const cmp = (o) => (o === 'descending' ? (x, y) => (y > x ? 1 : y < x ? -1 : 0) : (x, y) => (x > y ? 1 : x < y ? -1 : 0));
  const variance = (a, biased = true) => { const v = nums(a); if (!v.length) return NaN; const m = v.reduce((x, y) => x + y, 0) / v.length; return v.reduce((x, y) => x + (y - m) ** 2, 0) / (biased ? v.length : v.length - 1); };
  Object.assign(B, {
    array_from: (C, site, ...xs) => new CrArray(xs),
    array_push: (C, site, id, v) => { arr(id).push(v); },
    array_pop: (C, site, id) => { const a = arr(id); if (!a.length) err('array.pop() on an empty array'); return a.pop(); },
    array_shift: (C, site, id) => { const a = arr(id); if (!a.length) err('array.shift() on an empty array'); return a.shift(); },
    array_unshift: (C, site, id, v) => { arr(id).unshift(v); },
    array_get: (C, site, id, i) => { const a = arr(id); return a[idx(a, i)]; },
    array_set: (C, site, id, i, v) => { const a = arr(id); a[idx(a, i)] = v; },
    array_size: (C, site, id) => (id instanceof CrArray ? id.a.length : NaN),
    array_clear: (C, site, id) => { arr(id).length = 0; },
    array_insert: (C, site, id, i, v) => { const a = arr(id); i = Math.trunc(i); if (i < 0) i += a.length; if (!(i >= 0 && i <= a.length)) err(`array index ${i} is out of bounds`); a.splice(i, 0, v); },
    array_remove: (C, site, id, i) => { const a = arr(id); return a.splice(idx(a, i), 1)[0]; },
    array_slice: (C, site, id, a2, b2) => new CrArray(arr(id).slice(a2, b2)),
    array_concat: (C, site, a, b) => { arr(a).push(...arr(b)); return a; },
    array_copy: (C, site, id) => new CrArray(arr(id).slice()),
    array_fill: (C, site, id, v, a2 = 0, b2) => { const a = arr(id); a.fill(v, a2, b2 === undefined ? a.length : b2); },
    array_includes: (C, site, id, v) => arr(id).includes(v),
    array_indexof: (C, site, id, v) => arr(id).indexOf(v),
    array_lastindexof: (C, site, id, v) => arr(id).lastIndexOf(v),
    array_sum: (C, site, id) => { const v = nums(arr(id)); return v.length ? v.reduce((x, y) => x + y, 0) : NaN; },
    array_avg: (C, site, id) => { const v = nums(arr(id)); return v.length ? v.reduce((x, y) => x + y, 0) / v.length : NaN; },
    array_min: (C, site, id, nth = 0) => { const v = nums(arr(id)).sort((x, y) => x - y); return v.length > nth ? v[nth] : NaN; },
    array_max: (C, site, id, nth = 0) => { const v = nums(arr(id)).sort((x, y) => y - x); return v.length > nth ? v[nth] : NaN; },
    array_median: (C, site, id) => { const v = nums(arr(id)); return v.length ? crMedian(v) : NaN; },
    array_mode: (C, site, id) => { const v = nums(arr(id)); return v.length ? crMode(v) : NaN; },
    array_stdev: (C, site, id, biased = true) => Math.sqrt(variance(arr(id), biased)),
    array_variance: (C, site, id, biased = true) => variance(arr(id), biased),
    array_range: (C, site, id) => { const v = nums(arr(id)); return v.length ? Math.max(...v) - Math.min(...v) : NaN; },
    array_sort: (C, site, id, o) => { arr(id).sort(cmp(o)); },
    array_sort_indices: (C, site, id, o) => { const a = arr(id), c = cmp(o); return new CrArray(a.map((_, i) => i).sort((x, y) => c(a[x], a[y]))); },
    array_reverse: (C, site, id) => { arr(id).reverse(); },
    array_first: (C, site, id) => { const a = arr(id); if (!a.length) err('array.first() on an empty array'); return a[0]; },
    array_last: (C, site, id) => { const a = arr(id); if (!a.length) err('array.last() on an empty array'); return a[a.length - 1]; },
    array_join: (C, site, id, sep = '') => arr(id).map(x => crToString(x)).join(String(sep)),
    array_every: (C, site, id) => arr(id).every(x => R.t(x)),
    array_some: (C, site, id) => arr(id).some(x => R.t(x)),
    array_abs: (C, site, id) => new CrArray(arr(id).map(x => Math.abs(x))),
    array_standardize: (C, site, id) => { const a = arr(id), v = nums(a), m = v.reduce((x, y) => x + y, 0) / v.length, sd = Math.sqrt(variance(a)); return new CrArray(a.map(x => (x - m) / sd)); },
    array_covariance: (C, site, a, b, biased = true) => {
      const x = arr(a), y = arr(b), k = Math.min(x.length, y.length);
      if (!k) return NaN;
      const mx = x.slice(0, k).reduce((p, q) => p + q, 0) / k, my = y.slice(0, k).reduce((p, q) => p + q, 0) / k;
      let s = 0; for (let i = 0; i < k; i++) s += (x[i] - mx) * (y[i] - my);
      return s / (biased ? k : k - 1);
    },
    array_percentrank: (C, site, id, i) => { const a = arr(id), v = a[idx(a, i)]; return 100 * a.filter(x => x <= v).length / a.length; },
    array_percentile_linear_interpolation: (C, site, id, p) => crPctLin(nums(arr(id)), p),
    array_percentile_nearest_rank: (C, site, id, p) => crPctRank(nums(arr(id)), p),
    array_binary_search: (C, site, id, v) => arr(id).indexOf(v),
    array_binary_search_leftmost: (C, site, id, v) => { const a = arr(id); let i = 0; while (i < a.length && a[i] < v) i++; return i - (a[i] === v ? 0 : 1); },
    array_binary_search_rightmost: (C, site, id, v) => { const a = arr(id); let i = 0; while (i < a.length && a[i] <= v) i++; return i; },
  });
  const mp = (id) => { if (!(id instanceof CrMap)) err('this is not a map'); return id.m; };
  Object.assign(B, {
    map_new: () => new CrMap(),
    map_put: (C, site, id, k, v) => { const m = mp(id), old = m.get(k); m.set(k, v); return old === undefined ? NaN : old; },
    map_get: (C, site, id, k) => { const v = mp(id).get(k); return v === undefined ? NaN : v; },
    map_contains: (C, site, id, k) => mp(id).has(k),
    map_remove: (C, site, id, k) => { const m = mp(id), old = m.get(k); m.delete(k); return old === undefined ? NaN : old; },
    map_size: (C, site, id) => mp(id).size,
    map_clear: (C, site, id) => { mp(id).clear(); },
    map_keys: (C, site, id) => new CrArray([...mp(id).keys()]),
    map_values: (C, site, id) => new CrArray([...mp(id).values()]),
    map_copy: (C, site, id) => new CrMap(new Map(mp(id))),
    map_put_all: (C, site, id, b) => { for (const [k, v] of mp(b)) mp(id).set(k, v); },
  });
  const mx = (id) => { if (!(id instanceof CrMatrix)) err('this is not a matrix'); return id.d; };
  const cell = (d, r, c) => { if (!(r >= 0 && r < d.length && c >= 0 && c < (d[0] || []).length)) err(`matrix cell (${r}, ${c}) is out of bounds`); };
  const fromRows = (rows) => { const m = new CrMatrix(0, 0, NaN); m.d = rows; return m; };
  const allNums = (d) => nums(d.flat());
  Object.assign(B, {
    matrix_new: (C, site, r = 0, c = 0, v = NaN) => new CrMatrix(Math.max(0, Math.round(r)), Math.max(0, Math.round(c)), v),
    matrix_get: (C, site, id, r, c) => { const d = mx(id); cell(d, r, c); return d[r][c]; },
    matrix_set: (C, site, id, r, c, v) => { const d = mx(id); cell(d, r, c); d[r][c] = v; },
    matrix_rows: (C, site, id) => mx(id).length,
    matrix_columns: (C, site, id) => (mx(id)[0] || []).length,
    matrix_elements_count: (C, site, id) => mx(id).length * (mx(id)[0] || []).length,
    matrix_row: (C, site, id, r) => new CrArray(mx(id)[r].slice()),
    matrix_col: (C, site, id, c) => new CrArray(mx(id).map(row => row[c])),
    matrix_add_row: (C, site, id, r, a) => { const d = mx(id); const cols = (d[0] || []).length; d.splice(r === undefined ? d.length : r, 0, a ? arr(a).slice() : new Array(cols).fill(NaN)); },
    matrix_add_col: (C, site, id, c, a) => { const d = mx(id); d.forEach((row, i) => row.splice(c === undefined ? row.length : c, 0, a ? arr(a)[i] : NaN)); },
    matrix_remove_row: (C, site, id, r) => new CrArray(mx(id).splice(r === undefined ? mx(id).length - 1 : r, 1)[0] || []),
    matrix_remove_col: (C, site, id, c) => new CrArray(mx(id).map(row => row.splice(c === undefined ? row.length - 1 : c, 1)[0])),
    matrix_fill: (C, site, id, v, r0 = 0, r1, c0 = 0, c1) => { const d = mx(id); for (let r = r0; r < (r1 ?? d.length); r++) for (let c = c0; c < (c1 ?? d[r].length); c++) d[r][c] = v; },
    matrix_copy: (C, site, id) => fromRows(mx(id).map(r => r.slice())),
    matrix_transpose: (C, site, id) => { const d = mx(id); return fromRows((d[0] || []).map((_, c) => d.map(r => r[c]))); },
    matrix_reverse: (C, site, id) => { const d = mx(id); d.reverse(); d.forEach(r => r.reverse()); },
    matrix_swap_rows: (C, site, id, a, b) => { const d = mx(id); [d[a], d[b]] = [d[b], d[a]]; },
    matrix_swap_columns: (C, site, id, a, b) => { for (const r of mx(id)) [r[a], r[b]] = [r[b], r[a]]; },
    matrix_reshape: (C, site, id, r, c) => { const f = mx(id).flat(); id.d = Array.from({ length: r }, (_, i) => f.slice(i * c, i * c + c)); },
    matrix_avg: (C, site, id) => { const v = allNums(mx(id)); return v.length ? v.reduce((x, y) => x + y, 0) / v.length : NaN; },
    matrix_min: (C, site, id) => { const v = allNums(mx(id)); return v.length ? Math.min(...v) : NaN; },
    matrix_max: (C, site, id) => { const v = allNums(mx(id)); return v.length ? Math.max(...v) : NaN; },
    matrix_median: (C, site, id) => { const v = allNums(mx(id)); return v.length ? crMedian(v) : NaN; },
    matrix_sum: (C, site, a, b) => fromRows(mx(a).map((r, i) => r.map((x, j) => x + (b instanceof CrMatrix ? b.d[i][j] : b)))),
    matrix_diff: (C, site, a, b) => fromRows(mx(a).map((r, i) => r.map((x, j) => x - (b instanceof CrMatrix ? b.d[i][j] : b)))),
    matrix_mult: (C, site, a, b) => {
      const A = mx(a);
      if (!(b instanceof CrMatrix)) return b instanceof CrArray ? new CrArray(A.map(r => r.reduce((s, x, j) => s + x * b.a[j], 0))) : fromRows(A.map(r => r.map(x => x * b)));
      const Bd = b.d;
      return fromRows(A.map(r => (Bd[0] || []).map((_, j) => r.reduce((s, x, k) => s + x * Bd[k][j], 0))));
    },
  });
}

// ------------------------------------------------------------------------------------------------ helpers
function crMintick(bars) {
  let d = 0;
  for (let i = Math.max(0, bars.length - 200); i < bars.length; i++) {
    for (const v of [bars[i].open, bars[i].high, bars[i].low, bars[i].close]) {
      const s = String(v);
      const k = s.includes('e-') ? Number(s.split('e-')[1]) : (s.split('.')[1] || '').length;
      if (k > d) d = k;
    }
  }
  return 10 ** -Math.min(d, 10);
}
function crTicker(sym) { const s = String(sym || ''); return (s.includes(':') ? s.split(':').pop() : s).toUpperCase(); }
const CR_QUOTES = ['USDT', 'USDC', 'FDUSD', 'BUSD', 'TUSD', 'USD', 'BTC', 'ETH', 'BNB', 'EUR', 'TRY'];
function crQuote(t) { return CR_QUOTES.find(q => t.endsWith(q) && t.length > q.length) || ''; }
function crBase(t) { const q = crQuote(t); return q ? t.slice(0, -q.length) : t; }
// '1', '60', '240', 'D', '1D', 'W', 'M', '3M', '1S', '15S', '1h', '4h', '1d' … -> seconds
function crTfSeconds(tf) {
  const s = String(tf).trim();
  let m = /^(\d+)?\s*([SDWM])$/i.exec(s);
  if (m && /[SDWM]/.test(m[2])) {
    const k = Number(m[1] || 1), u = m[2];
    if (u === 'S' || u === 's') return k;
    if (u === 'D' || u === 'd') return k * 86400;
    if (u === 'W' || u === 'w') return k * 7 * 86400;
    if (u === 'M') return k * 30 * 86400;
  }
  m = /^(\d+)$/.exec(s);
  if (m) return Number(m[1]) * 60;
  m = /^(\d+)\s*(s|m|h|d|w)$/.exec(s);
  if (m) return Number(m[1]) * { s: 1, m: 60, h: 3600, d: 86400, w: 604800 }[m[2]];
  m = /^(\d+)\s*(M)$/.exec(s);
  if (m) return Number(m[1]) * 30 * 86400;
  return 0;
}
// seconds -> the language's period string: '1' … '1440' minutes, '1D', '1W', '1M', '30S'
function crPeriod(tfId, sec) {
  if (sec < 60) return `${sec}S`;
  if (sec < 86400) return String(Math.round(sec / 60));
  if (sec >= 28 * 86400) { const k = Math.round(sec / (30 * 86400)) || 1; return k === 1 ? 'M' : `${k}M`; }
  if (sec >= 7 * 86400 && sec % (7 * 86400) === 0) { const k = sec / (7 * 86400); return k === 1 ? 'W' : `${k}W`; }
  const k = Math.round(sec / 86400);
  return k === 1 ? 'D' : `${k}D`;
}
function crMult(sec) {
  if (sec < 60) return sec;
  if (sec < 86400) return Math.round(sec / 60);
  if (sec >= 28 * 86400) return Math.round(sec / (30 * 86400)) || 1;
  if (sec >= 7 * 86400 && sec % (7 * 86400) === 0) return sec / (7 * 86400);
  return Math.round(sec / 86400);
}
// "UTC+3", "GMT-5", "+03:00", "Etc/UTC", "America/New_York" -> seconds east of UTC at the time `at` (ms; daylight
// saving time of a named zone follows the date), now when not given. Named zones: one formatter per zone, the
// offsets kept per hour.
const crTzFixed = new Map(), crTzFmt = new Map(), crTzHour = new Map();
function crTzOffset(tz, at) {
  if (tz === undefined || tz === null || tz === '' || (typeof tz === 'number' && tz !== tz)) return 0;
  const s = String(tz);
  let fixed = crTzFixed.get(s);
  if (fixed === undefined) {
    const m = /^(?:UTC|GMT)?\s*([+-])(\d{1,2})(?::?(\d{2}))?$/i.exec(s);
    fixed = m ? (m[1] === '-' ? -1 : 1) * (Number(m[2]) * 3600 + Number(m[3] || 0) * 60) : /^(UTC|GMT|Etc\/UTC|Etc\/GMT)$/i.test(s) ? 0 : null;
    if (crTzFixed.size < 1000) crTzFixed.set(s, fixed);
  }
  if (fixed !== null) return fixed;
  let fmt = crTzFmt.get(s);
  if (fmt === undefined) {
    try { fmt = new Intl.DateTimeFormat('en-US', { timeZone: s, timeZoneName: 'shortOffset' }); } catch { fmt = false; /* an unknown zone: UTC */ }
    if (crTzFmt.size < 200) crTzFmt.set(s, fmt);
  }
  if (!fmt) return 0;
  const t = at === undefined || at !== at ? Date.now() : at;
  const key = `${s}|${Math.floor(t / 3600000)}`;
  let off = crTzHour.get(key);
  if (off === undefined) {
    const p = fmt.formatToParts(new Date(t)).find(x => x.type === 'timeZoneName');
    const m = /GMT([+-])(\d{1,2})(?::(\d{2}))?/.exec(p ? p.value : '');
    off = m ? (m[1] === '-' ? -1 : 1) * (Number(m[2]) * 3600 + Number(m[3] || 0) * 60) : 0;
    if (crTzHour.size > 200000) crTzHour.clear();
    crTzHour.set(key, off);
  }
  return off;
}
function crWeek(d) {
  const t = new Date(Date.UTC(d.getUTCFullYear(), d.getUTCMonth(), d.getUTCDate()));
  const day = t.getUTCDay() || 7;
  t.setUTCDate(t.getUTCDate() + 4 - day);
  const y0 = new Date(Date.UTC(t.getUTCFullYear(), 0, 1));
  return Math.ceil(((t - y0) / 864e5 + 1) / 7);
}
// "0930-1600", "0930-1600:23456", "24x7"
function crInSession(t, sess, tzArg) {
  if (!sess || sess === '24x7') return true;
  const d = new Date(t + crTzOffset(tzArg, t) * 1000);
  return sess.split(',').some(part => {
    const m = /^(\d{2})(\d{2})-(\d{2})(\d{2})(?::(\d+))?$/.exec(part.trim());
    if (!m) return true;
    if (m[5] && !m[5].includes(String(d.getUTCDay() + 1))) return false;
    const x = d.getUTCHours() * 60 + d.getUTCMinutes(), a = Number(m[1]) * 60 + Number(m[2]), b = Number(m[3]) * 60 + Number(m[4]);
    return a <= b ? x >= a && x < b : x >= a || x < b;
  });
}
function crStyle(s) {
  const v = String(s || 'line');
  if (v === 'linebr' || v === 'line') return 'line';
  if (v.startsWith('stepline')) return 'stepline';
  if (v === 'areabr') return 'area';
  return ['histogram', 'columns', 'area', 'circles', 'cross'].includes(v) ? v : 'line';
}
function crMedian(w) { const v = w.slice().sort((a, b) => a - b), k = v.length >> 1; return v.length % 2 ? v[k] : (v[k - 1] + v[k]) / 2; }
function crMode(w) {
  const c = new Map();
  let best = NaN, bc = 0;
  for (const x of w) { const k = (c.get(x) || 0) + 1; c.set(x, k); if (k > bc || (k === bc && x < best)) { bc = k; best = x; } }
  return best;
}
function crPctLin(w, p) {
  const v = w.slice().sort((a, b) => a - b);
  if (!v.length) return NaN;
  const r = (p / 100) * (v.length - 1), lo = Math.floor(r), hi = Math.ceil(r);
  return v[lo] + (v[hi] - v[lo]) * (r - lo);
}
function crPctRank(w, p) {
  const v = w.slice().sort((a, b) => a - b);
  if (!v.length) return NaN;
  const i = Math.max(0, Math.ceil((p / 100) * v.length) - 1);
  return v[Math.min(i, v.length - 1)];
}
function crDecimals(mintick) { return Math.max(0, Math.round(-Math.log10(mintick))); }
function crNumFormat(x, pat) {
  // '#.##', '0.00', '#,##0.0#', '#%'
  const pct = pat.endsWith('%');
  if (pct) { x *= 100; pat = pat.slice(0, -1); }
  const [ip, fp = ''] = pat.split('.');
  const req = (fp.match(/0/g) || []).length, opt = (fp.match(/#/g) || []).length;
  let s = x.toFixed(req + opt);
  if (opt) s = s.replace(new RegExp(`0{1,${opt}}$`), '').replace(/\.$/, '');
  if (req && !s.includes('.')) s += '.' + '0'.repeat(req);
  if (ip.includes(',')) { const [a, b] = s.split('.'); s = a.replace(/\B(?=(\d{3})+(?!\d))/g, ',') + (b ? '.' + b : ''); }
  return s + (pct ? '%' : '');
}
function crToString(v, fmt, mintick = 0.01) {
  if (v === undefined || v === null) return 'NaN';
  if (typeof v === 'boolean') return v ? 'true' : 'false';
  if (typeof v === 'string') return v;
  if (v instanceof Object && v.a) return `[${v.a.map(x => crToString(x)).join(', ')}]`;
  if (typeof v !== 'number') return String(v);
  if (v !== v) return 'NaN';
  if (fmt === 'mintick') return v.toFixed(crDecimals(mintick));
  if (fmt === 'price') return v.toFixed(crDecimals(mintick));
  if (fmt === 'percent') return v.toFixed(2) + '%';
  if (fmt === 'volume') {
    const a = Math.abs(v);
    return a >= 1e9 ? (v / 1e9).toFixed(2) + 'B' : a >= 1e6 ? (v / 1e6).toFixed(2) + 'M' : a >= 1e3 ? (v / 1e3).toFixed(2) + 'K' : String(+v.toFixed(2));
  }
  if (fmt && typeof fmt === 'string' && /[#0]/.test(fmt)) return crNumFormat(v, fmt);
  if (Number.isInteger(v)) return String(v);
  return String(+v.toPrecision(12));
}
function crFormat(f, args, mintick) {
  return f.replace(/\{(\d+)(?:,\s*(number|date|time)(?:,\s*([^}]*))?)?\}/g, (m, i, kind, pat) => {
    const v = args[Number(i)];
    if (v === undefined) return m;
    if (kind === 'number') {
      if (!pat) return crNumFormat(crNum(v), '#,##0.###');
      if (pat === 'integer') return crNumFormat(crNum(v), '#,##0');
      if (pat === 'percent') return crNumFormat(crNum(v), '#,##0%');
      if (pat === 'currency') return '$' + crNumFormat(crNum(v), '#,##0.00');
      return crNumFormat(crNum(v), pat);
    }
    if (kind === 'date' || kind === 'time') return crFormatTime(crNum(v), pat || (kind === 'date' ? 'yyyy-MM-dd' : 'HH:mm:ss'));
    return crToString(v, undefined, mintick);
  }).replace(/'([^']*)'/g, '$1');
}
function crFormatTime(t, f, tzArg) {
  if (t !== t) return 'NaN';
  const off = crTzOffset(tzArg, t);
  const d = new Date(t + off * 1000);
  const p2 = (x) => String(x).padStart(2, '0');
  const MON = ['Jan', 'Feb', 'Mar', 'Apr', 'May', 'Jun', 'Jul', 'Aug', 'Sep', 'Oct', 'Nov', 'Dec'];
  const DAY = ['Sun', 'Mon', 'Tue', 'Wed', 'Thu', 'Fri', 'Sat'];
  const tzs = () => { const a = Math.abs(off); return (off < 0 ? '-' : '+') + p2(Math.floor(a / 3600)) + p2(Math.floor(a % 3600 / 60)); };
  return f.replace(/'[^']*'|yyyy|yy|MMMM|MMM|MM|M|dd|d|EEEE|EEE|HH|H|hh|h|mm|m|ss|s|a|Z/g, (k) => {
    if (k[0] === "'") return k.slice(1, -1);
    switch (k) {
      case 'yyyy': return String(d.getUTCFullYear());
      case 'yy': return p2(d.getUTCFullYear() % 100);
      case 'MMMM': case 'MMM': return MON[d.getUTCMonth()];
      case 'MM': return p2(d.getUTCMonth() + 1);
      case 'M': return String(d.getUTCMonth() + 1);
      case 'dd': return p2(d.getUTCDate());
      case 'd': return String(d.getUTCDate());
      case 'EEEE': case 'EEE': return DAY[d.getUTCDay()];
      case 'HH': return p2(d.getUTCHours());
      case 'H': return String(d.getUTCHours());
      case 'hh': return p2(d.getUTCHours() % 12 || 12);
      case 'h': return String(d.getUTCHours() % 12 || 12);
      case 'mm': return p2(d.getUTCMinutes());
      case 'm': return String(d.getUTCMinutes());
      case 'ss': return p2(d.getUTCSeconds());
      case 's': return String(d.getUTCSeconds());
      case 'a': return d.getUTCHours() < 12 ? 'AM' : 'PM';
      case 'Z': return tzs();
      default: return k;
    }
  });
}

// ------------------------------------------------------------------------------------------------ other timeframes, symbols
// request.security(symbol, timeframe, expression, gaps, lookahead): the whole script runs once more on the other
// bars (a sub-run, which records the expression of every request call site per bar); the chart bars then read the
// value of the last bar closed by their close (lookahead off: no look into the future) or of the bar containing
// them (lookahead on). Missing bars are asked for in out.requests: '<tf>' for this symbol, 'sym:<symbol>@<tf>'
// for another one; the caller provides them in env.htf under the same key and runs again (like security()).
const HA_MARK = '#heikinashi';
function crSecurity(R, B, err, { factory, inputValues, env, tfSec }) {
  const subs = new Map();   // token -> { hb, hsec, rec, idx: {false: [], true: []}, ranges } | null (not provided)
  const tfSecs = env.tfSecs || {};
  const tfIdOf = (tf) => {
    if (tf === undefined || crNA(tf) || String(tf) === '') return null;
    const sec = crTfSeconds(String(tf));
    if (!sec) err(`unknown timeframe "${tf}"`);
    if (sec === tfSec) return null;
    const id = Object.keys(tfSecs).find(k => tfSecs[k] === sec);
    if (!id) err(`the timeframe "${tf}" is not available`);
    return id;
  };
  const sameSym = (s) => crNA(s) || String(s) === '' || !env.symbol || crTicker(s) === crTicker(env.symbol);
  // Heikin Ashi candles of a symbol (ticker.heikinashi): computed here from its bars
  const heikin = (bars) => {
    const out = [];
    for (let i = 0; i < bars.length; i++) {
      const b = bars[i], c = (b.open + b.high + b.low + b.close) / 4;
      const o = i ? (out[i - 1].open + out[i - 1].close) / 2 : (b.open + b.close) / 2;
      out.push({ ...b, open: o, close: c, high: Math.max(b.high, o, c), low: Math.min(b.low, o, c) });
    }
    return out;
  };
  // the context a request names: null for this chart's own, else its key (and the token of the bars it needs)
  const keyCache = new Map();
  const keyOf = (sym0, tf) => {
    const ck = `${typeof sym0}:${sym0}\u0000${typeof tf}:${tf}`;
    if (keyCache.has(ck)) return keyCache.get(ck);
    const v = keyOf0(sym0, tf);
    if (keyCache.size < 10000) keyCache.set(ck, v);
    return v;
  };
  const keyOf0 = (sym0, tf) => {
    const ha = typeof sym0 === 'string' && sym0.endsWith(HA_MARK);
    const sym = ha ? sym0.slice(0, -HA_MARK.length) : sym0;
    const tfId = tfIdOf(tf), same = sameSym(sym);
    if (same && !tfId && !ha) return null;
    const token = same ? tfId : `sym:${String(sym)}@${tfId || env.tf}`;
    return { key: ha ? `${token}${HA_MARK}` : token, token, tfId, same, sym, ha };
  };
  const subFor = (sym0, tf) => {
    const kk = keyOf(sym0, tf);
    if (!kk) return null;   // this chart's own bars
    const { key, token, tfId, same, sym, ha } = kk;
    if (!subs.has(key)) {
      let raw = same && !tfId ? R.bars : env.htf && env.htf[token];
      // bars after the chart's last one are never shown (lookahead shows the bar in progress at most): not run
      if (raw && raw.length && R.bars.length) {
        const endT = R.bars[R.bars.length - 1].time + tfSec;
        let e = raw.length;
        while (e > 1 && raw[e - 1].time >= endT) e--;
        if (e < raw.length) raw = raw.slice(0, e);
      }
      const hb = raw && ha ? heikin(raw) : raw;
      if (!hb || !hb.length) {
        if (!R.out.requests.includes(token)) R.out.requests.push(token);
        subs.set(key, null);
      } else {
        const hsec = tfId ? tfSecs[tfId] : tfSec;
        const sub = crRuntime(factory, hb, inputValues, { ...env, tf: tfId || env.tf, tfSec: hsec, symbol: same ? env.symbol : String(sym), htf: {} }, R);
        sub.secRec = [];
        sub.secKey = key;
        sub.secKeyOf = (s, t) => { const x = keyOf(s, t); return x && x.key; };
        sub.run();
        subs.set(key, { hb, hsec, rec: sub.secRec, idx: {} });
      }
    }
    return subs.get(key) || false;
  };
  // chart bar i -> index of the other bars' value it shows
  const indexOf = (s, lookahead) => {
    if (s.idx[lookahead]) return s.idx[lookahead];
    const bars = R.bars, hb = s.hb, out = new Array(bars.length).fill(-1);
    let j = 0;
    for (let i = 0; i < bars.length; i++) {
      const t = bars[i].time;
      if (s.hsec < tfSec) {   // a lower timeframe: the last of its bars inside the chart bar
        while (j + 1 < hb.length && hb[j + 1].time < t + tfSec) j++;
        out[i] = hb[j].time < t + tfSec && hb[j].time >= t - s.hsec ? j : -1;
        continue;
      }
      while (j + 1 < hb.length && hb[j + 1].time <= t) j++;
      if (hb[j].time > t) continue;
      out[i] = lookahead || t + tfSec >= hb[j].time + s.hsec ? j : j - 1;
    }
    return (s.idx[lookahead] = out);
  };
  // the expression comes as a function: evaluated only in the context it names (in the run of the other bars, or
  // here for this chart's own); another context's request inside a requested one gives na
  const valOf = (v) => (typeof v === 'function' ? v() : v);
  const inSub = (site, sym, tf) => {
    if (R.secKeyOf(sym, tf) !== R.secKey) return undefined;
    return true;
  };
  B.request_security = (C, site, sym, tf, val, gaps, lookahead) => {
    if (R.sub) {
      if (!inSub(site, sym, tf)) return NaN;
      const v = valOf(val);
      (R.secRec[site] || (R.secRec[site] = []))[R.i] = v;
      return v;
    }
    const s = subFor(sym, tf);
    if (s === null) return valOf(val);
    if (!s) return NaN;
    const la = lookahead === true || lookahead === 'lookahead_on';
    const idx = indexOf(s, la), k = idx[R.i];
    if (k < 0 || (gaps === true || gaps === 'gaps_on') && R.i > 0 && idx[R.i - 1] === k) return NaN;
    const v = s.rec[site] ? s.rec[site][k] : undefined;
    return v === undefined ? NaN : v;
  };
  // the values of every lower-timeframe bar inside the chart bar, as an array
  B.request_security_lower_tf = (C, site, sym, tf, val) => {
    if (R.sub) {
      if (!inSub(site, sym, tf)) return new CrArray([]);
      const v = valOf(val);
      (R.secRec[site] || (R.secRec[site] = []))[R.i] = v;
      return Array.isArray(v) ? v.map(x => new CrArray([x])) : new CrArray([v]);
    }
    const s = subFor(sym, tf);
    if (s === null) { const v = valOf(val); return Array.isArray(v) ? v.map(x => new CrArray([x])) : new CrArray([v]); }
    if (!s) return new CrArray([]);
    if (s.hsec > tfSec) err('request.security_lower_tf() needs a timeframe lower than the chart\'s');
    if (!s.ranges) {
      s.ranges = [];
      let j = 0;
      for (let i = 0; i < R.bars.length; i++) {
        const t = R.bars[i].time;
        while (j < s.hb.length && s.hb[j].time < t) j++;
        let k = j;
        while (k < s.hb.length && s.hb[k].time < t + tfSec) k++;
        s.ranges[i] = [j, k];
        j = k;
      }
    }
    const [a, b] = s.ranges[R.i], rec = s.rec[site] || [];
    const out = [];
    for (let x = a; x < b; x++) out.push(rec[x] === undefined ? NaN : rec[x]);
    // a tuple expression: a tuple of arrays
    const k = out.find(Array.isArray);
    if (k) return k.map((_, e) => new CrArray(out.map(v => (Array.isArray(v) ? v[e] : NaN))));
    return new CrArray(out);
  };
}

// ------------------------------------------------------------------------------------------------ drawing objects
// label / line / box / linefill / polyline / table and chart.point. Objects live across bars until deleted; each
// kind keeps at most its max_*_count (indicator() / strategy(); 50 by default, 500 at most), the oldest going
// first. The state after the last bar goes to out.objects, x as bar indexes of these bars (fractional past the
// last bar), for the renderer (indrender.js objectPrimitive).
function crDrawings(R, B, V, err, { utcMs, n, tfSec }) {
  const live = { label: [], line: [], box: [], linefill: [], polyline: [], table: [] };
  const limit = (k) => {
    const m = R.max || {};
    const v = { label: m.labels, line: m.lines, box: m.boxes, polyline: m.polylines, linefill: m.lines }[k];
    return k === 'table' ? 1e9 : v > 0 ? Math.min(500, Math.round(v)) : 50;
  };
  let seq = 0;
  const make = (kind, o) => {
    if (R.sub) return Object.assign({ __kind: kind, deleted: true }, o);   // a request.security sub-run draws nothing
    o = Object.assign({ __kind: kind, id: ++seq }, o);
    const list = live[kind];
    list.push(o);
    while (list.length > limit(kind)) list.shift().deleted = true;
    return o;
  };
  const del = (o) => {
    if (crNA(o) || o.deleted) return;
    o.deleted = true;
    const list = live[o.__kind], i = list ? list.indexOf(o) : -1;
    if (i >= 0) list.splice(i, 1);
  };
  const ok = (o, kind) => {
    if (crNA(o)) return false;
    if (!o || o.__kind !== kind) err(`this is not a ${kind}`);
    return !o.deleted;
  };
  const argsOf = (pos, nm, names) => {
    const o = {};
    names.forEach((k, i) => { if (i < pos.length) o[k] = pos[i]; });
    for (const k of Object.keys(nm)) o[k] = nm[k];
    return o;
  };
  const isPt = (p) => p instanceof CrPoint;
  const ptX = (p, xloc) => (xloc === 'bar_time' ? p.time : p.index);
  const col = (c, d) => (c === undefined ? d : crNA(c) ? null : String(c));
  const str = (v, d = '') => (v === undefined ? d : crNA(v) ? '' : typeof v === 'string' ? v : crToString(v));
  const num = (v) => crNum(v);

  // ---- chart.point
  const idxOfTime = (t) => {
    let lo = 0, hi = n - 1;
    if (!n) return NaN;
    if (t >= utcMs(hi)) return hi + (t - utcMs(hi)) / (tfSec * 1000);
    if (t <= utcMs(0)) return (t - utcMs(0)) / (tfSec * 1000);
    while (lo < hi) { const m = (lo + hi + 1) >> 1; if (utcMs(m) <= t) lo = m; else hi = m - 1; }
    return lo;
  };
  const timeOfIdx = (i) => (!n ? NaN : i <= n - 1 && i >= 0 && Number.isInteger(i) ? utcMs(i) : utcMs(Math.min(n - 1, Math.max(0, Math.floor(i)))) + (i - Math.min(n - 1, Math.max(0, Math.floor(i)))) * tfSec * 1000);
  Object.assign(B, {
    chart_point_new: (C, site, time, index, price) => new CrPoint(crNum(time), crNum(index), crNum(price)),
    chart_point_from_index: (C, site, index, price) => new CrPoint(timeOfIdx(crNum(index)), crNum(index), crNum(price)),
    chart_point_from_time: (C, site, time, price) => new CrPoint(crNum(time), idxOfTime(crNum(time)), crNum(price)),
    chart_point_now: (C, site, price) => new CrPoint(utcMs(R.i), R.i, price === undefined ? bars0(R.i).close : crNum(price)),
    chart_point_copy: (C, site, p) => (crNA(p) ? NaN : new CrPoint(p.time, p.index, p.price)),
  });
  const bars0 = (i) => R.bars[i];

  // ---- label
  const LABEL_XY = ['x', 'y', 'text', 'xloc', 'yloc', 'color', 'style', 'textcolor', 'size', 'textalign', 'tooltip', 'text_font_family', 'force_overlay', 'text_formatting'];
  const LABEL_PT = ['point', 'text', 'xloc', 'yloc', 'color', 'style', 'textcolor', 'size', 'textalign', 'tooltip', 'text_font_family', 'force_overlay', 'text_formatting'];
  const labelOf = (a) => ({
    xloc: a.xloc === undefined || crNA(a.xloc) ? 'bar_index' : String(a.xloc), yloc: a.yloc === undefined || crNA(a.yloc) ? 'price' : String(a.yloc),
    text: str(a.text), color: col(a.color, '#2962ff'), style: a.style === undefined || crNA(a.style) ? 'label_down' : String(a.style),
    textcolor: col(a.textcolor, '#ffffff'), size: a.size === undefined || crNA(a.size) ? 'normal' : String(a.size),
    textalign: a.textalign === undefined || crNA(a.textalign) ? 'align_center' : String(a.textalign), tooltip: str(a.tooltip),
  });
  B.label_new = (C, site, pos, nm) => {
    const pt = isPt(pos[0]) || isPt(nm.point);
    const a = argsOf(pos, nm, pt ? LABEL_PT : LABEL_XY);
    const o = labelOf(a);
    if (pt) { o.x = ptX(a.point, o.xloc); o.y = a.point.price; } else { o.x = num(a.x); o.y = num(a.y); }
    return make('label', o);
  };
  const setter = (kind, f, conv = (v) => v) => (C, site, id, v) => { if (ok(id, kind)) id[f] = conv(v); };
  const getter = (kind, f) => (C, site, id) => (ok(id, kind) ? id[f] : NaN);
  Object.assign(B, {
    label_set_x: setter('label', 'x', num), label_set_y: setter('label', 'y', num),
    label_set_xy: (C, site, id, x, y) => { if (ok(id, 'label')) { id.x = num(x); id.y = num(y); } },
    label_set_point: (C, site, id, p) => { if (ok(id, 'label') && isPt(p)) { id.x = ptX(p, id.xloc); id.y = p.price; } },
    label_set_text: setter('label', 'text', (v) => str(v)), label_set_color: setter('label', 'color', (v) => col(v)),
    label_set_textcolor: setter('label', 'textcolor', (v) => col(v)), label_set_style: setter('label', 'style', String),
    label_set_size: setter('label', 'size', String), label_set_textalign: setter('label', 'textalign', String),
    label_set_tooltip: setter('label', 'tooltip', (v) => str(v)), label_set_yloc: setter('label', 'yloc', String),
    label_set_xloc: (C, site, id, x, xloc) => { if (ok(id, 'label')) { id.x = num(x); id.xloc = String(xloc); } },
    label_set_text_font_family: () => {}, label_set_text_formatting: () => {},
    label_get_x: getter('label', 'x'), label_get_y: getter('label', 'y'), label_get_text: getter('label', 'text'),
    label_copy: (C, site, id) => (ok(id, 'label') ? make('label', copyOf(id)) : NaN),
    label_delete: (C, site, id) => del(id),
  });
  const copyOf = (o) => { const c = { ...o }; delete c.id; delete c.__kind; delete c.deleted; return c; };

  // ---- line
  const LINE_XY = ['x1', 'y1', 'x2', 'y2', 'xloc', 'extend', 'color', 'style', 'width', 'force_overlay'];
  const LINE_PT = ['first_point', 'second_point', 'xloc', 'extend', 'color', 'style', 'width', 'force_overlay'];
  B.line_new = (C, site, pos, nm) => {
    const pt = isPt(pos[0]) || isPt(nm.first_point);
    const a = argsOf(pos, nm, pt ? LINE_PT : LINE_XY);
    const o = {
      xloc: a.xloc === undefined || crNA(a.xloc) ? 'bar_index' : String(a.xloc), extend: a.extend === undefined || crNA(a.extend) ? 'none' : String(a.extend),
      color: col(a.color, '#2962ff'), style: a.style === undefined || crNA(a.style) ? 'solid' : String(a.style), width: a.width === undefined || crNA(a.width) ? 1 : num(a.width),
    };
    if (pt) { o.x1 = ptX(a.first_point, o.xloc); o.y1 = a.first_point.price; o.x2 = ptX(a.second_point, o.xloc); o.y2 = a.second_point.price; } else Object.assign(o, { x1: num(a.x1), y1: num(a.y1), x2: num(a.x2), y2: num(a.y2) });
    return make('line', o);
  };
  const lineAt = (o, x) => (o.x2 === o.x1 ? o.y1 : o.y1 + (o.y2 - o.y1) * (x - o.x1) / (o.x2 - o.x1));
  Object.assign(B, {
    line_set_x1: setter('line', 'x1', num), line_set_y1: setter('line', 'y1', num), line_set_x2: setter('line', 'x2', num), line_set_y2: setter('line', 'y2', num),
    line_set_xy1: (C, site, id, x, y) => { if (ok(id, 'line')) { id.x1 = num(x); id.y1 = num(y); } },
    line_set_xy2: (C, site, id, x, y) => { if (ok(id, 'line')) { id.x2 = num(x); id.y2 = num(y); } },
    line_set_first_point: (C, site, id, p) => { if (ok(id, 'line') && isPt(p)) { id.x1 = ptX(p, id.xloc); id.y1 = p.price; } },
    line_set_second_point: (C, site, id, p) => { if (ok(id, 'line') && isPt(p)) { id.x2 = ptX(p, id.xloc); id.y2 = p.price; } },
    line_set_color: setter('line', 'color', (v) => col(v)), line_set_width: setter('line', 'width', num),
    line_set_style: setter('line', 'style', String), line_set_extend: setter('line', 'extend', String),
    line_set_xloc: (C, site, id, x1, x2, xloc) => { if (ok(id, 'line')) { id.x1 = num(x1); id.x2 = num(x2); id.xloc = String(xloc); } },
    line_get_x1: getter('line', 'x1'), line_get_y1: getter('line', 'y1'), line_get_x2: getter('line', 'x2'), line_get_y2: getter('line', 'y2'),
    line_get_price: (C, site, id, x) => (ok(id, 'line') ? lineAt(id, num(x)) : NaN),
    line_copy: (C, site, id) => (ok(id, 'line') ? make('line', copyOf(id)) : NaN),
    line_delete: (C, site, id) => del(id),
  });

  // ---- box
  const BOX_XY = ['left', 'top', 'right', 'bottom', 'border_color', 'border_width', 'border_style', 'extend', 'xloc', 'bgcolor', 'text', 'text_size', 'text_color', 'text_halign', 'text_valign', 'text_wrap', 'text_font_family', 'force_overlay', 'text_formatting'];
  const BOX_PT = ['top_left', 'bottom_right', 'border_color', 'border_width', 'border_style', 'extend', 'xloc', 'bgcolor', 'text', 'text_size', 'text_color', 'text_halign', 'text_valign', 'text_wrap', 'text_font_family', 'force_overlay', 'text_formatting'];
  const dflt = (v, d) => (v === undefined || crNA(v) ? d : String(v));
  B.box_new = (C, site, pos, nm) => {
    const pt = isPt(pos[0]) || isPt(nm.top_left);
    const a = argsOf(pos, nm, pt ? BOX_PT : BOX_XY);
    const o = {
      xloc: dflt(a.xloc, 'bar_index'), extend: dflt(a.extend, 'none'), border_color: col(a.border_color, '#2962ff'),
      border_width: a.border_width === undefined || crNA(a.border_width) ? 1 : num(a.border_width), border_style: dflt(a.border_style, 'solid'),
      bgcolor: col(a.bgcolor, '#2962ff'), text: str(a.text), text_size: dflt(a.text_size, 'auto'), text_color: col(a.text_color, '#000000'),
      text_halign: dflt(a.text_halign, 'align_center'), text_valign: dflt(a.text_valign, 'align_center'), text_wrap: dflt(a.text_wrap, 'wrap_none'),
    };
    if (pt) Object.assign(o, { left: ptX(a.top_left, o.xloc), top: a.top_left.price, right: ptX(a.bottom_right, o.xloc), bottom: a.bottom_right.price });
    else Object.assign(o, { left: num(a.left), top: num(a.top), right: num(a.right), bottom: num(a.bottom) });
    return make('box', o);
  };
  Object.assign(B, {
    box_set_left: setter('box', 'left', num), box_set_top: setter('box', 'top', num), box_set_right: setter('box', 'right', num), box_set_bottom: setter('box', 'bottom', num),
    box_set_lefttop: (C, site, id, l, t) => { if (ok(id, 'box')) { id.left = num(l); id.top = num(t); } },
    box_set_rightbottom: (C, site, id, r, b) => { if (ok(id, 'box')) { id.right = num(r); id.bottom = num(b); } },
    box_set_top_left_point: (C, site, id, p) => { if (ok(id, 'box') && isPt(p)) { id.left = ptX(p, id.xloc); id.top = p.price; } },
    box_set_bottom_right_point: (C, site, id, p) => { if (ok(id, 'box') && isPt(p)) { id.right = ptX(p, id.xloc); id.bottom = p.price; } },
    box_set_border_color: setter('box', 'border_color', (v) => col(v)), box_set_border_width: setter('box', 'border_width', num),
    box_set_border_style: setter('box', 'border_style', String), box_set_bgcolor: setter('box', 'bgcolor', (v) => col(v)),
    box_set_extend: setter('box', 'extend', String), box_set_text: setter('box', 'text', (v) => str(v)),
    box_set_text_color: setter('box', 'text_color', (v) => col(v)), box_set_text_size: setter('box', 'text_size', String),
    box_set_text_halign: setter('box', 'text_halign', String), box_set_text_valign: setter('box', 'text_valign', String),
    box_set_text_wrap: setter('box', 'text_wrap', String), box_set_text_font_family: () => {}, box_set_text_formatting: () => {},
    box_set_xloc: (C, site, id, l, r, xloc) => { if (ok(id, 'box')) { id.left = num(l); id.right = num(r); id.xloc = String(xloc); } },
    box_get_left: getter('box', 'left'), box_get_top: getter('box', 'top'), box_get_right: getter('box', 'right'), box_get_bottom: getter('box', 'bottom'),
    box_copy: (C, site, id) => (ok(id, 'box') ? make('box', copyOf(id)) : NaN),
    box_delete: (C, site, id) => del(id),
  });

  // ---- linefill, polyline
  Object.assign(B, {
    linefill_new: (C, site, l1, l2, color) => {
      if (!ok(l1, 'line') || !ok(l2, 'line')) return NaN;
      const old = live.linefill.find(f => f.l1 === l1 && f.l2 === l2);   // one fill per pair of lines
      if (old) { old.color = col(color, '#2962ff'); return old; }
      return make('linefill', { l1, l2, color: col(color, '#2962ff') });
    },
    linefill_set_color: setter('linefill', 'color', (v) => col(v)),
    linefill_get_line1: getter('linefill', 'l1'), linefill_get_line2: getter('linefill', 'l2'),
    linefill_delete: (C, site, id) => del(id),
    polyline_new: (C, site, points, curved = false, closed = false, xloc, lineColor, fillColor, lineStyle, lineWidth) => {
      const pts = points instanceof CrArray ? points.a.filter(isPt) : [];
      const xl = dflt(xloc, 'bar_index');
      return make('polyline', {
        xloc: xl, pts: pts.map(p => [ptX(p, xl), p.price]), curved: !!curved, closed: !!closed, line_color: col(lineColor, '#2962ff'),
        fill_color: col(fillColor, null), line_style: dflt(lineStyle, 'solid'), line_width: lineWidth === undefined || crNA(lineWidth) ? 1 : num(lineWidth),
      });
    },
    polyline_delete: (C, site, id) => del(id),
  });

  // ---- table
  const cellKey = (c, r) => `${Math.trunc(c)},${Math.trunc(r)}`;
  const inTable = (t, c, r) => { if (!(c >= 0 && c < t.columns && r >= 0 && r < t.rows)) err(`table cell (${c}, ${r}) is outside the table (${t.columns} × ${t.rows})`); };
  const cellOf = (t, c, r) => { inTable(t, c, r); const k = cellKey(c, r); return t.cells[k] || (t.cells[k] = { text: '' }); };
  const cellSet = (f, conv = (v) => v) => (C, site, t, c, r, v) => { if (ok(t, 'table')) cellOf(t, c, r)[f] = conv(v); };
  Object.assign(B, {
    table_new: (C, site, position, columns, rows, bgcolor, frameColor, frameWidth, borderColor, borderWidth) => make('table', {
      position: dflt(position, 'top_right'), columns: Math.max(0, Math.trunc(num(columns))), rows: Math.max(0, Math.trunc(num(rows))),
      bgcolor: col(bgcolor, null), frame_color: col(frameColor, null), frame_width: frameWidth === undefined || crNA(frameWidth) ? 0 : num(frameWidth),
      border_color: col(borderColor, null), border_width: borderWidth === undefined || crNA(borderWidth) ? 0 : num(borderWidth), cells: {}, merges: [],
    }),
    table_cell: (C, site, t, c, r, text, width, height, textColor, halign, valign, size, bgcolor, tooltip) => {
      if (!ok(t, 'table')) return;
      inTable(t, c, r);
      t.cells[cellKey(c, r)] = {
        text: str(text), width: width === undefined || crNA(width) ? 0 : num(width), height: height === undefined || crNA(height) ? 0 : num(height),
        text_color: col(textColor, '#000000'), text_halign: dflt(halign, 'align_center'), text_valign: dflt(valign, 'align_center'),
        text_size: dflt(size, 'normal'), bgcolor: col(bgcolor, null), tooltip: str(tooltip),
      };
    },
    table_cell_set_text: cellSet('text', (v) => str(v)), table_cell_set_bgcolor: cellSet('bgcolor', (v) => col(v)),
    table_cell_set_text_color: cellSet('text_color', (v) => col(v)), table_cell_set_text_size: cellSet('text_size', String),
    table_cell_set_text_halign: cellSet('text_halign', String), table_cell_set_text_valign: cellSet('text_valign', String),
    table_cell_set_width: cellSet('width', num), table_cell_set_height: cellSet('height', num), table_cell_set_tooltip: cellSet('tooltip', (v) => str(v)),
    table_cell_set_text_font_family: () => {}, table_cell_set_text_formatting: () => {},
    table_merge_cells: (C, site, t, c0, r0, c1, r1) => { if (ok(t, 'table')) { inTable(t, c0, r0); inTable(t, c1, r1); t.merges.push([c0, r0, c1, r1].map(Math.trunc)); } },
    table_clear: (C, site, t, c0, r0, c1 = c0, r1 = r0) => {
      if (!ok(t, 'table')) return;
      for (let c = c0; c <= c1; c++) for (let r = r0; r <= r1; r++) delete t.cells[cellKey(c, r)];
      t.merges = t.merges.filter(m => m[0] > c1 || m[2] < c0 || m[1] > r1 || m[3] < r0);
    },
    table_delete: (C, site, t) => del(t),
    table_set_position: setter('table', 'position', String), table_set_bgcolor: setter('table', 'bgcolor', (v) => col(v)),
    table_set_frame_color: setter('table', 'frame_color', (v) => col(v)), table_set_frame_width: setter('table', 'frame_width', num),
    table_set_border_color: setter('table', 'border_color', (v) => col(v)), table_set_border_width: setter('table', 'border_width', num),
  });

  // ---- the *.all arrays
  for (const k of Object.keys(live)) V[`${k}_all`] = () => new CrArray(live[k].slice());

  // ---- out.objects: x in bar indexes of these bars
  R.finishObjects = () => {
    const X = (x, xloc) => (crNA(x) ? null : xloc === 'bar_time' ? idxOfTime(x) : x);
    const fin = (v) => (typeof v === 'number' && !Number.isFinite(v) ? null : v);
    const clean = (o) => { const c = {}; for (const [k, v] of Object.entries(o)) if (k !== '__kind' && k !== 'deleted') c[k] = fin(v); return c; };
    const objs = {
      labels: live.label.map(o => ({ ...clean(o), x: X(o.x, o.xloc) })),
      lines: live.line.map(o => ({ ...clean(o), x1: X(o.x1, o.xloc), x2: X(o.x2, o.xloc) })),
      boxes: live.box.map(o => ({ ...clean(o), left: X(o.left, o.xloc), right: X(o.right, o.xloc) })),
      linefills: live.linefill.filter(f => !f.l1.deleted && !f.l2.deleted).map(f => ({ id: f.id, l1: f.l1.id, l2: f.l2.id, color: f.color })),
      polylines: live.polyline.map(o => ({ ...clean(o), pts: o.pts.map(([x, y]) => [X(x, o.xloc), fin(y)]) })),
      tables: live.table.map(t => ({ ...clean(t), cells: t.cells, merges: t.merges })),
    };
    if (Object.values(objs).some(a => a.length)) R.out.objects = objs;
  };
}

// ------------------------------------------------------------------------------------------------ strategies
// strategy() and strategy.*: a broker emulator. Orders placed on a bar fill on the next bar: market orders at its
// open (or, with process_orders_on_close, at the close of the bar they were placed on); stop / limit orders and
// strategy.exit() brackets where the bar's path reaches them — open, then the nearer of high / low, then the other,
// then close — at their price, or at the open when the bar opens past it. Slippage (ticks) worsens market and stop
// fills; commission per fill (percent, cash per contract, cash per order). out.strategy: the trades for the report,
// out.shapes: the fills on the chart and a hidden "Order fills" output the alerts fire on.
function crStrategy(R, B, V, err, { utcMs, n, mintick }) {
  const P = { on: false, initial: 1e6, qtyType: 'fixed', qtyValue: 1, pyramiding: 1, commType: 'percent', commValue: 0, slippage: 0, onClose: false, allow: 'all', currency: 'NONE' };
  const open = [], closed = [], orders = [], exits = new Map();
  let net = 0, gross = 0, loss = 0, seqT = 0, maxDD = 0, maxRU = 0, peakEq = NaN, troughEq = NaN, maxHeld = { all: 0, long: 0, short: 0 };
  const fillsAt = new Array(n).fill(null);   // per bar: [{side, kind, id, price, qty}]
  const equityAt = new Array(n).fill(null);
  const posSize = () => open.reduce((s, t) => s + t.side * t.qty, 0);
  const avgPrice = () => { const q = open.reduce((s, t) => s + t.qty, 0); return q ? open.reduce((s, t) => s + t.qty * t.price, 0) / q : NaN; };
  const bar = (i) => R.bars[i];
  const openProfit = (px) => open.reduce((s, t) => s + (px - t.price) * t.qty * t.side, 0);
  const equity = (px) => P.initial + net + openProfit(px);
  const comm = (price, qty) => (P.commType === 'cash_per_contract' ? qty * P.commValue : P.commType === 'cash_per_order' ? P.commValue : price * qty * P.commValue / 100);
  const slip = (side, price) => price + side * P.slippage * mintick;
  const dirOf = (d) => (d === 'short' || d === false || d === -1 ? -1 : 1);
  const record = (i, f) => { (fillsAt[i] || (fillsAt[i] = [])).push(f); };

  const qtyFor = (o, price) => {
    if (o.qty !== undefined && !crNA(o.qty)) return Math.abs(crNum(o.qty));
    if (P.qtyType === 'cash') return P.qtyValue / price;
    if (P.qtyType === 'percent_of_equity') return Math.max(0, equity(price)) * P.qtyValue / 100 / price;
    return P.qtyValue;
  };
  // close `qty` of the open trades (FIFO), those of entry `id` only when given
  const closeQty = (i, price, qty, exitId, comment, filter = () => true) => {
    let left = qty, done = 0;
    for (const t of open.slice()) {
      if (left <= 1e-12) break;
      if (!filter(t)) continue;
      const q = Math.min(t.qty, left);
      const entryComm = t.comm * q / t.qty, exitComm = comm(price, q);
      const profit = (price - t.price) * q * t.side - entryComm - exitComm;
      closed.push({
        entry_id: t.id, exit_id: exitId, side: t.side, qty: q, entry_price: t.price, exit_price: price, entry_bar: t.bar, exit_bar: i,
        entry_time: t.time, exit_time: utcMs(i), profit, commission: entryComm + exitComm, entry_comment: t.comment, exit_comment: comment || '',
        max_runup: t.runup * q / t.qty, max_drawdown: t.drawdown * q / t.qty, seq: t.seq,
      });
      net += profit;
      if (profit > 0) gross += profit; else loss -= profit;
      t.comm -= entryComm; t.qty -= q; left -= q; done += q;
      if (t.qty <= 1e-12) open.splice(open.indexOf(t), 1);
    }
    if (done > 0) record(i, { side: -Math.sign(open.length ? open[0].side : (closed[closed.length - 1].side)) || 0, exitOf: closed[closed.length - 1].side, kind: 'exit', id: exitId, price, qty: done });
    return done;
  };
  const openTrade = (i, side, qty, price, id, comment) => {
    if (qty <= 0) return;
    const c = comm(price, qty);
    open.push({ id, side, qty, price, bar: i, time: utcMs(i), comm: c, comment: comment || '', runup: 0, drawdown: 0, seq: ++seqT, trail: {} });
    record(i, { side, kind: 'entry', id, price, qty });
    const pos = Math.abs(posSize());
    maxHeld.all = Math.max(maxHeld.all, pos);
    if (side > 0) maxHeld.long = Math.max(maxHeld.long, pos); else maxHeld.short = Math.max(maxHeld.short, pos);
  };

  // a market / stop / limit order filling at `price` on bar i
  const fill = (i, o, price) => {
    const side = o.side;
    const pos = posSize();
    if (o.kind === 'close') {
      const want = o.all ? Infinity : null;
      const match = o.all ? () => true : (t) => t.id === o.id;
      const have = open.filter(match).reduce((s, t) => s + t.qty, 0);
      let q = want === Infinity ? have : o.qty !== undefined && !crNA(o.qty) ? Math.min(have, Math.abs(o.qty)) : have * (o.pct === undefined || crNA(o.pct) ? 100 : o.pct) / 100;
      if (q > 0) closeQty(i, slip(-Math.sign(pos), price), q, o.all ? 'Close all' : `Close entry(s) order ${o.id}`, o.comment, match);
      return;
    }
    if (o.kind === 'order') {
      let q = qtyFor(o, price);
      const px = slip(side, price);
      if (pos * side < 0) { const c = Math.min(Math.abs(pos), q); closeQty(i, px, c, o.id, o.comment); q -= c; }
      if (q > 1e-12) openTrade(i, side, q, px, o.id, o.comment);
      return;
    }
    // entry
    if (P.allow !== 'all' && P.allow !== (side > 0 ? 'long' : 'short')) {   // risk.allow_entry_in: only closes the other side
      if (pos * side < 0) closeQty(i, slip(side, price), Math.abs(pos), o.id, o.comment);
      return;
    }
    const px = slip(side, price);
    if (pos * side < 0) closeQty(i, px, Math.abs(pos), o.id, o.comment);
    else if (pos * side > 0 && open.filter(t => t.side === side).length >= P.pyramiding) return;   // pyramiding reached
    openTrade(i, side, qtyFor(o, px), px, o.id, o.comment);
  };

  // where on the bar's path a price is reached: [t (0 = at the open, 1..3 the legs), the fill price] or null
  const pathOf = (b) => (Math.abs(b.open - b.high) <= Math.abs(b.open - b.low) ? [b.open, b.high, b.low, b.close] : [b.open, b.low, b.high, b.close]);
  const reach = (p, L, up) => {
    if (crNA(L)) return null;
    if (up ? p[0] >= L : p[0] <= L) return [0, p[0]];
    for (let k = 0; k < 3; k++) {
      const a = p[k], b = p[k + 1];
      if (up ? a < L && b >= L : a > L && b <= L) return [k + (L - a) / (b - a || 1), L];
    }
    return null;
  };
  // the levels of an exit for one trade
  const levels = (x, t) => {
    const s = t.side, tick = mintick;
    const tp = !crNA(x.limit) ? x.limit : !crNA(x.profit) ? t.price + s * x.profit * tick : NaN;
    const sl = !crNA(x.stop) ? x.stop : !crNA(x.loss) ? t.price - s * x.loss * tick : NaN;
    const act = !crNA(x.trail_price) ? x.trail_price : !crNA(x.trail_points) ? t.price + s * x.trail_points * tick : NaN;
    const off = !crNA(x.trail_offset) ? x.trail_offset * tick : NaN;
    return { tp, sl, act, off };
  };
  // trailing stop on the path: when the stop (peak - offset) is hit, from the trade's state before the bar
  const trailHit = (p, t, lv) => {
    if (crNA(lv.act) || crNA(lv.off)) return null;
    const s = t.side;
    let act = !!t.trail.on, peak = t.trail.peak;
    for (let k = 0; k < 3; k++) {
      const a = p[k], b = p[k + 1];
      const fav = s > 0 ? b > a : b < a;
      if (fav) {
        if (!act && (s > 0 ? b >= lv.act : b <= lv.act)) { act = true; peak = b; }
        else if (act) peak = s > 0 ? Math.max(peak, b) : Math.min(peak, b);
      } else if (act) {
        const stop = peak - s * lv.off;
        if (k === 0 && (s > 0 ? a <= stop : a >= stop)) return [0, a];
        if (s > 0 ? b <= stop : b >= stop) return [k + (a - stop) / (a - b || 1), stop];
      }
    }
    return null;
  };

  const processBar = (i, marketToo) => {
    const b = bar(i), p = pathOf(b);
    if (marketToo) for (const o of orders.filter(x => x.market && x.bar < i)) { orders.splice(orders.indexOf(o), 1); fill(i, o, b.open); }
    // stops, limits and exit brackets, earliest on the path first
    for (let guard = 0; guard < 50; guard++) {
      let best = null;
      for (const o of orders) {
        if (o.market || o.bar >= i) continue;
        const up = o.side > 0;
        // buy stop / sell limit: price going up; buy limit / sell stop: going down
        const cands = [];
        if (!crNA(o.stop)) cands.push(reach(p, o.stop, up));
        if (!crNA(o.limit) && crNA(o.stop)) cands.push(reach(p, o.limit, !up));
        for (const c of cands) if (c && (!best || c[0] < best.t)) best = { t: c[0], price: c[1], o };
      }
      for (const [xid, x] of exits) {
        if (x.bar >= i && !x.sameBar) continue;
        for (const t of open) {
          if (x.from && t.id !== x.from) continue;
          if (t.bar === i && x.bar < i && !x.forTrade) { /* the trade filled on this bar: the bracket applies too */ }
          const lv = levels(x, t);
          const s = t.side;
          const cands = [[reach(p, lv.tp, s > 0), 'tp'], [reach(p, lv.sl, s < 0), 'sl'], [trailHit(p, t, lv), 'trail']];
          for (const [c, why] of cands) {
            if (!c) continue;
            // a trade that opened on this bar: only the path after its fill counts
            if (t.bar === i && t.at !== undefined && c[0] < t.at) continue;
            if (!best || c[0] < best.t) best = { t: c[0], price: c[1], x, xid, trade: t, why };
          }
        }
      }
      if (!best) break;
      if (best.o) {
        orders.splice(orders.indexOf(best.o), 1);
        const before = open.length;
        fill(i, best.o, best.price);
        for (const t of open.slice(before)) t.at = best.t;
        if (best.o.oca) for (const o of orders.slice()) if (o.oca === best.o.oca && o.ocaType === 'cancel') orders.splice(orders.indexOf(o), 1);
      } else {
        const t = best.trade, x = best.x;
        const q = t.qty * (crNA(x.qty_percent) ? 100 : x.qty_percent) / 100;
        const qty = !crNA(x.qty) ? Math.min(t.qty, Math.abs(x.qty)) : q;
        const px = best.why === 'tp' ? best.price : slip(-t.side, best.price);
        const comment = best.why === 'tp' ? x.comment_profit || x.comment : best.why === 'sl' ? x.comment_loss || x.comment : x.comment_trailing || x.comment;
        closeQty(i, px, qty, best.xid, comment, (u) => u === t);
      }
    }
    // the open trades' trailing state, run-up and drawdown over the bar
    for (const t of open) {
      for (const [, x] of exits) {
        if (x.from && t.id !== x.from) continue;
        const lv = levels(x, t);
        if (crNA(lv.act)) continue;
        const fav = t.side > 0 ? b.high : b.low;
        if (!t.trail.on && (t.side > 0 ? b.high >= lv.act : b.low <= lv.act)) { t.trail.on = true; t.trail.peak = fav; }
        else if (t.trail.on) t.trail.peak = t.side > 0 ? Math.max(t.trail.peak, fav) : Math.min(t.trail.peak, fav);
      }
      t.runup = Math.max(t.runup, ((t.side > 0 ? b.high : b.low) - t.price) * t.side * t.qty);
      t.drawdown = Math.max(t.drawdown, (t.price - (t.side > 0 ? b.low : b.high)) * t.side * t.qty);
      delete t.at;
    }
    // exits whose entry trades are all gone and that wait on no entry order: done
    for (const [xid, x] of exits) {
      const live = open.some(t => !x.from || t.id === x.from), waiting = orders.some(o => o.kind === 'entry' && (!x.from || o.id === x.from));
      if (!live && !waiting) exits.delete(xid);
    }
  };

  R.beforeBar = (i) => {
    if (!P.on || R.sub || i === 0) return;
    processBar(i, true);
  };
  R.afterBar = (i) => {
    if (!P.on || R.sub) return;
    if (P.onClose) {
      const b = bar(i);
      for (const o of orders.filter(x => x.market && x.bar === i)) { orders.splice(orders.indexOf(o), 1); fill(i, o, b.close); }
    }
    const eq = equity(bar(i).close);
    equityAt[i] = eq;
    if (!(eq <= peakEq)) peakEq = eq;
    if (!(eq >= troughEq)) troughEq = eq;
    maxDD = Math.max(maxDD, peakEq - eq);
    maxRU = Math.max(maxRU, eq - troughEq);
  };

  B.strategy = (C, site, title, shorttitle, overlay, format, precision, scale, pyramiding, calcFills, calcTick, mbb, fillAssume,
    qtyType, qtyValue, initial, currency, slippage, commType, commValue, onClose, closeRule, marginLong, marginShort, z, maxLines, maxLabels, maxBoxes) => {
    if (R.i > 0 || R.sub) { P.on = true; return; }
    R.out.meta.name = String(title ?? 'Strategy');
    R.out.meta.overlay = !!overlay;
    if (precision !== undefined && Number.isFinite(+precision)) R.out.meta.precision = +precision;
    R.max = { lines: maxLines, labels: maxLabels, boxes: maxBoxes };
    Object.assign(P, {
      on: true, pyramiding: pyramiding === undefined || crNA(pyramiding) ? 1 : Math.max(1, Math.round(pyramiding)),
      qtyType: qtyType === undefined || crNA(qtyType) ? 'fixed' : String(qtyType), qtyValue: qtyValue === undefined || crNA(qtyValue) ? 1 : crNum(qtyValue),
      initial: initial === undefined || crNA(initial) ? 1e6 : crNum(initial), currency: currency === undefined ? 'NONE' : String(currency),
      slippage: slippage === undefined || crNA(slippage) ? 0 : crNum(slippage), commType: commType === undefined || crNA(commType) ? 'percent' : String(commType),
      commValue: commValue === undefined || crNA(commValue) ? 0 : crNum(commValue), onClose: !!onClose,
    });
  };
  const place = (o) => {
    if (R.sub) return;
    o.bar = R.i;
    o.market = crNA(o.limit) && crNA(o.stop);
    // the same id replaces its pending order
    const k = orders.findIndex(x => x.id === o.id && x.kind === o.kind);
    if (k >= 0) orders.splice(k, 1);
    orders.push(o);
  };
  const flag = (v) => v === true;
  Object.assign(B, {
    strategy_entry: (C, site, id, dir, qty, limit, stop, ocaName, ocaType, comment, alertMsg, disable) => {
      if (!P.on) err('strategy.entry() needs strategy() at the top of the script');
      place({ kind: 'entry', id: String(id), side: dirOf(dir), qty, limit: crNA(limit) ? NaN : crNum(limit), stop: crNA(stop) ? NaN : crNum(stop), oca: ocaName, ocaType, comment: comment === undefined ? '' : String(comment) });
    },
    strategy_order: (C, site, id, dir, qty, limit, stop, ocaName, ocaType, comment) => {
      if (!P.on) err('strategy.order() needs strategy() at the top of the script');
      place({ kind: 'order', id: String(id), side: dirOf(dir), qty, limit: crNA(limit) ? NaN : crNum(limit), stop: crNA(stop) ? NaN : crNum(stop), oca: ocaName, ocaType, comment: comment === undefined ? '' : String(comment) });
    },
    strategy_exit: (C, site, id, from, qty, qtyPct, profit, limit, loss, stop, trailPrice, trailPoints, trailOffset, ocaName, comment, cProfit, cLoss, cTrail) => {
      if (!P.on || R.sub) return;
      const x = {
        from: from === undefined || crNA(from) ? '' : String(from), qty: qty === undefined ? NaN : crNum(qty), qty_percent: qtyPct === undefined ? NaN : crNum(qtyPct),
        profit: crNum(profit), limit: crNum(limit), loss: crNum(loss), stop: crNum(stop), trail_price: crNum(trailPrice), trail_points: crNum(trailPoints),
        trail_offset: crNum(trailOffset), comment: comment === undefined ? '' : String(comment), comment_profit: cProfit, comment_loss: cLoss, comment_trailing: cTrail,
        bar: exits.get(String(id))?.bar ?? R.i,
      };
      const live = open.some(t => !x.from || t.id === x.from), waiting = orders.some(o => o.kind === 'entry' && (!x.from || o.id === x.from));
      if (!live && !waiting) return;   // nothing to exit from
      exits.set(String(id), x);
    },
    strategy_close: (C, site, id, comment, qty, qtyPct, alertMsg, immediately) => {
      if (!P.on || R.sub) return;
      const o = { kind: 'close', id: String(id), qty, pct: qtyPct, comment: comment === undefined ? '' : String(comment), limit: NaN, stop: NaN };
      if (flag(immediately)) fill(R.i, o, bar(R.i).close); else place(o);
    },
    strategy_close_all: (C, site, comment, alertMsg, immediately) => {
      if (!P.on || R.sub) return;
      const o = { kind: 'close', all: true, id: '__all', comment: comment === undefined ? '' : String(comment), limit: NaN, stop: NaN };
      if (flag(immediately)) fill(R.i, o, bar(R.i).close); else place(o);
    },
    strategy_cancel: (C, site, id) => {
      for (const o of orders.slice()) if (o.id === String(id)) orders.splice(orders.indexOf(o), 1);
      exits.delete(String(id));
    },
    strategy_cancel_all: () => { orders.length = 0; exits.clear(); },
    strategy_convert_to_account: (C, site, v) => v,
    strategy_convert_to_symbol: (C, site, v) => v,
    strategy_risk_allow_entry_in: (C, site, v) => { P.allow = String(v); },
    strategy_risk_max_drawdown: () => {}, strategy_risk_max_intraday_loss: () => {}, strategy_risk_max_cons_loss_days: () => {},
    strategy_risk_max_intraday_filled_orders: () => {}, strategy_risk_max_position_size: () => {},
  });
  // strategy.closedtrades.* / opentrades.* (trade_num from 0, oldest first)
  const ct = (f) => (C, site, k) => { const t = closed[Math.trunc(crNum(k))]; return t === undefined ? NaN : f(t); };
  const ot = (f) => (C, site, k) => { const t = open[Math.trunc(crNum(k))]; return t === undefined ? NaN : f(t); };
  const close0 = () => bar(R.i).close;
  Object.assign(B, {
    strategy_closedtrades_entry_price: ct(t => t.entry_price), strategy_closedtrades_exit_price: ct(t => t.exit_price),
    strategy_closedtrades_entry_time: ct(t => t.entry_time), strategy_closedtrades_exit_time: ct(t => t.exit_time),
    strategy_closedtrades_entry_bar_index: ct(t => t.entry_bar), strategy_closedtrades_exit_bar_index: ct(t => t.exit_bar),
    strategy_closedtrades_profit: ct(t => t.profit), strategy_closedtrades_profit_percent: ct(t => 100 * t.profit / (t.entry_price * t.qty)),
    strategy_closedtrades_size: ct(t => t.side * t.qty), strategy_closedtrades_entry_id: ct(t => t.entry_id), strategy_closedtrades_exit_id: ct(t => t.exit_id),
    strategy_closedtrades_entry_comment: ct(t => t.entry_comment), strategy_closedtrades_exit_comment: ct(t => t.exit_comment),
    strategy_closedtrades_commission: ct(t => t.commission), strategy_closedtrades_max_runup: ct(t => t.max_runup), strategy_closedtrades_max_drawdown: ct(t => t.max_drawdown),
    strategy_opentrades_entry_price: ot(t => t.price), strategy_opentrades_entry_time: ot(t => t.time), strategy_opentrades_entry_bar_index: ot(t => t.bar),
    strategy_opentrades_profit: ot(t => (close0() - t.price) * t.qty * t.side), strategy_opentrades_profit_percent: ot(t => 100 * (close0() - t.price) * t.side / t.price),
    strategy_opentrades_size: ot(t => t.side * t.qty), strategy_opentrades_entry_id: ot(t => t.id), strategy_opentrades_entry_comment: ot(t => t.comment),
    strategy_opentrades_commission: ot(t => t.comm),
  });
  const wins = () => closed.filter(t => t.profit > 0).length, losses = () => closed.filter(t => t.profit < 0).length;
  Object.assign(V, {
    strategy_position_size: () => posSize(), strategy_position_avg_price: () => avgPrice(),
    strategy_position_entry_name: () => (open.length ? open[open.length - 1].id : ''),
    strategy_equity: () => equity(close0()), strategy_netprofit: () => net, strategy_netprofit_percent: () => 100 * net / P.initial,
    strategy_openprofit: () => openProfit(close0()), strategy_openprofit_percent: () => { const v = open.reduce((s, t) => s + t.price * t.qty, 0); return v ? 100 * openProfit(close0()) / v : 0; },
    strategy_grossprofit: () => gross, strategy_grossloss: () => loss, strategy_closedtrades: () => closed.length, strategy_opentrades: () => open.length,
    strategy_wintrades: () => wins(), strategy_losstrades: () => losses(), strategy_eventrades: () => closed.length - wins() - losses(),
    strategy_initial_capital: () => P.initial, strategy_max_drawdown: () => maxDD, strategy_max_runup: () => maxRU, strategy_account_currency: () => P.currency,
    strategy_max_drawdown_percent: () => (peakEq > 0 ? 100 * maxDD / peakEq : 0), strategy_max_runup_percent: () => 100 * maxRU / P.initial,
    strategy_grossprofit_percent: () => 100 * gross / P.initial, strategy_grossloss_percent: () => 100 * loss / P.initial,
    strategy_avg_trade: () => (closed.length ? net / closed.length : NaN),
    strategy_avg_winning_trade: () => (wins() ? gross / wins() : NaN), strategy_avg_losing_trade: () => (losses() ? loss / losses() : NaN),
    strategy_max_contracts_held_all: () => maxHeld.all, strategy_max_contracts_held_long: () => maxHeld.long, strategy_max_contracts_held_short: () => maxHeld.short,
    strategy_margin_liquidation_price: () => NaN,
  });

  R.finishStrategy = () => {
    if (!P.on || R.sub) return;
    const sec = (ms) => Math.round(ms / 1000);
    const tradeOut = (t, openT = false) => {
      const size = t.entry_price * t.qty;
      return {
        side: t.side, qty: t.qty, entry_ts: sec(t.entry_time), exit_ts: openT ? null : sec(t.exit_time), entry_px: t.entry_price, exit_px: openT ? null : t.exit_price,
        net: t.profit, size, sized: true, ret: size ? t.profit / size : 0, reason: t.exit_comment || t.exit_id || '', entry_id: t.entry_id, exit_id: t.exit_id,
        commission: t.commission, bars: openT ? null : t.exit_bar - t.entry_bar, run_up: t.max_runup, draw: t.max_drawdown,
      };
    };
    const last = R.bars[n - 1];
    R.out.strategy = {
      props: { initial: P.initial, qty_type: P.qtyType, qty_value: P.qtyValue, pyramiding: P.pyramiding, commission_type: P.commType, commission_value: P.commValue, slippage: P.slippage, process_orders_on_close: P.onClose, currency: P.currency },
      trades: closed.map(t => tradeOut(t)),
      open: open.map(t => ({ side: t.side, qty: t.qty, entry_ts: sec(t.time), entry_px: t.price, entry_id: t.id, upnl: last ? (last.close - t.price) * t.qty * t.side : 0 })),
      net, gross_profit: gross, gross_loss: loss, max_drawdown: maxDD, equity: equityAt, start: n ? sec(utcMs(0)) : null, end: n ? sec(utcMs(n - 1)) : null,
    };
    // the fills on the chart, and one output the alerts fire on
    const mk = (title, shape, location, color, test) => ({ k: title.toLowerCase().replace(/[^a-z0-9]+/g, '_'), title, shape, location, color, colors: null, text: '', textColor: null, size: 'small', data: fillsAt.map(f => !!f && f.some(test)) });
    R.out.shapes.push(
      mk('Long entries', 'arrowup', 'belowbar', '#2962ff', f => f.kind === 'entry' && f.side > 0),
      mk('Short entries', 'arrowdown', 'abovebar', '#ff5252', f => f.kind === 'entry' && f.side < 0),
      mk('Long exits', 'arrowdown', 'abovebar', '#e040fb', f => f.kind === 'exit' && f.exitOf > 0),
      mk('Short exits', 'arrowup', 'belowbar', '#e040fb', f => f.kind === 'exit' && f.exitOf < 0),
      { ...mk('Order fills', 'circle', 'abovebar', '#787b86', () => true), hidden: true, message: 'An order of the strategy filled' },
    );
  };
}
