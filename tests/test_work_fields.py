import pytest
from dataclasses import replace

from budget_rag.config import PUBLIC_INDEX_PATH, Settings
from budget_rag.conversation import answer_turn
from budget_rag.db import connect_readonly
from budget_rag.payment_evidence import MISSING, load_documents, payments, work_section
from budget_rag.work_fields import candidates


def test_ocr_fields_keep_handover_separate_and_ignore_financing():
    text = ("Гэрээний дүн 19,950,000 Үлдэгдэл санхүүжилт 50 хувь (Нийлбэр 100 хувь) "
            "Гэрээний гүйцэтгэл 70% Хүлээлгэж өгсөн өдөр 2024.11.15")
    assert candidates(text) == {"contract_mnt": [19950000], "progress_pct": ["70"],
                                "handed_over_on": ["2024-11-15"]}
    assert not candidates("Ажлын гүйцэтгэл 60 хувьтай биелэхэд 20 хувь олгоно")
    assert not candidates("Ажлын гүйцэтгэл 709/-д хүрсэн. Хүлээн авсан өдөр 2025.02.29")
    assert candidates("ажлын үр 2023 оны 11 дүгээр сарын 30-ны өдөр | дүнг хүлээн авсан огноо") == {
        "accepted_on": ["2023-11-30"]}


def test_fields_require_verified_attachment_and_valid_status():
    doc = next(d for d in load_documents() if d.accepted_on)
    for invalid in [dict(status="contract"), dict(progress_pct=101), dict(contract_mnt=-10),
                    dict(accepted_on="2024-13-15"), dict(sha256="")]:
        with pytest.raises(ValueError):
            replace(doc, **invalid)


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_exact_payment_and_correct_act_page():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for doc in load_documents():
            if not doc.work_name:
                continue
            rows = tuple(i[0] for i in db.execute("SELECT csv_row FROM transactions WHERE transaction_date=?", (doc.start,)))
            payment, = [p for p in payments(db, rows) if p.key == doc.payment_key]
            result = work_section(db, (payment.csv_row,))
            assert doc.work_name in result.text and doc.url in result.text
            if doc.contract_mnt is not None:
                assert f"{doc.contract_mnt:,} төгрөг" in result.text
            if doc.funding_mnt:
                assert sum(doc.funding_mnt) * 100 == payment.amount
                assert "Тайлангийн санхүүжилт" in result.text and not result.complete
                assert "Гэрээний нийт дүн ·" not in result.text
            if doc.accepted_on:
                assert f"Хүлээн авсан огноо · {doc.accepted_on}" in result.text
                assert doc.accepted_on != doc.published


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_work_fields_chat():
    offline = Settings("gemini", "gemini-embedding-001", "none", "", None, None, 5, 15)
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        def ask(question):
            return answer_turn(db, offline, "Хүрэл Соёмбо ХХК-ийн 2024 оны " + question)[0]
        aug = ask("8-р сарын ажлын гүйцэтгэл хэдэн хувь вэ?")
        assert "гүйцэтгэл · 70%" in aug.short and "#page=7" in aug.short
        nov = ask("11-р сарын хүлээн авсан огноо хэд вэ?")
        assert "Хүлээн авсан огноо · " + MISSING in nov.short
        assert "Акт үйлдсэн өдөр · 2024-11-15" in nov.short and nov.partially_answered
        assert "гүйцэтгэл · 100%" not in nov.short


def test_budget_execution_rate_is_not_supplier_progress():
    from budget_rag.payment_requests import asks_for_payments

    assert not asks_for_payments("Тэгвэл төсвийн гүйцэтгэлийн хувь нь?")
    assert asks_for_payments("Ажлын гүйцэтгэлийн хувь хэд вэ?")


def test_checked_note_requires_same_submission_and_bytes(tmp_path):
    import hashlib
    from budget_rag.reconcile_procurement import checked_note

    folder = tmp_path / "pdf"
    folder.mkdir()
    file = folder / "example.pdf"
    file.write_bytes(b"first")
    digest = hashlib.sha256(file.read_bytes()).hexdigest()
    ref = {"data_id": 32}
    note = dict(status="receipt", pages=[2], note="Төлбөрийн баримт")
    check = dict(note, sha256=digest, data_id=32, file_key=hashlib.sha256(b"example").hexdigest())
    assert checked_note(check, ref, "example", digest, tmp_path) == note
    assert not checked_note(check, {"data_id": 33}, "example", digest, tmp_path)
    assert not checked_note(check, ref, "other", digest, tmp_path)
    file.write_bytes(b"second")
    assert not checked_note(check, ref, "example", digest, tmp_path)


def test_checked_receipts_are_not_completion_documents():
    from budget_rag.procurement import _data

    data = _data()
    checks = data["checked"]
    assert checks.keys() <= data["scans"].keys()
    assert not checks.keys() & data["reviewed"].keys()
    for item in checks.values():
        assert item["status"] in {"receipt", "shared", "conflict"}
        assert set(item) - {"reports"} == {"pages", "note", "status"}
        for report in item.get("reports", []):
            assert set(report) - {"contract_mnt"} == {"form", "line", "url", "note"}
            assert report["form"] in (1116, 1354, 1831, 3553)
            assert report["url"].startswith("https://shilendans.gov.mn/organization/")
        assert item["pages"] and min(item["pages"]) > 0
    for doc in load_documents():
        if doc.published.endswith("сарын тайлан"):
            assert not any("Акт үйлдсэн өдөр" in line for line in doc.work_lines())


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_procurement_price_does_not_confirm_acceptance():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        lot = work_section(db, (12355,))
        assert "91,002,000 төгрөг" in lot.text and "Маягт 1354, мөр 3" in lot.text
        assert "багц 2" in lot.text and not lot.complete and not lot.documents
        incomplete = work_section(db, (12356,))
        assert "дугаар дутуу" in incomplete.text and "Гэрээний нийт дүн ·" not in incomplete.text
        assert not incomplete.complete


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_monthly_schedule_requires_exact_amount_and_corroborating_lot_list():
    from budget_rag.payment_evidence import linked_documents

    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        payment, = payments(db, (5948,))
        docs = load_documents()
        doc, = linked_documents(payment, docs)
        assert doc.support_key and doc.funding_mnt == (7500000,)
        assert not linked_documents(payment, (doc,))
        assert not linked_documents(replace(payment, amount=payment.amount + 1), docs)
        result = work_section(db, (5948,))
        assert len(result.sources) >= 2 and "Багц ба нийлүүлэгч" in result.text
        assert not result.complete and "Гэрээний нийт дүн ·" not in result.text
        act = work_section(db, (14102,))
        assert "8,500,000 төгрөг" in act.text and "2022 он" in act.text
        assert not act.complete and "Хүлээн авсан огноо ·" not in act.text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_blank_purpose_shared_schedule_is_only_a_review_pointer():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for row in (5975, 5976, 5977):
            result = work_section(db, (row,))
            assert not result.complete and not result.documents
            assert "Ижил хавсралттай өөр төлбөр" in result.text
            assert "Маягт 1116" in result.text and MISSING in result.text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_price_request_is_distinct_from_completion_and_conflicting_evidence():
    from budget_rag.payment_requests import requested_fields

    fields = requested_fields("Ажлын нэр, гэрээний үнийг харуулна уу")
    assert fields == {"work_name", "contract_mnt"}
    both = requested_fields("Гэрээний үнэ хэд вэ, ажил дууссан уу?")
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        price = work_section(db, (1398,), fields=fields)
        assert price.complete and MISSING not in price.text
        assert not work_section(db, (1398,), fields=both).complete
        assert not work_section(db, (1398, 8444), fields=fields).complete
        for row in (7373, 17162):
            assert not work_section(db, (row,), fields=fields).complete


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_tender_comparison_does_not_assign_october_payment_to_lab():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        section = work_section(db, (17057,))
        assert not section.complete and list(section.documents) == [17057]
        assert "109,638,021.00" in section.text and "ЧХМ/20240101013" in section.text
        assert "109,038,041 төгрөг" in section.text and "3553 маягт" in section.text
        nov = work_section(db, (17075,))
        assert "Актын 9-р мөрд гэрээний дүн 54,819,010" in nov.text
        assert "Гэрээний нийт дүн · 54,819,010" not in nov.text
        assert "Асуусан хугацааны нийлбэрт нэмж тооцоогүй" in section.text
        assert not work_section(db, (7742, 7743)).complete
        assert "91,671,480.00" in work_section(db, (7742, 7743)).text
        assert "24,900,000.00" in work_section(db, (7768,)).text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_acceptance_for_advance_requires_matching_balance_act():
    from budget_rag.payment_evidence import supporting_document

    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        section = work_section(db, (6570, 6572), fields=frozenset({"accepted_on"}))
        advance, = section.documents[6570]
        act, = section.documents[6572]
        assert section.complete and section.text.count("Хүлээн авсан огноо · 2024-12-20") == 2
        assert act.url.endswith("#page=10") and act.url in section.sources[1]
        for change in (dict(identifiers=("other",)), dict(sha256="changed"),
                       dict(data_id=42), dict(accepted_on="2024-12-21")):
            assert not supporting_document(advance, (replace(act, **change),))


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_progress_is_not_financing_or_a_different_contract():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        result = work_section(db, (4010, 4025, 4041, 6564, 16968), fields=frozenset({"progress_pct"}))
        assert not result.complete and "Баримтад заасан гүйцэтгэл" not in result.text
        assert result.text.count("Гүйцэтгэлийн хувь · " + MISSING) == 5
        assert "№163" in result.text and "2024-05-02" in result.text
        for i in (4062, 6111, 7322, 17814, 1398):
            result = work_section(db, (i,), fields=frozenset({"accepted_on"}))
            assert not result.complete and "Хүлээн авсан огноо · " + MISSING in result.text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_council_resolution_reports_progress_not_acceptance_day():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for row, page in ((7321, 2), (7322, 3)):
            result = work_section(db, (row,), fields=frozenset({"progress_pct"}))
            doc, = result.documents[row]
            assert result.complete and "Баримтад заасан гүйцэтгэл · 100%" in result.text
            assert doc.extra_url.endswith(f"7803e111-fa21-4119-97f8-2f6827656ed8#page={page}")
            assert any(doc.extra_url in source for source in result.sources)
            assert doc.extra_report in result.text and "№46" in result.text
            with pytest.raises(ValueError):
                replace(doc, extra_sha256="")
        day = work_section(db, (7322,), fields=frozenset({"accepted_on"}))
        assert not day.complete and "Хүлээн авсан огноо · " + MISSING in day.text
        lot = work_section(db, (12358,), fields=frozenset({"progress_pct"}))
        assert not lot.complete and "багц 01" in lot.text and "багц 4" in lot.text
        assert "Баримтад заасан гүйцэтгэл" not in lot.text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_company_closeout_evidence_and_unresolved_transfers():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        movie = work_section(db, (7319,))
        assert movie.complete and "Гэрээний нийт дүн · 100,000,000 төгрөг" in movie.text
        assert "80,850,000" in movie.text and "түрээс" in movie.text
        assert "№46" in movie.text and "#page=13" in movie.text
        for i, page in ((8093, 1), (16938, 1), (14462, 12)):
            result = work_section(db, (i,))
            assert result.complete
            assert result.documents[i][0].extra_url.endswith(f"#page={page}")
            assert result.documents[i][0].extra_url in result.text
        assert "Хүлээн авсан огноо · 2025-12-05" in work_section(db, (14462,)).text
        assert not work_section(db, (4107, 4108, 4110)).complete
        for i in (17032, 17057, 17158, 17171):
            result = work_section(db, (i,))
            assert not result.complete and "маягт 1835" in result.text


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_closeout_links_distinguish_delivery_from_acceptance():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        garage = work_section(db, (1341,))
        assert garage.complete and "зургийн тайлан" in garage.text
        film = work_section(db, (7438,))
        assert film.complete and "Шилүүс" in film.text
        assert film.documents[7438][0].handed_over_on == "2023-08-28"
        assert not film.documents[7438][0].accepted_on
        stage = work_section(db, (14105,), fields=frozenset({"progress_pct"}))
        assert stage.complete and "Баримтад заасан гүйцэтгэл · 100%" in stage.text
        doc = stage.documents[14105][0]
        for link in (doc.url, doc.extra_url):
            assert link.endswith("#page=4") and link in stage.text
        for ids in ((2872, 2964), (4835,), (17627,), (17870,), (18971,)):
            assert not work_section(db, ids).complete


@pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")
def test_delivery_note_and_final_payment_do_not_prove_acceptance():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for i, phrase, page in ((7254, "сканнер", 3), (18005, "№14", 1),
                                (18007, "цамын баг", 1), (18012, "цамын баг", 1)):
            result = work_section(db, (i,))
            doc = result.documents[i][0]
            assert not result.complete and phrase in result.text
            assert doc.extra_url.endswith(f"#page={page}") and doc.extra_url in result.text
            assert not doc.accepted_on and doc.progress_pct is None
            assert "53d508" not in result.text
