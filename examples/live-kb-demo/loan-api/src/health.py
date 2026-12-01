"""Health endpoint (unrelated to subsidy sync)."""


def healthz() -> dict:
    return {"ok": True}
