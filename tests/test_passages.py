"""Cutting texts into passages, and the words they are found by."""

import pytest

from app.services.passage_split import MAX_CHARS, split_text, without_links
from app.services.search_words import question_words, search_words

LONG = "Câu này có nghĩa. " * 400


@pytest.mark.parametrize("text", [
    "", "ngắn", "# A\n\ntext\n\n## B\n\n" + LONG + "\n## C\nend", LONG, "x" * 9_000, "\n\n\n", "a [[b|" + "c " * 300 + "]] d\n" * 20,
    "\n".join(f"| {i} | {'giá ' * 20} |" for i in range(200)),
])
def test_nothing_is_lost_and_nothing_is_too_long(text):
    passages = split_text(text)
    assert "".join(text[p.start:p.end] for p in passages).split() == text.split()
    assert all(len(p.text) <= MAX_CHARS for p in passages)
    assert all(a.end <= b.start for a, b in zip(passages, passages[1:]))


def test_headings_become_the_label():
    text = f"# Gói cước\n{LONG[:900]}\n## Giá [[bi-mat|Trang kín]]\n{LONG[:900]}\n# Khác\n{LONG[:900]}"
    assert [p.label for p in split_text(text)] == ["Gói cước", "Gói cước › Giá", "Khác"]


def test_a_link_is_never_cut():
    link = "[[ke-hoach-mat|Kế hoạch giảm lương năm sau]]"
    for shift in range(0, 60):
        text = "từ " * 640 + "x" * shift + link + " từ" * 900
        assert sum(link in p.text for p in split_text(text)) == 1, shift


def test_a_long_table_repeats_its_header():
    head = "| Gói | Giá |\n|---|---|\n"
    text = "Bảng giá\n" + head + "".join(f"| Gói {i} | {i}00.000 đồng/tháng, áp dụng khu vực {i} |\n" for i in range(200))
    passages = split_text(text)
    assert len(passages) > 1 and all("| Gói | Giá |" in p.text for p in passages)


def test_names_of_linked_pages_are_no_words():
    text = "Xem [[ke-hoach-mat|Kế hoạch\nkín]] và ![Sơ đồ mạng](image://0a1b) ngay"
    assert without_links(text) == "Xem   và Sơ đồ mạng ngay"
    assert not {"mat", "kín", "hoạch", "0a1b"} & set(search_words(without_links(text)))


@pytest.mark.parametrize("question, stored", [
    ("123/2020", "Nghị định 123/2020/NĐ-CP"), ("nđ-cp", "70/2025/NĐ-CP"), ("tháng", "200.000 đồng/tháng"),
    ("GPON", "modem gpon_wifi"), ("Đà Nẵng", "khu vực Đà Nẵng"),
])
def test_signs_are_borders(question, stored):
    assert set(question_words(question)) <= set(search_words(stored))


def test_a_question_is_limited_and_skips_common_words():
    words = question_words("giá cước của gói là bao nhiêu")
    assert {"giá", "cước", "giá cước"} <= set(words) and not {"của", "là", "bao"} & set(words)
    assert question_words("của") == ["của"]
    assert len(question_words(" ".join(f"từ{i}" for i in range(500)))) == 64
