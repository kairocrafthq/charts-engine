"""A user of the engine, built from the claims of the access token the cloud signed (tokens.py)."""
from dataclasses import dataclass


@dataclass
class User:
    id: str
    username: str
    display_name: str
    email: str
    is_admin: bool
    auth_provider: str
    plan: str = ''
    plan_name: str = ''
    limits: dict | None = None
    engine: str = ''   # set when signed in on this engine's own page (its settings): the engine id the token is for
