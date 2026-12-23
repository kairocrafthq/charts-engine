"""Minimal ClickHouse HTTP client (stdlib only). Uses server-side query parameters ({name:Type})
so user input is never interpolated into SQL.

`app` is the connection to the engine's own database (CH_APP_DB: the screener's caches); the users' definitions
come from the cloud (cloudrpc.py).
Market data sources are separate Client instances configured in the UI (see datasources.py)."""
import base64
import json
import threading
import time
import urllib.error
import urllib.parse
import urllib.request

from . import config


class CHError(Exception):
    pass


class _NoRedirect(urllib.request.HTTPRedirectHandler):
    """A ClickHouse server never redirects: a redirect is refused, so the password goes nowhere else."""
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


_opener = urllib.request.build_opener(_NoRedirect)


class Client:
    def __init__(self, url: str, user: str, password: str, timeout: float = 60):
        self.url = url.rstrip("/")
        self.timeout = timeout
        self._auth = "Basic " + base64.b64encode(f"{user}:{password}".encode()).decode()

    def _request(self, sql: str, params: dict | None = None, body: bytes | None = None, timeout: float | None = None) -> bytes:
        qs = {}
        for k, v in (params or {}).items():
            if isinstance(v, (list, tuple)):
                v = "[" + ",".join("'" + str(x).replace("\\", "\\\\").replace("'", "\\'") + "'" for x in v) + "]"
            qs[f"param_{k}"] = str(v)
        if body is None:
            data = sql.encode()
        else:
            qs["query"] = sql
            data = body
        url = self.url + "/?" + urllib.parse.urlencode(qs)
        req = urllib.request.Request(url, data=data, headers={"Authorization": self._auth})
        try:
            with _opener.open(req, timeout=timeout or self.timeout) as r:
                return r.read()
        except urllib.error.HTTPError as e:
            raise CHError(e.read().decode(errors="replace").strip()) from None
        except (urllib.error.URLError, OSError) as e:
            raise CHError(f"Connection error: {getattr(e, 'reason', e)}") from None

    def query(self, sql: str, params: dict | None = None, timeout: float | None = None) -> list[dict]:
        return json.loads(self._request(sql + "\nFORMAT JSON", params, timeout=timeout))["data"]

    def query_compact(self, sql: str, params: dict | None = None) -> list[list]:
        return json.loads(self._request(sql + "\nFORMAT JSONCompact", params))["data"]

    def execute(self, sql: str, params: dict | None = None) -> None:
        self._request(sql, params)

    def insert(self, table: str, rows: list[dict]) -> None:
        if not rows:
            return
        body = "\n".join(json.dumps(r, separators=(",", ":")) for r in rows).encode()
        self._request(f"INSERT INTO {table} FORMAT JSONEachRow", body=body)


def server_id(c: Client, timeout: float | None = None) -> str:
    """The ClickHouse server's identity (serverUUID(), kept in its data folder): the same at every address of one
    server, another for another server (a replica too)."""
    return c._request("SELECT serverUUID()", timeout=timeout).decode().strip()


class Failover(Client):
    """One ClickHouse reached at several addresses (on the local network, over a VPN, ...): the first that answers,
    kept while it answers. When it stops answering the addresses are tried in their order (a short probe each); a
    preferred (earlier) address is tried again every REPREFER seconds, so coming back to the local network moves back
    to it. Same user, password and data on every address."""
    PROBE = 2.5        # s: one address's check
    REPREFER = 300     # s: how often an earlier address is tried again while a later one is used

    def __init__(self, urls: list[str], user: str, password: str, timeout: float = 60, labels: list[str] | None = None,
                 on_switch=None, server: str = ""):
        super().__init__(urls[0], user, password, timeout)
        self.clients = [Client(u, user, password, timeout) for u in urls]
        self.labels = list(labels or [""] * len(urls))
        self.i = 0
        self.on_switch = on_switch
        self.server = server    # the ClickHouse's serverUUID() when saved: another server at an address is not used
        self._checked = 0.0
        self.verified = False   # the address in use answered once (before: tried in order with a short probe each)
        self.ok_at = self.err_at = 0.0
        self.error = ""
        self._lock = threading.Lock()

    @property
    def active(self) -> tuple[str, str]:
        return self.clients[self.i].url, self.labels[self.i] if self.i < len(self.labels) else ""

    def _use(self, j: int, why: str) -> None:
        if j != self.i:
            old = self.i
            self.i = j
            self.url = self.clients[j].url
            if self.on_switch:
                self.on_switch(old, j, why)

    def _probe(self, j: int) -> bool:
        try:
            if not self.server:
                self.clients[j]._request("SELECT 1", timeout=self.PROBE)
                return True
            return server_id(self.clients[j], self.PROBE) == self.server
        except CHError:
            return False

    def _reprefer(self) -> None:
        if self.i == 0 or time.time() - self._checked < self.REPREFER or not self._lock.acquire(blocking=False):
            return
        try:
            self._checked = time.time()
            for j in range(self.i):
                if self._probe(j):
                    self._use(j, "preferred")
                    return
        finally:
            self._lock.release()

    def _request(self, sql: str, params: dict | None = None, body: bytes | None = None, timeout: float | None = None) -> bytes:
        if len(self.clients) == 1:
            return self._track(self.clients[0], sql, params, body, timeout)
        if not self.verified:   # a fresh start: an address that does not answer costs a short probe, not a query's timeout
            with self._lock:
                if not self.verified:
                    j = next((k for k in [self.i] + [k for k in range(len(self.clients)) if k != self.i] if self._probe(k)), None)
                    if j is not None:
                        self._use(j, "the first that answers")
                        self.verified = True
                        self._checked = time.time()
        self._reprefer()
        cur = self.i
        try:
            return self._track(self.clients[cur], sql, params, body, timeout)
        except CHError as e:
            if not str(e).startswith("Connection error"):
                raise
            with self._lock:
                if self.i == cur:   # another thread may have moved already
                    nxt = next((j for j in range(len(self.clients)) if j != cur and self._probe(j)), None)
                    if nxt is None:
                        raise CHError(f"Connection error: no address answers ({e})") from None
                    self._use(nxt, str(e).removeprefix("Connection error: "))
                    self.verified = True
                    self._checked = time.time()
            return self._track(self.clients[self.i], sql, params, body, timeout)

    def _track(self, c: Client, sql, params, body, timeout) -> bytes:
        try:
            out = c._request(sql, params, body, timeout)
        except CHError as e:
            if str(e).startswith("Connection error"):
                self.err_at, self.error = time.time(), str(e)
            raise
        self.ok_at = time.time()
        return out


app = Client(config.CH_URL, config.CH_USER, config.CH_PASSWORD)   # the engine's ClickHouse: its market data

def quote_ident(name: str) -> str:
    """Quote a ClickHouse identifier (database/table/column) chosen in the UI."""
    return "`" + str(name).replace("\\", "\\\\").replace("`", "\\`") + "`"
