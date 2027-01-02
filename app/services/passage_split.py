"""Cuts a wiki page or a document into passages for search."""

import re
from dataclasses import dataclass
from typing import Iterator, Optional

from app.services.wiki_service import WIKILINK_RE

TARGET_CHARS = 2_000
MAX_CHARS = 4_000
# A new heading starts a new passage only when the one before has some content
MIN_BEFORE_HEADING = 500

_HEADING = re.compile(r"(#{1,6})\s+(?=\S)")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")


@dataclass(frozen=True)
class Passage:
    start: int  # offsets in the whole text
    end: int
    label: str  # the headings above it, without links
    text: str   # the slice, with the header row repeated in a long table


def without_links(text: str) -> str:
    """The text for search. Names of linked pages are left out, because the reader may have
    no right for them, and a hit on such a name would tell that the page exists."""
    return _IMAGE.sub(r"\1", WIKILINK_RE.sub(" ", text))


def _heading(line: str) -> Optional[tuple[int, str]]:
    """Level and words. Attached files can contain anything, so neither this nor the next
    check may take longer than the line is long."""
    found = _HEADING.match(line)
    words = line[found.end():].rstrip().rstrip("#").rstrip() if found else ""
    return (len(found[1]), words) if found and words and "\n" not in words else None


def _is_table_rule(line: str) -> bool:
    return "-" in line and all(c in "|:-" or c.isspace() for c in line)


def _pieces(text: str, start: int, end: int, limit: int) -> Iterator[tuple[int, int]]:
    """Cut a part without line breaks at a sentence or a space, never inside a link."""
    while end - start > limit:
        window = text[start:start + limit]
        cut = max(window.rfind(". ") + 1, window.rfind("; ") + 1)
        if cut < limit // 2:
            cut = window.rfind(" ")
        if cut < limit // 2:
            cut = limit
        link = window.rfind("[[", 0, cut)
        if link > 0 and window.find("]]", link, cut) < 0:
            cut = link
        yield start, start + cut
        start += cut
    yield start, end


def _lines(text: str) -> Iterator[tuple[int, int]]:
    """Offsets of the lines; a line over the limit comes in pieces. A link that goes over
    a line break keeps its lines together."""
    start = 0
    while start < len(text):
        end = text.find("\n", start) + 1 or len(text)
        opened = text.rfind("[[", start, end)
        if opened >= 0 and text.find("]]", opened, end) < 0:
            closed = text.find("]]", end, end + 1_000)
            if closed >= 0 and "[[" not in text[end:closed]:
                end = text.find("\n", closed) + 1 or len(text)
        yield from _pieces(text, start, end, TARGET_CHARS)
        start = end


def split_text(text: str) -> list[Passage]:
    passages: list[Passage] = []
    headings: dict[int, str] = {}
    start = 0
    label = ""
    table_head: Optional[str] = None  # header and rule of the table that the current line is in
    previous = ""
    prefix = ""

    def close(end: int) -> None:
        nonlocal start, prefix
        if text[start:end].strip():
            passages.append(Passage(start, end, label, prefix + text[start:end]))
        start, prefix = end, ""

    for line_start, line_end in _lines(text):
        line = text[line_start:line_end]
        heading = _heading(line)
        in_table = line.lstrip().startswith("|")
        if in_table and _is_table_rule(line) and table_head is None and previous.lstrip().startswith("|"):
            table_head = previous + line
        elif not in_table:
            table_head = None

        if heading and line_start - start >= MIN_BEFORE_HEADING:
            close(line_start)
        limit = MAX_CHARS if table_head else TARGET_CHARS
        if line_start > start and len(prefix) + line_end - start > limit:
            close(line_start)
            if table_head and len(table_head) < TARGET_CHARS // 2 and not _is_table_rule(line):
                prefix = table_head
        if heading:
            level, words = heading
            headings = {k: v for k, v in headings.items() if k < level}
            headings[level] = " ".join(without_links(words).split())
        if line_start == start or heading and not text[start:line_start].strip():
            label = " › ".join(v for _, v in sorted(headings.items()) if v)[:500]
        previous = line
    close(len(text))
    return passages
