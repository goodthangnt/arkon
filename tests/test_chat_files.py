"""Text of attached files, marks in the text of the model, and answers that arrive in pieces."""

import io
import json
import sys
import time
import zipfile
from datetime import datetime
from types import SimpleNamespace

import fitz
import httpx
import openpyxl
import pandas as pd
import pytest
from docx import Document
from PIL import Image

from app.ai.agent_protocol import AssistantTurn
from app.ai.providers.base import ProviderConfig, ProviderType
from app.ai.providers.openai_provider import OpenAILLM
from app.services.chat import extract, files
from app.services.chat.citations import Citations, without_marks
from app.services.chat.extract import UnreadableFile
from app.services.chat.tools import plain_links
from app.services.passage_split import split_text


def read_content(kind, data):
    pictures = {}
    return extract.extract(kind, data, pictures.__setitem__), pictures


def picture(size=(400, 600)):
    out = io.BytesIO()
    Image.new("RGB", size, "gray").save(out, "PNG")
    return out.getvalue()


def pdf(*pages):
    """A text, or None for a scan, or both with "scan:"."""
    with fitz.open() as doc:
        for text in pages:
            page = doc.new_page()
            if text is None or text.startswith("scan:"):
                page.insert_image(page.rect, stream=picture())
            if text:
                page.insert_text((50, 50), text.removeprefix("scan:"))
        return doc.tobytes()


def test_pdf_with_scans():
    pages, pictures = read_content("pdf", pdf("Clause one", None, "scan:Page 3", ""))
    assert "Clause one" in pages[0] and len(pages) == 4
    assert list(pictures) == [2, 3] and pictures[2].startswith(b"\xff\xd8")


def test_a_logo_does_not_make_a_page_a_scan():
    with fitz.open() as doc:
        page = doc.new_page()
        page.insert_image(fitz.Rect(0, 0, 80, 80), stream=picture((50, 50)))
        page.insert_text((50, 200), "Contract")
        assert read_content("pdf", doc.tobytes())[1] == {}


def test_xlsx_keeps_every_sheet_and_the_first_row():
    out = io.BytesIO()
    with pd.ExcelWriter(out) as book:
        pd.DataFrame([["Price list", None], ["Channel", "1,000"]]).to_excel(book, sheet_name="A", header=False, index=False)
        pd.DataFrame([["Second"]]).to_excel(book, sheet_name="B", header=False, index=False)
    pages, _ = read_content("xlsx", out.getvalue())
    assert len(pages) == 2 and "Price list" in pages[0] and "| Channel | 1,000 |" in pages[0] and "Second" in pages[1]


def test_a_picture_is_one_unread_page():
    pages, pictures = read_content("png", picture((5000, 100)))
    assert pages == [""] and Image.open(io.BytesIO(pictures[1])).size[0] == 2400


def sheet(cells):
    """An XLSX with only these cells."""
    rows = "".join(f'<row r="{r}"><c r="{c}{r}" t="inlineStr"><is><t>{v}</t></is></c></row>' for c, r, v in cells)
    out = io.BytesIO()
    pd.DataFrame([["x"]]).to_excel(out, header=False, index=False)
    changed = io.BytesIO()
    with zipfile.ZipFile(out) as old, zipfile.ZipFile(changed, "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.namelist():
            text = old.read(item)
            if item == "xl/worksheets/sheet1.xml":
                text = (f'<worksheet xmlns="http://schemas.openxmlformats.org/spreadsheetml/2006/main">'
                        f"<sheetData>{rows}</sheetData></worksheet>").encode()
            new.writestr(item, text)
    return changed.getvalue()


def test_a_far_cell_does_not_create_the_cells_before_it():
    start = time.monotonic()
    pages, _ = read_content("xlsx", sheet([("A", 1, "First"), ("XFD", 1_048_576, "Last")]))
    assert pages == ["## Sheet1\n| First |  |\n|  | Last |"] and time.monotonic() - start < 20


def test_cells_keep_their_usual_form():
    out = io.BytesIO()
    pd.DataFrame([[1500000.0, 2.5, datetime(2027, 1, 2), None, "a\nb"]]).to_excel(out, header=False, index=False)
    assert "| 1500000 | 2.5 | 2027-01-02 | a b |" in read_content("xlsx", out.getvalue())[0][0]


def test_only_known_picture_formats_are_opened():
    out = io.BytesIO()
    Image.new("RGB", (10, 10)).save(out, "TIFF")
    with pytest.raises(Exception, match="cannot identify"):
        read_content("png", out.getvalue())
    out = io.BytesIO()
    Image.new("1", (20_000, 6_000)).save(out, "PNG")
    with pytest.raises(UnreadableFile, match="too large"):
        read_content("png", out.getvalue())


def test_word_tables_lists_and_pictures():
    document = Document()
    document.add_heading("Price list", 1)
    document.add_paragraph("First", style="List Number")
    document.add_paragraph("Second", style="List Number")
    table = document.add_table(2, 2)
    for cell, text in zip((c for row in table.rows for c in row.cells), ("Channel", "Price", "100 Mbps", "500.000")):
        cell.text = text
    document.add_picture(io.BytesIO(picture()))
    document.add_picture(io.BytesIO(picture((50, 50))))
    document.add_paragraph("a < b & c")
    out = io.BytesIO()
    document.save(out)
    pages, pictures = read_content("docx", out.getvalue())
    assert "# Price list" in pages[0] and "| Channel | Price |\n| --- | --- |\n| 100 Mbps | 500.000 |" in pages[0]
    assert "a < b & c" in pages[0] and "[picture, see page 2]" in pages[0] and "First" in pages[0]
    assert pages[1:] == [""] and list(pictures) == [2]


def test_formulas_without_a_result_are_shown():
    book = openpyxl.Workbook()
    book.active.append([2, 3, "=A1*B1"])
    out = io.BytesIO()
    book.save(out)
    assert "| 2 | 3 | =A1*B1 |" in read_content("xlsx", out.getvalue())[0][0]


async def in_a_process(tmp_path, kind, data):
    (tmp_path / "original").write_bytes(data)
    return await files._extract(kind, tmp_path)


@pytest.mark.asyncio
async def test_a_file_is_read_in_a_process_of_its_own(tmp_path):
    result = await in_a_process(tmp_path, "pdf", pdf("Clause one", None))
    assert len(result["pages"]) == 2 and "Clause one" in result["pages"][0]
    assert (tmp_path / "page-2.jpg").exists() and not (tmp_path / "page-1.jpg").exists()


@pytest.mark.asyncio
async def test_a_file_that_needs_too_much_memory_ends_only_itself(tmp_path, monkeypatch):
    # The real limit, only smaller, so that the test is short
    small = tmp_path / "python"
    small.write_text(
        f"#!/bin/sh\nexec {sys.executable} -c 'import sys; from pathlib import Path; from app.services.chat import extract; "
        "extract.MAX_MEMORY_BYTES = 200 * 1024 ** 2; extract.main(sys.argv[3], Path(sys.argv[4]))' \"$@\"\n")
    small.chmod(0o700)
    monkeypatch.setattr(files, "sys", SimpleNamespace(executable=str(small)))
    body = "<w:p/>" * (1024 * 1024)
    out = io.BytesIO()
    Document().save(out)
    with zipfile.ZipFile(out) as old, zipfile.ZipFile(tmp_path / "original", "w", zipfile.ZIP_DEFLATED) as new:
        for item in old.namelist():
            text = old.read(item)
            new.writestr(item, text.replace(b"<w:body>", b"<w:body>" + body.encode()) if item == "word/document.xml" else text)
    try:
        assert "too much" in (await files._extract("docx", tmp_path))["error"]
    except UnreadableFile as exc:
        assert "too much" in str(exc)


@pytest.mark.asyncio
async def test_a_file_that_takes_too_long_is_ended(tmp_path, monkeypatch):
    monkeypatch.setattr(files, "READING_SECONDS", 0.01)
    with pytest.raises(UnreadableFile, match="too much"):
        await in_a_process(tmp_path, "pdf", pdf("x"))


@pytest.mark.parametrize("line", [
    "# a" + " " * 1_900 + "b", "# a" + "#" * 1_900 + "b", "| " + "- " * 900 + "x", "[" * 1_900, "|" + " " * 1_900 + "x",
])
def test_no_text_makes_the_cutting_slow(line):
    start = time.monotonic()
    assert split_text("\n".join(["| a |", *[line] * 200]))
    assert time.monotonic() - start < 3


def test_a_heading_loses_its_closing_signs():
    passages = split_text("## Price list ##  \nText")
    assert passages[0].label == "Price list" and split_text("#no heading\nText")[0].label == ""


def bomb():
    out = io.BytesIO()
    with zipfile.ZipFile(out, "w", zipfile.ZIP_DEFLATED) as archive:
        archive.writestr("word/document.xml", b"0" * (101 * 1024 * 1024))
    return out.getvalue()


@pytest.mark.parametrize("kind, data, message", [
    ("pdf", pdf(""), "no text"), ("pdf", pdf(*["x"] * 201), "200 pages"),
    ("docx", bomb(), "too much"), ("xlsx", bomb(), "too much"),
])
def test_what_cannot_be_read_says_why(kind, data, message):
    with pytest.raises(UnreadableFile, match=message):
        read_content(kind, data)


@pytest.mark.asyncio
@pytest.mark.parametrize("kind, data", [("pdf", b"nothing"), ("docx", b"nothing"), ("xlsx", b"PK"), ("png", b"nothing")])
async def test_a_damaged_file(tmp_path, kind, data):
    assert "damaged" in (await in_a_process(tmp_path, kind, data))["error"]


def test_a_protected_pdf():
    with fitz.open() as doc:
        doc.new_page().insert_text((50, 50), "x")
        data = doc.tobytes(encryption=fitz.PDF_ENCRYPT_AES_256, user_pw="a", owner_pw="b")
    with pytest.raises(UnreadableFile, match="password"):
        read_content("pdf", data)


@pytest.mark.parametrize("size", [1, 2, 5, 12, 13, 1000])
@pytest.mark.parametrize("text, clean, cited", [
    ("Price 5 [S2], and [S1][S2].", "Price 5[^1], and[^2][^1].", ["S2", "S1"]),
    ("Both [S1, S3] and [S1; S1]", "Both[^1][^2] and[^1]", ["S1", "S3"]),
    ("Invented [S9] and [^1] stay out", "Invented and stay out", []),
    ("<think>[S1] secret</think>\nAnswer [S3]", "\nAnswer[^1]", ["S3"]),
    ("A [link](x) and [ ] and a < b <thin", "A [link](x) and [ ] and a < b <thin", []),
    ("Open [S1", "Open [S1", []),
    ("<think>a</think>b<think>c</think>Answer [S1]", "bAnswer[^1]", ["S1"]),
])
def test_marks(size, text, clean, cited):
    citations = Citations({"S1", "S2", "S3"})
    out = "".join(citations.feed(text[i:i + size]) for i in range(0, len(text), size)) + citations.end()
    assert " ".join(out.split()) == " ".join(clean.split()) and citations.cited == cited
    assert "[^" not in without_marks(out)


def test_links_become_words():
    text = "See [[concept/a|Price list]], [[concept/price-list]] and [[restricted/abc]]. ![x](http://evil/p.png)"
    assert plain_links(text) == "See Price list, price list and . "


async def collect(monkeypatch, *chunks):
    body = "".join(f"data: {json.dumps(c)}\n\n" for c in chunks) + "data: [DONE]\n\n"
    sent = []

    def answer(request):
        sent.append(json.loads(request.content))
        return httpx.Response(200, headers={"content-type": "text/event-stream"}, text=body)

    monkeypatch.setattr("httpx._client.AsyncHTTPTransport", lambda **_: httpx.MockTransport(answer))
    llm = OpenAILLM(ProviderConfig(ProviderType.OPENAI, "k", "m", "http://router.example/v1"))
    messages = [{"role": "user", "content": "x"}]
    return [p async for p in llm.stream(messages, [{"type": "function"}], "s", 5, False)], sent


def chunk(finish=None, **delta):
    return {"id": "1", "object": "chat.completion.chunk", "created": 1, "model": "m",
            "choices": [{"index": 0, "delta": delta, "finish_reason": finish}]}


@pytest.mark.asyncio
async def test_stream_joins_text_and_calls(monkeypatch):
    def part(index, **fields):
        return [{"index": index, **fields}]

    pieces, sent = await collect(
        monkeypatch, chunk(role="assistant"), chunk(content="Hel"), chunk(content="lo"),
        chunk(tool_calls=part(0, id="a", type="function", function={"name": "search", "arguments": '{"que'})),
        chunk(tool_calls=part(0, function={"arguments": 'ry": "x"}'})),
        chunk(tool_calls=part(1, id="b", type="function", function={"name": "read", "arguments": "{broken"})),
        chunk("tool_calls"),
    )
    *texts, turn = pieces
    assert "".join(texts) == "Hello" and isinstance(turn, AssistantTurn) and turn.finish_reason == "tool_use"
    assert [(c.id, c.name, c.arguments, bool(c.error)) for c in turn.tool_calls] == [
        ("a", "search", {"query": "x"}, False), ("b", "read", {}, True)]
    assert sent[0]["stream"] is True and sent[0]["tool_choice"] == "none" and sent[0]["max_tokens"] == 5


@pytest.mark.asyncio
@pytest.mark.parametrize("reason, expected", [(None, "incomplete"), ("content_filter", "incomplete"), ("length", "max_tokens"), ("stop", "end_turn")])
async def test_an_answer_that_the_service_cut_off_is_not_complete(monkeypatch, reason, expected):
    pieces, _ = await collect(monkeypatch, chunk(content="Half a"), *([chunk(reason)] if reason else []))
    assert pieces[-1].finish_reason == expected
