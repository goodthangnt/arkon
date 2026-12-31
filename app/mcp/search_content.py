"""
Full text of the best wiki matches, appended to a `search_wiki` answer.

Many MCP clients answer after a single tool call. A result list that carries
only one-line summaries then leaves out the facts the user asked for, such as
prices, fees and conditions, although the matching pages contain them.
"""

from __future__ import annotations

import re
from typing import Iterable

# Starts the appended page text. The usage log reads only what comes before it.
CONTENT_MARKER = "\n\n---\n# Content of the best matching pages\n"

MAX_PAGES = 3
MAX_TOTAL_CHARS = 24_000
# Below this, a leftover excerpt is too short to be useful.
MIN_EXCERPT_CHARS = 1_000

_SECTION_START = re.compile(r"(?m)^(?=## )")


def _excerpt(content: str, limit: int) -> tuple[str, list[str]]:
    """Return the leading sections that fit, and the headings that were left out."""
    if len(content) <= limit:
        return content, []

    sections = [s for s in _SECTION_START.split(content) if s.strip()]
    kept: list[str] = []
    used = 0
    for section in sections:
        if used + len(section) > limit:
            break
        kept.append(section)
        used += len(section)
    left_out = sections[len(kept):]
    if not kept:
        # One section larger than the limit: cut it at a line end, so that no
        # table row or price is split.
        cut = content.rfind("\n", 0, limit)
        kept = [content[: cut if cut > 0 else limit]]
    headings = [s.strip().splitlines()[0].lstrip("# ").strip() for s in left_out]
    return "".join(kept).rstrip(), headings


def render_page_contents(pages: Iterable) -> str:
    """Render the text of the first pages, best match first, within the size limit."""
    remaining = MAX_TOTAL_CHARS
    blocks: list[str] = []
    for page in list(pages)[:MAX_PAGES]:
        content = (page.content_md or "").strip()
        if not content:
            continue
        if remaining < MIN_EXCERPT_CHARS and len(content) > remaining:
            break
        text, left_out = _excerpt(content, remaining)
        remaining -= len(text)
        block = f"\n<!-- page: {page.slug} -->\n{text}"
        if len(text) < len(content):
            missing = f" Left out: {'; '.join(left_out)}." if left_out else ""
            block += (
                f"\n\n_(Page shortened.{missing} "
                f"Read all of it with `read_wiki_page(\"{page.slug}\")`)_"
            )
        blocks.append(block)
    if not blocks:
        return ""
    return CONTENT_MARKER + "\n".join(blocks)
