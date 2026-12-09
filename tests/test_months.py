from budget_rag.months import missing_months, missing_months_before, shift_month


def test_shift_month_crosses_year():
    assert shift_month("2024-01", -1) == "2023-12"
    assert shift_month("2023-12", 1) == "2024-01"


def test_missing_months():
    assert missing_months({"2024-06", "2024-09"}, "2024-06", "2024-09") == ["2024-07", "2024-08"]


def test_missing_months_before_closest_first():
    present = {"2024-06", "2024-09"}
    assert missing_months_before("2024-09", present) == ["2024-08", "2024-07"]
    assert missing_months_before("2024-06", present) == []  # before our first report: unknown, not missing
