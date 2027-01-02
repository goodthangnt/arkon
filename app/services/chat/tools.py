"""
What the model of the chat can do: search and read, never change anything.

Every call loads the rights of the person again. A hidden object gets the same answer as
one that does not exist.
"""

import asyncio
import re
import uuid
from bisect import bisect_right
from dataclasses import asdict, dataclass
from typing import Literal, Optional

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from app.ai.agent_protocol import ToolCall
from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import Employee, SearchPassage, Skill, Source, WikiPage
from app.services import knowledge_query, skill_content
from app.services.access import (
    Access,
    access_of,
    document_clause,
    page_clause,
    usable_skill_clause,
)
from app.services.chat.files import FileText
from app.services.search_words import question_words, search_words
from app.services.wiki_links import LinkMask
from app.services.wiki_service import extract_wikilinks

SEARCH_HITS = 8
MAX_RESULT_CHARS = 20_000
MIN_RESULT_CHARS = 1_500

_LINK = re.compile(r"\[\[([^\]|]+)(?:\|([^\]]*))?\]\]")
_IMAGE = re.compile(r"!\[([^\]]*)\]\([^)]*\)")

NO_ROOM = "There is no room for more text. Answer now with what you have, and say what you could not read."


def _tool(name: str, description: str, required: list[str], **properties: str) -> dict:
    kinds = {"start": "integer"}
    return {"type": "function", "function": {
        "name": name, "description": description,
        "parameters": {
            "type": "object", "required": required,
            "properties": {k: {"type": kinds.get(k, "string"), "description": v} for k, v in properties.items()},
        },
    }}


SEARCH = _tool(
    "search",
    "Search the wiki and the documents of the organization, by meaning and by words. Use it first for every "
    "question about facts, rules, prices or laws. Search again with other words when the result does not fit.",
    ["query"], query="The question, or document numbers and terms. Write abbreviations out as well.",
)
READ = _tool(
    "read", "Read more of a page or document that the search found, from a given source on.",
    ["source"], source="A mark of an earlier result, such as S3.",
    start="Number of the part to start with. Leave it out to start just before the source.",
)
LIST_SKILLS = _tool(
    "list_skills", "List the instructions of the organization for kinds of work, such as checking a contract or "
    "advising a customer. Use it when the person asks for such work, not for a question about a fact.", [],
)
READ_SKILL = _tool(
    "read_skill", "Read one of these instructions, then follow it. Take facts from the search, not from it.",
    ["slug"], slug="From list_skills.", path="Another file of the skill. Leave it out for the main one.",
)
SEARCH_FILE = _tool(
    "search_file", "Search in a file that the person attached.",
    ["file", "query"], file="Name of the file.", query="Words to look for.",
)
READ_FILE = _tool(
    "read_file", "Read a file that the person attached, from a given part on.",
    ["file"], file="Name of the file.", start="Number of the part to start with. The first is 1.",
)


@dataclass(frozen=True)
class Mark:
    """One passage that an answer can cite."""
    kind: Literal["page", "source", "file"]
    id: str
    title: str
    label: str
    start: int  # in the text; of a file with pages, in the page
    page: Optional[int] = None  # of a document or file with more than one


@dataclass(frozen=True)
class Step:
    kind: Literal["search", "read", "skill", "file", "pictures"]
    text: str


class AccountGone(Exception):
    """The account was switched off while an answer was written."""


async def rights_of(db: AsyncSession, employee_id: uuid.UUID) -> Access:
    person = (await db.execute(
        select(Employee).where(Employee.id == employee_id, Employee.is_active)
    )).scalar_one_or_none()
    if person is None:
        raise AccountGone
    return access_of(person)


def plain_links(text: str) -> str:
    """Links become their words; masked links and images disappear."""
    def name(match: re.Match) -> str:
        if match[1].startswith("restricted/"):
            return ""
        return match[2] or match[1].rsplit("/", 1)[-1].replace("-", " ")

    return _LINK.sub(name, _IMAGE.sub("", text))


class Toolbox:
    """The tools for one answer, and a record of everything they returned."""

    def __init__(self, employee_id: uuid.UUID, files: list[FileText], confidential: bool):
        self.employee_id = employee_id
        self.files = files
        # Then searches may contain text of the files and go only to an in-house search model
        self.confidential = confidential
        self.marks: dict[str, Mark] = {}
        self.used: set[str] = set()
        self.words_only = False
        # Joins the first search: the words that the model chooses often miss what was asked
        self.question = ""
        self._names: dict[Mark, str] = {}

    @property
    def definitions(self) -> list[dict]:
        return [SEARCH, READ, LIST_SKILLS, READ_SKILL, *([SEARCH_FILE, READ_FILE] if self.files else [])]

    def _mark(self, mark: Mark) -> str:
        if mark not in self._names:
            self._names[mark] = f"S{len(self._names) + 1}"
            self.marks[self._names[mark]] = mark
        if mark.kind != "file":
            self.used.add(f"{mark.kind}:{mark.id}")
        return self._names[mark]

    async def call(self, call: ToolCall, limit: int) -> tuple[str, Optional[Step]]:
        """The result for the model, at most `limit` characters, and what the person sees."""
        if call.error:
            return f"Error: {call.error} Call the tool again.", None
        if limit < MIN_RESULT_CHARS:
            return NO_ROOM, None
        limit = min(limit, MAX_RESULT_CHARS)
        handler = {
            "search": self.search, "read": self._read, "list_skills": self._list_skills,
            "read_skill": self._read_skill, "search_file": self._search_file, "read_file": self._read_file,
        }.get(call.name)
        if handler is None:
            return f"Error: there is no tool {call.name[:50]}.", None
        allowed = {k for d in self.definitions if d["function"]["name"] == call.name
                   for k in d["function"]["parameters"]["properties"]}
        arguments = {k: v for k, v in call.arguments.items() if k in allowed and v is not None}
        try:
            return await handler(limit=limit, **arguments)
        except AccountGone:
            raise
        except (TypeError, ValueError) as exc:
            logger.info(f"chat: wrong arguments for {call.name}: {type(exc).__name__}")
            return "Error: the arguments do not fit. Read the description of the tool and call it again.", None
        except Exception as exc:
            logger.warning(f"chat: tool {call.name} failed: {type(exc).__name__}")
            return "Error: the tool does not work right now. Answer with what you have and say so.", None

    def _join(self, parts: list[tuple[Mark, str, set[str]]], limit: int) -> tuple[str, int]:
        """As many whole passages as fit, and how many they are. At least one, cut if needed.
        The third value of a part is what its text names besides its own page."""
        out, size = [], 0
        for mark, text, linked in parts:
            where = " › ".join(x for x in (mark.title, mark.label) if x)
            page = f", page {mark.page}" if mark.page else ""
            block = f"({where}{page})\n{text.strip()}"
            if out and size + len(block) + 12 > limit:
                break
            # A passage gets its mark only when the model really sees it
            out.append(f"[{self._mark(mark)}] {block}"[:limit])
            self.used |= linked
            size += len(out[-1]) + 2
        return "\n\n".join(out), len(out)

    # --- Wiki and documents -------------------------------------------------

    async def search(self, query: str, limit: int) -> tuple[str, Step]:
        query = str(query)[:1_000]
        asked, self.question = self.question, ""
        wanted = f"{query}\n{asked}" if asked and asked != query else query
        async with async_session_factory() as db:
            access = await rights_of(db, self.employee_id)
            provider, by_meaning = None, True
            if self.confidential:
                provider = await ProviderRegistry(db).get_in_house_embedding()
                by_meaning = provider is not None
            result = await knowledge_query.search(
                db, access, wanted, limit=SEARCH_HITS, provider=provider, by_meaning=by_meaning)
            documents = [h.owner_id for h in result.hits if h.kind == "source"]
            offsets = (await db.execute(
                select(Source.id, Source.page_offsets).where(Source.id.in_(documents))
            )).tuples().all() if documents else []
            linked = await linked_pages(db, [(h.owner_id, h.text) if h.kind == "page" else None for h in result.hits])
            several = {source_id for source_id, starts in offsets if len(starts or []) > 1}
        self.words_only = self.words_only or result.words_only or not by_meaning
        step = Step("search", query)
        if not result.hits:
            return "Nothing found. Try other words, or say that the documents of this person do not contain it.", step
        text, _ = self._join([
            (Mark(h.kind, str(h.owner_id), h.title, h.label, h.start_char,
                  h.page_number if h.owner_id in several else None), plain_links(h.text), pages)
            for h, pages in zip(result.hits, linked)
        ], limit)
        return f"Results, the best first. Use read to see more around one of them.\n\n{text}", step

    async def _read(self, source: str, limit: int, start: Optional[int] = None) -> tuple[str, Optional[Step]]:
        mark = self.marks.get(str(source).strip("[] "))
        if mark and mark.kind == "file":
            return "Error: this is a part of an attached file. Use read_file or search_file.", None
        if mark is None:
            return "Error: there is no such source. Use a mark of an earlier search result.", None
        owner_id = uuid.UUID(mark.id)
        async with async_session_factory() as db:
            access = await rights_of(db, self.employee_id)
            owner = await visible_owner(db, access, mark.kind, owner_id)
            if owner is None:
                return "Error: this source is not available any more.", None
            passages = await passages_of(db, mark.kind, owner)
            texts = [p.text for p in passages]
            linked: list[set[str]] = [set() for _ in texts]
            if isinstance(owner, WikiPage):
                mask = await LinkMask.load(db, access, texts)
                texts = [mask.show(owner.id, owner.scope_id, text) for text in texts]
                linked = await linked_pages(db, [(owner.id, text) for text in texts])
        if start is None:
            found = max((i for i, p in enumerate(passages) if p.start_char <= mark.start), default=0)
            first = max(0, found - 1)
        else:
            first = max(0, int(start) - 1)
        offsets = getattr(owner, "page_offsets", None) or []
        text, count = self._join([
            (Mark(mark.kind, mark.id, mark.title, p.label, p.start_char,
                  bisect_right(offsets, p.start_char) if len(offsets) > 1 else None),
             plain_links(text), pages)
            for p, text, pages in list(zip(passages, texts, linked))[first:]
        ], limit)
        return _with_rest(text, first, count, len(passages)), Step("read", mark.title)

    # --- Skills -------------------------------------------------------------

    async def _list_skills(self, limit: int) -> tuple[str, Step]:
        async with async_session_factory() as db:
            access = await rights_of(db, self.employee_id)
            skills = (await db.scalars(
                select(Skill).where(usable_skill_clause(access)).order_by(Skill.knowledge_type_id.is_(None), Skill.name)
            )).all()
        lines = []
        for skill in skills:
            assert skill.storage_path
            about = await skill_content.description(skill.id, skill.current_version, skill.storage_path)
            self.used.add(f"skill:{skill.id}")
            lines.append(f"- {skill.name} (slug: {skill.slug}): {about}")
        return "\n".join(lines)[:limit] or "There are no instructions for this person.", Step("skill", "")

    async def _read_skill(self, slug: str, limit: int, path: str = skill_content.MAIN_FILE) -> tuple[str, Optional[Step]]:
        async with async_session_factory() as db:
            access = await rights_of(db, self.employee_id)
            skill = await db.scalar(select(Skill).where(Skill.slug == str(slug), usable_skill_clause(access)))
        if skill is None:
            return "Error: there is no such skill. Use list_skills.", None
        assert skill.storage_path
        found, names = await skill_content.read_text(skill.storage_path, str(path))
        readable = ", ".join(n for n in names if skill_content.is_text_file(n))
        self.used.add(f"skill:{skill.id}")
        if found is None:
            return f"Error: the skill has no such text file. Its files: {readable}"[:limit], None
        text = found.text if len(found.text) < limit - 300 else found.text[:limit - 300] + "\n(cut, the file is longer)"
        return f"{text}\n\nFiles of this skill: {readable}"[:limit], Step("skill", skill.name)

    # --- Attached files -----------------------------------------------------

    def _file(self, name: str) -> Optional[FileText]:
        name = str(name).strip().lower()
        return next((f for f in self.files if f.name.lower() == name), self.files[0] if len(self.files) == 1 else None)

    def file_parts(self, file: FileText, indexes: list[int], limit: int) -> tuple[str, int]:
        text, count = self._join([
            (Mark("file", str(file.id), file.name, file.passages[i].label, *file.place(file.passages[i].start)),
             file.passages[i].text, set())
            for i in indexes
        ], limit)
        file.shown.update(indexes[:count])
        return text, count

    async def _read_file(self, file: str, limit: int, start: int = 1) -> tuple[str, Optional[Step]]:
        found = self._file(file)
        if found is None:
            return f"Error: there is no such file. Attached: {', '.join(f.name for f in self.files)}"[:limit], None
        first = max(0, int(start) - 1)
        total = len(found.passages)
        text, count = self.file_parts(found, list(range(first, total)), limit)
        return _with_rest(text, first, count, total), Step("file", found.name)

    async def best_parts(self, file: FileText, query: str) -> list[int]:
        scores = await asyncio.to_thread(_scores, file, query)
        return sorted(scores, key=lambda i: (-scores[i], i))[:SEARCH_HITS]

    async def _search_file(self, file: str, query: str, limit: int) -> tuple[str, Optional[Step]]:
        found = self._file(file)
        if found is None:
            return f"Error: there is no such file. Attached: {', '.join(f.name for f in self.files)}"[:limit], None
        best = await self.best_parts(found, str(query))
        step = Step("file", found.name)
        if not best:
            return "No part of the file contains these words. Read the file, or try other words.", step
        text, count = self.file_parts(found, best, limit)
        numbers = ", ".join(str(i + 1) for i in best[:count])
        return f"{text}\n\n(These are parts {numbers} of {len(found.passages)}.)", step


def _scores(file: FileText, query: str) -> dict[int, int]:
    """Passages with words of the query."""
    asked = question_words(query)
    scores = {}
    for i, passage in enumerate(file.passages):
        words = set(search_words(f"{passage.label}\n{passage.text}"))
        # A pair of neighbouring syllables says more than a single one
        if score := sum(2 if " " in word else 1 for word in asked if word in words):
            scores[i] = score
    return scores


def _with_rest(text: str, first: int, count: int, total: int) -> str:
    if not text:
        return f"There is no such part. The text has {total} parts."
    last = first + count
    more = f" Continue with start={last + 1}." if last < total else " This is the end."
    return f"{text}\n\n(Parts {first + 1} to {last} of {total}.{more})"


# ---------------------------------------------------------------------------
# Objects by id, with the rights of the reader
# ---------------------------------------------------------------------------

async def visible_owner(db: AsyncSession, access: Access, kind: str, owner_id: uuid.UUID):
    if kind == "page":
        return await db.scalar(select(WikiPage).where(WikiPage.id == owner_id, page_clause(access, "view")))
    return await db.scalar(select(Source).where(Source.id == owner_id, document_clause(access, "view")))


async def linked_pages(db: AsyncSession, texts: list[Optional[tuple[uuid.UUID, str]]]) -> list[set[str]]:
    """For each text of a page, the pages that it links to. The model reads their names."""
    slugs = [set(extract_wikilinks(item[1])) if item else set() for item in texts]
    if not any(slugs):
        return [set() for _ in texts]
    target = aliased(WikiPage)
    rows = (await db.execute(
        select(WikiPage.id, target.slug, target.id)
        .join(target, target.scope_id.is_not_distinct_from(WikiPage.scope_id))
        .where(WikiPage.id.in_({item[0] for item in texts if item}), target.slug.in_(set().union(*slugs)))
    )).tuples().all()
    return [{f"page:{i}" for owner, slug, i in rows if item and owner == item[0] and slug in wanted}
            for item, wanted in zip(texts, slugs)]


async def passages_of(db: AsyncSession, kind: str, owner) -> list[SearchPassage]:
    column, model = (SearchPassage.page_id, WikiPage) if kind == "page" else (SearchPassage.source_id, Source)
    return list(await db.scalars(
        select(SearchPassage).join(model, model.id == column)
        .where(column == owner.id, SearchPassage.owner_hash == model.search_hash)
        .order_by(SearchPassage.position)
    ))


def mark_entry(number: int, mark: Mark) -> dict:
    return {"n": number, **asdict(mark)}
