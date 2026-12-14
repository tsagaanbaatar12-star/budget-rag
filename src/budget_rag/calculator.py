"""Fixed arithmetic on explicit operands in a question. No lookup or model inference."""

from __future__ import annotations

import re
from dataclasses import dataclass
from decimal import Decimal, localcontext

from .sql_common import SqlResult

_SOURCE = ("Таны асуултад өгсөн тоонууд",)
_SCALE = {"мянга": 1_000, "мянган": 1_000, "сая": 1_000_000, "тэрбум": 1_000_000_000,
          "их наяд": 1_000_000_000_000}
_NUMBER = re.compile(
    r"(?<![\w.])(?P<value>(?:\d{1,3}(?:[ ,]\d{3})+|\d+)(?:[.,]\d+)?)"
    r"(?:\s*(?P<scale>их\s+наяд|тэрбум|сая|мянган?)(?=\b|аас|ас|ээс|ийн|ын|ыг|ийг|өөр|аар))?"
    r"(?:\s*(?P<money>төгрөг|төг|₮))?"
)
_YEAR = re.compile(r"\s*(?:он\w*\b|[,–-]\s*(?:19|20)\d{2}\b)")
_AVERAGE = re.compile(r"дундаж|дунджаар|нэг бүрд|тус бүрд")
_CHANGE = re.compile(r"\bөсөлт|\bөсс|\bөсөв|\bөсөх|нэмэгд|буур|буув|өөрчлөгд|зөрүү|ялгаа")
_PERCENT = re.compile(r"\bхувь|хувиар|хувийг|хувийн(?!\s+хэвш)|%")
_RATIO = re.compile(r"хэд(?:эн)?\s+дахин")
_SHARE_EXPLANATION = re.compile(r"(\d+(?:[.,]\d+)?)\s*(?:хувийг|%).*эзэл.*(?:илэрхийл|утга|тайлбар)")


@dataclass(frozen=True)
class Operand:
    value: Decimal
    money: bool
    after: str


def _operands(text: str) -> list[Operand]:
    values = []
    for match in _NUMBER.finditer(text):
        raw = match["value"].replace(" ", "")
        after = text[match.end():]
        scale = " ".join((match["scale"] or "").split())
        money = bool(scale or match["money"])
        if not money and re.fullmatch(r"(?:19|20)\d{2}", raw) and _YEAR.match(after):
            continue
        if re.fullmatch(r"\d{1,3}(?:,\d{3})+(?:\.\d+)?", raw):
            raw = raw.replace(",", "")
        value = Decimal(raw.replace(",", ".")) * _SCALE.get(scale, 1)
        values.append(Operand(value, money, after))
    return values


def _fmt(value: Decimal) -> str:
    return f"{value:,.2f}".rstrip("0").rstrip(".")


def _missing() -> SqlResult:
    return SqlResult("Энэ талаарх мэдээлэл одоогийн санд алга", ())


def _compute(text: str, first: Operand, second: Operand) -> SqlResult:
    a, b = first.value, second.value
    if _AVERAGE.search(text):
        # A head count can come before or after the total amount.
        if first.money == second.money:
            return _missing()
        total, count = (a, b) if first.money else (b, a)
        if not count or count != count.to_integral_value():
            return _missing()
        result = f"Нэг бүрд дунджаар **{_fmt(total / count)} төгрөг** ногдоно."
        formula = f"{_fmt(total)} төгрөг ÷ {_fmt(count)}"
    elif first.money != second.money:
        return _missing()
    elif _RATIO.search(text):
        if not a:
            return _missing()
        result = f"Хоёр дахь дүн эхний дүнг **{_fmt(b / a)} дахин** авсантай тэнцэнэ."
        formula = f"{_fmt(b)} ÷ {_fmt(a)}"
    elif _CHANGE.search(text):
        change = b - a
        direction = "өссөн" if change > 0 else "буурсан"
        if _PERCENT.search(text):
            if not a:
                return _missing()
            amount = f"{_fmt(abs(change) * 100 / a)}%"
            formula = f"({_fmt(b)} − {_fmt(a)}) ÷ {_fmt(a)} × 100"
        else:
            unit = " төгрөг" if first.money else ""
            amount = f"{_fmt(abs(change))}{unit}"
            formula = f"{_fmt(b)} − {_fmt(a)}"
            if first.money and abs(change) >= 1_000_000_000 and change % 10_000_000 == 0:
                amount = f"{_fmt(abs(change) / 1_000_000_000)} тэрбум төгрөг"
        result = f"Анхны дүнтэй харьцуулахад {direction} хэмжээ нь **{amount}**." if change else "Дүн өөрчлөгдөөгүй."
    elif _PERCENT.search(text):
        # “46 төслөөс 33” and “33 нь 46-ийн хэдэн хувь” have opposite operand orders.
        if re.match(r"\s*(?:нь\b|бол\b)", first.after) or re.match(r"-?(?:ийн|ын)\b", second.after):
            a, b = b, a
        if not a:
            return _missing()
        result = f"Нийт дүнгийн **{_fmt(b * 100 / a)}%** байна."
        formula = f"{_fmt(b)} ÷ {_fmt(a)} × 100"
    else:
        return _missing()
    return SqlResult(f"{result}\n\n{formula}", _SOURCE)


def is_calculation(question: str) -> bool:
    """Only explicit values can be operands. A year or project code is not an amount."""
    text = question.casefold()
    if not any(pattern.search(text) for pattern in (_AVERAGE, _CHANGE, _PERCENT, _RATIO)):
        return False
    if _SHARE_EXPLANATION.search(text):
        return True
    if re.search(r"\bут\s*\d|(?:19|20)\d\d[-./]\d{1,2}[-./]\d", text):
        return False
    if not re.search(r"\bхэд|зөрүү|дундаж|дунджаар|бодож|тооцоол|олно уу", text):
        return False
    return len(_operands(text)) >= 2


def calculate(question: str) -> SqlResult:
    """Use the numbers as supplied, without treating them as verified budget facts."""
    text = question.casefold()
    with localcontext() as context:
        context.prec = 48
        values = _operands(text)
        share = _SHARE_EXPLANATION.search(text)
        if any(v.value >= 10**30 for v in values):
            return _missing()
        if share and len(re.findall(r"\d\s*(?:хувийг|%)", text)) == 1:
            percent = Decimal(share[1].replace(",", "."))
            if not 0 <= percent <= 100 or re.search(r"[-−]\s*\d", text):
                return _missing()
            return SqlResult(f"Таны өгсөн хувиар нийт 100 төгрөг тутмын **{_fmt(percent)} төгрөг** нь "
                             f"тухайн хэсэгт, үлдсэн **{_fmt(100 - percent)} төгрөг** нь бусад хэсэгт ногдоно.",
                             _SOURCE)
        if len(values) != 2 or re.search(r"[-−]\s*\d", text) or re.search(r"\d\s*(?:хувь|%)", text):
            return _missing()
        return _compute(text, *values)
