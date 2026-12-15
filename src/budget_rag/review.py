"""The web app's «Нягтлах» tab: what a person should check, in one place (Phase 5).

Review lists with reasons and source links:
- reporting gaps (completeness.review_list): form 1590 spending with no form 1116 payments, missing months …
- amounts that may be wrong (completeness.doubtful_amounts): published as they are, warned about
- unusual payments (anomaly.review_list): Isolation Forest's top rows
- pairs with different order-number notation (anomaly.repeat_variant_pairs)
- procurement-ceiling signals (anomaly.ceiling_list): just under a ceiling and split, shown apart from the model

Rule 4: "unusual — needs review" (нягтлах), never an accusation; private individuals' names are hidden
(anomaly.display_name, mask_people). Plain data, so it is tested without Streamlit (like overview.py).
"""

from __future__ import annotations

import sqlite3
from dataclasses import dataclass

INTRO = ("Энд нягтлах шаардлагатай гүйлгээ болон тайлагналтын мэдээллийг харуулна. Эдгээр нь зөрчил тогтоосон "
         "гэсэн үг **биш**. Шалтгаан нь ихэнхдээ хууль ёсны байдаг (урьдчилгаа, тушаалаар олгосон санхүүжилт, "
         "бичилтийн алдаа, хоцорсон тайлан). Хувь хүний нэрийг нууцалсан.")
ML_NOTE = ("Машин сургалтын загвар Шилэн дансны 17,873 гүйлгээнээс төлсөн байгууллагын болон хүлээн авагчийн "
           "ердийн дүнгээс хэд дахин их, сар болон жилийн эцэс, богино хугацаанд давтагдсан эсэхээр нь бусдаас "
           "хамгийн ялгаатайг нь сонгосон. Шалгахдаа 20 зохиомол гүйлгээ нэмэхэд эхний 20-д тэдгээрийн 32%-ийг "
           "олсон, санамсаргүй сонголт 0.1%-ийг олдог (2026-12-10). Ялгаатай гэдэг нь буруу гэсэн үг биш.")
CEILING_NOTE = ("Засгийн газрын 2024-01-03-ны 02 тогтоолоор шууд худалдан авалт 20 сая ₮ хүртэл, үнийн санал "
                "харьцуулалт 100 сая ₮ (бараа, үйлчилгээ), 150 сая ₮ (ажил) хүртэл. Хязгаар нь нэг төлбөрт биш, "
                "худалдан авалтын төсөвт өртөгт хамаарна. Урьдчилгаа, хэсэгчилсэн төлбөр, тушаалаар олгосон "
                "санхүүжилт ч ийм харагдана. Гэрээтэй нь тулгаж шалгана.")


@dataclass(frozen=True)
class ReviewItem:
    title: str
    lines: tuple[str, ...]
    source: str = ""
    related_sources: tuple[str, ...] = ()
    summary: str = ""  # the reason in a few words, shown before the item is opened; `lines` say all of it


def readable_amount(mnt: float) -> str:
    if abs(mnt) >= 1e9:
        return f"{mnt / 1e9:,.1f} тэрбум ₮"
    if abs(mnt) >= 1e6:
        return f"{mnt / 1e6:,.1f} сая ₮"
    return f"{mnt:,.0f} ₮"


def _gap_summary(item) -> str:
    """Why an organization's year is on the list, from completeness.OrgYear's own fields (nothing new is judged)."""
    reasons = []
    if item.no_form:
        reasons.append("төлбөрийн тайлангийн маягт алга")
    if item.missing_months:
        reasons.append(f"{len(item.missing_months)} сарын тайлан алга")
    if item.code_gaps:
        amount = readable_amount(sum(gap.executed_100th_mnt for gap in item.code_gaps) / 100)
        reasons.append(f"{amount}-ийн зардалд тайлагнасан төлбөр алга")
    if item.excess_100th_mnt:
        reasons.append(f"гүйцэтгэлээс {readable_amount(item.excess_100th_mnt / 100)}-өөр их тайлагнасан")
    if item.series_gaps:
        reasons.append("тогтмол төлбөр зарим сард алга")
    text = ", ".join(reasons)
    return text[:1].upper() + text[1:]


def has_source_rows(connection: sqlite3.Connection, name: str, year: int | None = None) -> bool:
    """Whether the index holds the data a review list is made from: an empty list without it says nothing."""
    tables = ("budget_execution", "report_months") if name == "reporting_gaps" else ("transactions",)
    for table in tables:
        where, params = ("WHERE report_month LIKE ?", (f"{year}-%",)) if year else ("", ())
        if connection.execute(f"SELECT 1 FROM {table} {where} LIMIT 1", params).fetchone():
            return True
    return False


def reporting_gaps(connection: sqlite3.Connection, year: int | None = None) -> list[ReviewItem]:
    from .anomaly import display_name
    from .completeness import describe, review_list

    # Org-years whose excess is only the doubtful amounts (listed in their own section) go after the rest:
    # "reported 2,428,435,368% of the spending" first would hide the real gaps.
    gaps = sorted(review_list(connection, year), key=lambda i: -max(
        i.unreported_100th_mnt, i.excess_100th_mnt - i.doubtful_100th_mnt if i.excess_100th_mnt else 0))
    items = []
    for item in gaps:
        lines = describe(item, display_name)
        source = next((line.removeprefix("Эх сурвалж: ") for line in lines if line.startswith("Эх сурвалж: ")), "")
        items.append(ReviewItem(f"{item.org_name} — {item.year}",
                                tuple(line for line in lines if not line.startswith("Эх сурвалж: ")), source,
                                summary=_gap_summary(item)))
    return items


def doubtful_payments(connection: sqlite3.Connection) -> list[ReviewItem]:
    from .anomaly import display_name, is_individual, mask_people
    from .completeness import doubtful_amounts

    reasons = doubtful_amounts(connection)
    if not reasons:
        return []
    marks = ",".join("?" * len(reasons))
    rows = connection.execute(
        "SELECT csv_row, transaction_date, amount_100th_mnt, recipient_name, recipient_canonical, recipient_id, "
        f"org_name, transaction_description, source_url FROM transactions WHERE csv_row IN ({marks}) "
        "ORDER BY amount_100th_mnt DESC", list(reasons)).fetchall()
    items = []
    for row in rows:
        person = is_individual(row["recipient_canonical"], row["recipient_id"] or "")
        description = mask_people(row["transaction_description"] or "", row["recipient_name"] if person else "")
        items.append(ReviewItem(
            f"{row['transaction_date']} — {readable_amount(row['amount_100th_mnt'] / 100)} — {row['org_name']}",
            (f"Хүлээн авагч: {display_name(row['recipient_canonical'], row['recipient_id'] or '')}",
             f"Утга: {description or '(утга бичээгүй)'}",
             f"Нийтэлсэн дүн нь {reasons[int(row['csv_row'])]} тул бичилтийн алдаа байж болзошгүй. Хариултуудад "
             "нийтэлснээр нь тоолж, анхааруулдаг."),
            row["source_url"], summary="Бичилтийн алдаа байж болзошгүй"))
    return items


def _payment_items(frame, ranked_by: str = "") -> list[ReviewItem]:
    items = []
    for number, (_, row) in enumerate(frame.iterrows(), 1):
        rank = f"#{number} · " if ranked_by else ""
        lines = [f"Төлсөн: {row['org_name']}" if row.get("org_name") else "",
                 f"Утга: {row['description_display'] or '(утга бичээгүй)'}", *row["reasons"]]
        items.append(ReviewItem(
            f"{rank}{row['transaction_date']} — {readable_amount(row['amount_mnt'])} — {row['recipient_display']}",
            tuple(line for line in lines if line), row["source_url"],
            summary=". ".join(part for part in (lines[0], *row["reasons"][:1]) if part)))
    return items


def unusual_payments(connection: sqlite3.Connection, top: int = 20) -> list[ReviewItem]:
    from .anomaly import review_list

    return _payment_items(review_list(connection, top=top), ranked_by="Isolation Forest")


def repeat_variant_payments(connection: sqlite3.Connection, top: int = 10) -> tuple[list[ReviewItem], int]:
    from .anomaly import display_name, load_transactions, repeat_variant_pairs

    rows = load_transactions(connection)
    pairs = repeat_variant_pairs(rows)
    ordered = sorted(pairs, key=lambda pair: (-rows.iloc[pair[0]]["amount_100th_mnt"], *pair))
    items = []
    for left, right in ordered[:top]:
        first, second = rows.iloc[left], rows.iloc[right]
        recipient = display_name(first["recipient_canonical"], first["recipient_id"])
        lines = (
            f"Төлсөн байгууллага · {first['org_name']}",
            f"Төлсөн огноо · {first['transaction_date']}, {second['transaction_date']}",
            f"Гүйлгээний CSV мөр · {first['csv_row']}, {second['csv_row']}",
            "Хоёр мөрийн дүн, хүлээн авагч, эдийн засгийн ангилал ижил. "
            "Тушаалын дугаарын бичлэгийг ижилсүүлэхэд гүйлгээний утга таарсан.",
            "Хоёр тусдаа төлбөр, эсвэл давтан тайлагнасан бичилт эсэхийг анхан шатны баримтаар нягтална.",
        )
        if first["missing_before"] or second["missing_before"]:
            lines += ("Өмнөх сарын тайлан дутуу тул хоцорсон тайлагнал байж болно.",)
        sources = list(dict.fromkeys(url for url in (first["source_url"], second["source_url"]) if url))
        items.append(ReviewItem(f"{readable_amount(first['amount_mnt'])} · {recipient}", lines,
                                sources[0] if sources else "", tuple(sources[1:]),
                                summary=f"{first['org_name']}, {first['transaction_date']} ба {second['transaction_date']}"))
    return items, len(pairs)


def ceiling_payments(connection: sqlite3.Connection, top: int = 10) -> tuple[list[ReviewItem], str]:
    from .anomaly import ceiling_list

    rows, counts = ceiling_list(connection, top=top)
    summary = (f"{counts['rows']:,} гүйлгээнээс: хязгаараас 10%-иас бага доогуур {counts['near_ceiling']}, "
               f"7 хоногт нэг хүлээн авагчид тус бүр хязгаараас бага ч нийлээд давсан {counts['split_over_ceiling']}, "
               f"хоёулаа {counts['both']}. Доор хоёулаа таарсныг нийлбэр дүнгээр нь эрэмбэлэв.")
    return _payment_items(rows), summary
