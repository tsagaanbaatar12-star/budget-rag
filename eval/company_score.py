"""Offline comparison. Run from root with PYTHONPATH=src:tests python eval/company_score.py OUT.csv."""
import argparse
import csv
import json
import re
from collections import Counter
from pathlib import Path

from test_company_questions import CASES, OFFLINE, PUBLIC_INDEX_PATH, answer_turn, check, connect_readonly

ROOT = Path(__file__).parent
GOLD = json.loads((ROOT / "company_evidence.json").read_text())
MISSING = "Энэ талаарх мэдээлэл одоогийн санд алга"


def cases():
    for i, (q, rows) in enumerate(CASES, 1):
        yield f"C{i:02}", q, rows, ()
    with (ROOT / "company100.csv").open() as stream:
        for item in csv.DictReader(stream):
            ids = item["csv_rows"]
            yield (item["id"], item["question"], None if ids == "ask" else tuple(map(int, ids.split())),
                   tuple(map(int, item["review_rows"].split())))


def snapshot(db):
    results = {}
    for key, question, expected, _ in cases():
        answer, route, _ = answer_turn(db, OFFLINE, question)
        ok = route.dataset == "transactions"
        if key.startswith("C"):
            try:
                check(db, question, expected)
                ok = True
            except AssertionError:
                ok = False
        results[key] = [answer.short, answer.details, answer.partially_answered, ok]
    return results


def money(amount):
    return f"{amount // 100:,}.{amount % 100:02d}"


def score(case, result):
    key, q, ids, review = case
    text, details, partial, ok = result
    main, _, warning = text.partition("**Нягтлах**")
    scores = dict(id=key, question=q, passed=int(ok), partial=int(partial),
                  work='', contract='', paid='', progress='', sources='', accepted='')
    if not ids:
        if key.startswith("N"):
            scores["passed"] = int("регистр" in text and "CSV мөр" not in text and "төгрөг" not in text)
        return scores
    rows = [GOLD[str(i)] for i in ids]
    expected = [r for r in rows if "work" in r]
    actual = sorted(map(int, re.findall(r"CSV мөр (\d+)\]", main)))
    matching = sorted(ids) == actual
    lines = [next((s for s in main.splitlines() if f"CSV мөр {i}]" in s), "") for i in ids]
    paid = matching and money(sum(r["amount"] for r in rows)) in details and all(
        money(r["amount"]) in line for r, line in zip(rows, lines))
    sources = matching and all(r["url"] in line for r, line in zip(rows, lines))
    scores.update(paid=int(paid), sources=int(sources))
    if key.startswith("C") and not re.search("хий|ажил|үйлчилгээ|тендер|нийлүүл|худалдаж|hiil|hiis", q, re.I):
        return scores
    # Score the work facts within each cited passage, not numbers elsewhere in the response.
    # A secondary citation (e.g. the balance act on an advance) is not the primary
    # source of that block. Match only the document on the heading line.
    passages = text.partition("**Хийсэн ажлын гүйцэтгэл**")[2].split("\n- ")
    blocks = [next((b for b in passages if r["document"] in b.partition("\n")[0]), "")
              for r in expected]
    scores["sources"] = int(sources and all(blocks))
    for field, label, fmt in (("work", "Ажлын нэр", "{}"), ("price", "Гэрээний нийт дүн", "{:,} төгрөг"),
                              ("progress", "Баримтад заасан гүйцэтгэл", "{}%"),
                              ("accepted", "Хүлээн авсан огноо", "{}")):
        facts = [(r[field], block) for r, block in zip(expected, blocks) if r[field] not in ("", None)]
        if facts:
            scores["contract" if field == "price" else field] = int(all(
                f"{label} · {fmt.format(value)}" in block for value, block in facts))
    if key.startswith("N"):
        missing_ok = all(label + " · " + MISSING in text for term, label, field in (
            ("хувь", "Гүйцэтгэлийн хувь", "progress"), ("огноо", "Хүлээн авсан огноо", "accepted"))
            if term in q and scores[field] == "")
        scores["passed"] = int(ok and missing_ok and scores["work"] == 1 and scores["contract"] == 1
                               and all(scores[k] != 0 for k in ("paid", "sources", "progress", "accepted"))
                               and all(f"CSV мөр {i}]" in warning for i in review))
    return scores


def evaluate(data, output):
    results = [score(case, data[case[0]]) for case in cases()]
    with output.open("w", encoding="utf-8-sig", newline="") as stream:
        writer = csv.DictWriter(stream, fieldnames=results[0])
        writer.writeheader()
        writer.writerows(results)
    for group in ("C", "N"):
        subset = [r for r in results if r["id"].startswith(group)]
        print(group, {k: dict(Counter(r[k] for r in subset)) for k in list(results[0])[2:]})
        print("failed", [r["id"] for r in subset if not r["passed"]])


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("out", type=Path)
    args = parser.parse_args()
    with connect_readonly(PUBLIC_INDEX_PATH) as connection:
        evaluate(snapshot(connection), args.out)
