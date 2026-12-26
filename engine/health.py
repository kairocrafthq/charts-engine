"""The engine's health at a glance (GET /api/setup/health, the setup page's Status, refreshed every few seconds): each
part that serves the app, with a state (ok / warn / bad / off) and a line saying what it does now. Public like the
setup page (anyone who reaches the engine): no account names, no passwords, no addresses of the user's own servers.
Cheap: cached answers only (the cloud link's minute cache), short timeouts for the local services."""
import os
import socket
import time
import urllib.request

from . import ch, cloudrpc, config, licence, live

STALE_WS = 180   # a websocket with no message this long is reported as silent


def _ago(t: float) -> str:
    s = max(0, int(time.time() - t))
    if s < 90:
        return f"{s} s ago"
    if s < 5400:
        return f"{s // 60} min ago"
    if s < 172800:
        return f"{s // 3600} h ago"
    return f"{s // 86400} days ago"


def _span(sec: float) -> str:
    m = max(0, int(sec // 60))
    return f"{m} min" if m < 120 else f"{m // 60} h"


HELP = {"cloud": "fix-cloud", "licence": "fix-licence", "version": "fix-version", "clickhouse": "fix-clickhouse",
        "backtester": "fix-backtester", "jsworker": "fix-backtester", "alerts": "fix-alerts"}


def _item(id_, name, state, text, group="engine"):
    """help: the user guide's section for it (guide.html#…), shown when the light is amber or red."""
    help_ = HELP.get(id_) or ("fix-websocket" if "websocket" in text.lower() and state == "warn" else "fix-collector" if group == "data" else "")
    return {"id": id_, "name": name, "state": state, "text": text, "group": group, "help": help_}


def _short(e) -> str:
    return str(e).split("\n")[0][:160]


def cloud() -> list[dict]:
    st = cloudrpc.status()
    lic = licence.status()
    out = []
    if not st.get("paired"):
        out.append(_item("cloud", "Cloud link", "warn", "Not paired yet: pair this engine with your account below"))
    elif st.get("error"):
        out.append(_item("cloud", "Cloud link", "bad", f"The cloud does not answer: {_short(st['error'])}"))
    else:
        out.append(_item("cloud", "Cloud link", "ok", "Paired and connected"))
    if lic.get("ok"):
        left = lic["exp"] - time.time()
        out.append(_item("licence", "Licence", "ok" if left > 1800 else "warn",
                         f"{lic.get('plan', '').capitalize()}, renewed {_ago(lic.get('renewed_at') or 0)} (hourly); valid "
                         f"for {_span(left)} more without the cloud"))
    else:
        out.append(_item("licence", "Licence", "bad", _short(lic.get("error") or "No licence")))
    up = licence.update()
    build = _build()
    if up:
        out.append(_item("version", "Version", "warn", f"{build}: {up.get('latest')} is available (see Update above)"))
    else:
        out.append(_item("version", "Version", "ok" if lic.get("ok") else "off",
                         f"{build}: up to date" if lic.get("ok") else f"{build} (checked with each licence renewal)"))
    return out


def _build() -> str:
    import json
    try:
        return json.loads((config.ROOT / "package.json").read_text()).get("version", "") or "?"
    except (OSError, ValueError):
        return "?"


def services() -> list[dict]:
    out = []
    try:
        t = time.time()
        ch.app.query("SELECT 1")
        out.append(_item("clickhouse", "ClickHouse", "ok", f"Answers ({int((time.time() - t) * 1000)} ms)"))
    except Exception as e:   # noqa: BLE001
        out.append(_item("clickhouse", "ClickHouse", "bad", f"Not reachable: {_short(e)}"))
    from .screener import BT_URL
    try:
        with urllib.request.urlopen(BT_URL + "/health", timeout=3) as r:
            r.read()
        out.append(_item("backtester", "Backtester", "ok", "Answers (screener, backtests, optimizer, paper strategies)"))
    except Exception as e:   # noqa: BLE001
        out.append(_item("backtester", "Backtester", "bad", f"Not reachable: {_short(getattr(e, 'reason', e))}"))
    from .screener import ML_URL
    try:   # optional (profile ml): off is not a fault
        with urllib.request.urlopen(ML_URL + "/health", timeout=3) as r:
            r.read()
        out.append(_item("ml", "Machine learning", "ok", "Answers (training, models in strategies and screens)"))
    except Exception:   # noqa: BLE001
        out.append(_item("ml", "Machine learning", "off", "Not installed (optional): see Machine Learning below"))
    from . import jsrunner
    if jsrunner.SOCKET:
        try:
            s = socket.socket(socket.AF_UNIX, socket.SOCK_STREAM)
            s.settimeout(2)
            s.connect(jsrunner.SOCKET)
            s.close()
            out.append(_item("jsworker", "Custom indicator sandbox", "ok", "Running (no network)"))
        except OSError as e:
            out.append(_item("jsworker", "Custom indicator sandbox", "bad", f"Not running: {_short(e)}"))
    from . import alerts
    last = alerts.LAST
    if not last["at"]:
        out.append(_item("alerts", "Alerts", "off" if not last["started"] else "warn", "Starting" if last["started"] else "Not started"))
    elif time.time() - last["at"] > alerts.POLL_SECONDS * 6:
        out.append(_item("alerts", "Alerts", "bad", f"The last check was {_ago(last['at'])}"))
    elif last["error"]:
        out.append(_item("alerts", "Alerts", "warn", f"Checked {_ago(last['at'])}, with an error: {_short(last['error'])}"))
    else:
        out.append(_item("alerts", "Alerts", "ok", f"Checked {_ago(last['at'])}; every {alerts.POLL_SECONDS} s"))
    return out


def _when(t: float, date: bool = False) -> str:
    """A time on the health page, in UTC and saying so (the engine's clock zone is the container's, not the user's)."""
    return time.strftime("%Y-%m-%d %H:%M UTC" if date else "%H:%M UTC", time.gmtime(t))


def _ws_text(connected: bool, last: float, reconnects: int) -> tuple[str, str]:
    if not connected:
        return "warn", f"Websocket not connected (reconnecting; {reconnects} reconnects so far)"
    if last and time.time() - last > STALE_WS:
        return "warn", f"Websocket open but silent: the last message {_ago(last)}"
    return "ok", f"Websocket open, the last message {_ago(last)}" if last else "Websocket open, waiting for the first message"


def data() -> list[dict]:
    from .collector import core
    from .collector.plugins import runner
    out = []
    with core._lock:
        st = {k: (dict(v) if isinstance(v, dict) else v) for k, v in core._st.items()}
    s = core.settings()
    state = st["state"]
    name = "Binance (collector)"
    if not s.get("enabled") or state in ("off", "paused"):
        out.append(_item("binance", name, "off", "Paused" if state == "paused" else "Off: start it under Settings", "data"))
    else:
        L = st["live"]
        extra = ""
        if state in ("backfilling", "planning", "starting", "catching up"):
            done, total = st.get("files_done", 0), st.get("files_total", 0)
            extra = f"; {state}" + (f" {done:,} of {total:,} files" if total else "")
        if s.get("live", True) and state not in ("planning", "starting"):
            lvl, txt = _ws_text(L.get("connections", 0) > 0, L.get("last_message", 0), L.get("reconnects", 0))
            if L.get("connections", 0) > 0:
                txt += f" ({L.get('streams', 0)} streams)"
        else:
            lvl, txt = "ok", state.capitalize()
        # the exchange's own back-off (a 429 / 418 to a REST request: history, symbols; the websockets are not weighed)
        backoff = int((live.usage().get(core.PROVIDER) or {}).get("until", 0))
        if backoff > time.time():
            lvl, txt = "warn", f"REST requests paused by the exchange's rate limit until {_when(backoff)}"
        # offline_until: the licence could not be renewed (the cloud not reachable: no internet, a power cut); the
        # collector goes on until then (COLLECT_OFFLINE_DAYS after the licence expired) and resumes it by itself
        if st.get("offline_until", 0) > time.time() and not licence.ok():
            lvl = "warn"
            txt += (f"; the cloud is not reachable (the licence is not renewed): collecting goes on until "
                    f"{_when(st['offline_until'], date=True)}, the engine's API waits for the licence. Signing in on this "
                    "page (or opening the app) renews it at once")
        if st.get("error") and lvl == "ok":
            lvl = "warn"
            extra += f"; last error: {_short(st['error'])}"
        out.append(_item("binance", name, lvl, txt + extra, "data"))
    plug = runner.status()
    for pid, v in plug.items():
        if v.get("state", "off") == "off":
            continue
        nm = f"{v.get('name') or pid} (collector)"
        ws = v.get("ws")
        if v.get("state") == "catching up":
            lvl, txt = "ok", f"Loading history ({v.get('bars', 0):,} bars so far)"
        elif ws:
            lvl, txt = _ws_text(ws.get("state") == "open", ws.get("last") or ws.get("seen") or 0, ws.get("reconnects", 0))
        else:
            lvl, txt = "ok", (v.get("state") or "running").capitalize() + (f", {v.get('live_bars', 0):,} live bars" if v.get("live_bars") else "")
        if v.get("error"):
            lvl = "warn" if lvl == "ok" else lvl
            txt += f"; last error: {_short(v['error'])}"
        out.append(_item(pid, nm, lvl, txt, "data"))
    from . import datasources
    for x in datasources.sources():
        if datasources.is_collector(x.cfg):
            continue
        # a quick check (it also moves to another address when the one in use stopped answering: LAN / VPN)
        adr = datasources.addresses(x.cfg)
        try:
            x.client._request("SELECT 1", timeout=3)
            c = x.client
            via = f" via {datasources._where(c.url, c.labels[c.i])}" if len(adr) > 1 else ""
            lvl, txt = "ok", f"Your ClickHouse{via}, {len(x.cfg.get('tables') or {})} tables" + (f", live prices from {x.cfg['live']}" if x.cfg.get("live") else "")
        except ch.CHError as e:
            lvl = "bad"
            txt = (f"No address answers ({', '.join(datasources._where(a['url'], a.get('label') or '') for a in adr)}): {_short(str(e))}"
                   if len(adr) > 1 else f"ClickHouse does not answer: {_short(str(e))}")
        out.append(_item("ds:" + x.prefix, x.cfg.get("name") or x.prefix, lvl, txt, "data"))
    return out


def health() -> dict:
    items = []
    for part in (cloud, services, data):
        try:
            items += part()
        except Exception as e:   # noqa: BLE001  one part failing never hides the others
            items.append(_item(part.__name__, part.__name__.capitalize(), "bad", f"Could not check: {_short(e)}"))
    # the lan-https profile on (COMPOSE_PROFILES, passed as ENGINE_PROFILES) with its address
    on = "lan-https" in os.environ.get("ENGINE_PROFILES", "").replace(" ", "").split(",")
    lan_ip = os.environ.get("ENGINE_LAN_IP", "").strip() if on else ""
    return {"build": _build(), "api": config.API_VERSION, "at": int(time.time()), "items": items,
            "lan": {"ip": lan_ip, "port": int(os.environ.get("ENGINE_LAN_PORT") or 8443)} if lan_ip else None}
