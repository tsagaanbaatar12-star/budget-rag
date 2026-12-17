"""The 21 company questions whose final acceptance is not proven (eval/company_closeout21.csv).

A second search (2026-12-17) read 591 more Shilendans attachments of the buyers (forms 552, 1835,
1837, 1843) and found no act that belongs to these payments. The candidates it rejected must never be
linked to them: another contract's act, a staff handover commission, a payment schedule, a budget.
"""
import csv
import re
from pathlib import Path

import pytest

from budget_rag.config import PUBLIC_INDEX_PATH
from budget_rag.db import connect_readonly
from budget_rag.payment_evidence import load_documents, payments, work_section

EVAL = Path(__file__).resolve().parents[1] / "eval"
ROWS = (17158, 17171, 1363, 2872, 2964, 3810, 3821, 4790, 4835, 7254, 7634, 14413, 14414,
        16989, 17031, 17627, 17870, 18005, 18007, 18012, 18142, 18903, 18971)
# Rejected candidates (ledger column rejected_candidates): file id prefix → why it is not evidence.
REJECTED = {
    "53d508d2": "N034: the 2025-03-28 act is for contract 2025/04, not 2025/06",
    "2a9fe894": "N034: А/07 is a staff handover commission",
    "8dfb60bf": "N083: a copy of the medal contract (advance), not an act",
    "289f4fee": "N083: a referee contract's act",
    "fbbfadaf": "N007: contract №163 of 2024",
    "40965418": "N007: act of contract №163",
    "7c182f1f": "N007: act of contract №163",
    "3ae98356": "N007: act of contract №149 (2025-05-22)",
    "96aa141f": "C16/C17: the museum's 2025 budget order",
    "1b02e2f4": "N061: the play's budget",
    "8f7ec61c": "N061: a seat-repair act",
    "d5dbfee1": "N090: a separate 1,650,000 interior design contract",
}


def ledger():
    with (EVAL / "company_closeout21_ledger.csv").open(encoding="utf-8-sig", newline="") as fh:
        return list(csv.DictReader(fh))


def test_ledger_covers_every_question_and_row():
    with (EVAL / "company_closeout21.csv").open(encoding="utf-8-sig", newline="") as fh:
        questions = {r["ID"]: r["Гүйлгээний CSV мөр"].split() for r in csv.DictReader(fh)}
    rows = ledger()
    assert {r["id"]: r["csv_rows"].split() for r in rows} == questions
    assert {int(i) for r in rows for i in r["csv_rows"].split()} == set(ROWS)
    for r in rows:
        assert r["outcome"] in {"missing_record", "mismatch_rejected+missing_record"}
        assert r["request_document"] and r["request_custodian"] and re.fullmatch(r"\d{4}-\d\d\.\.\d{4}-\d\d", r["request_period"])
        assert r["payment_report"].startswith("https://shilendans.gov.mn/organization/")
        for url in re.findall(r"https?://\S+?(?=[:,;]?\s|$)", r["rejected_candidates"]):
            assert url.startswith("https://back.shilendans.gov.mn/proxy/gap-file-service/files/download?uuid=")


def test_ledger_has_no_personal_or_bank_details():
    text = (EVAL / "company_closeout21_ledger.csv").read_text(encoding="utf-8-sig")
    assert not re.search(r"[А-ЯӨҮЁ]{2}\d{8}", text)  # citizen register
    assert not re.search(r"\d{10,}", text.replace("ЧХМ/20240101013", ""))  # bank / treasury account
    assert not re.search(r"гарын үсэг:", text, re.I)


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_rejected_candidates_are_not_reviewed_documents_of_these_payments():
    # Some rejected files are right for another payment (the act of contract №163 for its own month).
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        keys = {p.key for p in payments(db, ROWS)}
    assert len(keys) == len(ROWS)
    for doc in load_documents():
        if doc.payment_key in keys:
            links = " ".join(filter(None, (doc.url, doc.extra_url)))
            assert not any(f"uuid={prefix}" in links for prefix in REJECTED), doc.url


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_closeout_rows_keep_their_contract_and_stay_partial():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for row in ROWS:
            result = work_section(db, (row,))
            doc, = result.documents[row]
            assert not result.complete, row
            assert doc.status == "contract" and doc.contract_mnt and doc.url in result.text
            assert not doc.accepted_on and doc.progress_pct is None and not doc.handed_over_on
            assert not any(prefix in result.text for prefix in REJECTED), row
            accepted = work_section(db, (row,), fields=frozenset({"accepted_on"}))
            assert "Энэ талаарх мэдээлэл одоогийн санд алга" in accepted.text
