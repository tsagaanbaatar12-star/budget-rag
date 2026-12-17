"""Which payments a chat message asks to see one by one ("задаргаа нь?", "энэ төлбөрөөр юу хийсэн бэ?").

The recipient comes from a name in the message (copied from an answer, or its clear beginning), else from the last
answer. The year, month and payer come from the last answer, or from the message itself when it names the recipient
in full. An amount in the message is the citizen's quotation: it picks nothing and is never reused as a figure.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass, field, replace

from .recipients import company_candidates, company_key, company_marker, loose_key, named_payment, recipient_keys
from .routing import route_question
from .salary import _OTHER_MINISTRY
from .sql_common import PaymentRanking, PaymentScope, _YEAR, _match_parties
from .sql_transactions import MONTH, is_reported_rent_question, payment_rank_dimension

_ENDING = r"(?:ын|ийн|ны|ний|д|т|нд|аас|ээс|оос|өөс|наас|нээс|ноос|нөөс)?"
_DETAILS = re.compile(r"\bзад(?:аргаа|ал|ла)\w*|\bгүйлгээ(?:ний|г|нүүд\w*)?\s+(?:дэлгэрэнгүй|бүр|харуул|жагсаа|нэгбүрчлэн)",
                      re.I)
_WORK = re.compile(r"\b(?:ажлын нэр|(?<!төсвийн )гүйцэтгэлийн хувь|хүлээн авсан (?:огноо|өдөр)|хэзээ хүлээн авсан)\w*\b|"
                   r"\b(?:гэрээний\s+(?:дүн|үнэ|үни|дугаар|хуулбар|биелэлт|мэдээлэл)\w*|ямар\s+гэрээ|гэрээ\s+байгуулсан|"
                   r"гэрээ(?:г|ний\s+баримт)?\s+харуул\w*|тендерийн\s+(?:дүн|дугаар|үр\s+дүн|мэдээлэл)\w*|"
                   r"хүлээн\s+ав(?:сан|алтын)\s+акт\w*|гэрээ\s+дүгнэсэн\s+акт\w*|ажил\s+дууссан|ажлын\s+явц\w*|"
                   r"худалдан\s+авалтын\s+тайлан\w*|гүйцэтгэлийн\s+(?:тайлан|акт|баримт)\w*)\b|"
                   r"\b(?:юу|ямар\s+аж\w+)\s+(?:хийлгэ\w*|хийж\s+өг\w*|худалдаж\s+ав\w*)|"
                   r"\bямар\s+(?:үйлчилгээ|тендер|бараа|ажил)\s+(?:үзүүл|ав|нийлүүл|гүйцэтг)\w*|"
                   r"\bямар\s+ажлын\s+төлөө|\bюуны\s+төлөө|"
                   r"\bю(?:у|уг)\s+(?:хийсэн|хийв|хийжээ|гүйцэтгэсэн)\b|"
                   r"\bямар\s+(?:ажил|ажлыг|ажлууд|ажлуудыг)\s+(?:хийсэн|хийв|хийжээ|гүйцэтгэсэн)\b|"
                   r"\bюунд\s+(?:зарцуулсан|зориулсан|ашигласан)\b|"
                   r"\b(?:хийсэн|гүйцэтгэсэн)\s+аж(?:ил|л)\w*|\bажл(?:ын|уудын)\s+(?:гүйцэтгэл|үр\s+дүн)\w*", re.I)
_REFERENCE = re.compile(r"\b(?:энэ|эдгээр|тэр|тухайн|үүний|түүний|дээрх)\s+"
                        r"(?:төсөв|төсв|төлбөр|мөнг|гүйлгээ|хүлээн\s+авагч|байгууллаг|компани)\w*|\bүүгээр\b", re.I)
_OTHER_SCOPE = re.compile(r"бүх\s+(?:он|жил)|өмнөх\s+он|өнгөрсөн\s+он|өөр\s+төлөгч", re.I)
_MONEY = re.compile(r"төгрөг|мөнг|төлбөр|төлсөн|гүйлгээ|шилжүүл|₮", re.I)
_AMOUNT = re.compile(r"\b\d[\d ]*(?:их наяд|тэрбум|сая|мянга(?:н)?)?\s*(?:төгрөг\w*)?")
_MINISTRY = re.compile(r"\b(?:соёл спорт аялал жуулчлал залуучуудын )?яам(?!д)\w*")
_FILLER = re.compile(
    r"за|аа|харин|тэгвэл|тэгээд|мөн|бас|болон|ба|энэ|эдгээр|тэр|тухайн|үүний|түүний|дээрх|үүнийг|нь|юм|бэ|вэ|уу|үү|"
    r"гэж|гэсэн|байна|байсан|талаар\w*|тухай|ерөнхий|дэлгэрэнгүй|нэгбүрчлэн|бүр\w*|мэдээлэл|мэдээллийг|"
    r"харуул\w*|өг|өгөөч|өгнө|хэл|хэлээч|тайлбар\w*|жагсаа\w*|төлбөр\w*|гүйлгээ\w*|төсөв\w*|төсв\w*|мөнг\w*|төгрөг\w*|"
    r"хүлээн|авагч\w*|байгууллага|байгууллагын|компани\w*|яг|надад|та|он|онд|оны|д|т|ын|ийн|аас|ээс|хийх|хийсэн")


@dataclass(frozen=True)
class PaymentRequest:
    scope: PaymentScope
    recipient: str
    work: bool = False
    candidates: tuple[str, ...] = ()  # the recipients of the ranking it came from
    carried: bool = field(default=False, compare=False)  # the recipient or period comes from the last answer

    fields: frozenset[str] = frozenset()

    @property
    def ranking(self) -> PaymentRanking:
        return PaymentRanking(self.scope, self.candidates or (self.recipient,))


@dataclass(frozen=True)
class AskBack:
    message: str


def requested_fields(question: str) -> frozenset[str]:
    patterns = {
        "accepted_on": r"хүлээн авсан (?:огноо|өдөр)|хэзээ хүлээн авсан",
        "progress_pct": r"гүйцэтгэл(?:ийн| нь)? (?:хэдэн )?хув",
        "contract_mnt": r"гэрээний (?:дүн|үнэ|үни)",
        "work_name": r"ажлын нэр",
    }
    fields = {k for k, pattern in patterns.items() if re.search(pattern, question, re.I)}
    if not fields and re.search(r"юу худалдаж авсан|ямар ажлын төлөө мөнгө авсан", question, re.I):
        rest = re.sub(r"юу худалдаж авсан|ямар ажлын төлөө мөнгө авсан", "", question, flags=re.I)
        if not _WORK.search(rest) and not re.search(r"дуус|биел|хүлээ|гүйцэтг|нийлүүл|хийсэн", rest, re.I):
            fields.add("purchase" if "худалдаж" in question.lower() else "purpose")
    # A request for awards alone does not require a completion certificate.
    if re.search(r"ямар\s+тендер\s+авсан", question, re.I):
        fields.add("award")
    if fields and not fields.intersection({"purchase", "purpose"}):
        rest = re.sub(r"ямар\s+тендер\s+авсан", " ", question, flags=re.I)
        rest = re.sub("|".join(patterns.values()), " ", rest, flags=re.I)
        if _WORK.search(rest) or re.search(r"дууссан|биелсэн|хүлээлгэ|ажил хий|ажил гүйцэтгэ|гүйцэтгэсэн эсэх", rest, re.I):
            fields.add("completion")
    return frozenset(fields)


def asks_for_payments(question: str) -> bool:
    return bool(_DETAILS.search(question) or _WORK.search(question))


def asks_company_amount(question: str) -> bool:
    return bool(re.search(r"хэд(?:эн|ийг)?\s+(?:төгрөг|мөнгө|төлбөр)?\s*(?:авсан|төлсөн|шилжүүлсэн)", question, re.I))


def company_request(connection: sqlite3.Connection, question: str) -> PaymentRequest | AskBack | None:
    """Resolve a named supplier before a re-read can turn its work into a portfolio total."""
    work = bool(_WORK.search(question))
    explicit = named_payment(question)
    if not (work or _DETAILS.search(question) or asks_company_amount(question) or explicit and _MONEY.search(question)):
        return None
    if payment_rank_dimension(question) or re.search(r"журам|зөрч|дундаж|хэдэн\s+гүйлгээ", question, re.I):
        return None
    found = company_candidates(connection, question)
    if not found:
        if (explicit and not _REFERENCE.search(question)
                and (company_marker(question) or not _named(connection, question))):
            return _which(())
        return None
    years = set(map(int, _YEAR.findall(question)))
    months = set(map(int, MONTH.findall(question)))
    if len(years) > 1 or len(months) > 1 or _OTHER_SCOPE.search(question):
        return AskBack("Гүйлгээний задаргааг аль он, сараар харах вэ?")
    # Narrow spelling variants only for a single named supplier and explicit period.
    if len(found) > 1 and len({company_key(n) for n in found}) == 1 and years:
        period = str(next(iter(years))) + "-" + (f"{next(iter(months)):02d}" if months else "%")
        active = {n: v for n, v in found.items() if connection.execute(
            "SELECT 1 FROM transactions WHERE recipient_canonical=? AND report_month LIKE ? LIMIT 1",
            (n, period)).fetchone()}
        if len(active) == 1:
            found = active
    if len(found) > 1:
        return _which(found)
    recipient, spellings = next(iter(found.items()))
    rest = _without(loose_key(question), spellings)
    if _OTHER_MINISTRY.search(rest):
        return AskBack("Төлсөн байгууллагын нэрийг тодруулна уу.")
    _, payer = _match_parties(connection, rest)
    if not payer and re.search(r"\b(?:музей|театр|яам|номын сан)\w*", rest):
        return AskBack("Төлсөн байгууллагын нэрийг тодруулна уу.")
    scope = PaymentScope(next(iter(years), None), next(iter(months), None), payer, "",
                         is_reported_rent_question(question))
    return PaymentRequest(scope, recipient, work, fields=requested_fields(question))


def _recipient_names(connection: sqlite3.Connection, scope: PaymentScope | None = None) -> dict[str, str]:
    where, params = ["recipient_canonical <> ''"], []
    if scope and scope.payer:
        where, params = where + ["org_id = ?"], params + [scope.payer[0]]
    if scope and scope.year:
        where, params = where + ["report_month LIKE ?"], params + [f"{scope.year}-%"]
    return recipient_keys([row[0] for row in connection.execute(
        f"SELECT DISTINCT recipient_canonical FROM transactions WHERE {' AND '.join(where)}", params)])


def latin_names(connection: sqlite3.Connection, question: str) -> tuple[str, ...]:
    """Recipient names with Latin letters that stand in the question ("UNDP"): they are never converted."""
    query = f" {loose_key(question)} "
    return tuple(name for key, name in _recipient_names(connection).items()
                 if re.search(r"[a-z]{2}", key) and len(key) > 2 and f" {key} " in query)


def _named(connection: sqlite3.Connection, question: str, shown: tuple[str, ...] = ()) -> dict[str, set[str]]:
    """{recipient: the spellings found} for every full name in the question. A name inside a longer found name does
    not count. "Музей" or "Иргэн" is also somebody's name in the data, so a single word counts only when it stands
    in the last ranking or is written in capitals, as in the data."""
    query = loose_key(question)
    found = [(key, name) for key, name in _recipient_names(connection).items()
             if key and key in query and re.search(rf"(?<!\w){re.escape(key)}{_ENDING}(?!\w)", query)
             and (" " in key or name in shown or name.isupper() and re.search(rf"(?<!\w){re.escape(name)}", question))]
    result: dict[str, set[str]] = {}
    for key, name in found:
        if not any(key != other and f" {key} " in f" {other} " for other, _ in found):
            result.setdefault(name, set()).add(key)
    return result


def _beginning(connection: sqlite3.Connection, question: str, scope: PaymentScope) -> dict[str, set[str]]:
    """Recipients of the last answer's payments whose name begins with words of the question ("… МЭРГЭЖЛИЙН
    ХОЛБОО" without its legal form). The longest beginning wins, and several names with it are all returned."""
    query = f" {loose_key(question)} "
    best, result = 0, {}
    for key, name in _recipient_names(connection, scope).items():
        words = key.split()
        for count in range(len(words), 1, -1):
            start = " ".join(words[:count])
            if len(start) < 10 or count < best:
                break
            if re.search(rf" {re.escape(start)}{_ENDING} ", query):
                if count > best:
                    best, result = count, {}
                result.setdefault(name, set()).add(start)
                break
    return result


def _without(text: str, spellings: set[str]) -> str:
    for key in sorted(spellings, key=len, reverse=True):
        text = re.sub(rf"(?<!\w){re.escape(key)}{_ENDING}(?!\w)", " ", text)
    return text


def _understood(rest: str, scope: tuple[re.Pattern, ...] = (_YEAR, MONTH, _AMOUNT, _MINISTRY)) -> bool:
    """Nothing is left but the request itself: the message is about the last answer."""
    for pattern in (_WORK, _DETAILS, *scope):
        rest = pattern.sub(" ", rest)
    return all(_FILLER.fullmatch(word) for word in rest.split())


def without_subject(question: str) -> AskBack | None:
    """"Задаргаа нь?" with nothing before it: ask whose payments, instead of searching documents for the words."""
    return _which(()) if asks_for_payments(question) and _understood(loose_key(question), ()) else None


def _which(names) -> AskBack:
    shown = list(dict.fromkeys(filter(None, names)))
    if not shown:
        return AskBack("Гүйлгээний задаргааг харах хүлээн авагчийн бүтэн нэрийг бичнэ үү.")
    lines = "\n".join(f"- {name}" for name in shown[:10])
    return AskBack(f"Аль хүлээн авагчийн төлбөрийг асууж байна вэ? Нэрийг нь бичнэ үү.\n\n{lines}")


def follow_up(connection: sqlite3.Connection, question: str, ranking: PaymentRanking,
              recipient: str | None) -> PaymentRequest | AskBack | None:
    """The request of a message that continues the last payment answer; None when it is about something else."""
    requested = asks_for_payments(question)
    scope = ranking.scope
    found = _named(connection, question, ranking.recipients) or _beginning(connection, question, scope)
    spellings = set().union(*found.values()) if found else set()
    rest = _without(loose_key(question), spellings)
    short = _understood(rest)
    reference = bool(_REFERENCE.search(question))
    if not (requested and (found or short or reference)
            or short and (found or reference or _YEAR.search(question))):
        return None
    if len(found) > 1:
        return _which(found)
    if found:
        recipient = next(iter(found))
    elif not recipient:
        if len(ranking.recipients) != 1:
            return _which(ranking.recipients)
        recipient = ranking.recipients[0]

    years = {int(year) for year in _YEAR.findall(question)}
    months = {int(month) for month in MONTH.findall(question)}
    _, payer = _match_parties(connection, rest)
    if (years and years != {scope.year} or months and months != {scope.month} or payer and payer != scope.payer
            or _OTHER_SCOPE.search(question)):
        if found and len(years) == 1 and payer and not _OTHER_SCOPE.search(question):
            return standalone(connection, question)  # everything is named: a question of its own
        return AskBack("Энэ задаргаа өмнөх хариултын он, төлөгчөөр гарна. Өөр хугацаа эсвэл төлөгчийн "
                       "төлбөрийг тусад нь асууна уу.")
    return PaymentRequest(scope, recipient, bool(_WORK.search(question)), ranking.recipients, carried=True,
                          fields=requested_fields(question))


def standalone(connection: sqlite3.Connection, question: str, *, subject_only: bool = False) -> PaymentRequest | None:
    """A message that names the recipient in full and needs no earlier answer. `subject_only`: the message asks
    for a total ("… хэдийг төлсөн бэ?"), and the next one may ask for its payments."""
    if subject_only:
        if route_question(question).dataset != "transactions" or payment_rank_dimension(question):
            return None
    elif not (_DETAILS.search(question) or _WORK.search(question) and _MONEY.search(question)):
        return None
    found = _named(connection, question)
    years = {int(year) for year in _YEAR.findall(question)}
    months = {int(month) for month in MONTH.findall(question)}
    if len(found) != 1 or len(years) > 1 or len(months) > 1 or _OTHER_SCOPE.search(question):
        return None
    recipient, spellings = next(iter(found.items()))
    portfolio = {loose_key(row[0]) for row in connection.execute("SELECT org_name FROM organizations")}
    rest = _without(loose_key(question), spellings)
    if loose_key(recipient) in portfolio or _OTHER_MINISTRY.search(rest):
        return None  # it could be the payer as well: the ordinary templates read the case ending
    _, payer = _match_parties(connection, rest)
    scope = PaymentScope(next(iter(years), None), next(iter(months), None), payer, "",
                         is_reported_rent_question(question))
    return PaymentRequest(scope, recipient, bool(_WORK.search(question)), fields=requested_fields(question))


def merged(requests: list[PaymentRequest]) -> list[PaymentRequest]:
    """"Задаргаа нь? Юу хийсэн бэ?" asks twice about the same payments: one breakdown with both sections."""
    result: list[PaymentRequest] = []
    for request in requests:
        for number, other in enumerate(result):
            if (other.scope, other.recipient) == (request.scope, request.recipient):
                fields = other.fields | request.fields
                if fields and any(r.work and not r.fields for r in (other, request)):
                    fields = fields | {"completion"}
                result[number] = replace(other, work=other.work or request.work, fields=fields)
                break
        else:
            result.append(request)
    return result
