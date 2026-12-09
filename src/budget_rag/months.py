"""Tiny helpers for "YYYY-MM" report months (used by ingestion, SQL answers and the ML review)."""
from __future__ import annotations


def shift_month(month: str, delta: int) -> str:
    """shift_month("2024-01", -1) == "2023-12"."""
    index = int(month[:4]) * 12 + int(month[5:7]) - 1 + delta
    return f"{index // 12}-{index % 12 + 1:02d}"


def missing_months(present: set[str], first: str, last: str) -> list[str]:
    """Months between first and last (inclusive) with no report in `present`."""
    found, month = [], first
    while month <= last:
        if month not in present:
            found.append(month)
        month = shift_month(month, 1)
    return found


def missing_months_before(month: str, present: set[str]) -> list[str]:
    """Reports missing right before `month`, closest first: 2024-09 -> ["2024-08"].

    Only gaps inside the data count: months before the first report we have
    are unknown, not missing.
    """
    if not present:
        return []
    first = min(present)
    found, previous = [], shift_month(month, -1)
    while previous >= first and previous not in present:
        found.append(previous)
        previous = shift_month(previous, -1)
    return found
