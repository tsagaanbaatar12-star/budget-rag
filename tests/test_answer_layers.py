"""Answers in layers (answer.Answer): a short answer, its sources, and the folded details."""
from budget_rag import answer
from budget_rag.answer import Answer
from budget_rag.sql_answers import SqlResult, _readable, answer_sql

from conftest import tx

SHOP = "Дэлгүүр ХХК"


def test_amounts_in_the_short_answer_are_rounded():
    assert _readable(99_950_00) == "99,950 төгрөг"
    assert _readable(5_000_000_00) == "5.0 сая төгрөг"
    assert _readable(1_234_567_890_12) == "1.2 тэрбум төгрөг"


def test_a_total_is_short_and_its_exact_figure_and_caveats_are_folded(load_transactions):
    connection = load_transactions([tx("2025-01", "1234567890.12", SHOP), tx("2025-02", "5000000.00", SHOP, row_no="2")])
    result = answer_sql(connection, "transactions", f"2025 онд {SHOP}-д нийт хэдэн төгрөг шилжүүлсэн бэ?")
    layers = answer._sql_layers(result, connection)
    assert layers.short.startswith("2025 оны Шилэн дансны 2 гүйлгээний Дэлгүүр ХХК хүлээн авагчийн нийлбэр нь "
                                   "1.2 тэрбум төгрөг байна.")
    assert "нийт зарлага биш" in layers.short  # what the figure is not, in one line
    assert "**Бүрэн хариулт (яг дүнгээр)**" in layers.details and "1,239,567,890.12 төгрөг" in layers.details
    assert "**Тайлбар**\n- " in layers.details  # caveats as a list, not one paragraph
    assert layers.sources and "CSV мөрүүд" not in " ".join(layers.sources)


def test_only_the_first_sources_are_shown_and_all_of_them_are_in_the_details():
    lines = tuple(f"[Театр — Шилэн дансны 2025-0{m} тайлангийн мөрүүд 1, 2](https://x/{m}) (CSV мөрүүд: {m}0, {m}1)"
                  for m in range(1, 6))
    layers = answer._sql_layers(SqlResult("Хариу.", lines))
    assert layers.sources == tuple(f"[Театр — Шилэн дансны 2025-0{m} тайлан](https://x/{m})" for m in range(1, 4))
    assert all(line in layers.details for line in lines)


def test_a_short_answer_with_nothing_more_has_no_details():
    layers = answer._sql_layers(SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга.", ()))
    assert (layers.short, layers.details, layers.sources) == ("Энэ талаарх мэдээлэл одоогийн санд алга.", "", ())


def test_the_whole_text_keeps_every_layer_in_order():
    layers = Answer("Богино.", "Дэлгэрэнгүй хэсэг.", ("[Хууль](https://x)",), "Таны асуултыг ингэж ойлголоо …")
    assert layers.text == ("Таны асуултыг ингэж ойлголоо …\n\nБогино.\n\nЭх сурвалж:\n- [Хууль](https://x)"
                           "\n\nДэлгэрэнгүй:\n\nДэлгэрэнгүй хэсэг.")
