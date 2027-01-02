"""
Styles of answers: skills whose text goes with every question of a conversation, such as
"which prices an answer for a call center must list".

Other skills are read only when the model decides to. Models do not do that for a simple
question, so what must always hold is a style, which the person sees and chooses.
"""

import uuid
from dataclasses import dataclass
from typing import Optional

from fastapi import HTTPException
from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.database.models import Department, Employee, EmployeeDepartment, Skill
from app.services import skill_content
from app.services.access import Access, usable_skill_clause

MAX_STYLE_CHARS = 16_000


class StyleNotUsable(Exception):
    """The text can be shown."""


@dataclass(frozen=True)
class Style:
    id: uuid.UUID
    name: str
    storage_path: str


async def styles_for(db: AsyncSession, access: Access) -> list[Style]:
    skills = await db.scalars(
        select(Skill).where(Skill.answer_style, usable_skill_clause(access)).order_by(Skill.name))
    return [Style(s.id, s.name, s.storage_path or "") for s in skills]


async def find_style(db: AsyncSession, access: Access, style_id: uuid.UUID) -> Style:
    found = next((s for s in await styles_for(db, access) if s.id == style_id), None)
    if found is None:
        raise HTTPException(409, "This answer style is no longer offered. Choose another one.")
    return found


async def preselected(db: AsyncSession, user: Employee) -> tuple[list[uuid.UUID], list[str]]:
    """Styles and models of the departments of a person, by name of the department. The
    caller takes the first that the person can use."""
    rows = (await db.execute(
        select(Department.chat_style_id, Department.chat_model_id)
        .join(EmployeeDepartment, EmployeeDepartment.department_id == Department.id)
        .where(EmployeeDepartment.employee_id == user.id).order_by(Department.name)
    )).all()
    return [r.chat_style_id for r in rows if r.chat_style_id], [r.chat_model_id for r in rows if r.chat_model_id]


def _without_header(text: str) -> str:
    """The header is for lists of skills, not for the model."""
    lines = text.lstrip("\ufeff").splitlines()
    if lines and lines[0].strip() == "---":
        end = next((i for i, line in enumerate(lines[1:200], 1) if line.strip() == "---"), None)
        if end is not None:
            lines = lines[end + 1:]
    return "\n".join(lines).strip()


async def style_text(storage_path: str, limit: int = MAX_STYLE_CHARS) -> str:
    """The whole text or an error. Half of the rules would give wrong answers unnoticed."""
    try:
        found, _ = await skill_content.read_text(storage_path)
    except Exception as exc:
        logger.warning(f"chat: an answer style could not be read: {type(exc).__name__}")
        raise StyleNotUsable("The answer style could not be read. Try again or choose another one.") from None
    text = _without_header(found.text) if found else ""
    if not text:
        raise StyleNotUsable("The skill of this answer style has no text.")
    if len(text) > MAX_STYLE_CHARS:
        raise StyleNotUsable("The text of this answer style is too long. At most 16,000 characters are possible.")
    if len(text) > limit:
        raise StyleNotUsable("This AI model reads too little text for this answer style. Choose another model or style.")
    return text


async def check_skill(skill: Optional[Skill]) -> None:
    """Before an administrator offers it."""
    if skill is None:
        raise HTTPException(404, "Skill not found")
    if skill.status != "active" or not skill.storage_path:
        raise HTTPException(409, "This skill is not ready yet.")
    try:
        await style_text(skill.storage_path)
    except StyleNotUsable as exc:
        raise HTTPException(422, str(exc)) from None
