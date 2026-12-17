"""Private review queue for 1116 attachments. No OCR candidate enters a chat answer."""
import argparse
import hashlib
import json
import re
from collections import Counter
from datetime import date
from pathlib import Path

from .portfolio_collection import save

DATE = (r"(20\d\d)(?:[./-]|\s*оны\s+)(\d{1,2})"
        r"(?:[./-]|\s*(?:дугаар|дүгээр|-р)?\s*сарын\s+)(\d{1,2})(?!\d)")
FIELDS = {
    "work_name": r"гэрээний (?:нэр(?:, утга)?|утга)\s*[:| ]+(.{6,140}?)(?=\s+(?:\d{1,2}[.|]? )?гэрээний дугаар)",
    "contract_mnt": (r"г[эе]рээний\s*(?:нийт\s*)?(?:үнийн\s*)?(?:дүн|үнэ)|гэрээний дагуу гүйцэтгэх ажлын үнэ"),
    "progress_pct": (r"(?:ажлын|гэрээний|ажлуудын)\s+гүйцэтгэл(?:ийн хувь)?\s*[:| ]*"
                     r"(\d{1,3}(?:[.,]\d{1,2})?)\s*(?:%|хувь)"),
    "accepted_on": r"хүлээн авсан (?:огноо|өдөр)\s*[:| ]*" + DATE,
    "handed_over_on": r"хүлээлгэж өгсөн өдөр\s*[:| ]*" + DATE,
}
FIELDS["contract_mnt"] = (r"(?:" + FIELDS["contract_mnt"] + r")\s*[:| ]*"
                          r"(\d{1,3}(?:,\d{3})+|\d{5,13})(?![\d,.])")


def candidates(text):
    text = " ".join(text.split())
    # OCR may put the value of row 7 inside its two-line heading.
    text = re.sub(r"ажлын үр\s+" + DATE + r"(?:-ны|-ний)? өдөр [| ]*дүнг хүлээн авсан огноо",
                  r"хүлээн авсан огноо \1.\2.\3", text, flags=re.I)
    result = {}
    for field, pattern in FIELDS.items():
        for match in re.finditer(pattern, text, re.I):
            if field == "progress_pct" and re.match(
                    r"(?:тай|д)?\s*(?:биелэхэд|хүрэхэд|хүлээж авч|болсон үед)", text[match.end():], re.I):
                continue
            value = match[1]
            if field.endswith("_on"):
                try:
                    value = date(*map(int, match.groups())).isoformat()
                except ValueError:
                    continue
            elif field == "contract_mnt":
                value = int(value.replace(",", ""))
            elif field == "progress_pct":
                value = value.replace(",", ".")
                if float(value) > 100:
                    continue
            values = result.setdefault(field, [])
            if value not in values:
                values.append(value)
    return result


def extract(raw):
    folder = raw / "p3"
    counts = Counter()
    cache = {}
    output = []
    for link in map(json.loads, (folder / "ocr_links.jsonl").read_text().splitlines()):
        digest = link["sha256"]
        if digest not in cache:
            doc = json.loads((folder / "ocr" / (digest + ".json")).read_text())
            if doc["sha256"] != digest:
                raise ValueError("OCR digest mismatch")
            cache[digest] = [{"page": p["page"], "fields": fields} for p in doc["pages"]
                             if (fields := candidates(p["text"]))]
        matches = cache[digest]
        if not matches:
            continue
        path = folder / "pdf" / (link["uuid"] + ".pdf")
        if not path.exists():
            path = path.with_suffix(".bin")
        with path.open("rb") as src:
            if hashlib.file_digest(src, "sha256").hexdigest() != digest:
                raise ValueError("Attachment changed. Rebuild OCR and links.")
        counts.update({k for p in matches for k in p["fields"]})
        output.append(json.dumps(dict(link, candidates=matches), ensure_ascii=False))
    save(folder / "work_review.jsonl", "".join(line + "\n" for line in output).encode())
    print(len(output), dict(counts))


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("raw", type=Path)
    extract(parser.parse_args().raw)
