"""
The words that a text can be found by, made the same way for stored texts and questions.

PostgreSQL's own parser does not suit Vietnamese documents. It stores "123/2020/NĐ-CP" as
"123/2020/n", so nobody finds "123/2020", and it knows single syllables only, which say
little in Vietnamese. Here every sign is a border, and each pair of neighbours counts as
a word too: "giá cước", "123 2020".
"""

import re
import unicodedata

_SYLLABLE = re.compile(r"[^\W_]+")
MAX_QUESTION_WORDS = 64
# In nearly every text. Alone they only cost time; in pairs they still count
_COMMON = frozenset(
    "và của là có cho các được trong với theo về khi này không gì nào bao nhiêu như thế để từ đến tại do "
    "một những hoặc hay thì mà ở ra vào trên dưới sau trước phải cần".split()
)


def _split(text: str) -> list[str]:
    return _SYLLABLE.findall(unicodedata.normalize("NFC", text).lower())


def search_words(text: str) -> list[str]:
    """All different words and pairs of a text."""
    parts = _split(text)
    pairs = (f"{a} {b}" for a, b in zip(parts, parts[1:]))
    return sorted({part[:60] for part in parts} | {pair[:120] for pair in pairs})


def question_words(text: str) -> list[str]:
    """The words of a question, in its order. A very long question is cut."""
    parts = _split(text)
    words: dict[str, None] = {}
    for i, part in enumerate(parts):
        if part not in _COMMON or len(parts) < 3:
            words[part[:60]] = None
        if i + 1 < len(parts):
            words[f"{part} {parts[i + 1]}"[:120]] = None
    return list(words)[:MAX_QUESTION_WORDS]
