"""Resumable, shared one-request-per-second queue for procurement reports and 1116 files."""
import argparse
import csv
import json
import os
import threading
import time
import urllib.request
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from uuid import UUID

from .collect_procurement import DOWNLOAD, FIELDS, write_rows
from .shilendans import Client, USER_AGENT, PORTAL_URL, month_lines, month_submission

_lock = threading.Lock()
_next = 0.0
# Portal legend: on time, late, amended, other (verify history), amended late.
CHECK_HISTORY = {1, 3, 8, 10, 11}


def request(url, headers, binary=False):
    global _next
    for attempt in range(3):
        with _lock:
            time.sleep(max(0, _next - time.monotonic()))
            _next = time.monotonic() + 1.01
        try:
            with urllib.request.urlopen(urllib.request.Request(url, headers=headers), timeout=50) as resp:
                body = resp.read(96 * 1024 * 1024 + 1)
                if len(body) > 96 * 1024 * 1024:
                    raise ValueError("oversize")
                return body if binary else body.decode()
        except urllib.error.HTTPError as exc:
            if exc.code not in (429, 503, 502, 504) or attempt == 2:
                raise
            with _lock:
                _next = max(_next, time.monotonic() + 30)
        except OSError:
            if attempt == 2:
                raise
            time.sleep(5)


def save(path, data):
    temp = path.with_suffix(".part")
    temp.write_bytes(data)
    os.replace(temp, path)


def files(raw):
    dest = raw / "p3" / "pdf"
    dest.mkdir(exist_ok=True)
    rows = [json.loads(s) for s in (dest.parent / "attachments.jsonl").read_text().splitlines()]
    rows.sort(key=lambda r: (r["register"] not in {"5160006", "3675513"}, r["period"][:4] != "2024", r["line"]))
    for uid in dict.fromkeys(str(UUID(u)) for r in rows for u in r["files"]):
        binary_path = dest / (uid + ".bin")
        if (dest / (uid + ".pdf")).exists() or (binary_path.exists() and binary_path.read_bytes().strip(b"\0")):
            continue
        try:
            body = request(DOWNLOAD + uid, {"User-Agent": USER_AGENT}, True)
            if not body.strip(b"\0") or b"<html" in body[:256].lower():
                raise ValueError("invalid file")
            ext = ".pdf" if b"%PDF-" in body[:1024] else ".bin"
            save(dest / (uid + ext), body)
            print("file", uid, len(body), flush=True)
        except (OSError, ValueError) as e:
            print("file_error", uid, str(e)[:100], flush=True)


def collect_year(client, dest, org, year, forms):
    groups = client.get("/reportFormOrganizationGroups/findGroupFormTypes", {"orgId": org, "year": year}, org)
    if not isinstance(groups, list):
        raise ValueError("group response")
    status = []
    collected = {f: [] for f in forms}
    for entry in groups:
        group = (entry.get("reportGroup") or entry)["id"]
        if not any(t["id"] == 2 for t in entry.get("reportFormTypes", [])):
            continue
        catalog = client.get("/reportFormOrganizationRecurrings/portal",
                             {"year": year, "reportGroupId": group, "reportFormTypeId": 2}, org)
        for period in catalog["data"]:
            for report in period.get("reportFormOrganizationRecurrings") or []:
                form, recurring = report["reportFormId"], report.get("id")
                if form not in forms or not recurring:
                    continue
                for slot in report.get("reportFormDatas") or []:
                    mo = slot["month"]
                    state, did = "slot_" + str(slot["type"]), None
                    if slot["type"] in CHECK_HISTORY:
                        state, did = month_submission(client, org, recurring, year, mo)
                    status.append([group, form, recurring, mo, state, did])
                    if state != "submitted" or not did:
                        continue
                    url = PORTAL_URL.format(org=org, year=year, group=group, rfor=recurring, rf=form, month=mo)
                    for line, cells in month_lines(client, org, recurring, did).items():
                        collected[form].append(dict(org=org, year=year, month=mo, form=form, data_id=did,
                            line=line, url=url, cells={k: cells.get(k, "") for k in FIELDS[form]}))
    for form, rows in collected.items():
        write_rows(dest / f"{org}-{year}-{form}.jsonl", rows)
    return status


def reports(raw):
    dest = raw / "p3"
    folder = dest / "coverage"
    folder.mkdir(exist_ok=True)
    client = Client(raw / "cache", delay_seconds=0, fetch=request)
    with (raw / "organizations.csv").open(encoding="utf-8-sig") as f:
        orgs = [int(r["org_id"]) for r in csv.DictReader(f)]
    orgs.sort(key=lambda i: i not in {20758, 33429, 40340, 47893, 47192, 33702, 13150, 4076})
    for forms in ((1354, 1351, 1831), (3553,)):
        for year in (2024, 2025, 2026, 2023):
            for org in orgs:
                out = folder / f"{org}-{year}-{forms[0]}.json"
                if out.exists():
                    # A previous collection checked only on-time submissions.
                    old = json.loads(out.read_text())
                    if not any(s[4] in {f"slot_{i}" for i in CHECK_HISTORY} for s in old):
                        continue
                try:
                    status = collect_year(client, dest, org, year, forms)
                    save(out, json.dumps(status).encode())
                except (KeyError, TypeError, OSError, RuntimeError, ValueError) as exc:
                    print("report_error", org, year, forms[0], type(exc).__name__, str(exc)[:120], flush=True)


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    args = parser.parse_args()
    (args.raw / "p3" / "download.done").unlink(missing_ok=True)
    with ThreadPoolExecutor(max_workers=2) as pool:
        jobs = [pool.submit(fn, args.raw) for fn in (files, reports)]
        jobs[0].result()
        (args.raw / "p3" / "download.done").touch()
        jobs[1].result()
