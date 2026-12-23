# Kairocraft Charts — User Engine

[![tests](https://github.com/kairocrafthq/charts-engine/actions/workflows/tests.yml/badge.svg)](https://github.com/kairocrafthq/charts-engine/actions/workflows/tests.yml)
[![trivy](https://github.com/kairocrafthq/charts-engine/actions/workflows/trivy.yml/badge.svg)](https://github.com/kairocrafthq/charts-engine/actions/workflows/trivy.yml)
[![malware scan](https://github.com/kairocrafthq/charts-engine/actions/workflows/malware.yml/badge.svg)](https://github.com/kairocrafthq/charts-engine/actions/workflows/malware.yml)
[![codeql](https://github.com/kairocrafthq/charts-engine/actions/workflows/codeql.yml/badge.svg)](https://github.com/kairocrafthq/charts-engine/actions/workflows/codeql.yml)
[![bandit](https://github.com/kairocrafthq/charts-engine/actions/workflows/bandit.yml/badge.svg)](https://github.com/kairocrafthq/charts-engine/actions/workflows/bandit.yml)
[![OpenSSF Scorecard](https://api.scorecard.dev/projects/github.com/kairocrafthq/charts-engine/badge)](https://scorecard.dev/viewer/?uri=github.com/kairocrafthq/charts-engine)
[![licence: ELv2](https://img.shields.io/badge/licence-ELv2-blue)](LICENSE)

The User Engine is the part of [Kairocraft Charts](https://charts.kairocraft.io) that runs on your own machine. It
comes with the Premium plan. It keeps the market history in your ClickHouse and serves it to the app in your browser.
It also runs what needs that history around the clock:

- **Market data, bring your own feed**: the engine's model. The data is yours and stays on your machine: bars, order
  flow and derivatives history (taker volume, open interest, long / short ratios, funding, liquidations) in your
  ClickHouse, filled by the collector from the sources below (including your own data subscriptions), or read from
  the market data you already store: any tables or views and column names, one data source per market, a read-only
  user. A data source's ClickHouse can have up to 4 addresses (e.g. on your local network and over a VPN): the first
  that answers is used, an earlier one again once it answers; the status shows which one, the Activity each change.
  Every address must reach the same server (its `serverUUID()`, checked on test, save and before a switch): another
  ClickHouse is its own data source.
- **Collector**: downloads Binance USDT-M futures history into your ClickHouse, and optionally COIN-M futures and the
  options BVOL volatility index. It uses Binance Vision's public archive, the REST API and the live streams, and stays
  within a share of your IP address's API limits. Other sources (1m bars, each in its own database and data source):
  Bybit, OKX, Hyperliquid, any CCXT exchange, Yahoo Finance through yfinance (unofficial, personal use only), and with
  your own account Alpaca (US stocks) and Polygon / Massive (stocks, forex, crypto).
- **Screener and strategy tester**: screens, backtests and parameter optimisation on the full history. They run in
  the backtester (numpy / numba / TA-Lib).
- **Machine learning models** (optional, the `ml` profile): models on the screener's indicators, trained
  walk-forward on your history (out-of-sample scores only), then used as conditions of screens, backtests, paper
  strategies and alerts. They run in the ML service (its own image, `…-ml`).
- **Server-side alerts, 24/7**: price, drawing, indicator (including your own ChartScript indicators), watchlist,
  screener and strategy alerts. Paper-trading strategies and the paper accounts' orders also run here.

Your account, layouts, drawings, alerts and other content stay in the cloud. The engine reads the definitions it
needs from the cloud and sends results back: alert events, paper trades and fills. For its licence it sends its
version and a machine fingerprint (a hash). Market data stays on your machine.

## Install

You need a Premium plan (or its trial) and a computer with Docker: 2 CPU cores, 4 GB RAM, and disk for the history
(about 1 GB per year of 1m bars for 50 symbols). The images are built for Intel / AMD (amd64) and ARM (arm64, e.g.
Apple Silicon), and run the same on every system below.

Pick your system; every way ends with a **setup link**. [After installing](#after-installing-all-systems) is the
same for all.

The installer comes from this repository's **GitHub release**, never from our website, and checks what it downloads:
the release's files (docker-compose.yml with every image pinned by its sha256 digest) must have the sha256 written
into that release's `install.sh`, and with [cosign](https://docs.sigstore.dev/cosign/system_config/installation/)
installed it checks their signature too. Before running it you can check the installer itself
([Verify the release](#verify-the-release-and-the-images)):

```sh
gh attestation verify install.sh --repo kairocrafthq/charts-engine
```

It is downloaded to a file and then run (not piped into `sh`), and all its steps are in one function called on its
last line: a download cut short runs nothing.

### Windows

The installer runs in WSL 2 (Linux inside Windows), which Docker Desktop uses anyway.

1. Open **PowerShell as administrator** and install WSL with Ubuntu; restart when it asks:

   ```powershell
   wsl --install
   ```

2. Install [Docker Desktop for Windows](https://docs.docker.com/desktop/setup/install/windows-install/) with the
   *Use WSL 2* option, and start it. In its *Settings → Resources → WSL integration*, turn on **Ubuntu**.
3. Open **Ubuntu** from the Start menu (the first time it asks for a user name and password) and run the installer
   there:

   ```sh
   curl -fsSLO https://github.com/kairocrafthq/charts-engine/releases/latest/download/install.sh
   sh install.sh
   ```

The engine's files go to `~/kairocraft-engine` inside Ubuntu (in Explorer: `\\wsl$\Ubuntu\home\<you>\kairocraft-engine`).
Open the setup link in your normal Windows browser: `localhost` reaches the engine. Docker Desktop must be running
for the engine to run: turn on *Start Docker Desktop when you sign in to your computer* in its settings.

### macOS

1. Install [Docker Desktop for Mac](https://docs.docker.com/desktop/setup/install/mac-install/) (Apple Silicon or
   Intel) and start it: wait until its whale icon in the menu bar says *Docker Desktop is running*.
2. Open **Terminal** (Applications → Utilities) and run the installer:

   ```sh
   curl -fsSLO https://github.com/kairocrafthq/charts-engine/releases/latest/download/install.sh
   sh install.sh
   ```

The engine's files go to `~/kairocraft-engine` (your home folder). Docker Desktop must be running for the engine to
run: turn on *Start Docker Desktop when you sign in* in its settings.

### Linux

1. Install Docker Engine (Ubuntu, Debian, Fedora …: [docs.docker.com/engine/install](https://docs.docker.com/engine/install/)).
2. Let your user run Docker without `sudo` (log out and in afterwards; with `sudo sh install.sh` the files would go
   to root's home folder, `/root/kairocraft-engine`):

   ```sh
   sudo usermod -aG docker "$USER"
   ```

3. Run the installer:

   ```sh
   curl -fsSLO https://github.com/kairocrafthq/charts-engine/releases/latest/download/install.sh
   sh install.sh
   ```

The engine's files go to `~/kairocraft-engine`. On a server (a VPS) with a domain name, add HTTPS with Let's
Encrypt:

```sh
ENGINE_DOMAIN=engine.example.com ACME_EMAIL=you@example.com sh install.sh
```

### After installing (all systems)

The installer pulls the images (by digest), writes `.env` once (random passwords and `SECRET_KEY`, the key of the
passwords and API keys you enter later), starts the engine with its own ClickHouse and ends with:

```
  Setup:    http://localhost:8090/setup?token=…
  Address:  http://localhost:8090
```

1. Open the **Setup** link in your browser.
2. In the app, make a pairing code: user menu → *User Engine…* → *Pairing code*. Enter it on the setup page: the
   engine is paired with your account and gets its licence.
3. On the engine's page, start the collector if you want stored history (it is off until you accept its terms).

**The engine's page** (`http://localhost:8090/setup`, or its network address) is its control panel: a headline with
its state (*Running*, *Running, with warnings*, *Needs attention*), then a light and a line for every part, refreshed
every 10 seconds: the cloud link, the pairing and the licence, the version (up to date, or the newer release with its
steps), ClickHouse, the backtester, the custom indicator sandbox, the alert checks, and each market data source (the
collector's Binance and the other exchanges: whether their websocket is open and when its last message came; your own
ClickHouse servers). *Use It from Other Devices* shows the address and the root certificate's steps for each device
when HTTPS on your network is on (below); *Settings* (signed in) holds the collector, the data sources and the
*Activity*. Every amber or red light links to its section of the **guide** (`/guide` on the engine: install, pair,
collect, other devices, update, back up, logs, fix a problem, uninstall, in plain words).

| | Command (in the terminal, in `~/kairocraft-engine`; on Windows in Ubuntu) |
|---|---|
| Update | download the newer release's `install.sh` and run it, in any folder (it finds the installed engine's folder, also one chosen with `ENGINE_DIR`, and keeps its `.env`, the pairing and the data; it stops if the data is there without its `.env`); the images are pinned by digest, so `docker compose pull` alone does not change them. When there is one, the engine's setup page and the app (user menu → *User Engine…*) show it with these steps |
| Stop / start | `docker compose stop` / `docker compose start` |
| Logs | the engine's page → *Settings* → *Activity* (what it did, in sentences; *Download diagnostics* for a support request, passwords and keys removed); in the terminal `docker compose logs -f engine` (one JSON line per event) |
| Remove | `docker compose down -v` (deletes the data too), delete the folder, revoke the engine in the app |

The installer is [`deploy/install.sh`](deploy/install.sh) in this repository (the release's copy has the release's
version and sha256 filled in): read it before running it. Options (environment variables before `sh`): `ENGINE_DIR`,
`ENGINE_PORT` (8090), `ENGINE_BIND=0.0.0.0` (reachable from your local network, not only this computer), `CH_URL` /
`CH_USER` / `CH_PASSWORD` (your own ClickHouse instead of the bundled one).

## Install by hand (advanced, any system)

The same images and hardening, without the installer.

### Docker Compose

The release's `kairocraft-engine-<version>.tar.gz` has the compose files with every image pinned by its digest:

```sh
V=<version>   # a release, e.g. 1.0.0
curl -fsSLO https://github.com/kairocrafthq/charts-engine/releases/download/v$V/kairocraft-engine-$V.tar.gz
gh attestation verify kairocraft-engine-$V.tar.gz --repo kairocrafthq/charts-engine
tar -xzf kairocraft-engine-$V.tar.gz && cd kairocraft-engine
cp .env.example .env        # set CH_PASSWORD, SETUP_TOKEN and SECRET_KEY (long random strings)
docker compose --profile clickhouse up -d
```

Then open `http://localhost:8090/setup?token=<SETUP_TOKEN>`. Without a release (from a clone of this repository),
`deploy/` works the same with `:latest` images.

### Plain `docker run`

On Windows run these in Ubuntu (WSL), as above. The engine is three containers: the **engine** (the API the app talks to), the **jsworker** (runs your ChartScript
indicators, with no network at all) and the **backtester** (screener and backtests, reached only by the engine).
With your own ClickHouse (`CH_URL`), and `VERSION` set to `latest` or a release tag:

```sh
IMG=ghcr.io/kairocrafthq/charts; VERSION=latest   # better: a release's digests, e.g. $IMG-engine@sha256:… (its notes)
docker network create kairocraft-engine

# jsworker: user scripts; no network, read-only, no capabilities, unprivileged (nobody)
docker run -d --name engine-jsworker --restart unless-stopped \
  --network none --read-only --cap-drop ALL --security-opt no-new-privileges \
  --user 65534:65534 --memory 768m --pids-limit 64 \
  -v engine-jsrun:/run/jsrun \
  $IMG-jsworker:$VERSION

# backtester: no published port (only the engine reaches it), read-only, no capabilities, unprivileged (10001)
docker run -d --name engine-backtester --restart unless-stopped \
  --network kairocraft-engine --network-alias backtester \
  --read-only --tmpfs /cache:uid=10001,gid=10001 --cap-drop ALL --security-opt no-new-privileges \
  --memory 1500m --pids-limit 64 \
  -e CLOUD_URL=https://charts.kairocraft.io \
  $IMG-backtester:$VERSION

# engine: listens on this computer only (127.0.0.1), read-only, no capabilities, unprivileged (10001; group 65534
# for the jsworker's socket); it writes only to its volume (/data) and /tmp
docker run -d --name engine --restart unless-stopped \
  --network kairocraft-engine \
  --read-only --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges --group-add 65534 \
  -p 127.0.0.1:8090:8080 \
  -v engine-data:/data -v engine-jsrun:/run/jsrun \
  -e CLOUD_URL=https://charts.kairocraft.io -e CLOUD_PUBLIC_URL=https://charts.kairocraft.io \
  -e ALLOWED_ORIGINS=https://charts.kairocraft.io -e SETUP_TOKEN=<a random string> \
  -e CH_URL=http://<your-clickhouse>:8123 -e CH_USER=<user> -e CH_PASSWORD=<password> \
  -e SECRET_KEY=<a long random string, kept: it encrypts the passwords and API keys you enter> \
  -e BACKTESTER_URL=http://backtester:8090 \
  $IMG-engine:$VERSION

# optional, machine learning models: like the backtester, plus a volume for the trained models
docker run -d --name engine-ml --restart unless-stopped \
  --network kairocraft-engine --network-alias ml \
  --read-only --tmpfs /cache:uid=10001,gid=10001 --tmpfs /tmp --cap-drop ALL --security-opt no-new-privileges \
  --memory 2g --pids-limit 64 -v engine-models:/data/models \
  -e CLOUD_URL=https://charts.kairocraft.io \
  $IMG-ml:$VERSION
```

With Compose, the ML service is the `ml` profile (`COMPOSE_PROFILES=ml` in `.env`, its memory `ML_MEMORY`). The
installer turns it on with `ENGINE_ML=1 sh install.sh` (about 450 MB to download: PyTorch's CPU build and its helpers;
1.4 GB on disk) and off with `ENGINE_ML=0 sh install.sh` (its container and image removed, trained models kept). The
engine's setup page shows whether it runs and, when not, the lines to paste.

Then open `http://localhost:8090/setup?token=<SETUP_TOKEN>`. Without ClickHouse the engine starts but has no market
history: use Compose's `clickhouse` profile, or run `clickhouse/clickhouse-server` on the same network.

The engine does not need `--privileged`, the Docker socket, host networking or any capability, also for the
Tailscale / Cloudflare tunnels (they run in user space).

Compose profiles (`COMPOSE_PROFILES` in `.env`):

| Profile | What |
|---|---|
| `clickhouse` | the bundled ClickHouse (leave it out to use your own: `CH_URL`, `CH_USER`, `CH_PASSWORD`) |
| `caddy` | a server with its own name: HTTPS with Let's Encrypt (`ENGINE_DOMAIN`, `ACME_EMAIL`; ports 80 / 443) |
| `tailscale`, `cloudflared` | a tunnel in its own container (`TS_AUTHKEY` / `CF_TUNNEL_TOKEN`); simpler: the engine's page, *Access from Other Devices*, runs them inside the engine |

The app in your browser calls the engine directly, at `http://localhost:8090` on the same computer or at the
address you give it in the app.

## What is required, what is optional

| | Required? | |
|---|---|---|
| The engine, the jsworker, the backtester | yes | the three images |
| The ML service | no | its own image, for machine learning models (`ml` profile) |
| ClickHouse | yes, for history | bundled (`clickhouse` profile) or your own; without it only live data |
| The cloud (`CLOUD_URL`) | yes | pairing, the licence (no licence, no service), your alerts' definitions |
| The collector | no | off until you accept its terms and start it on the engine's page |
| Each collector source (Binance markets, Bybit, OKX, Hyperliquid, CCXT, Alpaca, Polygon, Yahoo) | no | each off until you turn it on |
| Access from other devices (Tailscale for your devices, Cloudflare Tunnel, own address) | no | off (*this computer only*) until you choose one |
| Caddy (HTTPS with your own domain) | no | the `caddy` profile |

## Configuration

| Variable | Default | |
|---|---|---|
| `CLOUD_URL` | `https://charts.kairocraft.io` | the cloud API the engine pairs with |
| `CLOUD_PUBLIC_URL` | `https://charts.kairocraft.io` | the app, for the engine page's sign-in |
| `ALLOWED_ORIGINS` | `https://charts.kairocraft.io` | the app's origin (CORS; comma separated) |
| `SETUP_TOKEN` | – | the setup page pairs only with it (the installer makes one; without it the engine makes one at its first start, keeps it in `ENGINE_DATA_DIR/setup-token` and prints the setup link) |
| `ENGINE_KEY` | – | an engine key made in the app, instead of pairing on the setup page |
| `CH_URL`, `CH_USER`, `CH_PASSWORD`, `CH_MARKET_DB` | bundled ClickHouse, `default` | the market data |
| `TRUST_PROXY` | – | `1` behind a reverse proxy (the installer sets it with `ENGINE_DOMAIN` or `ENGINE_LAN_IP`): client addresses for the rate limits come from `X-Forwarded-For` |
| `AUTH_RATE_LIMIT` | `20` | pairing tries on the setup page per address in 5 minutes |
| `ENGINE_BIND`, `ENGINE_PORT` | `127.0.0.1`, `8090` | where it listens (Compose) |
| `ENGINE_LAN_IP`, `ENGINE_LAN_PORT` | –, `8443` | HTTPS on your local network (profile `lan-https`): the engine at `https://<ENGINE_LAN_IP>:<ENGINE_LAN_PORT>` ("An engine on another computer of your network") |
| `ENGINE_DATA_DIR` | `/data` | its own state: the key, the licence, data sources, collector and access settings |
| `LOG_RETENTION_DAYS` | `14` | how long the engine keeps its events (the page's *Activity*, `ENGINE_DATA_DIR/activity.jsonl`; 1 .. 365); also capped at 5 MB |
| `LOG_MAX_SIZE`, `LOG_MAX_FILES` | `10m`, `3` | Docker's log files per container, rotated (Compose) |
| `LOG_LEVEL` | `info` | `debug`, `info`, `warn` or `error` |
| `SECRET_KEY` / `SECRET_KEY_FILE` | – (the installer makes one in `.env`) | encrypts the data sources' passwords and the API keys / tunnel tokens you enter (Fernet); not in the data volume. `SECRET_KEY_FILE`: a file with it, e.g. a Docker secret |

## How it works

```
browser (the app) ──bearer JWT──▶ engine ──▶ ClickHouse (market data)
        │                           │  ├──▶ backtester (screener, backtests, paper steps)
        │                           │  └──▶ jsworker (ChartScript, no network)
        └──────▶ cloud ◀────────────┘  engine key: users' definitions in, results out; licence
```

- **Users** come as short-lived access tokens (EdDSA JWTs). The cloud signs them and the engine checks them against
  the cloud's public keys (`engine/tokens.py`). The engine has no users table and serves only its own account (the
  users of its engine key). Refused tokens are limited per address (60 in 5 minutes, then 429); while the cloud's
  keys cannot be fetched it answers 503.
- **Licence**: the cloud signs a licence JWT for a paired engine on a plan with User Engines. It is bound to the
  engine's key and renewed every hour (`engine/licence.py`). Without a valid licence the engine serves nothing
  except its version, the setup page and pairing, and its loops stop. The backtester checks the licence on every
  call too (`backtester/licence_gate.py`). There is no grace period. The collector alone keeps collecting while
  the cloud is only **unreachable** (no connection, DNS, a 5xx, a proxy's 403): for up to 7 days after the licence
  expired (`COLLECT_OFFLINE_DAYS`), and only on an engine that has held a valid licence, so an outage leaves no gap
  in your history. It stops at once on the cloud's **signed** refusal (a revoked key, a plan without the engine, a
  copy on another machine). It also keeps the cloud's last answer on its terms for that time.
- **The cloud's functions**: the engine reads and writes the users' content only by calling a fixed set of cloud
  functions by name (`engine/cloudrpc.py`). [`rpc_contract.json`](rpc_contract.json) lists them. The engine's tests
  check that it calls only these, and the cloud's tests check that it serves each of them.
- **ChartScript** (custom indicators) runs in `jsworker`: Node with no network, a read-only file system, no
  capabilities, as nobody. It uses the same JavaScript as the app (`static/js`).

## Network: what the engine connects to

The engine opens connections only to the hosts below, and only when the feature that needs them is on. There is no
telemetry, no analytics, no update check of its own (the cloud's answer to its hourly licence renewal names a newer
release, if there is one: the setup page then shows it with the update steps) and no connection to your local network
other than the ClickHouse servers you configure. You can check this in the source: the exchanges' addresses are in `engine/live.py`,
`engine/collector/` and `backtester/bt/live.py`, the tunnels in `engine/access.py`; the cloud, ClickHouse and the
backtester are the addresses you set (`CLOUD_URL`, `CH_URL` and your data sources, `BACKTESTER_URL`).

| Destination | When | What for |
|---|---|---|
| the cloud (`CLOUD_URL`) | always | pairing, the hourly licence, your alerts' / paper strategies' definitions in, their results out; it sends its version, a machine fingerprint (a hash) and its address for other devices (if you set one) |
| your ClickHouse (`CH_URL`) and the ClickHouse servers you add as data sources | always / if you add them | the market data |
| `fapi.binance.com`, `api.binance.com`, `dapi.binance.com` (REST) | market data routes, the screener, the backtester | bars beyond your history, symbols, quotes, open interest |
| `fstream.binance.com`, `dstream.binance.com` (websocket) | the collector's live streams | live bars, liquidations, trades |
| `data.binance.vision` (and its file list on `s3-ap-northeast-1.amazonaws.com`) | the collector's backfill | Binance's public history files |
| `api.bybit.com` / `stream.bybit.com`, `www.okx.com` / `ws.okx.com`, `api.hyperliquid.xyz`, the CCXT exchange's API, `data.alpaca.markets`, `api.polygon.io`, Yahoo Finance (`*.yahoo.com`) | only the collector sources you turn on | their bars and funding |
| Tailscale (`*.tailscale.com`, its relays) or Cloudflare (its tunnel edge) | only if you choose that access mode | the tunnel |

Inbound: only its port, published on `127.0.0.1` (this computer) unless you change `ENGINE_BIND`. The jsworker has
no network at all; the backtester has no published port and is reached only by the engine.

Docker does not limit outbound traffic by itself. To enforce the list above, put the engine behind your firewall or
an egress proxy that allows only these hosts.

## What the app in your browser can do with your engine

The app (charts.kairocraft.io) is JavaScript that our cloud serves; it runs in your browser and calls your engine's
API directly — that is how the charts get their data. The engine allows exactly this: it answers only the app's
origin (`ALLOWED_ORIGINS`, CORS), only requests carrying a token our cloud signed for a user of **your account**
(no cookies; another account gets 403), and only while its licence is valid. So whoever controls the app's
JavaScript can use your engine's API as your open app does. What that API gives:

| The app's token can | It cannot |
|---|---|
| read market data: symbols, bars, order flow, quotes (`/api/symbols`, `/api/bars`, `/api/flow`, …) | change the engine's settings: data sources, collector, exchange budget and access need you to **sign in on the engine's own page** (a token bound to this engine; the app's token gets 403) |
| run the screener, backtests and the optimizer on that data | read a stored password, API key or tunnel token: the API returns only whether one is set (they are encrypted with `SECRET_KEY`) |
| place **paper** orders (simulated, at the last price) | place orders on an exchange: the engine holds no exchange account keys |
| read the engine's status and licence | run commands, read or write files, or send its own SQL: the queries are fixed, on the tables you mapped |

Custom indicators (yours, or ones you added from the community list) run in the jsworker, which has no network.

**Why the risk is low with the bundled ClickHouse.** It holds only market data the collector fetched from the
exchanges' public APIs — bars, trades, funding, open interest: nothing about you, nothing that is not public anyway.
It has no published port (only the engine reaches it, inside the compose network), and its password is in `.env`,
never sent over the API. At worst, a misused API reads public market data or keeps the machine busy with screens
and backtests; the engine listens on `127.0.0.1` unless you change `ENGINE_BIND`.

**With your own ClickHouse as a data source**, give the engine a **read-only user** limited to the databases it
reads (the engine's page warns when the user can write). Then even a misused engine cannot change your data or
read other databases.

To be complete: the tokens come from our cloud, so a compromise of the cloud itself could also sign a settings
token for your engine. Signing in on the engine's page is checked against the engine's pairing; you can revoke the
engine in the app at any time (it stops serving), and stopping it (`docker compose stop`) ends all access.

## Security and transparency

You run this code on your machine, so you should be able to check what it does. Found a vulnerability? Report it
privately: [SECURITY.md](SECURITY.md). The source is all here, the images
are built from it by the public workflow [`images.yml`](.github/workflows/images.yml), and the scans below run in
public on every change and **every day** (their state: the badges at the top).

### Verify the release and the images

Every release is built by the public workflow [`images.yml`](.github/workflows/images.yml) from its tag, and
everything it publishes can be checked:

- **Build provenance** (SLSA, signed by GitHub): which commit and which workflow built each image and each file.

  ```sh
  gh attestation verify install.sh --repo kairocrafthq/charts-engine
  gh attestation verify oci://ghcr.io/kairocrafthq/charts-engine@sha256:<digest> --repo kairocrafthq/charts-engine
  ```

- **Signatures** (cosign, keyless: the certificate names the workflow and the tag):

  ```sh
  cosign verify ghcr.io/kairocrafthq/charts-engine@sha256:<digest> \
    --certificate-identity https://github.com/kairocrafthq/charts-engine/.github/workflows/images.yml@refs/tags/v<version> \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com
  cosign verify-blob install.sh --bundle install.sh.sigstore.json \
    --certificate-identity https://github.com/kairocrafthq/charts-engine/.github/workflows/images.yml@refs/tags/v<version> \
    --certificate-oidc-issuer https://token.actions.githubusercontent.com
  ```

- **Pinned by digest**: the release's docker-compose.yml names each image by its sha256 digest (not `:latest`); the
  Dockerfiles name their base images by digest; the workflows name every action by its commit SHA; the Python
  packages are locked with their hashes (`docker/engine-requirements.txt`, `backtester/requirements.txt`; pip
  `--require-hashes`); the Tailscale / cloudflared downloads are checked against their sha256. Dependabot proposes
  the updates.
- **Reproducible**: build the same tag yourself and you get the same image digests. The build uses the commit's
  time for every file (`SOURCE_DATE_EPOCH`), no package index at build time other than the hashed locks, and no
  `apt-get upgrade` (the base image's digest carries Debian's fixes):

  ```sh
  V=<version>   # e.g. 1.0.0
  git clone https://github.com/kairocrafthq/charts-engine && cd charts-engine && git checkout v$V
  docker buildx create --name repro --driver docker-container
  export SOURCE_DATE_EPOCH=$(git log -1 --format=%ct)
  # the same options as the release workflow (.github/workflows/images.yml): its labels, no BuildKit attestations,
  # an image (Docker media types) with the timestamps rewritten
  docker buildx build --builder repro --platform linux/amd64 -f docker/engine.Dockerfile \
    --build-arg SOURCE_DATE_EPOCH --provenance=false --sbom=false \
    --label org.opencontainers.image.source=https://github.com/kairocrafthq/charts-engine \
    --label org.opencontainers.image.revision=$(git rev-parse HEAD) \
    --label org.opencontainers.image.version=$V --label org.opencontainers.image.licenses=Elastic-2.0 \
    --output type=docker,dest=engine.tar,rewrite-timestamp=true --metadata-file engine.json .
  grep containerimage.digest engine.json
  docker buildx imagetools inspect ghcr.io/kairocrafthq/charts-engine:$V   # its linux/amd64 manifest: the same digest
  ```

**Hardening** (the defaults of `deploy/docker-compose.yml` and the commands above): the engine's three
containers (engine, jsworker, backtester) run as an unprivileged user, with a read-only file system, no Linux
capabilities and `no-new-privileges` (the optional ClickHouse, Caddy, Tailscale and Cloudflare containers run as their
images ship them); the engine writes
only to its volume and `/tmp`; the jsworker has no network; pip and npm are removed from the images (not needed to
run). The passwords and API keys you enter are encrypted with Fernet (`engine/secretbox.py`) with `SECRET_KEY`,
which is kept in `.env`, not in the data volume: a copy of the volume alone does not reveal them. Give the
ClickHouse servers you add as data sources a **read-only user**: the engine only reads them, and its page warns when
the user can write. (The engine's own ClickHouse, where the collector stores history, needs a user that writes.)

**The scans** ([`trivy.yml`](.github/workflows/trivy.yml), [`malware.yml`](.github/workflows/malware.yml),
[`codeql.yml`](.github/workflows/codeql.yml), [`bandit.yml`](.github/workflows/bandit.yml),
[`scorecard.yml`](.github/workflows/scorecard.yml); results in the repository's Security tab and each run's
summary, with an SBOM per image):

| Scan | Looks for | Run on |
|---|---|---|
| [Trivy](https://trivy.dev) | known vulnerabilities (CVEs) in OS packages and libraries, committed secrets, Dockerfile / compose misconfigurations | the source, the three images, the released images daily |
| [OSV-Scanner](https://google.github.io/osv-scanner/) | **known malicious packages** (the OpenSSF malicious-packages database, `MAL-…`) and known vulnerabilities | the source's dependency lists, the images |
| [GuardDog](https://github.com/DataDog/guarddog) | **malicious-code patterns**: data exfiltration, obfuscated code, download-and-run, reading credentials, silent processes | our code, our Python dependencies |
| [ClamAV](https://www.clamav.net) | **malware signatures** | every file of each image |
| [CodeQL](https://codeql.github.com) | security bugs in our Python and JavaScript (security-extended queries) | the source, weekly and on changes |
| [Bandit](https://bandit.readthedocs.io) | security mistakes in our Python | the source |
| [OpenSSF Scorecard](https://scorecard.dev) | the repository's practices (reviews, pinned dependencies, dangerous workflows …), published by OpenSSF | weekly |

A run fails on: a committed secret, a known malicious package, a ClamAV detection, or a critical vulnerability that
has a fix.

**Latest results** (2026-12-09, the images of that day, run locally with the same tools; the badges above show the current state):

| Scan (version) | engine | jsworker | backtester |
|---|---|---|---|
| ClamAV 1.5.5 (3,628,211 signatures) | 0 infected / 13,030 files | 0 / 3,165 | 0 / 7,648 |
| OSV-Scanner 2.7.1: known malicious packages | 0 | 0 | 0 |
| Trivy 0.77.0: secrets / misconfigurations | 0 / 0 | 0 / 0 | 0 / 0 |
| Trivy: CRITICAL vulnerabilities | 0 | 0 | 0 |
| Trivy: HIGH / MEDIUM / LOW without a fix (Debian 13 base) | 47 / 55 / 68 | 46 / 60 / 67 | 47 / 55 / 68 |
| Trivy: with a fix available | 24 (Go stdlib in `tailscale` / `cloudflared`, severity not rated) | 0 | 0 |

| Scan on the source | Result |
|---|---|
| Trivy (secrets, misconfigurations, dependencies) | 0 / 0 / 0 |
| OSV-Scanner (dependency lists) | 0 malicious packages |
| GuardDog 3.2.0 | 9 heuristic hits on our code, all reviewed (below); dependencies: numpy 11, numba 18 (test files), TA-Lib 0 |
| Bandit 1.9.4 | 0 high; 62 medium, 20 low, all reviewed (below) |

What the findings are:

- **Vulnerabilities without a fix** (HIGH / MEDIUM / LOW): in Debian 13's own packages (glibc, OpenSSL, util-linux …)
  for which Debian has not released a fix yet; a new base image digest brings them (Dependabot proposes it weekly; the daily scan shows what is open). The only ones with a fix
  elsewhere are in the Go standard library inside the `tailscale` / `cloudflared` binaries (we ship their latest
  releases; the fix comes with their next one). They run only if you turn on that access mode.
- **GuardDog** is a heuristic: it flags capabilities and patterns, not proven malware. On our code it flags: reading
  our own `.env` (`engine/config.py`) and keeping the engine's secret key, the API address of Hyperliquid as "exfiltration" (a constant URL the
  collector fetches bars from), the licence key download from the cloud, starting `tailscaled` / `cloudflared` (the
  access modes) and setting the jsworker socket's permissions (`0660`). On numpy / numba it flags their test files
  (e.g. a test string `/etc/shadow` in numpy's path checks). TA-Lib: no hits.
- **Bandit**: no high-severity finding. The medium ones are SQL built as strings (table and column names come from
  the engine's settings and are quoted; values are query parameters), `urlopen` (fixed https addresses or your own
  `CLOUD_URL` / `CH_URL`), parsing the XML file list of Binance Vision (Python's parser guards against entity
  expansion) and listening on all interfaces inside the container (published on `127.0.0.1` only).

**Check it yourself.** The source is public, the network list above is complete and the containers have no
privileges, so you can run your own security checks, with these tools or any other you trust:

```sh
docker run --rm -v /var/run/docker.sock:/var/run/docker.sock aquasec/trivy image ghcr.io/kairocrafthq/charts-engine:latest
docker save ghcr.io/kairocrafthq/charts-engine:latest -o engine.tar && \
  docker run --rm -v "$PWD:/w" ghcr.io/google/osv-scanner scan image --archive /w/engine.tar
mkdir fs && docker export "$(docker create ghcr.io/kairocrafthq/charts-engine:latest)" | tar -x -C fs && \
  docker run --rm -v "$PWD/fs:/scan:ro" --entrypoint sh clamav/clamav:stable -c 'freshclam -q; clamscan -r -i /scan'
```

**Reporting a vulnerability**: privately, through the repository's *Security → Report a vulnerability* (GitHub's
private reporting). Please do not open a public issue for it.

## An engine on another computer of your network (HTTPS on the LAN)

When the engine runs on the computer whose browser opens the app, nothing is needed: the app reaches
`http://localhost:8090`. When it runs on another computer of your home or office network (a home server, a NAS) and
you open the app on your laptop or phone, the browser refuses a plain `http://192.168.…` address from the app's https
page (mixed content). The optional `lan-https` profile offers the engine at `https://<its address>:8443` with a
certificate of its own certificate authority (a Caddy beside the engine); no Tailscale, no tunnel, nothing leaves your
network. The engine itself stays on `127.0.0.1`.

**On.** The installer asks *Will you open the app on another device of your network?* (answer `y`, then confirm the
address it found), or give the address: `ENGINE_LAN_IP=192.168.1.50 sh install.sh` (also on an installed engine: it
keeps its `.env`). By hand, in `.env`:

```sh
COMPOSE_PROFILES=clickhouse,lan-https
ENGINE_LAN_IP=192.168.1.50     # this computer's address on your network
ENGINE_LAN_PORT=8443           # another one if 8443 is taken
TRUST_PROXY=1
```

then `docker compose up -d`. Reserve that address for this computer in your router (DHCP reservation): the
certificate names it, and a new address needs `ENGINE_LAN_IP` changed. **Off:** take `lan-https` out of
`COMPOSE_PROFILES`, then `docker compose up -d --remove-orphans`.

**The root certificate.** The engine's page offers it (*Use It from Other Devices*, a link to
`https://<address>:8443/kairocraft-engine-root.crt`: the certificate only, never its key) with its SHA-256 fingerprint
and the steps for the device you pick. The installer copies it to `kairocraft-engine-root.crt` in the engine's folder
and prints the same fingerprint (with `openssl`); by hand:

```sh
docker compose cp caddy-lan:/data/caddy/pki/authorities/local/root.crt ./kairocraft-engine-root.crt
```

Install it on **every device that opens the app** (not needed on the engine's own computer, which uses localhost):

| Device | How |
|---|---|
| Windows | as administrator: `certutil -addstore -f Root kairocraft-engine-root.crt` |
| macOS | `sudo security add-trusted-cert -d -r trustRoot -k /Library/Keychains/System.keychain kairocraft-engine-root.crt` |
| Linux | `sudo cp kairocraft-engine-root.crt /usr/local/share/ca-certificates/ && sudo update-ca-certificates` (Chrome on Linux: also *Settings → Privacy and security → Security → Manage certificates → Authorities → Import*) |
| Firefox (any system) | its own store: *Settings → Privacy & Security → Certificates → View Certificates → Authorities → Import*, tick *Trust this CA to identify websites* |
| iPhone, iPad | open the file (AirDrop, mail), *Settings → General → VPN & Device Management* → install the profile, then *Settings → General → About → Certificate Trust Settings* → turn it on |
| Android | *Settings → Security → More security settings → Encryption & credentials → Install a certificate → CA certificate* |

Then enter `https://<address>:8443` in the app's *User Engine…* dialog (pair it from the setup link the installer
prints). Chrome and Edge may ask once whether the app may *access devices on your local network*: allow it.

**Without the root certificate the app cannot reach the engine**: the browser drops the connection before the app
sees why, and the app reports that the engine is not reachable (with a hint to this section). **Installed it and the
app still says so? Reload the app's page**: a browser (Firefox especially) may remember the failed connection of the
open page. Opening
`https://<address>:8443` once and accepting the warning is not enough for long: Caddy renews the certificate about
every 12 hours.

**Security.** A device that trusts this root trusts every certificate this Caddy signs, for any name. Its private key
stays in the `caddylandata` volume on the engine's computer: use this only on a computer where nobody else can sign
in, never copy the volume elsewhere, and remove the root from your devices when you stop using the engine (Windows
`certutil -delstore Root "Caddy Local Authority"`, macOS Keychain Access, the same menus elsewhere).

## Access from other devices

Beyond your network (on your local network: the section above). Optional, on the engine's page (*Access from Other
Devices*):

- **Tailscale (your devices only)**, recommended: an auth key; the engine is reachable at
  `https://<name>.<tailnet>.ts.net` only from your devices signed in to your tailnet (install Tailscale on the phone
  too). It is not published on the internet: the engine never turns on Tailscale Funnel (an engine from before
  2026-12-09 that had Funnel on turns it off).
- **Cloudflare Tunnel**: a tunnel token and its public hostname (service `http://localhost:8080`). The name is
  public: anyone can reach the engine's page, and the engine answers only requests with your account's tokens. Put
  [Cloudflare Access](https://developers.cloudflare.com/cloudflare-one/policies/access/) in front of it to limit who
  reaches it at all.
- **Its own address**: a server of yours (the `caddy` profile) or your own reverse proxy.

The engine runs `tailscaled` / `cloudflared` itself (in its image, in user space, no capabilities), reports the
address to your account and shows it as a QR code that opens the app on your phone with this engine.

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

`live_1m_klines`, when it exists, gives the screener today's bars. `collector_gaps` lists the ranges a source did not
have when the gap repair asked for them.

**Gap repair.** Binance Vision's files and the live streams can leave minutes missing inside the history. The
collector finds those holes (and missing funding settlements) and fills them from the source's REST API, within its
share of the API limits; what the source does not have either (an outage, minutes without trades) is recorded and not
asked again. Each source has its own setting on the engine's page: **automatic** (recommended: every hour) or
**manual** (Coverage → *Repair*). Binance, Bybit, OKX, Hyperliquid and CCXT can be repaired; Alpaca, Polygon and Yahoo
cannot (their markets have sessions, so closed hours look like holes).

**Delete or fill a time range.** On the engine's page (Market Data Collector → *Delete or fill a time range*), for
chosen tables (the collector's own only), every symbol or a list, and whole UTC days:
- **Delete**, then, chosen each time, **leave it empty** (the gap repair is told and does not fill those minutes from
  the exchange; the live streams and the last 36 h's catch-up still write the newest minutes) or **fill it again** from
  Vision at once.
- **Fill** loads only the days the chosen tables do not have, from Vision, into those tables only, also before
  *History from* and for datasets that are off. 1h / 4h / 1D are built from the 1m bars; liquidations have no history
  on Vision (live only), so they can be deleted but not filled. Trades and order book: a list of at most 20 symbols.

**Parallel downloads.** Vision files are loaded 3 at a time by default, up to 8 (Settings): with many symbols, the
daily metrics files (365 a year per symbol) make most of the work. Vision publishes no limit; when it pushes back (429
/ 503), a request waits and is asked again, and the collector runs fewer at a time for a while.

The other markets have the same tables in their own databases, each with its own data source:

| Market | Database | Data source | Notes |
|---|---|---|---|
| COIN-M futures | `<CH_MARKET_DB>_cm` | `BINANCECM` (live: Binance COIN-M) | volume in contracts (100 USD for BTC, 10 USD for the others); `oi_usd` = contracts × size |
| Source plugins | `<CH_MARKET_DB>_<id>` (bybit, okx, hyperliquid, ccxt, alpaca, polygon, yahoo) | BYBIT, OKX, HYPERLIQUID, the CCXT exchange (KRAKEN …), ALPACA, POLYGON, YAHOO (no live) | 1m bars + 1h / 4h / 1D; funding for Bybit, OKX, Hyperliquid |
| Options | `<CH_MARKET_DB>_options` | `BVOL` (no live) | the BVOL index (BTCBVOLUSDT, ETHBVOLUSDT) as 1m bars of its per-second values, no volume; Vision only, a day behind |

**The data sources' terms are the user's responsibility.** The engine fetches data from the sources you turn on,
with your API keys where they need them; their terms of use and data licences (exchanges, Alpaca, Polygon, Yahoo …)
apply to you, including what you may store and for what purpose.

**Yahoo Finance** (the `yahoo` plugin, through [yfinance](https://github.com/ranaroussi/yfinance)) is an
**unofficial source**: Yahoo offers no public API for it, it can change or stop without notice, and its data is for
**personal use** only (Yahoo's terms). Use a licensed source (Alpaca, Polygon) for anything else.

## Development

Python 3.12+ and Node 22+. The engine needs `cryptography` (its stored secrets); the collector's CCXT and Yahoo
plugins the other packages of `docker/engine-requirements.txt` / `engine-nodeps-requirements.txt` (locks made from
the `.in` files with `uv pip compile … --generate-hashes`), the backtester those of `backtester/requirements.txt`.

```sh
python3 -m unittest discover -s tests -t .      # unit tests
docker build -f docker/engine.Dockerfile -t charts-engine .
```

`server.py` runs the engine from source (`CLOUD_URL`, `CH_URL`, … in the environment or in `.env`).

Pull requests are welcome: [CONTRIBUTING.md](CONTRIBUTING.md) says how they get in (applied by a maintainer with you
as co-author, then published here).

## Licence

[Elastic License 2.0](LICENSE). You may use, copy, modify and run the engine, also for your own business. You may
not offer it to others as a hosted or managed service, and you may not remove or work around its licence checks.
