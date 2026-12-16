"""Redaction for transaction text in the public index and answers."""

from __future__ import annotations

import re


PRIVATE_RECIPIENT = "Хувь хүн (нэрийг нууцалсан)"
HIDDEN_RECIPIENT_PREFIX = "Нууцалсан хүлээн авагч №"
# Accept common spacing and hyphens as well as the compact IBAN format.
_IBAN = re.compile(r"(?<![A-Za-z])MN(?:[\s-]*[0-9]){18}(?![0-9])", re.I)
_REGISTER = re.compile(r"(?<![а-яёөү])[а-яёөү]{2}[\s-]*[0-9]{8}(?![0-9])", re.I)
_LONG_NUMBER = re.compile(r"(?<![0-9])[0-9]{9,20}(?![0-9])")
_CONTACT = re.compile(
    r"\b[\w.+-]+@[\w.-]+\.[a-z]{2,}\b|"
    r"(?:\+976[\s-]*[0-9]{4}[\s-]*[0-9]{4}|"
    r"\b(?:утас|phone)\b\s*[:=]?\s*[0-9]{4}[\s-]*[0-9]{4}(?![0-9]))", re.I,
)


def mask_identifiers(text: str) -> str:
    """Remove account, register and contact patterns from transaction text."""
    for pattern in (_IBAN, _REGISTER, _CONTACT, _LONG_NUMBER):
        text = pattern.sub("[нууцалсан]", text)
    return text


_ORG_WORDS = re.compile(
    r"ххк|\bхк\b|\bбанк\b|газар|яам|сан\b|хороо|төв|театр|музей|сургууль|холбоо|нийгэмлэг|ордон|алба|"
    r"комисс|захиргаа|байгууллага|undp|нүб|llc|ltd|трейвэл|н\.с",
    re.IGNORECASE,
)
_INITIAL_NAME = re.compile(r"\b[А-ЯӨҮЁ]\.\s?[А-ЯӨҮЁ][а-яөүё]+")


def is_individual(name: str, recipient_id: str = "") -> bool:
    """Is the recipient probably a private person? When unsure, say yes (privacy first).

    Strongest evidence is the register column of Shilendans: "***" (hidden by
    Shilendans itself) or a citizen register "АБ12345678" become "person:..."
    in shilendans.recipient_id. A digits-only register is an organization.
    Without a register, use the name: "Б.Дулмаа", "ДОРЖ БОЛД" (two plain
    words) or a single plain word ("Ганцэцэг") with no organization word.
    """
    if recipient_id.startswith("person:"):
        return True
    if recipient_id:
        return False
    name = " ".join(name.split())
    if _INITIAL_NAME.fullmatch(name):
        return True
    return len(name.split()) in (1, 2) and not _ORG_WORDS.search(name)


def display_name(name: str, recipient_id: str = "") -> str:
    if name.startswith(HIDDEN_RECIPIENT_PREFIX):
        return name
    if is_individual(name, recipient_id) or _INITIAL_NAME.fullmatch(name.strip()):
        return PRIVATE_RECIPIENT
    return mask_identifiers(name)


def mask_people(text: str, person_name: str = "") -> str:
    """Hide "О.Сараа"-style names, and the recipient's own name words if it is a person."""
    text = _INITIAL_NAME.sub("[хувь хүн]", mask_identifiers(text))
    for word in person_name.split():
        if len(word) >= 3 and any(char.isalpha() for char in word):
            text = re.sub(r"(?<!\w)" + re.escape(word), "[хувь хүн]", text, flags=re.IGNORECASE)
    return text


def hide_recipient(name: str, recipient_id: str) -> bool:
    """Treat a flagged individual, a name with initials or an identifier as private."""
    return (is_individual(name, recipient_id) or bool(_INITIAL_NAME.fullmatch(name.strip()))
            or mask_identifiers(name) != name or mask_identifiers(recipient_id) != recipient_id)


def payment_description(text: str, name: str, recipient_id: str) -> str:
    if name.startswith(HIDDEN_RECIPIENT_PREFIX):
        return mask_people(text)
    return mask_people(text, name if hide_recipient(name, recipient_id) else "")
