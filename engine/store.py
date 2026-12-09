"""The users' content the loops read: watchlists, drawings, the active layout, custom indicator scripts. It lives in
the cloud; these functions call it by name (cloudrpc)."""
from .cloudrpc import user_fn


@user_fn
def list_watchlists(uid: str) -> list[dict]:
    """The user's watchlists: [{id, name, symbols}]."""


@user_fn
def list_drawings(uid: str, symbol: str) -> list[dict]:
    """The user's drawings on one symbol."""


@user_fn
def active_layout(uid: str) -> dict:
    """The layout of the user's active workspace (the chart server-side features follow)."""


@user_fn
def get_script(uid: str, sid: str) -> dict | None:
    """One of the user's custom indicator scripts."""
