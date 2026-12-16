"""Latin-letter Mongolian -> Cyrillic (transliteration.py), without data/ or the network.

The vocabulary is built from a few Cyrillic sentences, the way index_vocabulary builds it from the
documents of the index.
"""
import pytest

from budget_rag import answer, generation
from budget_rag.config import Settings
from budget_rag.routing import route_question
from budget_rag.transliteration import Vocabulary, acceptable, is_latin, latin_key, to_cyrillic, understand
from conftest import tx

DOCUMENTS = [
    "Яамны 2026 оны төсөв батлагдсан. Төсөвт тодотгол хийсэн шалтгаан. Төсвийн хязгаар.",
    "Байгууллага мөнгө хүлээн авсан. Улсын төсвийн орлого, бүрдүүлэгчид. НӨАТ төлсөн.",
    "Соёлын яамны аудитын тайланд зөрчил дурдсан. Спортын салбарт хуваарилсан. Тус газар.",
]
VOCABULARY = Vocabulary(DOCUMENTS)
NONE = Settings(embedding_provider="local", embedding_model="e5", llm_provider="none",
                llm_model="gemini-3.5-flash-lite", gemini_api_key=None, openai_api_key=None,
                top_k=5, timeout_seconds=5)
GEMINI = Settings(**{**NONE.__dict__, "llm_provider": "gemini", "gemini_api_key": "test-key"})

PAIRS = [
    ("Yamnii 2026 onii tusuv hed ve?", "Яамны 2026 оны төсөв хэд вэ?"),
    ("Tusviin hyazgaar gej yu ve?", "Төсвийн хязгаар гэж юу вэ?"),
    ("Yagaad yamnii tusuvt todotgol hiisen be?", "Яагаад яамны төсөвт тодотгол хийсэн бэ?"),
    ("2025 ond hamgiin ih munguu huleen awsan baiguullaga ali ve?",
     "2025 онд хамгийн их мөнгө хүлээн авсан байгууллага аль вэ?"),
    ("Ulsiin tusviin gol burduulegchid hen be?", "Улсын төсвийн гол бүрдүүлэгчид хэн бэ?"),
    ("Soyliin yamnii auditiin tailand ymar zurchil durdsan be?", "Соёлын яамны аудитын тайланд ямар зөрчил дурдсан бэ?"),
    ("Yam NUAT hed tulsun be?", "Яам НӨАТ хэд төлсөн бэ?"),
]


@pytest.mark.parametrize(("latin", "cyrillic"), PAIRS)
def test_latin_questions_become_the_cyrillic_question_and_take_its_route(latin, cyrillic):
    conversion = to_cyrillic(latin, VOCABULARY)
    assert conversion.text == cyrillic and conversion.confident
    assert route_question(conversion.text) == route_question(cyrillic)


def test_different_spellings_share_one_key():
    assert latin_key("tusuv") == latin_key("tosov") == latin_key("tusuw")
    assert latin_key("khuwaarilsan") == latin_key("huvaarilsan")
    assert to_cyrillic("tosvoos", VOCABULARY).text == to_cyrillic("tusvuus", VOCABULARY).text


def test_unknown_words_are_spelled_letter_by_letter_and_lower_the_confidence():
    conversion = to_cyrillic("Shinjilgeenii zuvlumj hed ve?", VOCABULARY)
    assert conversion.unknown == ("Shinjilgeenii", "zuvlumj")
    assert conversion.text.startswith("Шинжилгээний") and not conversion.confident


def test_cyrillic_questions_are_left_alone():
    assert not is_latin("Яамны 2026 оны төсөв хэд вэ?")
    assert is_latin("Yamnii tusuv")
    assert understand("Яамны төсөв хэд вэ?", NONE, VOCABULARY).note == ""


def test_the_note_names_words_it_did_not_know():
    understood = understand("Shinjilgeenii zuvlumj hed ve?", NONE, VOCABULARY)
    assert understood.note.startswith("Таны асуултыг ингэж ойлголоо: «Шинжилгээний")
    assert "Танигдаагүй үг: Shinjilgeenii, zuvlumj" in understood.note


def test_gemini_is_asked_only_when_the_vocabulary_is_unsure(monkeypatch):
    asked: list[str] = []

    def transliterate(settings, question):
        asked.append(question)
        return "Шинжилгээний зөвлөмж хэд вэ?"

    monkeypatch.setattr(generation, "transliterate", transliterate)
    assert understand("Yamnii tusuv hed ve?", GEMINI, VOCABULARY).question == "Яамны төсөв хэд вэ?"
    assert asked == []  # every word was known
    understood = understand("Shinjilgeenii zuvlumj hed ve?", GEMINI, VOCABULARY)
    assert understood.question == "Шинжилгээний зөвлөмж хэд вэ?"
    assert understood.note.startswith("Таны асуултыг ингэж ойлголоо: «") and "gemini" not in understood.note


@pytest.mark.parametrize("reply", ["Шинжилгээний 2027 оны зөвлөмж", "Shinjilgeenii", "Шинжилгээ\nХариулт: 5"])
def test_a_gemini_conversion_that_changes_numbers_or_is_not_cyrillic_is_not_used(monkeypatch, reply):
    monkeypatch.setattr(generation, "transliterate", lambda settings, question: reply)
    understood = understand("Shinjilgeenii 2026 zuvlumj", GEMINI, VOCABULARY)
    assert understood.question.startswith("Шинжилгээний 2026")  # the offline conversion
    assert not acceptable("Shinjilgeenii 2026 zuvlumj", reply)


def test_a_failing_gemini_falls_back_to_the_offline_conversion(monkeypatch):
    def fail(settings, question):
        raise generation.LlmError("HTTP 429")

    monkeypatch.setattr(generation, "transliterate", fail)
    assert understand("Shinjilgeenii zuvlumj", GEMINI, VOCABULARY).question.startswith("Шинжилгээний")


def test_the_answer_starts_with_how_the_question_was_understood(monkeypatch):
    monkeypatch.setattr(answer, "index_vocabulary", lambda connection: VOCABULARY)
    monkeypatch.setattr(answer, "_answer_with_data",
                        lambda connection, settings, question, route, verbose, defined: (answer.Answer(f"ХАРИУ: {question}"), route))
    text, route = answer.answer_question(None, NONE, "Yamnii 2026 onii tusuv hed ve?")
    assert text == ("Таны асуултыг ингэж ойлголоо: «Яамны 2026 оны төсөв хэд вэ?»."
                    "\n\nХАРИУ: Яамны 2026 оны төсөв хэд вэ?")
    assert (route.kind, route.dataset) == ("sql", "budget")


def test_a_known_stem_keeps_the_typed_ending():
    # Regression (owner, 2026-12-10): "zartsuulagch" became "зарцуулах", a word the index has.
    vocabulary = Vocabulary(["Төсвийг захиран зарцуулах. Театрын тоглолт. Төлбөр төлсөн. Музейн үзмэр. Төсвөөс."])
    assert vocabulary.find("zartsuulagch") == "зарцуулагч"
    assert vocabulary.find("teatruudiin") == "театруудын"  # back vowels: "ы", "у"
    assert vocabulary.find("tulburuud") == "төлбөрүүд"  # front vowels: "ү"
    assert vocabulary.find("muzeinuud") == "музейнүүд"
    assert vocabulary.find("tusvuus") == "төсвөөс"  # a known word stays as it is


def test_the_owners_governor_question_is_understood():
    conversion = to_cyrillic("Soyoliin yamnii niit tusuwiin zahiran zartsuulagch hen be", VOCABULARY)
    assert conversion.text == "Соёлын яамны нийт төсвийн захиран зарцуулагч хэн бэ"
    assert route_question(conversion.text).dataset == "governor"


def test_words_spoken_to_the_assistant_are_not_snapped_to_a_document_word():
    """2026-12-10: "chinii" became "цайны" (a tea house in the documents); "bga" became "бага"."""
    vocabulary = Vocabulary(DOCUMENTS + ["Цайны газрын түрээс. Цайны газар."])
    conversion = to_cyrillic("Soyoliin yamnii heden jiliin tusviig chinii sand niitedee baigaa ve", vocabulary)
    assert "чиний санд" in conversion.text and "цайны" not in conversion.text
    assert route_question(conversion.text).dataset == "coverage"
    assert to_cyrillic("minii asuult", vocabulary).text == "миний асуулт"
    assert to_cyrillic("hed jiliin medeelel bga ve", vocabulary).text == "хэд жилийн мэдээлэл байгаа вэ"


def test_a_common_misspelling_of_allocating_is_understood():
    found = to_cyrillic("Mongol uls ymar salbart hamgiin ih mungu huwiarlaj baina we?", Vocabulary(["монгол", "улс"]))
    assert found.text == "Монгол улс ямар салбарт хамгийн их мөнгө хуваарилж байна вэ?" and not found.unknown

@pytest.mark.parametrize(("typed", "expected"), [
    ("Яамны 2026 оны tusuv хэд вэ?", "Яамны 2026 оны төсөв хэд вэ?"),
    ("Яамны 2026 оны HED вэ?", "Яамны 2026 оны ХЭД вэ?"),
    ("2026 оны 11-r сард хэд төлсөн бэ?", "2026 оны 11-р сард хэд төлсөн бэ?"),
    ("2026 onii tusv hdn bsn?", "2026 оны төсөв хэдэн байсан?"),
    ("Yam 2026 ond 1.9 terbum zartsuulsan uu?", "Яам 2026 онд 1.9 тэрбум зарцуулсан уу?"),
    ("Yam 2026 ond heden tugrug tulsun uu?", "Яам 2026 онд хэдэн төгрөг төлсөн үү?"),
    ("2026 ond OT2024010101 hed ve?", "2026 онд OT2024010101 хэд вэ?"),
    ("2026 ond UT2024010101 hed ve?", "2026 онд УТ2024010101 хэд вэ?"),
    ("2026 ond COP17 hed ve?", "2026 онд COP17 хэд вэ?"),
    ("Yamnii tusuv hed ve? https://example.org/a?y=2026", "Яамны төсөв хэд вэ? https://example.org/a?y=2026"),
])
def test_mixed_requests_shorthand_and_identifiers(typed, expected):
    assert understand(typed, NONE, VOCABULARY).question == expected


def test_answer_layers_preserves_a_registered_latin_recipient(load_transactions):
    connection = load_transactions([
        tx("2026-01", "7200000", "UNDP"),
        tx("2026-01", "9000000", "Өөр нийлүүлэгч", row_no="2"),
    ])
    layers, route = answer.answer_layers(connection, NONE, "Yam UNDP ruu 2026 ond hed tulsun be?")
    assert route.dataset == "transactions"
    assert "UNDP руу" in layers.note and "UNDP" in layers.short
    assert "7.2 сая" in layers.short


def test_model_fallback_preserves_amount_format_name_and_identifier():
    original = "2026 ond UNDP ruu -1.9 say COP17"
    keep = ("UNDP",)
    assert acceptable(original, "2026 онд UNDP руу -1.9 сая COP17", keep)
    assert not acceptable(original, "2026 онд UNDP руу 1.9 сая COP17", keep)
    assert not acceptable(original, "2026 онд UNDP руу -1,9 сая COP17", keep)
    assert not acceptable(original, "2026 онд НҮБ руу -1.9 сая COP17", keep)
    assert not acceptable(original, "2026 онд UNDP руу -1.9 сая ЦӨӨН17", keep)


def test_mixed_script_with_unknown_words_does_not_rewrite_cyrillic_name(monkeypatch):
    def unexpected(*args):
        pytest.fail("The converter should keep mixed-script requests local")

    monkeypatch.setattr(generation, "transliterate", unexpected)
    question = "Хүүхэд залуучуудын театр zadargaa ni shinjilgeenii zuvlumj"
    understood = understand(question, GEMINI, VOCABULARY)
    assert understood.question.startswith("Хүүхэд залуучуудын театр задаргаа нь")
    assert understood.unsure
