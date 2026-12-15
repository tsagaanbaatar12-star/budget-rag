import numpy as np
import pandas as pd
import pytest

from budget_rag.anomaly import (
    CEILING_FEATURES,
    FEATURES,
    ceiling_list,
    INJECTION_TYPES,
    build_features,
    evaluate,
    inject_anomalies,
    is_individual,
    mask_people,
    ranked,
    reasons,
    repeat_variant_pairs,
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


RENT = [(f"2024-{m:02d}-05", 19_800_000, "Түрээслүүлэгч", "түрээс") for m in (2, 3, 4)]


def test_just_below_a_procurement_ceiling_since_2024_but_not_a_regular_bill():
    f = build_features(frame([
        ("2024-05-10", 19_500_000, "A", "компьютер"),  # 2.5% below the 20M ceiling
        ("2023-05-10", 19_500_000, "B", "компьютер"),  # before resolution No. 02 of 2024-01-03: no ceiling
        ("2024-05-10", 21_000_000, "C", "тоног"),       # above the ceiling
        ("2024-06-10", 95_000_000, "D", "тоног"),       # 5% below the 100M ceiling
        *RENT,                                          # the same rent every month is a bill, not a purchase
    ]))
    assert f["near_ceiling"].tolist() == [1, 0, 0, 1, 0, 0, 0]
    assert f.loc[3, "near_ceiling_mnt"] == 100_000_000
    reason = reasons(f.iloc[0], f)
    assert "Худалдан авалтын 20 сая ₮-ийн дээд хязгаараас 2.5%-иар доогуур" in " ".join(reason)


def test_payments_each_under_a_ceiling_that_add_up_over_it_within_7_days():
    f = build_features(frame([
        ("2024-09-17", 16_030_000, "Аялал ХХК", "явган аялал"),  # the real case: 3 x 16.03M on 3 days
        ("2024-09-18", 16_030_000, "Аялал ХХК", "явган аялал"),
        ("2024-09-19", 16_030_000, "Аялал ХХК", "явган аялал"),
        ("2024-10-01", 15_000_000, "Хэвлэл ХХК", "ном"),
        ("2024-10-03", 3_000_000, "Хэвлэл ХХК", "ном"),          # 18M together: under the ceiling
        ("2024-11-01", 15_000_000, "Тавилга ХХК", "ширээ"),
        ("2024-11-20", 15_000_000, "Тавилга ХХК", "сандал"),     # 19 days apart
    ]))
    assert f["split_over_ceiling"].tolist() == [1, 1, 1, 0, 0, 0, 0]
    text = " ".join(reasons(f.iloc[0], f))
    assert "7 хоногийн дотор 3 төлбөр — тус бүр 20 сая ₮-өөс бага ч нийлээд 48.1 сая ₮" in text
    assert "сэжиг" not in text and "зөрчил" not in text  # facts to check, never an accusation (rule 4)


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
    data = inject_anomalies(real, seed=1)  # 5 kinds x 4
    fakes = data[data["is_injected"]]
    assert len(fakes) == 20
    assert sorted(fakes["injection_type"].unique()) == sorted(INJECTION_TYPES)
    split = fakes[fakes["injection_type"] == "split_below_ceiling"]
    assert split["amount_mnt"].between(18_000_000, 20_000_000).all()  # under the 20M ceiling, with a real one over it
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



def test_rows_that_would_bias_the_model_are_left_out_with_a_reason(load_transactions):
    from budget_rag.anomaly import EXCLUSION_REASONS, excluded_rows
    from budget_rag.anomaly import load_transactions as load_transactions_for_ml

    rows = [tx("2025-03", "20000000.00", "Түрээслүүлэгч ХХК", row_no="1"),
            tx("2025-03", "21000000.00", "Түрээслүүлэгч ХХК", row_no="2", date_blank=True),
            tx("2025-03", "22000000.00", "(хүлээн авагч бичээгүй)", row_no="3"),
            tx("2025-03", "418000000.00", "Сангийн яам", row_no="4", econ_code="122005", description="8-р сарын санхүүжилт"),
            tx("2025-03", "23000000.00", "Гэр медиа ХХК", row_no="5", description="Нэр данс зөрүү орлого буцаав"),
            tx("2025-03", "24000000.00", "Төрийн сан", row_no="6", description="Үлдэгдэл төвлөрүүлэв"),
            tx("2025-03", "14742197014742196.00", "Эх голомтын элч ХХК", row_no="7")]
    connection = load_transactions(rows)
    reasons = excluded_rows(connection)
    assert sorted(reasons.values()) == sorted(["date_blank", "recipient_blank", "financing_received",
                                               "bounced_or_mistaken", "non_spending", "doubtful_amount"])
    assert set(reasons.values()) <= set(EXCLUSION_REASONS)
    assert list(load_transactions_for_ml(connection)["amount_100th_mnt"]) == [20_000_000 * 100]


def test_ceiling_signals_are_shown_but_not_given_to_the_model(load_transactions):
    # Ablation (docs/ml_anomaly.md): in the model they marked ~1,600 real rows and pushed the planted fakes out.
    assert not set(CEILING_FEATURES) & set(FEATURES)
    rows = [tx("2024-09", "16030000.00", "Аялал ХХК", row_no=str(i), description="явган аялал") for i in (1, 2, 3)]
    rows += [tx(f"2024-{m:02d}", f"{m * 1_000_000}.00", "Бусад ХХК", row_no="9") for m in range(1, 13)]
    listed, counts = ceiling_list(load_transactions(rows), top=5)
    assert counts["split_over_ceiling"] == 3 and counts["both"] == 0  # 16.03M is 20% below 20M: not "just below"
    assert listed.empty


def test_a_payment_far_above_its_payers_usual_one_is_measured_and_explained():
    rows = [(f"2025-{m:02d}-10", 6e6, f"R{m}", "x") for m in range(1, 13)] + [("2025-06-12", 1.2e8, "Big", "x")]
    features = build_features(frame(rows))
    assert features["log_ratio_to_payer"].iloc[-1] == pytest.approx(np.log10(20))
    assert (features["log_ratio_to_payer"].iloc[:-1] == 0).all()   # the usual payments are not larger
    assert (features["log_ratio_to_category"] == 0).all()           # no economic code: nothing to compare
    assert "Төлсөн байгууллагын ердийн (медиан) төлбөрөөс 20 дахин их" in reasons(features.iloc[-1], features)
    small = build_features(frame(rows[:5] + rows[-1:]))             # under GROUP_MIN rows: no "usual" payment
    assert (small["log_ratio_to_payer"] == 0).all()

def test_variants_keep_order_number_payer_category_and_billing_period():
    rows = frame([
        ("2025-01-01", 12_000_000, "ХХК", "128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-08", 12_000_000, "ХХК", "А/128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "ХХК", "А/129 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "ХХК", "А/128 тоот тушаалын 2-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "ХХК", "Б/128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "Өөр ХХК", "А/128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "ХХК", "А/128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-02", 12_000_000, "ХХК", "А/128 тоот тушаалын 1-р сарын үлдэгдэл"),
        ("2025-01-20", 12_000_000, "ХХК", "А/128 тоот тушаалын 1-р сарын үлдэгдэл"),
    ])
    rows["org_id"] = [1, 1, 1, 1, 1, 1, 2, 1, 1]
    rows["econ_code"] = ["210801"] * 7 + ["210802", "210801"]
    rows["econ_name"] = ""
    assert repeat_variant_pairs(rows) == [(0, 1)]
    features = build_features(rows)
    assert features["notation_variant_repeats"].tolist() == [1, 1, 0, 0, 0, 0, 0, 0, 0]
    assert features["same_amount_repeats"].tolist()[:2] == [0, 1]
    assert "тушаалын дугаарын бичлэгийг ижилсүүлэхэд" in " ".join(reasons(features.iloc[0], features))


def test_repeat_review_cites_both_rows_and_masks_person(load_transactions):
    from budget_rag.review import repeat_variant_payments

    first = tx("2025-01", "12000000", "Б.Дулмаа", description="128 тоот тушаал Б.Дулмаа")
    second = tx("2025-02", "12000000", "Б.Дулмаа", description="А/128 тоот тушаал Б.Дулмаа")
    first['transaction_date'], second['transaction_date'] = '2025-01-28', '2025-02-02'
    db = load_transactions([first, second])
    items, count = repeat_variant_payments(db)
    assert count == 1
    [item] = items
    assert "Дулмаа" not in repr(item) and "нэрийг нууцалсан" in item.title
    assert "2025-01-28, 2025-02-02" in " ".join(item.lines)
    assert item.source and len(item.related_sources) == 1 and item.source != item.related_sources[0]


def test_single_transaction_produces_no_ml_candidate(load_transactions):
    db = load_transactions([tx("2025-01", "12000000", "Нийлүүлэгч ХХК")])
    assert review_list(db).empty
