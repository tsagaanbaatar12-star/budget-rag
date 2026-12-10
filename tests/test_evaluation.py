from budget_rag.answer import Answer
from budget_rag.evaluation import EvalQuestion, gold_rank, judge, load_questions, summary
from budget_rag.routing import Route


def question(category="numeric", routes=("sql",), facts=("457.5 тэрбум",), gold=()):
    return EvalQuestion("Q", category, "?", routes, facts, gold, "", "draft")


def test_the_versioned_question_set_has_8_numeric_8_explanation_4_not_in_db():
    questions = load_questions()
    assert len(questions) == 20 and len({q.id for q in questions}) == 20
    counts = {c: sum(q.category == c for q in questions) for c in ("numeric", "explanation", "not_in_db")}
    assert counts == {"numeric": 8, "explanation": 8, "not_in_db": 4}
    assert all(q.key_facts for q in questions if q.category != "not_in_db")
    assert all(q.expected_routes and q.expected_answer for q in questions)


def test_a_figure_must_be_in_the_short_answer_with_a_source():
    good = Answer("2026 оны нийт зардал: **457.5 тэрбум төгрөг**", sources=("[Төсвийн баримт](u)",))
    assert judge(question(), good, Route("sql")).passed
    no_source = judge(question(), Answer("457.5 тэрбум"), Route("sql"))
    assert not no_source.passed and no_source.problems == ("эх сурвалж заагаагүй",)
    wrong = judge(question(), Answer("6.4 тэрбум", sources=("s",)), Route("rag"))
    assert wrong.problems == ("зам rag (хүлээсэн sql)", "хариултад алга: 457.5 тэрбум")


def test_without_the_model_facts_may_be_in_the_shown_excerpts_with_it_only_in_its_text():
    q = question("explanation", ("rag",), ("85.9",), ("AUD-13",))
    excerpts = Answer("[E1] ...", details="[E2] гүйцэтгэл 85.9 хувь", sources=("E1", "E2"),
                      evidence=("AUD-07-P0011::part6", "AUD-13-EXEC-02"))
    result = judge(q, excerpts, Route("rag"))
    assert result.passed and result.gold_rank == 2
    written = Answer("Төсөв дутуу зарцуулагдсан [E2].", details=excerpts.details, sources=excerpts.sources,
                     written_by="gemini", evidence=excerpts.evidence)
    assert judge(q, written, Route("rag")).problems == ("хариултад алга: 85.9",)


def test_gold_ids_match_whole_document_ids_only():
    assert gold_rank(("AUD-13-EXEC-02",), ("AUD-1",)) is None
    assert gold_rank(("AUD-01-P0003::part1",), ("AUD-01",)) == 1
    assert gold_rank(("GLOSSARY",), ("GLOSSARY",)) == 1
    assert gold_rank(("GLOSSARY::32", "EXT-01-LEAD-01"), ("EXT-01",)) == 2


def test_not_in_db_passes_only_when_the_answer_says_so():
    q = question("not_in_db", ("rag", "sql"), (), ())
    assert judge(q, Answer("Энэ талаарх мэдээлэл одоогийн санд алга."), Route("rag")).passed
    assert judge(q, Answer("2019 оны гүйлгээний мөр одоогийн санд алга."), Route("sql")).passed
    shown = judge(q, Answer("Тохирох баримтын хэсгүүд олдлоо. [E1] ...", sources=("E1",)), Route("rag"))
    assert not shown.passed


def test_summary_counts_categories_and_retrieval():
    q_rag = question("explanation", ("rag",), ("x",), ("AUD-03",))
    results = [judge(q_rag, Answer("x", sources=("s",), evidence=("AUD-03-P0001",)), Route("rag")),
               judge(question(), Answer("1", sources=("s",)), Route("sql"))]
    totals = summary(results)
    assert totals["explanation"] == (1, 1) and totals["numeric"] == (0, 1)
    assert totals["all"] == (1, 2) and totals["retrieval"] == (1, 1)
