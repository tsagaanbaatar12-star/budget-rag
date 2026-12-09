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
from collections import Counter
from dataclasses import dataclass

import numpy as np
import pandas as pd
from sklearn.ensemble import IsolationForest
from sklearn.neighbors import LocalOutlierFactor
from sklearn.preprocessing import StandardScaler

from .completeness import doubtful_amounts
from .db import reported_months
from .months import missing_months_before
from .shilendans import BLANK_RECIPIENT, MINISTRY_ID

FEATURES = [
    "log_amount",              # log10 of the amount: 5M and 50M differ by 1, not by 45M
    "log_ratio_to_recipient",  # log10(how many times LARGER than this recipient's other payments); 0 = not larger / no history
    "is_year_end",             # 1 if paid in November or December
    "is_month_end",            # 1 if paid in the last 5 days of the month
    "same_amount_repeats",     # other payments: same recipient, amount AND description, within 7 days
]
# Two choices made after the manual top-10 review (docs/ml_anomaly.md):
# - "smaller than usual" is not a risk signal, so the ratio only counts upward;
# - paying several months' bills on one day ("1-р сар", "2-р сар", ...) is normal,
#   so a repeat must also have the same description to count as a possible double payment.
REPEAT_WINDOW_DAYS = 7
MONTH_END_DAYS = 5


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
        code, name = code or "", (name or "").lower()
        if kind:
            found[int(csv_row)] = "non_spending"
        elif "122005" in code or "122005" in name or "төсвөөс санхүүжих" in name:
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
        "recipient_canonical, recipient_id, transaction_description, source_url, org_id, org_name "
        "FROM transactions ORDER BY csv_row",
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
    return out


# ---------------------------------------------------------------- models

@dataclass(frozen=True)
class Scores:
    isolation_forest: np.ndarray  # higher = more unusual
    lof: np.ndarray               # higher = more unusual


def score(features: pd.DataFrame, *, seed: int = 42) -> Scores:
    """Fit both models on the rows and return an unusualness score per row.

    Features are standardized (mean 0, std 1) so that no feature dominates the
    distance LOF uses just because of its units.
    """
    X = StandardScaler().fit_transform(features[FEATURES].to_numpy(dtype=float))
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
    if row["same_amount_repeats"] >= 1:
        found.append(
            f"Ижил хүлээн авагчид ижил дүн, ижил утгатай төлбөр {REPEAT_WINDOW_DAYS} хоногийн дотор "
            f"{int(row['same_amount_repeats']) + 1} удаа шилжсэн"
        )
        if row["missing_before"]:
            found.append(f"Өмнөх сарын ({row['missing_before']}) тайлан алга — хоцорсон төлбөр байж болно")
    if row["is_year_end"]:
        found.append(f"Жилийн эцэст ({row['date'].month}-р сар) хийгдсэн")
    if row["is_month_end"]:
        found.append("Сарын сүүлийн 5 хоногт хийгдсэн")
    if row["recipient_history"] == 0 and percentile >= 75:
        found.append("Энэ хүлээн авагчид өөр гүйлгээ байхгүй (харьцуулах түүх алга)")
    return found or ["Хэд хэдэн шинжийн хослол бусдаас ялгаатай (нэг тод шалтгаангүй)"]


def review_list(connection: sqlite3.Connection, *, top: int = 10, seed: int = 42) -> pd.DataFrame:
    """Top rows by Isolation Forest, with LOF rank and reasons, names masked."""
    features = build_features(load_transactions(connection))
    result = ranked(features, score(features, seed=seed)).head(top).copy()
    result["reasons"] = [reasons(row, features) for _, row in result.iterrows()]
    person = [is_individual(n, i) for n, i in zip(result["recipient_canonical"], result["recipient_id"])]
    result["recipient_display"] = [
        "Хувь хүн (нэрийг нууцалсан)" if p else n for p, n in zip(person, result["recipient_canonical"])
    ]
    result["description_display"] = [
        mask_people(d, n if p else "") for p, d, n in zip(person, result["transaction_description"], result["recipient_name"])
    ]
    return result


# ---------------------------------------------------------------- evaluation

INJECTION_TYPES = ("amount_x100", "duplicate_payment", "year_end_x10", "month_end_x5")


def inject_anomalies(df: pd.DataFrame, *, per_type: int = 5, seed: int = 0) -> pd.DataFrame:
    """Copy real rows and distort them into 4 kinds of fake anomalies (CEO: 20 rows).

    amount_x100       amount multiplied by 100
    duplicate_payment exact copy paid again 0-3 days later
    year_end_x10      moved to 26-31 December with 10x the amount
    month_end_x5      moved to the last day of its month with 5x the amount (subtle)
    """
    rng = np.random.default_rng(seed)
    real = df[~df["is_injected"]]
    fakes = []
    next_row = int(df["csv_row"].max()) + 1
    for kind in INJECTION_TYPES:
        for source_index in rng.choice(real.index, size=per_type, replace=False):
            fake = real.loc[source_index].copy()
            date = pd.to_datetime(fake["transaction_date"])
            amount = fake["amount_mnt"]
            if kind == "amount_x100":
                amount *= 100
            elif kind == "duplicate_payment":
                date += pd.Timedelta(days=int(rng.integers(0, 4)))
            elif kind == "year_end_x10":
                date = pd.Timestamp(year=date.year, month=12, day=int(rng.integers(26, 32)))
                amount *= 10
            elif kind == "month_end_x5":
                date = date + pd.offsets.MonthEnd(0)
                amount *= 5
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


def evaluate(connection: sqlite3.Connection, *, runs: int = 10, per_type: int = 5) -> dict:
    """Recall@K (K = number of fakes) over several random injections.

    Also reports two baselines, so we can see whether ML adds anything:
    'largest amount first' and pure chance.
    """
    real = load_transactions(connection)
    excluded = Counter(excluded_rows(connection).values())
    totals = {"isolation_forest": [], "lof": [], "largest_amount": []}
    by_type = {name: {kind: [] for kind in INJECTION_TYPES} for name in totals}
    for run in range(runs):
        data = build_features(inject_anomalies(real, per_type=per_type, seed=run))
        scores = score(data, seed=run)
        is_fake = data["is_injected"].to_numpy()
        k = int(is_fake.sum())
        orders = {
            "isolation_forest": np.argsort(-scores.isolation_forest),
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
        "excluded": dict(excluded),  # rows left out of the ML, by reason (EXCLUSION_REASONS)
    }
