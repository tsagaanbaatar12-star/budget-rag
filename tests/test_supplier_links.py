import pytest

from budget_rag.config import PUBLIC_INDEX_PATH
from budget_rag.db import connect_readonly
from budget_rag.payment_evidence import work_section
from budget_rag.payment_requests import requested_fields

pytestmark = pytest.mark.skipif(not PUBLIC_INDEX_PATH.is_file(), reason="needs public index")


def test_comparison_does_not_assign_the_other_payment():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        section = work_section(db, (17057,), fields={"purchase"})
        assert "давтан хавсаргасан" in section.text and not section.complete
        assert "918,515,154" not in section.text
        referee = work_section(db, (4110,))
        assert "Хангайн бүс" in referee.text and not referee.complete


def test_matching_report_does_not_imply_completion():
    with connect_readonly(PUBLIC_INDEX_PATH) as db:
        for rows, label in [((3119, 3130, 7768), "Хурлын ширээ"),
                            ((11658, 11682), "контейнер"), ((9483, 9500), "мөнгөн шөнө")]:
            purpose = work_section(db, rows, fields={"purpose"})
            assert purpose.complete and label in purpose.text
            assert not work_section(db, rows).complete
        assert not work_section(db, (17596,), fields={"purpose"}).complete
        assert not work_section(db, (9483, 9500), fields={"purchase"}).complete
        assert not requested_fields("Юу худалдаж авсан, ажил дууссан уу?")
        assert not requested_fields("Ямар бараа нийлүүлсэн бэ?")
