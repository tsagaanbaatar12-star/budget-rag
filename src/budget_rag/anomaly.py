"""Unusual-transaction detection with unsupervised ML (CEO plan, section 3).

There are no labels saying "this payment is a violation", so we cannot train a
classifier. Instead, Isolation Forest and Local Outlier Factor (LOF) learn what
the *typical* transaction looks like and give each row an "unusualness" score.

The result is a REVIEW LIST ("нягтлах гүйлгээ"): rows that differ from the
others and deserve a human look. A high score is never proof of wrongdoing.

Pipeline:  SQLite -> load_transactions -> build_features -> score -> explain
Evaluation: inject_anomalies -> score -> recall (how many fakes were caught)
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, deque
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import StandardScaler

from .completeness import doubtful_amounts
from .db import reported_months
from .ingestion import is_financing_received
from .months import missing_months_before
from .shilendans import BLANK_RECIPIENT, MINISTRY_ID

# 2026-12-10: log_ratio_to_payer replaced log_amount (still computed, used in the reasons). 88 organizations
# differ hundreds of times in size; compared with its own payer a payment is unusual for that organization,
# not just big. 20 runs, 5 kinds x 4 fakes: Isolation Forest 27.7% ± 7.0 -> 32.2% ± 5.6 (amount_x100 65% -> 86%,
# the others unchanged). Adding the payer ratio next to log_amount: 27.5%; the category ratio as well: 22.0%;
# the category ratio instead of the amount: 29.0% -- so the category ratio is a reason only.
FEATURES = [
    "log_ratio_to_payer",      # log10(how many times LARGER than the paying organization's median payment)
    "log_ratio_to_recipient",  # log10(how many times LARGER than this recipient's other payments); 0 = not larger / no history
    "is_year_end",             # 1 if paid in November or December
    "is_month_end",            # 1 if paid in the last 5 days of the month
    "same_amount_repeats",     # other payments: same recipient, amount AND description, within 7 days
]
# Procurement-ceiling signals (CEO plan: "just below the tender threshold, split"). Computed for every row and
# shown as reasons and as a list of their own (ceiling_list), but NOT given to the model: they mark 757 and 897
# of 17,873 rows, so they fill the model's top ranks. Ablation 2026-12-10 (anomalies --evaluate --with-ceiling,
# 10 runs, 5 kinds x 4 fakes): Isolation Forest 27.5% -> 5.5% with both, 11.5% / 8.5% with one, 21.5% with only
# rows that have both; the planted splits were caught at most 10%. Owner decides whether they go into the model.
CEILING_FEATURES = [
    "near_ceiling",            # 1 if within 10% below a procurement ceiling (20 / 100 / 150M, since 2024-01-03)
    "split_over_ceiling",      # 1 if payments to one recipient within 7 days are each under a ceiling but add up over it
]
# Two choices made after the manual top-10 review (docs/ml_anomaly.md):
# - "smaller than usual" is not a risk signal, so the ratio only counts upward;
# - paying several months' bills on one day ("1-р сар", "2-р сар", ...) is normal,
#   so a repeat must also have the same description to count as a possible double payment.
REPEAT_WINDOW_DAYS = 7
MONTH_END_DAYS = 5
# Normalize a known order-number notation only when the surrounding text identifies an order.
_ORDER_NUMBER = re.compile(r"(?<![\w/№-])(?:[аa]\s*/\s*|№\s*)?([0-9]+)"
                           r"(?=\s*(?:тоот|дугаар)\s+тушаал)", re.I)


# Procurement ceilings, Government resolution No. 02 of 2024-01-03 (verified 2026-12-09, CLAUDE.md): direct
# purchase ≤ 20M ₮ (goods, works, services); price comparison ≤ 100M (goods, services), ≤ 150M (works). The
# earlier resolution's numbers are unverified, so rows before 2024-01-03 get no ceiling feature. A ceiling
# applies to a purchase's budgeted cost, not to one payment: these features point at rows to check, nothing more.
# Real data since 2024-01-03: 766 payments at 18–20M against 149 at 20–22M (5x more just below the ceiling).
# The Shilendans reporting threshold (5M) is left out: payments under 5M need not be reported, so the data
# cannot show splitting below it (652 rows at 4.5–5M are voluntary reports, fewer than the 992 at 5–5.5M).
CEILINGS_MNT = (20_000_000, 100_000_000, 150_000_000)
CEILINGS_FROM = pd.Timestamp("2024-01-03")
NEAR_CEILING_SHARE = 0.9   # "just below" = 90–100% of a ceiling
SPLIT_WINDOW_DAYS = 7
REGULAR_MONTHS = 3         # same payer, recipient and amount in ≥ 3 months: a regular bill (rent), not a purchase


# ---------------------------------------------------------------- data + features

# Rows the ML does not learn from (owner, 2026-12-09: train only on unbiased data; answers still
# show these rows as published). Checked in this order; a row gets the first reason that fits.
EXCLUSION_REASONS = {
    "doubtful_amount": "дүн алдаатай байж болзошгүй (боломжгүй, эсвэл байгууллагын жилийн бүх төсвөөс их)",
    "non_spending": "зарлага биш (үлдэгдэл буцаалт, өөрийн данс хооронд шилжүүлэг, орлого төвлөрүүлэлт)",
    "financing_received": "хүлээн авсан санхүүжилт (код 122005 \"төсвөөс санхүүжих\") — төлбөр биш бололтой",
    "bounced_or_mistaken": "буцсан, андуурсан гүйлгээ (\"нэр данс зөрүү\", \"НДЗ\", \"андуурсан\") — буцаалт, "
                           "эсвэл өмнөх төлбөрийг дахин хийсэн",
    "date_blank": "огноо бичээгүй — огнооны шинж (сарын эцэс, жилийн эцэс) худал болно",
    "recipient_blank": "хүлээн авагч бичээгүй — хүлээн авагчийн шинж худал болно",
}
_BOUNCED_OR_MISTAKEN = re.compile(r"нэр\s*,?\s*данс\s*(?:ны\s+)?зөр|\bндз|андуур", re.IGNORECASE)


def excluded_rows(connection: sqlite3.Connection) -> dict[int, str]:
    """csv_row -> the EXCLUSION_REASONS key of a row the ML must not learn from."""
    found = {row: "doubtful_amount" for row in doubtful_amounts(connection)}
    for csv_row, kind, date_blank, recipient, code, name, description in connection.execute(
        "SELECT csv_row, non_spending, date_blank, recipient_name, econ_code, econ_name, transaction_description "
        "FROM transactions"
    ):
        if int(csv_row) in found:
            continue
        if kind:
            found[int(csv_row)] = "non_spending"
        elif is_financing_received(code, name):
            found[int(csv_row)] = "financing_received"
        elif _BOUNCED_OR_MISTAKEN.search(description or ""):
            found[int(csv_row)] = "bounced_or_mistaken"
        elif date_blank:
            found[int(csv_row)] = "date_blank"
        elif recipient == BLANK_RECIPIENT:
            found[int(csv_row)] = "recipient_blank"
    return found


def load_transactions(connection: sqlite3.Connection) -> pd.DataFrame:
    """Transaction rows the ML learns from: repeated payments included (the ML should see them),
    rows in `excluded_rows` left out."""
    df = pd.read_sql_query(
        "SELECT csv_row, report_month, transaction_date, amount_100th_mnt, recipient_name, "
        "recipient_canonical, recipient_id, transaction_description, source_url, org_id, org_name, "
        "econ_code, econ_name FROM transactions ORDER BY csv_row",
        connection,
    )
    df = df[~df["csv_row"].isin(excluded_rows(connection))].reset_index(drop=True)
    df["amount_mnt"] = df["amount_100th_mnt"] / 100
    # Reports missing right before each row's month, for that paying org (report_months table:
    # an "empty" report is not missing). Explains repeats that are late payments.
    reported = reported_months(connection)
    df["missing_before"] = [
        ", ".join(missing_months_before(month, reported.get(int(org_id), set())))
        for month, org_id in zip(df["report_month"], df["org_id"])
    ]
    df["is_injected"] = False
    df["injection_type"] = ""
    return df


def build_features(df: pd.DataFrame) -> pd.DataFrame:
    """Add the FEATURES columns (plus helper columns used for explanations)."""
    out = df.copy()
    if "org_id" not in out:  # older single-organization data: everything was paid by the ministry
        out["org_id"] = MINISTRY_ID
    if "missing_before" not in out:  # without a report list: a month with no rows counts as missing
        reported = out.groupby("org_id")["report_month"].agg(set).to_dict()
        out["missing_before"] = [", ".join(missing_months_before(m, reported[o]))
                                 for m, o in zip(out["report_month"], out["org_id"])]
    out["date"] = pd.to_datetime(out["transaction_date"], errors="coerce")
    # A missing/invalid date falls back to the 15th of the report month.
    fallback = pd.to_datetime(out["report_month"] + "-15", errors="coerce")
    out["date"] = out["date"].fillna(fallback)

    out["log_amount"] = np.log10(out["amount_mnt"].clip(lower=1))

    # Leave-one-out mean: compare a payment with the recipient's *other* payments,
    # otherwise one huge payment pulls its own average up and hides itself.
    group = out.groupby("recipient_canonical")["amount_mnt"]
    count = group.transform("count")
    others_mean = (group.transform("sum") - out["amount_mnt"]) / (count - 1).replace(0, np.nan)
    out["recipient_history"] = count - 1
    out["ratio_to_recipient"] = out["amount_mnt"] / others_mean
    out["log_ratio_to_recipient"] = np.log10(out["ratio_to_recipient"]).clip(lower=0).fillna(0.0)

    # The paying organization's usual payment (median): the 88 organizations differ hundreds of times in size,
    # so log_amount mostly says "a big payer". The same inside an economic category (6-digit code): a 300M
    # electricity bill is unusual, a 300M building is not. Groups under GROUP_MIN rows say nothing (0).
    out["log_ratio_to_payer"] = _log_ratio_to_median(out, out["org_id"].astype(str))
    if "econ_code" not in out:
        out["econ_code"], out["econ_name"] = "", ""
    from .overview import econ_key  # imported here: overview loads the answer modules

    out["econ_key"] = [econ_key(code, name) for code, name in zip(out["econ_code"], out["econ_name"])]
    out["log_ratio_to_category"] = _log_ratio_to_median(out, out["econ_key"].where(out["econ_key"] != "", None))

    out["is_year_end"] = out["date"].dt.month.isin([11, 12]).astype(int)
    out["is_month_end"] = (out["date"].dt.days_in_month - out["date"].dt.day < MONTH_END_DAYS).astype(int)

    repeats = np.zeros(len(out), dtype=int)
    positions = {index: pos for pos, index in enumerate(out.index)}
    for _, rows in out.groupby(["org_id", "recipient_canonical", "amount_100th_mnt", "transaction_description"]):
        if len(rows) < 2:
            continue
        dates = rows["date"].to_numpy()
        for index, date in zip(rows.index, dates):
            gap_days = np.abs((dates - date) / np.timedelta64(1, "D"))
            repeats[positions[index]] = int((gap_days <= REPEAT_WINDOW_DAYS).sum()) - 1  # minus itself
    out["same_amount_repeats"] = repeats
    variants = np.zeros(len(out), dtype=int)
    for left, right in repeat_variant_pairs(out):
        variants[left] += 1
        variants[right] += 1
    out["notation_variant_repeats"] = variants
    _ceiling_features(out)
    return out


def repeat_variant_pairs(rows: pd.DataFrame) -> list[tuple[int, int]]:
    """Pairs by position. A document notation may vary while the rest of the description must match."""
    candidates = rows.reset_index(drop=True).copy()
    candidates["description_key"] = candidates["transaction_description"].fillna("").map(_order_description_key)
    candidates = candidates[candidates["description_key"].notna()].copy()
    candidates["date"] = pd.to_datetime(candidates["transaction_date"], errors="coerce")
    if "econ_key" not in candidates:
        from .overview import econ_key

        candidates["econ_key"] = [econ_key(code, name) for code, name in
                                  zip(candidates["econ_code"], candidates["econ_name"])]
    keys = ["org_id", "recipient_canonical", "amount_100th_mnt", "econ_key", "description_key"]
    pairs = []
    localized = candidates.dropna(subset=["date"])
    for _, group in localized[localized.duplicated(keys, keep=False)].groupby(keys):
        window = deque()
        for position, row in group.sort_values(["date", "csv_row"]).iterrows():
            date = row["date"]
            while window and (date - window[0][1]).days > REPEAT_WINDOW_DAYS:
                window.popleft()
            for prior, _, description in window:
                if description != row["transaction_description"]:
                    pairs.append((prior, position))
            window.append((position, date, row["transaction_description"]))
    return pairs


def _order_description_key(description: str) -> str | None:
    words = " ".join(description.casefold().split())
    return _ORDER_NUMBER.sub(r"\1", words) if _ORDER_NUMBER.search(words) else None


GROUP_MIN = 10  # rows a payer or category needs before "its usual payment" means anything


def _log_ratio_to_median(out: pd.DataFrame, keys: pd.Series) -> pd.Series:
    """log10(how many times LARGER than the group's median payment); 0 = not larger, no group, small group."""
    group = out["amount_mnt"].groupby(keys)
    median = group.transform("median")
    size = group.transform("count")
    ratio = np.log10(out["amount_mnt"] / median).clip(lower=0)
    return ratio.where(size >= GROUP_MIN, 0.0).fillna(0.0)


def _ceiling_features(out: pd.DataFrame) -> None:
    """near_ceiling and split_over_ceiling, with helper columns for the reasons (see CEILINGS_MNT)."""
    months = out.groupby(["org_id", "recipient_canonical", "amount_100th_mnt"])["report_month"].transform("nunique")
    candidate = (out["date"] >= CEILINGS_FROM) & (months < REGULAR_MONTHS)
    amount = out["amount_mnt"]
    out["near_ceiling_mnt"] = 0
    for ceiling in reversed(CEILINGS_MNT):  # the smallest ceiling that fits wins
        near = candidate & (amount >= NEAR_CEILING_SHARE * ceiling) & (amount <= ceiling)
        out.loc[near, "near_ceiling_mnt"] = ceiling
    out["near_ceiling"] = (out["near_ceiling_mnt"] > 0).astype(int)

    out["split_ceiling_mnt"], out["split_count"], out["split_total_mnt"] = 0, 0, 0.0
    for _, rows in out[candidate].groupby(["org_id", "recipient_canonical"]):
        if len(rows) < 2:
            continue
        dates, amounts = rows["date"].to_numpy(), rows["amount_mnt"].to_numpy()
        for index, date, paid in zip(rows.index, dates, amounts):
            close = np.abs((dates - date) / np.timedelta64(1, "D")) <= SPLIT_WINDOW_DAYS
            for ceiling in CEILINGS_MNT:  # the smallest ceiling the payments add up over
                parts = close & (amounts <= ceiling)
                if paid <= ceiling and parts.sum() >= 2 and amounts[parts].sum() > ceiling:
                    out.loc[index, ["split_ceiling_mnt", "split_count", "split_total_mnt"]] = (
                        ceiling, int(parts.sum()), float(amounts[parts].sum()))
                    break
    out["split_over_ceiling"] = (out["split_ceiling_mnt"] > 0).astype(int)


# ---------------------------------------------------------------- models

@dataclass(frozen=True)
class Scores:
    isolation_forest: np.ndarray  # higher = more unusual
    lof: np.ndarray               # higher = more unusual


def score(features: pd.DataFrame, *, seed: int = 42, columns: list[str] | None = None) -> Scores:
    """Fit both models on the rows and return an unusualness score per row.

    Features are standardized (mean 0, std 1) so that no feature dominates the
    distance LOF uses just because of its units.
    """
    if len(features) < 2:
        # A single recorded payment has no peer to compare against.
        return Scores(np.zeros(len(features)), np.zeros(len(features)))
    X = StandardScaler().fit_transform(features[columns or FEATURES].to_numpy(dtype=float))
    forest = IsolationForest(n_estimators=300, random_state=seed).fit(X)
    lof = LocalOutlierFactor(n_neighbors=min(20, len(X) - 1)).fit(X)
    return Scores(
        isolation_forest=-forest.score_samples(X),
        lof=-lof.negative_outlier_factor_,
    )


def ranked(features: pd.DataFrame, scores: Scores) -> pd.DataFrame:
    out = features.copy()
    out["if_score"] = scores.isolation_forest
    out["lof_score"] = scores.lof
    out["if_rank"] = out["if_score"].rank(ascending=False, method="first").astype(int)
    out["lof_rank"] = out["lof_score"].rank(ascending=False, method="first").astype(int)
    return out.sort_values("if_rank")


# ---------------------------------------------------------------- explanations

_ORG_WORDS = re.compile(
    r"ххк|\bхк\b|газар|яам|сан\b|хороо|төв|театр|музей|сургууль|холбоо|нийгэмлэг|ордон|алба|"
    r"комисс|захиргаа|байгууллага|undp|нүб|llc|ltd|трейвэл|н\.с",
    re.IGNORECASE,
)
_INITIAL_NAME = re.compile(r"\b[А-ЯӨҮЁ]\.\s?[А-ЯӨҮЁ][а-яөүё]+")


def is_individual(name: str, recipient_id: str = "") -> bool:
    """Is the recipient probably a private person? When unsure, say yes (privacy first).

    Strongest evidence is the register column of Shilendans: "***" (hidden by
    Shilendans itself) or a citizen register "АБ12345678" become "person:..."
    in shilendans.recipient_id. A digits-only register is an organization.
    Without a register, use the name: "Б.Дулмаа", "ДОРЖ БОЛД" (two plain
    words) or a single plain word ("Ганцэцэг") with no organization word.
    """
    if recipient_id.startswith("person:"):
        return True
    if recipient_id:
        return False
    name = " ".join(name.split())
    if _INITIAL_NAME.fullmatch(name):
        return True
    return len(name.split()) in (1, 2) and not _ORG_WORDS.search(name)


def display_name(name: str, recipient_id: str = "") -> str:
    return "Хувь хүн (нэрийг нууцалсан)" if is_individual(name, recipient_id) else name


def mask_people(text: str, person_name: str = "") -> str:
    """Hide "О.Сараа"-style names, and the recipient's own name words if it is a person."""
    text = _INITIAL_NAME.sub("[хувь хүн]", text)
    for word in person_name.split():
        if len(word) >= 3:
            text = re.sub(re.escape(word), "[хувь хүн]", text, flags=re.IGNORECASE)
    return text


def reasons(row: pd.Series, all_rows: pd.DataFrame) -> list[str]:
    """Plain-Mongolian reasons why a row looks unusual (facts only, no judgement)."""
    found = []
    smaller = int((all_rows["amount_mnt"] < row["amount_mnt"]).sum())
    percentile = smaller / max(len(all_rows) - 1, 1) * 100  # share of the OTHER rows that are smaller
    if smaller == len(all_rows) - 1:
        found.append(f"Бүх гүйлгээний дотор хамгийн их дүнтэй ({row['amount_mnt']:,.0f} ₮)")
    elif percentile >= 90:
        # floor, so 99.8% never prints as "100%"
        found.append(f"Дүн нь бусад гүйлгээний {int(percentile)}%-иас их ({row['amount_mnt']:,.0f} ₮)")
    ratio = row["ratio_to_recipient"]
    if pd.notna(ratio) and ratio >= 3:
        found.append(f"Энэ хүлээн авагчийн бусад {int(row['recipient_history'])} гүйлгээний дунджаас {ratio:.1f} дахин их")
    if row.get("log_ratio_to_payer", 0) >= 1:  # 10 times or more
        found.append(f"Төлсөн байгууллагын ердийн (медиан) төлбөрөөс {10 ** row['log_ratio_to_payer']:,.0f} дахин их")
    if row.get("log_ratio_to_category", 0) >= 1:
        found.append(f"Энэ ангиллын ({row['econ_key']}) ердийн (медиан) төлбөрөөс "
                     f"{10 ** row['log_ratio_to_category']:,.0f} дахин их")
    if row["same_amount_repeats"] >= 1:
        found.append(
            f"Ижил хүлээн авагчид ижил дүн, ижил утгатай төлбөр {REPEAT_WINDOW_DAYS} хоногийн дотор "
            f"{int(row['same_amount_repeats']) + 1} удаа шилжсэн"
        )
        if row["missing_before"]:
            found.append(f"Өмнөх сарын ({row['missing_before']}) тайлан алга — хоцорсон төлбөр байж болно")
    if row.get("notation_variant_repeats", 0):
        found.append("Ижил дүнтэй өөр гүйлгээний утга тушаалын дугаарын бичлэгийг ижилсүүлэхэд таарч байна")
    if row["is_year_end"]:
        found.append(f"Жилийн эцэст ({row['date'].month}-р сар) хийгдсэн")
    if row["is_month_end"]:
        found.append("Сарын сүүлийн 5 хоногт хийгдсэн")
    if row.get("near_ceiling", 0):
        ceiling = row["near_ceiling_mnt"] / 1_000_000
        below = (1 - row["amount_mnt"] / row["near_ceiling_mnt"]) * 100
        found.append(f"Худалдан авалтын {ceiling:.0f} сая ₮-ийн дээд хязгаараас {below:.1f}%-иар доогуур "
                     "(хязгаар нь нэг төлбөрт биш, худалдан авалтын төсөвт өртөгт хамаарна)")
    if row.get("split_over_ceiling", 0):
        found.append(f"Ижил хүлээн авагчид {SPLIT_WINDOW_DAYS} хоногийн дотор {int(row['split_count'])} төлбөр — тус бүр "
                     f"{row['split_ceiling_mnt'] / 1_000_000:.0f} сая ₮-өөс бага ч нийлээд "
                     f"{row['split_total_mnt'] / 1_000_000:,.1f} сая ₮. Нэг худалдан авалт эсэхийг гэрээтэй нь тулгана уу")
    if row["recipient_history"] == 0 and percentile >= 75:
        found.append("Энэ хүлээн авагчид өөр гүйлгээ байхгүй (харьцуулах түүх алга)")
    return found or ["Хэд хэдэн шинжийн хослол бусдаас ялгаатай (нэг тод шалтгаангүй)"]


def review_list(connection: sqlite3.Connection, *, top: int = 10, seed: int = 42) -> pd.DataFrame:
    """Top rows by Isolation Forest, with LOF rank and reasons, names masked."""
    features = build_features(load_transactions(connection))
    result = ranked(features, score(features, seed=seed)).head(top if len(features) > 1 else 0).copy()
    result["reasons"] = [reasons(row, features) for _, row in result.iterrows()]
    person = [is_individual(n, i) for n, i in zip(result["recipient_canonical"], result["recipient_id"])]
    result["recipient_display"] = [
        "Хувь хүн (нэрийг нууцалсан)" if p else n for p, n in zip(person, result["recipient_canonical"])
    ]
    result["description_display"] = [
        mask_people(d, n if p else "") for p, d, n in zip(person, result["transaction_description"], result["recipient_name"])
    ]
    return result


def ceiling_list(connection: sqlite3.Connection, *, top: int = 10) -> tuple[pd.DataFrame, dict[str, int]]:
    """Rows with both ceiling signals (each just under a ceiling, together over it), the largest group
    totals first, names masked like review_list; and how many rows have each signal."""
    features = build_features(load_transactions(connection))
    counts = {"near_ceiling": int(features["near_ceiling"].sum()),
              "split_over_ceiling": int(features["split_over_ceiling"].sum()),
              "both": int((features["near_ceiling"] & features["split_over_ceiling"]).sum()),
              "rows": len(features)}
    both = features[(features["near_ceiling"] == 1) & (features["split_over_ceiling"] == 1)]
    result = both.sort_values(["split_total_mnt", "amount_mnt"], ascending=False).head(top).copy()
    result["reasons"] = [reasons(row, features) for _, row in result.iterrows()]
    person = [is_individual(n, i) for n, i in zip(result["recipient_canonical"], result["recipient_id"])]
    result["recipient_display"] = [display_name(n, i) for n, i in zip(result["recipient_canonical"], result["recipient_id"])]
    result["description_display"] = [
        mask_people(d, n if p else "") for p, d, n in zip(person, result["transaction_description"], result["recipient_name"])
    ]
    return result, counts


# ---------------------------------------------------------------- evaluation

INJECTION_TYPES = ("amount_x100", "duplicate_payment", "year_end_x10", "month_end_x5", "split_below_ceiling")


def inject_anomalies(df: pd.DataFrame, *, per_type: int = 4, seed: int = 0,
                     description_variants: bool = False) -> pd.DataFrame:
    """Copy real rows and distort them into 5 kinds of fake anomalies (CEO: 20 rows = 5 kinds x 4).

    amount_x100       amount multiplied by 100
    duplicate_payment exact copy paid again 0-3 days later
    year_end_x10      moved to 26-31 December with 10x the amount
    month_end_x5      moved to the last day of its month with 5x the amount (subtle)
    split_below_ceiling a second payment of 18–20M to the same recipient 0-3 days after a real one of
                      2.1–20M since 2024-01-03: each under the 20M ceiling, together over it (the model,
                      without CEILING_FEATURES, is not expected to catch it: it measures that gap)
    """
    rng = np.random.default_rng(seed)
    df = df.copy() if description_variants else df
    real = df[~df["is_injected"]]
    fakes = []
    next_row = int(df["csv_row"].max()) + 1
    dates = pd.to_datetime(real["transaction_date"], errors="coerce")
    splittable = real[(dates >= CEILINGS_FROM) & real["amount_mnt"].between(2_100_000, CEILINGS_MNT[0])]
    for kind in INJECTION_TYPES:
        pool = splittable if kind == "split_below_ceiling" and len(splittable) >= per_type else real
        for source_index in rng.choice(pool.index, size=per_type, replace=False):
            fake = real.loc[source_index].copy()
            date = pd.to_datetime(fake["transaction_date"])
            amount = fake["amount_mnt"]
            if kind == "amount_x100":
                amount *= 100
            elif kind == "duplicate_payment":
                date += pd.Timedelta(days=int(rng.integers(0, 4)))
                if description_variants:
                    number = int(source_index) + 1000
                    original = fake["transaction_description"]
                    df.loc[source_index, "transaction_description"] = f"{number} тоот тушаал {original}"
                    fake["transaction_description"] = f"А/{number} тоот тушаал {original}"
            elif kind == "year_end_x10":
                date = pd.Timestamp(year=date.year, month=12, day=int(rng.integers(26, 32)))
                amount *= 10
            elif kind == "month_end_x5":
                date = date + pd.offsets.MonthEnd(0)
                amount *= 5
            elif kind == "split_below_ceiling":
                date += pd.Timedelta(days=int(rng.integers(0, 4)))
                amount = round(float(rng.uniform(18_000_000, 19_990_000)), -4)
            fake["amount_mnt"] = round(amount, 2)
            fake["amount_100th_mnt"] = int(round(amount * 100))
            fake["transaction_date"] = date.strftime("%Y-%m-%d")
            fake["report_month"] = date.strftime("%Y-%m")
            fake["csv_row"] = next_row
            fake["is_injected"] = True
            fake["injection_type"] = kind
            next_row += 1
            fakes.append(fake)
    return pd.concat([df, pd.DataFrame(fakes)], ignore_index=True)


def _recall_at(order: np.ndarray, is_fake: np.ndarray, k: int) -> float:
    return float(is_fake[order[:k]].sum() / is_fake.sum())


def evaluate(connection: sqlite3.Connection, *, runs: int = 10, per_type: int = 4,
             columns: list[str] | None = None, description_variants: bool = False) -> dict:
    """Recall@K (K = number of fakes) over several random injections.

    Also reports two baselines, so we can see whether ML adds anything:
    'largest amount first' and pure chance.
    """
    real = load_transactions(connection)
    excluded = Counter(excluded_rows(connection).values())
    totals = {"isolation_forest": [], "lof": [], "largest_amount": []}
    by_type = {name: {kind: [] for kind in INJECTION_TYPES} for name in totals}
    variant_hits = []
    for run in range(runs):
        data = build_features(inject_anomalies(real, per_type=per_type, seed=run,
                                               description_variants=description_variants))
        if description_variants:
            duplicates = data["injection_type"] == "duplicate_payment"
            variant_hits.append(float((data.loc[duplicates, "notation_variant_repeats"] > 0).mean()))
        scores = score(data, seed=run, columns=columns)
        is_fake = data["is_injected"].to_numpy()
        k = int(is_fake.sum())
        orders = {
            "isolation_forest": np.argsort(-scores.isolation_forest, kind="stable"),
            "lof": np.argsort(-scores.lof),
            "largest_amount": np.argsort(-data["amount_mnt"].to_numpy()),
        }
        for name, order in orders.items():
            totals[name].append(_recall_at(order, is_fake, k))
            flagged = np.zeros(len(data), dtype=bool)
            flagged[order[:k]] = True
            for kind in INJECTION_TYPES:
                mask = (data["injection_type"] == kind).to_numpy()
                by_type[name][kind].append(float(flagged[mask].mean()))
    n_rows = len(real) + per_type * len(INJECTION_TYPES)
    return {
        "runs": runs,
        "rows": n_rows,
        "fakes": per_type * len(INJECTION_TYPES),
        "recall": {name: (float(np.mean(v)), float(np.std(v))) for name, v in totals.items()},
        "chance": per_type * len(INJECTION_TYPES) / n_rows,
        "by_type": {name: {kind: float(np.mean(v)) for kind, v in kinds.items()} for name, kinds in by_type.items()},
        "notation_variant_recall": float(np.mean(variant_hits)) if variant_hits else None,
        "excluded": dict(excluded),  # rows left out of the ML, by reason (EXCLUSION_REASONS)
    }
