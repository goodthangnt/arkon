"""
Text and pictures of one attached file, in a process of its own.

A small file can describe a huge table or a deep nesting. So the process has a limit for
memory and time, and ends without harm to the worker. It gets no settings or keys.

    python -m app.services.chat.extract <type> <folder>

reads `original` in the folder and writes `result.json` and `page-<number>.jpg` there.
"""

import io
import json
import re
import resource
import sys
import zipfile
from datetime import datetime, time
from html.parser import HTMLParser
from pathlib import Path
from typing import Any, Callable, Optional

MAX_MEMORY_BYTES = 2 * 1024 ** 3
MAX_CPU_SECONDS = 200
MAX_PAGES = 200
MAX_TEXT_CHARS = 2_000_000
MAX_CELLS = 1_000_000
MAX_UNPACKED_BYTES = 100 * 1024 * 1024
MAX_PICTURES_BYTES = 200 * 1024 * 1024
MAX_PICTURE_PIXELS = 100_000_000
MAX_PICTURE_SIDE = 2_400
MIN_PICTURE_SIDE = 200  # in a Word file; smaller ones are logos and signs
MAX_STAMP_CHARS = 200
TOO_MUCH = "The file contains too much text. Split it and attach the parts that you need."
IMAGE_TYPES = ("png", "jpg", "jpeg", "webp")


class UnreadableFile(Exception):
    """The text can be shown."""


def _picture(data: bytes, min_side: int = 0) -> Optional[bytes]:
    """As JPEG, or None for a logo or sign that is smaller than `min_side`."""
    from PIL import Image, ImageOps

    with Image.open(io.BytesIO(data), formats=("PNG", "JPEG", "WEBP")) as image:
        if image.width * image.height > MAX_PICTURE_PIXELS:
            raise UnreadableFile("The picture is too large. Make it smaller and attach it again.")
        if min(image.size) < min_side:
            return None
        image.draft("RGB", (MAX_PICTURE_SIDE, MAX_PICTURE_SIDE))  # a JPEG is then decoded in a smaller size
        image.thumbnail((MAX_PICTURE_SIDE, MAX_PICTURE_SIDE))
        out = io.BytesIO()
        ImageOps.exif_transpose(image).convert("RGB").save(out, "JPEG", quality=90)
        return out.getvalue()


def _is_picture(page, text: str) -> bool:
    """Whether the real text of a page is in a picture. A scan can carry a short stamp or
    page number as text. An empty page is not a picture."""
    if not text:
        return bool(page.get_images() or page.get_drawings())
    if len(text) > MAX_STAMP_CHARS:
        return False
    half = abs(page.rect) / 2
    return any(abs(page.rect & image["bbox"]) > half for image in page.get_image_info())


def _check_archive(data: bytes) -> None:
    """Office files are ZIP archives, and a small one can unpack to gigabytes."""
    with zipfile.ZipFile(io.BytesIO(data)) as archive:
        if sum(item.file_size for item in archive.infolist()) > MAX_UNPACKED_BYTES:
            raise UnreadableFile(TOO_MUCH)


def _read_pdf(data: bytes, save: Callable[[int, bytes], None]) -> list[str]:
    import fitz

    with fitz.open(stream=data, filetype="pdf") as doc:
        if doc.needs_pass:
            raise UnreadableFile("The file is protected by a password.")
        if len(doc) > MAX_PAGES:
            raise UnreadableFile("The file has more than 200 pages. Split it and attach the parts that you need.")
        texts = []
        for page in doc:
            texts.append((page.get_text() or "").strip())
            if _is_picture(page, texts[-1]):
                zoom = min(2.0, MAX_PICTURE_SIDE / max(page.rect.width, page.rect.height, 1))
                save(len(texts), page.get_pixmap(matrix=fitz.Matrix(zoom, zoom)).tobytes("jpeg", jpg_quality=90))
        return texts


class _DocxText(HTMLParser):
    """Paragraphs, headings, lists and tables of a Word file as plain Markdown."""

    def __init__(self):
        super().__init__()
        self.out: list[str] = []
        self._now: list[str] = []
        self._lists: list[int] = []  # the next number, or 0 without numbers
        self._tables = 0
        self._cells: list[str] = []
        self._rows = 0

    def _take(self) -> str:
        text, self._now = " ".join("".join(self._now).split()), []
        return text

    def _line(self, before: str = "") -> None:
        if not self._tables and (text := self._take()):
            self.out.append(before + text)

    def handle_data(self, data: str) -> None:
        self._now.append(data)

    def handle_starttag(self, tag: str, attrs: list[tuple[str, Optional[str]]]) -> None:
        if tag == "img":
            self._now.append(f" {dict(attrs).get('src')} ")
        elif tag == "br":
            self._now.append(" ")
        elif tag in ("ol", "ul"):
            self._line(self._bullet())
            self._lists.append(1 if tag == "ol" else 0)
        elif tag == "table":
            self._line()
            self._tables += 1
            if self._tables == 1:
                self._rows, self._cells = 0, []

    def _bullet(self) -> str:
        return (f"{self._lists[-1]}. " if self._lists[-1] else "- ") if self._lists else ""

    def handle_endtag(self, tag: str) -> None:
        if tag == "li":
            before = "  " * (len(self._lists) - 1) + self._bullet()
            self._line(before)
            self._now.append(" ")  # between the entries of a list in a table
            if self._lists and self._lists[-1]:
                self._lists[-1] += 1
        elif tag in ("ol", "ul") and self._lists:
            self._lists.pop()
        elif tag == "table":
            self._tables -= 1
        elif self._tables:
            self._now.append(" ")
            if self._tables == 1 and tag in ("td", "th"):
                self._cells.append(self._take())
            elif self._tables == 1 and tag == "tr":
                if any(self._cells):
                    self.out.append("| " + " | ".join(self._cells) + " |")
                    self._rows += 1
                    if self._rows == 1 and len(self._cells) > 1:
                        self.out.append("|" + " --- |" * len(self._cells))
                self._cells = []
        elif re.fullmatch("h[1-6]", tag):
            self._line("#" * int(tag[1]) + " ")
        elif tag == "p":
            self._line()

    def text(self) -> str:
        self._line()
        blocks = []
        for line in self.out:
            # Rows of a table stay together, everything else is a paragraph
            together = blocks and line.startswith("|") and blocks[-1].rsplit("\n", 1)[-1].startswith("|")
            if together:
                blocks[-1] += "\n" + line
            else:
                blocks.append(line)
        return "\n\n".join(blocks)


def _read_docx(data: bytes, save: Callable[[int, bytes], None]) -> list[str]:
    """One page of text. Each picture counts as a further page, which a model reads."""
    import mammoth

    _check_archive(data)
    pages = [""]

    def picture(image) -> dict[str, str]:
        try:
            with image.open() as file:
                found = _picture(file.read(), MIN_PICTURE_SIDE)
        except UnreadableFile:
            raise
        except Exception:  # drawings in formats of Windows, or a broken link
            return {"src": "[a picture that cannot be read]"}
        if found is None:
            return {"src": ""}
        if len(pages) >= MAX_PAGES:
            raise UnreadableFile("The file has more than 200 pages. Split it and attach the parts that you need.")
        pages.append("")
        save(len(pages), found)
        return {"src": f"[picture, see page {len(pages)}]"}

    reader = _DocxText()
    reader.feed(mammoth.convert_to_html(io.BytesIO(data), convert_image=mammoth.images.img_element(picture)).value)
    reader.close()
    pages[0] = reader.text()
    return pages


def _cell(value: Any) -> str:
    if isinstance(value, float) and value.is_integer():
        value = int(value)
    elif isinstance(value, datetime) and value.time() == time.min:
        value = value.date()
    return " ".join(str(value).split())


def _read_xlsx(data: bytes) -> list[str]:
    import openpyxl

    _check_archive(data)
    pages, cells = [], 0
    book, formulas = (
        openpyxl.load_workbook(io.BytesIO(data), read_only=True, data_only=results, keep_links=False)
        for results in (True, False))
    for sheet, written in zip(book.worksheets, formulas.worksheets):
        # The size that the file states can be wrong, or far larger than what it contains
        sheet.reset_dimensions()
        written.reset_dimensions()
        rows: list[dict[int, str]] = []
        open_formulas: list[tuple[dict[int, str], int, str]] = []
        calculated = False
        for row, source in zip(sheet.iter_rows(values_only=True), written.iter_rows(values_only=True)):
            if not row:
                continue
            filled: dict[int, str] = {}
            for i, value in enumerate(row):
                formula = isinstance(source[i], str) and source[i].startswith("=")
                if value is not None and (text := _cell(value)):
                    filled[i] = text
                    calculated = calculated or formula
                elif formula:
                    open_formulas.append((filled, i, _cell(source[i])))
            rows.append(filled)
        if not calculated:
            # Written by a program that stores no results. Otherwise the result is an empty text
            for filled, i, text in open_formulas:
                filled[i] = text
        rows = [filled for filled in rows if filled]
        columns = sorted({i for row in rows for i in row})
        cells += len(rows) * len(columns)
        if cells > MAX_CELLS:
            raise UnreadableFile(TOO_MUCH)
        if rows:
            # Without headers, so that a title row above the table stays where it is
            lines = ["| " + " | ".join(row.get(i, "") for i in columns) + " |" for row in rows]
            pages.append("\n".join([f"## {sheet.title}", *lines]))
    return pages


def extract(kind: str, data: bytes, save: Callable[[int, bytes], None]) -> list[str]:
    """The text of each page. `save` gets a picture (JPEG) of each page whose text is in a
    picture, with its number from 1."""
    size = 0

    def keep(number: int, picture: bytes) -> None:
        nonlocal size
        size += len(picture)
        if size > MAX_PICTURES_BYTES:
            raise UnreadableFile("The file has too many scanned pages. Split it and attach the parts that you need.")
        save(number, picture)

    if kind == "pdf":
        pages = _read_pdf(data, keep)
    elif kind == "docx":
        pages = _read_docx(data, keep)
    elif kind == "xlsx":
        pages = _read_xlsx(data)
    else:
        pages = [""]
        picture = _picture(data)
        assert picture is not None
        keep(1, picture)
    if not size and not any(page.strip() for page in pages):
        raise UnreadableFile("The file contains no text.")
    if sum(len(page) for page in pages) > MAX_TEXT_CHARS:
        raise UnreadableFile(TOO_MUCH)
    # PostgreSQL and JSON readers do not accept this sign
    return [page.replace("\x00", "") for page in pages]


def main(kind: str, folder: Path) -> None:
    resource.setrlimit(resource.RLIMIT_AS, (MAX_MEMORY_BYTES, MAX_MEMORY_BYTES))
    resource.setrlimit(resource.RLIMIT_CPU, (MAX_CPU_SECONDS, MAX_CPU_SECONDS))
    resource.setrlimit(resource.RLIMIT_CORE, (0, 0))  # would contain the text

    def save(number: int, picture: bytes) -> None:
        (folder / f"page-{number}.jpg").write_bytes(picture)

    result: dict[str, Any] = {}
    try:
        try:
            result["pages"] = extract(kind, (folder / "original").read_bytes(), save)
        except UnreadableFile:
            raise
        except MemoryError:
            raise UnreadableFile(TOO_MUCH) from None
        except Exception as exc:
            result["cause"] = type(exc).__name__
            raise UnreadableFile("The file is damaged or has another format than its name says.") from None
    except UnreadableFile as exc:
        result["error"] = str(exc)
    (folder / "result.json").write_text(json.dumps(result), encoding="utf-8")


if __name__ == "__main__":
    main(sys.argv[1], Path(sys.argv[2]))
