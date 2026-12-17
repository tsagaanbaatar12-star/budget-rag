"""A PDF table in an audit report: shown row by row, and an answer that lists its rows is accepted (owner's
screenshot 2026-12-17, "Yam nemelteer ajil guitsetguulsen yamar baiguullaguud baina")."""

import pytest

from budget_rag import answer
from budget_rag.config import Settings
from budget_rag.evaluation import excerpt_shown
from budget_rag.pdf_text import unwrap
from budget_rag.retrieval import RetrievedChunk
from budget_rag.verification import verify_rag

# The National Audit Office's inspection of the Nomadic festival, page 13, as the PDF extractor gives it.
TABLE_START = """303,300.0 мянган төгрөгийн дараах 3 ажил үйлчилгээнд тендер зарласан боловч
амжилтгүй болсон . Дахин тендер зарлах хугацаагүй шалтгаанаар тус ажил
үйлчилгээг шууд гэрээгээр гүйцэтгүүлсэн байна.
Маркетинг, контент, сурталчилгааны зардлаас худалдан
авах ажиллагааны сонгон шалгаруулалт зарласан жагсаалт
Хүснэгт 4 /мянган төгрөгөөр/
№ Тендерийн нэр Тендерийн дугаар Мөнгөн дүн  Тайлбар
1
Маркетингийн
сурталчилгаа,
контент бүтээх ажил
СУГ/20250303057 195,000.0
1 байгууллага тендерт
оролцсон боловч
шалгараагүй
2
Портер, мэдээ
бэлтгэх, сошиал
сувгаар түгээх
СУГ/20250303058 73,300.0 Шалгаруулалтад нэг ч тендер ирүүлээгүй"""
# The next part starts inside the table: its unit line is below, at the next table.
TABLE_END = """СУГ/20250303058 73,300.0 Шалгаруулалтад нэг ч тендер ирүүлээгүй
3 Шууд дамжуулалт СУГ/20250303059 35,000.0 Шалгаруулалтад нэг ч тендер ирүүлээгүй
Нийт дүн 303,300.0
5.2.Өвлөн уламжлагчдыг алдаршуулах зардлын тухай
Хүснэгт 5 /мянган төгрөгөөр/"""
EVIDENCE = [f"Гарчиг: Хяналт шалгалт\nТөсвийн үе: 2025\nЭх текст:\n{unwrap(text)}" for text in (TABLE_START, TABLE_END)]

ANSWER = """Яам тендер амжилтгүй болсон шалтгаанаар дараах ажил үйлчилгээг шууд гэрээгээр гүйцэтгүүлсэн байна:

- 303,300.0 мянган төгрөгийн 3 ажил үйлчилгээ шууд гэрээгээр гүйцэтгүүлсэн [E1]. Үүнд:
  1. Маркетингийн сурталчилгаа, контент бүтээх ажил (СУГ/20250303057) - 195,000.0 мянган төгрөг [E1].
  2. Портер, мэдээ бэлтгэх, сошиал сувгаар түгээх (СУГ/20250303058) - 73,300.0 мянган төгрөг [E1, E2].
  3. Шууд дамжуулалт (СУГ/20250303059) - 35,000.0 мянган төгрөг [E2]."""


def test_table_rows_stand_on_one_line_each():
    lines = unwrap(TABLE_START).splitlines()
    assert lines[0].endswith("шууд гэрээгээр гүйцэтгүүлсэн байна.")
    assert lines[1] == "Маркетинг, контент, сурталчилгааны зардлаас худалдан авах ажиллагааны сонгон шалгаруулалт зарласан жагсаалт"
    assert lines[2] == "Хүснэгт 4 /мянган төгрөгөөр/"
    assert lines[4] == ("1 Маркетингийн сурталчилгаа, контент бүтээх ажил СУГ/20250303057 195,000.0 1 байгууллага "
                        "тендерт оролцсон боловч шалгараагүй")
    assert lines[5].startswith("2 Портер, мэдээ бэлтгэх, сошиал сувгаар түгээх СУГ/20250303058 73,300.0")
    assert unwrap(TABLE_END).splitlines()[2:4] == ["Нийт дүн 303,300.0", "5.2.Өвлөн уламжлагчдыг алдаршуулах зардлын тухай"]


def test_unwrap_changes_line_breaks_only():
    assert unwrap(TABLE_START).split() == TABLE_START.split()


def test_an_answer_that_lists_the_table_rows_is_accepted():
    assert verify_rag(ANSWER, EVIDENCE)


@pytest.mark.parametrize("wrong", [
    "Маркетингийн сурталчилгаа, контент бүтээх ажил - 196,000.0 мянган төгрөг [E1].",  # another amount
    "Маркетингийн сурталчилгаа, контент бүтээх ажил - 195,000.0 сая төгрөг [E1].",  # another unit
    "Портер, мэдээ бэлтгэх ажилд тендер ирүүлсэн [E1].",  # the row says none was submitted
    "Яам 3 компанид гэрээ олгосон:",  # a lead-in with a figure needs a citation
    "Шууд дамжуулалт - 35,000.0 мянган төгрөг [E3].",  # no such excerpt
])
def test_wrong_claims_about_the_table_still_fail(wrong):
    assert not verify_rag(ANSWER + "\n- " + wrong, EVIDENCE)


def test_the_excerpt_shown_keeps_rows_together(monkeypatch):
    chunk = RetrievedChunk("AUD-04-P0013::part2", TABLE_START, {"source_url": "https://example.org/a"}, 1)
    monkeypatch.setattr(answer, "generate", lambda settings, prompt: "Тайлбар [E9].")
    settings = Settings("gemini", "gemini-embedding-001", "gemini", "test", None, None, 5, 15)
    layers = answer._rag_layers("Шууд гэрээгээр ямар ажил гүйцэтгүүлсэн бэ?", [chunk], settings, False)
    assert "1 Маркетингийн сурталчилгаа, контент бүтээх ажил СУГ/20250303057 195,000.0" in layers.short
    # the evaluation counts it: the excerpt was shown because the check refused the model's text
    assert excerpt_shown(layers) == "unchecked"


# Other answers the check used to refuse (evaluation 2026-12-17 with Gemini: E05, E07, P01, P03).
AUDIT = ["Гарчиг: Аудит\nТөсвийн үе: 2025\nЭх текст:\n" + unwrap(
    """Төсвийн нийт зардлын гүйцэтгэл 384,098.8 сая төгрөг буюу 85.9 хувьтай байгаа нь хөрөнгийн
зардал 30,306.4 сая, цалин хөлс болон нэмэгдэл урамшууллын зардал 6,053.2 сая төгрөгөөр дутуу зарцуулсантай холбоотой.
Улсын төсвийн хөрөнгийг хувьдаа завшиж, шамшигдуулсан. Тухайлбал нийт 3.0 тэрбум төгрөгийн төсвийн
хөрөнгийг тендергүйгээр худалдан авах үйл ажиллагааг зохион байгуулсан. Тендер
зарлахгүй бүх төсвийг жижиглэн хувааж, 20 саяас бага болгож худалдан
авалтыг хийсэн гэх асуудлыг шалгасан.""")]


@pytest.mark.parametrize("text", [
    "Хөрөнгийн зардал 30,306.4 сая төгрөг дутуу зарцуулсан [E1].",  # "сая" in the source, "сая төгрөг" here
    # two source sentences in one, and "зарлахгүйгээр" is as negative as the source's "зарлахгүй"
    "Нийт 3.0 тэрбум төгрөгийн хөрөнгийг тендер зарлахгүйгээр жижиглэн хувааж 20 саяас бага болгож худалдан авсан "
    "гэх асуудлыг шалгасан [E1].",
    # the part the excerpts leave open, as the prompt asks
    "Хөрөнгийн зардал 30,306.4 сая төгрөг дутуу зарцуулсан [E1]. Шалтгааны талаарх мэдээлэл одоогийн санд алга.",
])
def test_answers_the_check_used_to_refuse(text):
    assert verify_rag(text, AUDIT)


@pytest.mark.parametrize("text", [
    "Хөрөнгийн зардал 31,306.4 сая төгрөг дутуу зарцуулсан [E1].",
    "Хөрөнгийн зардал 30,306.4 сая төгрөг дутуу зарцуулсан [E1]. Шалтгаан нь 12 төсөл одоогийн санд алга.",
    "Нийт 3.0 тэрбум төгрөгийн хөрөнгийг тендер зарлаж худалдан авсан [E1].",
])
def test_and_still_refuses(text):
    assert not verify_rag(text, AUDIT)
