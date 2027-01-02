"""
Conversations in the database: who may see what, and the limits for new questions.

Only the owner reads a conversation; everybody else, administrators included, gets "not
found". An answer keeps the ids of everything that was read for it. When the person loses
the right for one of them, the answer is hidden as well and is not used for later answers.
"""

import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Iterable, Optional

from fastapi import HTTPException
from sqlalchemy import and_, case, delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_models import ChatModel, chat_models
from app.database.models import (
    ChatConversation,
    ChatFile,
    ChatMessage,
    ChatQuestion,
    Employee,
    Skill,
    Source,
    WikiPage,
)
from app.services.access import (
    Access,
    access_of,
    document_clause,
    page_clause,
    usable_skill_clause,
)
from app.services.audit_service import log_audit
from app.services.chat.styles import Style, find_style
from app.services.omniroute_service import load_values

MAX_QUESTION_CHARS = 4_000
MAX_QUESTIONS = 30  # of one person in this time
QUESTIONS_WINDOW = timedelta(minutes=10)
MAX_RUNNING = 30  # answers of all people together
SILENT_AFTER = timedelta(minutes=2)
MAX_READING = 20  # files of one person that wait or are read
MAX_STORED_BYTES = 2 * 1024 ** 3  # of one person, with the pictures of scanned pages
MAX_UNUSED = 50  # conversations without a question
READING_LIMIT = timedelta(minutes=15)
PAGE_OF_CONVERSATIONS = 100


def _now() -> datetime:
    return datetime.now(timezone.utc)


def is_running(message: ChatMessage) -> bool:
    """A server that stopped leaves the row behind, without signs of life."""
    return message.state == "running" and message.alive_at is not None and message.alive_at > _now() - SILENT_AFTER


# ---------------------------------------------------------------------------
# What may be shown
# ---------------------------------------------------------------------------

async def visible(db: AsyncSession, access: Access, used: Iterable[str]) -> set[str]:
    """The part of "kind:id" that the person may see now."""
    ids: dict[str, set[uuid.UUID]] = {"page": set(), "source": set(), "skill": set()}
    for item in used:
        kind, _, value = item.partition(":")
        if kind in ids:
            ids[kind].add(uuid.UUID(value))
    queries = {
        "page": select(WikiPage.id).where(page_clause(access, "view"), WikiPage.id.in_(ids["page"])),
        "source": select(Source.id).where(document_clause(access, "view"), Source.id.in_(ids["source"])),
        "skill": select(Skill.id).where(usable_skill_clause(access), Skill.id.in_(ids["skill"])),
    }
    return {f"{kind}:{i}" for kind, query in queries.items() if ids[kind] for i in await db.scalars(query)}


def message_out(message: ChatMessage, hidden: bool = False) -> dict:
    out = {
        "id": str(message.id), "role": message.role, "text": message.text, "state": message.state,
        "error": message.error, "model_id": message.model_id, "model_name": message.model_name, "in_house": message.in_house,
        "style_id": str(message.style_id) if message.style_id else None, "style_name": message.style_name,
        "sources": message.sources, "steps": message.steps, "notices": message.notices,
        "rating": message.rating, "hidden": hidden, "created_at": message.created_at,
    }
    if message.state == "running" and not is_running(message):
        out |= {"state": "failed", "error": interrupted()}
    if hidden:
        out |= {"text": "", "sources": [], "steps": [], "notices": [], "error": None}
    return out


def interrupted() -> str:
    return "The server was restarted while it wrote this answer. Ask again."


def file_out(file: ChatFile) -> dict:
    state, error = file.state, file.error
    if state == "reading" and file.created_at < _now() - READING_LIMIT:
        state, error = "failed", "The file could not be read. Attach it again."
    return {
        "id": str(file.id), "message_id": str(file.message_id) if file.message_id else None, "name": file.name,
        "size": file.size, "state": state, "error": error, "pages": file.pages,
        "unread_pages": len(file.unread_pages),
    }


async def own_conversation(
    db: AsyncSession, employee_id: uuid.UUID, conversation_id: uuid.UUID, lock: bool = False,
) -> ChatConversation:
    query = select(ChatConversation).where(
        ChatConversation.id == conversation_id, ChatConversation.employee_id == employee_id)
    found = await db.scalar(query.with_for_update() if lock else query)
    if found is None:
        raise HTTPException(404, "Conversation not found")
    return found


async def own_message(db: AsyncSession, employee_id: uuid.UUID, message_id: uuid.UUID) -> ChatMessage:
    found = await db.scalar(
        select(ChatMessage).join(ChatConversation, ChatConversation.id == ChatMessage.conversation_id)
        .where(ChatMessage.id == message_id, ChatMessage.role == "assistant",
               ChatConversation.employee_id == employee_id)
    )
    if found is None:
        raise HTTPException(404, "Answer not found")
    return found


async def own_file(db: AsyncSession, employee_id: uuid.UUID, file_id: uuid.UUID) -> ChatFile:
    found = await db.scalar(
        select(ChatFile).join(ChatConversation, ChatConversation.id == ChatFile.conversation_id)
        .where(ChatFile.id == file_id, ChatConversation.employee_id == employee_id)
    )
    if found is None:
        raise HTTPException(404, "File not found")
    return found


async def messages_of(db: AsyncSession, conversation_id: uuid.UUID) -> list[ChatMessage]:
    return list(await db.scalars(
        select(ChatMessage).where(ChatMessage.conversation_id == conversation_id).order_by(ChatMessage.position)
    ))


async def files_of(db: AsyncSession, conversation_id: uuid.UUID) -> list[ChatFile]:
    return list(await db.scalars(
        select(ChatFile).where(ChatFile.conversation_id == conversation_id).order_by(ChatFile.created_at, ChatFile.id)
    ))


async def lock_person(db: AsyncSession, employee_id: uuid.UUID) -> None:
    """Until the end of the transaction, so that limits hold for requests at the same time."""
    await db.execute(select(Employee.id).where(Employee.id == employee_id).with_for_update())


async def check_unused(db: AsyncSession, employee_id: uuid.UUID) -> None:
    unused = await db.scalar(select(func.count()).where(
        ChatConversation.employee_id == employee_id, ~exists().where(ChatMessage.conversation_id == ChatConversation.id)))
    if (unused or 0) >= MAX_UNUSED:
        raise HTTPException(429, "You opened many conversations without a question. Try again tomorrow.")


async def check_room(db: AsyncSession, employee_id: uuid.UUID, size: int) -> None:
    """Whether the person may attach another file of this size."""
    reading, stored = (await db.execute(
        select(func.count(case((and_(ChatFile.state == "reading", ChatFile.created_at > _now() - READING_LIMIT), 1))),
               func.coalesce(func.sum(ChatFile.stored_bytes), 0))
        .join(ChatConversation, ChatConversation.id == ChatFile.conversation_id)
        .where(ChatConversation.employee_id == employee_id)
    )).one()
    if reading >= MAX_READING:
        raise HTTPException(429, "Many of your files are still being read. Wait a moment.")
    if stored + size > MAX_STORED_BYTES:
        raise HTTPException(409, "Your conversations hold too many files. Delete conversations that you no longer need.")


# ---------------------------------------------------------------------------
# A new question
# ---------------------------------------------------------------------------

@dataclass(frozen=True)
class Question:
    employee_id: uuid.UUID
    conversation_id: uuid.UUID
    message_id: uuid.UUID  # of the answer
    text: str
    model: ChatModel
    files: list[ChatFile]
    earlier: list[ChatMessage]
    style: Optional[Style] = None


async def ask(
    db: AsyncSession, user: Employee, conversation_id: uuid.UUID, text: str, model_id: str, in_house: bool,
    file_ids: set[uuid.UUID], public_ok: bool = False, style_id: Optional[uuid.UUID] = None,
) -> Question:
    """Store a question and an empty answer, or refuse it. The caller commits."""
    # One question of a person at a time
    await lock_person(db, user.id)
    conversation = await own_conversation(db, user.id, conversation_id, lock=True)
    now = _now()
    own = select(ChatMessage.id).join(ChatConversation).where(ChatConversation.employee_id == user.id)
    alive = (ChatMessage.state == "running", ChatMessage.alive_at > now - SILENT_AFTER)
    if await db.scalar(own.where(*alive).limit(1)):
        raise HTTPException(409, "Another answer is still being written. Wait for it or stop it.")
    # Counted apart from the messages, because those can be deleted
    await db.execute(delete(ChatQuestion).where(
        ChatQuestion.employee_id == user.id, ChatQuestion.asked_at < now - QUESTIONS_WINDOW))
    recent = await db.scalar(select(func.count()).where(ChatQuestion.employee_id == user.id))
    if (recent or 0) >= MAX_QUESTIONS:
        raise HTTPException(429, "You asked many questions in a short time. Wait a few minutes.")
    running = await db.scalar(select(func.count()).select_from(ChatMessage).where(*alive))
    if (running or 0) >= MAX_RUNNING:
        raise HTTPException(503, "Many people are asking right now. Try again in a minute.")

    model = next((m for m in chat_models(await load_values(db)) if m.model_id == model_id), None)
    if model is None:
        raise HTTPException(409, "This AI model is no longer offered. Choose another one.")
    if in_house and not model.in_house:
        # The person decided with the label that the page showed
        raise HTTPException(409, "This AI model is no longer marked as internal. Reload the page and choose again.")

    style = await find_style(db, access_of(user), style_id) if style_id else None

    files = await files_of(db, conversation.id)
    if {f.id for f in files if f.message_id is None} != file_ids:
        raise HTTPException(409, "The attached files have changed. Reload the page.")
    states = {file_out(f)["state"] for f in files}
    if "reading" in states:
        raise HTTPException(409, "An attached file is still being read. Wait a moment.")
    if "failed" in states:
        raise HTTPException(409, "An attached file could not be read. Remove it first.")

    earlier = await messages_of(db, conversation.id)
    last = next((m for m in reversed(earlier) if m.role == "assistant"), None)
    if files and last and last.in_house and not model.in_house and not public_ok:
        raise HTTPException(409, "The files of this conversation would leave the company now. Reload the page and confirm it.")
    position = earlier[-1].position + 1 if earlier else 0
    question = ChatMessage(
        id=uuid.uuid4(), conversation_id=conversation.id, position=position, role="user", text=text, created_at=now)
    answer = ChatMessage(
        id=uuid.uuid4(), conversation_id=conversation.id, position=position + 1, role="assistant", state="running",
        model_id=model.model_id, model_name=model.name, in_house=model.in_house, alive_at=now, created_at=now,
        style_id=style.id if style else None, style_name=style.name if style else None)
    db.add_all([question, answer, ChatQuestion(employee_id=user.id, asked_at=now)])
    await db.flush()
    await db.execute(
        update(ChatFile).where(ChatFile.conversation_id == conversation.id, ChatFile.message_id.is_(None))
        .values(message_id=question.id))
    conversation.title = conversation.title or " ".join(text.split())[:200]
    conversation.updated_at = now
    if files and not model.in_house and (file_ids or all(m.in_house is not False for m in earlier)):
        # Once for each time that files start to leave the company, without names or content
        await log_audit(
            db, user, "send", "chat_conversation", str(conversation.id),
            reason=f"{len(files)} files to the public AI model {model.name}",
        )
    return Question(user.id, conversation.id, answer.id, text, model, files, earlier, style)


# ---------------------------------------------------------------------------
# For administrators: counts only
# ---------------------------------------------------------------------------

async def usage(db: AsyncSession, days: int = 30) -> list[dict]:
    def count(condition):
        return func.count(case((condition, 1)))

    rows = await db.execute(
        select(
            ChatMessage.model_id, func.count(), count(ChatMessage.rating == 1), count(ChatMessage.rating == -1),
            count(ChatMessage.state == "failed"),
        ).where(ChatMessage.role == "assistant", ChatMessage.created_at > _now() - timedelta(days=days))
        .group_by(ChatMessage.model_id).order_by(func.count().desc())
    )
    return [
        {"model_id": model_id, "answers": answers, "good": good, "bad": bad, "failed": failed}
        for model_id, answers, good, bad, failed in rows
    ]


async def remove_empty(db: AsyncSession) -> list[uuid.UUID]:
    """Conversations that were opened for a file, but never used."""
    return list(await db.scalars(
        delete(ChatConversation).where(
            ChatConversation.created_at < _now() - timedelta(days=1),
            ~exists().where(ChatMessage.conversation_id == ChatConversation.id),
        ).returning(ChatConversation.id)
    ))
