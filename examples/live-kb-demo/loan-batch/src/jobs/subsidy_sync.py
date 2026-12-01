"""End-of-day batch job syncing subsidy codes to core-banking."""
from client.core_client import push_subsidy_bind

MAX_RETRY = 3


def sync_subsidy_code(drawdown_repo, retry_repo, core_client) -> list[dict]:
    """Scan succeeded drawdowns with pending subsidy and push to core-banking."""
    results = []
    for item in drawdown_repo.find_by_status("DRAWDOWN_SUCCEEDED", subsidy_sync_status="PENDING"):
        resp = push_subsidy_bind(core_client, item["loan_id"], item["subsidy_code"])
        if resp.get("code") == "OK":
            drawdown_repo.mark_subsidy_synced(item["loan_id"])
            results.append({"loan_id": item["loan_id"], "result": "SYNCED"})
        else:
            attempts = retry_repo.increment_attempt(item["loan_id"])
            next_state = "FAILED_FINAL" if attempts >= MAX_RETRY else "RETRY_WAIT"
            drawdown_repo.mark_subsidy_status(item["loan_id"], next_state)
            results.append({"loan_id": item["loan_id"], "result": next_state})
    return results
