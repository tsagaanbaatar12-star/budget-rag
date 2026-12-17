from contextlib import closing

from budget_rag import answer, audit_contracts, db
from budget_rag.config import Settings

SETTINGS = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 20)
OWNER = "Яам нэмэлтээр ажил гүйцэтгүүлсэн ямар байгууллагууд байна"


def test_the_typed_figures_agree_with_their_own_parts():
    assert audit_contracts.problems() == []


def test_a_wrong_percentage_or_total_is_found():
    data = audit_contracts.records()
    broken = {**data, "additional_works": [{**data["additional_works"][0], "added_percent": "9.9"}],
              "festival_contracts": data["festival_contracts"][:-1]}
    found = audit_contracts.problems(broken)
    assert any("9.9%" in line for line in found)
    assert any("Хүснэгт 5" in line for line in found)


def test_which_table_a_question_asks_for():
    assert audit_contracts.asked(OWNER) == {"additional"}
    assert audit_contracts.asked("Нүүдэлчин наадмын гүйцэтгэгч компаниуд хэн бэ?") == {"festival"}
    assert audit_contracts.asked("Нэмэлт ажлын гэрээг хэнтэй байгуулсан бэ?") == {"additional"}
    assert audit_contracts.asked("Нүүдэлчин наадмын мерчийг хэн хийсэн бэ?") == {"festival"}
    assert audit_contracts.asked("Шууд гэрээгээр ажил гүйцэтгүүлсэн байгууллагууд") == {"additional", "festival"}
    # a figure, not who did it: left to the other answers
    for question in ["Ямар тохиолдолд шууд гэрээ байгуулж болох вэ?", "Нэмэлт ажил гэж юу вэ?",
                     "Нүүдэлчин наадмын гүйцэтгэл хэд вэ?", "Нэмэлт ажлын төсөв хэд вэ?", "Яамны 2026 оны төсөв хэд вэ?"]:
        assert audit_contracts.asked(question) == set()


def test_the_owner_question_lists_every_contractor_from_the_table(tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite3")) as conn:
        response, route = answer.answer_layers(conn, SETTINGS, OWNER)
    assert route.dataset == "audit_contracts"
    for work in audit_contracts.records()["additional_works"]:
        assert work["contractor"] in response.short
        assert work["original_contract"] in response.details
    assert "1,625.4 сая ₮" in response.short and "үндэслэлгүй" in response.short
    assert "2026-03-03" in response.sources[0] and "mocsty.gov.mn" in response.sources[0]
    assert "AUD-02-P0004::part1" in response.evidence
    assert ";" not in response.short


def test_festival_contractors_keep_an_individual_name_as_printed(tmp_path):
    with closing(db.connect(tmp_path / "test.sqlite3")) as conn:
        response, _ = answer.answer_layers(conn, SETTINGS, "Нүүдэлчин наадамд ямар гүйцэтгэгчтэй гэрээ байгуулсан бэ?")
    for row in audit_contracts.records()["festival_contracts"]:
        assert row["contractor"] in response.short
    assert "Д.Төртогтох" in response.short and "15.4 сая ₮" in response.short
    assert "84.5 сая ₮" in response.short
