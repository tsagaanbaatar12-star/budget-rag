"""Public pointers to 1116 attachments and separately reported procurement records."""
import hashlib
import json
from functools import lru_cache
from pathlib import Path

from .recipients import company_key

CATALOG = Path(__file__).with_name("procurement.json")


def fingerprint(org, period, line, day, register, name, amount, description, url):
    """CSV row numbers can change on refresh. A correction invalidates an old review."""
    fields = [int(org), period, str(line), day, register, name, int(amount), description, url]
    return hashlib.sha256(json.dumps(fields, ensure_ascii=False).encode()).hexdigest()


@lru_cache(maxsize=1)
def _data():
    if not CATALOG.exists():
        return {"attachments": [], "procurements": [], "reviewed": {}}
    return json.loads(CATALOG.read_text(encoding="utf8"))


@lru_cache(maxsize=1)
def catalog():
    data = _data()
    return frozenset(data["attachments"]), tuple(data["procurements"]), data["reviewed"]


def separate_reports(rows, linked_ids):
    """Additional records for this buyer and supplier. Never attribute them to a payment."""
    keys = {(r.org, r.period[:4], r.register, company_key(r.recipient)) for r in rows}
    result = []
    for item in catalog()[1]:
        if (item["org"], str(item["year"]), item["register"], item["supplier"]) not in keys:
            continue
        if item["number"] and item["number"] in linked_ids:
            continue
        result.append(item)
    return result

LABELS = {"act": "акт", "report": "гүйцэтгэлийн тайлан", "contract": "гэрээ",
          "order": "тушаал, захирамж", "invoice": "нэхэмжлэх"}


def reviewed_reports(row):
    return _data().get("checked", {}).get(row.key, {}).get("reports", ())


def scan_note(row):
    check = _data().get("checked", {}).get(row.key)
    if check:
        pages = ", ".join(map(str, check["pages"]))
        return f"Хавсралтын {pages}-р хуудас. {check['note']}"
    scan = _data().get("scans", {}).get(row.key)
    if scan is None:
        return ""
    unit = "хүснэгт" if scan.get("sheet") else "хуудас"
    parts = [f"{LABELS[k]} ({page}-р {unit})" for k, page in scan["labels"].items() if k in LABELS]
    parts += [f"тендерийн дугаар {number} ({page}-р {unit})" for number, page in scan.get("ids", {}).items()]
    return "Текстээс таньсан тэмдэглэгээ · " + ", ".join(parts) if parts else "Текстийг уншсан. Агуулгыг нягтлах шаардлагатай."


def tender_comparisons(connection, rows):
    """Re-read every payment including any outside the question. Never change its scope."""
    from .payment_evidence import payments
    from .sql_common import _format_mnt

    selected = {row.key for row in rows}
    for item in _data().get("comparisons", []):
        keys = item["keys"]
        if not selected.intersection(keys):
            continue
        first = next(row for row in rows if row.key in keys)
        ids = tuple(r[0] for r in connection.execute(
            "SELECT csv_row FROM transactions WHERE org_id=? AND recipient_id=? AND report_month LIKE ? "
            "AND duplicate_of IS NULL AND non_spending=''", (first.org, first.register, first.period[:4] + "-%")))
        group = [p for p in payments(connection, ids) if p.key in keys]
        if len(group) != len(keys) or sum(p.amount for p in group) != item["amount"]:
            continue
        parts = " + ".join(f"[{p.day} · мөр {p.line}]({p.url}) {_format_mnt(p.amount)}" for p in group)
        source = f"[{item['number']} · 1831 маягт, мөр {item['line']}]({item['url']})"
        detail = ""
        if other := item.get("other"):
            detail = (f" Харин [3553 маягт, мөр {other['line']}, B багана]({other['url']}) "
                      f"{other['reported_mnt']:,} төгрөг гэж мэдээлсэн. Дүн зөрсөн тул гэрээг нягтлах шаардлагатай.")
        yield f"{item['note']} · {source} · {_format_mnt(item['amount'])}. {parts}{detail}"


def purchase_links(connection, rows):
    """Resolve every fingerprint again, keeping the answer within the selected period."""
    from .payment_evidence import payments
    from .sql_common import _format_mnt

    selected = {row.key: row for row in rows}
    for link in _data().get("purchase_links", ()):
        keys = set(link["keys"])
        active = keys.intersection(selected)
        if not active:
            continue
        first = selected[next(iter(active))]
        ids = tuple(r[0] for r in connection.execute(
            "SELECT csv_row FROM transactions WHERE org_id=? AND recipient_id=? AND report_month LIKE ? "
            "AND duplicate_of IS NULL AND non_spending=''", (first.org, first.register, first.period[:4] + "-%")))
        group = [p for p in payments(connection, ids) if p.key in keys]
        if not group or len(group) != len(keys):
            continue
        refs = []
        for item in link["reports"]:
            label = f"{item['month']}-р сар · маягт {item['form']}, мөр {item['line']}"
            if item["form"] == 1116:
                ids = tuple(r[0] for r in connection.execute(
                    "SELECT csv_row FROM transactions WHERE org_id=? AND report_month=? AND source_row_no=?",
                    (first.org, f"{first.period[:4]}-{item['month']:02}", item["line"])))
                if not ids or not any(p.key == item["key"] for p in payments(connection, ids)):
                    break
                label += f" · хавсралтын {item['page']}-р хуудас"
                refs.append(f"[{label}]({item['url']})")
                continue
            if item["number"]:
                label += " · " + item["number"]
            if item["amount"] is not None:
                label += " · " + _format_mnt(item["amount"])
            refs.append(f"[{label}]({item['url']})")
        if len(refs) != len(link["reports"]):
            continue
        selected_rows = ", ".join(f"{p.day} (мөр {p.line})" for p in group if p.key in active)
        yield active, link, selected_rows, refs


def purchase_pointers(rows):
    purchases = _data().get("purchases", {})
    for row in rows:
        if item := purchases.get(row.key):
            excerpt = f" · Тайланд «{item['excerpt']}»" if item.get("excerpt") else ""
            yield f"[{row.day} · 1116 мөр {row.line} → 3553 маягт, {item['line']}-р мөр]({item['url']}){excerpt}"
