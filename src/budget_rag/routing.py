from __future__ import annotations

import re
from dataclasses import dataclass
from typing import Literal


RouteKind = Literal["sql", "rag", "mixed", "unsupported_sql", "glossary"]

_AGGREGATION = re.compile(
    r"нийт|нийлбэр|дундаж|хамгийн\s+(их|бага)|эрэмб|top\s*\d*|average|sum|total|rank|ranking|сколько|средн",
    re.IGNORECASE,
)
_NUMBER_REQUEST = re.compile(
    r"хэд|хэдэн|дүн|төгрөг|сая|хувь|тоо|эрэмб|нийт|дундаж|average|sum|total|rank|\b20\d{2}\b",
    re.IGNORECASE,
)
_EXPLANATION = re.compile(
    r"гэж\s+(юу|юуг)|юу\s+гэсэн|тайлбар|журам|яагаад|хэрхэн|ямар\s+(утга|учир|ялгаа)|юу\s+вэ",
    re.IGNORECASE,
)
_TRANSACTION = re.compile(
    r"гүйлгээ|шилжүүл|төлсөн|төлбөр|хүлээн\s+авагч|компан|нийлүүлэгч|зарцуулсан|зарцуулалт"
    r"|үлдэгд\w*\s+(?:\S+\s+)?(?:буцаа|төвлөрүүл)"  # balance returns: "үлдэгдэл буцаасан"
    r"|орлог\w*\s+(?:\S+\s+)?төвлөрүүл",              # revenue passed on to the budget
    re.IGNORECASE,
)
# "Who received the most money?" asked with the verb ("мөнгө хүлээн авсан байгууллага") instead of
# the noun "хүлээн авагч". "Мөнгө" must come first: "төсөв хүлээн авсан", "санхүүжилт авсан" ask
# about budget allocations, which the payment table does not hold. Used for rankings only: a sum
# for a name the payment table does not know must not turn into the total of all payments.
_RECEIVED_MONEY = re.compile(r"мөнг\w*\s+(?:хүлээн\s+|хүлээж\s+)?ав(?:сан|даг)", re.IGNORECASE)
_RANKING = re.compile(r"хамгийн\s+(их|бага)|эрэмб|top\s*\d*|rank", re.IGNORECASE)
# "төсв" covers inflected forms where ө drops: төсвийн, төсвөөс, төсвөө (but not "төсөл" = project).
_BUDGET = re.compile(r"төсөв|төсв|урсгал\s+зардал|батлагдсан\s+хуули", re.IGNORECASE)
_INVESTMENT = re.compile(r"хөрөнгө\s+оруулалт|төслийн\s+код|төслийн\s+өртөг|хөрөнгө\s+оруулалтын\s+төсөл", re.IGNORECASE)
_DOCUMENT_SCOPE = re.compile(r"аудит|тайлан|журам|хууль|баримт|нэр\s+томьёо|шилэн\s+данс", re.IGNORECASE)


@dataclass(frozen=True)
class Route:
    kind: RouteKind
    dataset: str | None = None
    reason: str = ""


def route_question(question: str) -> Route:
    """Route known numeric domains to fixed SQL templates; never accept SQL from the model."""
    received_ranking = bool(_RANKING.search(question) and _RECEIVED_MONEY.search(question))
    transaction = bool(_TRANSACTION.search(question)) or received_ranking
    budget = bool(_BUDGET.search(question))
    investment = bool(_INVESTMENT.search(question))
    numeric = bool(_NUMBER_REQUEST.search(question))
    aggregate = bool(_AGGREGATION.search(question))
    explanation = bool(_EXPLANATION.search(question))
    document_scope = bool(_DOCUMENT_SCOPE.search(question))

    if not numeric and not aggregate:
        return Route("rag", reason="Нэр томьёо, журам эсвэл баримтын агуулга хайна.")
    if transaction:
        dataset = "transactions"
    elif budget and not investment:
        dataset = "budget"
    elif investment:
        dataset = "investment"
    else:
        dataset = None

    if aggregate and dataset is None:
        return Route(
            "unsupported_sql",
            reason="Нэгтгэх тоон өгөгдөл одоогийн бүтэцтэй хүснэгтүүдэд алга.",
        )
    if dataset is None:
        return Route("rag", reason="Нэг баримтад дурдсан тоог эх сурвалжаас хайна.")
    if dataset != "transactions" and re.search(r"дундаж|average|эрэмб|rank|хамгийн\s+(их|бага)", question, re.I):
        return Route("unsupported_sql", reason="Дундаж/эрэмбийн энэ асуултад тохирох бүрэн бүтэцтэй хүснэгт алга.")
    if explanation or (document_scope and not aggregate):
        return Route("mixed", dataset=dataset, reason="Тоог SQL-ээр, тайлбарыг баримтын хайлтаар хариулна.")
    return Route("sql", dataset=dataset, reason="Тоон хариуг урьдчилан тодорхойлсон SQL асуулгаар тооцно.")
