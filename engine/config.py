"""The User Engine's configuration: environment variables, with an optional .env file in the engine's root."""
import os
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def _load_dotenv() -> None:
    env_file = ROOT / ".env"
    if not env_file.exists():
        return
    for line in env_file.read_text().splitlines():
        line = line.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        k, v = line.split("=", 1)
        os.environ.setdefault(k.strip(), v.strip())


_load_dotenv()

# ClickHouse: the market data (the collector writes it, the data sources read it)
CH_URL = os.environ.get("CH_URL", "http://127.0.0.1:8123").rstrip("/")
CH_USER = os.environ.get("CH_USER", "default")
CH_PASSWORD = os.environ.get("CH_PASSWORD", "")
CH_MARKET_DB = os.environ.get("CH_MARKET_DB", "default")
CH_APP_DB = os.environ.get("CH_APP_DB", "charting")   # the screener's caches

HOST = os.environ.get("HOST", "0.0.0.0")
PORT = int(os.environ.get("PORT", "8080"))

# The cloud: its API (users' definitions, results, the licence), the engine's key and the UI's origin
CLOUD_URL = os.environ.get("CLOUD_URL", "").rstrip("/")
# the cloud's address in the browser (the setup page's "Sign in with your account"); default CLOUD_URL
CLOUD_PUBLIC_URL = (os.environ.get("CLOUD_PUBLIC_URL", "").strip() or CLOUD_URL).rstrip("/")
ENGINE_KEY = os.environ.get("ENGINE_KEY", "").strip()                   # else paired from the setup page
SETUP_TOKEN = os.environ.get("SETUP_TOKEN", "").strip()                 # pairing takes it (else ensure_setup_token())
ALLOWED_ORIGINS = [o.strip().rstrip("/") for o in os.environ.get("ALLOWED_ORIGINS", "").split(",") if o.strip()]
ENGINE_DATA_DIR = Path(os.environ.get("ENGINE_DATA_DIR", str(ROOT / "engine-data")))
TRUST_PROXY = os.environ.get("TRUST_PROXY", "").lower() in ("1", "true", "yes")
AUTH_RATE_LIMIT = int(os.environ.get("AUTH_RATE_LIMIT", "20"))   # setup page pairing tries per address and 5 minutes

# Tokens from the cloud: users (short-lived access JWTs) and this engine's licence
JWT_ISSUER = os.environ.get("JWT_ISSUER", "charting-cloud")
ENGINE_AUDIENCE = "charting-engine"
LICENCE_AUDIENCE = "kairocraft-licence"
REFUSAL_AUDIENCE = "kairocraft-licence-refusal"   # the cloud's signed refusal (engine/licence.py)
# the collector keeps collecting while the cloud is unreachable, up to this many days after the last licence expired
# (decided 2026-12-09). A constant, not a setting: it is part of the licence check (LICENSE: the licence key
# functionality is not to be circumvented)
COLLECT_OFFLINE_DAYS = 7
LICENCE_RENEW_MIN = float(os.environ.get("LICENCE_RENEW_MIN", "60"))
API_VERSION = 1   # bumped on a breaking change between the UI and the User Engine

STATIC_DIR = ROOT / "static"


def ensure_setup_token() -> str:
    """Pairing an unpaired engine always needs the setup token: SETUP_TOKEN, else one made at the first start and kept
    in ENGINE_DATA_DIR/setup-token (0600). Without it, anyone who reaches a fresh engine could pair it to their account."""
    global SETUP_TOKEN
    if SETUP_TOKEN:
        return SETUP_TOKEN
    import secrets
    p = ENGINE_DATA_DIR / "setup-token"
    try:
        SETUP_TOKEN = p.read_text().strip()
    except FileNotFoundError:
        pass
    if not SETUP_TOKEN:
        tok = secrets.token_urlsafe(24)
        p.parent.mkdir(parents=True, exist_ok=True)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
        try:
            os.write(fd, tok.encode())
        finally:
            os.close(fd)
        SETUP_TOKEN = tok
    return SETUP_TOKEN
