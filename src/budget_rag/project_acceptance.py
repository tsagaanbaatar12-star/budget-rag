"""Which buildings a state commission found ready for use ("… барилга дууссан уу?", "2025 онд ямар барилга
ашиглалтад орсон бэ?").

`project_acceptance.json` holds the commission conclusions the ministry publishes (mocsty.gov.mn/news/tender-comis).
They are scans, so a person read each one and wrote down its date, number, contractor and decision. Names, phones and
signatures of people are left out.

A conclusion carries no project code (УТ…). `link` says how it was tied to a row of the investment annexes:
- "name_and_place": the same kind of building in the same soum or district; the answer says so,
- "unverified": a likely row only, so no project code is given.
A conclusion is accepted work. It says nothing about money paid; the annex's amount is a plan and is shown apart.

"Ховд аймгийн театрын барилга хэзээ дуусах вэ?" with no conclusion: the answer says the completion is not in the
database and gives the annex's planned years, named as a plan.
"""
from __future__ import annotations

import json
import re
import sqlite3
from functools import lru_cache
from pathlib import Path

from .annex_choice import annex_name, annexes_asked
from .sql_common import SqlResult, _readable
from .sql_investments import _NATURAL_HISTORY, _source as _annex_source, place_named

MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"
RECORDS = Path(__file__).with_name("project_acceptance.json")
LIST_URL = "https://mocsty.gov.mn/news/tender-comis"
NEWS_URL = "https://mocsty.gov.mn/news/11253"
LIST_SOURCE = f"[Соёл, спорт, аялал жуулчлал, залуучуудын яам, улсын комиссын дүгнэлтүүд]({LIST_URL})"
NEWS_SOURCE = f"[Соёл, спорт, аялал жуулчлал, залуучуудын яам, 2026-11-25-ны мэдээ]({NEWS_URL})"

_YEAR = re.compile(r"\b(20\d{2})\b")
_DONE = re.compile(r"ашиглалт(?:ад|анд)\s+(?:ор|өг)|дууссан|дуусгасан|баригдаж\s+дуус|улсын\s+комисс|хүлээ(?:ж|н)\s+ав|"
                   r"хүлээлгэн\s+өг", re.I)
_OBJECT = re.compile(r"барил|төсөл|төсл|соёлын\s+төв|театр|\bзаал|цогцолбор|номын\s+сан|ордон|ордн|талбай|бассейн|"
                     r"отоглох|шугам|засвар|объект", re.I)
_WHICH = re.compile(r"(?:ямар|аль|хэдэн|хичнээн)\s+(?:\S+\s+){0,3}?(?:барил|төсөл|төсл|объект|соёлын\s+төв|театр|заал)", re.I)
_END = re.compile(r"хэзээ\s+(?:\S+\s+){0,2}?(?:дуус|ашиглалт|баригдаж)|(?:дуусах|ашиглалтад\s+орох)\s+(?:хугацаа|он)\b|"
                  r"дууссан\s+(?:уу|юу)|ашиглалтад\s+орсон\s+уу|баригдаж\s+дууссан", re.I)
# The ministry's own kinds of buildings: (asked for, how the annex names it). "Нисэх буудал", "метро" are not here.
_KINDS = ((r"театр", r"театр"), (r"музей", r"музей"), (r"номын\s+сан", r"номын\s+сан"),
          (r"соёлын\s+төв", r"соёлын\s+төв|соёл,\s+спортын\s+төв"), (r"\bзаал", r"заал"),
          (r"спортын?\s+(?:цогцолбор|ордон|ордн|төв)", r"спорт"))
_OTHER = re.compile(r"яагаад|шалтгаан|зарцуул|гэрээний\s+дүн|аудит", re.I)


@lru_cache(maxsize=1)
def load_records() -> tuple[dict, ...]:
    return tuple(json.loads(RECORDS.read_text(encoding="utf-8")))


def _matches(question: str) -> list[dict]:
    text = " ".join(question.casefold().split())
    place = place_named(question)
    # "ордон" and "театр" lose a vowel in their other forms: "ордны", "театрын".
    return [record for record in load_records()
            if all(re.search(rf"\b{re.escape(stem).replace('ордон', 'орд(?:он|н)')}", text) for stem in record["ask"])
            and (not place or record["place"] == place or place.casefold() in record["soum"].casefold())]


def is_acceptance_question(question: str) -> bool:
    if not (_DONE.search(question) and _OBJECT.search(question)) or _OTHER.search(question):
        return False
    return bool(_matches(question) or _is_list(question))


def is_completion_question(question: str) -> bool:
    """When one of the ministry's buildings in a named place will be, or was, finished. A commission's conclusion is
    looked for first (`is_acceptance_question`)."""
    if (not _END.search(question) or _OTHER.search(question)
            or re.search(r"төгрөг|өртөг|өртг|санхүүжилт|нийт\b", question, re.I)):  # the project template has the cost
        return False
    return bool(_NATURAL_HISTORY.search(question)
                or place_named(question) and any(re.search(asked, question, re.I) for asked, _ in _KINDS))


def completion_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    """No conclusion is held: say so, and give the years the newest annexes plan for that building."""
    text = question.casefold()
    annexes = annexes_asked(connection, question, years={int(year) for year in _YEAR.findall(question)})
    rows = [row for row in connection.execute("SELECT * FROM investments WHERE record_type = 'project' "
                                              "AND source_page IS NOT NULL ORDER BY fiscal_year, csv_row")
            if (row["fiscal_year"], row["budget_status"]) in annexes]
    if _NATURAL_HISTORY.search(question):
        rows = [row for row in rows if re.search(r"байгалийн\s+түүхийн\s+музей", row["project_name"], re.I)]
    else:
        place = place_named(question)
        kinds = [named for asked, named in _KINDS if re.search(asked, question, re.I)]
        rows = [row for row in rows if row["province_or_city"].strip() == place
                and any(re.search(kind, row["project_name"], re.I) for kind in kinds)]
        in_soum = [row for row in rows if (soum := (row["soum_or_district"] or "").split(",")[0].split(" ")[0].casefold())
                   and soum != (place or "").casefold() and re.search(rf"\b{re.escape(soum)}", text)]
        if re.search(r"\bсум", text) or in_soum:
            rows = in_soum
    missing = f"{MISSING}: улсын комиссын дүгнэлт олдсонгүй."
    if not rows:
        return SqlResult(missing, (LIST_SOURCE,))
    lines = []
    for code in dict.fromkeys(row["project_id"] for row in rows):
        same = [row for row in rows if row["project_id"] == code]
        newest = same[-1]
        years = (f"**{newest['start_year']}–{newest['end_year']} онд** хэрэгжүүлэхээр төлөвлөсөн"
                 if newest["start_year"] and newest["end_year"] else "хэрэгжих хугацааг хавсралтад бичээгүй")
        funding = ", ".join(f"{row['fiscal_year']} онд {_readable(row['annual_funding_100th_mnt'])}" for row in same)
        lines.append(f"- {newest['project_name']} ({', '.join(filter(None, (newest['province_or_city'].strip(), newest['soum_or_district'])))}"
                     f", {code}): {years}. Санхүүжилтийн төлөвлөгөө: {funding}.")
    used = dict.fromkeys((row["fiscal_year"], row["budget_status"]) for row in rows)
    note = ("Энэ нь хөрөнгө оруулалтын хавсралтын төлөвлөгөө (" + ", ".join(annex_name(*annex) for annex in used)
            + "). Ажил үнэхээр дууссан эсэхийг харуулахгүй.")
    sources = tuple(dict.fromkeys(source for annex in used for source in _annex_source(
        [row for row in rows if (row["fiscal_year"], row["budget_status"]) == annex])))
    head = missing + " Хавсралтад төлөвлөсөн нь:\n\n"
    return SqlResult(head + "\n".join(lines) + "\n\n" + note, (*sources, LIST_SOURCE))


def _is_list(question: str) -> bool:
    return bool(_WHICH.search(question) and re.search(r"орсон|орсныг|дууссан|хүлээ", question, re.I)
                and not re.search(r"улсын\s+хэмжээ|сургууль|цэцэрлэг|эмнэлэг|\bзам", question, re.I))


def _where(record: dict) -> str:
    place = record["place"] if record["place"] == "Улаанбаатар" else f"{record['place']} аймаг"
    return ", ".join(filter(None, (place, record["soum"])))


def _source(record: dict) -> str:
    number = f", дугаар {record['number']}" if record["number"] else ""
    return (f"[Улсын комиссын дүгнэлт{number}, {record['date']}, {record['page']}-р хуудас]"
            f"({record['url']}#page={record['page']})")


def _plan_lines(connection: sqlite3.Connection, record: dict) -> list[str]:
    lines = []
    for code in record["project_ids"]:
        rows = connection.execute(
            "SELECT * FROM investments WHERE project_id = ? AND source_page IS NOT NULL "
            "ORDER BY fiscal_year, csv_row", (code,)).fetchall()
        lines += [f"- {row['fiscal_year']} оны {row['budget_status']}, {code}: тухайн жилд "
                  f"{_readable(row['annual_funding_100th_mnt'])} төлөвлөсөн, х. {row['source_page']}" for row in rows]
    return lines


def _one(record: dict) -> str:
    facts = [f"гүйцэтгэгч {record['contractor']}" if record["contractor"] else "",
             f"дугаар {record['number']}" if record["number"] else "",
             f"хүчин чадал {record['capacity']}" if record["capacity"] else ""]
    facts = ", ".join(filter(None, facts))
    text = (f"**{record['project_name']}** ({_where(record)}). Улсын комисс **{record['date']}**-ний өдрийн "
            f"дүгнэлтээр {record['decision']}" + (f" ({facts})." if facts else "."))
    if record.get("scope"):
        text += f" Хамрах хүрээ: {record['scope']}."
    if record.get("note"):
        text += f" Тэмдэглэл: {record['note']}."
    return text


def acceptance_answer(connection: sqlite3.Connection, question: str) -> SqlResult:
    found = _matches(question)
    if found:
        return _building_answer(connection, found)
    if is_completion_question(question):
        return completion_answer(connection, question)
    return _list_answer(question)


def _building_answer(connection: sqlite3.Connection, found: list[dict]) -> SqlResult:
    short = "\n\n".join(map(_one, found))
    if any(record["link"] == "name_and_place" and record["project_ids"] for record in found):
        short += ("\n\nДүгнэлтэд төслийн код бичээгүй тул хөрөнгө оруулалтын хавсралтын төсөлтэй нэр, байршлаар нь "
                  "тааруулсан.")
    plans = [line for record in found for line in _plan_lines(connection, record)]
    text = short + "\n\nДүгнэлт нь ажлыг хүлээн авсныг харуулна. Хэдэн төгрөг төлснийг заадаггүй."
    if plans:
        text += "\n\nХавсралтад төлөвлөсөн санхүүжилт (бодит зарцуулалт биш):\n" + "\n".join(plans)
    if any(record.get("contract_mnt") for record in found):
        text += "\n\nГэрээ: " + ", ".join(
            f"{record['contract']}, гэрээний дүн {_readable(record['contract_mnt'] * 100)} "
            f"(гүйцэтгэгчийн албан бичиг, {record['contract_page']}-р хуудас)"
            for record in found if record.get("contract_mnt")) + "."
    return SqlResult(text, tuple(map(_source, found)), summary=short)


def _list_answer(question: str) -> SqlResult:
    years = set(_YEAR.findall(question))
    place = place_named(question)
    records = sorted((record for record in load_records() if (not years or record["date"][:4] in years)
                      and (not place or record["place"] == place)),
                     key=lambda record: record["date"])
    news = ("Яамны 2026-11-25-ны мэдээгээр 2026 онд улсын төсвөөр 78 төсөл хэрэгжиж, 27 ажилд улсын комисс ажилласан. "
            "12 дугаар сард багтаан 23 төслийг ашиглалтад оруулахаар төлөвлөсөн гэжээ. Төслүүдийг нэрээр нь "
            "жагсаагаагүй.") if "2026" in years and not place else ""
    if not records:
        return SqlResult(f"{MISSING}." + (f"\n\n{news}" if news else ""), (NEWS_SOURCE,) if news else (LIST_SOURCE,))
    when = f"{', '.join(sorted(years))} онд" if years else "2023–2025 онд"
    if place:
        when += f" {place}" + ("т" if place == "Улаанбаатар" else " аймагт")
    items = [f"- {record['project_name']} ({_where(record)}): {record['date']}"
             + (f", {record['scope']}" if record.get("scope") else "") for record in records]
    note = ("Энэ нь яамны нийтэлсэн дүгнэлтүүдийн жагсаалт. Ашиглалтад орсон бүх барилгыг багтаасан гэж үзэхгүй.")
    head = f"{when} улсын комиссын дүгнэлт гарсан **{len(records)}** ажил яамны хуудсанд нийтлэгдсэн."
    short = "\n\n".join(filter(None, (head + "\n\n" + "\n".join(items[:10])
                                      + (f"\n- болон {len(items) - 10} ажил (дэлгэрэнгүйд)" if len(items) > 10 else ""),
                                      note, news)))
    text = "\n\n".join(filter(None, (head + "\n\n" + "\n\n".join(map(_one, records)), note, news)))
    return SqlResult(text, (LIST_SOURCE, *((NEWS_SOURCE,) if news else ()), *map(_source, records)), summary=short)
