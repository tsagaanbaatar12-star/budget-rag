"""Collect public Shilendans purchase reports and payment attachment references for offline review."""
from __future__ import annotations

import argparse
import csv
import hashlib
import json
import os
import re
import time
import urllib.request
from collections import Counter
from pathlib import Path
from urllib.parse import parse_qs, urlsplit
from uuid import UUID

from .config import PUBLIC_INDEX_PATH
from .db import connect_readonly
from .procurement import fingerprint
from .recipients import company_key
from .privacy import mask_people, payment_description
from .shilendans import (Client, PORTAL_URL, PROXY_URL, USER_AGENT, month_lines, month_submission,
                         parse_amount, to_records)

# Allow-list by form. Column E of 3553 is a supplier address and must stay private.
FIELDS = {1351: "ABCDEFGHI", 1354: "ABCDEFGHIJKLMNO", 1831: "ABCDEFGJ", 3553: "ABCD"}
DOWNLOAD = PROXY_URL + "/gap-file-service/files/download?uuid="


def reports(client, org, year, forms, group=117):
    catalog = client.get("/reportFormOrganizationRecurrings/portal",
                         {"year": year, "reportGroupId": group, "reportFormTypeId": 2}, org)
    for period in catalog["data"]:
        for report in period.get("reportFormOrganizationRecurrings") or []:
            form, recurring = report["reportFormId"], report.get("id")
            if form not in forms or not recurring:
                continue
            for slot in report.get("reportFormDatas") or []:
                if slot["type"] not in (1, 3, 8, 10, 11):
                    continue
                month = slot["month"]
                status, data_id = month_submission(client, org, recurring, year, month)
                if status != "submitted" or not data_id:
                    continue
                url = PORTAL_URL.format(org=org, year=year, group=group, rfor=recurring, rf=form, month=month)
                for line, cells in month_lines(client, org, recurring, data_id).items():
                    yield dict(org=org, year=year, month=month, form=form, data_id=data_id, line=line,
                               url=url, cells={k: cells.get(k, "") for k in FIELDS[form]})


def write_rows(path, rows):
    temp = path.with_suffix(".part")
    count = 0
    with temp.open("w", encoding="utf8") as out:
        for row in rows:
            print(json.dumps(row, ensure_ascii=False), file=out)
            count += 1
    os.replace(temp, path)
    print(path.name, count, flush=True)


def collect(raw, orgs, years, forms):
    client = Client(raw / "cache")
    dest = raw / "p3"
    dest.mkdir(exist_ok=True)
    for org in orgs:
        for year in years:
            for form in forms:
                try:
                    write_rows(dest / f"{org}-{year}-{form}.jsonl", reports(client, org, year, [form]))
                except (OSError, RuntimeError, ValueError, KeyError) as exc:
                    print(org, year, form, type(exc).__name__, flush=True)


def attachment_ids(value):
    if not value:
        return []
    try:
        items = json.loads(value)
        if isinstance(items, dict):
            items = [items]
        return sorted({str(UUID(item["uuid"])) for item in items})
    except (KeyError, ValueError, TypeError, AttributeError):
        return []


def attachments(raw, counts):
    """Compare each CSV row to the saved 1116 cells. Never match by CSV position."""
    def offline(*args):
        raise FileNotFoundError("Missing cached report")

    client = Client(raw / "cache", fetch=offline, delay_seconds=0)
    previous = None
    with (raw / "transactions_portfolio.csv").open(encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            counts["rows"] += 1
            reg = row["recipient_id"]
            if not reg.isdigit() or len(reg) != 7:
                continue
            counts["organization"] += 1
            org, data, line = int(row["org_id"]), int(row["data_id"]), int(row["source_row_no"])
            recurring = int(parse_qs(urlsplit(row["source_url"]).query)["rfor"][0])
            if previous != (org, recurring, data):
                try:
                    cells = month_lines(client, org, recurring, data)
                except FileNotFoundError:
                    cells = {}
                year, month = map(int, row["report_month"].split("-"))
                records, _ = to_records(cells, org_id=org, year=year, month=month, recurring_id=recurring,
                                        data_id=data, group=int(parse_qs(urlsplit(row["source_url"]).query)["group"][0]))
                indexed = {r["source_row_no"]: r for r in records}
                previous = (org, recurring, data)
            cell = cells.get(line, {})
            if not cell:
                counts["uncached"] += 1
                continue
            uuids = attachment_ids(cell.get("L"))
            if not uuids:
                counts["invalid" if cell.get("L") else "absent"] += 1
                continue
            source_row = indexed.get(line, {})
            amount = parse_amount(row["amount_mnt"])
            if amount is None or any(source_row.get(k) != row[k] for k in (
                    "report_month", "recipient_id", "transaction_date", "date_blank", "amount_mnt",
                    "recipient_name", "transaction_description", "source_url")):
                counts["mismatch"] += 1
                continue
            counts["linked"] += 1
            yield dict(org=org, period=row["report_month"], data_id=data, line=line, register=reg,
                       day=row["transaction_date"], amount=int(amount * 100), recipient=row["recipient_name"],
                       description=row["transaction_description"], url=row["source_url"], files=uuids)


def download(dest, refs):
    """Download only UUIDs read from this supplier's published cells. Reuse a completed PDF."""
    dest.mkdir(exist_ok=True)
    for uid in sorted({u for row in refs for u in row["files"]}):
        path = dest / (str(UUID(uid)) + ".pdf")
        if not path.exists():
            time.sleep(1)
            try:
                request = urllib.request.Request(DOWNLOAD + str(UUID(uid)), headers={"User-Agent": USER_AGENT})
                with urllib.request.urlopen(request, timeout=45) as response:
                    body = response.read(64 * 1024 * 1024 + 1)
                if not body.startswith(b"%PDF-") or len(body) > 64 * 1024 * 1024:
                    print(uid, "unsupported or oversized")
                    continue
                temp = path.with_suffix(".part")
                temp.write_bytes(body)
                temp.replace(path)
            except OSError as exc:
                print(uid, type(exc).__name__)
                continue
        print(uid, hashlib.sha256(path.read_bytes()).hexdigest())


def payment_key(row):
    desc = payment_description(row["description"], row["recipient"], row["register"])
    return fingerprint(row["org"], row["period"], row["line"], row["day"], row["register"],
                       row["recipient"], row["amount"], desc, row["url"])


def public_reports(raw):
    """1354 carries registers. For 1831 require one corporate spelling and register per buyer/year."""
    suppliers = {}
    with (raw / "transactions_portfolio.csv").open(encoding="utf-8-sig") as source:
        for row in csv.DictReader(source):
            key = int(row["org_id"]), int(row["report_month"][:4]), company_key(row["recipient_name"])
            suppliers.setdefault(key, set()).add(row["recipient_id"])
    for path in sorted((raw / "p3").glob("*-*.jsonl")):
        for line in path.read_text(encoding="utf8").splitlines():
            report = json.loads(line)
            form, cells = report["form"], report["cells"]
            if form not in (1354, 1831):
                continue
            name, title, number = ((cells["J"], cells["C"], cells["B"]) if form == 1354
                                   else (cells["G"], cells["B"], cells["A"]))
            key = report["org"], report["year"], company_key(name)
            ids = suppliers.get(key, set())
            if len(ids) != 1 or not re.fullmatch(r"\d{7}", next(iter(ids))):
                continue
            register = next(iter(ids))
            if form == 1354 and cells["I"] != register:
                continue
            if not re.search(r"\b(?:ххк|хк)\b", name, re.I):
                continue
            title = re.sub(r"^\d{7,}\s*[-–]?\s*", "", title)
            if (len(title) < 6 or title.lower() in {"үйлчилгээ", "бараа материал"} or len(title) > 200
                    or mask_people(title) != title or re.search(r"[<>\[\]@]|\d{7,}", title)):
                continue
            if not re.fullmatch(r"[А-ЯӨҮЁ]{2,}/\d{8,12}(?:/\d{2}){0,2}", number):
                number = ""
            yield dict(org=key[0], year=key[1], supplier=key[2], register=register, title=title, number=number,
                       form=form, line=report["line"], url=report["url"])


def verified_552(folder, published, documents):
    """Bind the reviewed payment, monthly report row and exact PDF on each export."""
    payments_by_key = {p.key: p for p in published}
    valid = {}
    for doc in documents:
        if not doc.report_552 or not (payment := payments_by_key.get(doc.payment_key)):
            continue
        year, month = re.search(r"ry=(\d{4}).*&rm=(\d+)$", doc.report_552).groups()
        report = folder / f"{payment.org}-{year}-552-{month}.json"
        if not report.is_file():
            continue
        url, rows = json.loads(report.read_text())
        row = rows.get(str(doc.report_line))
        if url != doc.report_552 or not row:
            continue
        digest = hashlib.sha256(json.dumps(row, sort_keys=True).encode()).hexdigest()
        if digest != doc.report_digest:
            continue
        attachment = json.loads(row["F"])
        uid = attachment["uuid"]
        if attachment["id"] != doc.data_id or doc.url.split("#")[0] != DOWNLOAD + uid:
            continue
        pdf = folder / (uid + ".pdf")
        if pdf.is_file() and hashlib.sha256(pdf.read_bytes()).hexdigest() == doc.sha256:
            valid[payment.key] = [url, doc.report_line, digest, doc.data_id, doc.url, doc.sha256]
    return valid


def export(raw, refs, path, index=PUBLIC_INDEX_PATH):
    from .payment_evidence import load_documents, payments

    with connect_readonly(index) as db:
        ids = tuple(r[0] for r in db.execute("SELECT csv_row FROM transactions WHERE length(recipient_id)=7"))
        published = [r for i in range(0, len(ids), 500) for r in payments(db, ids[i:i+500])]
    keys = {r.key for r in published}
    suppliers = {(r.org, r.period[:4], r.register, company_key(r.recipient)) for r in published}
    refs = [row for row in refs if payment_key(row) in keys]

    # A replacement attachment or submission requires another review even if the amount did not change.
    reviewed = {d.payment_key: d for d in load_documents() if d.sha256}
    valid = {}
    for row in refs:
        key = payment_key(row)
        if key in reviewed:
            doc = reviewed[key]
            if doc.data_id != row["data_id"] or doc.url.split("#")[0] not in {DOWNLOAD + u for u in row["files"]}:
                continue
            pdf = raw / "p3" / "pdf" / (doc.url.split("uuid=")[1].split("#")[0] + ".pdf")
            if not pdf.is_file() or hashlib.sha256(pdf.read_bytes()).hexdigest() != doc.sha256:
                continue
            valid[key] = doc.sha256
    data = {"form552": verified_552(raw / "p3" / "extra19", published, load_documents()),
            "attachments": sorted({payment_key(row) for row in refs}), "reviewed": valid,
            "procurements": [item for item in public_reports(raw) if
                             (item["org"], str(item["year"]), item["register"], item["supplier"]) in suppliers]}
    path.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf8")
    print("Attachment pointers", len(data["attachments"]), "Separate reports", len(data["procurements"]))


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    group = parser.add_mutually_exclusive_group()
    group.add_argument("--org", type=int, nargs="+")
    group.add_argument("--portfolio", action="store_true", help="Collect the entire local organization roster")
    parser.add_argument("--year", type=int, nargs="+")
    parser.add_argument("--forms", type=int, choices=list(FIELDS), nargs="+", default=list(FIELDS))
    parser.add_argument("--pdf", help="Download attachments for this organization register")
    parser.add_argument("--index", type=Path, default=PUBLIC_INDEX_PATH)
    parser.add_argument("--export", type=Path, help="Write a candidate catalog for review before publishing")
    args = parser.parse_args()
    if args.portfolio:
        with (args.raw / "organizations.csv").open(encoding="utf-8-sig") as stream:
            args.org = sorted({int(row["org_id"]) for row in csv.DictReader(stream)})
    if bool(args.org) != bool(args.year):
        parser.error("Use --org and --year together")
    out = args.raw / "p3"
    out.mkdir(exist_ok=True)
    counts = Counter()
    refs = list(attachments(args.raw, counts))
    write_rows(out / "attachments.jsonl", refs)
    print(counts)
    if args.pdf:
        download(out / "pdf", (r for r in refs if r["register"] == args.pdf
                               and (not args.org or r["org"] in args.org and int(r["period"][:4]) in args.year)))
    if args.org:
        collect(args.raw, args.org, args.year, args.forms)
    if args.export:
        export(args.raw, refs, args.export, args.index)


if __name__ == "__main__":
    main()
