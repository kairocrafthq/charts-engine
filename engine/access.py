"""Access from other devices (roadmap 25.13, docs/USER_ENGINE_PLAN.md "Phone access"): the engine's address beyond
this computer, set on its own page. Modes:

  local        this computer only (http://localhost:<port>): nothing runs
  tailscale    Tailscale (your devices only): tailscaled (userspace networking) logs in with an auth key and Serve
               offers the engine at https://<hostname>.<tailnet>.ts.net to the devices of your tailnet only (the
               certificate is Tailscale's). Never Funnel: the engine is not published on the internet.
  cloudflare   Cloudflare Tunnel: cloudflared runs the tunnel of a token; its public hostname (set in Cloudflare,
               service http://localhost:8080) is entered here
  url          the engine's own address (a VPS with Caddy, a reverse proxy): only reported

The engine runs and watches tailscaled / cloudflared itself (the binaries are in its image), keeps their state in
ENGINE_DATA_DIR, and reports its address to the cloud with every call (X-Engine-Url), so the app can offer it on the
account's other devices (a QR code). The keys are stored encrypted and never shown again."""
import collections
import json
import os
import shutil
import subprocess
import threading
import time
import urllib.parse

from . import config, localstore

MODES = ("local", "tailscale", "cloudflare", "url")
MASK = "••••••"
PORT = int(os.environ.get("PORT", "8080"))
DEFAULTS = {"mode": "local", "url": "", "ts_hostname": "", "ts_authkey": "", "cf_token": "", "cf_hostname": ""}

_lock = threading.Lock()
_st = {"state": "off", "error": "", "url": "", "since": 0}
_log: collections.deque = collections.deque(maxlen=40)
_procs: dict = {}            # name -> Popen
_thread = None
_wake = threading.Event()


def _bin(name: str) -> str | None:
    return os.environ.get(f"{name.upper()}_BIN") or shutil.which(name)


def available() -> dict:
    return {"tailscale": bool(_bin("tailscaled") and _bin("tailscale")), "cloudflared": bool(_bin("cloudflared"))}


def _ts_dir():
    d = config.ENGINE_DATA_DIR / "tailscale"
    d.mkdir(parents=True, exist_ok=True)
    return d


# ------------------------------------------------------------------ settings
def settings() -> dict:
    row = next((r for r in localstore.rows("access") if r.get("id") == "settings"), {})
    return {**DEFAULTS, **{k: v for k, v in row.items() if k in DEFAULTS}}


def masked(s: dict | None = None) -> dict:
    s = dict(s or settings())
    for k in ("ts_authkey", "cf_token"):
        s[k] = MASK if s[k] else ""
    return s


def _https_url(u: str, what: str) -> str:
    u = u.strip().rstrip("/")
    if not u:
        return ""
    if "://" not in u:
        u = "https://" + u
    p = urllib.parse.urlsplit(u)
    if p.scheme not in ("http", "https") or not p.hostname or p.username or p.query or p.fragment or len(u) > 200:
        raise ValueError(f"{what}: an http(s) address like https://engine.example.com")
    return f"{p.scheme}://{p.netloc}{p.path}".rstrip("/")


def save(patch: dict) -> dict:
    from . import datasources
    s = settings()
    for k, v in (patch or {}).items():
        if k not in DEFAULTS:
            continue
        v = str(v or "").strip()
        if k == "mode" and v not in MODES:
            raise ValueError(f"mode: one of {', '.join(MODES)}")
        if k in ("ts_authkey", "cf_token"):
            if v == MASK:
                continue
            v = datasources.encrypt(v) if v else ""
        if k == "url":
            v = _https_url(v, "address")
        if k == "cf_hostname":
            v = urllib.parse.urlsplit(_https_url(v, "hostname")).netloc if v else ""
        if k == "ts_hostname" and v and not all(c.isalnum() or c == "-" for c in v):
            raise ValueError("Tailscale machine name: letters, digits and -")
        s[k] = v[:2000]
    if s["mode"] == "url" and not s["url"]:
        raise ValueError("enter the engine's address")
    if s["mode"] == "cloudflare" and not (s["cf_token"] and s["cf_hostname"]):
        raise ValueError("Cloudflare Tunnel: paste the tunnel token and its public hostname")
    if s["mode"] == "tailscale" and not s["ts_authkey"] and not (_ts_dir() / "tailscaled.state").exists():
        raise ValueError("Tailscale: enter an auth key (tskey-auth-…)")
    localstore.upsert("access", [{"id": "settings", **s}])
    with _lock:
        _st.update(state="starting" if s["mode"] in ("tailscale", "cloudflare") else "off", error="", url="", since=time.time())
        _log.clear()
    start()
    _wake.set()
    return s


def _secret(s: dict, k: str) -> str:
    from . import datasources
    try:
        return datasources.decrypt(s[k]) if s[k] else ""
    except ValueError:
        return ""


# ------------------------------------------------------------------ the address
def public_url() -> str:
    """The address other devices reach the engine at ("": this computer only, or the tunnel is not up yet)."""
    s = settings()
    if s["mode"] == "url":
        return s["url"]
    with _lock:
        if s["mode"] == "cloudflare":   # once the tunnel is connected (its hostname is entered, not detected)
            return f"https://{s['cf_hostname']}" if s["cf_hostname"] and _st["state"] == "on" else ""
        if s["mode"] == "tailscale":
            return _st["url"] if _st["state"] == "on" else ""
    return ""


def status() -> dict:
    s = settings()
    with _lock:
        st = dict(_st)
        log = list(_log)[-12:]
    url = public_url()
    if s["mode"] in ("url", "local"):   # nothing runs
        st.update(state="on" if s["mode"] == "url" else "off", error="")
    app = config.CLOUD_PUBLIC_URL
    return {**st, "url": url, "settings": masked(s), "available": available(), "log": log, "port": PORT,
            # the app link for the QR code: the app takes ?engine= only for an address one of the account's engines reported
            "app_link": f"{app}/app?engine={urllib.parse.quote(url, safe='')}" if url and app else ""}


# ------------------------------------------------------------------ the processes
def _note(line: str) -> None:
    line = line.strip()
    if line:
        with _lock:
            _log.append(f"{time.strftime('%H:%M:%S')} {line[:300]}")


def _reader(name: str, p: subprocess.Popen) -> None:
    for raw in iter(p.stdout.readline, b""):
        line = raw.decode(errors="replace")
        _note(f"{name}: {line}")
        if name == "cloudflared":
            low = line.lower()
            if "registered tunnel connection" in low:
                with _lock:
                    _st.update(state="on", error="")
            elif "not valid" in low or ("err" in low and "token" in low):
                with _lock:
                    _st.update(state="error", error=line.strip()[:300])


def _spawn(name: str, args: list[str], env: dict | None = None) -> subprocess.Popen:
    p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                         env={**os.environ, **(env or {})})
    threading.Thread(target=_reader, args=(name, p), daemon=True).start()
    _procs[name] = p
    return p


def _stop_procs() -> None:
    for name, p in list(_procs.items()):
        if p.poll() is None:
            p.terminate()
            try:
                p.wait(timeout=10)
            except subprocess.TimeoutExpired:
                p.kill()
        _procs.pop(name, None)


def _ts(args: list[str], timeout: float = 60) -> tuple[int, str]:
    sock = str(_ts_dir() / "tailscaled.sock")
    try:
        r = subprocess.run([_bin("tailscale"), f"--socket={sock}", *args], capture_output=True, timeout=timeout)
    except subprocess.TimeoutExpired:
        return 1, "timed out"
    out = (r.stdout + r.stderr).decode(errors="replace").strip()
    return r.returncode, out


def _tailscale(s: dict) -> None:
    """tailscaled running, logged in, Serve (tailnet only) on the engine's port; the ts.net address read back."""
    d = _ts_dir()
    if "tailscaled" not in _procs or _procs["tailscaled"].poll() is not None:
        # --no-logs-no-support: no logs to Tailscale (log.tailscale.io); the engine sends nothing but what README lists
        _spawn("tailscaled", [_bin("tailscaled"), "--tun=userspace-networking", "--no-logs-no-support",
                              f"--statedir={d}", f"--socket={d / 'tailscaled.sock'}"])
        for _ in range(30):
            if (d / "tailscaled.sock").exists():
                break
            time.sleep(0.5)
    code, out = _ts(["status", "--json"], 15)
    try:
        js = json.loads(out) if code == 0 or out.startswith("{") else {}
    except ValueError:
        js = {}
    if js.get("BackendState") != "Running":
        key = _secret(s, "ts_authkey")
        args = ["up", f"--hostname={s['ts_hostname'] or 'kairocraft-engine'}", "--timeout=45s"]
        if key:
            args.append(f"--auth-key={key}")
        code, out = _ts(args, 60)
        _note(f"tailscale up: {out or code}")
        if code != 0:
            raise RuntimeError(out.splitlines()[-1] if out else "tailscale up failed")
        code, out = _ts(["status", "--json"], 15)
        js = json.loads(out) if code == 0 else {}
    name = ((js.get("Self") or {}).get("DNSName") or "").rstrip(".")
    if not name:
        raise RuntimeError("Tailscale has no machine name yet")
    code, out = _ts(["serve", "status", "--json"], 15)
    if "AllowFunnel" in out:   # an engine before 2026-12-09 published itself with Funnel: off, only the tailnet now
        code, msg = _ts(["serve", "reset"], 15)
        _note(f"tailscale serve reset (Funnel off): {msg or code}")
        out = ""
    if f"{name}:443" not in out:
        code, out = _ts(["serve", "--bg", "--yes", "--https=443", f"http://127.0.0.1:{PORT}"], 30)
        _note(f"tailscale serve: {out}")
        if code != 0:
            raise RuntimeError(out.splitlines()[-1] if out else "tailscale serve failed (is HTTPS on in the tailnet's DNS settings?)")
    with _lock:
        _st.update(state="on", error="", url=f"https://{name}")


def _cloudflare(s: dict) -> None:
    p = _procs.get("cloudflared")
    if p is None or p.poll() is not None:
        if p is not None:
            _note(f"cloudflared exited ({p.returncode})")
            with _lock:
                if _st["state"] != "error":
                    _st.update(state="error", error=f"cloudflared exited ({p.returncode})")
            _procs.pop("cloudflared", None)
            raise RuntimeError(_st["error"])
        # the token in the environment (not in the process list)
        _spawn("cloudflared", [_bin("cloudflared"), "tunnel", "--no-autoupdate", "run"], {"TUNNEL_TOKEN": _secret(s, "cf_token")})


def _loop() -> None:
    mode_now, backoff, last_url = None, 5, None
    while True:
        s = settings()
        try:
            if s["mode"] != mode_now:
                _stop_procs()
                mode_now, backoff = s["mode"], 5
            if s["mode"] == "tailscale":
                if not available()["tailscale"]:
                    raise RuntimeError("Tailscale is not in this engine's image")
                _tailscale(s)
            elif s["mode"] == "cloudflare":
                if not available()["cloudflared"]:
                    raise RuntimeError("cloudflared is not in this engine's image")
                _cloudflare(s)
            backoff = 5
        except Exception as e:   # noqa: BLE001 (shown on the page, retried)
            with _lock:
                if settings()["mode"] == s["mode"]:   # not a late error of a mode left meanwhile
                    _st.update(state="error", error=str(e)[:300])
            backoff = min(backoff * 2, 300)
        url = public_url()
        if url != last_url:   # tell the cloud now (the other devices' QR / link), not at the hourly renewal
            last_url = url
            threading.Thread(target=_report, daemon=True).start()
        _wake.wait(backoff if _st["state"] == "error" else 5 if _st["state"] == "starting" else 30)
        _wake.clear()


def _report() -> None:
    from . import cloudrpc, licence
    if cloudrpc.engine_key():
        licence.renew_now()


def start() -> None:
    global _thread
    with _lock:
        if _thread and _thread.is_alive():
            return
        _thread = threading.Thread(target=_loop, daemon=True, name="access")
        _thread.start()
