"""Offline fixtures. No network, PDF reader or OCR executable required."""
import json
from types import SimpleNamespace

from budget_rag import portfolio_collection as queue, procurement
from budget_rag.reconcile_procurement import classify, purchase_candidates


def test_ocr_extracts_only_labels_pages_and_complete_ids(monkeypatch):
    labels, ids = classify([
        {"text": "Ажил гүйцэтгэх гэрээ ТЕСТ/20240101001, нэр 99112233", "page": 2},
        {"text": "Гэрээ дүгнэсэн акт ТЕСТ/20240101001/XX", "page": 5},
    ])
    assert labels == {"contract": 2, "act": 5}
    assert ids == {"ТЕСТ/20240101001": 2}
    monkeypatch.setattr(procurement, "_data", lambda: {"scans": {"hash": dict(labels=labels, ids=ids)}})
    note = procurement.scan_note(SimpleNamespace(key="hash"))
    assert "5-р хуудас" in note and "99112233" not in note and "дууссан" not in note
    assert not procurement.scan_note(SimpleNamespace(key="new hash"))


def test_purchase_needs_unique_buyer_supplier_month_and_amount(tmp_path):
    row = SimpleNamespace(key="abc", register="1234567", org=77, period="2024-06",
                          recipient="Тест ХХК", amount=500000025)
    url = "https://shilendans.gov.mn/organization/77?ry=2024&group=5&rfor=8&rf=3553&rm=6"
    rec = dict(org=77, year=2024, month=6, form=3553, url=url, line=3,
               cells=dict(A="хувийн мэдээлэл", C="5000000.25", D="Тест"))
    path = tmp_path / "77-2024-3553.jsonl"

    def match(*records, rows=(row,)):
        path.write_text("".join(json.dumps(r) + "\n" for r in records))
        return dict(purchase_candidates(tmp_path, rows))

    assert match(rec) == {"abc": {"line": 3, "url": url}}
    assert not match(rec, dict(rec, line=4))
    assert not match(rec, rows=(row, row))
    for change in (dict(org=76), dict(month=5), dict(year=2023), dict(url="https://example.org")):
        assert not match(dict(rec, **change))
    for change in (dict(C="5000000.24"), dict(D="Өөр ХХК")):
        assert not match(dict(rec, cells=dict(rec["cells"], **change)))


def test_portfolio_discovers_groups_and_retains_slot_status(tmp_path, monkeypatch):
    class Portal:
        def get(self, url, params, org):
            if "findGroupFormTypes" in url:
                return [{"reportGroup": {"id": 5}, "reportFormTypes": [{"id": 2}]}]
            assert params["reportGroupId"] == 5
            return {"data": [{"reportFormOrganizationRecurrings": [
                {"reportFormId": 3553, "id": 8, "reportFormDatas": [
                    {"month": 1, "type": 2}, {"month": 2, "type": 3}]}
            ]}]}

    monkeypatch.setattr(queue, "month_submission", lambda *a: ("submitted", 44))
    monkeypatch.setattr(queue, "month_lines", lambda *a: {3: {"A": "Ажил", "E": "private"}})
    states = queue.collect_year(Portal(), tmp_path, 77, 2024, (3553,))
    assert states == [[5, 3553, 8, 1, "slot_2", None], [5, 3553, 8, 2, "submitted", 44]]
    item = json.loads((tmp_path / "77-2024-3553.jsonl").read_text())
    assert "group=5" in item["url"] and "private" not in str(item)


def test_public_export_contains_no_ocr_text_or_addresses():
    data = procurement._data()
    assert set(data["scans"]) <= set(data["attachments"]) - set(data["reviewed"])
    for scan in data["scans"].values():
        assert scan.keys() <= {"sheet", "labels", "ids"}
        assert scan["labels"].keys() <= procurement.LABELS.keys()
        assert all(page > 0 for page in scan["labels"].values())
    for item in data["purchases"].values():
        assert item.keys() <= {"url", "line", "excerpt"}
        assert item["url"].startswith("https://shilendans.gov.mn/organization/")
        assert "rf=3553" in item["url"]
