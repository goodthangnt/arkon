"""
Access decisions: who may see and change what.

An admin may do everything. Everybody else has grants, one per pair of
department and knowledge type, each for viewing or for viewing and uploading.
The web API, the MCP tools, notifications and reviews all ask this module, once
as a Python rule for a loaded object and once as an SQL clause for lists. Both
forms of a rule stand next to each other here and must stay equal.

Department membership (`employee_departments`) is information only and is never
read here.
"""

import uuid
from collections.abc import Iterable
from dataclasses import dataclass
from typing import Literal, Optional

from fastapi import HTTPException
from sqlalchemy import (
    String,
    and_,
    cast,
    exists,
    false,
    func,
    or_,
    select,
    true,
    tuple_,
)
from sqlalchemy.dialects.postgresql import ARRAY, JSONB
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.database.models import (
    Department,
    Employee,
    KnowledgeType,
    Skill,
    SkillContribution,
    SkillDepartment,
    Source,
    SourceDepartment,
    WikiBranch,
    WikiPage,
    WikiPageDraft,
)

Level = Literal["view", "upload"]

VIEWER, MANAGER, ADMIN = "viewer", "knowledge_manager", "admin"
ROLES = (VIEWER, MANAGER, ADMIN)

# Marks pages with text from a document without a type. Nobody can hold a grant
# for it, so only admins see such a page.
UNTYPED = "_untyped"

# Index, activity log and hot cache are stored as pages with these slugs
RESERVED_SLUGS = ("_index", "_log", "_hot")


@dataclass(frozen=True)
class Pair:
    department_id: uuid.UUID
    type_id: uuid.UUID
    type_slug: str


@dataclass(frozen=True)
class Access:
    employee_id: uuid.UUID
    is_admin: bool = False
    view: frozenset[Pair] = frozenset()  # every grant; upload includes view
    upload: frozenset[Pair] = frozenset()  # always empty for a viewer

    def pairs(self, level: Level) -> frozenset[Pair]:
        return self.view if level == "view" else self.upload

    def departments(self, level: Level) -> set[uuid.UUID]:
        return {p.department_id for p in self.pairs(level)}

    @property
    def can_change_something(self) -> bool:
        return self.is_admin or bool(self.upload)

    def covers_document(
        self, level: Level, department_ids: Iterable[uuid.UUID], type_id: Optional[uuid.UUID],
    ) -> bool:
        """View needs a grant for any department of the document, upload for all of them."""
        if self.is_admin:
            return True
        granted = {(p.department_id, p.type_id) for p in self.pairs(level)}
        wanted = {(d, type_id) for d in department_ids}
        return bool(wanted & granted) if level == "view" else bool(wanted) and wanted <= granted

    def covers_target(
        self, department_ids: Iterable[uuid.UUID], type_id: Optional[uuid.UUID],
    ) -> bool:
        """The place of a new or moved document: a type, a department, and upload on every pair."""
        return self.covers_document("upload", department_ids, type_id)

    def types_in(self, level: Level, department_id: Optional[uuid.UUID]) -> set[str]:
        return {p.type_slug for p in self.pairs(level) if p.department_id == department_id}

    def covers_page(
        self,
        level: Level,
        scope_type: Optional[str],
        scope_id: Optional[uuid.UUID],
        type_slugs: Optional[Iterable[str]],
    ) -> bool:
        """A page needs the grant for every one of its types, or it would show hidden text."""
        if self.is_admin:
            return True
        types = set(type_slugs or ())
        return scope_type == "department" and bool(types) and types <= self.types_in(level, scope_id)

    def covers_skill(self, level: Level, department_ids: Iterable[uuid.UUID]) -> bool:
        """A skill without department is visible to everyone and changed by admins only."""
        if self.is_admin:
            return True
        wanted, granted = set(department_ids), self.departments(level)
        if level == "view":
            return not wanted or bool(wanted & granted)
        return bool(wanted) and wanted <= granted


def access_of(employee: Employee) -> Access:
    """The rights of an employee now. Nothing is cached between requests."""
    if employee.role == ADMIN:
        return Access(employee_id=employee.id, is_admin=True)
    pairs = {
        Pair(g.department_id, g.knowledge_type_id, g.knowledge_type.slug): g.can_upload
        for g in employee.grants
    }
    return Access(
        employee_id=employee.id,
        view=frozenset(pairs),
        upload=frozenset(p for p, can_upload in pairs.items() if can_upload and employee.role == MANAGER),
    )


# ---------------------------------------------------------------------------
# SQL clauses
# ---------------------------------------------------------------------------

def document_clause(access: Access, level: Level):
    """Condition on Source, equal to `covers_document`."""
    if access.is_admin:
        return true()
    pairs = [(p.department_id, p.type_id) for p in access.pairs(level)]
    if not pairs:
        return false()
    rows = select(SourceDepartment.source_id).where(SourceDepartment.source_id == Source.id)
    pair = tuple_(SourceDepartment.department_id, Source.knowledge_type_id)
    granted = exists(rows.where(pair.in_(pairs)).correlate(Source))
    if level == "view":
        return granted
    # The type is compared above, so NULL never reaches this NOT IN
    return and_(granted, ~exists(rows.where(pair.not_in(pairs)).correlate(Source)))


def types_within(slugs: Iterable[str], page=WikiPage):
    """Condition: the page has types, and all of them are in `slugs`."""
    return and_(
        func.cardinality(page.knowledge_type_slugs) > 0,
        page.knowledge_type_slugs.op("<@")(cast(sorted(slugs), ARRAY(String))),
    )


def page_clause(access: Access, level: Level, page=WikiPage):
    """Condition on WikiPage or an alias of it, equal to `covers_page`. Never a reserved page."""
    normal = page.slug.not_in(RESERVED_SLUGS)
    if access.is_admin:
        return normal
    return and_(normal, or_(false(), *(
        and_(page.scope_type == "department", page.scope_id == d, types_within(access.types_in(level, d), page))
        for d in sorted(access.departments(level))
    )))


def skill_clause(access: Access):
    """Condition on Skill, equal to `covers_skill("view", …)`."""
    if access.is_admin:
        return true()
    rows = select(SkillDepartment.skill_id).where(SkillDepartment.skill_id == Skill.id).correlate(Skill)
    return or_(
        ~exists(rows),
        exists(rows.where(SkillDepartment.department_id.in_(access.departments("view")))),
    )


# ---------------------------------------------------------------------------
# Drafts and branches: they take department and types from the page
# ---------------------------------------------------------------------------

def draft_target(draft: WikiPageDraft, page: Optional[WikiPage]) -> tuple[str, Optional[uuid.UUID], list[str]]:
    """Scope and types of a draft: those of its page, or the proposed ones for a new page."""
    if page is not None:
        return page.scope_type, page.scope_id, list(page.knowledge_type_slugs or [])
    meta = draft.suggested_metadata or {}
    scope_id = meta.get("scope_id")
    return (
        meta.get("scope_type") or "global",
        uuid.UUID(str(scope_id)) if scope_id else None,
        list(meta.get("knowledge_type_slugs") or []),
    )


def covers_draft(access: Access, draft: WikiPageDraft, page: Optional[WikiPage]) -> bool:
    """See a draft: view on the page, and be the author or have upload on the page."""
    target = draft_target(draft, page)
    return access.covers_page("upload", *target) or (
        draft.author_id == access.employee_id and access.covers_page("view", *target)
    )


def _draft_place(access: Access, level: Level):
    on_page = exists(
        select(WikiPage.id)
        .where(WikiPage.id == WikiPageDraft.page_id, page_clause(access, level))
        .correlate(WikiPageDraft)
    )
    meta = WikiPageDraft.suggested_metadata
    types = func.coalesce(meta["knowledge_type_slugs"], cast([], JSONB))
    proposed = or_(false(), *(
        and_(
            meta["scope_type"].astext == "department",
            meta["scope_id"].astext == str(d),
            func.jsonb_array_length(types) > 0,
            types.op("<@")(cast(sorted(access.types_in(level, d)), JSONB)),
        )
        for d in sorted(access.departments(level))
    ))
    return or_(on_page, and_(WikiPageDraft.page_id.is_(None), proposed))


def reviewable_clause(access: Access):
    """Condition on WikiPageDraft: the user may review it, change it, or withdraw the own one."""
    if access.is_admin:
        return true()
    # Never NULL, so that callers can negate it
    return func.coalesce(_draft_place(access, "upload"), false())


def draft_clause(access: Access):
    """Condition on WikiPageDraft, equal to `covers_draft`."""
    if access.is_admin:
        return true()
    own = and_(WikiPageDraft.author_id == access.employee_id, _draft_place(access, "view"))
    return or_(reviewable_clause(access), func.coalesce(own, false()))


def branch_clause(access: Access):
    """See a branch: in a viewable department, and every draft in it is visible.

    A branch without drafts says nothing about its types, so only its author sees it.
    """
    if access.is_admin:
        return true()
    drafts = select(WikiPageDraft.id).where(WikiPageDraft.branch_id == WikiBranch.id).correlate(WikiBranch)
    return and_(
        WikiBranch.scope_type == "department",
        WikiBranch.scope_id.in_(access.departments("view")),
        ~exists(drafts.where(~draft_clause(access))),
        or_(WikiBranch.author_id == access.employee_id, exists(drafts)),
    )


# ---------------------------------------------------------------------------
# Skill contributions
# ---------------------------------------------------------------------------

def contribution_departments(contribution: SkillContribution, skill: Optional[Skill]) -> set[uuid.UUID]:
    """Those of the skill that it changes, or the proposed ones for a new skill."""
    if skill is not None:
        return {d.department_id for d in skill.departments}
    return {uuid.UUID(str(d)) for d in contribution.scope_ids or []}


def covers_contribution(access: Access, contribution: SkillContribution, skill: Optional[Skill]) -> bool:
    """See a contribution: be the author and see the skill, or have the right to change it."""
    departments = contribution_departments(contribution, skill)
    return access.covers_skill("upload", departments) or (
        contribution.contributor_id == access.employee_id and access.covers_skill("view", departments)
    )


# ---------------------------------------------------------------------------
# Loaders
# ---------------------------------------------------------------------------

async def find_document(db: AsyncSession, access: Access, source_id: uuid.UUID, *options) -> Optional[Source]:
    return (await db.execute(
        select(Source).options(*options).where(Source.id == source_id, document_clause(access, "view"))
    )).scalar_one_or_none()


async def find_page(
    db: AsyncSession,
    access: Access,
    slug: str,
    scope_type: Optional[str] = None,
    scope_id: Optional[uuid.UUID] = None,
) -> Optional[WikiPage]:
    """Looks only at pages the reader may see. Without a scope: global first, then by scope id."""
    stmt = select(WikiPage).where(WikiPage.slug == slug, page_clause(access, "view"))
    if scope_type is not None or scope_id is not None:
        stmt = stmt.where(
            WikiPage.scope_type == (scope_type or "department"),
            WikiPage.scope_id == scope_id if scope_id else WikiPage.scope_id.is_(None),
        )
    return (await db.execute(
        stmt.order_by(WikiPage.scope_id.is_not(None), WikiPage.scope_id).limit(1)
    )).scalars().first()


async def find_draft(db: AsyncSession, access: Access, draft_id: uuid.UUID) -> Optional[WikiPageDraft]:
    """A visible draft with its page loaded."""
    return (await db.execute(
        select(WikiPageDraft)
        .options(selectinload(WikiPageDraft.page))
        .where(WikiPageDraft.id == draft_id, draft_clause(access))
    )).scalar_one_or_none()


def covers_draft_change(access: Access, draft: WikiPageDraft) -> bool:
    """Review, change or withdraw a draft that `find_draft` returned."""
    return access.covers_page("upload", *draft_target(draft, draft.page))


async def document_departments(db: AsyncSession, source_id: uuid.UUID) -> set[uuid.UUID]:
    return set((await db.execute(
        select(SourceDepartment.department_id).where(SourceDepartment.source_id == source_id)
    )).scalars())


async def require_document(
    db: AsyncSession, user: Employee, source_id: uuid.UUID, level: Level = "view", *options,
) -> Source:
    """404 when the document is not visible, 403 when it is visible but may not be changed."""
    access = access_of(user)
    source = await find_document(db, access, source_id, *options)
    if source is None:
        raise HTTPException(404, "Source not found")
    if level == "upload":
        departments = await document_departments(db, source_id)
        if not access.covers_document("upload", departments, source.knowledge_type_id):
            raise HTTPException(403, "You do not have the right to change this document")
    return source


async def require_page(
    db: AsyncSession,
    user: Employee,
    slug: str,
    level: Level = "view",
    scope_type: Optional[str] = None,
    scope_id: Optional[uuid.UUID] = None,
) -> WikiPage:
    """404 when the page is not visible, 403 when it is visible but may not be changed."""
    access = access_of(user)
    page = await find_page(db, access, slug, scope_type, scope_id)
    if page is None:
        raise HTTPException(404, "Wiki page not found")
    if level == "upload" and not access.covers_page(
        "upload", page.scope_type, page.scope_id, page.knowledge_type_slugs,
    ):
        raise HTTPException(403, "You do not have the right to change this page")
    return page


async def require_new_page(
    db: AsyncSession,
    user: Employee,
    scope_type: str,
    scope_id: Optional[uuid.UUID],
    type_slugs: Iterable[str],
    slug: str,
) -> None:
    """The user may create a page with this scope and these types, and the slug is free there."""
    types = set(type_slugs)
    if not access_of(user).covers_page("upload", scope_type, scope_id, types):
        raise HTTPException(
            403,
            "You may only create pages in a department and for knowledge types where you have the right to upload",
        )
    # Only admins get here with an unknown reference
    known = set((await db.execute(select(KnowledgeType.slug).where(KnowledgeType.slug.in_(types)))).scalars())
    if known != types or (scope_type == "department") != (scope_id is not None) or (
        scope_id is not None and await db.get(Department, scope_id) is None
    ):
        raise HTTPException(400, "The selected knowledge type or department no longer exists")
    taken = await db.execute(select(WikiPage.id).where(
        WikiPage.slug == slug, WikiPage.scope_type == scope_type, WikiPage.scope_id.is_not_distinct_from(scope_id),
    ))
    if taken.first():
        # The page may be hidden from the user, so say no more than that the name is taken
        raise HTTPException(409, f"The name '{slug}' is not available. Choose another one or edit the existing page.")


async def _reviewers(db: AsyncSession, may_review) -> list[uuid.UUID]:
    people = (await db.execute(
        select(Employee).where(Employee.is_active.is_(True), Employee.role.in_((MANAGER, ADMIN)))
    )).scalars().all()
    return [e.id for e in people if may_review(access_of(e))]


async def reviewers_of(
    db: AsyncSession, scope_type: str, scope_id: Optional[uuid.UUID], type_slugs: Iterable[str],
) -> list[uuid.UUID]:
    """Everyone who may approve a change to a page with this scope and these types."""
    types = list(type_slugs or [])
    return await _reviewers(db, lambda a: a.covers_page("upload", scope_type, scope_id, types))


async def skill_reviewers_of(db: AsyncSession, department_ids: Iterable[uuid.UUID]) -> list[uuid.UUID]:
    """Everyone who may approve a change to a skill in these departments."""
    departments = set(department_ids)
    return await _reviewers(db, lambda a: a.covers_skill("upload", departments))
