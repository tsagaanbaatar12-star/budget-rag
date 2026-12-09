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


def find_mention(question: str, keys: dict[str, str]) -> Mention | None:
    """Longest key (already loose_key-ed) found in the question; keys map to canonical names."""
    q = loose_key(question)
    best: Mention | None = None
    for key, canonical in keys.items():
        if not key:
            continue
        match = re.search(rf"(?<![0-9a-zа-яёөү]){re.escape(key)}", q)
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
