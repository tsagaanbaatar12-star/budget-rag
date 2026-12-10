"""The web app's «Нягтлах» tab (review.py): reasons and a source for every item, people's names hidden."""
from budget_rag import review

from conftest import MINISTRY, execution_row, org, tx

MUSEUM = org(43233, "Монголын театрын музей")
ORGS = [MINISTRY, MUSEUM]
FORBIDDEN = ("сэжиг", "зөрчил гаргасан", "хулгай", "авилга", "авлига")


def text_of(items):
    return " ".join(item.title + " " + " ".join(item.lines) for item in items).casefold()


def test_reporting_gap_names_the_org_year_with_reasons_and_its_source(load_transactions):
    months = [(43233, f"2025-{m:02d}", "no_form") for m in range(1, 13)]
    execution = [execution_row(43233, 2025, 1, "210304", "45000000")]
    connection = load_transactions([tx("2025-01", "6000000.00", "Х ХХК", org_id=4076)], orgs=ORGS,
                                   months=months, execution=execution)
    [item] = [i for i in review.reporting_gaps(connection, 2025) if i.title.startswith("Монголын театрын музей")]
    assert item.title == "Монголын театрын музей — 2025" and item.lines
    assert not any(line.startswith("Эх сурвалж:") for line in item.lines)  # the link is item.source


def test_a_doubtful_amount_is_listed_with_why_and_a_person_stays_hidden(load_transactions):
    rows = [tx("2025-03", "10000000.00", "Х ХХК", org_id=4076),
            tx("2025-05", "14742197014742196.00", "Б.Дулмаа", org_id=4076, row_no="2",
               description="Б.Дулмаа-д шагнал")]
    [item] = review.doubtful_payments(load_transactions(rows, orgs=ORGS))
    text = text_of([item])
    assert "14,742,197.0 тэрбум ₮" in item.title and "бичилтийн алдаа байж болзошгүй" in text
    assert "дулмаа" not in text and "хувь хүн" in text and item.source


def test_unusual_payments_are_numbered_masked_and_never_accuse(load_transactions):
    rows = [tx(f"2025-{m:02d}", f"{(m * 3 % 7 + 5) * 1_000_000}.00", f"Байгууллага {m % 5} ХХК", row_no=str(m))
            for m in range(1, 13)] * 3
    rows.append(tx("2025-12", "900000000.00", "О.Сараа", row_no="99", description="О.Сараа-д олгосон"))
    items = review.unusual_payments(load_transactions(rows), top=5)
    assert len(items) == 5 and items[0].title.startswith("#1 · ")
    text = text_of(items)
    assert "сараа" not in text and not any(word in text for word in FORBIDDEN)
    assert all(item.lines for item in items)


def test_readable_amounts():
    assert review.readable_amount(96_441_250) == "96.4 сая ₮"
    assert review.readable_amount(1_000_000_000) == "1.0 тэрбум ₮"
    assert review.readable_amount(250_000) == "250,000 ₮"
