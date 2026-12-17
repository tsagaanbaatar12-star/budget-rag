"""Figures for the web app's Overview tab: fixed SQL over the index, no LLM.

Each function returns a Table: rows for st.dataframe, notes (caveats shown under the table), sources
(Markdown links) and, where the full picture needs many technical columns, `details` (a second table
shown folded under the first). The same rules as the chat answers apply:
- amounts are summed as published; rows that may be wrong or may not be spending are counted and named
  (owner, 2026-12-09/10). For citizens the first table gives the total without the amounts that may be
  wrong (impossible amounts would make the headline read "20.5 quadrillion"), says so under the table,
  and the published total stays in `details` (owner, 2026-12-10);
- different statuses of the budget (анх баталсан / тодотгосон / төсөл / хязгаар) are separate rows;
- repeated payments count once (duplicate_of IS NULL), non-spending payments are left out and listed.
"""
from __future__ import annotations

import re
import sqlite3
from collections import Counter, defaultdict
from dataclasses import dataclass, field

from .completeness import doubtful_amounts
from .ingestion import is_financing_received, is_repayable_loan
from .sql_answers import MINISTER, NON_SPENDING_LABELS, ministry_law_by_year
from .sql_budget import _predecessor_note, _predecessors

SHILENDANS = "[Шилэн данс, маягт 1116](https://shilendans.gov.mn)"
FORM_1116_NOTE = ("Зөвхөн Шилэн дансанд тайлагнасан төлбөр: цалин болон 5 сая төгрөгөөс бага төлбөр ороогүй тул "
                  "байгууллагуудын бүх зардал биш.")
# Column names of the payment tables, in plain words (owner, 2026-12-11: "an ordinary person cannot read it")
COUNT = "Төлбөрийн тоо"
PUBLISHED = "Шилэн дансанд бичигдсэн дүн (сая ₮)"
DOUBTFUL = "Үүнээс ⚠ бичилтийн алдаа бололтой"
FINANCING = "Үүнээс хүлээн авсан санхүүжилт байж магадгүй"
LOAN = "Үүнээс буцааж төлөгдөх зээл"
WITHOUT = "Эдгээр гурвыг хассан дүн"
INTERNAL = "Үүнээс яамны байгууллагууд хооронд шилжүүлсэн"
# The budget's statuses in the order they happen (the ceiling comes before the law).
STATUS_ORDER = ("төсвийн хязгаар", "анх баталсан хууль", "тодотголын төсөл", "тодотгосон хууль")
STATUS_LABELS = {
    "төсвийн хязгаар": "Төсвийн хязгаар (батлагдсан төсөв биш)",
    "анх баталсан хууль": "Анх баталсан хууль",
    "тодотголын төсөл": "Тодотголын төсөл (батлагдаагүй)",
    "тодотгосон хууль": "Тодотгосон хууль",
}
LAW_STATUSES = ("тодотгосон хууль", "анх баталсан хууль")  # the newest law that exists is in force
IN_FORCE = " — одоо хүчинтэй"
FINAL = " — эцсийн хувилбар"  # the version in force of each year's law (a past year's law is not "now" in force)
NON_SPENDING_SHORT = {"balance_return": "Үлдэгдэл буцаалт", "own_transfer": "Данс хоорондын шилжүүлэг",
                      "revenue_transfer": "Орлого төвлөрүүлэлт"}


@dataclass
class Table:
    rows: list[dict[str, object]]
    notes: list[str] = field(default_factory=list)
    sources: list[str] = field(default_factory=list)
    details: Table | None = None  # shown folded, under its title
    title: str = ""


@dataclass
class Figure:
    """One headline number at the top of the Overview tab."""
    label: str
    value: str
    note: str
    kind: str = ""  # "budget" | "share" | "next" | "payments": a law's figure and reported payments are shown apart


def million(value_100th_mnt: int) -> float:
    """Hundredths of a tögrög -> million tögrög, rounded to 0.1 (only for display)."""
    return round(value_100th_mnt / 100 / 1_000_000, 1)


def billion(value_100th_mnt: int) -> float:
    """Hundredths of a tögrög -> billion tögrög, rounded to 0.1 (only for display)."""
    return round(value_100th_mnt / 100 / 1_000_000_000, 1)


def billion_text(value_100th_mnt: int) -> str:
    return f"{billion(value_100th_mnt):,.1f} тэрбум ₮"


def years(connection: sqlite3.Connection) -> list[int]:
    return [int(row[0]) for row in connection.execute(
        "SELECT DISTINCT substr(report_month, 1, 4) FROM transactions ORDER BY 1 DESC")]


def _budget(connection: sqlite3.Connection, year: int) -> tuple[dict[str, dict[str, sqlite3.Row]], dict]:
    """The ministry's budget facts per status and measure, and (ministry, state total) per status."""
    facts: dict[str, dict[str, sqlite3.Row]] = defaultdict(dict)
    for row in connection.execute(
        "SELECT status, measure, amount_100th_mnt, as_of, source_url FROM budget_facts "
        "WHERE fiscal_year = ? AND agency LIKE 'Соёл%сайд'", (year,)
    ):
        facts[row["status"]][row["measure"]] = row
    shares = {}
    for status, ministry, total in connection.execute(
        "SELECT m.status, m.amount_100th_mnt, t.amount_100th_mnt FROM national_budget m "
        "JOIN national_budget t ON t.fiscal_year = m.fiscal_year AND t.status = m.status AND t.article = '7' "
        "AND t.governor = '' AND t.row_no = 0 "
        "WHERE m.fiscal_year = ? AND m.article = '6.1' AND m.governor = ? AND m.item = '' AND m.level = 0",
        (year, MINISTER),
    ):
        shares[status] = (ministry, total)
    return facts, shares


def _total(measures: dict[str, sqlite3.Row]) -> sqlite3.Row | None:
    return measures.get("нийт зардал") or measures.get("нийт")


def _in_force(facts: dict[str, dict[str, sqlite3.Row]]) -> str | None:
    return next((status for status in LAW_STATUSES if _total(facts.get(status, {}))), None)


def ministry_budget(connection: sqlite3.Connection, year: int) -> Table:
    """The ministry's budget (the minister as budget governor) in every status, plus its share of the
    state budget where the law gives both figures."""
    facts, shares = _budget(connection, year)
    in_force = _in_force(facts)
    rows, sources = [], []
    for status in sorted(facts, key=lambda s: STATUS_ORDER.index(s) if s in STATUS_ORDER else len(STATUS_ORDER)):
        measures = facts[status]
        total = _total(measures)

        def amount(measure: str) -> float | None:
            return billion(measures[measure]["amount_100th_mnt"]) if measure in measures else None

        share = shares.get(status)
        rows.append({
            "Төлөв": STATUS_LABELS.get(status, status) + (IN_FORCE if status == in_force else ""),
            "Огноо": total["as_of"] if total else "",
            "Нийт (тэрбум ₮)": billion(total["amount_100th_mnt"]) if total else None,
            "Урсгал (тэрбум ₮)": amount("урсгал зардал"),
            "Хөрөнгө оруулалт (тэрбум ₮)": amount("хөрөнгө оруулалтын зардал"),
            "Улсын төсөвт эзлэх хувь": f"{share[0] / share[1] * 100:.2f}%" if share else "",
        })
        if total:
            sources.append(f"[{status} ({total['as_of']})]({total['source_url']})")
    notes = []
    if rows:
        notes.append("Төсвийн ерөнхийлөн захирагчийн (сайдын) нэгтгэсэн багц: яамны төв аппарат болон харьяа "
                     "байгууллагууд орно. Төлөв бүрийг тусад нь харуулав, нэгтгээгүй. Тэрбум төгрөгөөр, "
                     "0.1 хүртэл тоймлов. Сая төгрөгөөр нь эх сурвалжид бий.")
    if shares:
        notes.append("Эзлэх хувь = яамны дүн (хуулийн 6.1-р зүйл) / улсын төсвийн нийт зарлага (7-р зүйл).")
    return Table(rows, notes, sources)


def budget_by_year(connection: sqlite3.Connection) -> Table:
    """The ministry's budget in each year's state budget law, one row per year and version (rule 5: never
    merged); "Өмнөх оноос" compares the versions in force. Nominal amounts, no inflation adjustment."""
    from .budget_law import AMENDED, ORIGINAL

    laws = ministry_law_by_year(connection)
    rows, sources, previous = [], [], None
    for year, versions in sorted(laws.items()):
        in_force = AMENDED if AMENDED in versions else ORIGINAL
        for status in (ORIGINAL, AMENDED):
            if status not in versions:
                continue
            version, items = versions[status], versions[status]["items"]
            total = items.get("")
            change = ""
            if status == in_force and total is not None:
                if previous:
                    change = f"{(total / previous - 1) * 100:+.1f}%"
                previous = total
            rows.append({
                "Он": str(year),
                "Хууль": STATUS_LABELS.get(status, status) + (FINAL if status == in_force else ""),
                "Огноо": version["as_of"],
                "Нийт (тэрбум ₮)": billion(total) if total is not None else None,
                "Урсгал (тэрбум ₮)": billion(items["Урсгал зардал"]) if "Урсгал зардал" in items else None,
                "Хөрөнгө оруулалт (тэрбум ₮)": billion(items["Хөрөнгийн зардал"]) if "Хөрөнгийн зардал" in items else None,
                "Улсын төсөвт эзлэх хувь": f"{total / version['state'] * 100:.2f}%" if total else "",
                "Өмнөх оноос": change,
            })
        sources.append(f"[{year} оны төсвийн тухай хууль]({versions[in_force]['url']})")
    notes = []
    if rows:
        notes.append("Монгол Улсын жил бүрийн төсвийн тухай хуулийн 6.1-р зүйлийн сайдын мөр (яам болон харьяа "
                     "байгууллагууд). Нэрлэсэн дүн — үнийн өсөлтийг (инфляц) тооцоогүй. «Өмнөх оноос» нь хүчин "
                     "төгөлдөр (эцсийн) хувилбаруудыг харьцуулна.")
        without = [str(year) for year, versions in sorted(laws.items()) if ORIGINAL not in versions]
        separate = [year for year in without if _predecessors(connection, int(year), "", ORIGINAL)[1]]
        without = [year for year in without if year not in separate]
        for year in separate:
            notes.append(_predecessor_note(int(year)))
        if without:
            notes.append(f"{', '.join(without)} оны анх баталсан хуулийн текст legalinfo.mn дээр нийтлэгдээгүй тул "
                         "зөвхөн тодотгосон хуулийг харууллаа.")
    return Table(rows, notes, sources)


def _spending(connection: sqlite3.Connection, year: int | None = None) -> list[sqlite3.Row]:
    """Counted spending rows: no repeated copies, no balance returns or transfers."""
    where, params = "duplicate_of IS NULL AND non_spending = ''", []
    if year is not None:
        where += " AND report_month LIKE ?"
        params.append(f"{year}-%")
    return connection.execute(
        f"SELECT csv_row, report_month, org_id, org_name, org_group, amount_100th_mnt, econ_code, econ_name, "
        f"transaction_description, internal_transfer, source_url FROM transactions WHERE {where}",
        params,
    ).fetchall()


def _kind(row: sqlite3.Row, doubtful: dict[int, str]) -> str:
    """'doubtful' / 'financing' / 'loan' / '' — one label per row, in the same order as the chat answers."""
    if int(row["csv_row"]) in doubtful:
        return "doubtful"
    if is_financing_received(row["econ_code"], row["econ_name"]):
        return "financing"
    if is_repayable_loan(row["transaction_description"]):
        return "loan"
    return ""


class _Sums:
    """Published total of a group of rows and the parts that may be wrong or may not be spending."""

    def __init__(self) -> None:
        self.rows = 0
        self.total = 0
        self.parts = {"doubtful": 0, "financing": 0, "loan": 0}
        self.internal = 0

    def add(self, row: sqlite3.Row, kind: str) -> None:
        amount = int(row["amount_100th_mnt"])
        self.rows += 1
        self.total += amount
        if kind:
            self.parts[kind] += amount
        if row["internal_transfer"] and kind != "doubtful":
            self.internal += amount

    @property
    def without_doubtful(self) -> int:
        return self.total - self.parts["doubtful"]

    def columns(self) -> dict[str, object]:
        return {
            COUNT: self.rows,
            PUBLISHED: million(self.total),
            DOUBTFUL: million(self.parts["doubtful"]),
            FINANCING: million(self.parts["financing"]),
            LOAN: million(self.parts["loan"]),
            WITHOUT: million(self.total - sum(self.parts.values())),
        }


_PART_NOTES = (
    "⚠ Бичилтийн алдаа бололтой: дүн нь боломжгүй их (жишээ нь нэг тоог хоёр удаа залгаж бичсэн), эсвэл тухайн "
    "байгууллагын жилийн бүх төсвөөс их. Шилэн дансанд бичигдсэнээр нь нийт дүнд орсон.",
    "Хүлээн авсан санхүүжилт байж магадгүй (ангиллын код 122005): байгууллага бусдад төлсөн биш, Сангийн яамнаас "
    "авсан мөнгөө тайлагнасан байж болзошгүй.",
    "Буцааж төлөгдөх зээл: зээлдэгч эргүүлж төлөх мөнгө тул зардал биш байж болзошгүй.",
)


def _by_year(connection: sqlite3.Connection) -> tuple[dict[str, _Sums], dict[str, set[int]], dict[str, str]]:
    """Sums and payers per year, and the newest month reported in any way (an "empty" month or a
    balance return also counts)."""
    doubtful = doubtful_amounts(connection)
    sums: dict[str, _Sums] = defaultdict(_Sums)
    payers: dict[str, set[int]] = defaultdict(set)
    for row in _spending(connection):
        year = row["report_month"][:4]
        sums[year].add(row, _kind(row, doubtful))
        payers[year].add(int(row["org_id"]))
    last_month = dict(connection.execute(
        "SELECT substr(report_month, 1, 4), MAX(report_month) FROM (SELECT report_month FROM transactions "
        "UNION SELECT report_month FROM report_months WHERE status IN ('submitted', 'empty')) GROUP BY 1"))
    return sums, payers, last_month


def payments_by_year(connection: sqlite3.Connection) -> Table:
    """Per year: the reported payments without the amounts that may be wrong (first table), and the
    published total with every part that may be wrong or may not be spending (details)."""
    sums, payers, last_month = _by_year(connection)
    ordered = sorted(sums, reverse=True)
    rows = []
    for year in ordered:
        last = last_month[year]
        rows.append({"Он": year,
                     "Хугацаа": f"1–{int(last[5:])} сар" + ("" if last.endswith("-12") else " (бүтэн биш)"),
                     "Тайлагнасан төлбөр (тэрбум ₮)": billion(sums[year].without_doubtful),
                     COUNT: sums[year].rows,
                     "Байгууллагын тоо": len(payers[year])})
    notes = [FORM_1116_NOTE]
    doubtful = [f"{year} онд {billion_text(sums[year].parts['doubtful'])}" for year in ordered
                if sums[year].parts["doubtful"]]
    if doubtful:
        notes.append("⚠ Шилэн дансанд бичилтийн алдаа бололтой асар их дүн байгаа тул энд хассан: "
                     + ", ".join(doubtful) + ". Бичигдсэнээр нь доорх «Дэлгэрэнгүй»-д.")
    if any(sums[year].parts["financing"] or sums[year].parts["loan"] for year in ordered):
        notes.append("Дүнд зардал биш байж магадгүй хоёр төрлийн мөр орсон (хүлээн авсан санхүүжилт, буцааж "
                     "төлөгдөх зээл). Хэмжээг нь «Дэлгэрэнгүй»-д.")
    # The period, payment and organization counts are in the table above; the details add only the amounts.
    details = [{"Он": year, **{name: value for name, value in sums[year].columns().items() if name != COUNT},
                INTERNAL: million(sums[year].internal)}
               for year in ordered]
    detail_notes = ["Ижил төлбөр хоёр удаа бичигдсэн бол нэг удаа тоолсон. Ашиглаагүй мөнгөө буцаасан, өөрийн "
                    "данс хооронд шилжүүлсэн гүйлгээ зардал биш тул ороогүй (доорх «Зарлага биш гүйлгээ»).",
                    *_PART_NOTES,
                    "Яамны байгууллагууд хооронд шилжүүлсэн: жишээ нь яам харьяа байгууллагадаа мөнгө шилжүүлж, "
                    "тэр нь уг мөнгийг дахин зарцуулбал нэг мөнгө хоёр удаа тоологдоно."]
    return Table(rows, notes, [SHILENDANS],
                 details=Table(details, detail_notes,
                               title="Дэлгэрэнгүй: Шилэн дансанд бичигдсэнээр нь, анхаарах дүнтэй нь (сая ₮)"))


def _law_in_force(versions: dict) -> tuple[str, dict, int] | None:
    """(status, version, the ministry's total) of one year's newest budget law, as `budget_by_year` picks it."""
    return next(((status, versions[status], versions[status]["items"][""]) for status in LAW_STATUSES
                 if status in versions and versions[status]["items"].get("")), None)


def key_figures(connection: sqlite3.Connection, budget_year: int = 2026) -> list[Figure]:
    """Headline numbers: the budget in force, its share of the state budget, the next year's budget once its law
    is enacted, and the newest full year of reported payments (without the amounts that may be wrong)."""
    figures = []
    facts, shares = _budget(connection, budget_year)
    in_force = _in_force(facts)
    if in_force:
        total = _total(facts[in_force])
        others = [f"{status[:1].upper()}{status[1:]}: {billion_text(_total(facts[status])['amount_100th_mnt'])}"
                  for status in LAW_STATUSES if status != in_force and _total(facts.get(status, {}))]
        figures.append(Figure(f"Яамны {budget_year} оны төсөв", billion_text(total["amount_100th_mnt"]),
                              ". ".join([f"{in_force}, {total['as_of']}", *others]), "budget"))
        if in_force in shares:
            ministry, state = shares[in_force]
            figures.append(Figure(f"{budget_year} оны улсын төсөвт эзлэх хувь", f"{ministry / state * 100:.2f}%",
                                  f"улсын төсвийн нийт зарлага {billion_text(state)} ({in_force})", "share"))
    laws = ministry_law_by_year(connection)
    current, following = (_law_in_force(laws.get(year, {})) for year in (budget_year, budget_year + 1))
    if following:
        status, version, amount = following
        note = f"{status}, {version['as_of']}"
        if current:
            change = (amount / current[2] - 1) * 100
            note += (f". {budget_year} оны {current[0].replace('хууль', 'хуулийн')} дүнгээс {abs(change):.1f} хувиар "
                     + ("их" if change >= 0 else "бага"))
        figures.append(Figure(f"Яамны {budget_year + 1} оны төсөв", billion_text(amount), note, "next"))
    sums, _, last_month = _by_year(connection)
    full = [year for year in sorted(sums, reverse=True) if last_month[year].endswith("-12")]
    if full:
        year = full[0]
        note = "Шилэн данс: цалин болон 5 саяас бага төлбөр ороогүй"
        if sums[year].parts["doubtful"]:
            note += ". ⚠ Бичилтийн алдаа бололтой дүнг хассан"
        figures.append(Figure(f"{year} онд тайлагнасан төлбөр", billion_text(sums[year].without_doubtful), note,
                              "payments"))
    return figures


def payments_by_payer(connection: sqlite3.Connection, year: int) -> Table:
    doubtful = doubtful_amounts(connection)
    sums: dict[int, _Sums] = defaultdict(_Sums)
    names: dict[int, tuple[str, str, str]] = {}
    for row in _spending(connection, year):
        org = int(row["org_id"])
        sums[org].add(row, _kind(row, doubtful))
        if org not in names:
            names[org] = (row["org_name"], row["org_group"], row["source_url"])
    rows = [{"Төлсөн байгууллага": names[org][0], "Бүлэг": names[org][1], **sums[org].columns(),
             "Шилэн данс": names[org][2]}
            for org in sorted(sums, key=lambda org: sums[org].total, reverse=True)]
    notes = [FORM_1116_NOTE, *_PART_NOTES[:1], "«Шилэн данс» багана: тэр байгууллагын тайлангийн нэг сар."]
    return Table(rows, notes, [SHILENDANS])


_SIX_DIGITS = re.compile(r"\d{6}")
_NOT_A_NAME = re.compile(r"[\d\s/.,-]*")


def econ_key(code: str | None, name: str | None) -> str:
    """The 6-digit economic code of a payment. Shilendans sometimes has it in the name column
    (code '70702', name '210801') or at the end of an account path ('71702/80101/0000/210801')."""
    code, name = (code or "").strip(), (name or "").strip()
    if _SIX_DIGITS.fullmatch(code):
        return code
    if _SIX_DIGITS.fullmatch(name):
        return name
    tail = code.rsplit("/", 1)[-1]
    if "/" in code and _SIX_DIGITS.fullmatch(tail):
        return tail
    return code


# Shilendans' short forms in economic code names. The full form is the same code's name in form 1590
# (210801 "…АҮТХураамж" = "…ажил үйлчилгээний төлбөр хураамж", 213205 "тэт, урам", 213209 "шаг урам").
_ABBREVIATIONS = (
    ("АҮТХураамж", "ажил үйлчилгээний төлбөр хураамж"),
    ("АҮТХ", "ажил үйлчилгээний төлбөр хураамж"),
    ("тэт, урам", "тэтгэмж, урамшуулал"),
    ("шаг урам", "шагнал урамшуулал"),
    ("буц-т", "буцаалт"),
)


CUT_LENGTH = 29  # form 1116 names are cut at 30 letters, sometimes at 29 after a trailing space


def _name_counts(pairs) -> dict[str, Counter]:
    counts: dict[str, Counter] = defaultdict(Counter)
    for code, name in pairs:
        name = (name or "").strip()
        if not _NOT_A_NAME.fullmatch(name):
            counts[code][name] += 1
    return counts


def readable_name(name: str, variants: Counter) -> str:
    """A name cut off in the middle of a word ("…бусад зарда", "…үзүүлэх дэмжлэ") is completed from a
    longer spelling of the same code; Shilendans' short forms are written out. Only long names are
    completed: Shilendans cuts names at 30 letters, and a short name ("Түрээс") is a whole word."""
    longer = [(count, variant) for variant, count in variants.items()
              if len(name) >= CUT_LENGTH and len(variant) > len(name) and variant.startswith(name)
              and variant[len(name)].isalpha()]
    if longer:
        name = max(longer)[1]
    for short, full in _ABBREVIATIONS:
        name = name.replace(short, full)
    return name


def econ_names(connection: sqlite3.Connection) -> dict[str, str]:
    """A name per economic code: the most frequent one in form 1590's detail lines (full, official
    wording), else the most frequent one in the payments (often cut short, e.g. "…бусад зарда"),
    completed and with short forms written out (readable_name)."""
    published = _name_counts((econ_key(code, name), name) for code, name in
                             connection.execute("SELECT econ_code, econ_name FROM transactions"))
    official = _name_counts(connection.execute(
        "SELECT econ_code, econ_name FROM budget_execution WHERE is_detail = 1"))
    names = {}
    for code in set(published) | set(official):
        chosen = (official.get(code) or published[code]).most_common(1)[0][0]
        names[code] = readable_name(chosen, official.get(code, Counter()) + published.get(code, Counter()))
    return names


def payments_by_category(connection: sqlite3.Connection, year: int, top: int = 15) -> Table:
    """Spending by economic classification code (what the money was for)."""
    doubtful = doubtful_amounts(connection)
    names = econ_names(connection)
    sums: dict[str, _Sums] = defaultdict(_Sums)
    for row in _spending(connection, year):
        sums[econ_key(row["econ_code"], row["econ_name"])].add(row, _kind(row, doubtful))
    ordered = sorted(sums, key=lambda code: sums[code].total, reverse=True)
    rows, seen = [], set()
    for code in ordered[:top]:
        if not code:  # rows without a code carry many different names; none of them names the group
            name = "(код бичээгүй)"
        else:
            # 5-digit codes such as 71701 are not economic codes; the name column holds another number
            name = names.get(code) or f"Эдийн засгийн ангилал бичээгүй ({code} гэж бичсэн)"
        if name in seen:  # two codes under one name would become one bar in the chart
            name = f"{name} ({code})"
        seen.add(name)
        rows.append({"Ангиллын код": code or "(бичээгүй)", "Зориулалт": name, **sums[code].columns()})
    notes = [FORM_1116_NOTE,
             "Эдийн засгийн ангиллын 6 оронтой кодоор (мөнгийг юунд зарцуулсан). Шилэн дансанд код заримдаа нэрийн "
             "баганад бичигдсэн тул тэдгээрийг кодоор нь нэгтгэв. Нэр нь маягт 1590-ийн (төсвийн гүйцэтгэл) нэр, "
             "байхгүй бол төлбөрт хамгийн олон бичигдсэн нэр."]
    if any("нэр данс зөрүү" in str(row["Зориулалт"]).lower() for row in rows):
        notes.append("«Нэр данс зөрүү»: хүлээн авагчийн нэр, данс зөрсөн гүйлгээ — илгээгчид буцаасан эсвэл зөв "
                     "дансанд шилжүүлсэн мөнгө байж болзошгүй. Шилэн дансанд нийтэлснээр нь зарлагад тоолов.")
    if len(ordered) > top:
        notes.append(f"Эхний {top} ангиллыг харуулав (нийт {len(ordered)}).")
    return Table(rows, notes, [SHILENDANS])


REPORT_STATUS_LABELS = {
    "submitted": "Тайлан ирүүлсэн",
    "empty": "«5 саяас дээш төлбөр байхгүй» гэж ирүүлсэн",
    "missing": "Тайлан ирүүлээгүй",
    "no_form": "Төлбөрийн тайлан (маягт 1116) огт нийтлээгүй",
}


def report_status(connection: sqlite3.Connection, year: int) -> Table:
    """How many organization-months were reported, and which organizations have gaps."""
    counts = dict(connection.execute(
        "SELECT status, COUNT(*) FROM report_months WHERE report_month LIKE ? GROUP BY status", (f"{year}-%",)))
    rows = [{"Төлөв": label, "Сарын тайлан": counts.get(status, 0)} for status, label in REPORT_STATUS_LABELS.items()]
    gaps: dict[str, dict[str, list[str]]] = defaultdict(lambda: defaultdict(list))
    for name, month, status in connection.execute(
        "SELECT COALESCE(o.org_name, r.org_id), r.report_month, r.status FROM report_months r "
        "LEFT JOIN organizations o ON o.org_id = r.org_id "
        "WHERE r.report_month LIKE ? AND r.status IN ('missing', 'no_form') ORDER BY 1, 2", (f"{year}-%",)
    ):
        gaps[str(name)][status].append(month[5:])
    notes = ["Нэг байгууллагын нэг сарын тайлан = 1."]
    missing = [f"{name} ({', '.join(months['missing'])}-р сар)" for name, months in gaps.items() if months["missing"]]
    if missing:
        notes.append(f"{REPORT_STATUS_LABELS['missing']}: " + ", ".join(missing) + ".")
    no_form = [name for name, months in gaps.items() if months["no_form"]]
    if no_form:
        notes.append(f"{REPORT_STATUS_LABELS['no_form']}: " + ", ".join(no_form) + ".")
    return Table(rows, notes, [SHILENDANS])


def _explanation(kind: str) -> str:
    """The part in brackets of NON_SPENDING_LABELS: what the kind means."""
    match = re.search(r"\((.*)\)$", NON_SPENDING_LABELS.get(kind, ""))
    return match.group(1) if match else ""


def non_spending(connection: sqlite3.Connection, year: int) -> Table:
    """Balance returns, own-account transfers and revenue transfers: not counted as spending.
    One row per kind; one row per kind and organization in `details`."""
    detail_rows = connection.execute(
        "SELECT non_spending, org_name, COUNT(*), SUM(amount_100th_mnt) FROM transactions "
        "WHERE non_spending != '' AND duplicate_of IS NULL AND report_month LIKE ? "
        "GROUP BY non_spending, org_name ORDER BY non_spending, SUM(amount_100th_mnt) DESC", (f"{year}-%",)
    ).fetchall()
    kinds: dict[str, list[int]] = defaultdict(lambda: [0, 0, 0])  # organizations, payments, amount
    for kind, _, n, total in detail_rows:
        kinds[kind][0] += 1
        kinds[kind][1] += n
        kinds[kind][2] += total
    rows = [{"Төрөл": NON_SPENDING_SHORT.get(kind, kind), "Байгууллага": orgs, "Гүйлгээ": n,
             "Дүн (сая ₮)": million(total)} for kind, (orgs, n, total) in kinds.items()]
    notes = ["Эдгээр нь зарлага биш тул дээрх нийлбэрт ороогүй."]
    notes += [f"«{NON_SPENDING_SHORT.get(kind, kind)}»: {_explanation(kind)}." for kind in kinds if _explanation(kind)]
    details = Table([{"Төрөл": NON_SPENDING_SHORT.get(kind, kind), "Байгууллага": name, "Гүйлгээ": n,
                      "Дүн (сая ₮)": million(total)} for kind, name, n, total in detail_rows],
                    title="Байгууллага бүрээр")
    return Table(rows, notes, [SHILENDANS], details=details if detail_rows else None)
