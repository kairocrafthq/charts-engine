# Python backtest engine

A Python port of the app's JavaScript backtest engine: it runs a strategy on ClickHouse klines and gives the same
trades, rule for rule, fast enough for large searches: whole arrays in numpy, the trade loop compiled with numba.

It powers the screener, the strategy tester and paper trading through the backtester service (`backtester/server.py`).
Candles come from a provider set per request (`data.use(provider)`): the service's in-memory cache of the latest bars
(`bt/market.py recent_provider`) or a backtest window read from ClickHouse (`window_provider`).

## Modules

| File | What it does |
|---|---|
| `data.py` | Loads klines from ClickHouse, one month per query, read only. Builds 30m from 1m like the Node engine. `Candles` holds one symbol's series and splits it into gap-free segments. |
| `indicators.py` | All indicators, named and parameterised like the Node engine. Each is parity-checked. |
| `strategy.py` | The strategy format (plain dicts), `Frame` (one window of one symbol with warm-up and higher-timeframe alignment), and export to the Node strategy JSON (`to_engine`). |
| `expr.py` | Runs the app's own strategy JSON (`longCondition`, `longStop`, ...): parses each expression once and evaluates it on whole arrays (`from_engine`). |
| `sim.py` | The trade loop (numba): entries, the four exit kinds, costs. |
| `runner.py` | `run()` for one strategy, symbol and window; `run_many()` for many in parallel on as many processes as free memory allows. |
| `metrics.py` | Net, max drawdown, Sharpe, Sortino, Ulcer, Martin, exposure, open positions, with the formulas of `backend/stats.js`. |
| `regimes.py` | Market and coin regime labels and their alignment to strategy candles without look-ahead. |

The package exports `run`, `run_many`, `workers`, `Frame`, `from_engine` and `to_engine`.

## Strategy format

A strategy is a plain dict: JSON-serialisable, picklable, storable in ClickHouse.

```
operand   {'ind': 'rsi', 'p': [14], 'f': None, 'tf': '4h', 'sh': 0}   candle[sh].rsi_4h(14)
          {'px': 'close', 'sh': 1}                                    candle[1].close
          {'const': 30}                                               30
cond      {'op': '<' | '>', 'a': operand, 'b': operand}
          {'op': 'xup' | 'xdn', 'a': operand, 'b': operand}           candle.crossover(a, b) / crossunder
exit      {'k': 'pct', 'v': 0.02}                                     entry.open * (1 -/+ v)
          {'k': 'atr', 'm': 2, 'p': 14}                               entry.open -/+ entry[1].atr(p) * m
          {'k': 'atr', 'm': 2, 'p': 14, 'tf': '15m'}                  the same with entry[1].atr_15m(p)
          {'k': 'cond', 'c': [cond, ...]}                             exit at the next open when all are true
          {'k': 'lvl', 'a': operand, 'm': 3, 'p': 22, 'floor': 0.03}  Math.max(entry.open * 0.97, <a> - candle.atr(p) * m)
side      {'entry': [cond, ...], 'stop': exit, 'tp': exit}
strategy  {'tf': '15m', 'long': side | None, 'short': side | None}
```

- **Fields:** `f` is the indicator's field (`macd` → `MACD` / `signal` / `histogram`, `bb` → `upper` / `middle` /
  `lower`, ...; see `indicators.FIELDS`).
- **Timeframe:** `tf` on an operand reads a higher timeframe. `None` means the strategy timeframe.
- **Shift:** `sh` looks `sh` candles back.
- **Entry conditions:** all of them must hold (AND).
- **Exits:** written for the side they belong to. A long stop sits below the fill, a short stop above.
- **`lvl` exits:** a trailing level, re-evaluated every candle. `m` adds an ATR offset (away from the price);
  `floor` bounds the level by a fixed % of the fill. For a level above the price, `+` and `Math.min` are used.
- **Export:** `strategy.to_engine(s, symbol)` writes the Node / app JSON. `strategy.from_engine(js)` reads it back
  through `expr.py`.

## Indicators

| Group | Indicators |
|---|---|
| Moving averages | `sma`, `ema`, `hma`, `tema`, `tvwema`, daily `vwap` (resets at 00:00 UTC) |
| Oscillators | `rsi`, `cci`, `stochrsi` (`stochRSI`, `k`, `d`), `mfi`, `ao`, `dpo` |
| Momentum | `macd` (`MACD`, `signal`, `histogram`) |
| Trend strength | `adx` (`adx`, `pdi`, `mdi`) |
| Bands and channels | `bb`, `donchian`, `keltner` (`upper`, `middle`, `lower`) |
| Stop and reverse | `supertrend` (`value`, `trend`, `upper`, `lower`; source `hlc3` or `hl2`), `psar` (`value`, `trend`) |
| Other | `wavetrend` (`wt1`, `wt2`), `atr`, `obv`, `price` (a price field on a higher timeframe) |
| Derivatives (this repository only, not in the Node engine) | `oi` (`usd`, `coin`), `oichg(n)` (% over n bars), `lsr` (`accounts`, `top_accounts`, `top_positions`), `funding` (%), `liq` (`longs`, `shorts`, `total`): values from `data.flow(candles, kind)`, which the service's provider supplies (`bt/flow.py`); NaN without a provider or data |

Key format, as in the Node engine: `<name>[_<field>](<params>)`, e.g. `rsi(14)`, `macd_histogram(12,26,9)`,
`supertrend_trend(10,3,"hl2")`. Defaults are in `indicators.DEFAULTS`.

- **Implementations:** TA-Lib for sma, ema, rsi, atr, cci, macd, bb, adx. Ports of the Node code, with the same
  order of float operations, for the rest.
- **Rounding:** RSI (also inside stochRSI) and MFI are rounded to 2 decimals, because the Node engine rounds them.
- **Standard definitions:** where the `technicalindicators` library deviated from the standard definition, both
  engines use the standard one: the standard Supertrend, LazyBear wavetrend, TA-Lib MFI, the true high / low in
  stochRSI.
- **Missing values:** before an indicator has a value it is NaN, and every comparison with NaN is false.
- **OBV:** cumulative from the first candle, so its level depends on where the series starts. Use it relative to
  itself (`obv > candle[10].obv`), not against a fixed number.
- **Donchian:** includes the current candle. `candle[1].donchian_upper(20)` is the channel a breakout compares
  against.

Add an indicator only together with a check against the Node engine.

## Simulation rules

`sim.simulate` follows `backend/backtest.js`:

**Entries and positions**

- A signal at candle k's close enters at candle k+1's open.
- One position at a time. A signal while a position is open is ignored, so there is no re-entry on the candle a
  position exits on.
- When long and short both signal, long wins.

**Exit kinds** (per side, stop and take-profit separately)

| Kind | Code | Meaning |
|---|---|---|
| none | 0 | no exit of this kind |
| pct | 1 | a % of the fill, fixed at the entry |
| atr | 2 | m × ATR of the signal candle, fixed at the entry |
| cond | 3 | a condition |
| lvl | 4 | a trailing price level |

**How exits fire**

- **Price levels (pct, atr):** known at the fill and checked from the entry candle on, against high and low. When one
  candle touches both the stop and the take-profit, the stop wins. A candle that opens beyond a level fills at its
  open.
- **Conditions:** true at a candle's close, they exit at the next open, checked from the entry candle's close on.
  They come before any level, and a condition stop comes before a condition take-profit.
- **Trailing levels:** the value at candle i-1's close applies to candle i, from the entry candle on, like
  `backtest.js` re-evaluates an expression that reads `candle.*`. A level that cannot be computed keeps its last
  value.
- **End of data:** a position still open at the end of the window is dropped.

**Costs** (`backend/costDefaults.js`, every leg a market order)

| | Per leg | Round trip |
|---|---|---|
| Fee | 0.05% | 0.10% |
| Slippage | 0.02% | 0.04% |
| Extra on a stop exit | | 0.08% |
| **Total** | | **0.14% at a take-profit, 0.22% at a stop** |

`sim.trade_net(side, entry_px, exit_px, size_usdt=1000)` gives the net per trade. Position size is fixed, 1000 USDT
notional by default. Funding is not modelled.

## Metrics

`metrics.compute(entry_ts, exit_ts, net, initial, start_ms, end_ms, symbol=None, symbols=1)` uses the formulas of
`backend/stats.js`, so a strategy reads the same here and in the app.

| Metric | Meaning |
|---|---|
| `net`, `trades`, `win_pct`, `profit_factor` | Totals over net trades. `stats.js` computes win rate and profit factor on gross profit |
| `max_dd`, `max_dd_pct` | Largest peak-to-trough fall of the closed-trade equity |
| `sharpe`, `sortino` | Daily returns, annualised with √365 |
| `ulcer`, `martin` | Ulcer index of the daily equity; Martin = annualised return % / ulcer |
| `exposure_pct` | Share of the period with a position open, averaged over `symbols` slots |
| `max_open`, `avg_open` | Open positions over time across all symbols |

Equity is closed-trade equity at a fixed position size. Open positions are not marked to market here.

## Known differences and limits

- **Missing values:** while an indicator has no value, Node reads `null`, which JavaScript compares as 0
  (`null < 50` is true). Here it is NaN and every comparison is false. With full warm-up this does not occur.
- **OBV level:** with `warmup='full'` it differs from Node by a constant (a different start), so only relative uses
  match.
- **Intrabar order:** within one candle the engine does not know whether the high or the low came first. The stop
  wins when both are touched (conservative).
- **Not modelled:** funding, partial fills, order-book depth. Slippage is one fixed rate for every coin, too low for
  thin coins.
- **Fixed size:** a position never compounds.
- **No breakeven or time stop:** an exit has no memory of the trade (best price, candles since entry), as in the Node
  engine.
