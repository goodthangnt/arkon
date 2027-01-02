"""
Styles of answers in the chat.

Endpoints:
  GET /api/settings/chat-styles                   — all skills with the mark, and the choice of each department
  PUT /api/settings/chat-styles/skills/{id}       — offer a skill as a style, or stop it
  PUT /api/settings/chat-styles/departments/{id}  — what the chat preselects for a department
"""

import uuid
from typing import Optional

from fastapi import APIRouter, Depends, HTTPException
from pydantic import BaseModel, Field
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.chat_models import stored_models
from app.database import get_db
from app.database.models import Department, Employee, Skill
from app.services.audit_service import log_audit
from app.services.auth_service import require_admin
from app.services.chat.styles import check_skill
from app.services.omniroute_service import load_values

router = APIRouter()


class StyleSkillOut(BaseModel):
    id: uuid.UUID
    name: str
    offered: bool


class DepartmentChoiceOut(BaseModel):
    id: uuid.UUID
    name: str
    style_id: Optional[uuid.UUID]
    model_id: Optional[str]


class ChatStylesOut(BaseModel):
    skills: list[StyleSkillOut]
    departments: list[DepartmentChoiceOut]


class OfferBody(BaseModel):
    offered: bool


class DepartmentChoiceBody(BaseModel):
    style_id: Optional[uuid.UUID] = None
    model_id: Optional[str] = Field(default=None, max_length=300)


async def _state(db: AsyncSession) -> ChatStylesOut:
    skills = await db.scalars(
        # The built-in ones describe the work with Arkon's tools for other programs
        select(Skill).where(Skill.is_system.is_(False), Skill.status.in_(("active", "processing"))).order_by(Skill.name))
    departments = await db.scalars(select(Department).order_by(Department.name))
    return ChatStylesOut(
        skills=[StyleSkillOut(id=s.id, name=s.name, offered=s.answer_style) for s in skills],
        departments=[
            DepartmentChoiceOut(id=d.id, name=d.name, style_id=d.chat_style_id, model_id=d.chat_model_id)
            for d in departments
        ],
    )


@router.get("/settings/chat-styles", response_model=ChatStylesOut)
async def get_chat_styles(db: AsyncSession = Depends(get_db), _user: Employee = Depends(require_admin)):
    return await _state(db)


@router.put("/settings/chat-styles/skills/{skill_id}", response_model=ChatStylesOut)
async def offer_style(
    skill_id: uuid.UUID, body: OfferBody,
    db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    skill = await db.scalar(select(Skill).where(Skill.id == skill_id, Skill.is_system.is_(False)).with_for_update())
    if skill is None:
        raise HTTPException(404, "Skill not found")
    if body.offered:
        await check_skill(skill)
    else:
        await db.execute(update(Department).where(Department.chat_style_id == skill.id).values(chat_style_id=None))
    skill.answer_style = body.offered
    await log_audit(
        db, user, "update_chat_styles", "settings", "global",
        reason=f"Answer style {skill.name}: offered in the chat: {body.offered}",
    )
    await db.commit()
    return await _state(db)


@router.put("/settings/chat-styles/departments/{department_id}", response_model=ChatStylesOut)
async def choose_for_department(
    department_id: uuid.UUID, body: DepartmentChoiceBody,
    db: AsyncSession = Depends(get_db), user: Employee = Depends(require_admin),
):
    department = await db.get(Department, department_id)
    if department is None:
        raise HTTPException(404, "Department not found")
    style = None
    if body.style_id:
        style = await db.scalar(
            select(Skill).where(Skill.id == body.style_id, Skill.answer_style).with_for_update(read=True))
        if style is None:
            raise HTTPException(409, "This answer style is no longer offered. Choose another one.")
    if body.model_id and body.model_id not in stored_models(await load_values(db)).models:
        raise HTTPException(409, "This AI model is no longer offered. Choose another one.")
    department.chat_style_id = body.style_id
    department.chat_model_id = body.model_id or None
    await log_audit(
        db, user, "update_chat_styles", "settings", "global",
        reason=f"Chat of {department.name}: answer style {style.name if style else '-'}, AI model {body.model_id or '-'}",
    )
    await db.commit()
    return await _state(db)
