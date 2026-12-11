"""Mongolia's consolidated budget revenue by type (tax by tax), from the National Statistics Office.

The budget law (budget_law.py) only says which agency collects revenue, not how much VAT, income
tax or royalties bring in. The NSO table DT_NSO_0800_002V1 "МОНГОЛ УЛСЫН НЭГДСЭН ТӨСВИЙН ОРЛОГО, нэр
төрлийн ангиллаар, сараар, өссөн дүнгээр" (data from the Ministry of Finance) does. We save its
year-to-date ("Өссөн дүн") column for every month since FIRST_YEAR.

Mind what these numbers are, so they are never mixed with the law's figures (CLAUDE.md rule 5):
- scope: the consolidated budget (нэгдсэн төсөв: state and local budgets, the social and health
  insurance funds), not the state budget (улсын төсөв) of the law;
- status: actual revenue (гүйцэтгэл), not a plan; a month before December is part of a year.

The NSO lists the categories flat. TREE says which category is part of which; each one is checked
against the label the NSO gives at that position, so a changed table raises instead of mislabelling.
Parts that do not add up to their parent are kept as published; the answer names the difference.
Amounts are million MNT at the source.
"""
from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from decimal import Decimal
from pathlib import Path

from .config import DATA_ROOT

TABLE_ID = "DT_NSO_0800_002V1"
API_URL = ("https://data.1212.mn/api/v1/mn/NSO/Economy,%20environment/Government%20budget/"
           f"{TABLE_ID}.px")
PAGE_URL = ("https://data.1212.mn/pxweb/mn/NSO/NSO__Economy,%20environment__Government%20budget/"
            f"{TABLE_ID}.px/")
SAVED_FILE = DATA_ROOT / "national_revenue" / f"nso_{TABLE_ID}.json"
FIRST_YEAR = 2023
USER_AGENT = "budget-rag-research/0.1 (public transparency data; low request rate)"
SCOPE = "нэгдсэн төсөв"
STATUS = "гүйцэтгэл"
YEAR_TO_DATE = "Өссөн дүн"
TOTAL = "0"
BALANCED = "4"
TAX = "6"

# NSO category code -> (its label, the code it is part of). Codes without a value in the table
# (e.g. 5 "УРСГАЛ ОРЛОГО", 13, 39) are left out; their parts hang on the next level up.
TREE: dict[str, tuple[str, str | None]] = {
    "0": ("Нийт орлого ба тусламжийн дүн", None),
    "1": ("Ирээдүйн өв сан", "0"),
    "2": ("Тогтворжуулалтын сан", "0"),
    "3": ("Хуримтлалын сан", "0"),
    "4": ("Нийт тэнцвэржүүлсэн орлого ба тусламжийн дүн", "0"),
    "6": ("Татварын орлого", "4"),
    "7": ("Орлогын албан татвар", "6"),
    "8": ("Аж ахуйн нэгжийн орлогын албан татвар", "7"),
    "9": ("Хувь хүний орлогын албан татвар", "7"),
    "10": ("Зарим бүтээгдэхүүний үнийн өсөлтийн албан татвар", "7"),
    "11": ("Нийгмийн даатгалын орлого", "6"),
    "12": ("Хөрөнгийн/өмчийн албан татвар", "6"),
    "14": ("Нэмэгдсэн өртгийн албан татвар", "6"),
    "15": ("Дотоодын бараа, үйлчилгээний албан татвар", "14"),
    "16": ("Импортын барааны", "14"),
    "17": ("НӨАТ-ын буцаан олголт", "14"),
    "18": ("Онцгой албан татвар", "6"),
    "19": ("Дотоодын архины", "18"),
    "20": ("Дотоодын тамхины", "18"),
    "21": ("Автобензин, дизелийн түлшний", "18"),
    "22": ("Импортын архи, тамхины", "18"),
    "23": ("Импортын пивоны", "18"),
    "24": ("Суудлын автомашин", "18"),
    "25": ("Дотоодын пивоны", "18"),
    "26": ("Тусгай зориулалтын орлого", "6"),
    "27": ("Автобензин, дизелийн түлшний татвар", "26"),
    "28": ("Автотээврийн болон өөрөө явагч хэрэгслийн татвар", "26"),
    "29": ("Импортын барааны гаалийн албан татвар", "6"),
    "30": ("Экспортын гаалийн албан татвар", "6"),
    "31": ("Улсын тэмдэгтийн хураамж", "6"),
    "32": ("Ашигт малтмалын хайгуулын болон ашиглалтын тусгай зөвшөөрлийн төлбөр", "6"),
    "33": ("Ашигт малтмалын нөөц ашигласны төлбөр", "6"),
    "34": ("Улсын төсвийн хөрөнгөөр хайгуул хийсэн ордны нөхөн төлбөр", "6"),
    "35": ("Газрын төлбөр", "6"),
    "36": ("Ойгоос хэрэглээний мод, түлээ ашигласны төлбөр", "6"),
    "37": ("Агнуурын нөөц ашигласны төлбөр", "6"),
    "38": ("Агаарын бохирдлын төлбөр болон бусад татвар, хураамж", "6"),
    "40": ("Бусад татвар", "6"),
    "41": ("Хувьцааны ногдол ашиг", "48"),
    "42": ("Хүү, торгуулийн орлого", "48"),
    "43": ("Түрээсийн орлого", "48"),
    "44": ("Газрын тосны орлого", "48"),
    "45": ("Навигацын орлого", "48"),
    "46": ("Төсөвт газрын өөрийн орлого", "48"),
    "47": ("Бусад орлого", "48"),
    "48": ("Татварын бус орлого", "4"),
    "49": ("Нийтлэг татварын бус орлого", "48"),
    "50": ("ХӨРӨНГИЙН ОРЛОГО", "4"),
    "51": ("Тусламжийн орлого", "4"),
}

# --- local budgets (орон нутгийн төсөв), to tell which taxes reach the state budget -------------------
# The consolidated budget's taxes go to the state budget, to local budgets or to the social insurance
# fund. The NSO's yearly table of local budget revenue by type lets us take the local part out: property
# tax and land fees are wholly local, about half of income tax too (2023-2025), while VAT, excise,
# customs duties and royalties never appear in it. What is left after the local taxes and social
# insurance contributions is (approximately) the tax revenue of the state budget, which pays for the
# ministries — computed from two published tables, never published as such (answers say so).
LOCAL_TABLE_ID = "DT_NSO_0800_004V1"
LOCAL_API_URL = ("https://data.1212.mn/api/v1/mn/NSO/Economy,%20environment/Government%20budget/"
                 f"{LOCAL_TABLE_ID}.px")
LOCAL_PAGE_URL = ("https://data.1212.mn/pxweb/mn/NSO/NSO__Economy,%20environment__Government%20budget/"
                  f"{LOCAL_TABLE_ID}.px/")
LOCAL_SAVED_FILE = DATA_ROOT / "national_revenue" / f"nso_{LOCAL_TABLE_ID}.json"
LOCAL_TAX = "2"  # "Татварын орлого" of local budgets
SOCIAL_INSURANCE = "11"  # consolidated "Нийгмийн даатгалын орлого": goes to the social insurance fund
# consolidated tax type (TREE code) -> the same tax in the local table (its code), or None when the local
# table has no such category (the tax does not go to local budgets). Checked against the labels below.
STATE_TAX_LINES: dict[str, str | None] = {
    "14": "15",   # НӨАТ
    "7": "3",     # орлогын албан татвар
    "33": "22",   # ашигт малтмалын нөөц ашигласны төлбөр
    "29": None,   # импортын барааны гаалийн албан татвар
    "18": None,   # онцгой албан татвар
    "12": "13",   # хөрөнгийн албан татвар
    "35": "24",   # газрын төлбөр
    "31": "20",   # улсын тэмдэгтийн хураамж
}
LOCAL_LABELS = {
    "2": "Татварын орлого", "3": "Орлогын албан татвар", "13": "Хөрөнгийн/Өмчийн татвар",
    "15": "Нэмэгдсэн өртгийн албан татвар", "20": "Улсын тэмдэгтийн хураамж",
    "22": "Ашигт малтмалын нөөц ашигласны төлбөр", "24": "Газрын төлбөр",
}


@dataclass(frozen=True)
class LocalRow:
    year: int
    code: str
    item: str
    amount_million: Decimal
    updated: str


@dataclass(frozen=True)
class RevenueRow:
    period: str             # "YYYY-MM"; the amount covers January..that month
    code: str               # NSO category code (TREE)
    item: str
    parent_code: str        # '' for the grand total
    level: int              # 0 grand total, 1 its parts, 2 parts of balanced revenue, 3 tax types, 4 their parts
    amount_million: Decimal
    updated: str            # when the NSO last updated the table


def _level(code: str) -> int:
    parent = TREE[code][1]
    return 0 if parent is None else 1 + _level(parent)


def _http(url: str, body: bytes | None = None) -> str:
    headers = {"User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def collect(path: Path = SAVED_FILE, http: Callable[[str, bytes | None], str] = _http) -> Path:
    """Two requests: the table's description (which months exist), then the year-to-date values."""
    meta = json.loads(http(API_URL, None))
    variables = {variable["code"]: variable for variable in meta["variables"]}
    measure = variables["Үзүүлэлт"]
    year_to_date = measure["values"][measure["valueTexts"].index(YEAR_TO_DATE)]
    months = [code for code, label in zip(variables["Он"]["values"], variables["Он"]["valueTexts"])
              if int(label[:4]) >= FIRST_YEAR]
    query = {
        "query": [
            {"code": "Үзүүлэлт", "selection": {"filter": "item", "values": [year_to_date]}},
            {"code": "Он", "selection": {"filter": "item", "values": months}},
        ],
        "response": {"format": "json-stat2"},
    }
    body = http(API_URL, json.dumps(query).encode("utf-8"))
    parse_text(body)  # check before saving: a changed table must not replace a good file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def collect_local(path: Path = LOCAL_SAVED_FILE, http: Callable[[str, bytes | None], str] = _http) -> Path:
    """Two requests: the local budget table's description, then every category for years >= FIRST_YEAR."""
    meta = json.loads(http(LOCAL_API_URL, None))
    variables = {variable["code"]: variable for variable in meta["variables"]}
    years = [code for code, label in zip(variables["Он"]["values"], variables["Он"]["valueTexts"])
             if int(label[:4]) >= FIRST_YEAR]
    query = {
        "query": [
            {"code": "Үзүүлэлт", "selection": {"filter": "item", "values": variables["Үзүүлэлт"]["values"]}},
            {"code": "Он", "selection": {"filter": "item", "values": years}},
        ],
        "response": {"format": "json-stat2"},
    }
    body = http(LOCAL_API_URL, json.dumps(query).encode("utf-8"))
    parse_local_text(body)  # check before saving
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def parse_local(path: Path = LOCAL_SAVED_FILE) -> list[LocalRow]:
    return parse_local_text(path.read_text(encoding="utf-8"))


def parse_local_text(text: str) -> list[LocalRow]:
    """json-stat2 of DT_NSO_0800_004V1 -> one row per year and category that has a value."""
    data = json.loads(text)
    if data["extension"]["px"]["tableid"] != LOCAL_TABLE_ID:
        raise ValueError(f"ҮСХ-ны хүснэгт {LOCAL_TABLE_ID} биш байна.")
    dims, sizes = data["id"], data["size"]

    def labels(dim: str) -> list[tuple[str, str]]:
        category = data["dimension"][dim]["category"]
        return [(code, category["label"][code].strip()) for code in sorted(category["index"], key=category["index"].get)]

    categories, years = labels("Үзүүлэлт"), labels("Он")
    found = dict(categories)
    for code, label in LOCAL_LABELS.items():
        if found.get(code) != label:
            raise ValueError(f"ҮСХ-ны орон нутгийн ангилал өөрчлөгдсөн: {code} = '{found.get(code)}', хүлээсэн '{label}'.")
    position = {dim: i for i, dim in enumerate(dims)}
    strides = [1] * len(dims)
    for i in range(len(dims) - 2, -1, -1):
        strides[i] = strides[i + 1] * sizes[i + 1]
    updated = data.get("updated", "")[:10]
    rows = []
    for c, (code, label) in enumerate(categories):
        for y, (_, year) in enumerate(years):
            value = data["value"][c * strides[position["Үзүүлэлт"]] + y * strides[position["Он"]]]
            if value is not None:
                rows.append(LocalRow(int(year), code, label, Decimal(str(value)), updated))
    return rows


def parse(path: Path = SAVED_FILE) -> list[RevenueRow]:
    return parse_text(path.read_text(encoding="utf-8"))


def parse_text(text: str) -> list[RevenueRow]:
    """json-stat2 -> one row per month and category that has a value."""
    data = json.loads(text)
    if data["extension"]["px"]["tableid"] != TABLE_ID:
        raise ValueError(f"ҮСХ-ны хүснэгт {TABLE_ID} биш байна.")
    dims, sizes = data["id"], data["size"]

    def labels(dim: str) -> list[tuple[str, str]]:
        category = data["dimension"][dim]["category"]
        return [(code, category["label"][code]) for code in sorted(category["index"], key=category["index"].get)]

    measures = labels("Үзүүлэлт")
    if [label for _, label in measures] != [YEAR_TO_DATE]:
        raise ValueError(f"Зөвхөн '{YEAR_TO_DATE}' баганыг хадгална; ирсэн: {measures}")
    categories, months = labels("Ангилал"), labels("Он")
    for code, label in categories:
        if code in TREE and label.strip() != TREE[code][0]:
            raise ValueError(f"ҮСХ-ны ангилал өөрчлөгдсөн: {code} = '{label.strip()}', хүлээсэн '{TREE[code][0]}'.")
    # json-stat2 stores values in row-major order over the dimensions in data["id"].
    position = {dim: i for i, dim in enumerate(dims)}
    strides = [1] * len(dims)
    for i in range(len(dims) - 2, -1, -1):
        strides[i] = strides[i + 1] * sizes[i + 1]
    updated = data.get("updated", "")[:10]
    rows: list[RevenueRow] = []
    for c, (code, label) in enumerate(categories):
        for m, (_, month) in enumerate(months):
            value = data["value"][c * strides[position["Ангилал"]] + m * strides[position["Он"]]]
            if value is None:
                continue
            if code not in TREE:
                raise ValueError(f"ҮСХ-ны шинэ ангилал '{label.strip()}' ({code}) TREE-д алга.")
            parent = TREE[code][1]
            rows.append(RevenueRow(month, code, TREE[code][0], parent or "", _level(code),
                                   Decimal(str(value)), updated))
    return rows
