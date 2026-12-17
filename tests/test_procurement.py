"""Reviewed 1116 attachments and separate procurement reports on the public chat path."""
import json
from dataclasses import replace

import pytest

from budget_rag.collect_procurement import attachment_ids, reports
from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.payment_evidence import MISSING, linked_documents, load_documents, payments
from budget_rag.procurement import catalog, fingerprint

OFFLINE = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)


@pytest.fixture(scope="module")
def public():
    if not PUBLIC_INDEX_PATH.is_file():
        pytest.skip("public index required")
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        yield db


def test_attachment_list_is_validated():
    uid = "d8000f45-ffb3-4ca4-b704-9187b515c5ad"
    item = dict(uuid=uid, name="ignored")
    assert attachment_ids(json.dumps(item)) == [uid]
    assert attachment_ids(json.dumps([item, item])) == [uid]
    for bad in ("", "null", "not JSON", '{"uuid":"../x"}', '{"url":"https://example.org"}'):
        assert not attachment_ids(bad)


def test_addresses_not_exported(monkeypatch):
    class Fake:
        def get(self, *args, **kwargs):
            return {"data": [{"reportFormOrganizationRecurrings": [
                {"reportFormId": 3553, "id": 8, "reportFormDatas": [{"type": 1, "month": 6}]}
            ]}]}

    monkeypatch.setattr("budget_rag.collect_procurement.month_submission", lambda *a: ("submitted", 42))
    monkeypatch.setattr("budget_rag.collect_procurement.month_lines", lambda *a: {2: {"A": "Plan", "E": "private"}})
    row, = reports(Fake(), 77, 2024, [3553])
    assert "private" not in str(row) and "E" not in row["cells"] and "rf=3553" in row["url"]


def test_reindex_preserves_review_but_correction_breaks_link(public):
    row, = public.execute("SELECT csv_row FROM transactions WHERE org_id=20758 AND report_month='2024-11' "
                          "AND source_row_no='11'").fetchone()
    pay, = payments(public, (row,))
    docs = load_documents()
    assert {d.status for d in linked_documents(replace(pay, csv_row=987654), docs)} == {
        "acceptance", "tender", "purchase"}
    fields = [pay.org, pay.period, pay.line, pay.day.isoformat(), pay.register, pay.recipient,
              pay.amount, pay.description, pay.url]
    assert fingerprint(*fields) == pay.key
    for index, value in enumerate(fields):
        changed = fields.copy()
        changed[index] = value + 1 if isinstance(value, int) else value + "x"
        assert not linked_documents(replace(pay, key=fingerprint(*changed)), docs)


@pytest.mark.parametrize("month,expected,excluded,partial", [
    (8, "70 хувьд", "лабораторийн", True),
    (10, "аль ажилд", "бүрэн дуусгасан", True),
    (11, "лабораторийн", "Хүндэтгэлийн", False),
])
def test_each_payment_has_only_its_own_evidence(public, month, expected, excluded, partial):
    answer, route, _ = answer_turn(public, OFFLINE, f"Хүрэл Соёмбо ХХК-ийн 2024 оны {month}-р сарын гүйцэтгэлийн акт байна уу?")
    assert route.dataset == "transactions"
    assert expected in answer.short and excluded not in answer.short
    assert answer.partially_answered == partial and (MISSING in answer.short) == partial
    assert "gap-file-service/files/download?uuid=" in answer.short and "#page=" in answer.short


def test_tender_and_review_do_not_change_paid_total(public):
    answer, _, _ = answer_turn(public, OFFLINE, "Хүрэл Соёмбо компанийн 2024 оны тендерийн үр дүнг харуул")
    assert "798,524,386.00" in answer.details
    assert "2,296,287,885" in answer.short and "2,296,288,000" in answer.short
    assert "rf=1831" in answer.short and "rf=1354" in answer.short
    assert "rf=3553" in answer.short.partition("**Нягтлах**")[2]
    assert "918,515,154" not in answer.short.partition("**Нягтлах**")[0]


def test_related_tender_is_never_proof_of_completion(public):
    answer, _, _ = answer_turn(public, OFFLINE, "Номадик контент 2024 онд ямар ажил хийсэн бэ?")
    assert "МУҮНС/20240203002" in answer.short and "шууд холбоо тогтоогдоогүй" in answer.short
    assert MISSING in answer.short and answer.partially_answered


def test_public_catalog_only_exposes_reviewed_links():
    keys, reports_, reviewed = catalog()
    assert reviewed.keys() <= keys
    assert all(len(k) == 64 for k in keys)
    assert all(r["form"] in {1354, 1831} and r["url"].startswith("https://shilendans.gov.mn/organization/")
               for r in reports_)
    for d in load_documents():
        if d.report_552:
            from budget_rag.procurement import _data
            assert _data()["form552"][d.payment_key] == [
                d.report_552, d.report_line, d.report_digest, d.data_id, d.url, d.sha256]
            continue
        if d.sha256:
            assert reviewed[d.payment_key] == d.sha256 and d.data_id


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_monthly_procurement_pdf_must_match_reviewed_row_and_payment():
    from budget_rag.payment_evidence import work_section

    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        costumes = work_section(db, (18207,))
        assert costumes.complete and "0620-21" in costumes.text and "0620-19" in costumes.text
        assert "100%" in costumes.text and "маягт 552" in costumes.text
        photos = work_section(db, (17871,))
        assert not photos.complete and "7,800,000" in photos.text
        assert "100%" not in photos.text
        assert work_section(db, (17871,), fields={"contract_mnt"}).complete
        payment, = payments(db, (17871,))
        doc, = photos.documents[17871]
        for change in (dict(report_line=1), dict(sha256="0" * 64), dict(report_digest="1" * 64)):
            assert not linked_documents(payment, (replace(doc, **change),))
        assert not linked_documents(replace(payment, key="0" * 64), (doc,))


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_awards_are_separate_from_completion():
    from budget_rag.payment_requests import requested_fields

    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for question, complete in (("Хүрэл Соёмбо 2024 онд ямар тендер авсан бэ?", True),
                                   ("Саннилайф компани 2024 онд ямар тендер авсан бэ?", False)):
            answer, _, _ = answer_turn(db, OFFLINE, question)
            assert answer.partially_answered is not complete
            assert "Тендерийн тайланд баталгаажсан гэрээ" in answer.short
            if complete:
                assert "ЧХМ/20240101005" in answer.short and "ЧХМ/20240101013" in answer.short
                assert "Нягтлах" in answer.short
        assert "completion" in requested_fields("Ямар тендер авсан, ажил дууссан уу?")
