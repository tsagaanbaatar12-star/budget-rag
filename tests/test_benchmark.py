"""Bank integrity and scorer regressions. No remote service or private data required."""
from collections import Counter
from dataclasses import replace

import pytest

from budget_rag.answer import Answer
from budget_rag.benchmark import Case, MISSING, judge, load_bank, matches, run, source_matches, summary
from budget_rag.routing import Route


def test_frozen_bank_and_splits():
    bank = load_bank()
    assert Counter(c.category for c in bank) == dict(B=70, T=60, I=50, L=50, C=50, M=50,
                                                      P=40, R=40, X=40, D=30, A=20)
    groups = {s: [c for c in bank if c.split == s] for s in ("dev", "holdout")}
    assert len(groups["dev"]) == 350
    assert len(groups["holdout"]) == 150
    for category, count in Counter(c.category for c in bank).items():
        assert sum(c.category == category for c in groups["holdout"]) == .3 * count
    assert not {c.basis for c in groups["dev"]} & {c.basis for c in groups["holdout"]}
    assert all(len(c.question) <= 500 for c in bank)


@pytest.mark.parametrize("criterion,body,expected", [
    ("mnt:134451600000", "134.5 тэрбум төгрөг", True),
    ("mnt:134451600000", "134,451.6 сая төгрөг", True),
    ("mnt:134451600000", "134,451,600,000.00 төгрөг", True),
    ("mnt:134451600000", "134.5 сая төгрөг", False),
    ("mnt:134451600000", "134.4 тэрбум төгрөг", False),
    ("mnt:2025", "2025 онд", False),
    ("pct:99.923", "99.9%", True),
    ("pct:9.923", "99.9%", False),
    ("pct:9.9", "9.9 сая", False),
    ("n:88077", "88,077 үйлчлүүлэгч", True),
    ("n:77", "88,077 үйлчлүүлэгч", False),
    ("n:2025", "2025.5", False),
])
def test_units(criterion, body, expected):
    assert matches(criterion, body) is expected


def test_source_boundaries():
    assert not source_matches("6.1", "6.1.2")
    assert not source_matches("https://example.org/?rm=1", "(https://example.org/?rm=12)")
    assert not source_matches("х. 3", "х. 32")
    assert source_matches("6.1.2", "6.1.2. Жишээ")


CASE = Case("M", "dev", "M", "", "Хэд вэ?", "execution", "mnt:5200000;pct:50",
            "https://example.org/?rm=1;https://example.org/?rm=2", "test")
ROUTE = Route("sql", "execution")


def test_short_answer_separate_from_sources_and_details():
    first, second = CASE.sources.split(";")
    a = Answer("**5.2 сая** төгрөг, 50%", "Тайлбар", (first,))
    assert judge(CASE, a, ROUTE)["reason"] == "source"
    complete = replace(a, details="**Бүх эх сурвалж**\n" + second)
    assert judge(CASE, complete, ROUTE)["status"] == "pass"
    partial = replace(complete, short="5.2 сая төгрөг", details=complete.details + " 50%")
    assert judge(CASE, partial, ROUTE)["reason"] == "incomplete"
    assert not judge(CASE, partial, ROUTE)["numeric_ok"]
    assert judge(CASE, replace(complete, short=MISSING), ROUTE)["status"] == "fail"


def test_missing_and_excerpt():
    c = replace(CASE, category="X", facts="", sources="", targets="")
    assert judge(c, Answer(MISSING), ROUTE)["status"] == "pass"
    assert judge(c, Answer("Алга"), ROUTE)["status"] == "fail"
    a = Answer("Тохирох баримтын хэсгүүд олдлоо. 5.2 сая, 50%", sources=tuple(CASE.sources.split(";")))
    assert judge(CASE, a, ROUTE)["status"] == "partial"


def test_follow_up_unchanged_and_exceptions_counted(monkeypatch):
    seen = []

    token = object()

    def ask(connection, settings, question, context=None):
        seen.append((question, context))
        if question == "алдаа":
            raise RuntimeError("private")
        return Answer("5.2 сая, 50%", sources=tuple(CASE.sources.split(";"))), ROUTE, token

    monkeypatch.setattr("budget_rag.benchmark.answer_turn", ask)
    rows = run(None, [replace(CASE, context="өмнөх", category="D"), replace(CASE, question="алдаа")], None)
    assert seen == [("өмнөх", None), (CASE.question, token), ("алдаа", None)]
    assert "private" not in str(rows)
    assert summary(rows)["numeric_ok"] == [1, 2]
    assert summary(rows)["failed"] == 1

def test_clause_in_other_document_does_not_count():
    c = replace(CASE, sources="https://example.org/law;6.1.2")
    a = Answer("5.2 сая, 50%", sources=("4.1 https://example.org/law", "6.1.2 https://example.org/other"))
    assert judge(c, a, ROUTE)["reason"] == "source"
    assert judge(c, replace(a, sources=("6.1.2 https://example.org/law",)), ROUTE)["status"] == "pass"


def test_mixed_answer_only_counts_facts_before_raw_excerpts():
    sources = tuple(CASE.sources.split(";"))
    marker = "\n\nТохирох баримтын хэсгүүд олдлоо."
    complete = Answer("5.2 сая, 50%" + marker, sources=sources)
    assert judge(CASE, complete, ROUTE)["status"] == "pass"
    partial = replace(complete, short="5.2 сая" + marker + " 50%")
    assert judge(CASE, partial, ROUTE)["status"] == "partial"
    other = replace(CASE, category="X", targets="", facts="", sources="")
    assert judge(other, Answer("2016 оны мөр одоогийн санд алга."), ROUTE)["reason"] == "wording"


def test_budget_does_not_imply_growth():
    growth = next(c for c in load_bank() if c.id == "C031").checks[1]
    assert not matches(growth, "Төсөв")
    assert matches(growth, "Төсөв өссөн")
