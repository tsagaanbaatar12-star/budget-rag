import pytest

from budget_rag.routing import route_question
from budget_rag.sql_answers import answer_sql

from conftest import tx


@pytest.mark.parametrize(
    ("question", "kind", "dataset"),
    [
        # Term explanation -> document search
        ("Төсвийн хязгаар гэж юу вэ?", "rag", None),
        # Sum over transactions -> fixed SQL, never the LLM
        ("2025 онд Дипломат байгууллагын үйлчилгээ эрхлэх газарт нийт хэдэн төгрөг шилжүүлсэн бэ?", "sql", "transactions"),
        # Enacted budget total -> fixed SQL. Regression: genitive "төсвийн" was not recognized.
        ("2026 оны тодотгосон төсвийн нийт зардал хэд вэ?", "sql", "budget"),
        ("2026 онд төсөв хэд вэ?", "sql", "budget"),
        # Ranking with no table that supports it -> refuse instead of guessing
        ("Хамгийн их ажилтантай байгууллага аль вэ?", "unsupported_sql", None),
        # "Who received the most money?" with the verb, not the noun "хүлээн авагч" -> payment ranking.
        # Regression: "байгууллага аль вэ" was refused as unsupported.
        ("2024 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?", "sql", "transactions"),
        ("Хэн хамгийн их мөнгө авсан бэ?", "sql", "transactions"),
        # Budget allocations per organization are not payments: the approved budgets of form 1590 (2026-12-14).
        ("2024 онд хамгийн их төсөв хүлээн авсан байгууллага аль вэ?", "sql", "execution"),
        # Funding received from the budget: form 1590's «Төсвөөс санхүүжих» lines ranked (owner's screenshot, 2026-12-17).
        ("2024 онд хамгийн их санхүүжилт хүлээн авсан байгууллага аль вэ?", "sql", "funded_organizations"),
        # Mongolia's state budget -> the budget law table. Regression: answered with the ministry's figure.
        ("Монгол Улсын 2026 оны нийт төсөв хэд вэ?", "sql", "national"),
        ("Улсын төсвийн орлогыг хамгийн их бүрдүүлдэг нь хэн бэ?", "sql", "national"),
        ("Улсын төсвийн гол бүрдүүлэгчид хэн бэ?", "sql", "national"),  # no number word, still the table
        ("Улсын төсвийн дундаж зарлага хэд вэ?", "unsupported_sql", None),
        ("Улсын төсөв гэж юу вэ?", "rag", None),
        # Payments still win: a balance return to the state budget is a transaction.
        ("2025 онд улсын төсөвт хэдэн төгрөгийн үлдэгдэл төвлөрүүлсэн бэ?", "sql", "transactions"),
        # Who manages the budget by law -> the governor answer, not the budget's amount alone.
        # Regression (owner, 2026-12-10): answered with the 457,548.4M figure only.
        ("Яамны төсвийг хэн захиран зарцуулдаг вэ?", "sql", "governor"),
        ("Соёлын яамны нийт төсвийн захиран зарцуулагч хэн бэ", "sql", "governor"),
        ("Төсвийг ямар байгууллага захиран зарцуулдаг вэ?", "sql", "governor"),
        ("Сангийн яамны төсвийг хэн захирдаг вэ?", "rag", None),  # another ministry
        ("Төсвийн ерөнхийлөн захирагч гэж юу вэ?", "rag", None),  # a term
        ("Яам хэнд хамгийн их мөнгө зарцуулсан бэ?", "sql", "transactions"),  # recipients, not the governor
    ],
)
def test_route_question(question, kind, dataset):
    route = route_question(question)
    assert route.kind == kind
    assert route.dataset == dataset


def test_received_money_ranking_matches_recipient_ranking(load_transactions):
    # Both phrasings ask for the same top-10 recipient ranking, so the answers must be identical.
    connection = load_transactions([
        tx("2024-03", "9000000.00", "Сангийн яам"),
        tx("2024-04", "4000000.00", "Монголын боксын холбоо", row_no="2"),
        tx("2024-05", "3000000.00", "Монголын боксын холбоо", row_no="3"),
    ])
    answers = []
    for question in ("2024 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?",
                     "2024 онд хамгийн их мөнгө хүлээн авсан хүлээн авагч хэн бэ?"):
        route = route_question(question)
        answers.append(answer_sql(connection, route.dataset, question).text)
    assert answers[0] == answers[1]
    lines = answers[0].splitlines()
    assert lines[1].startswith("1. Сангийн яам — 9,000,000.00 төгрөг")
    assert lines[2].startswith("2. Монголын боксын холбоо — 7,000,000.00 төгрөг (2 мөр)")


@pytest.mark.parametrize(
    ("question", "dataset"),
    [
        ("Яам НӨАТ хэд төлсөн бэ?", "transactions"),  # the ministry's payments, not Mongolia's VAT
        ("Яам гаалийн татварт хэдэн төгрөг төлсөн бэ?", "transactions"),
        ("Соёлын яамны орлого хэд вэ?", "national"),  # article 3: what the ministry collects
        ("Сангийн яам НӨАТ-аас хэд төвлөрүүлсэн бэ?", "national"),  # the Ministry of Finance is not ours
        ("2026 онд НӨАТ-аас хэдэн төгрөг орсон бэ?", "national"),
    ],
)
def test_questions_naming_the_ministry_stay_with_the_ministry(question, dataset):
    assert route_question(question).dataset == dataset


@pytest.mark.parametrize("question", [
    "Соёлын яамны хэдэн жилийн төсөв чиний санд нийтэдээ байгаа вэ?",
    "Санд ямар онуудын мэдээлэл байгаа вэ?",
    "Таны санд ямар мэдээлэл байна вэ?",
    "Хэдэн оны гүйлгээ байгаа вэ?",
    "Аль оны мэдээлэл орсон бэ?",
])
def test_what_the_database_holds_is_asked(question):
    assert route_question(question).dataset == "coverage"


@pytest.mark.parametrize("question", [
    "Яамны 2026 оны нийт төсөв хэд вэ?",
    "Кино урлагийг дэмжих санд хэдэн төгрөг шилжүүлсэн бэ?",   # a fund, not the database
    "Төслийг хэдэн жилийн хугацаанд барих вэ?",
    "Хэдэн жил хоцорч байгаа вэ?",
    "2025 онд хэдэн гүйлгээ байгаа вэ?",
    "Яамны төсөв жил бүр хэд байсан бэ?",
])
def test_other_questions_about_years_are_not_about_the_database(question):
    assert route_question(question).dataset != "coverage"


@pytest.mark.parametrize("question", [
    "Төсвийн үр дүн ямар байна вэ?",
    "Төсвийг тооцох арга юу вэ?",
    "Өртөг өссөн тохиолдолд ямар асуудлыг шалгах шаардлагатай вэ?",
    "Шинээр музей барихад хөрөнгө оруулалтаас гадна ямар зардлыг тооцох вэ?",
    "Төсвийн гүйцэтгэлийг тайлагнахад аль үзүүлэлтүүдийг хамтад нь авч үзэх вэ?",
    "Соёлын үйлчилгээний хүртээмжийг хүн амын тоотой уялдуулах ямар аргачлал хэрэгтэй вэ?",
    "Соёлын салбарын төсвийн үр ашгийг үнэлэхдээ зарцуулсан мөнгөн дүнг харах нь яагаад хангалтгүй вэ?",
    "Соёлын байгууллагын өөрийн орлого, хувийн хэвшлийн санхүүжилтийг холбох ямар механизм байна вэ?",
])
def test_analysis_does_not_request_a_budget_total(question):
    assert route_question(question).kind == "rag"


@pytest.mark.parametrize("question", [
    "2027 онд соёлын салбарын хөрөнгө оруулалтын нийт дүн хэд вэ?",
    "Байгалийн түүхийн музейн барилгад 2027 онд хэдэн төгрөгийн санхүүжилт төлөвлөсөн бэ?",
    "Соёлын салбарын хөрөнгө оруулалтын хэдэн хувийг музейн найман төсөл эзлэх вэ?",
])
def test_project_figures_cannot_be_reinterpreted_as_the_portfolio_total(question):
    route = route_question(question)
    assert (route.kind, route.dataset) == ("sql", "project_metrics") and not route.allow_reread


def test_missing_impact_cannot_be_reinterpreted_as_the_portfolio_total():
    route = route_question("Соёлын үйлчилгээ авах боломж хэр хэмжээгээр нэмэгдсэн бэ?")
    assert route.kind == "unsupported_sql" and not route.allow_reread
