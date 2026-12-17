"""Reconcile private reports against the active public index. Never publish scan text."""
from __future__ import annotations

import argparse
import hashlib
import json
import re
from collections import Counter, defaultdict
from pathlib import Path

from .collect_procurement import export, payment_key
from .config import PUBLIC_INDEX_PATH
from .db import connect_readonly
from .payment_evidence import payments
from .recipients import company_key
from .shilendans import parse_amount

# Only publish a label and page. OCR can misread a number, a decision or a person's name.
LABELS = (
    ("act", r"гэрээ\s+дүгнэ(?:х|сэн)\s+акт|ажил\w*\s+хүлээн\s+ав(?:ах|сан)\s+акт"),
    ("report", r"(?:ажлын|гэрээний)\s+гүйцэтгэлийн\s+тайлан|ажлын\s+явцын\s+тайлан"),
    ("contract", r"(?:ажил\s+гүйцэтгэх|нийлүүлэх|худалдан\s+авах|үйлчилгээ\s+үзүүлэх)\s+гэрээ"),
    ("order", r"тушаал|захирамж"),
    ("invoice", r"нэхэмжлэх"),
)
NUMBER = re.compile(r"(?<!\w)[А-ЯӨҮЁ]{2,12}/\d{8,12}(?:/\d{2}){0,2}(?![\w/-])")


def classify(pages):
    labels = {}
    numbers = {}
    for page in pages:
        text = page["text"]
        for code, pattern in LABELS:
            if code not in labels and re.search(pattern, text[:650], re.I):
                labels[code] = page["page"]
        for number in NUMBER.findall(text.upper()):
            numbers.setdefault(number, page["page"])
    return labels, numbers


# Exact phrases only, reviewed in form 3553 column A. Do not publish free text,
# addresses, invoice references, or convert progress percentages into amounts.
PURCHASE_PHRASES = (
    "ҮИБНаадам гэрээт  ажил үлдэгдэл", "ҮИБНаадам гэрээт ажил үлдэгдэл",
    "Гэрээт ажлын санхүүжилт/тендер", "Компьютер, принтерийн үнэ шилжүүлэв",
    "Компьютер принтер ус шүүгч", "МБАТНаадмын тамирчдын байрны зардал",
    "МБАТНаадмын тамирчдын хоолны зардал", "Тендерийн гүйцэтгэл 30%",
    "Удирдлага,машинууд,зөөврийн хайрцаг,дашлайт шаардлагатай хэрэгсэлүүд",
    "Зөөвөрийн болон агуулахын зориулалттай тохижуулсан кнтр",
    "Нүүдэлчин ДСФ-н тайзны зураг төсөл болон барих тавих",
    "бие засах зориул-1, агуулахын зориулалт2 континер",
    "хулдаасан хэвлэл", "Бүжгийн спорт лед дэлгэц түрээс", "уртын дуу лед дэлгэц түрээс",
    "тэмцээний мэдээ түгээх зардал", "Хэвлэл мэдээлэл түгээх",
    "Улаанбаатар мөнгөн шөнө-2024 тоглолт", "Улаанбаатар Мөнгөн шөнө", "хөгжмийн зэмсэг",
)


def purchase_key(org, month, name, amount):
    return org, month, company_key(name), amount


def purchase_candidates(folder, rows):
    """One-to-one buyer/month/company/amount match. Only a candidate, never completion evidence."""
    payments_by_key = defaultdict(list)
    for row in rows:
        if row.register.isdigit() and len(row.register) == 7:
            payments_by_key[purchase_key(row.org, row.period, row.recipient, row.amount)].append(row)
    reports_by_key = defaultdict(list)
    for path in sorted(folder.glob("*-3553.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            info = json.loads(line)
            cells = info["cells"]
            amount = parse_amount(cells["C"])
            if amount is None or not amount.is_finite() or amount <= 0 or amount * 100 != (amount * 100).to_integral():
                continue
            period = f"{info['year']}-{info['month']:02d}"
            key = purchase_key(info["org"], period, cells["D"], int(amount * 100))
            if key in payments_by_key:
                reports_by_key[key].append(info)
    for key, matches in reports_by_key.items():
        if len(matches) != 1 or len(payments_by_key[key]) != 1:
            continue
        row, info = payments_by_key[key][0], matches[0]
        title = " ".join(info["cells"]["A"].split())
        if not title or key[2] == "" or not info["url"].startswith("https://shilendans.gov.mn/organization/"):
            continue
        pointer = dict(url=info["url"], line=info["line"])
        for phrase in PURCHASE_PHRASES:
            if re.search(r"(?<!\w)" + re.escape(phrase) + r"(?!\w)", title, re.I):
                pointer["excerpt"] = phrase
                break
        yield row.key, pointer


def checked_note(check, ref, uid, digest, folder):
    """Only retain an assessment for the exact attachment reviewed on this submission."""
    if not check or check["data_id"] != ref["data_id"] or check["sha256"] != digest:
        return None
    if check["file_key"] != hashlib.sha256(uid.encode()).hexdigest():
        return None
    pdf = folder / "pdf" / (uid + ".pdf")
    if not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != digest:
        return None
    result = {field: check[field] for field in ("status", "note", "pages")}
    for link in check.get("reports", []):
        report = reviewed_report(link, ref, folder)
        if report:
            result.setdefault("reports", []).append(report)
    return result


def reviewed_report(link, ref, folder):
    """Revalidate both sources. Never carry a review across a revised procurement row."""
    year = int(ref["period"][:4])
    form = link["form"]
    path = folder / f"{ref['org']}-{year}-{form}.jsonl"
    if not path.is_file():
        return None
    matches = [r for r in map(json.loads, path.read_text(encoding="utf8").splitlines())
               if (r["org"], r["year"], r["form"], r["month"], r["line"]) ==
               (ref["org"], year, form, link["month"], link["line"])]
    if len(matches) != 1:
        return None
    row = matches[0]
    if hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest() != link["digest"]:
        return None
    result = dict(form=form, line=row["line"], url=row["url"], note=link["note"])
    if form == 3553 and link.get("compare_amount") and row["cells"]["B"].isdigit():
        result["reported_mnt"] = int(row["cells"]["B"])
    if "number" in link:
        if form != 1831 or row["cells"]["A"] != link["number"] or not row["cells"]["D"].isdigit():
            return None
        result.update(number=link["number"], amount=int(row["cells"]["D"]) * 100)
    if "lot" in link:
        cells = row["cells"]
        lot = rf"(?i)багц[ №-]*{link['lot']}(?![0-9])"
        if (form != 1354 or not ref["register"] or cells["I"] != ref["register"]
                or not cells["B"] or cells["B"] not in ref["description"]
                or not all(re.search(lot, text) for text in (ref["description"], cells["C"], cells["K"]))
                or cells["G"] != cells["L"] or not cells["L"].isdigit()):
            return None
        result["contract_mnt"] = int(cells["L"])
    return result


def purchase_links(folder, by_row, refs):
    """Publish only reviewed combinations of unchanged payments and procurement rows."""
    attachments = {payment_key(r): r for r in refs}
    rules = Path(__file__).with_name("purchase_links.json")
    for rule in json.loads(rules.read_text(encoding="utf8")):
        keys = rule["keys"]
        if not keys or len(set(keys)) != len(keys) or not all(k in by_row for k in keys):
            continue
        group = [by_row[k] for k in keys]
        first = group[0]
        if not first.register or len({(p.org, p.register, p.period[:4]) for p in group}) != 1:
            continue
        reports = []
        for source in rule["sources"]:
            form = source["form"]
            if form == 1116:
                other = by_row.get(source["key"])
                ref = attachments.get(source["key"])
                uid = source["uid"]
                if (not other or not ref or first.org != other.org or rule["kind"] != "conflict"
                        or ref["data_id"] != source["data_id"] or uid not in ref["files"]):
                    break
                pdf = folder / "pdf" / (uid + ".pdf")
                if not pdf.exists() or hashlib.sha256(pdf.read_bytes()).hexdigest() != source["digest"]:
                    break
                reports.append(dict(form=form, line=other.line, url=other.url, page=source["page"],
                                    month=int(other.period[5:]), key=other.key))
                continue
            file = folder / f"{first.org}-{first.period[:4]}-{form}.jsonl"
            if not file.is_file():
                break
            matches = [r for r in map(json.loads, file.read_text().splitlines())
                       if r["line"] == source["line"] and r["url"] == source["url"]]
            if len(matches) != 1:
                break
            row = matches[0]
            if hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest() != source["digest"]:
                break
            cells = row["cells"]
            if form != 1354 and company_key(cells["D" if form == 3553 else "G"]) != company_key(first.recipient):
                break
            if form == 1354 and cells["I"] != first.register:
                break
            number = {1354: "K", 1831: "A"}.get(form)
            amount = cells[{1354: "L", 1831: "D", 3553: "B"}[form]]
            reports.append(dict(form=form, line=row["line"], url=row["url"], month=row["month"],
                                number=cells[number] if number else "",
                                amount=int(amount) * 100 if amount.isdigit() else None))
        if reports and len(reports) == len(rule["sources"]):
            yield dict(keys=keys, kind=rule["kind"], title=rule["title"], note=rule["note"], reports=reports)


def build(raw, index, path):
    folder = raw / "p3"
    refs = list(map(json.loads, (folder / "attachments.jsonl").read_text().splitlines()))
    export(raw, refs, path, index)
    data = json.loads(path.read_text())
    dest = folder / "ocr"
    manifest = json.loads((dest / "files.json").read_text())
    permitted = set(data["attachments"])
    by_hash = {}
    assessments = json.loads(Path(__file__).with_name("payment_checks.json").read_text(encoding="utf8"))
    checked = {}
    scan = {}
    stats = Counter()
    audit = []
    with connect_readonly(index) as db:
        ids = tuple(x[0] for x in db.execute("SELECT csv_row FROM transactions WHERE length(recipient_id)=7"))
        rows = [row for i in range(0, len(ids), 500) for row in payments(db, ids[i:i+500])]
    by_row = {row.key: row for row in rows}
    for ref in refs:
        key = payment_key(ref)
        for uid in ref["files"]:
            digest = manifest.get(uid, {}).get("sha256")
            if not digest or not (dest / (digest + ".json")).is_file():
                stats["not_read"] += 1
                continue
            if digest not in by_hash:
                document = json.loads((dest / (digest + ".json")).read_text())
                if document["sha256"] != digest:
                    raise ValueError("OCR digest mismatch")
                pages = document["pages"]
                stats.update(p["method"] for p in pages)
                stats["blank_pages"] += sum(not p["text"].strip() for p in pages)
                by_hash[digest] = (*classify(pages), any(p["text"].strip() for p in pages),
                                   any(p["method"] == "sheet" for p in pages))
            labels, numbers, readable, sheet = by_hash[digest]
            stats["read" if readable else "empty"] += 1
            audit.append(dict(key=key, uuid=uid, sha256=digest, labels=labels, numbers=numbers,
                              data_id=ref["data_id"], line=ref["line"], report=ref["url"]))
            if key not in permitted or key in data["reviewed"] or not readable:
                continue
            assessment = checked_note(assessments.get(key), ref, uid, digest, folder)
            if assessment:
                checked[key] = assessment
            row = by_row[key]
            evidence = {"labels": labels}
            if sheet:
                evidence["sheet"] = True
            # OCR numbers only corroborate the public report. Require the complete identifier and matching parties.
            for item in data["procurements"]:
                if (item["number"] in numbers and item["org"] == row.org and item["register"] == row.register
                        and item["year"] == int(row.period[:4]) and item["supplier"] == company_key(row.recipient)):
                    evidence.setdefault("ids", {})[item["number"]] = numbers[item["number"]]
            scan[key] = evidence
    (folder / "ocr_links.jsonl").write_text("".join(json.dumps(v, ensure_ascii=False) + "\n" for v in audit))
    data["scans"] = scan
    # A blank payment description cannot establish a purpose. Show the arithmetic
    # only if both reported payments still carry the same verified schedule.
    verified = data["reviewed"]
    for key, note in checked.items():
        pair = assessments[key].get("pair")
        if not pair:
            continue
        first, other = by_row[key], by_row.get(pair["key"])
        if (other and first.key != other.key and not first.description and first.register
                and (first.org, first.register) == (other.org, other.register)
                and verified.get(other.key) == assessments[key]["sha256"]
                and first.amount + other.amount == pair["total_mnt"] * 100):
            note.setdefault("reports", []).append(dict(
                form=1116, line=other.line, url=other.url,
                note=(f"{pair['title']} · уг хоёр мөрийн нийлбэр {pair['total_mnt']:,} төгрөг "
                      "нь ижил хавсралтын бодит гүйцэтгэлийн дүнтэй таарсан. "
                      "Энэ нь тус бүрийн зориулалт, хүлээн авалтыг батлахгүй.")))
    comparisons = []
    for link in json.loads(Path(__file__).with_name("payment_comparisons.json").read_text(encoding="utf8")):
        keys = link["keys"]
        if not all(k in by_row for k in keys) or len(set(keys)) != len(keys):
            continue
        group = [by_row[k] for k in keys]
        first = group[0]
        if not first.register or len({(p.org, p.register, p.period[:4]) for p in group}) != 1:
            continue
        report = reviewed_report(link, dict(org=first.org, period=first.period), folder)
        if report and sum(p.amount for p in group) == report["amount"]:
            if "comparison" in link:
                other = reviewed_report(dict(link["comparison"], compare_amount=True), dict(org=first.org, period=first.period), folder)
                if other and "reported_mnt" in other:
                    report["other"] = other
            comparisons.append(dict(report, keys=keys))
    data["comparisons"] = comparisons
    data["purchase_links"] = list(purchase_links(folder, by_row, refs))
    data["checked"] = checked
    data["purchases"] = dict(purchase_candidates(folder, rows))
    stats.update(files=len(by_hash), scans=len(scan), candidates=len(data["purchases"]),
                 identifier_matches=sum(bool(s.get("ids")) for s in scan.values()))
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print(dict(stats))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    parser.add_argument("out", type=Path)
    parser.add_argument("--index", type=Path, default=PUBLIC_INDEX_PATH)
    args = parser.parse_args()
    build(args.raw, args.index, args.out)
