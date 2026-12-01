"""HTTP client from loan-batch to core-banking."""

CORE_SUBSIDY_BIND_PATH = "/core/subsidy/bind"


def push_subsidy_bind(http_client, loan_id: str, subsidy_code: str) -> dict:
    """Send POST /core/subsidy/bind with idempotent loan_id key."""
    payload = {"loanId": loan_id, "subsidyCode": subsidy_code}
    return http_client.post(CORE_SUBSIDY_BIND_PATH, json=payload)
