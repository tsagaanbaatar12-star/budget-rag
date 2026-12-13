import pytest

from budget_rag.legal_corpus import law_sections, main_lines, policy_sections, source_hint
from budget_rag.routing import route_question


def test_main_tab_preserves_nested_text_and_skips_repealed_provisions():
    page = """<div id="bordered-tab1">
    <p>6 дугаар зүйл.Шилэн дансны мэдээлэл</p>
    <p>6.4.5.цалингийн <strong>зардлаас бусад</strong> мөнгөн гүйлгээ;</p>
    <p><strike>6.4.6.хүчингүй заалт</strike></p>
    </div><div id="bordered-tab2"><p>6.4.7.хуучин хувилбар</p></div>"""
    assert law_sections(main_lines(page), (6,)) == [
        ("6.4.5 · Шилэн дансны мэдээлэл", "6.4.5.цалингийн зардлаас бусад мөнгөн гүйлгээ;"),
    ]
    with pytest.raises(ValueError, match=r"\[7\]"):
        law_sections(main_lines(page), (7,))


def test_policy_section_keeps_exact_clause_number():
    assert policy_sections(["3.3.6.14.Соёлын эрхийн бичиг.", "3.3.7.1.Бусад чиглэл."],
                           "government", ("3.3.6",)) == [
        ("3.3.6.14", "3.3.6.14.Соёлын эрхийн бичиг."),
    ]


def test_policy_routing_preserves_queries_about_audit_and_annual_budget():
    assert source_hint("Шилэн дансны тухай хуулийн хэрэгжилтэд хийсэн дотоод аудит юу илрүүлсэн бэ?") is None
    assert source_hint("Монгол Улсын 2026 оны төсвийн тухай хуулийн 6 дугаар зүйл") is None
    question = "Засгийн газрын 2024-2028 оны хөтөлбөрт Соёлын эрхийн бичгийн талаар юу туссан бэ?"
    assert source_hint(question) == "LEGAL-government"
    assert route_question(question).kind == "rag"
