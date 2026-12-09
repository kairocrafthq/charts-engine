# Kairocraft Charts — User Engine

The User Engine is the part of [Kairocraft Charts](https://charts.kairocraft.io) that runs on your own machine. It
comes with the Premium plan. It keeps the market history in your ClickHouse and serves it to the app in your browser.
It also runs what needs that history around the clock:

- **Market data**: bars, order flow and derivatives history (taker volume, open interest, long / short ratios,
  funding, liquidations) from your ClickHouse, with your own data sources if you have them.
- **Collector**: downloads Binance USDT-M futures history into your ClickHouse, and optionally COIN-M futures and the
  options BVOL volatility index. It uses Binance Vision's public archive, the REST API and the live streams, and stays
  within a share of your IP address's API limits. Other sources (1m bars, each in its own database and data source):
  Bybit, OKX, Hyperliquid, any CCXT exchange, Yahoo Finance through yfinance (unofficial, personal use only), and with
  your own account Alpaca (US stocks) and Polygon / Massive (stocks, forex, crypto).
- **Screener and strategy tester**: screens, backtests and parameter optimisation on the full history. They run in
  the backtester (numpy / numba / TA-Lib).
- **Server-side alerts, 24/7**: price, drawing, indicator (including your own ChartScript indicators), watchlist,
  screener and strategy alerts. Paper-trading strategies and the paper accounts' orders also run here.

Your account, layouts, drawings, alerts and other content stay in the cloud. The engine reads the definitions it
needs from the cloud and sends results back: alert events, paper trades and fills. For its licence it sends its
version and a machine fingerprint (a hash). Market data stays on your machine.

## Install

You need Docker and a Premium plan. On the machine that will run the engine:

```sh
curl -fsSL https://charts.kairocraft.io/install-engine.sh | sh
```

The installer writes the files of `deploy/` to `~/kairocraft-engine` (`.env` with a ClickHouse password and a setup token), starts
the engine and prints a setup link. Open it, make a pairing code in the app (user menu → User Engine… → Pairing
code) and enter it. The engine is paired with your account and gets its licence.

Without the installer:

```sh
cd deploy && cp .env.example .env    # set CH_PASSWORD (and SETUP_TOKEN)
docker compose --profile clickhouse up -d
```

To update: `docker compose pull && docker compose up -d`.

Profiles (`COMPOSE_PROFILES` in `.env`):

| Profile | What |
|---|---|
| `clickhouse` | the bundled ClickHouse (leave it out to use your own: `CH_URL`, `CH_USER`, `CH_PASSWORD`) |
| `caddy` | a server with its own name: HTTPS with Let's Encrypt (`ENGINE_DOMAIN`, `ACME_EMAIL`; ports 80 / 443) |
| `tailscale` | reach it from your devices through Tailscale (`TS_AUTHKEY`; Funnel for a public https name) |
| `cloudflared` | reach it through a Cloudflare Tunnel (`CF_TUNNEL_TOKEN`) |

The app in your browser calls the engine directly, at `http://localhost:8090` on the same computer or at the
address you give it in the app.

## Configuration

| Variable | Default | |
|---|---|---|
| `CLOUD_URL` | `https://api.charts.kairocraft.io` | the cloud API the engine pairs with |
| `ALLOWED_ORIGINS` | `https://charts.kairocraft.io` | the app's origin (CORS; comma separated) |
| `SETUP_TOKEN` | – | the setup page pairs only with it (the installer makes one) |
| `ENGINE_KEY` | – | an engine key made in the app, instead of pairing on the setup page |
| `CH_URL`, `CH_USER`, `CH_PASSWORD`, `CH_MARKET_DB` | bundled ClickHouse, `default` | the market data |
| `ENGINE_BIND`, `ENGINE_PORT` | `127.0.0.1`, `8090` | where it listens |
| `ENGINE_DATA_DIR` | `/data` | its own state: the key, the licence, data sources, collector settings |
| `SECRET_KEY` | made on the first start | encrypts the data sources' passwords |

## How it works

```
browser (the app) ──bearer JWT──▶ engine ──▶ ClickHouse (market data)
        │                           │  ├──▶ backtester (screener, backtests, paper steps)
        │                           │  └──▶ jsworker (ChartScript, no network)
        └──────▶ cloud ◀────────────┘  engine key: users' definitions in, results out; licence
```

- **Users** come as short-lived access tokens (EdDSA JWTs). The cloud signs them and the engine checks them against
  the cloud's public keys (`engine/tokens.py`). The engine has no users table and serves only its own account (the
  users of its engine key).
- **Licence**: the cloud signs a licence JWT for a paired engine on a plan with User Engines. It is bound to the
  engine's key and renewed every hour (`engine/licence.py`). Without a valid licence the engine serves nothing
  except its version, the setup page and pairing, and its loops stop. The backtester checks the licence on every
  call too (`backtester/licence_gate.py`). There is no grace period.
- **The cloud's functions**: the engine reads and writes the users' content only by calling a fixed set of cloud
  functions by name (`engine/cloudrpc.py`). [`rpc_contract.json`](rpc_contract.json) lists them. The engine's tests
  check that it calls only these, and the cloud's tests check that it serves each of them.
- **ChartScript** (custom indicators) runs in `jsworker`: Node with no network, a read-only file system, no
  capabilities, as nobody. It uses the same JavaScript as the app (`static/js`).

## Access from other devices

Optional, on the engine's page (*Access from other devices*): Tailscale Funnel (an auth key), Cloudflare Tunnel (a
tunnel token and its public hostname, service `http://localhost:8080`) or the engine's own address. The engine runs
`tailscaled` / `cloudflared` itself (in its image), reports the address to your account and shows it as a QR code
that opens the app on your phone with this engine.

## Market data

The collector creates these tables in `CH_MARKET_DB` and marks them as its own. It writes only to tables it made.
Your own data sources can point at other tables and columns (admin → Data sources).

| Table | Content |
|---|---|
| `backtest_1m_klines`, `backtest_1h_klines`, `backtest_4h_klines`, `backtest_1d_klines` | OHLCV bars (symbol, timestamp, open, high, low, close, volume) |
| `klines_1m_flow` | per 1m bar: quote volume, trades, taker buy volume |
| `funding_rates` | settled funding: funding_time, funding_rate, mark_price |
| `futures_metrics_5m` | open interest (oi, oi_usd), top account / position and global long / short ratios |
| `liquidations_1m` | per minute: long / short liquidated USD and counts |
| `klines_1s` | 1-second bars with taker buy volume and trades (the collector's trades symbols) |
| `book_depth` | order book snapshots every 30 s: depth and notional within ±0.2 … 5 % (Vision bookDepth, the trades symbols) |
| `footprint_1m` | per minute and price: takers' volume bought / sold (the collector's trades, for its trades symbols): footprint on history |

`live_1m_klines`, when it exists, gives the screener today's bars.

The other markets have the same tables in their own databases, each with its own data source:

| Market | Database | Data source | Notes |
|---|---|---|---|
| COIN-M futures | `<CH_MARKET_DB>_cm` | `BINANCECM` (live: Binance COIN-M) | volume in contracts (100 USD for BTC, 10 USD for the others); `oi_usd` = contracts × size |
| Source plugins | `<CH_MARKET_DB>_<id>` (bybit, okx, hyperliquid, ccxt, alpaca, polygon, yahoo) | BYBIT, OKX, HYPERLIQUID, the CCXT exchange (KRAKEN …), ALPACA, POLYGON, YAHOO (no live) | 1m bars + 1h / 4h / 1D; funding for Bybit, OKX, Hyperliquid |
| Options | `<CH_MARKET_DB>_options` | `BVOL` (no live) | the BVOL index (BTCBVOLUSDT, ETHBVOLUSDT) as 1m bars of its per-second values, no volume; Vision only, a day behind |

## Development

Python 3.12+ (stdlib only) and Node 22+ for the engine; the backtester's packages are in
`backtester/requirements.txt`.

```sh
python3 -m unittest discover -s tests -t .      # unit tests
docker build -f docker/engine.Dockerfile -t charts-engine .
```

`server.py` runs the engine from source (`CLOUD_URL`, `CH_URL`, … in the environment or in `.env`).

## Licence

[Elastic License 2.0](LICENSE). You may use, copy, modify and run the engine, also for your own business. You may
not offer it to others as a hosted or managed service, and you may not remove or work around its licence checks.
