"""
Two departments, two knowledge types, and one object of every kind for each
combination that matters. What each person may see is written down by hand in
`SEES` and `CHANGES`; nothing here asks the code under test.

Every object contains a word of its own (`marker`) in its title, slug, text and
file name, so a leak is a plain text search.
"""

import uuid

import httpx
from sqlalchemy import delete, select
from starlette.requests import Request

from app.ai.embedding_catalog import get_spec
from app.database import async_session_factory
from app.database.models import (
    AccessGrant,
    AppConfig,
    Base,
    Department,
    Employee,
    EmployeeDepartment,
    KnowledgeType,
    Notification,
    Skill,
    SkillBlock,
    SkillContribution,
    SkillDepartment,
    SkillVersion,
    Source,
    SourceChunkEmbedding1536,
    SourceCompilationPlan,
    SourceDepartment,
    SourceImage,
    WikiBranch,
    WikiDraftRound,
    WikiPage,
    WikiPageDraft,
    WikiPageRevision,
)
from app.main import app
from app.mcp.server import create_mcp_server
from app.services import wiki_service
from app.services.auth_service import create_access_token, hash_password
from app.services.embedding_storage import upsert_page_embedding
from app.services.mcp_auth_service import hash_token

SPEC = get_spec("openai/text-embedding-3-small")
VECTOR = [1.0] + [0.0] * 1535


def marker(kind: str, key: str) -> str:
    return f"zq{kind}{key}zq".replace("_", "")


# key: (departments, type)
DOCUMENTS = {
    "as": ("A", "s"), "at": ("A", "t"), "bs": ("B", "s"), "bt": ("B", "t"),
    "abs": ("AB", "s"), "nodept": ("", "s"), "notype": ("A", None),
}
# Documents that nobody approved yet. key: (sender, departments, type, status)
SUBMISSIONS = {
    "as": ("contributor", "A", "s", "awaiting_review"),
    "at": ("contributor", "A", "t", "awaiting_review"),  # the sender lost the right for this type
    "abs": ("contributor", "AB", "s", "awaiting_review"),
    "bs": ("contributor", "B", "s", "rejected"),  # may only be viewed now
    "other": ("viewer", "A", "s", "rejected"),
}
# key: (department, types)
PAGES = {
    "as": ("A", ["s"]), "at": ("A", ["t"]), "bs": ("B", ["s"]), "bt": ("B", ["t"]),
    "mix": ("A", ["s", "t"]), "untyped": ("A", ["_untyped"]), "global": (None, ["s"]),
}
# key: (author, page, branch); a page "+…" is a proposed new page with that place
DRAFTS = {
    "as": ("admin", "as", None), "at": ("admin", "at", None), "mix": ("admin", "mix", None),
    "bs": ("admin", "bs", None), "bsown": ("manager", "bs", None), "btown": ("manager", "bt", None),
    "newas": ("admin", "+as", None), "newat": ("admin", "+at", None), "newmix": ("admin", "+mix", None),
    "newglobal": ("admin", "+global", None),
    "branchas": ("admin", "as", "one"), "branchmix1": ("admin", "as", "mixed"), "branchmix2": ("admin", "at", "mixed"),
    "branchb": ("manager", "bs", "b"),
}
# key: (author, department)
BRANCHES = {"one": ("admin", "A"), "mixed": ("admin", "A"), "empty": ("manager", "A"), "b": ("admin", "B")}
# key: (departments, type)
SKILLS = {
    "a": ("A", "s"), "at": ("A", "t"), "b": ("B", "s"), "ab": ("AB", "s"), "notype": ("A", None),
    "off": ("A", "t"), "global": ("", None),
}
# Switched off by an admin. person: skills
BLOCKS = {"lead": ["off"], "viewer": ["a", "global"]}
# key: (author, skill, proposed departments, proposed type)
CONTRIBUTIONS = {
    "a": ("admin", "a", "", None), "b": ("admin", "b", "", None), "bown": ("manager", "b", "", None),
    "off": ("admin", "off", "", None), "newa": ("admin", None, "A", "s"), "newat": ("admin", None, "A", "t"),
    "newnotype": ("admin", None, "A", None), "newglobal": ("admin", None, "", None),
}

# role, and grants as {department + type: may upload}
PEOPLE = {
    "admin": ("admin", {}),
    "manager": ("knowledge_manager", {"As": True, "Bs": False}),
    "lead": ("knowledge_manager", {"As": True, "At": True}),
    "viewer": ("viewer", {"As": True}),  # an upload grant of a viewer counts as view
    "contributor": ("contributor", {"As": True, "Bs": False}),
    "nobody": ("knowledge_manager", {}),
}

EVERYTHING = {
    "department": {"A", "B"}, "type": {"s", "t"}, "document": set(DOCUMENTS),
    "submission": set(SUBMISSIONS), "page": set(PAGES),
    "draft": set(DRAFTS), "branch": set(BRANCHES), "skill": set(SKILLS), "contribution": set(CONTRIBUTIONS),
}
NOTHING = {kind: set() for kind in EVERYTHING}
SEES = {
    "admin": EVERYTHING,
    "manager": {
        "department": {"A", "B"}, "type": {"s"},
        "document": {"as", "bs", "abs"}, "page": {"as", "bs"},
        "draft": {"as", "bsown", "newas", "branchas", "branchmix1", "branchb"},
        "branch": {"one", "empty", "b"}, "submission": {"as", "other"},
        "skill": {"a", "b", "ab", "global"}, "contribution": {"a", "bown", "newa"},
    },
    "lead": {
        "department": {"A"}, "type": {"s", "t"},
        "document": {"as", "at", "abs"}, "page": {"as", "at", "mix"},
        "draft": {"as", "at", "mix", "newas", "newat", "newmix", "branchas", "branchmix1", "branchmix2"},
        "branch": {"one", "mixed"}, "submission": {"as", "at", "other"},
        "skill": {"a", "at", "ab", "global"}, "contribution": {"a", "newa", "newat"},
    },
    "viewer": {
        **NOTHING, "department": {"A"}, "type": {"s"}, "document": {"as", "abs"}, "page": {"as"},
        "submission": {"other"}, "skill": {"ab"},
    },
    "contributor": {
        **NOTHING, "department": {"A", "B"}, "type": {"s"}, "document": {"as", "bs", "abs"}, "page": {"as", "bs"},
        "submission": {"as", "abs", "bs"}, "skill": {"a", "b", "ab", "global"},
    },
    "nobody": {**NOTHING, "skill": {"global"}},
}
CHANGES = {
    "admin": EVERYTHING,
    "manager": {**NOTHING, "document": {"as"}, "page": {"as"}, "draft": {"as", "newas", "branchas", "branchmix1"},
                "submission": {"as", "other"}, "skill": {"a"}, "contribution": {"a", "newa"}},
    "lead": {**NOTHING, "submission": {"as", "at", "other"}, "document": {"as", "at"}, "page": {"as", "at", "mix"},
             "draft": {"as", "at", "mix", "newas", "newat", "newmix", "branchas", "branchmix1", "branchmix2"},
             "skill": {"a", "at"}, "contribution": {"a", "newa", "newat"}},
    "viewer": NOTHING,
    "contributor": {**NOTHING, "submission": {"as", "abs", "bs"}},
    "nobody": NOTHING,
}
# Where somebody may put a new document or page
TARGETS = {"admin": {"As", "At", "Bs", "Bt"}, "manager": {"As"}, "lead": {"As", "At"}, "viewer": set(), "nobody": set(),
           "contributor": set()}
# Where somebody may send one that others approve
SUBMITS = {"contributor": {"As"}}
OTHERS = [name for name in PEOPLE if name != "admin"]


class World:
    """Ids of the stored objects by key, and calls in the name of a person."""

    def __init__(self):
        self.id = {kind: {} for kind in [*EVERYTHING, "person", "image", "notification"]}
        self.jobs = []
        self.request = Request({"type": "http", "headers": []})
        self.mcp = create_mcp_server()

    def slug(self, page: str) -> str:
        return f"concept/{marker('page', page)}"

    def key(self, person: str) -> str:
        return f"ark_key-of-{person}"

    def scope(self, department):
        return {"scope_type": "department", "scope_id": str(self.id["department"][department])} if department else {
            "scope_type": "global", "scope_id": None}

    async def api(self, person, method, path, **kwargs) -> httpx.Response:
        token = create_access_token(str(self.id["person"][person]), PEOPLE[person][0], person)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
            return await client.request(method, f"/api{path}", headers={"Authorization": f"Bearer {token}"}, **kwargs)

    async def tool(self, person, name, **kwargs) -> str:
        header = (b"authorization", f"Bearer {self.key(person)}".encode())
        self.request = Request({"type": "http", "headers": [header]})
        return await (await self.mcp.get_tool(name)).fn(**kwargs)

    async def get(self, model, id_):
        async with async_session_factory() as db:
            return await db.get(model, id_)

    async def page(self, key):
        return await self.get(WikiPage, self.id["page"][key])

    async def employee(self, person):
        return await self.get(Employee, self.id["person"][person])


async def build() -> World:
    w = World()
    async with async_session_factory() as db:
        # Much faster than TRUNCATE for so few rows
        for table in reversed(Base.metadata.sorted_tables):
            await db.execute(delete(table))
        db.add(AppConfig(key="active_embedding_model_spec_id", value=SPEC.id))

        async def add(kind, key, row):
            db.add(row)
            await db.flush()
            w.id[kind][key] = row.id
            return row

        for key in "AB":
            await add("department", key, Department(name=marker("department", key)))
        for key in "st":
            name = marker("type", key)
            await add("type", key, KnowledgeType(slug=name.lower(), name=name))
        for key, (role, grants) in PEOPLE.items():
            person = await add("person", key, Employee(
                name=f"Person {key}", email=f"{key}@example.org", role=role, mcp_token_hash=hash_token(w.key(key)),
                password_hash=PASSWORD,
            ))
            # Belonging to a department gives no right
            db.add(EmployeeDepartment(employee_id=person.id, department_id=w.id["department"]["B"]))
            for pair, can_upload in grants.items():
                db.add(AccessGrant(
                    employee_id=person.id, department_id=w.id["department"][pair[0]],
                    knowledge_type_id=w.id["type"][pair[1]], can_upload=can_upload,
                ))

        for key, (departments, type_) in DOCUMENTS.items():
            word = marker("document", key)
            row = await add("document", key, Source(
                title=f"Document {word}", full_text=f"Common words of {word}", source_type="file", status="ready",
                progress=100, file_name=f"{word}.pdf", minio_key=f"sources/{word}.pdf", page_offsets=[0],
                outline_json=[{"title": f"Heading {word}", "level": 1, "page": 1}],
                knowledge_type_id=w.id["type"][type_] if type_ else None, preserve_verbatim=True,
            ))
            for d in departments:
                db.add(SourceDepartment(source_id=row.id, department_id=w.id["department"][d]))
            db.add(SourceChunkEmbedding1536(
                source_id=row.id, chunk_index=0, model_spec_id=SPEC.id, start_char=0, end_char=9, text=row.full_text,
                content_hash="x", embedding=VECTOR,
            ))
            db.add(SourceCompilationPlan(
                source_id=row.id, plan_json={"pages": [{"slug": f"concept/{word}"}]}, status="pending_review",
            ))
            await add("image", key, SourceImage(
                source_id=row.id, minio_key=f"images/{word}.png", image_index=0, content_type="image/png", size_bytes=1,
            ))

        for key, (sender, departments, type_, status) in SUBMISSIONS.items():
            word = marker("submission", key)
            row = await add("submission", key, Source(
                title=f"Document {word}", source_type="file", status=status, file_name=f"{word}.pdf",
                minio_key=f"sources/{word}.pdf", contributed_by_employee_id=w.id["person"][sender],
                knowledge_type_id=w.id["type"][type_], error_message=f"Not {word}" if status == "rejected" else None,
            ))
            for d in departments:
                db.add(SourceDepartment(source_id=row.id, department_id=w.id["department"][d]))

        def types(keys):
            return [k if k.startswith("_") else marker("type", k).lower() for k in keys]

        # Every page links to every other one, to a missing page, and shows the title of each target
        links = " ".join(f"[[{w.slug(k)}|About {marker('page', k)}]]" for k in PAGES) + " [[concept/zqmissingzq|Gone]]"
        for key, (department, page_types) in PAGES.items():
            word = marker("page", key)
            scope = w.scope(department)
            page = await wiki_service.apply_create(
                db, slug=w.slug(key), title=f"Page {word}", page_type="concept", content_md=f"Text of {word}. {links}",
                summary=f"Summary of {word} [[{w.slug('at')}]]", knowledge_type_slugs=types(page_types),
                source_ids=[w.id["document"][key]] if key in DOCUMENTS else [w.id["document"]["at"]],
                scope_type=scope["scope_type"], scope_id=scope["scope_id"] and uuid.UUID(scope["scope_id"]),
                change_note=f"Note {marker('note', key)}",
            )
            w.id["page"][key] = page.id
            await upsert_page_embedding(db, page.id, SPEC, VECTOR, "x")
        for department in (None, "A", "B"):
            scope = w.scope(department)
            place = {"scope_type": scope["scope_type"], "scope_id": scope["scope_id"] and uuid.UUID(scope["scope_id"])}
            await wiki_service.regenerate_index(db, **place)
            await wiki_service.append_log(db, f"All pages: {links}", **place)

        for key, (author, department) in BRANCHES.items():
            scope = w.scope(department)
            await add("branch", key, WikiBranch(
                name=f"Branch {marker('branch', key)}", author_id=w.id["person"][author], status="draft",
                scope_type=scope["scope_type"], scope_id=uuid.UUID(scope["scope_id"]),
            ))
        for key, (author, page, branch) in DRAFTS.items():
            word = marker("draft", key)
            new = page.startswith("+")
            department, page_types = PAGES[page.lstrip("+")]
            row = await add("draft", key, WikiPageDraft(
                page_id=None if new else w.id["page"][page], draft_kind="create" if new else "edit",
                suggested_metadata={
                    "slug": f"concept/{word}", "title": f"New {word}", "page_type": "concept",
                    "knowledge_type_slugs": types(page_types), **w.scope(department),
                } if new else None,
                author_id=w.id["person"][author], content_md=f"Draft {word}. {links}", note=f"Because {word}",
                base_version=None if new else 1, branch_id=w.id["branch"].get(branch),
                # As stored before results were limited to visible pages
                ai_check_results={"structural": {"checks": [{"message": f"Similar to {w.slug('bt')}"}]}},
            ))
            db.add(WikiDraftRound(draft_id=row.id, round_no=0, content_md=f"Round {word}. {links}"))

        for key, (departments, type_) in SKILLS.items():
            word = marker("skill", key)
            row = await add("skill", key, Skill(
                name=f"Skill {word}", slug=word.lower(), storage_path=f"skills/{word}/v1",
                knowledge_type_id=w.id["type"].get(type_),
            ))
            for d in departments:
                db.add(SkillDepartment(skill_id=row.id, department_id=w.id["department"][d]))
            db.add(SkillVersion(skill_id=row.id, version_number=1, storage_path=f"skills/{word}/v1", changelog=f"Log {word}"))
        for person, skills in BLOCKS.items():
            db.add_all(SkillBlock(employee_id=w.id["person"][person], skill_id=w.id["skill"][k]) for k in skills)
        for key, (author, skill, departments, type_) in CONTRIBUTIONS.items():
            word = marker("contribution", key)
            await add("contribution", key, SkillContribution(
                title=f"Contribution {word}", contributor_id=w.id["person"][author], status="pending",
                skill_id=w.id["skill"].get(skill), storage_path=f"contributions/{word}/",
                scope_type="department" if departments else "global",
                scope_ids=[str(w.id["department"][d]) for d in departments] or None,
                proposed_knowledge_type_id=w.id["type"].get(type_),
            ))

        for person in PEOPLE:
            for kind, target in (
                ("draft", "wiki_draft"), ("contribution", "skill_contribution"), ("submission", "source"),
            ):
                for key in EVERYTHING[kind]:
                    db.add(Notification(
                        recipient_id=w.id["person"][person], type=f"{target}.submitted",
                        subject=f"New: {marker(kind, key)}", body=f"See {marker(kind, key)}",
                        target_type=target, target_id=str(w.id[kind][key]),
                    ))
        await db.commit()
        for person in PEOPLE:
            w.id["notification"][person] = list((await db.execute(
                select(Notification.id).where(Notification.recipient_id == w.id["person"][person])
            )).scalars())
    return w


PASSWORD = hash_password("a long password")


async def revisions(page_id) -> list[WikiPageRevision]:
    async with async_session_factory() as db:
        return list((await db.execute(
            select(WikiPageRevision).where(WikiPageRevision.page_id == page_id).order_by(WikiPageRevision.version)
        )).scalars())
