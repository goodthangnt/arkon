"""The rules themselves, and that the Python and the SQL form of each rule agree."""

import uuid

import pytest
from sqlalchemy import select

from app.database import async_session_factory
from app.database.models import (
    Skill,
    SkillContribution,
    Source,
    WikiBranch,
    WikiPage,
    WikiPageDraft,
)
from app.services.access import (
    Access,
    Pair,
    access_of,
    branch_clause,
    contribution_place,
    covers_contribution,
    covers_draft,
    covers_submission,
    document_clause,
    document_departments,
    draft_clause,
    listed_document_clause,
    may_edit,
    page_clause,
    reviewable_clause,
    skill_clause,
    skill_place,
    submission_clause,
)
from tests.access.world import (
    CHANGES,
    DOCUMENTS,
    PAGES,
    PEOPLE,
    SEES,
    SKILLS,
    SUBMISSIONS,
)

A, B = uuid.uuid4(), uuid.uuid4()
S, T = uuid.uuid4(), uuid.uuid4()
PAIRS = {"As": Pair(A, S, "s"), "At": Pair(A, T, "t"), "Bs": Pair(B, S, "s")}


def access(view="", upload=""):
    pairs = [frozenset(PAIRS[p] for p in x.split()) for x in (view, upload)]
    return Access(uuid.uuid4(), view=pairs[0] | pairs[1], upload=pairs[1])


@pytest.mark.parametrize("rights,departments,type_id,see,change", [
    (access("As"), [A], S, True, False),
    (access(upload="As"), [A], S, True, True),
    (access(upload="As"), [A, B], S, True, False),  # one of two departments
    (access(upload="As Bs"), [A, B], S, True, True),
    (access(upload="At Bs"), [A], S, False, False),  # the right pair in parts only
    (access(upload="As"), [], S, False, False),
    (access(upload="As"), [A], None, False, False),
    (Access(uuid.uuid4(), is_admin=True), [], None, True, True),
])
def test_document_rule(rights, departments, type_id, see, change):
    assert rights.covers_document("view", departments, type_id) is see
    assert rights.covers_document("upload", departments, type_id) is change
    assert rights.covers_target(departments, type_id) is change


@pytest.mark.parametrize("rights,scope,types,see", [
    (access("As"), ("department", A), ["s"], True),
    (access("As"), ("department", A), ["s", "t"], False),
    (access("As At"), ("department", A), ["s", "t"], True),
    (access("As At"), ("department", B), ["s"], False),
    (access("As"), ("department", A), [], False),
    (access("As"), ("department", A), ["_untyped"], False),
    (access("As"), ("global", None), ["s"], False),
    (Access(uuid.uuid4(), is_admin=True), ("global", None), [], True),
])
def test_page_rule(rights, scope, types, see):
    assert rights.covers_page("view", *scope, types) is see


@pytest.mark.asyncio(loop_scope="session")
@pytest.mark.parametrize("person", PEOPLE)
async def test_both_forms_of_every_rule_give_the_written_answer(world, person):
    keys = {kind: {id_: key for key, id_ in ids.items()} for kind, ids in world.id.items() if kind != "notification"}
    async with async_session_factory() as db:
        rights = access_of(await world.employee(person))

        async def by_sql(model, kind, clause):
            return {keys[kind][i] for i in (await db.execute(select(model.id).where(clause))).scalars() if i in keys[kind]}

        for level, expected in (("view", SEES[person]), ("upload", CHANGES[person])):
            assert await by_sql(Source, "document", document_clause(rights, level)) == expected["document"]
            assert {
                k for k in DOCUMENTS if rights.covers_document(
                    level, await document_departments(db, world.id["document"][k]),
                    (await world.get(Source, world.id["document"][k])).knowledge_type_id,
                )
            } == expected["document"]
            assert await by_sql(WikiPage, "page", page_clause(rights, level)) == expected["page"]
            pages = [(k, await world.page(k)) for k in PAGES]
            assert {
                k for k, p in pages if rights.covers_page(level, p.scope_type, p.scope_id, p.knowledge_type_slugs)
            } == expected["page"]
            if level == "view":
                assert await by_sql(Skill, "skill", skill_clause(rights)) == expected["skill"]
            assert {
                k for k in SKILLS
                if rights.covers_skill(level, *skill_place(await db.get(Skill, world.id["skill"][k])))
            } == expected["skill"]

        # A document before its approval is found by the rule for submissions and by no other one
        assert await by_sql(Source, "submission", submission_clause(rights)) == SEES[person]["submission"]
        assert await by_sql(Source, "submission", listed_document_clause(rights)) == SEES[person]["submission"]
        assert await by_sql(Source, "document", listed_document_clause(rights)) == SEES[person]["document"]
        for level in ("view", "submit", "upload"):
            assert not await by_sql(Source, "submission", document_clause(rights, level))
        rows = {
            k: (await world.get(Source, world.id["submission"][k]), await document_departments(db, world.id["submission"][k]))
            for k in SUBMISSIONS
        }
        seen = {k for k, row in rows.items() if covers_submission(rights, *row)}
        assert seen == SEES[person]["submission"]
        assert {k for k in seen if may_edit(rights, *rows[k])} == CHANGES[person]["submission"]

        assert await by_sql(WikiPageDraft, "draft", draft_clause(rights)) == SEES[person]["draft"]
        assert await by_sql(WikiPageDraft, "draft", reviewable_clause(rights)) == CHANGES[person]["draft"]
        drafts = (await db.execute(select(WikiPageDraft))).scalars().all()
        assert {
            keys["draft"][d.id] for d in drafts
            if covers_draft(rights, d, await db.get(WikiPage, d.page_id) if d.page_id else None)
        } == SEES[person]["draft"]
        assert await by_sql(WikiBranch, "branch", branch_clause(rights)) == SEES[person]["branch"]

        contributions = [
            (c, await db.get(Skill, c.skill_id) if c.skill_id else None)
            for c in (await db.execute(select(SkillContribution))).scalars()
        ]
        assert {
            keys["contribution"][c.id] for c, s in contributions if covers_contribution(rights, c, s)
        } == SEES[person]["contribution"]
        assert {
            keys["contribution"][c.id] for c, s in contributions
            if rights.covers_skill("upload", *contribution_place(c, s))
        } == CHANGES[person]["contribution"]

