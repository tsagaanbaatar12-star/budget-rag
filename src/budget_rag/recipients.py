"""Recipient-name normalization for Shilendans transactions.

The same organization is often typed differently in Shilendans reports
("ДБҮЭГ", "ДБҮЭГазар", "Дипломат байгууллагын үйлчилгээ эрхлэх газар").
If we sum by the raw text, totals per recipient are wrong.

Two simple rules:
1. Ignore letter case and extra spaces ("ЗГБНҮГазар" == "ЗГБНҮГАЗАР").
2. Map known spellings to one canonical name using ALIASES below.

Only add an alias when there is evidence that both spellings are the same
organization (same recurring amount, an abbreviation that matches letter by
letter, or the full name written in the transaction description). Write the
evidence in a comment. Never guess.
"""
from __future__ import annotations

import re
import sqlite3
from dataclasses import dataclass


def name_key(name: str) -> str:
    """Comparison key: lower case, single spaces, no surrounding punctuation."""
    return " ".join(name.casefold().split()).strip(" .,")


# spelling -> canonical name. Keys are compared with name_key().
ALIASES: dict[str, str] = {
    # Evidence: same monthly rent 18,747,120 MNT under all three spellings;
    # ДБҮЭГ = Д-Б-Ү-Э-Г initials of the full name.
    "ДБҮЭГ": "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    "ДБҮЭГазар": "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    # Evidence: ССАЖЗЯ = initials of Соёл, Спорт, Аялал Жуулчлал, Залуучуудын Яам.
    # ("ССАЖЗЯ Ахмадын сан" is a separate fund account and is NOT merged.)
    "ССАЖЗЯам": "Соёл, спорт, аялал жуулчлал, залуучуудын яам",
    "СОЁЛ СПОРТ АЯЛАЛ ЖУУЛЧЛАЛ ЗАЛУУЧУУДЫН ЯАМ": "Соёл, спорт, аялал жуулчлал, залуучуудын яам",
    # Evidence: the transaction description names "ЭХ БҮРДЭН ХХК".
    "Эхбүрдэн": "Эх бүрдэн ХХК",
    # Evidence: obvious typo ("НҮБ-ы.н") of the UNFPA Mongolian name.
    "НҮБ-ы.н Хүн амын сан": "НҮБ-ын Хүн амын сан",
    # ---- Added 2026-12-09 from the 2022-2026 Shilendans download. Evidence for each:
    # the same registration number as the canonical name AND the same words
    # (cut short, grammatical "-г", or the full legal form written out).
    # Register 5112303:
    "Дипломат байгууллагын үйлчилгээ": "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    "Дипломат байгууллагын үйлчилгээг": "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    "Дипломат байгууллагын үйлчилгээг эрхлэх газар": "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    "ДИПЛОМАТ БАЙГУУЛЛАГЫН ҮЙЛЧИЛГЭЭГ ЭРХЛЭХ ГАЗАР ТӨРИЙН ӨМЧИТ ААТҮГАЗАР":
        "Дипломат байгууллагын үйлчилгээ эрхлэх газар",
    # Register 5340659; ЗГБНҮГазар = initials З-Г-Б-Н-Ү + "газар".
    "ЗГБНҮГазар": "Засгийн газрын байруудын нийтлэг үйлчилгээний газар",
    # Register 9081496; УТҮГ is the legal form (улсын төсөвт үйлдвэрийн газар).
    "Засгийн газрын авто бааз УТҮГ": "Засгийн газрын авто бааз",
    # Register 9081569; "н.с" marks one of the museum's accounts, not another body.
    "ҮНДЭСНИЙ ТҮҮХИЙН МУЗЕЙ Н.С": "Үндэсний түүхийн музей",
    # Register 9111891; БТСУХороо = initials Б-Т-С-У + "хороо".
    "БТСУХороо": "Биеийн тамир, спортын улсын хороо",
    "Биеийн тамир, спортын улсын хороо н.с": "Биеийн тамир, спортын улсын хороо",
    # Register 6594204; initials of the ministry (see ССАЖЗЯам above).
    "ССАЖЗЯ": "Соёл, спорт, аялал жуулчлал, залуучуудын яам",
    # Register 9000001; the same text with a stray leading colon.
    ": Багцын гүйлгээ": "Багцын гүйлгээ",
    # NOT merged on purpose (same register, but a different name -> probably a
    # typing error at the source; listed in docs/data_collection.md for review):
    # "Соёлын яам" (the ministry's name before 2024; owner decided 2026-12-09: keep it separate),
    # "Биеийн тамир спортын газар",
    # "ТЗГАБААЗ", "UNDP", and the company pairs under 2789655, 6638341, 6718043.
}

_ALIAS_BY_KEY = {name_key(spelling): canonical for spelling, canonical in ALIASES.items()}

# Company-type words written after the name: "Цэц тэнгэр ХХК" vs "Цэц тэнгэр".
_LEGAL_FORM = re.compile(r"(?:\s+(?:ххк|хк|төхк|төүг|онөүг|тбб|ббсб|llc))+$")


def base_key(name: str) -> str:
    """name_key without a trailing company-type word. Used only together with
    an identical registration number (see ingestion.unify_by_recipient_id)."""
    return _LEGAL_FORM.sub("", name_key(name))


def canonical_recipient(raw_name: str) -> str:
    """Return the canonical name for a raw recipient string.

    Unknown names keep their original text, except that case-only variants
    are unified to the first spelling seen by the caller (see ingestion).
    """
    return _ALIAS_BY_KEY.get(name_key(raw_name), " ".join(raw_name.split()))


def find_recipient(question: str, canonical_names: list[str]) -> str | None:
    """Which known recipient a question mentions (canonical name), or None.

    Mongolian adds case endings ("газарт", "ХХК-д"), so we look for the name *inside*
    the question. Aliases count too; the longest match wins, so a full name beats a
    shorter abbreviation. See find_mention for the position.
    """
    mention = find_mention(question, recipient_keys(canonical_names))
    return mention.name if mention else None


def loose_key(name: str) -> str:
    """Like name_key but punctuation is ignored too: "Биеийн тамир, спортын улсын хороо" ==
    "Биеийн тамир спортын улсын хороо". Used to recognise portfolio organizations."""
    return " ".join(re.sub(r"[^0-9a-zа-яёөү]+", " ", name.casefold()).split())


@dataclass(frozen=True)
class Mention:
    name: str   # canonical name
    start: int  # position in the question (after loose_key)
    end: int

    def overlaps(self, other: "Mention") -> bool:
        return self.start < other.end and other.start < self.end


_AIMAG_CULTURE = re.compile(r"(.+ аймгийн) соёл урла\w+(?: аялал жуулчлал залуучуудын)? газар")
_CULTURE_AGENCY = "соёл урлагийн газар"


def name_pattern(key: str) -> str | None:
    """A regex for the names people shorten or inflect, None when the key itself is enough: "газрын" drops a vowel,
    and an aimag has one culture department, whatever its long name. The national "Соёл урлагийн газар" is not meant
    when an aimag, the capital, a district or a soum stands before it (2026-12-16: Дархан-Уул got its figures)."""
    if aimag := _AIMAG_CULTURE.fullmatch(key):
        return (re.escape(aimag[1]) + r" соёл(?:ын| урла(?:г|гийн))(?: аялал жуулчлал(?:ын)?(?: залуучуудын)?)?"
                r" газа?р")
    if not key.endswith(" газар"):
        return None
    before = "(?<!аймгийн )(?<!нийслэлийн )(?<!дүүргийн )(?<!сумын )" if key == _CULTURE_AGENCY else ""
    return before + re.escape(key[:-5]) + "газа?р"


def find_mention(question: str, keys: dict[str, str]) -> Mention | None:
    """Longest key (already loose_key-ed) found in the question; keys map to canonical names."""
    q = loose_key(question)
    best: Mention | None = None
    for key, canonical in keys.items():
        if not key or (key not in q and not ("газ" in q and key.endswith(" газар"))):
            continue
        match = re.search(rf"(?<![0-9a-zа-яёөү]){name_pattern(key) or re.escape(key)}", q)
        if match and (best is None or match.end() - match.start() > best.end - best.start):
            best = Mention(canonical, match.start(), match.end())
    return best


# Dative ending right after a name = the name RECEIVED money: "музейд", "хороонд",
# "газарт", "ХХК-д", "... руу". Anything else (nominative, genitive "-ын", ablative
# "-аас") = the name is the one that PAID.
_DATIVE = re.compile(r"(?:[аэоөиуүы]?н?д|т)(?![0-9a-zа-яёөү])|\s+(?:руу|рүү)\b")


def is_receiver(question: str, mention: Mention) -> bool:
    return bool(_DATIVE.match(loose_key(question)[mention.end:]))


def recipient_keys(canonical_names: list[str]) -> dict[str, str]:
    """loose key -> canonical recipient, including verified aliases."""
    keys = {loose_key(name): name for name in canonical_names}
    known = set(canonical_names)
    keys.update({loose_key(spelling): canonical for spelling, canonical in ALIASES.items() if canonical in known})
    return keys


_COMPANY = re.compile(r"\b(?:ххк|хк|llc|компани)(?:ар|аар|аас|ас|д|дээр|ийн|йн|ны|тай|тайгаа)?\b", re.I)
_TO_NAME = re.compile(r"[а-яёөүa-z»”]-д\b.*(?:хэд|шилжүүл|төлс|гүйлгээ)", re.I)


def company_key(name: str) -> str:
    return re.sub(r"\s+", "", re.sub(r" (?:ххк|хк|llc|компани)$", "", loose_key(name)))


def company_marker(question: str) -> bool:
    return bool(_COMPANY.search(question))


def named_payment(question: str) -> bool:
    return company_marker(question) or bool(_TO_NAME.search(question))


def company_candidates(connection: sqlite3.Connection, question: str) -> dict[str, set[str]]:
    """Match whole company names. Only collapse spelling variants backed by one register."""
    words = loose_key(question).split()
    ends = [i for i, word in enumerate(words) if _COMPANY.fullmatch(word)]
    if not ends:
        ends = [i for i, word in enumerate(words) if word == "д" and i] or list(range(1, len(words) + 1))
    minimum = 2 if named_payment(question) else 5
    spans = {}
    for end in ends:
        for start in range(end):
            phrase = " ".join(words[start:end])
            key = phrase.replace(" ", "")
            if len(key) >= minimum:
                spans[key] = phrase
    found = {}
    for name, register in connection.execute(
        "SELECT DISTINCT recipient_canonical, recipient_id FROM transactions WHERE recipient_id NOT LIKE 'person:%'"
    ):
        key = company_key(name)
        if key in spans and (_COMPANY.search(name) or register.isdigit()):
            found.setdefault(key, []).append((name, register))
    result = {}
    for key, pairs in found.items():
        phrase = spans[key]
        if any(phrase != spans[k] and f" {phrase} " in f" {spans[k]} " for k in found):
            continue
        ids = {reg for _, reg in pairs}
        if not any(_COMPANY.search(name) for name, _ in pairs) and not _COMPANY.search(question):
            continue
        if len(ids) == 1 and "" not in ids:
            pairs = [max(pairs, key=lambda pair: (len(pair[0]), pair[0]))]
        for name, _ in pairs:
            result[name] = {phrase}
    return result


def payment_names(connection: sqlite3.Connection, name: str, year=None, month=None) -> tuple[str, ...]:
    """An exact spelling may expand only to names with the same unambiguous organization ID."""
    ids = [row[0] for row in connection.execute(
        "SELECT DISTINCT recipient_id FROM transactions WHERE recipient_canonical = ?", (name,))]
    if len(ids) > 1 and year and all(not reg or reg.isdigit() for reg in ids):
        period = f"{year}-" + (f"{month:02d}" if month else "%")
        scoped = connection.execute(
            "SELECT DISTINCT recipient_id FROM transactions WHERE recipient_canonical=? AND report_month LIKE ?",
            (name, period)).fetchall()
        # Do not expand to aliases of a different register in another period.
        return (name,) if len(scoped) == 1 and scoped[0][0] else ()
    if len(ids) > 1 and company_marker(name):
        return ()
    if len(ids) != 1 or not ids[0].isdigit():
        return (name,)
    rows = connection.execute(
        "SELECT DISTINCT recipient_canonical FROM transactions WHERE recipient_id = ? "
        "AND recipient_canonical NOT IN (SELECT recipient_canonical FROM transactions WHERE recipient_id <> ?)",
        (ids[0], ids[0]))
    return tuple(sorted({name} | {r[0] for r in rows if company_key(r[0]) == company_key(name)}))
