"""Loan drawdown service (demo application inside loan-system)."""


def confirm_drawdown(loan_id: str, subsidy_code: str | None, repo) -> dict:
    """Persist drawdown success and mark subsidy pending when subsidy_code exists."""
    record = {
        "loan_id": loan_id,
        "status": "DRAWDOWN_SUCCEEDED",
        "subsidy_code": subsidy_code,
        "subsidy_sync_status": "PENDING" if subsidy_code else "NONE",
    }
    repo.save_drawdown(record)
    return record
