"""Population of each aimag and Ulaanbaatar, from the National Statistics Office (owner, 2026-12-14).

The investment annexes say where a project is built (sql_investments.investment_by_place_answer); without
the number of people there, "is it fair between the city and the countryside?" cannot even be approached.
The NSO table DT_NSO_0300_004V1 "ХҮН АМЫН ТОО, бүс, аймаг/нийслэл, хот/хөдөөгөөр" gives the year-end
population by aimag, split into urban (хот) and rural (хөдөө). We keep the country, the 21 aimags and
Ulaanbaatar for years >= FIRST_YEAR; the four regions (бүс) are sums of their aimags and are left out.
"""
from __future__ import annotations

import json
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass
from pathlib import Path

from .config import DATA_ROOT

TABLE_ID = "DT_NSO_0300_004V1"
API_URL = ("https://data.1212.mn/api/v1/mn/NSO/Population,%20household/1_Population,%20household/"
           f"{TABLE_ID}.px")
PAGE_URL = ("https://data.1212.mn/pxweb/mn/NSO/NSO__Population,%20household__1_Population,%20household/"
            f"{TABLE_ID}.px/")
SAVED_FILE = DATA_ROOT / "population" / f"nso_{TABLE_ID}.json"
FIRST_YEAR = 2023
USER_AGENT = "budget-rag-research/0.1 (public transparency data; low request rate)"
COUNTRY = "Улсын дүн"
CAPITAL = "Улаанбаатар"
AREAS = {"Бүгд": "all", "Хот": "urban", "Хөдөө": "rural"}
AIMAG_COUNT = 21
_KIND, _PLACE, _YEAR = "Хүм амын тоо", "Бүс", "Он"  # the NSO's dimension codes, typo included


@dataclass(frozen=True)
class PopulationRow:
    year: int
    place: str    # "Улсын дүн", "Улаанбаатар" or an aimag
    area: str     # all / urban / rural
    people: int
    updated: str  # when the NSO last updated the table


def _http(url: str, body: bytes | None = None) -> str:
    headers = {"User-Agent": USER_AGENT}
    if body is not None:
        headers["Content-Type"] = "application/json"
    request = urllib.request.Request(url, data=body, headers=headers)
    with urllib.request.urlopen(request, timeout=60) as response:
        return response.read().decode("utf-8")


def collect(path: Path = SAVED_FILE, http: Callable[[str, bytes | None], str] = _http) -> Path:
    """Two requests: the table's description (which years exist), then every place and area since FIRST_YEAR."""
    meta = json.loads(http(API_URL, None))
    variables = {variable["code"]: variable for variable in meta["variables"]}
    years = [code for code, label in zip(variables[_YEAR]["values"], variables[_YEAR]["valueTexts"])
             if int(label[:4]) >= FIRST_YEAR]
    query = {
        "query": [
            {"code": _KIND, "selection": {"filter": "item", "values": variables[_KIND]["values"]}},
            {"code": _PLACE, "selection": {"filter": "item", "values": variables[_PLACE]["values"]}},
            {"code": _YEAR, "selection": {"filter": "item", "values": years}},
        ],
        "response": {"format": "json-stat2"},
    }
    body = http(API_URL, json.dumps(query).encode("utf-8"))
    parse_text(body)  # check before saving: a changed table must not replace a good file
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(body, encoding="utf-8")
    return path


def parse(path: Path = SAVED_FILE) -> list[PopulationRow]:
    return parse_text(path.read_text(encoding="utf-8"))


def parse_text(text: str) -> list[PopulationRow]:
    """json-stat2 -> one row per year, place and area that has a value; checks that the aimags add up."""
    data = json.loads(text)
    if data["extension"]["px"]["tableid"] != TABLE_ID:
        raise ValueError(f"ҮСХ-ны хүснэгт {TABLE_ID} биш байна.")
    dims, sizes = data["id"], data["size"]

    def labels(dim: str) -> list[tuple[str, str]]:
        category = data["dimension"][dim]["category"]
        return [(code, category["label"][code]) for code in sorted(category["index"], key=category["index"].get)]

    kinds, places, years = labels(_KIND), labels(_PLACE), labels(_YEAR)
    if {label.strip() for _, label in kinds} != set(AREAS):
        raise ValueError(f"ҮСХ-ны хот/хөдөөгийн ангилал өөрчлөгдсөн: {kinds}")
    # The aimags and the capital are indented under their region; the country and the regions are not.
    kept = [(i, label.strip()) for i, (_, label) in enumerate(places)
            if label.startswith(" ") or label.strip() == COUNTRY]
    if len(kept) != AIMAG_COUNT + 2:
        raise ValueError(f"{AIMAG_COUNT} аймаг, нийслэл, улсын дүн хүлээсэн, {len(kept) - 1} газар ирэв.")
    position = {dim: i for i, dim in enumerate(dims)}
    strides = [1] * len(dims)
    for i in range(len(dims) - 2, -1, -1):
        strides[i] = strides[i + 1] * sizes[i + 1]
    updated = data.get("updated", "")[:10]
    rows: list[PopulationRow] = []
    for k, (_, kind) in enumerate(kinds):
        for p, place in kept:
            for y, (_, year) in enumerate(years):
                value = data["value"][k * strides[position[_KIND]] + p * strides[position[_PLACE]]
                                      + y * strides[position[_YEAR]]]
                if value is not None:
                    rows.append(PopulationRow(int(year), place, AREAS[kind.strip()], int(value), updated))
    _check_sums(rows)
    return rows


def _check_sums(rows: list[PopulationRow]) -> None:
    """The aimags and the capital add up to the country, and urban + rural to the whole, in every year."""
    people = {(row.year, row.place, row.area): row.people for row in rows}
    for year in {row.year for row in rows}:
        for area in AREAS.values():
            parts = sum(value for (y, place, a), value in people.items() if y == year and a == area and place != COUNTRY)
            whole = people.get((year, COUNTRY, area))
            if whole is not None and parts != whole:
                raise ValueError(f"{year}: аймгуудын хүн ам ({parts}) улсын дүнтэй ({whole}) таарахгүй ({area}).")
        for (y, place, a), value in people.items():
            if y == year and a == "all" and (y, place, "urban") in people and (y, place, "rural") in people:
                if people[(y, place, "urban")] + people[(y, place, "rural")] != value:
                    raise ValueError(f"{year} {place}: хот + хөдөө нийт хүн амтай таарахгүй.")
