"""What work a payment was for: only a document that is really linked to it may say so. Every chat case runs the
turn function the web app uses (`answer_turn`)."""
import json
from dataclasses import replace

import pytest

from budget_rag import payment_evidence
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.payment_evidence import MISSING, STATUS, Document, identifiers, load_documents

from conftest import MINISTRY, org, tx

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
TRAINER = "СУРГАЛТЫН НЭГДСЭН ТӨВ"
TRAINER_2 = "СУРГАЛТЫН НЭГДСЭН ХОЛБОО"
RANKING = "Яамнаас 2026 онд хэнд хамгийн их мөнгө төлсөн бэ?"
PLAN = Document("Сургалтын төлөвлөгөө", "Яам", "https://example.mn/plan", "2026-05-20", "2-р хуудас", "plan",
                "Тогооч нарт сургалт хийхээр төлөвлөсөн.", "сургалт-1", TRAINER, ("А/15",), ("тогооч", "сургалт"),
                "2026-06-01", "2026-06-30")
REPORT = replace(PLAN, title="Сургалтын тайлан", url="https://example.mn/report", published="2026-07-05",
                 section="7-р хуудас", status="completion", statement="Сургалт дууссан гэж тайлагнасан.",
                 identifiers=())
READINGS = [("Энэ төлбөрөөр юу хийсэн бэ?", "Задаргаа нь?"), ("ene tulburuur yu hiisen be?", "Zadargaa ni?"),
            (f"{TRAINER} — 9 сая төгрөг gesen baina. Zadargaa bolon yu hiisen tuhai medeelel uguuch", "zadargaag uguuch")]


@pytest.fixture
def db(load_transactions, monkeypatch):
    monkeypatch.setattr(payment_evidence, "load_documents", lambda: (PLAN, REPORT))
    return load_transactions([
        tx("2026-06", "9000000", TRAINER, org_id=4076, description="А/15- Тогооч нарын сургалт"),
        tx("2026-06", "7000000", "ТРАК ТҮҮЛС", org_id=4076, row_no="2", description="Гэрээний төлбөр"),
    ], orgs=[MINISTRY, org(1, "Өөр төлөгч музей")])


def chat(db, *questions):
    context, answers = None, []
    for question in questions:
        answer, route, context = answer_turn(db, OFFLINE, question, context)
        answers.append((answer, route, context))
    return answers


def work(answer):
    return answer.short.split(payment_evidence.HEADING, 1)[1]


@pytest.mark.parametrize(("question", "again"), READINGS)
def test_verified_completion_document_is_cited_beside_the_breakdown(db, question, again):
    name = f"{TRAINER}-ийн гүйлгээний задаргаа"
    *_, (answer, route, context), (repeated, _, _) = chat(db, RANKING, name, question, again)
    assert route.dataset == "transactions" and "**Төлбөрийн тайлбар**" in answer.short
    assert "9,000,000.00" in answer.short and "https://shilendans.gov.mn/test?rm=06" in answer.short
    assert "Сургалт дууссан гэж тайлагнасан." in work(answer) and "7-р хуудас](https://example.mn/report)" in work(answer)
    assert MISSING not in answer.short and not answer.partially_answered
    assert any("https://example.mn/report" in source for source in answer.sources)
    assert context.payment_recipient == TRAINER and context.payment_ranking.scope.payer[0] == 4076
    assert "9,000,000.00" in repeated.short and payment_evidence.HEADING not in repeated.short


def test_plan_alone_leaves_the_completion_open(db, monkeypatch):
    monkeypatch.setattr(payment_evidence, "load_documents", lambda: (PLAN,))
    _, (answer, _, _) = chat(db, RANKING, f"{TRAINER}-д төлсөн мөнгөөр юу хийсэн бэ?")
    assert STATUS["plan"] in work(answer) and STATUS["completion"] not in work(answer)
    assert MISSING in work(answer).splitlines() and answer.partially_answered
    assert "9,000,000.00" in answer.short


@pytest.mark.parametrize("change", [
    {"identifiers": ("А/16",)},  # another order
    {"performer": TRAINER_2},
    {"activity": ("зочид", "буудал")},  # the same order, another activity
    {"start": "2025-06-01", "end": "2025-06-30"},  # the same number a year earlier
    {"identifiers": ()},  # the same recipient, activity and period, but no number
])
def test_plausible_document_that_does_not_match_is_not_used(db, monkeypatch, change):
    monkeypatch.setattr(payment_evidence, "load_documents", lambda: (replace(REPORT, **{"identifiers": ("А/15",), **change}),))
    _, (answer, _, _) = chat(db, RANKING, f"{TRAINER} юу хийсэн бэ?")
    assert work(answer).strip() == MISSING and "example.mn" not in answer.text and answer.partially_answered


@pytest.mark.parametrize(("title", "sentence", "status"), [
    ("2026 оны гүйцэтгэлийн тайлан", "ССАЖЗЯ/20260102049 гэрээний ажил дууссан.", "completion"),
    ("Ажил хүлээн авсан акт", "ССАЖЗЯ/20260102049 гэрээний ажлыг хүлээн авсан.", "acceptance"),
    ("Худалдан авах ажиллагааны төлөвлөгөө", "ССАЖЗЯ/20260102049 бие засах газар нийлүүлэх.", "plan"),
    ("2026 оны гүйцэтгэлийн тайлан", "ССАЖЗЯ/20260102049 гэрээний ажил дуусаагүй.", ""),
    ("2026 оны гүйцэтгэлийн тайлан", "ССАЖЗЯ/20260102050 гэрээний ажил дууссан.", ""),
])
def test_indexed_document_needs_the_exact_contract_number(db, title, sentence, status):
    db.execute("UPDATE transactions SET transaction_description = 'CCAЖЗЯ/20260102049 төлбөр' WHERE source_row_no = '2'")
    metadata = {"document_title": title, "publisher": "Яам", "source_url": "https://example.mn/doc",
                "page_or_section": "3-р хуудас"}
    db.execute("INSERT INTO evidence_chunks(chunk_id, body, search_text, metadata_json, embedding, embedding_model) "
               "VALUES ('D1', ?, '', ?, x'', '')", (sentence, json.dumps(metadata)))
    _, (answer, _, _) = chat(db, RANKING, "ТРАК ТҮҮЛС юу хийсэн бэ?")
    assert (f"{STATUS[status]} · «{sentence}»" in work(answer)) if status else work(answer).strip() == MISSING


@pytest.mark.parametrize("request_text", ["СУРГАЛТЫН НЭГДСЭН гэсэн байгууллагын задаргаа нь?",
                                          "СУРГАЛТЫН НЭГДСЭН baiguullagiin zadargaa ni?"])
def test_ambiguous_recipient_is_asked_about_and_then_resolved(load_transactions, request_text):
    db = load_transactions([tx("2026-06", "9000000", TRAINER, org_id=4076),
                            tx("2026-06", "8000000", TRAINER_2, org_id=4076, row_no="2")], orgs=[MINISTRY])
    _, (asked, route, _), (answer, _, _) = chat(db, RANKING, request_text, TRAINER_2)
    assert route.kind == "unsupported_sql" and TRAINER in asked.short and TRAINER_2 in asked.short
    assert "9,000,000" not in asked.text
    assert "8,000,000.00" in answer.short and "9,000,000.00" not in answer.short


def test_reference_without_a_chosen_recipient_is_asked_about(db):
    for question in ("Энэ төлбөрөөр юу хийсэн бэ?", "Zadargaa ni?"):
        _, (answer, route, _) = chat(db, RANKING, question)
        assert route.kind == "unsupported_sql" and TRAINER in answer.short
    (answer, route, context), = chat(db, "Задаргаа нь?")
    assert route.kind == "unsupported_sql" and context is None and "нэрийг бичнэ үү" in answer.short


def test_two_requests_about_the_same_payments_give_one_breakdown(db):
    _, (answer, _, _) = chat(db, f"2026 онд яам {TRAINER}Д хэдэн төгрөг төлсөн бэ?", "Задаргаа нь? Юу хийсэн бэ?")
    assert not answer.parts and answer.short.count("**Төлбөрийн тайлбар**") == 1 and "7-р хуудас" in work(answer)


@pytest.mark.parametrize("first", ["ТРАК ТҮҮЛС-д төлсөн мөнгөөр юу хийсэн бэ?", "ТРАК ТҮҮЛС yu hiisen be?"])
def test_independent_requests_keep_their_own_evidence(db, first):
    _, (answer, route, context) = chat(db, RANKING, f"{first} Шилэн дансны 5 сая гэдэг юу вэ?")
    assert route.kind == "mixed" and len(answer.parts) == 2 and answer.partially_answered
    payment, other = answer.parts
    assert "7,000,000.00" in payment.short and MISSING in payment.short and payment.sources
    assert "7,000,000.00" not in other.short
    assert not set(payment.sources) & set(other.sources)
    assert context.payment_recipient == "ТРАК ТҮҮЛС"


def test_unclear_part_leaves_the_other_answer_visible(db):
    _, (answer, _, _) = chat(db, RANKING, f"Энэ төлбөрөөр юу хийсэн бэ? {TRAINER}-ийн гүйлгээний задаргааг харуулна уу?")
    asked, breakdown = answer.parts
    assert "Аль хүлээн авагчийн" in asked.short and not asked.sources
    assert "9,000,000.00" in breakdown.short and answer.partially_answered


def test_quoted_amount_is_never_the_answer(db):
    _, (answer, _, _) = chat(db, RANKING, f"{TRAINER} — 88.8 тэрбум төгрөг гэсэн байна. Задаргаа нь?")
    assert "9,000,000.00" in answer.short and "88.8" not in answer.text


def test_other_payments_of_the_same_order_stay_unlinked():
    numbers = identifiers("А/97- ажил, A/83, CCAЖЗЯ/20260102049, А/4076/2026")
    assert {"А/97", "А/83", "ССАЖЗЯ/20260102049"} <= numbers
    for document in load_documents():
        assert document.status in STATUS and document.url.startswith("https://") and document.section
        assert document.published and document.issuer and document.activity and document.start <= document.end


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs the published index")
def test_screenshot_chat_on_the_published_index():
    name = "АЯЛАЛ ЖУУЛЧЛАЛЫН МЭРГЭЖЛИЙН ХОЛБОО НИЙТИЙН ЭРХ ЗҮЙН ХУУЛИЙН ЭТГЭЭД"
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        _, (answer, _, context), (again, _, after) = chat(
            db, "2026 ond yamnii hamgiin ih mungu zartsuulsan uil ajillagaa tusuwuudiig nadad heleech",
            f"{name} — 1.9 тэрбум төгрөг gesen baina. Ene tusuwiin yronhii zadargaa bolon yu hiisen tuhai "
            "medeelel uguuch", "Zadargaa ni?")
    assert context == after and context.payment_recipient == name
    assert (context.payment_ranking.scope.year, context.payment_ranking.scope.payer[0]) == (2026, 4076)
    for reply in (answer, again):
        assert "1,887,243,100.00" in reply.details
        assert reply.short.partition("**Тулгаж нягтлах")[0].count("https://shilendans.gov.mn/organization/4076") == 4
    text = work(answer)
    # Only the training is documented. The hotel, website and phone payments share its order number and recipient.
    assert "**2026-09-02 өдрийн төлбөр**" in text and "https://mto.mn/news/256" in text and "26–27-р слайд" in text
    assert "байршуулалтын" not in text and "**Бусад 3 төлбөрөөр хийсэн ажил**" in text
    assert text.strip().splitlines()[-1] == MISSING and answer.partially_answered
