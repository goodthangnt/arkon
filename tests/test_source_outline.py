"""The outline of a document is built from its headings, in linear time."""

import subprocess
import sys

import pytest

from app.services.source_outline import build_outline


def _titles(content: str) -> list[tuple[int, str]]:
    return [(n["level"], n["title"]) for n in build_outline([{"content": content}])]


@pytest.mark.parametrize(
    ("line", "expected"),
    [
        ("# Nghị định", [(1, "Nghị định")]),
        ("###   Điều 1.  Phạm vi  ", [(3, "Điều 1.  Phạm vi")]),
        ("## Closed ##", [(2, "Closed")]),
        ("## Closed ##  ", [(2, "Closed")]),
        ("# Số #5 của năm", [(1, "Số #5 của năm")]),
        ("#\tTab", [(1, "Tab")]),
        ("# Windows line\r", [(1, "Windows line")]),
        ("#No space", []),
        ("####### Seven", []),
        ("text # not a heading", []),
        ("#   ", []),
    ],
)
def test_heading_lines(line, expected):
    assert _titles(f"{line}\nbody") == expected


def test_offsets_and_nesting():
    pages = [{"content": "intro\n# A\n## B\nx"}, {"content": "# C\ny"}]
    a, c = build_outline(pages)
    full = "\n\n".join(p["content"] for p in pages)
    assert full[a["char_start"]:].startswith("# A")
    assert full[c["char_start"]:].startswith("# C")
    assert [n["title"] for n in a["children"]] == ["B"]
    assert (a["page"], c["page"], c["char_end"]) == (1, 2, len(full))


@pytest.mark.parametrize("filler", [" ", "\t", "\u00a0", "#", " #", "\n"])
def test_long_runs_do_not_block_the_worker(filler):
    # In a child process: a stuck regex holds the interpreter and cannot be
    # interrupted from inside.
    code = (
        "from app.services.source_outline import build_outline;"
        f"s = {filler!r} * 50000;"
        "build_outline([{'content': '# Nghị định' + s + 'ệ'}, {'content': '#' + s + 'ệ'}, {'content': '# ệ' + s}])"
    )
    subprocess.run([sys.executable, "-c", code], check=True, timeout=20)
