"""Mongolian written in Latin letters ("Yamnii 2026 onii tusuv hed ve?") -> Cyrillic.

The router, glossary, SQL templates and search all read Cyrillic, so a Latin question is converted
first and the user is shown how it was understood.

1. Offline, from a vocabulary: every Cyrillic word of the index (documents, glossary, organization
   names, the budget law) gets a rough Latin "key" that ignores the letters people write in different
   ways (ө/о/ү/у -> u, ы/й/и/ь -> i, х = h = kh = x, в = v = w, double letters once). A Latin word with
   the same key — or one or two letters away — becomes the most frequent such Cyrillic word. When the
   nearest word differs only in its ending (an inflection the index never uses: "zartsuulagch" vs
   "зарцуулах"), its stem is kept and the typed ending is spelled letter by letter ("зарцуулагч").
2. When an all-Latin question has too many unknown words and Gemini is enabled, Gemini can propose a
   conversion. The result must preserve numeric literals and identifiers. Mixed-script text is handled
   locally so names already written in Cyrillic are carried through.
"""
from __future__ import annotations

import os
import re
import sqlite3
from collections import Counter, defaultdict
from collections.abc import Iterable
from dataclasses import dataclass
from pathlib import Path

from .config import Settings

# Words of questions that the documents rarely contain.
QUESTION_WORDS = (
    "вэ бэ юу юуг юунд яагаад яаж хэн хэнд хэнээс хэзээ хаана хаанаас ямар хэр хэрхэн хэд хэдэн хэдийг аль "
    "гэж гэсэн бол уу үү болох байна байсан байгаа хамгийн их бага нийт дундаж хувь төгрөг сая тэрбум "
    "мөнгө мөнгийг мөнгөө авсан авагч хүлээн төлсөн төлөх зарцуулсан зарцуулалт бүрдүүлэгч бүрдүүлэгчид "
    "бүрдүүлдэг орсон харуул жагсаа эрэмбэл яам яамны яаманд яамнаас манай улсын оны онд "
    "захиран захирагч захирагчид захирдаг зарцуулагч зарцуулдаг зарцуулах ерөнхийлөн төвлөрүүлэн шууд "
    "хариуцдаг удирддаг "
    # salaries (2026-12-12: "ajilchidiinhaa" was unknown)
    "цалин цалинд цалингийн ажилтан ажилтны ажилчид ажилчдын ажилчдынхаа ажилчиддаа "
    # where the money comes from (2026-12-11: "henii halaasnaas" was read as "хэн", unknown)
    "хэний халаас халааснаас бүрддэг бүрдсэн юунаас санхүүждэг санхүүжилт эх үүсвэр татвараас хуваарилагддаг "
    # how the state budget is divided
    "хуваарилж хуваарилдаг хуваарилсан салбар салбарт салбарууд "
    # talking to the assistant (2026-12-10: "chinii" was read as "цайны", the nearest index word)
    "чи та би бид чиний таны танай миний манайх чамд танд надад санд сан сангаас мэдээлэл мэдээллийг өгөгдөл "
    "жил жилийн жилүүд жилүүдийн он онууд онуудын асуулт хариулт тайлбар тайлбарла нийтэд байна байдаг "
    "задаргаа задаргааг ерөнхий гүйлгээ гүйлгээг нэгбүрчлэн төсвүүдийг хэлээч өгөөч "
    "болон тухай энэ тэр нь хийсэн ажил ажлыг ажлын гүйцэтгэл дэлгэрэнгүй харуул харуулаач задлаад "
    "төлбөр төлбөрийн төлбөрөөр мөнгө мөнгийг мөнгөөр нэрс нэрсийг "
    "байгууллага байгууллагын байгууллагууд байгууллагуудын "
    "төсөв төсвийн төсвийг төсвөөс төсвөө урсгал хөрөнгийн зардал зарлага "
    "оноос оноор харьцуул харьцуулж зарцуулаагүй төлөөгүй"
).split()
# Chat shorthand, whole words only ("bga" is "байгаа", not "бага")
CHAT_SHORT = {"bga": "байгаа", "bgaa": "байгаа", "bn": "байна", "bna": "байна",
              "bsan": "байсан", "bsn": "байсан", "bdag": "байдаг", "bdg": "байдаг", "bol": "бол",
              # "хувиарлах", a common misspelling of "хуваарилах" (2026-12-12: "huwiarlaj" was unknown)
              "huwiarlaj": "хуваарилж", "huviarlaj": "хуваарилж", "huwiarladag": "хуваарилдаг",
              "huviarladag": "хуваарилдаг", "huwiarlasan": "хуваарилсан", "huviarlasan": "хуваарилсан",
              # how a follow-up in the chat starts ("tegvel" was read as "тээвэр")
              "tegvel": "тэгвэл", "tegwel": "тэгвэл", "tegeed": "тэгээд", "yronhii": "ерөнхий",
              # "uur" was read as "үр", "ug" as "уг"
              "uur": "өөр", "ugnuu": "өгнө үү", "uguuch": "өгөөч", "ugooch": "өгөөч", "ogooch": "өгөөч",
              "zadlaj": "задалж", "hd": "хэд", "hhd": "хэд", "hdn": "хэдэн", "tusv": "төсөв", "hir": "хэр",
              "ym": "юм", "company": "компани", "companyaar": "компаниар", "kompaniar": "компаниар",
              "kompani": "компани", "hhk": "ХХК", "khkhk": "ХХК", "hiilgesen": "хийлгэсэн",
              "hiilgej": "хийлгэж", "hiij": "хийж", "ugsun": "өгсөн", "uilchilgee": "үйлчилгээ"}
KNOWN_PREFIX = 5  # Vocabulary.knows: "метроны" is unknown, "төсвийн" known
MIN_CONFIDENCE = 0.75  # share of words found in the vocabulary; below it Gemini is asked (when enabled)

_CYR_TO_LATIN = {
    "а": "a", "б": "b", "в": "v", "г": "g", "д": "d", "е": "e", "ё": "yo", "ж": "j", "з": "z", "и": "i",
    "й": "i", "к": "k", "л": "l", "м": "m", "н": "n", "о": "o", "ө": "o", "п": "p", "р": "r", "с": "s",
    "т": "t", "у": "u", "ү": "u", "ф": "f", "х": "h", "ц": "c", "ч": "ch", "ш": "sh", "щ": "sh", "ъ": "",
    "ы": "i", "ь": "i", "э": "e", "ю": "yu", "я": "ya",
}
# Letter-by-letter fallback for a word the vocabulary does not know (longest spellings first).
_LATIN_TO_CYR = [
    ("sh", "ш"), ("ch", "ч"), ("ts", "ц"), ("kh", "х"), ("zh", "ж"), ("ya", "я"), ("yu", "ю"), ("yo", "ё"),
    ("ye", "е"), ("ii", "ий"), ("a", "а"), ("b", "б"), ("c", "ц"), ("d", "д"), ("e", "э"), ("f", "ф"),
    ("g", "г"), ("h", "х"), ("i", "и"), ("j", "ж"), ("k", "к"), ("l", "л"), ("m", "м"), ("n", "н"),
    ("o", "о"), ("ö", "ө"), ("p", "п"), ("q", "ө"), ("r", "р"), ("s", "с"), ("t", "т"), ("u", "у"),
    ("ü", "ү"), ("v", "в"), ("w", "в"), ("x", "х"), ("y", "ы"), ("z", "з"),
]
_LATIN_WORD = re.compile(r"[A-Za-zÖÜöü]+")
_CYRILLIC_WORD = re.compile(r"[Ѐ-ӿ]+")
_OPAQUE = re.compile(
    r"https?://[^\s<>«»\"]+|www\.[^\s<>«»\"]+|[\w.+-]+@[\w.-]+\.[A-Za-z]{2,}|"
    r"(?<!\w)(?:[A-Z]{2,}\d[\w-]*|(?:[Uu][Tt]|[Oo][Tt])\s*\d{8,10})(?!\w)"
)
_LATIN_ORDINAL = re.compile(r"(?<=\d)-r\b", re.I)
_PROJECT_UT = re.compile(r"(?<!\w)ut(?=\s*\d{8,10}(?!\d))", re.I)
_LITERAL_NUMBER = re.compile(r"[+−-]?\d+(?:[.,:/–-]\d+)*%?")
_PREVIOUS_WORD = re.compile(r"([A-Za-zÖÜöüЀ-ӿ]+)\s+$")


def latin_key(word: str) -> str:
    """A rough spelling key: the same for "tusuv", "tosov", "tөсөв" -> "tusuv" and "төсөв"."""
    return re.sub(r"(.)\1+", r"\1", _spelling(word))


def _spelling(word: str) -> str:
    """latin_key before doubled letters are collapsed."""
    key = word.casefold()
    for spelling, same in (("kh", "h"), ("x", "h"), ("w", "v"), ("ts", "c"), ("zh", "j"), ("ö", "o"),
                           ("ü", "u"), ("q", "o")):
        key = key.replace(spelling, same)
    return key.replace("o", "u").replace("y", "i")


def _romanize(cyrillic: str) -> str:
    return "".join(_CYR_TO_LATIN.get(letter, letter) for letter in cyrillic.casefold())


def is_latin(question: str) -> bool:
    """Mostly Latin letters: a Mongolian question typed without a Cyrillic keyboard."""
    question = _OPAQUE.sub(" ", question)
    latin = sum(len(word) for word in _LATIN_WORD.findall(question))
    return latin > 0 and latin > sum(len(word) for word in _CYRILLIC_WORD.findall(question))


def _is_request_word(word: str) -> bool:
    return word.casefold() in CHAT_SHORT or latin_key(word) in _REQUEST_KEYS


def needs_conversion(question: str, vocabulary: Vocabulary) -> bool:
    """Detect Latin requests, including a short Latin phrase inside a mostly Cyrillic question."""
    if is_latin(question):
        return True
    outside_codes = _OPAQUE.sub(" ", question)
    if _LATIN_ORDINAL.search(outside_codes):
        return True
    words = [word for word in _LATIN_WORD.findall(outside_codes) if len(word) > 1]
    # An acronym is a candidate only when it also spells a known Mongolian request word.
    words = [word for word in words if not word.isupper() or _is_request_word(word)]
    return bool(words) and 2 * sum(_is_request_word(word) for word in words) >= len(words)


class Vocabulary:
    """Cyrillic words with their frequency, looked up by latin_key."""

    def __init__(self, texts: Iterable[str]) -> None:
        self.companies: dict[str, str] = {}
        counts = Counter(word.casefold() for text in texts for word in _CYRILLIC_WORD.findall(text))
        counts.update({word: 1000 for word in QUESTION_WORDS})  # common in questions, rare in documents
        self._prefixes = {word[:KNOWN_PREFIX] for word in counts}
        best: dict[str, tuple[int, str]] = {}
        for word, count in counts.items():
            key = latin_key(_romanize(word))
            if key and (key not in best or count > best[key][0]):
                best[key] = (count, word)
        self._best = best
        self._by_first: dict[str, list[str]] = defaultdict(list)
        for key in best:
            self._by_first[key[0]].append(key)

    def knows(self, word: str) -> bool:
        """Some index word starts with the same letters (inflections differ after the first 5)."""
        return word.casefold()[:KNOWN_PREFIX] in self._prefixes

    def has(self, latin_word: str) -> bool:
        return latin_key(latin_word) in self._best

    def find(self, latin_word: str) -> str | None:
        key = latin_key(latin_word)
        if key in self._best:
            return self._best[key][1]
        if len(key) <= 2:
            return None
        allowed = 1 if len(key) <= 5 else 2  # letters that may differ
        scored = []
        for other in self._by_first.get(key[0], []):
            if abs(len(other) - len(key)) <= allowed:
                distance = _distance(key, other, allowed)
                if distance <= allowed:  # closest first, then the most frequent word
                    scored.append((distance, -self._best[other][0], other))
        if not scored:
            return None
        nearest = min(scored)[2]
        word = self._best[nearest][1]
        common = len(os.path.commonprefix([key, nearest]))
        if common >= 4 and common >= len(nearest) - 2 and len(key) > common:  # same stem, another ending
            return _keep_ending(word, latin_word) or word
        return word


_BACK_VOWELS = "аоуяёюы"
_FRONT_VOWELS = "эөүе"
_ALL_VOWELS = _BACK_VOWELS + _FRONT_VOWELS + "иАОУЯЁЮЫЭӨҮЕИ"


def _keep_ending(word: str, latin_word: str) -> str | None:
    """The vocabulary `word`'s stem followed by the end of `latin_word` spelled letter by letter, so
    that the result reads like `latin_word` ("зарцуула" + "гч" for "zartsuulagch"). Of the stems and
    endings that fit, the one with as many letters as were typed comes first (doubled letters collapse
    in the key: "музейн" + "үүд", not + "үд"; "авагчи" + "д", not "авагчий" + "д"), then the longest stem.
    The ending follows the stem's vowels: "ii" is "ы" and "u" is "у" after a back vowel ("театр" +
    "уудын"), "ий" and "ү" after a front one ("төлбөр" + "үүд")."""
    key, spelled, typed = latin_key(latin_word), _letters(latin_word), _spelling(latin_word)
    best: tuple[tuple[bool, int, int, int], str] | None = None
    for stem in range(len(word), 0, -1):
        if word[stem - 1] in _ALL_VOWELS:
            continue  # a stem ends in a consonant: "төсвөө" + "д" would be wrong for "tusvuud"
        vowels = [letter for letter in word[:stem].casefold() if letter in _BACK_VOWELS + _FRONT_VOWELS]
        for start in range(len(spelled) + 1):
            candidate = word[:stem] + _harmonize(spelled[start:], vowels[-1] if vowels else "")
            if latin_key(_romanize(candidate)) != key:
                continue
            # "ы" is typed "ii", so it counts as two letters here.
            spelled_back = _spelling(_romanize(candidate.replace("ы", "ыы")))
            score = (spelled_back != typed, abs(len(spelled_back) - len(typed)), -stem, abs(start - stem))
            if best is None or score < best[0]:
                best = (score, candidate)
    return best[1] if best else None


def _harmonize(ending: str, vowel: str) -> str:
    """Vowels of a letter-by-letter ending after a stem whose last vowel is `vowel`: Latin "u" and "o"
    are both ө or о after ө / о ("төсв" + "өөс", "өөр"), ү / у after other front / back vowels; the
    plural "ууд" stays ү / у ("төлбөр" + "үүд"); "ii" is "ы" after a back vowel ("театр" + "уудын")."""
    front = vowel in _FRONT_VOWELS
    if vowel and vowel in "өо":
        rounded = "ө" if front else "о"
        parts = ending.split("ууд")
        ending = ("үүд" if front else "ууд").join(part.replace("у", rounded).replace("о", rounded) for part in parts)
    elif front:
        ending = ending.replace("у", "ү").replace("о", "ө")
    if vowel and not front:
        ending = ending.replace("ий", "ы")
    return ending


def _distance(a: str, b: str, limit: int) -> int:
    """Levenshtein distance, stopping early once it is above `limit`."""
    previous = list(range(len(b) + 1))
    for i, letter in enumerate(a, 1):
        current = [i]
        for j, other in enumerate(b, 1):
            current.append(min(previous[j] + 1, current[j - 1] + 1, previous[j - 1] + (letter != other)))
        if min(current) > limit:
            return limit + 1
        previous = current
    return previous[-1]


@dataclass(frozen=True)
class Conversion:
    text: str
    unknown: tuple[str, ...]  # Latin words not in the vocabulary, converted letter by letter
    words: int

    @property
    def confident(self) -> bool:
        return self.words == 0 or (self.words - len(self.unknown)) / self.words >= MIN_CONFIDENCE


def _letters(word: str) -> str:
    rest, out = word.casefold(), []
    while rest:
        spelling, letter = next(((s, c) for s, c in _LATIN_TO_CYR if rest.startswith(s)), (rest[0], rest[0]))
        out.append(letter)
        rest = rest[len(spelling):]
    return "".join(out)


def _same_case(word: str, cyrillic: str) -> str:
    if len(word) > 1 and word.isupper():  # abbreviations: NUAT -> НӨАТ
        return cyrillic.upper()
    return cyrillic[:1].upper() + cyrillic[1:] if word[:1].isupper() else cyrillic


_REQUEST_KEYS = frozenset(latin_key(_romanize(word)) for word in QUESTION_WORDS)


# Normalize common variants only for these full, unambiguous organization names.
_ORGANIZATION_SPELLINGS = (
    (re.compile(r"\bхөшөө\s+цайдам(?=\s+музей)", re.I), "Хөшөөцайдам"),
    (re.compile(r"\bчойжин\s+ламын\s+сум(?=\s+музей)", re.I), "Чойжин ламын сүм"),
)


def _name_matches(question: str, names: tuple[str, ...]) -> list[re.Match[str]]:
    matches = []
    for name in names:
        words = re.findall(r"\w+", name)
        if words:
            pattern = r"(?<!\w)" + r"\W+".join(map(re.escape, words)) + r"(?!\w)"
            matches.extend(re.finditer(pattern, question, re.I))
    return sorted(matches, key=lambda match: match.start())


def _question_particle(question: str, start: int, vocabulary: Vocabulary) -> str:
    """The unaccented Latin 'uu' follows the preceding word's vowels."""
    previous = _PREVIOUS_WORD.search(question[:start])
    if previous is None:
        return "уу"
    word = previous[1].casefold()
    if _LATIN_WORD.fullmatch(word):
        word = CHAT_SHORT.get(word) or vocabulary.find(word) or _letters(word)
    vowel = next((letter for letter in reversed(word) if letter in _BACK_VOWELS + _FRONT_VOWELS), "")
    return "үү" if vowel and vowel in _FRONT_VOWELS else "уу"


def to_cyrillic(question: str, vocabulary: Vocabulary, keep: tuple[str, ...] = ()) -> Conversion:
    """Convert request words while keeping URLs, identifiers and registered Latin names intact."""
    unknown: list[str] = []
    words = 0
    mixed = not is_latin(question)
    kept = [match.span() for match in (*_OPAQUE.finditer(question), *_name_matches(question, keep))]

    def convert(match: re.Match[str]) -> str:
        nonlocal words
        word = match.group(0)
        if any(start <= match.start() < end for start, end in kept):
            # The planner reads the Latin project prefix UT under its indexed spelling, УТ.
            return "УТ" if _PROJECT_UT.match(question, match.start()) else word
        ordinal = bool(_LATIN_ORDINAL.match(question, max(0, match.start() - 1)))
        company = vocabulary.companies.get(word.casefold().replace("kh", "h"))
        if company:
            words += 1
            return _same_case(word, company)
        if mixed and not (_is_request_word(word) or ordinal) and (
            len(word) == 1 or word.isupper() or word[0].isupper() and not vocabulary.has(word)
        ):
            return word
        words += 1
        if ordinal:
            return "р"
        if word.casefold() == "uu":
            return _same_case(word, _question_particle(question, match.start(), vocabulary))
        found = CHAT_SHORT.get(word.casefold()) or vocabulary.find(word)
        if found is None:
            unknown.append(word)
            found = _letters(word)
        return _same_case(word, found)

    text = _LATIN_WORD.sub(convert, question)
    text = re.sub(r"\bкомпани-аар\b", "компаниар", text, flags=re.I)
    for pattern, spelling in _ORGANIZATION_SPELLINGS:
        text = pattern.sub(spelling, text)
    return Conversion(text, tuple(unknown), words)


def acceptable(original: str, converted: str, keep: tuple[str, ...] = ()) -> bool:
    """Check numeric literals and verbatim identifiers in a suggested conversion."""
    original_names = [match[0].casefold() for match in _name_matches(original, keep)]
    converted_names = [match[0].casefold() for match in _name_matches(converted, keep)]
    return (bool(converted) and "\n" not in converted.strip() and not is_latin(converted)
            and bool(_CYRILLIC_WORD.search(converted))
            and _LITERAL_NUMBER.findall(original) == _LITERAL_NUMBER.findall(converted)
            and _OPAQUE.findall(original) == _OPAQUE.findall(converted)
            and original_names == converted_names
            and len(converted) <= 3 * len(original) + 20)


@dataclass(frozen=True)
class Understood:
    question: str  # what the rest of the system answers
    note: str      # shown above the answer; '' when the question was already Cyrillic
    unsure: bool = False  # converted offline with unknown words or low confidence (interpretation.py)


def understand(question: str, settings: Settings, vocabulary: Vocabulary, keep: tuple[str, ...] = ()) -> Understood:
    if not needs_conversion(question, vocabulary):
        return Understood(question, "")
    conversion = to_cyrillic(question, vocabulary, keep)
    if conversion.text == question:
        return Understood(question, "")
    if not conversion.confident and settings.llm_provider == "gemini" and not _CYRILLIC_WORD.search(question):
        from .generation import LlmError, transliterate

        try:
            candidate = transliterate(settings, question).strip()
        except LlmError:
            candidate = ""
        if acceptable(question, candidate, keep):
            return Understood(candidate, f"Таны асуултыг ингэж ойлголоо: «{candidate}»")
    note = f"Таны асуултыг ингэж ойлголоо: «{conversion.text}»"  # no model or method: not for citizens (2026-12-11)
    if conversion.unknown:
        note += f". Танигдаагүй үг: {', '.join(conversion.unknown)} — буруу ойлгосон бол кириллээр бичнэ үү"
    return Understood(conversion.text, note + ".", unsure=bool(conversion.unknown) or not conversion.confident)


_CACHE: dict[tuple[str, int], Vocabulary] = {}


def index_vocabulary(connection: sqlite3.Connection) -> Vocabulary:
    """The words of the local index (built once per version of the index file)."""
    path = Path(connection.execute("PRAGMA database_list").fetchone()[2] or ":memory:")
    stamp = (str(path), path.stat().st_mtime_ns if path.is_file() else 0)
    if stamp not in _CACHE:
        _CACHE.clear()
        _CACHE[stamp] = _build_vocabulary(connection)
    return _CACHE[stamp]


def _build_vocabulary(connection: sqlite3.Connection) -> Vocabulary:
    queries = (
        "SELECT body FROM evidence_chunks",
        "SELECT org_name FROM organizations",
        "SELECT governor || ' ' || item FROM national_budget",
        "SELECT agency || ' ' || measure FROM budget_facts",
        "SELECT item FROM national_revenue",
    )
    texts: list[str] = []
    for query in queries:
        try:
            texts.extend(row[0] for row in connection.execute(query))
        except sqlite3.Error:  # an older index without that table
            continue
    vocabulary = Vocabulary(texts)
    # Whole company names only. Never learn personal names or fuzzy-match a supplier.
    from .recipients import company_key
    try:
        rows = connection.execute("SELECT DISTINCT recipient_canonical FROM transactions "
                                  "WHERE recipient_id NOT LIKE 'person:%'")
    except sqlite3.OperationalError:
        return vocabulary
    for (name,) in rows:
        if not re.search(r" (?:ХХК|ХК)$", name, re.I):
            continue
        base = company_key(name)
        key = _romanize(base)
        if len(key) >= 5 and key.isascii() and key.isalpha():
            if vocabulary.companies.setdefault(key, base) != base:
                vocabulary.companies[key] = ""
    return vocabulary
