"""The user's plan and limits: they come with the user's access token from the cloud (tokens.py)."""


class PlanLimit(Exception):
    pass


def plan_of(user) -> dict:
    return {"id": user.plan, "name": user.plan_name or user.plan, "limits": user.limits or {}}


def limits_of(user) -> dict:
    return user.limits or {}
