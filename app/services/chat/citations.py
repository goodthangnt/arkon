"""
Marks such as [S3] in the text of the model.

The server gave them out with the search results, so it can turn a known mark into a
numbered source and drop an invented one. Stored texts use [^1], which the page shows
as a button.
"""

import re
from collections.abc import Container

_MARKS = re.compile(r"\s?\[\s*(S\d+(?:\s*[,;]\s*S\d+)*)\s*\]")
_STORED = re.compile(r"\[\^\d+\]")
_THINK_START, _THINK_END = "<think>", "</think>"
# Longest beginning of a mark that is kept back until its end arrives
_MAX_MARK = 60


def without_marks(text: str) -> str:
    return _STORED.sub("", text)


class Citations:
    """Filters a text that arrives in pieces."""

    def __init__(self, known: Container[str]):
        self._known = known
        self.cited: list[str] = []
        self._rest = ""
        self._thinking = False

    def _replace(self, match: re.Match) -> str:
        numbers = []
        for mark in re.findall(r"S\d+", match[1]):
            if mark in self._known:
                if mark not in self.cited:
                    self.cited.append(mark)
                number = self.cited.index(mark) + 1
                if number not in numbers:
                    numbers.append(number)
        return "".join(f"[^{n}]" for n in numbers)

    def _clean(self, text: str) -> str:
        return _MARKS.sub(self._replace, _STORED.sub("", text))

    def _without_thoughts(self, text: str) -> str:
        """Some local models write their thoughts into the answer."""
        out = []
        while text:
            sign = _THINK_END if self._thinking else _THINK_START
            before, found, after = text.partition(sign)
            if not self._thinking:
                out.append(before)
            if not found:
                break
            self._thinking = not self._thinking
            text = after
        return "".join(out)

    def feed(self, piece: str) -> str:
        text = self._rest + piece
        keep = len(text)
        # Of either sign, because the text before can already contain the other one
        for size in range(min(len(_THINK_END) - 1, len(text)), 0, -1):
            if _THINK_START.startswith(text[-size:]) or _THINK_END.startswith(text[-size:]):
                keep = len(text) - size
                break
        opened = text.rfind("[", max(0, len(text) - _MAX_MARK))
        if opened >= 0 and "]" not in text[opened:]:
            # The space before a mark goes away with it
            keep = min(keep, opened - 1 if opened and text[opened - 1].isspace() else opened)
        elif text[-1:].isspace():
            keep = min(keep, len(text) - 1)
        self._rest = text[keep:]
        return self._clean(self._without_thoughts(text[:keep]))

    def end(self) -> str:
        text, self._rest = self._rest, ""
        return self._clean(self._without_thoughts(text))
