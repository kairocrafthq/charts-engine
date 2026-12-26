#!/usr/bin/env python3
"""The User Engine's server (stdlib only): market data, the screener and strategy tester, the collector, and the
alert, paper and trading loops for its account. Users come as bearer JWTs signed by the cloud; the engine serves
only with a valid licence and only its own account (the users of its engine key).

  python3 server.py
"""
import os
import hmac
import json
import mimetypes
import re
import sys
import threading
import time
import traceback
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import parse_qs, urlparse

from engine import alerts, ch, cloudrpc, config, datasources, flow, licence, live, market, ml, paper, plans, screener, secretbox, tokens, trading
from engine.collector import core as collector, terms as collector_terms
from engine import access, events, health


MARKET_ROUTES = {"symbols", "timeframes", "bars", "flow", "quotes", "symbol", "listing", "screener", "backtest", "optimize", "ml"}
ADMIN_ROUTES = {"datasources", "ratelimit", "collector", "access", "activity", "diagnostics"}   # the engine's own data sources, collector, exchange budget, its events


class HttpError(Exception):
    def __init__(self, status: int, msg: str):
        super().__init__(msg)
        self.status, self.msg = status, msg


_AUTH_HITS: dict = {}
_AUTH_LOCK = threading.Lock()


def _auth_rate(ip: str, sub: str) -> None:
    """Per address and route: AUTH_RATE_LIMIT (20) tries in 5 minutes."""
    now = time.time()
    with _AUTH_LOCK:
        if len(_AUTH_HITS) > 10000:
            _AUTH_HITS.clear()
        hits = [t for t in _AUTH_HITS.get((ip, sub), []) if now - t < 300]
        if len(hits) >= config.AUTH_RATE_LIMIT:
            raise HttpError(429, "Too many attempts, try again in a few minutes")
        hits.append(now)
        _AUTH_HITS[(ip, sub)] = hits


_BAD_TOKENS: dict = {}
BAD_TOKEN_LIMIT = 60   # refused bearer tokens per address in 5 minutes before it is answered 429


def _bad_token(ip: str, count: bool) -> None:
    """Refused bearer tokens per address: guessing or replaying tokens gets slowed down (429)."""
    now = time.time()
    with _AUTH_LOCK:
        if len(_BAD_TOKENS) > 10000:
            _BAD_TOKENS.clear()
        hits = [t for t in _BAD_TOKENS.get(ip, []) if now - t < 300]
        if len(hits) >= BAD_TOKEN_LIMIT:
            _BAD_TOKENS[ip] = hits
            raise HttpError(429, "Too many refused sign-in tokens, try again in a few minutes")
        if count:
            hits.append(now)
        _BAD_TOKENS[ip] = hits


def _symbol(v) -> str:
    s = (v or "").strip()
    if ":" not in s and s:
        r = datasources.resolve(s.upper())
        s = f"{r[0].prefix}:{r[1]}" if r else s
    if not s or not market.known_symbol(s):
        raise HttpError(404, f"Unknown symbol: {s}")
    return s


class Handler(BaseHTTPRequestHandler):
    server_version = "UserEngine"
    protocol_version = "HTTP/1.1"
    # headers and body are two writes: with Nagle the body waits for the client's delayed ACK (~40 ms a response)
    disable_nagle_algorithm = True
    # a client that sends nothing for this long (a half-sent request, an idle keep-alive) is dropped: one thread each
    timeout = 30

    # ------------------------------------------------------------------ plumbing
    def log_message(self, fmt, *args):
        """API requests as JSON lines (event "http"; the log only, not the page's Activity). The setup page's status
        polling is left out when it succeeds (every 10 s per open page)."""
        if not (args and isinstance(args[0], str) and "/api/" in args[0]):
            return
        parts = args[0].split(" ")
        method, path = (parts[0], parts[1].split("?")[0]) if len(parts) > 1 else ("", args[0])
        status = str(args[1]) if len(args) > 1 else ""
        if path in ("/api/setup/health", "/api/setup/status", "/api/version") and status.startswith("2"):
            return
        level = "error" if status.startswith("5") else "warn" if status in ("401", "403", "429") else "info"
        events.log("http", f"{method} {path} {status}", level=level, keep=False, method=method, path=path[:200],
                   status=int(status) if status.isdigit() else status, ip=self.address_string())

    def _raw_body(self) -> bytes:
        """The request body, read once (a refused request's body is drained after it: _dispatch)."""
        if getattr(self, "_raw", None) is None:
            n = int(self.headers.get("Content-Length") or 0)
            if n > 5_000_000:
                self.close_connection = True   # not read: the connection cannot be reused
                raise HttpError(413, "Body too large")
            self._raw = self.rfile.read(n) if n > 0 else b""
        return self._raw

    def _body(self):
        raw = self._raw_body()
        if not raw:
            return {}
        try:
            return json.loads(raw)
        except ValueError:
            raise HttpError(400, "Invalid JSON")

    def _send(self, status: int, body: bytes, ctype: str, extra_headers: dict | None = None, cache: str = "no-store"):
        if len(body) > 1024 and "gzip" in (self.headers.get("Accept-Encoding") or ""):
            import gzip
            body = gzip.compress(body, 5)
            extra_headers = {**(extra_headers or {}), "Content-Encoding": "gzip"}
        self.send_response(status)
        self.send_header("Content-Type", ctype)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        for k, v in {**self._cors(), **(extra_headers or {})}.items():
            self.send_header(k, v)
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def _json(self, obj, status=200, extra_headers: dict | None = None):
        self._send(status, json.dumps(obj, separators=(",", ":")).encode(), "application/json", extra_headers)

    def _user(self):
        ip = self._ip()
        _bad_token(ip, False)
        try:
            user = tokens.user_from_bearer(self.headers)
        except tokens.KeysUnavailable as e:
            raise HttpError(503, str(e)) from None
        if not user:
            sent = bool(self.headers.get("Authorization"))
            why, guess = tokens.refusal() if sent else ("Login required", False)
            # an expired sign-in (a tab left open) is not a guess: it never locks the address out
            _bad_token(ip, sent and guess)
            raise HttpError(401, why if why == "Login required" else f"Sign-in refused: {why.lower()}")
        licence.on_app_request()   # the app is open (the cloud reachable): an expired licence renews now
        return user

    def _ip(self) -> str:
        fwd = (self.headers.get("X-Forwarded-For") or "").split(",")[-1].strip() if config.TRUST_PROXY else ""
        return fwd or self.client_address[0]

    def _cors(self) -> dict:
        """The engine answers the cloud UI's origin (ALLOWED_ORIGINS): bearer tokens, no cookies."""
        origin = (self.headers.get("Origin") or "").rstrip("/")
        if not origin or origin not in config.ALLOWED_ORIGINS:
            return {}
        return {"Access-Control-Allow-Origin": origin, "Vary": "Origin",
                "Access-Control-Allow-Headers": "Authorization, Content-Type",
                "Access-Control-Allow-Methods": "GET, POST, PUT, DELETE, OPTIONS", "Access-Control-Max-Age": "600"}

    # ------------------------------------------------------------------ dispatch
    def do_OPTIONS(self):
        """CORS preflight, with Chrome's private network access (an https page calling http://localhost)."""
        h = self._cors()
        if h and self.headers.get("Access-Control-Request-Private-Network") == "true":
            h["Access-Control-Allow-Private-Network"] = "true"
        self.send_response(204 if h else 403)
        for k, v in h.items():
            self.send_header(k, v)
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        self._dispatch("GET")

    def do_HEAD(self):
        self._dispatch("GET")

    def do_POST(self):
        self._dispatch("POST")

    def do_PUT(self):
        self._dispatch("PUT")

    def do_DELETE(self):
        self._dispatch("DELETE")

    def _dispatch(self, method: str):
        self._raw = None
        try:
            self._route(method)
        finally:
            # a request answered without reading its body: drain it, or its bytes would be read as the next request
            if self._raw is None and not self.close_connection:
                try:
                    self._raw_body()
                except HttpError:
                    pass

    def _route(self, method: str):
        url = urlparse(self.path)
        try:
            if url.path.startswith("/api/"):
                q = {k: v[-1] for k, v in parse_qs(url.query).items()}
                self._api(method, url.path[5:].strip("/").split("/"), q)
            elif method == "GET" and url.path.rstrip("/") in ("", "/setup"):
                self._static("/setup.html")     # the setup page
            elif method == "GET" and url.path.rstrip("/") == "/guide":
                self._static("/guide.html")     # the user guide (the page's lights link to its sections)
            elif method == "GET" and (url.path.startswith("/site/") or url.path == "/js/qr.js"):   # qr.js: the access QR code
                self._static(url.path)
            else:
                raise HttpError(404, "Not found")
        except HttpError as e:
            self._json({"error": e.msg}, e.status)
        except screener.BTError as e:
            self._json({"error": str(e)}, e.status)
        except plans.PlanLimit as e:
            self._json({"error": str(e), "plan_limit": True}, 402)
        except market.NotFound as e:
            self._json({"error": str(e)}, 404)
        except ch.CHError as e:
            sys.stderr.write(f"ClickHouse error: {e}\n")
            self._json({"error": "Database error", "detail": str(e)[:500]}, 502)
        except (BrokenPipeError, ConnectionResetError):
            pass
        except Exception:
            traceback.print_exc()
            self._json({"error": "Server error"}, 500)

    def _static(self, path: str):
        f = (config.STATIC_DIR / path.lstrip("/")).resolve()
        if not str(f).startswith(str(config.STATIC_DIR.resolve())) or not f.is_file():
            raise HttpError(404, "Not found")
        ctype = mimetypes.guess_type(f.name)[0] or "application/octet-stream"
        if ctype.startswith("text/") or ctype in ("application/javascript",):
            ctype += "; charset=utf-8"
        self._send(200, f.read_bytes(), ctype, cache="no-cache")

    # ------------------------------------------------------------------ API
    def _api(self, method: str, parts: list[str], q: dict):
        route = parts[0]
        if route == "version":
            return self._json(version_info())
        if route == "licence" and not parts[1:]:
            return self._json(licence.status())        # this engine's licence (the UI's banner)
        if route == "setup":
            return self._setup(method, parts[1:])
        if not (route in MARKET_ROUTES or (route == "admin" and parts[1:2] and parts[1] in ADMIN_ROUTES)
                or (route == "engine" and parts[1:2] and parts[1] in ("pair", "status"))
                or (route == "trading" and method == "POST" and parts[1:] in (["orders"], ["close"], ["tpsl"]))):
            raise HttpError(404, "Served by the cloud")   # the users' content, accounts and billing

        user = self._user()
        uid = user.id
        # the engine serves its account only (once paired; before, any signed-in user of the cloud may pair it)
        own = cloudrpc.owners()
        engine_owner = bool(own and uid in own)
        if engine_owner:
            collector.note_activity()   # someone uses the engine: the collector's REST share drops
        if own and not engine_owner and parts[:2] != ["engine", "status"]:
            raise HttpError(403, "This User Engine belongs to another account")
        if route == "engine":
            return self._engine(method, parts[1:], uid, bool(own))
        lic = licence.status()   # no valid licence: only pairing and the status (no grace)
        if not lic["ok"]:
            raise HttpError(403, lic["error"])

        if route == "admin":   # the engine's data sources, collector and exchange budget: its account's users
            if not engine_owner:
                raise HttpError(403, "Forbidden")
            # its settings (data sources, collector, exchange budget): only signed in on this engine's own page (a
            # token the cloud bound to this engine); the app has no settings of the engine
            if not user.engine or user.engine != lic.get("engine_id"):
                raise HttpError(403, "Sign in on this engine's page (its address) to change its settings")
            return self._admin(method, parts[1:], q, uid)

        # ---- market data
        if route == "symbols":
            return self._json({"symbols": market.symbols(),
                               "sources": [{"prefix": x.prefix, "name": x.cfg["name"], "live": x.live,
                                            "timeframes": list(x.plan.keys()),
                                            "flow": sorted(flow.available(x) - {"taker"})} for x in datasources.sources()]})
        if route == "timeframes":
            return self._json({"timeframes": [{"tf": k, "seconds": v} for k, v in market.TIMEFRAMES.items()]})
        if route == "bars":
            sym = _symbol(q.get("symbol"))
            tf = q.get("tf", "1h")
            if tf not in market.TIMEFRAMES:
                raise HttpError(400, "Invalid timeframe")
            to = int(q["to"]) if q.get("to") else None
            limit = int(q.get("limit", 1500))
            return self._json({"symbol": sym, "tf": tf, **market.chart_bars(sym, tf, to, limit)})
        if route == "flow":
            sym = _symbol(q.get("symbol"))
            tf = q.get("tf", "1h")
            if tf not in market.TIMEFRAMES:
                raise HttpError(400, "Invalid timeframe")
            try:
                if q.get("kind") == "seconds":   # seconds charts' history (the collector's 1-second bars)
                    return self._json(flow.seconds(sym, int(q.get("n") or 1), int(q.get("to") or 0) or None, int(q.get("limit") or 1500)))
                if q.get("kind") == "footprint":   # footprint on history (the collector's trades)
                    return self._json(flow.footprint(sym, tf, int(q.get("from") or 0), int(q.get("to") or 0), q.get("step") or 0))
                return self._json(flow.series(sym, tf, q.get("kind", ""), int(q.get("from") or 0), int(q.get("to") or 0)))
            except ValueError as e:
                raise HttpError(400, str(e))
        if route == "quotes":
            syms = [s.strip() for s in q.get("symbols", "").split(",") if s.strip()][:500]
            return self._json({"quotes": market.quotes(syms)})
        if route == "symbol":
            return self._json(market.symbol_info(_symbol(q.get("symbol"))))
        if route == "listing":
            name = str(q.get("symbol", "")).split(":")[-1].upper()
            if not re.fullmatch(r"[A-Z0-9_]{2,40}", name):
                raise HttpError(400, "Invalid symbol")
            return self._json(live.listing(name))

        # ---- the paper accounts' manual orders: at this engine's last price, written by the cloud
        if route == "trading":
            b = self._body()
            sym = str(b.get("symbol") or "")
            try:
                last = trading.last_price(sym)
                if parts[1] == "orders":
                    return self._json({"order": trading.place_order(uid, b, last)})
                if parts[1] == "close":
                    trading.close_position(uid, b.get("account_id"), sym, b.get("qty"), last)
                else:
                    trading.set_tpsl(uid, b.get("account_id"), sym, b.get("tp"), b.get("sl"), last)
                return self._json({"ok": True})
            except trading.TradeError as e:
                raise HttpError(400, str(e))
            except cloudrpc.RPCError as e:
                raise HttpError(502, str(e))

        # ---- screener and strategy tester (backtester service)
        try:
            if route == "screener" and method == "GET" and parts[1:2] == ["meta"]:
                return self._json(screener.meta())
            if route == "screener" and method == "POST" and parts[1:2] == ["run"]:
                return self._json(screener.run(uid, self._body().get("spec") or {}))
            if route == "optimize" and method == "POST":
                return self._json(screener.optimize(user, self._body()))
            if route == "backtest" and method == "POST":
                return self._json(screener.backtest(user, self._body()))
            # machine learning models (the ML service)
            if route == "ml":
                sub = parts[1:]
                if method == "GET" and sub == ["catalog"]:
                    return self._json(ml.catalog())
                if method == "POST" and sub == ["train"]:
                    return self._json(ml.train(user, self._body()))
                if method == "GET" and len(sub) == 2 and sub[0] == "jobs":
                    return self._json(ml.job(user, sub[1], int(q.get("since") or 0)))
                if method == "POST" and len(sub) == 3 and sub[0] == "jobs" and sub[2] == "stop":
                    return self._json(ml.stop(user, sub[1]))
                if method == "GET" and sub == ["models"]:
                    return self._json(ml.models(user))
                if method == "GET" and len(sub) == 2 and sub[0] == "models":
                    return self._json(ml.model(user, sub[1]))
                if method == "DELETE" and len(sub) == 2 and sub[0] == "models":
                    return self._json(ml.delete(user, sub[1]))
        except ValueError as e:
            raise HttpError(400, str(e))
        raise HttpError(404, "Not found")

    def _setup(self, method: str, sub: list[str]):
        """The setup page: the engine's checks, and pairing with a one-time code made in the app."""
        if sub == ["status"] and method == "GET":
            return self._json(setup_status())
        if sub == ["health"] and method == "GET":
            return self._json(health.health())
        if sub == ["pair"] and method == "POST":
            _auth_rate(self._ip(), "setup")
            b = self._body()
            if not hmac.compare_digest(str(b.get("token") or ""), config.ensure_setup_token()):
                raise HttpError(403, "Open the setup link the installer printed (it carries the setup token)")
            try:
                cloudrpc.pair_code(str(b.get("code") or ""), str(b.get("name") or "").strip()[:60])
            except PermissionError as e:
                raise HttpError(403, str(e))
            except ValueError as e:
                raise HttpError(400, str(e))
            except cloudrpc.RPCError as e:
                raise HttpError(502, str(e))
            return self._json(setup_status())
        raise HttpError(404, "Not found")

    def _engine(self, method: str, sub: list[str], uid: str, owned: bool = True):
        """The engine's link to the cloud, for the app's User Engine dialog."""
        if sub == ["status"] and method == "GET":
            st = cloudrpc.status()
            mine = uid in st["users"]
            lic = licence.status()
            return self._json({**st, "users": st["users"] if mine else [], "mine": mine,
                               "licence": lic if mine else {"ok": lic["ok"]}})
        if sub == ["pair"] and method == "POST":
            b = self._body()
            if not owned:   # an unpaired engine: only with its setup token (the installer printed it), as /setup
                _auth_rate(self._ip(), "setup")
                if not hmac.compare_digest(str(b.get("setup_token") or ""), config.ensure_setup_token()):
                    raise HttpError(403, "Pairing this engine needs its setup token (in the setup link the installer "
                                         "printed, or ENGINE_DATA_DIR/setup-token)")
            try:
                users = cloudrpc.pair(uid, str(b.get("key") or "").strip())
            except PermissionError as e:
                raise HttpError(403, str(e))
            except cloudrpc.RPCError as e:
                raise HttpError(400, f"The cloud did not accept the key: {e}")
            except ValueError as e:
                raise HttpError(400, str(e))
            return self._json({"paired": True, "users": users, "mine": True})
        raise HttpError(404, "Not found")

    def _admin(self, method: str, sub: list[str], q: dict, uid: str):
        what = sub[0] if sub else ""
        if what == "collector":
            return self._collector(method, sub[1:], q, uid)
        if what == "access":   # access from other devices (roadmap 25.13): Tailscale Funnel, Cloudflare Tunnel, own URL
            try:
                if method == "GET":
                    return self._json(access.status())
                if method == "PUT":
                    access.save(self._body())
                    return self._json(access.status())
            except ValueError as e:
                return self._json({"error": str(e)}, 400)
        if what == "activity" and method == "GET":   # the engine's page: its events, newest first (engine/events.py)
            return self._json({"events": events.recent(int(q.get("limit") or 300), str(q.get("level") or ""),
                                                        float(q.get("before") or 0)),
                               "retention_days": events.RETENTION_DAYS})
        if what == "diagnostics" and method == "GET":   # one file to send with a support request: no secrets
            return self._json(diagnostics(), extra_headers={
                "Content-Disposition": f'attachment; filename="kairocraft-engine-diagnostics-{time.strftime("%Y%m%d-%H%M")}.json"'})
        if what == "ratelimit" and method == "GET":
            return self._json({"usage": live.usage(), "budget": live.WEIGHT_BUDGET})
        if what == "datasources":
            act = sub[1] if len(sub) > 1 else ""
            try:
                if method == "GET" and not act:
                    return self._json({"datasources": [x.public() for x in datasources.sources(enabled_only=False)],
                                       "timeframes": list(datasources.APP_TFS)})
                if method == "POST" and act == "test":
                    return self._json(datasources.test_connection(self._body()))
                if method == "POST" and act == "discover":
                    return self._json(datasources.discover(self._body()))
                if method == "POST" and not act:
                    ds = datasources.save(self._body())
                    market.invalidate_symbols()
                    return self._json({"datasource": ds})
                if method == "DELETE" and act:
                    datasources.delete(act)
                    market.invalidate_symbols()
                    return self._json({"ok": True})
            except ValueError as e:
                raise HttpError(400, str(e))
            except ch.CHError as e:
                raise HttpError(400, f"ClickHouse: {str(e)[:300]}")
        raise HttpError(404, "Not found")

    def _collector(self, method: str, sub: list[str], q: dict, uid: str):
        """The market data collector: its dashboard and settings."""
        what = sub[0] if sub else ""
        try:
            if method == "GET" and not what:
                return self._json(collector.status())
            if method == "PUT" and not what:
                return self._json({"settings": collector._masked(collector.save_settings(self._body()))})
            if method == "POST" and what == "terms":
                b = self._body()
                if not b.get("accept"):
                    raise HttpError(400, "Read and accept the terms first")
                rec = collector_terms.accept(uid, collector.TERMS_VERSION, collector_terms.SOURCES)
                collector.terms_accepted(fresh=True)
                return self._json({"terms": rec})
            if method == "POST" and what == "start":
                events.log("collector.started", "The collector was started")
                collector.save_settings({"enabled": True})
                collector.start_loop()
                return self._json(collector.status())
            if method == "POST" and what == "pause":
                events.log("collector.paused", "The collector was paused")
                collector.save_settings({"enabled": False})
                collector.stop()
                collector.start_loop()   # the loop stays, idle ("off") until started again
                return self._json(collector.status())
            if method == "GET" and what == "coverage":
                return self._json(collector.coverage(_symbol(q.get("symbol")).split(":")[-1], int(q.get("days") or 90),
                                                     str(q.get("source") or "")))
            if method == "POST" and what == "repair":   # the gap repair, now (whole history): a symbol or all
                b = self._body()
                return self._json(collector.repair_now(str(b.get("source") or ""), str(b.get("symbol") or "").strip()))
            if method == "POST" and what == "refetch":
                b = self._body()
                return self._json({"files": collector.refetch(str(b.get("symbol") or "").upper(), str(b.get("from") or "")[:10],
                                                              str(b.get("to") or "")[:10])})
            if what == "range":   # a time range of chosen tables: deleted (left empty or filled again) or filled
                from engine.collector import ranges
                b = self._body() if method == "POST" else {}
                act = sub[1] if len(sub) > 1 else ""
                args = (str(b.get("market") or "um"), list(b.get("tables") or []), list(b.get("symbols") or []),
                        str(b.get("from") or ""), str(b.get("to") or ""))
                if method == "POST" and act == "delete":
                    return self._json({"job": ranges.delete(*args, refill=bool(b.get("refill")))})
                if method == "POST" and act == "fill":
                    return self._json({"job": ranges.fill(*args)})
                if method == "POST" and act == "cancel":
                    ranges.cancel()
                    return self._json({"job": ranges.status()})
            if method == "DELETE" and what == "data":
                if collector.settings()["enabled"]:
                    raise HttpError(400, "Pause the collector first")
                return self._json({"dropped": collector.drop_data()})
        except ValueError as e:
            raise HttpError(400, str(e))
        raise HttpError(404, "Not found")


def version_info() -> dict:
    try:
        build = json.loads((config.ROOT / "package.json").read_text()).get("version", "")
    except (OSError, ValueError):
        build = ""
    return {"api": config.API_VERSION, "build": build, "role": "engine", "features": {"market": True, "content": False}}


def diagnostics() -> dict:
    """The engine's state for a support request (Download diagnostics on its page): the version, the health, the
    settings without passwords and keys, the data sources without their passwords, the environment's names (never
    its values) and the kept events. Every string goes through events.redact again."""
    from engine.collector.plugins import runner
    src = [x.public() for x in datasources.sources(enabled_only=False)]
    col = collector.status()
    for k in ("terms_text", "overview", "range_tables"):
        col.pop(k, None)
    env = sorted(k for k in os.environ if k.isupper() and not k.startswith(("PATH", "HOME", "HOSTNAME", "LANG", "PYTHON", "GPG")))
    out = {"generated_at": time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime()), **version_info(),
           "health": health.health(), "setup": setup_status(), "collector": col, "plugins": runner.status(),
           "datasources": src, "environment_set": env, "log_retention_days": events.RETENTION_DAYS,
           "events": events.recent(2000)}
    return events.scrub(out)


def setup_status() -> dict:
    """The setup page: what the engine needs to serve — the cloud, the pairing, the licence and ClickHouse (market
    data). No account names: the page answers anyone who reaches the engine."""
    st = cloudrpc.status(fresh=True)
    lic = licence.status()
    out = {**version_info(), "cloud_url": config.CLOUD_URL, "cloud_public_url": config.CLOUD_PUBLIC_URL,
           "engine_id": lic.get("engine_id") or "", "paired": bool(st["paired"] and st["users"]),
           "setup_token": True,   # always needed to pair (config.ensure_setup_token)
           "env_key": bool(st.get("env")), "cloud_error": st.get("error") or "",
           "licence": {k: lic.get(k) for k in ("ok", "plan", "exp", "error")},
           "update": licence.update()}   # a newer release and how to update (from the cloud's renewal answer)
    try:
        n = ch.app.query("SELECT count() AS n FROM system.tables WHERE database = {d:String}", {"d": config.CH_MARKET_DB})
        out["clickhouse"] = {"ok": True, "tables": int(n[0]["n"]) if n else 0}
    except Exception as e:   # noqa: BLE001
        out["clickhouse"] = {"ok": False, "error": str(e)[:200]}
    out["sources"] = len(datasources.sources())   # enabled data sources (their details: signed in, below)
    out["secrets"] = secretbox.status()           # where the key of the stored passwords is (not the key)
    return out


def main():
    try:   # stored passwords / keys of an older engine: Fernet with SECRET_KEY, the old key out of the volume
        secretbox.migrate()
    except Exception as e:   # noqa: BLE001
        events.log("secrets.error", f"The stored passwords and keys could not be re-encrypted: {e}", level="error")
    try:   # the engine's key out of plain text (an older engine)
        cloudrpc.seal_key()
    except Exception as e:   # noqa: BLE001
        events.log("secrets.error", f"The engine key could not be encrypted: {e}", level="error")
    datasources.bootstrap_default()   # the data sources, the screener's caches
    screener.warm_up()
    token = config.ensure_setup_token()
    if not cloudrpc.engine_key():   # no key at all (ready() also needs the licence, which loads below)
        events.log("engine.unpaired", "Not paired yet: the engine serves nothing until then. Open the setup link the installer "
                   "printed (this engine's address + /setup with its setup token: SETUP_TOKEN in .env, or the file "
                   "setup-token in the engine's data) and enter a pairing code from the app.", level="warn")
    del token
    # the loops read the users' definitions from the cloud and write their results back (engine/cloudrpc.py)
    alerts.start_engine()
    paper.start_engine()
    trading.start_engine()
    licence.start_loop()     # the licence: from the last run, renewed every hour
    collector.start_loop()   # the market data collector (idle until started and its terms accepted)
    access.start()           # access from other devices: the tunnel set on its page, if any
    events.prune()
    events.start_pruner()   # the kept events: LOG_RETENTION_DAYS (default 14)
    srv = ThreadingHTTPServer((config.HOST, config.PORT), Handler)
    srv.daemon_threads = True
    events.log("engine.started", f"User Engine {version_info()['build']} started", build=version_info()["build"],
               port=config.PORT, log_retention_days=events.RETENTION_DAYS)
    try:
        srv.serve_forever()
    except KeyboardInterrupt:
        pass


if __name__ == "__main__":
    main()
