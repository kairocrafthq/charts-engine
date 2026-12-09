"""Source plugins beyond Binance (phase 5): base.py has the interface, runner.py runs them."""
from .bybit import Bybit
from .ccxtsrc import Ccxt
from .hyperliquid import Hyperliquid
from .okx import Okx
from .stocks import Alpaca, Polygon
from .yahoo import Yahoo

# id -> the plugin (one instance: its throttle is shared by its threads)
PLUGINS = {p.id: p for p in (Bybit(), Okx(), Hyperliquid(), Ccxt(), Alpaca(), Polygon(), Yahoo())}
