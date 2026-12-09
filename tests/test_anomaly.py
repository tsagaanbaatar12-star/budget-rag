import pandas as pd
import pytest

from budget_rag.anomaly import (
    FEATURES,
    INJECTION_TYPES,
    build_features,
    evaluate,
    inject_anomalies,
    is_individual,
    mask_people,
    ranked,
    reasons,
    review_list,
    score,
)

from conftest import tx


def frame(rows: list[tuple[str, float, str, str]]) -> pd.DataFrame:
    """rows: (date, amount, recipient, description)"""
    return pd.DataFrame(
        {
            "csv_row": range(2, len(rows) + 2),
            "report_month": [d[:7] for d, *_ in rows],
            "transaction_date": [d for d, *_ in rows],
            "amount_mnt": [a for _, a, *_ in rows],
            "amount_100th_mnt": [int(a * 100) for _, a, *_ in rows],
            "recipient_name": [r for _, _, r, _ in rows],
            "recipient_canonical": [r for _, _, r, _ in rows],
            "transaction_description": [t for *_, t in rows],
            "source_url": "u",
            "is_injected": False,
            "injection_type": "",
        }
    )


def test_ratio_uses_other_payments_and_only_counts_larger():
    f = build_features(frame([
        ("2025-03-10", 10_000_000, "A", "x"),
        ("2025-04-10", 10_000_000, "A", "x"),
        ("2025-05-10", 40_000_000, "A", "x"),  # 4x the mean of the other two
        ("2025-05-10", 7_000_000, "B", "x"),   # no other payments for B
    ]))
    assert f.loc[2, "ratio_to_recipient"] == pytest.approx(4.0)
    assert f.loc[2, "log_ratio_to_recipient"] == pytest.approx(0.60206, abs=1e-4)
    assert f.loc[0, "log_ratio_to_recipient"] == 0.0  # smaller than usual -> not a signal
    assert f.loc[3, "log_ratio_to_recipient"] == 0.0  # no history -> neutral


def test_repeats_need_same_description():
    f = build_features(frame([
        ("2025-05-29", 23_129_150, "A", "төлбөр 1-р сар"),  # catching up on several months:
        ("2025-05-29", 23_129_150, "A", "төлбөр 2-р сар"),  # different descriptions -> normal
        ("2025-03-03", 18_747_120, "B", "түрээс"),
        ("2025-03-05", 18_747_120, "B", "түрээс"),          # same everything, 2 days later
        ("2025-04-20", 18_747_120, "B", "түрээс"),          # 46 days later -> outside window
    ]))
    assert f["same_amount_repeats"].tolist() == [0, 0, 1, 1, 0]


def test_calendar_flags():
    f = build_features(frame([
        ("2025-12-30", 1e7, "A", "x"),
        ("2025-11-03", 1e7, "A", "x"),
        ("2025-02-26", 1e7, "A", "x"),  # Feb has 28 days -> last 5 days
        ("2025-06-10", 1e7, "A", "x"),
    ]))
    assert f["is_year_end"].tolist() == [1, 1, 0, 0]
    assert f["is_month_end"].tolist() == [1, 0, 1, 0]


def test_huge_payment_is_ranked_first():
    rows = [(f"2025-{m:02d}-10", 10_000_000 + m * 1000, "A", "x") for m in range(1, 13)]
    rows += [(f"2025-{m:02d}-12", 8_000_000 + m * 1000, "B", "y") for m in range(1, 13)]
    rows.append(("2025-06-15", 1_000_000_000, "A", "x"))
    f = build_features(frame(rows))
    top = ranked(f, score(f)).iloc[0]
    assert top["amount_mnt"] == 1_000_000_000


@pytest.mark.parametrize(
    ("name", "expected"),
    [
        ("Б.Дулмаа", True),
        ("ДОРЖ БОЛД", True),
        ("Иванов Бат", True),
        ("Сангийн яам", False),
        ("Кореа фасад ХХК", False),
        ("ССАЖЗЯ Ахмадын сан", False),
        ("Эх бүрдэн ХХК", False),
        ("Ганцэцэг", True),  # one plain word, no register: masked (privacy first)
        ("UNDP", False),
    ],
)
def test_is_individual(name, expected):
    assert is_individual(name) is expected


@pytest.mark.parametrize(
    ("name", "recipient_id", "expected"),
    [
        ("Ричричо", "5388864", False),            # digits = organization register
        ("Ганбат", "person:hidden", True),     # Shilendans showed "***"
        ("ДАШ ДОЛГОР", "person:1a2b3c", True),  # citizen register (hashed)
        ("Кореа фасад ХХК", "person:hidden", True),  # the register wins over the name
    ],
)
def test_register_decides_individual(name, recipient_id, expected):
    assert is_individual(name, recipient_id) is expected


def test_mask_people_in_description():
    assert mask_people("ХХОАТ О.Сараа") == "ХХОАТ [хувь хүн]"


def test_mask_recipients_own_name_in_description():
    text = "ДОРЖ БОЛД-д томилолтын зардал"
    assert "БОЛД" not in mask_people(text, "Дорж Болд")


def test_inject_adds_20_labelled_rows():
    real = frame([(f"2025-{m:02d}-10", 1e7 * m, f"R{m % 4}", "x") for m in range(1, 13)] * 2)
    data = inject_anomalies(real, per_type=5, seed=1)
    fakes = data[data["is_injected"]]
    assert len(fakes) == 20
    assert sorted(fakes["injection_type"].unique()) == sorted(INJECTION_TYPES)
    assert (real["amount_mnt"].values == data.loc[~data["is_injected"], "amount_mnt"].values).all()  # real rows unchanged


def test_evaluate_and_review_run_on_database(load_transactions):
    rows = [tx(f"2025-{m:02d}", f"{(m * 3 % 7 + 5) * 1_000_000}.00", f"Байгууллага {m % 5} ХХК") for m in range(1, 13)]
    connection = load_transactions(rows * 3)
    result = evaluate(connection, runs=2)
    for mean, _ in result["recall"].values():
        assert 0.0 <= mean <= 1.0
    review = review_list(connection, top=5)
    assert len(review) == 5 and all(review["reasons"].map(len) > 0)
    assert set(FEATURES) <= set(review.columns)


def test_largest_amount_is_never_called_more_than_100_percent():
    rows = [(f"2025-{m:02d}-10", 1e7 + m, f"R{m}", "x") for m in range(1, 13)] * 40  # 480 rows
    rows.append(("2025-06-10", 5e9, "Big", "x"))
    features = build_features(frame(rows))
    biggest = reasons(features.iloc[-1], features)
    assert any("хамгийн их дүнтэй" in reason for reason in biggest)
    assert not any("100%" in reason for reason in biggest)


def test_review_reason_mentions_missing_previous_report():
    monthly = [(f"2025-{m:02d}-11", 12e6, "Түрээслэгч", "Байрны түрээс") for m in (1, 2, 3, 4, 5, 6, 7)]
    late = [("2025-09-11", 12e6, "Түрээслэгч", "Байрны түрээс")] * 2  # 2025-08 has no report
    features = build_features(frame(monthly + late))
    found = reasons(features.iloc[-1], features)
    assert any("2025-08" in reason and "хоцорсон төлбөр" in reason for reason in found)


def test_blank_recipient_is_not_treated_as_a_person():
    from budget_rag.shilendans import BLANK_RECIPIENT
    assert not is_individual(BLANK_RECIPIENT, "recipient:blank")


def test_balance_returns_are_not_given_to_the_model(load_transactions):
    from budget_rag.anomaly import load_transactions as load_for_model
    rows = [tx("2025-11", "9000000.00", "Түрээслүүлэгч ХХК"),
            tx("2025-12", "400000000.00", "Төв төрийн сан", row_no="2", description="Үлдэгдэл төвлөрүүлэв")]
    frame = load_for_model(load_transactions(rows))
    assert list(frame["amount_100th_mnt"]) == [9_000_000 * 100]
