"""Save and prepare selected Legalinfo provisions for the RAG corpus."""

from __future__ import annotations

import argparse
import hashlib
import json
import re
import urllib.request
from html.parser import HTMLParser

from .config import DATA_ROOT, PROJECT_ROOT

SOURCE_DIR = DATA_ROOT / "laws" / "rag"
CORPUS_NAME = "laws_and_policy.jsonl"
OUTPUT = DATA_ROOT / "research_dataset_v2/data/processed/rag" / CORPUS_NAME

# Selected articles and policy clauses about spending, services and oversight.
LAWS = (
    ("budget", "12254", "Төсвийн тухай хууль", (4, 5, 6, 14, 16, 22, 24, 27, 28, 29, 34, 46, 54)),
    ("glass", "10497", "Шилэн дансны тухай хууль", (4, 5, 6, 7, 8, 9)),
    ("culture", "16230709374521", "Соёлын тухай хууль", (5, 6, 7, 8, 11, 16, 21, 22, 23, 24, 25, 30, 32, 36, 37)),
    ("museum", "16160832622081", "Музейн тухай хууль", (4, 5, 6, 7, 8, 9, 14, 15, 18)),
    ("heritage", "10439", "Соёлын өвийг хамгаалах тухай хууль", (38, 41, 42, 47)),
    ("creative", "17140710682191", "Соёлын бүтээлч үйлдвэрлэлийг дэмжих тухай хууль", (5, 6, 7, 13, 15, 16)),
)
POLICIES = (
    ("vision", "211057", "Алсын хараа-2050", ("1.2", "1.4"), "2021–2050"),
    ("government", "17141368388631", "Засгийн газрын 2024–2028 оны үйл ажиллагааны хөтөлбөр",
     ("3.3.6",), "2024–2028"),
    ("five-year", "17434901846282", "Монгол Улсыг 2026–2030 онд хөгжүүлэх таван жилийн үндсэн чиглэл",
     ("2.1",), "2026–2030"),
)
_ARTICLE = re.compile(r"^(\d+)\s+(?:дүгээр|дугаар)\s+зүйл\s*\.\s*(.+)$", re.I)
_NUMBERED = re.compile(r"^(\d+(?:\.\d+)+)\s*\.\s*")
_OBJECTIVE = re.compile(r"^Зорилт\s+(\d+\.\d+)\s*\.", re.I)
_BLOCKS = {"br", "div", "p", "h1", "h2", "h3", "li", "td", "tr"}
_EXCLUDED = {"strike", "s", "del", "script", "style"}
# Keep a complete list of funding sources or functions alongside its introductory clause.
_LIST_PROVISIONS = {
    "culture": "32.2",
    "heritage": "41.1",
    "creative": "13.1",
    "museum": "7.1",
}


class _LawText(HTMLParser):
    """Keep inline text together and skip repealed passages marked by Legalinfo."""

    def __init__(self):
        super().__init__()
        self.parts: list[str] = []
        self.excluded: list[str] = []

    def handle_starttag(self, tag, attrs):
        if tag in _EXCLUDED:
            self.excluded.append(tag)
        if not self.excluded and tag in _BLOCKS:
            self.parts.append("\n")

    def handle_endtag(self, tag):
        if self.excluded and tag == self.excluded[-1]:
            self.excluded.pop()
        if not self.excluded and tag in _BLOCKS:
            self.parts.append("\n")

    def handle_data(self, data):
        if not self.excluded:
            self.parts.append(re.sub(r"\s+", " ", data))


_FUNDING_REQUEST = re.compile(r"эх\s+үүсвэр|юунаас\s+санхүүж", re.I)
_FUNDING_SUBJECTS = (
    (r"соёлын\s+өвийг\s+хамгаал|өв\s+соёлыг\s+хамгаал", "heritage"),
    (r"соёлын\s+үйл\s+ажиллагаа", "culture"),
)


def source_hint(question: str) -> str | None:
    """Find the named act or the law governing a question about statutory funding sources."""
    text = question.casefold().replace("–", "-").replace("—", "-")
    if re.search(r"\bаудит|хяналт[-\s]шалгалт|хэрэгжилтийн\s+тайлан", text):
        return None
    if re.search(r"засгийн\s+газрын.{0,45}2024\s*-\s*2028.{0,40}хөтөлбөр", text):
        return "LEGAL-government"
    if re.search(r"2026\s*-\s*2030.{0,45}таван\s+жилийн\s+үндсэн\s+чиглэл", text):
        return "LEGAL-five-year"
    for name, _, title, *_ in (*LAWS, *POLICIES):
        phrase = title.casefold().replace("–", "-")
        if phrase.endswith(" хууль"):
            phrase = phrase[:-1]  # case endings replace the soft sign
        if phrase in text:
            if name == "budget" and re.search(r"\b20\d{2}\s+оны\s+төсвийн\s+тухай\s+хуул", text):
                continue
            return f"LEGAL-{name}"
    if _FUNDING_REQUEST.search(text):
        for subject, name in _FUNDING_SUBJECTS:
            if re.search(subject, text):
                return f"LEGAL-{name}"
    return None


def requested_clause(question: str) -> str | None:
    provision = re.search(r"\b(\d+(?:\.\d+)+)(?=\s|[-–.,?]|$)", question)
    article = re.search(r"\b(\d+)\s+(?:дүгээр|дугаар)\s+зүйл", question, re.I)
    match = provision or article
    return match[1] if match else None


def main_lines(page: str) -> list[str]:
    """Read the main text tab. Amendment and comparison tabs are outside this slice."""
    start = page.index('id="bordered-tab1"')
    end = page.index('id="bordered-tab2"', start)
    parser = _LawText()
    parser.feed(page[page.index(">", start) + 1:end])
    return [" ".join(line.split()) for line in "".join(parser.parts).splitlines() if line.strip()]


def law_sections(lines: list[str], articles: tuple[int, ...]) -> list[tuple[str, str]]:
    selected = set(articles)
    found: set[int] = set()
    sections: list[tuple[str, str]] = []
    article, heading = 0, ""
    for line in lines:
        header = _ARTICLE.match(line)
        if header:
            article = int(header[1])
            heading = header[2]
            continue
        number = _NUMBERED.match(line)
        if article in selected and number and number[1].split(".", 1)[0] == str(article):
            sections.append((f"{number[1]} · {heading}", line))
            found.add(article)
    if found != selected:
        raise ValueError(f"Дараах зүйлээс хүчинтэй заалт олдсонгүй: {sorted(selected - found)}")
    return sections


def policy_sections(lines: list[str], name: str, clauses: tuple[str, ...]) -> list[tuple[str, str]]:
    sections = []
    if name == "vision":
        objective, phase = "", ""
        for line in lines:
            match = _OBJECTIVE.match(line)
            if match:
                objective, phase = match[1], ""
            if objective not in clauses or len(line) < 5:
                continue
            if "үе шат (" in line:
                phase = " · " + line
            sections.append((f"Зорилт {objective}{phase}", line))
    else:
        for line in lines:
            match = _NUMBERED.match(line)
            if match and any(match[1] == key or match[1].startswith(key + ".") for key in clauses):
                sections.append((match[1], line))
    if not sections:
        raise ValueError(f"{name}: бодлогын заалт олдсонгүй.")
    return sections


def _snapshot(name: str, law_id: str, *, download: bool) -> tuple[str, str]:
    url = f"https://legalinfo.mn/mn/detail?lawId={law_id}"
    path = SOURCE_DIR / f"{name}.html"
    if download or not path.is_file():
        request = urllib.request.Request(url, headers={"User-Agent": "Mozilla/5.0", "Accept": "text/html"})
        with urllib.request.urlopen(request, timeout=30) as response:
            page = response.read().decode("utf-8-sig")
        main_lines(page)  # keep the previous snapshot if the response is an error page
        tmp = path.with_suffix(".tmp")
        tmp.write_text(page, encoding="utf-8")
        tmp.replace(path)
    return url, path.read_text(encoding="utf-8")


def prepare(*, download: bool = False) -> int:
    SOURCE_DIR.mkdir(parents=True, exist_ok=True)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    records = []
    for name, law_id, title, articles in LAWS:
        url, page = _snapshot(name, law_id, download=download)
        sections = law_sections(main_lines(page), articles)
        parent = _LIST_PROVISIONS.get(name)
        for section, body in sections:
            if parent and section.startswith(parent + " · "):
                children = [text for label, text in sections if label.startswith(parent + ".")]
                body = "\n".join([body, *children])
            records.append(_record(name, title, url, section, body, "law", ""))
    for name, law_id, title, clauses, period in POLICIES:
        url, page = _snapshot(name, law_id, download=download)
        for section, body in policy_sections(main_lines(page), name, clauses):
            records.append(_record(name, title, url, section, body, "policy", period))
    ids = {record["chunk_id"] for record in records}
    if len(ids) != len(records):
        raise ValueError("Давхардсан заалт байна.")
    tmp = OUTPUT.with_suffix(".tmp")
    with tmp.open("w", encoding="utf-8") as handle:
        for record in records:
            handle.write(json.dumps(record, ensure_ascii=False) + "\n")
    tmp.replace(OUTPUT)
    return len(records)


def _record(name: str, title: str, url: str, section: str, body: str, kind: str, period: str) -> dict:
    key = hashlib.sha256((section + "\n" + body).encode("utf-8")).hexdigest()[:16]
    return {
        "source_id": f"LEGAL-{name}", "chunk_id": f"LEGAL-{name}:{key}", "document_title": title,
        "source_url": url, "page_or_section": section, "original_text": body,
        "content_type": kind, "fiscal_period": period,
        "local_file_path": str((SOURCE_DIR / f"{name}.html").relative_to(PROJECT_ROOT)),
    }


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--download", action="store_true", help="Refresh existing Legalinfo snapshots")
    print(f"{prepare(download=parser.parse_args().download)} заалт — {OUTPUT}")
