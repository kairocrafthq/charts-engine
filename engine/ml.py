"""Machine learning models (roadmap 43): the client of the engine's ML service (compose profile "ml").

The app keeps the definitions in the cloud (/api/mlmodels); it sends a definition here to train it. Training runs in
the ML service on this engine's data; the trained model stays in the service's volume and is used by screens,
backtests, paper strategies and alerts whose conditions name it (screener.bt routes those to the service).
"""
from . import plans
from .screener import ML_URL, _source, bt, source_cfg


def _allowed(user, mid: str | None = None) -> None:
    lim = plans.limits_of(user).get("ml_models", 0)
    if lim == 0:
        raise plans.PlanLimit("Machine learning models are part of the Premium plan, on your User Engine.")
    if lim is not None and mid is not None:
        have = [m["id"] for m in models(user)["models"]]
        if mid not in have and len(have) >= lim:
            raise plans.PlanLimit(f"Your plan trains at most {lim} models; delete one first.")


def catalog() -> dict:
    return bt("/ml/catalog", None, timeout=10, base=ML_URL)


def train(user, body: dict) -> dict:
    mid = str(body.get("id") or "")
    _allowed(user, mid)
    src = _source(body.get("source"))
    return bt("/ml/train", {"uid": user.id, "id": mid, "model": body.get("model"), "source": source_cfg(src)},
              timeout=30, base=ML_URL)


def job(user, jid: str, since: int = 0) -> dict:
    return bt("/ml/job", {"uid": user.id, "job": jid, "since": since}, timeout=15, base=ML_URL)


def stop(user, jid: str) -> dict:
    return bt("/ml/stop", {"uid": user.id, "job": jid}, timeout=15, base=ML_URL)


def models(user) -> dict:
    return bt("/ml/models", {"uid": user.id}, timeout=15, base=ML_URL)


def model(user, mid: str) -> dict:
    return bt("/ml/model", {"uid": user.id, "id": mid}, timeout=15, base=ML_URL)


def delete(user, mid: str) -> dict:
    return bt("/ml/delete", {"uid": user.id, "id": mid}, timeout=15, base=ML_URL)
