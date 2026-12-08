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
}

_ALIAS_BY_KEY = {name_key(spelling): canonical for spelling, canonical in ALIASES.items()}


def canonical_recipient(raw_name: str) -> str:
    """Return the canonical name for a raw recipient string.

    Unknown names keep their original text, except that case-only variants
    are unified to the first spelling seen by the caller (see ingestion).
    """
    return _ALIAS_BY_KEY.get(name_key(raw_name), " ".join(raw_name.split()))


def find_recipient(question: str, canonical_names: list[str]) -> str | None:
    """Find which known recipient a question mentions.

    Checks every canonical name and every alias. Mongolian adds case endings
    ("газарт", "ХХК-д"), so we look for the name *inside* the question.
    The longest match wins, so a full name beats a shorter abbreviation.
    """
    q = name_key(question)
    candidates: list[tuple[str, str]] = [(name_key(name), name) for name in canonical_names]
    candidates += [
        (key, canonical) for key, canonical in _ALIAS_BY_KEY.items() if canonical in canonical_names
    ]
    matches = [
        (len(key), canonical)
        for key, canonical in candidates
        if key and re.search(rf"(?<![0-9a-zа-яёөү]){re.escape(key)}", q)
    ]
    return max(matches)[1] if matches else None
