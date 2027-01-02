"""
Files that a person attaches to a conversation.

Original and text stay in a bucket of their own. The background worker reads the text, and
turns scans and images into pictures. A picture is read only by the model that the person
chose for the conversation, and not before they ask something.

Nothing here writes the name or the content of a file into a log.
"""

import asyncio
import json
import os
import re
import sys
import uuid
from asyncio.subprocess import DEVNULL
from bisect import bisect_right
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from pathlib import Path
from tempfile import TemporaryDirectory
from typing import AsyncIterator, Optional

from loguru import logger
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import quota
from app.ai.providers.base import VisionProvider
from app.database import async_session_factory
from app.database.models import ChatConversation, ChatFile
from app.services.chat.extract import IMAGE_TYPES, TOO_MUCH, UnreadableFile
from app.services.passage_split import Passage, split_text
from app.services.storage_service import chat_storage

MAX_FILE_BYTES = 20 * 1024 * 1024
MAX_FILES = 20  # of one conversation
FILE_TYPES = ("pdf", "docx", "xlsx", *IMAGE_TYPES)
READING_SECONDS = 240  # of one file
PICTURES_AT_ONCE = 4
PICTURE_TIMEOUT_SECONDS = 120

_OBJECT = re.compile(r"[0-9a-f-]{36}/([0-9a-f-]{36})/(?:original|text\.json|page-\d+\.jpg)")
_ROOT = Path(__file__).resolve().parents[3]
_PAGE_PROMPT = (
    "Write down ALL text of this page exactly as it is, in its language. Keep headings, lists and tables "
    "as Markdown. Add nothing and explain nothing. If there is no text, describe in two sentences what the "
    "picture shows."
)


def file_type(name: str) -> str:
    return name.rsplit(".", 1)[-1].lower() if "." in name else ""


def storable(text: str) -> str:
    """Without signs that PostgreSQL refuses."""
    return text.replace("\x00", "").encode("utf-8", "ignore").decode()


def prefix_of(conversation_id: uuid.UUID, file_id: Optional[uuid.UUID] = None) -> str:
    return f"{conversation_id}/{file_id}/" if file_id else f"{conversation_id}/"


# ---------------------------------------------------------------------------
# Reading the text, in the background worker
# ---------------------------------------------------------------------------

async def _extract(kind: str, folder: Path) -> dict:
    """Run `extract.py` for the file in this folder."""
    process = await asyncio.create_subprocess_exec(
        sys.executable, "-m", "app.services.chat.extract", kind, str(folder),
        stdin=DEVNULL, stdout=DEVNULL, stderr=DEVNULL, cwd=_ROOT,
        env={"PATH": os.environ.get("PATH", ""), "PYTHONPATH": str(_ROOT), "OPENBLAS_NUM_THREADS": "1"},
    )
    try:
        await asyncio.wait_for(process.wait(), READING_SECONDS)
    except TimeoutError:
        raise UnreadableFile(TOO_MUCH) from None
    finally:
        if process.returncode is None:
            process.kill()
            await process.wait()
    result = folder / "result.json"
    if process.returncode != 0 or not result.exists():  # ended by one of its limits
        raise UnreadableFile(TOO_MUCH)
    return json.loads(result.read_bytes())


async def _read_and_store(prefix: str, kind: str) -> dict:
    """What the row of the file gets."""
    with TemporaryDirectory(prefix="arkon-chat-") as name:
        folder = Path(name)
        data = await asyncio.to_thread(chat_storage.download_file, f"{prefix}original")
        await asyncio.to_thread((folder / "original").write_bytes, data)
        result = await _extract(kind, folder)
        if "error" in result:
            if "cause" in result:
                logger.warning(f"chat: a {kind} file could not be read: {result['cause']}")
            return {"state": "failed", "error": result["error"]}
        size, unread = len(data), []
        for number in range(1, len(result["pages"]) + 1):
            picture = folder / f"page-{number}.jpg"
            if picture.exists():
                unread.append(number)
                size += picture.stat().st_size
                await asyncio.to_thread(
                    chat_storage.upload_file, f"{prefix}page-{number}.jpg", picture.read_bytes(), "image/jpeg")
    await asyncio.to_thread(
        chat_storage.upload_file, f"{prefix}text.json", json.dumps(result["pages"], ensure_ascii=False).encode())
    return {"state": "ready", "pages": len(result["pages"]), "unread_pages": unread, "stored_bytes": size}


async def read_file(file_id: uuid.UUID) -> None:
    """One job of the background worker."""
    async with async_session_factory() as db:
        file = await db.get(ChatFile, file_id)
    if file is None or file.state != "reading":
        return
    try:
        try:
            found = await _read_and_store(prefix_of(file.conversation_id, file.id), file_type(file.name))
        except UnreadableFile:
            raise
        except Exception as exc:
            logger.warning(f"chat: a file could not be stored: {type(exc).__name__}")
            raise UnreadableFile("The file could not be read. Attach it again.") from None
    except UnreadableFile as exc:
        found = {"state": "failed", "error": str(exc)}
    async with async_session_factory() as db:
        kept = await db.scalar(update(ChatFile).where(ChatFile.id == file_id).values(**found).returning(ChatFile.id))
        await db.commit()
    if kept is None:  # removed while it was read
        await asyncio.to_thread(chat_storage.delete_prefix, prefix_of(file.conversation_id, file.id))


# ---------------------------------------------------------------------------
# Text for an answer
# ---------------------------------------------------------------------------

@dataclass
class FileText:
    id: uuid.UUID
    conversation_id: uuid.UUID
    name: str
    pages: list[str]
    unread_pages: list[int]
    text: str = ""
    passages: list[Passage] = field(default_factory=list)
    offsets: list[int] = field(default_factory=list)
    shown: set[int] = field(default_factory=set)  # passages that the model has got

    def __post_init__(self):
        self.join()

    def join(self) -> None:
        self.offsets, position = [], 0
        for page in self.pages:
            self.offsets.append(position)
            position += len(page) + 2
        self.text = "\n\n".join(self.pages)
        self.passages = split_text(self.text)

    def place(self, start: int) -> tuple[int, Optional[int]]:
        """Offset in the page, and the page. Scanned pages can get their text later, which
        moves everything behind them, but not inside the other pages."""
        page = max(1, bisect_right(self.offsets, start))
        return start - self.offsets[page - 1], page if len(self.pages) > 1 else None

    def position(self, start: int, page: Optional[int]) -> int:
        """The offset in the whole text, as it is now."""
        return self.offsets[min(page or 1, len(self.offsets)) - 1] + start

    @property
    def shown_percent(self) -> int:
        total = sum(p.end - p.start for p in self.passages)
        if not total:
            return 100
        shown = sum(p.end - p.start for i, p in enumerate(self.passages) if i in self.shown)
        return max(1, shown * 100 // total) if shown else 0


async def load_text(file: ChatFile) -> FileText:
    try:
        raw = await asyncio.to_thread(
            chat_storage.download_file, f"{prefix_of(file.conversation_id, file.id)}text.json")
    except Exception as exc:
        logger.warning(f"chat: a stored file is missing: {type(exc).__name__}")
        raise UnreadableFile("An attached file is no longer stored. Attach it again in a new conversation.") from None
    # Cutting a long text takes a moment, in which other people must not wait
    return await asyncio.to_thread(
        FileText, file.id, file.conversation_id, file.name, json.loads(raw), list(file.unread_pages))


async def read_pictures(file: FileText, vision: VisionProvider) -> AsyncIterator[int]:
    """Read the pages that are pictures, and yield how many are done. What the model could
    not read stays in `unread_pages` and is tried again with the next question."""
    prefix = prefix_of(file.conversation_id, file.id)
    at_once = asyncio.Semaphore(PICTURES_AT_ONCE)

    async def read(number: int) -> tuple[int, str]:
        async with at_once:
            data = await asyncio.to_thread(chat_storage.download_file, f"{prefix}page-{number}.jpg")
            try:
                text = await asyncio.wait_for(
                    vision.describe_image(data, "image/jpeg", _PAGE_PROMPT), PICTURE_TIMEOUT_SECONDS)
            except Exception as exc:
                if isinstance(exc, quota.QuotaExhausted) or quota.find_reset_time(exc):
                    raise
                logger.warning(f"chat: a picture could not be read: {type(exc).__name__}")
                return number, ""
            return number, storable(text.strip())

    tasks = [asyncio.create_task(read(number)) for number in file.unread_pages]
    done = 0
    try:
        for task in asyncio.as_completed(tasks):
            number, text = await task
            done += 1
            if text:
                file.pages[number - 1] = text
                file.unread_pages.remove(number)
            yield done
    finally:
        for task in tasks:
            task.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await asyncio.to_thread(file.join)
        await asyncio.shield(_store_pages(file))


async def _store_pages(file: FileText) -> None:
    data = json.dumps(file.pages, ensure_ascii=False).encode()
    async with async_session_factory() as db:
        # The lock keeps the conversation from being deleted between the two steps
        if await db.scalar(select(ChatFile.id).where(ChatFile.id == file.id).with_for_update()):
            await asyncio.to_thread(
                chat_storage.upload_file, f"{prefix_of(file.conversation_id, file.id)}text.json", data)
            await db.execute(
                update(ChatFile).where(ChatFile.id == file.id).values(unread_pages=sorted(file.unread_pages)))
            await db.commit()


# ---------------------------------------------------------------------------
# Removing
# ---------------------------------------------------------------------------

async def remove_objects(prefixes: list[str]) -> None:
    """After the rows are gone. What fails here is found by the nightly job."""
    for prefix in prefixes:
        try:
            await asyncio.to_thread(chat_storage.delete_prefix, prefix)
        except Exception as exc:
            logger.warning(f"chat: files could not be deleted: {type(exc).__name__}")


async def conversations_of(db: AsyncSession, employee_id: uuid.UUID) -> list[str]:
    """The prefixes of all files of a person, to be read before the account is deleted."""
    ids = await db.scalars(select(ChatConversation.id).where(ChatConversation.employee_id == employee_id))
    return [prefix_of(i) for i in ids]


async def remove_orphans() -> int:
    """Delete objects without a row, for example after a restore or a failed deletion."""
    def stored() -> dict[str, list[str]]:
        # A file that is being attached now may not have its row yet
        limit = datetime.now(timezone.utc) - timedelta(days=1)
        found: dict[str, list[str]] = {}
        for item in chat_storage.list_objects(""):
            # Anything else in this bucket does not belong to the chat
            if (name := _OBJECT.fullmatch(item.object_name)) and item.last_modified and item.last_modified < limit:
                found.setdefault(name[1], []).append(item.object_name)
        return found

    objects = await asyncio.to_thread(stored)
    async with async_session_factory() as db:
        known = {str(i) for i in await db.scalars(select(ChatFile.id))}
    gone = [name for file_id, names in objects.items() if file_id not in known for name in names]
    for name in gone:
        await asyncio.to_thread(chat_storage.delete_object, name)
    return len(gone)
