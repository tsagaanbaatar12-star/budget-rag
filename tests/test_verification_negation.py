"""The citation check reads yes / no where the cited excerpt makes the statement (2026-12-17)."""

import pytest

from budget_rag.verification import verify_rag
from budget_rag.verification_check import CASES_PATH, flip, load_cases, measure

ROW = ("Хүснэгт 4 /мянган төгрөгөөр/\n1 Маркетингийн сурталчилгаа, контент бүтээх ажил СУГ/20250303057 195,000.0 1 байгууллага тендерт оролцсон "
       "боловч шалгараагүй\n2 Портер, мэдээ бэлтгэх, сошиал сувгаар түгээх СУГ/20250303058 73,300.0 Шалгаруулалтад "
       "нэг ч тендер ирүүлээгүй")
FESTIVAL = ("Тухайлбал нийт 3.0 тэрбум төгрөгийн төсвийн хөрөнгийг тендергүйгээр худалдан авах үйл ажиллагааг зохион "
            "байгуулсан. Тендер зарлахгүй бүх төсвийг жижиглэн хувааж, 20 саяас бага болгож худалдан авалтыг хийсэн.")
GERS = ("Худалдан авсан 3-н гэрийн нэгж үнэ 4,000.0 мянган төгрөг буюу нийт 12,000.0 мянган төгрөг байна.")
GERS_CONTRACT = "СУГ/2025-162 дугаар гэрээгээр 3-н гэрийн нэгж үнэ 4,000.0 мянган төгрөг буюу нийт 12,000.0 мянган төгрөг."
PUBLISHED = "Байгуулсан худалдан авах гэрээг цахим системд нийтэлсэн байна."
FINDING = "Байгуулсан худалдан авах гэрээг цахим системд нийтлээгүй байна."


def evidence(*texts):
    return [f"Гарчиг: Хяналт шалгалт\nТөсвийн үе: 2025\nЭх текст:\n{text}" for text in texts]


@pytest.mark.parametrize("sentence, expected", [
    ("шууд гэрээгээр гүйцэтгүүлсэн байна [E1].", "шууд гэрээгээр гүйцэтгүүлээгүй байна [E1]."),
    ("тендер ирүүлээгүй [E1].", "тендер ирүүлсэн [E1]."),
    ("асуудлыг шалгасан [E1].", "асуудлыг шалгаагүй [E1]."),
    ("гэрээ байгуулжээ [E1].", "гэрээ байгуулаагүй [E1]."),
    ("хуульд заасан [E1].", "хуульд заагаагүй [E1]."),
])
def test_flip_turns_the_last_verb(sentence, expected):
    assert flip(sentence) == expected


def test_a_remark_elsewhere_in_the_row_is_not_a_contradiction():
    assert verify_rag("Маркетингийн сурталчилгаа, контент бүтээх ажил 195,000.0 мянган төгрөг [E1].", evidence(ROW))


@pytest.mark.parametrize("text, source", [
    # the "no" is in another sentence than the words the claim shares most
    ("Нийт 3.0 тэрбум төгрөгийн хөрөнгийг тендер зарлаж худалдан авсан [E1].", FESTIVAL),
    # one cited excerpt says "авсан"; the other has the figures but no verb: the reversal must still fail
    ("3 гэрийг нэгж үнийг 4,000.0 мянган төгрөг буюу нийт 12,000.0 мянган төгрөгөөр худалдан аваагүй [E1] [E2].",
     None),
])
def test_a_reversed_verb_is_refused(text, source):
    sources = evidence(source) if source else evidence(GERS, GERS_CONTRACT)
    assert not verify_rag(text, sources)


def test_a_noun_beside_a_negative_is_not_a_contradiction():
    assert verify_rag("Нийт 3.0 тэрбум төгрөгийн хөрөнгийг тендер зарлахгүйгээр жижиглэн хувааж худалдан авсан [E1].",
                      evidence(FESTIVAL))


def test_another_cited_excerpt_may_say_it_as_the_claim_does():
    claim = "Худалдан авах гэрээг цахим системд нийтлээгүй байна [E1] [E2]."
    assert verify_rag(claim, evidence(PUBLISHED, FINDING))
    assert not verify_rag(claim, evidence(PUBLISHED, PUBLISHED))


@pytest.mark.skipif(not CASES_PATH.is_file(), reason="eval/verification_cases.jsonl")
def test_reversals_of_stated_verbs_are_refused():
    """16 of 17 on 2026-12-17. The one let through: R01's "нийтлээгүй" turned to "нийтлсэн", while the other cited
    excerpt recommends "гэрээг цахим системд нийтлэх" — a recommendation and a finding use the same verb."""
    result = measure(load_cases())
    assert result.accepted >= 15
    assert result.stated_refused >= 16
