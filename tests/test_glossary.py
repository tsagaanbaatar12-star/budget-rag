from dataclasses import replace

import pytest

from budget_rag.glossary import GlossaryEntry, entry_layers, find_terms, is_definition_question, standalone_definition


def entry(term: str, row: int = 2) -> GlossaryEntry:
    return GlossaryEntry(
        term=term,
        explanation=f"{term} тайлбар",
        example="Жишээ (хийсвэр): ...",
        source="Төсвийн тухай хууль (https://legalinfo.mn/mn/detail/12254)",
        row=row,
    )


GLOSSARY = [
    entry("батлагдсан төсөв", 2),
    entry("тодотгосон төсөв", 3),
    entry("тодотгосон хууль", 8),
    entry("үлдэгдэл", 4),
    entry("санхүүжилт", 5),
    entry("гадаад зээл, тусламжийн санхүүжилт", 6),
    entry("төсвийн ерөнхийлөн захирагч", 7),
]


def terms(question: str) -> list[str]:
    return [e.term for e in find_terms(question, GLOSSARY)]


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Батлагдсан төсөв гэж юу вэ?", ["батлагдсан төсөв"]),
        # inflected form: "төсөв" -> "төсвийн", "үлдэгдэл" -> "үлдэгдлийн"
        ("Тодотгосон төсвийн утгыг тайлбарла", ["тодотгосон төсөв"]),
        ("Үлдэгдлийн тухай тайлбарла", ["үлдэгдэл"]),
        # two terms in a "difference" question, in question order
        ("Батлагдсан төсөв ба тодотгосон төсвийн ялгаа юу вэ?", ["батлагдсан төсөв", "тодотгосон төсөв"]),
        # the longer term wins over the shorter one inside it
        ("Гадаад зээл, тусламжийн санхүүжилт гэж юу вэ?", ["гадаад зээл, тусламжийн санхүүжилт"]),
        # abbreviation alias, and no false match inside another word
        ("ТЕЗ гэж хэн бэ?", ["төсвийн ерөнхийлөн захирагч"]),
        ("Тезис гэж юу вэ?", []),
        ("Тодотгол гэж юу вэ?", ["тодотгосон төсөв"]),
        # the law's amended version is its own term, not the amended budget (owner's screenshot, 2026-12-16)
        ("тодотгосон хууль гэж юу вэ", ["тодотгосон хууль"]),
        ("Тодотгосон хуулийн утгыг тайлбарла", ["тодотгосон хууль"]),
    ],
)
def test_find_terms(question, expected):
    assert terms(question) == expected


@pytest.mark.parametrize(
    ("question", "expected"),
    [
        ("Төсвийн хязгаар гэж юу вэ?", True),
        ("Урсгал зардал гэдэг нь юу вэ?", True),
        ("Шилэн данс юу вэ?", True),
        ("2026 оны тодотгосон төсвийн нийт зардал хэд вэ?", False),
    ],
)
def test_is_definition_question(question, expected):
    assert is_definition_question(question) is expected


def test_layers_keep_example_label_and_source_link():
    short, details, sources = entry_layers([entry("үлдэгдэл", 4)])
    assert short == "**үлдэгдэл** — үлдэгдэл тайлбар"
    assert "Жишээ (хийсвэр)" in details  # examples must never look like real figures
    assert "https://legalinfo.mn/mn/detail/12254" in sources[0] and "мөр 4" in sources[0]


def test_two_sources_of_a_term_are_not_parted_by_a_semicolon():
    """Owner, 2026-12-11: citizens read ";" as an error; the CSV keeps it, the answer says "ба"."""
    two = replace(entry("үлдэгдэл", 4), source="Төсвийн тухай хууль, 4.1 (https://a); Шилэн данс (https://b)")
    assert entry_layers([two])[2][0].startswith("Төсвийн тухай хууль, 4.1 (https://a) ба Шилэн данс (https://b) [")


def test_standalone_definition_excludes_a_combined_definition_and_number_request():
    entries = tuple(GLOSSARY)
    assert standalone_definition("Тодотгосон төсөв гэж юу вэ?", entries) == [entries[1]]
    assert standalone_definition("Тодотгосон төсөв гэж юу вэ, 2026 онд хэд вэ?", entries) == []


def test_the_real_glossary_has_the_amended_law_as_its_own_term():
    from budget_rag.config import GLOSSARY_PATH
    from budget_rag.glossary import cached_glossary

    real = cached_glossary(GLOSSARY_PATH)
    assert [e.term for e in find_terms("тодотгосон хууль гэж юу вэ", real)] == ["тодотгосон хууль"]
    assert [e.term for e in find_terms("тодотгосон төсөв гэж юу вэ", real)] == ["тодотгосон төсөв"]
    law = next(e for e in real if e.term == "тодотгосон хууль")
    assert "Жишээ (хийсвэр)" in law.example and ";" not in law.explanation
