"""Select a current assessment without changing the historic scores."""
from decimal import Decimal


def current_assessment(scores):
    if not scores:
        return None
    if len(scores) == 1:
        return scores[0]
    if any(getattr(row, "calculated_at", None) is None for row in scores):
        return None
    # With tied timestamps there is no reliable temporal order. Use the lower bound.
    return max(scores, key=lambda row: (row.calculated_at, -row.overall_score))


def current_trust(scores):
    row = current_assessment(scores)
    return row.overall_score if row is not None else Decimal("0")
