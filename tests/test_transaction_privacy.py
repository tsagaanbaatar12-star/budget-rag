"""The public index redacts transactions before writing the downloadable SQLite file."""

from contextlib import closing
from pathlib import Path

from budget_rag.db import connect_readonly, publish_index
from budget_rag.privacy import HIDDEN_RECIPIENT_PREFIX, payment_description
from budget_rag.sql_answers import answer_sql
from conftest import tx


def test_public_index_redacts_all_recipient_fields_and_preserves_groups(load_transactions, tmp_path):
    account = "MN04 1234 5678 9012 3456"
    register = "АБ00112233"
    first, second = "Сорилт Наранболд", "Сорилт Туяаболд"
    company = "Нийлүүлэгч ХХК"
    db = load_transactions([
        tx("2025-01", "9000000", first, description=f"{first}-д шагнал. {register}"),
        tx("2025-02", "9000000", first),
        tx("2025-03", "9000000", second, description=f"{second}-д шагнал"),
        tx("2025-04", "8000000", account, description=f"Данс {account}"),
        tx("2025-05", "7000000", company, description="Утас: 9911-2233. Түрээс"),
    ])
    row = db.execute("SELECT csv_row FROM transactions ORDER BY csv_row").fetchone()[0]
    with db:
        db.execute("UPDATE transactions SET recipient_id='person:0123456789ab' WHERE csv_row=?", (row,))
        db.execute("UPDATE transactions SET recipient_id=? WHERE recipient_name=?", (account, account))
    fields = "csv_row, amount_100th_mnt, source_url, duplicate_of, non_spending"
    expected = [tuple(r) for r in db.execute(f"SELECT {fields} FROM transactions ORDER BY csv_row")]

    source = Path(db.execute("PRAGMA database_list").fetchone()[2])
    target = tmp_path / "public.sqlite3"
    assert publish_index(source, target)["private_rows"] == 4
    with closing(connect_readonly(target)) as copy:
        assert copy.execute("PRAGMA quick_check").fetchone()[0] == "ok"
        assert [tuple(r) for r in copy.execute(f"SELECT {fields} FROM transactions ORDER BY csv_row")] == expected
        labels = [r[0] for r in copy.execute("SELECT recipient_canonical FROM transactions ORDER BY csv_row")]
        assert labels[0] == labels[1]
        assert len(set(labels[:4])) == 3
        assert all(label.startswith(HIDDEN_RECIPIENT_PREFIX) for label in labels[:4])
        assert labels[-1] == company

    for value in (first, second, "Наранболд", "Туяаболд", register, account, "person:0123456789ab", "9911-2233"):
        assert value.encode() not in target.read_bytes()


def test_transaction_answers_mask_sensitive_values_with_a_local_index(load_transactions):
    account = "MN041234567890123456"
    db = load_transactions([tx("2025-01", "9000000", "Б.Туршилт", description=f"Шагнал Б.Туршилт. {account}")])
    result = answer_sql(db, "transactions", "2025 онд хамгийн их мөнгө хүлээн авсан нь хэн бэ?")
    shown = result.text + result.summary
    assert "Туршилт" not in shown and "нууцалсан" in shown
    assert account not in payment_description(f"Шагнал Б.Туршилт. {account}", "Б.Туршилт", "")
