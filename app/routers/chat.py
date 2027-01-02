"""
Chat with the documents that a person may see.

Endpoints:
  GET    /api/chat/models                         — models to choose from, the default first
  GET    /api/chat/conversations                  — own conversations, the latest first
  POST   /api/chat/conversations                  — open one, before a file or a question
  GET    /api/chat/conversations/{id}             — with messages and files
  DELETE /api/chat/conversations/{id}             — with its files, for good
  POST   /api/chat/conversations/{id}/files       — attach a file
  GET    /api/chat/files/{id}                     — the original file
  DELETE /api/chat/files/{id}                     — only before it is sent
  POST   /api/chat/conversations/{id}/messages    — ask; the answer comes as server-sent events
  POST   /api/chat/messages/{id}/stop
  PUT    /api/chat/messages/{id}/rating
  GET    /api/chat/messages/{id}/sources/{number} — the passage behind a mark
"""

import asyncio
import json
import uuid
from typing import AsyncIterator, Literal, Optional
from urllib.parse import quote

from fastapi import APIRouter, Depends, File, HTTPException, Query, Response, UploadFile
from fastapi.responses import StreamingResponse
from loguru import logger
from pydantic import BaseModel, Field
from sqlalchemy import delete, exists, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_models import chat_models
from app.database import get_db
from app.database.models import (
    ChatConversation,
    ChatFile,
    ChatMessage,
    Employee,
    WikiPage,
)
from app.services.access import access_of
from app.services.auth_service import get_current_user
from app.services.chat import answer as answers
from app.services.chat import files, store, styles
from app.services.chat.tools import passages_of, plain_links, visible_owner
from app.services.omniroute_service import load_values
from app.services.storage_service import chat_storage, safe_content_type
from app.services.wiki_links import LinkMask
from app.worker import get_arq_pool

router = APIRouter(prefix="/chat")

CONTENT_TYPES = {
    "pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg", "jpeg": "image/jpeg", "webp": "image/webp",
}


class AskBody(BaseModel):
    text: str = Field(min_length=1, max_length=store.MAX_QUESTION_CHARS)
    model_id: str = Field(min_length=1, max_length=300)
    in_house: bool  # the label that the page showed for the model
    file_ids: list[uuid.UUID] = Field(default=[], max_length=files.MAX_FILES)
    # The person agreed that files of an internal conversation go to this public model
    public_ok: bool = False
    style_id: Optional[uuid.UUID] = None


class RatingBody(BaseModel):
    rating: Optional[Literal[-1, 1]]


@router.get("/models")
async def list_models(db: AsyncSession = Depends(get_db), _user: Employee = Depends(get_current_user)):
    return [
        {"model_id": m.model_id, "name": m.name, "in_house": m.in_house, "images": m.images}
        for m in chat_models(await load_values(db)) if m.ready
    ]


@router.get("/choices")
async def get_choices(db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user)):
    """The styles of answers that the person can choose, and what a new conversation starts with."""
    offered = await styles.styles_for(db, access_of(user))
    of_styles, of_models = await styles.preselected(db, user)
    known, ready = {s.id for s in offered}, {m.model_id for m in chat_models(await load_values(db)) if m.ready}
    return {
        "styles": [{"id": str(s.id), "name": s.name} for s in offered],
        "style_id": next((str(i) for i in of_styles if i in known), None),
        "model_id": next((i for i in of_models if i in ready), None),
    }


@router.get("/conversations")
async def list_conversations(
    offset: int = Query(0, ge=0),
    db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    rows = await db.scalars(
        select(ChatConversation).where(
            ChatConversation.employee_id == user.id,
            exists().where(ChatMessage.conversation_id == ChatConversation.id),
        ).order_by(ChatConversation.updated_at.desc(), ChatConversation.id)
        .offset(offset).limit(store.PAGE_OF_CONVERSATIONS + 1)
    )
    found = [{"id": str(c.id), "title": c.title, "updated_at": c.updated_at} for c in rows]
    return {"conversations": found[:store.PAGE_OF_CONVERSATIONS], "more": len(found) > store.PAGE_OF_CONVERSATIONS}


@router.post("/conversations", status_code=201)
async def open_conversation(db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user)):
    await store.lock_person(db, user.id)
    await store.check_unused(db, user.id)
    conversation = ChatConversation(id=uuid.uuid4(), employee_id=user.id)
    db.add(conversation)
    await db.flush()
    return {"id": str(conversation.id)}


@router.get("/conversations/{conversation_id}")
async def get_conversation(
    conversation_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    conversation = await store.own_conversation(db, user.id, conversation_id)
    messages = await store.messages_of(db, conversation.id)
    seen = await store.visible(db, access_of(user), {u for m in messages for u in m.used})
    return {
        "id": str(conversation.id), "title": conversation.title,
        "messages": [store.message_out(m, hidden=not set(m.used) <= seen) for m in messages],
        "files": [store.file_out(f) for f in await store.files_of(db, conversation.id)],
    }


@router.delete("/conversations/{conversation_id}", status_code=204)
async def delete_conversation(
    conversation_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    conversation = await store.own_conversation(db, user.id, conversation_id, lock=True)
    for message in await store.messages_of(db, conversation.id):
        answers.stop(message.id)
    await db.delete(conversation)
    await db.commit()
    await files.remove_objects([files.prefix_of(conversation_id)])


# ---------------------------------------------------------------------------
# Files
# ---------------------------------------------------------------------------

@router.post("/conversations/{conversation_id}/files", status_code=201)
async def attach_file(
    conversation_id: uuid.UUID, file: UploadFile = File(...),
    db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    name = (file.filename or "").replace("\\", "/").rsplit("/", 1)[-1]
    name = "".join(c for c in name if c.isprintable()).strip()
    if files.file_type(name) not in files.FILE_TYPES:
        raise HTTPException(400, "Only PDF, DOCX, XLSX, PNG, JPG and WEBP files can be attached.")
    if len(name) > 300:
        raise HTTPException(400, "The name of the file is too long.")
    size = file.size or 0
    if size > files.MAX_FILE_BYTES:
        raise HTTPException(413, "The file is larger than 20 MB.")
    if not size:
        raise HTTPException(400, "The file is empty.")

    await store.lock_person(db, user.id)
    await store.check_room(db, user.id, size)
    await store.own_conversation(db, user.id, conversation_id, lock=True)
    attached = await store.files_of(db, conversation_id)
    if len(attached) >= files.MAX_FILES:
        raise HTTPException(409, "A conversation can have at most 20 files.")
    if name.lower() in {f.name.lower() for f in attached}:
        # The model names a file by its name
        raise HTTPException(409, "A file with this name is already attached. Rename it first.")
    data = await file.read()  # with the lock, so one person fills the memory only once
    row_id = uuid.uuid4()  # of a row that a rollback may remove
    row = ChatFile(id=row_id, conversation_id=conversation_id, name=name, size=size, stored_bytes=size,
                   state="reading", pages=0, unread_pages=[], created_at=await db.scalar(select(func.now())))
    db.add(row)
    await db.flush()
    try:
        await asyncio.to_thread(
            chat_storage.upload_file, f"{files.prefix_of(conversation_id, row_id)}original", data)
        await db.commit()
        pool = await get_arq_pool()
        await pool.enqueue_job("read_chat_file_task", str(row_id), _queue_name="skills_queue")
    except Exception as exc:
        logger.error(f"chat: a file could not be attached: {type(exc).__name__}")
        await db.rollback()
        await db.execute(delete(ChatFile).where(ChatFile.id == row_id))
        await db.commit()
        await files.remove_objects([files.prefix_of(conversation_id, row_id)])
        raise HTTPException(503, "The file could not be stored. Try again.") from None
    return store.file_out(row)


@router.get("/files/{file_id}")
async def download_file(
    file_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    file = await store.own_file(db, user.id, file_id)
    try:
        data = await asyncio.to_thread(
            chat_storage.download_file, f"{files.prefix_of(file.conversation_id, file.id)}original")
    except Exception as exc:
        logger.warning(f"chat: a stored file is missing: {type(exc).__name__}")
        raise HTTPException(404, "File not found") from None
    return Response(data, media_type=safe_content_type(CONTENT_TYPES.get(files.file_type(file.name))), headers={
        "Content-Disposition": f"attachment; filename*=UTF-8''{quote(file.name, safe='')}",
        "Cache-Control": "no-store", "X-Content-Type-Options": "nosniff",
    })


@router.delete("/files/{file_id}", status_code=204)
async def remove_file(
    file_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    file = await store.own_file(db, user.id, file_id)
    # The lock keeps a question from being sent with it at the same moment
    await store.own_conversation(db, user.id, file.conversation_id, lock=True)
    await db.refresh(file)
    if file.message_id is not None:
        raise HTTPException(409, "The file belongs to a question that was sent. Delete the conversation to remove it.")
    await db.delete(file)
    await db.commit()
    await files.remove_objects([files.prefix_of(file.conversation_id, file.id)])


# ---------------------------------------------------------------------------
# Questions and answers
# ---------------------------------------------------------------------------

def _event(kind: str, data: dict) -> str:
    return f"event: {kind}\ndata: {json.dumps(data, ensure_ascii=False, default=_plain)}\n\n"


def _plain(value):
    return value.isoformat() if hasattr(value, "isoformat") else str(value)


@router.post("/conversations/{conversation_id}/messages")
async def ask(
    conversation_id: uuid.UUID, body: AskBody,
    db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    text = body.text.replace("\x00", "").strip()
    if not text:
        raise HTTPException(400, "The question is empty.")
    question = await store.ask(
        db, user, conversation_id, text, body.model_id, body.in_house, set(body.file_ids),
        body.public_ok, body.style_id)
    await db.commit()
    # The answer can take minutes and must not keep this connection
    await db.close()

    answer = answers.Answer(question)
    answer.start()

    async def stream() -> AsyncIterator[str]:
        yield _event("start", {"message_id": str(question.message_id)})
        async for event in answer.events():
            yield _event(*event) if event else ": waiting\n\n"

    return StreamingResponse(stream(), media_type="text/event-stream", headers={
        "Cache-Control": "no-store", "X-Accel-Buffering": "no",
    })


@router.post("/messages/{message_id}/stop", status_code=204)
async def stop_answer(
    message_id: uuid.UUID, db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    message = await store.own_message(db, user.id, message_id)
    await db.execute(
        update(ChatMessage).where(ChatMessage.id == message.id, ChatMessage.state == "running")
        .values(state="stopped", alive_at=None))
    await db.commit()
    answers.stop(message.id)


@router.put("/messages/{message_id}/rating", status_code=204)
async def rate_answer(
    message_id: uuid.UUID, body: RatingBody,
    db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    message = await store.own_message(db, user.id, message_id)
    message.rating = body.rating


@router.get("/messages/{message_id}/sources/{number}")
async def get_source(
    message_id: uuid.UUID, number: int,
    db: AsyncSession = Depends(get_db), user: Employee = Depends(get_current_user),
):
    """The cited passage as it is today, with the one before and after it."""
    message = await store.own_message(db, user.id, message_id)
    access = access_of(user)
    entry = next((s for s in message.sources if s["n"] == number), None)
    if entry is None or not set(message.used) <= await store.visible(db, access, message.used):
        raise HTTPException(404, "Source not found")
    start = entry["start"]
    out = {k: entry[k] for k in ("n", "kind", "id", "title", "label", "page")}

    if entry["kind"] == "file":
        file = await store.own_file(db, user.id, uuid.UUID(entry["id"]))
        try:
            text = await files.load_text(file)
        except files.UnreadableFile:
            raise HTTPException(404, "File not found") from None
        start = text.position(start, entry["page"])
        parts = [(p.start, p.label, p.text) for p in text.passages]
    else:
        owner = await visible_owner(db, access, entry["kind"], uuid.UUID(entry["id"]))
        if owner is None:
            raise HTTPException(404, "Source not found")
        parts = [(p.start_char, p.label, p.text) for p in await passages_of(db, entry["kind"], owner)]
        if isinstance(owner, WikiPage):
            out |= {"slug": owner.slug, "scope_type": owner.scope_type,
                    "scope_id": str(owner.scope_id) if owner.scope_id else None, "title": owner.title}
            mask = await LinkMask.load(db, access, [text for _, _, text in parts])
            parts = [(start, label, mask.show(owner.id, owner.scope_id, text)) for start, label, text in parts]
    cited = max((i for i, (begin, _, _) in enumerate(parts) if begin <= start), default=0)
    out["passages"] = [
        {"label": label, "text": plain_links(text), "cited": i == cited}
        for i, (_, label, text) in enumerate(parts) if abs(i - cited) <= 1
    ]
    return out
