"""Consolidated budget revenue by type (national_revenue.py -> national_revenue -> national answer).

The NSO table below imitates the json-stat2 answer of data.1212.mn for DT_NSO_0800_002V1: the
categories in the NSO's flat order (with empty "УРСГАЛ ОРЛОГО" and a label with leading spaces),
year-to-date values per month, million MNT. No network: collect() gets a fake http function.
"""
import json

import pytest

from budget_rag import budget_law, ingestion, national_revenue
from budget_rag.db import connect
from budget_rag.national_revenue import FIRST_YEAR, TABLE_ID, TREE, collect, parse_text
from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql
from test_national_budget import URL, law_page

LABELS = {code: label for code, (label, _) in TREE.items()}
LABELS["5"] = "УРСГАЛ ОРЛОГО"  # in the NSO table, always empty
LABELS["15"] = "     Дотоодын бараа, үйлчилгээний албан татвар"  # the NSO indents this one

# month -> code -> million MNT. 2026-10: the tax types add up to 880 of 900 (20 not broken down).
TABLE = {
    "2026-10": {"0": 1100.0, "1": 100.0, "4": 1000.0, "6": 900.0, "7": 400.0, "8": 300.0, "9": 100.0,
                "11": 150.0, "14": 300.0, "15": 150.0, "16": 200.0, "17": -50.0, "33": 30.0,
                "48": 100.0, "49": 100.0},
    "2025-12": {"0": 980.0, "4": 980.0, "6": 880.0, "7": 380.0, "8": 280.0, "9": 100.0, "11": 150.0,
                "14": 320.0, "15": 160.0, "16": 200.0, "17": -40.0, "33": 30.0, "48": 100.0, "49": 100.0},
    "2025-06": {"0": 400.0, "4": 400.0, "6": 400.0, "7": 400.0, "8": 400.0},
}


def nso_json(table: dict[str, dict[str, float]] = TABLE, labels: dict[str, str] = LABELS,
             measure: str = "Өссөн дүн") -> str:
    codes = sorted(labels, key=int)
    months = list(table)
    return json.dumps({
        "version": "2.0", "class": "dataset", "updated": "2026-11-13T03:00:00Z",
        "id": ["Үзүүлэлт", "Ангилал", "Он"], "size": [1, len(codes), len(months)],
        "dimension": {
            "Үзүүлэлт": {"category": {"index": {"1": 0}, "label": {"1": measure}}},
            "Ангилал": {"category": {"index": {c: i for i, c in enumerate(codes)}, "label": labels}},
            "Он": {"category": {"index": {str(i): i for i in range(len(months))},
                                "label": {str(i): month for i, month in enumerate(months)}}},
        },
        "extension": {"px": {"tableid": TABLE_ID}},
        "value": [table[month].get(code) for code in codes for month in months],
    }, ensure_ascii=False)


@pytest.fixture
def national(tmp_path, monkeypatch):
    """Law page + NSO table (either may be left out) -> open connection with both tables loaded."""

    def _load(*, law: bool = True, revenue: str | None = None):
        page = tmp_path / "law.html"
        if law:
            page.write_text(law_page(), encoding="utf-8")
        monkeypatch.setattr(budget_law, "BUDGET_LAWS", {2026: (page, URL)})
        saved = tmp_path / "nso.json"
        saved.write_text(revenue or nso_json(), encoding="utf-8")
        monkeypatch.setattr(national_revenue, "SAVED_FILE", saved)
        connection = connect(tmp_path / "index.sqlite3", rebuild_if_outdated=True)
        with connection:
            ingestion._load_national_budget(connection)
            ingestion._load_national_revenue(connection)
        return connection

    return _load


def ask(connection, question: str):
    route = route_question(question)
    assert route.dataset == "national", route
    return answer_sql(connection, "national", question)


# --- reading the NSO table ---

def test_rows_get_their_parent_and_level_and_empty_cells_are_skipped():
    rows = {(r.period, r.code): r for r in parse_text(nso_json())}
    vat_part = rows[("2026-10", "15")]
    assert (vat_part.item, vat_part.parent_code, vat_part.level) == (
        "Дотоодын бараа, үйлчилгээний албан татвар", "14", 4)
    assert rows[("2026-10", "6")].level == 2 and rows[("2026-10", "0")].parent_code == ""
    assert not any(code == "5" for _, code in rows)  # "УРСГАЛ ОРЛОГО" has no value
    assert str(rows[("2026-10", "17")].amount_million) == "-50.0"


def test_a_changed_category_order_stops_the_parse():
    labels = dict(LABELS, **{"8": LABELS["9"], "9": LABELS["8"]})
    with pytest.raises(ValueError, match="ангилал өөрчлөгдсөн"):
        parse_text(nso_json(labels=labels))


def test_a_new_category_with_a_value_stops_the_parse():
    labels = dict(LABELS, **{"52": "Шинэ татвар"})
    table = {month: dict(values, **{"52": 1.0}) for month, values in TABLE.items()}
    with pytest.raises(ValueError, match="шинэ ангилал"):
        parse_text(nso_json(table, labels))


def test_collect_asks_for_year_to_date_since_the_first_year_and_keeps_a_good_file(tmp_path):
    meta = {"variables": [
        {"code": "Үзүүлэлт", "values": ["0", "1"], "valueTexts": ["Тухайн сар", "Өссөн дүн"]},
        {"code": "Ангилал", "values": ["0"], "valueTexts": ["Нийт орлого ба тусламжийн дүн"]},
        {"code": "Он", "values": ["0", "1", "2"], "valueTexts": ["2026-10", f"{FIRST_YEAR}-01", "2022-12"]},
    ]}
    sent: list[dict] = []

    def http(url: str, body: bytes | None) -> str:
        if body is None:
            return json.dumps(meta)
        sent.append(json.loads(body))
        return nso_json()

    path = collect(tmp_path / "nso.json", http)
    selections = {part["code"]: part["selection"]["values"] for part in sent[0]["query"]}
    assert selections == {"Үзүүлэлт": ["1"], "Он": ["0", "1"]}
    assert path.read_text(encoding="utf-8") == nso_json()

    with pytest.raises(ValueError):  # a changed table must not replace the saved one
        collect(path, lambda url, body: json.dumps(meta) if body is None else nso_json(measure="Тухайн сар"))
    assert path.read_text(encoding="utf-8") == nso_json()


# --- answers ---

def test_main_revenue_sources_show_tax_types_apart_from_the_law(national):
    result = ask(national(), "Монгол улсын төсвийн гол бүрдүүлэгчид хэн бэ?")
    text = result.text
    assert "Сангийн сайд" in text  # the law's collecting agencies stay
    assert "Орлого төрлөөр — нэгдсэн төсвийн гүйцэтгэл, 2026 оны 1–10 сар" in text
    assert "үүнээс тэнцвэржүүлсэн орлогод ороогүй: Ирээдүйн өв сан 100.0 сая төгрөг" in text
    assert "татварын орлого 900.0 сая төгрөг (90.00%)" in text
    lines = text.splitlines()
    first = lines.index("Татварын орлого 900.0 сая төгрөг — төрлөөр, татварын орлогод эзлэх хувиар:")
    assert lines[first + 1] == ("1. Орлогын албан татвар — 400.0 сая төгрөг (44.44%): Аж ахуйн нэгжийн орлогын "
                                "албан татвар 300.0 сая төгрөг; Хувь хүний орлогын албан татвар 100.0 сая төгрөг")
    assert lines[first + 2].startswith("2. Нэмэгдсэн өртгийн албан татвар — 300.0 сая төгрөг (33.33%): "
                                       "Дотоодын бараа, үйлчилгээний албан татвар 150.0")
    assert "НӨАТ-ын буцаан олголт -50.0 сая төгрөг" in lines[first + 2]
    caveats = " ".join(result.caveats)
    assert "татварын орлого (900.0 сая төгрөг) нэрлэсэн хэсгүүдийнхээ нийлбэрээс 20.0 сая төгрөгөөр их" in caveats
    assert "хоёрыг нэмж" in caveats and "жилийн эцсийн дүн биш" in caveats
    assert "төлөвлөгөө (батлагдсан / тодотгосон) одоогийн санд алга" in caveats
    assert "татварын төрлөөрх задаргаа" not in caveats
    assert any(TABLE_ID in source and "2026-10" in source for source in result.source_lines)


def test_year_without_a_law_still_gets_revenue_by_type_from_its_last_month(national):
    result = ask(national(), "2025 онд татварын орлого хэд байсан бэ?")
    assert result.text.startswith("2025 оны улсын төсвийн хуулийн мэдээлэл одоогийн санд алга. Санд 2026 оных бий.")
    assert "2025 оны 1–12 сар" in result.text and "2025-06" not in " ".join(result.source_lines)
    caveats = " ".join(result.caveats)
    assert "жилийн эцсийн дүн биш" not in caveats and "нийлбэрээс" not in caveats  # this year adds up


@pytest.mark.parametrize("question", ["2025 онд НӨАТ-аас хэдэн төгрөг орсон бэ?", "НӨАТ-аас хэд орсон бэ?"])
def test_a_tax_named_without_the_word_tax_gets_the_revenue_block(national, question):
    result = ask(national(), question)
    assert "2. Нэмэгдсэн өртгийн албан татвар — " in result.text


def test_year_with_neither_law_nor_revenue_says_so(national):
    result = ask(national(law=False), "2023 онд НӨАТ-аас хэдэн төгрөг орсон бэ?")
    assert result.text == "Улсын төсвийн хуулийн мэдээлэл одоогийн санд алга."


@pytest.mark.parametrize("question", [
    "2026 онд НӨАТ-аас хэдэн төгрөг орсон бэ?",
    "Ашигт малтмалын нөөц ашигласны төлбөрөөс хэд орсон бэ?",  # "төлбөр" is not a payment here
    "ААНОАТ-ын орлого хэд вэ?",
])
def test_tax_type_questions_go_to_the_national_answer(question):
    assert route_question(question).dataset == "national"


def test_tax_term_definitions_and_ministry_payments_keep_their_routes():
    assert route_question("НӨАТ гэж юу вэ?").kind == "rag"
    assert route_question("Яам 2024 онд хэдэн төгрөг төлсөн бэ?").dataset == "transactions"
