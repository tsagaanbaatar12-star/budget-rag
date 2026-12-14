import json

import pytest

from budget_rag import population


def _table(values, places=(("0", "Улсын дүн"), ("1", "Баруун бүс"), ("181", "    Завхан"), ("511", "    Улаанбаатар"))):
    kinds = [("0", "Бүгд"), ("1", "Хот"), ("2", "Хөдөө")]
    years = [("0", "2025")]

    def dim(items):
        return {"category": {"index": {code: i for i, (code, _) in enumerate(items)},
                             "label": {code: label for code, label in items}}}
    return json.dumps({
        "extension": {"px": {"tableid": population.TABLE_ID}}, "updated": "2025-04-13T00:00:00Z",
        "id": ["Хүм амын тоо", "Бүс", "Он"], "size": [3, len(places), 1],
        "dimension": {"Хүм амын тоо": dim(kinds), "Бүс": dim(list(places)), "Он": dim(years)},
        "value": values,
    })


def test_parse_keeps_aimags_and_checks_sums(monkeypatch):
    monkeypatch.setattr(population, "AIMAG_COUNT", 1)
    # all: country 300, region 100 (dropped), Zavkhan 100, Ulaanbaatar 200; urban; rural
    rows = population.parse_text(_table([300, 100, 100, 200, 250, 50, 50, 200, 50, 50, 50, 0]))
    found = {(row.place, row.area): row.people for row in rows}
    assert found[("Завхан", "all")] == 100 and found[("Улаанбаатар", "rural")] == 0
    assert ("Баруун бүс", "all") not in found and rows[0].updated == "2025-04-13"


def test_parse_refuses_parts_that_do_not_add_up(monkeypatch):
    monkeypatch.setattr(population, "AIMAG_COUNT", 1)
    with pytest.raises(ValueError, match="улсын дүнтэй"):
        population.parse_text(_table([301, 100, 100, 200, 250, 50, 50, 200, 51, 50, 50, 0]))
    monkeypatch.undo()
    with pytest.raises(ValueError, match="аймаг"):
        population.parse_text(_table([300, 100, 100, 200, 250, 50, 50, 200, 50, 50, 50, 0]))  # 21 expected
