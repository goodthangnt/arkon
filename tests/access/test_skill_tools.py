"""Skills for assistants: which ones an account gets, and what stays after a failed upload."""

import io
import uuid
import zipfile

import pytest
from sqlalchemy import select

from app import worker
from app.database import async_session_factory
from app.database.models import Skill, SkillVersion
from app.services import skill_content
from app.services.storage_service import storage_service
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")


async def change(world, person, **data):
    body = {"name": f"Person {person}", "email": f"{person}@example.org", "role": "knowledge_manager", **data}
    answer = await world.api("admin", "PUT", f"/employees/{world.id['person'][person]}", json=body)
    assert answer.status_code == 200, answer.text


async def test_switching_a_skill_off_works_at_once_for_the_same_key(world):
    slug = marker("skill", "a").lower()
    assert "File " in await world.tool("manager", "read_skill", slug=slug)
    await change(world, "manager", blocked_skill_ids=[str(world.id["skill"]["a"])])
    missing = (await world.tool("manager", "read_skill", slug="missing")).replace("missing", slug)
    assert await world.tool("manager", "read_skill", slug=slug) == missing
    assert slug not in await world.tool("manager", "list_skills")
    await change(world, "manager", blocked_skill_ids=[])
    assert slug in await world.tool("manager", "list_skills")


async def test_the_answer_names_files_and_hides_nothing_by_mistake(world, monkeypatch):
    files = {"x/SKILL.md": b"---\ndescription: Advice on prices\n---\nDo this", "x/ref.md": b"More", "x/logo.png": b"1"}
    monkeypatch.setattr(storage_service, "list_objects", lambda prefix, **_: [
        type("O", (), {"object_name": prefix + n}) for n in files])
    monkeypatch.setattr(storage_service, "download_file", lambda key, **_: files["x/" + key.rsplit("/", 1)[1]])
    slug = marker("skill", "a").lower()
    listed = await world.tool("manager", "list_skills")
    assert listed.startswith("4 skill(s)") and listed.count("— Advice on prices") == 4
    # General skills come last
    assert listed.index(slug) < listed.index(marker("skill", "global").lower())
    text = await world.tool("manager", "read_skill", slug=slug)
    assert "Do this" in text and "`ref.md`" in text and "logo" not in text and "search_wiki" in text
    assert "More" in await world.tool("manager", "read_skill", slug=slug, path="ref.md")
    for path in ("logo.png", "../SKILL.md", "x/SKILL.md"):
        assert "has no text file" in await world.tool("manager", "read_skill", slug=slug, path=path)


async def test_an_unreadable_skill_does_not_hide_the_others(world, monkeypatch):
    monkeypatch.setattr(skill_content, "_descriptions", type(skill_content._descriptions)())
    monkeypatch.setattr(storage_service, "list_objects", lambda *_, **__: 1 / 0)
    assert (await world.tool("manager", "list_skills")).startswith("4 skill(s)")
    assert (await world.tool("manager", "read_skill", slug=marker("skill", "a").lower())).startswith("Error: ")


async def test_nobody_gets_nothing(world):
    await change(world, "nobody", blocked_skill_ids=[str(world.id["skill"]["global"])])
    assert await world.tool("nobody", "list_skills") == "No skills available for this account."


@pytest.mark.parametrize("status,storage,shown", [
    ("active", "s", True), ("processing", "s", True), ("processing", None, False),
    ("archived", "s", False), ("deprecated", "s", False), ("deleting", "s", False),
])
async def test_only_skills_in_use(world, status, storage, shown):
    async with async_session_factory() as db:
        skill = await db.get(Skill, world.id["skill"]["a"])
        skill.status, skill.storage_path = status, storage
        await db.commit()
    slug = marker("skill", "a").lower()
    assert (slug in await world.tool("admin", "list_skills")) is shown
    assert ("not found" in await world.tool("admin", "read_skill", slug=slug)) is not shown


@pytest.mark.parametrize("earlier", [True, False])
@pytest.mark.parametrize("failure", ["missing file", "broken package", "unsafe name"])
async def test_after_a_failed_upload(world, tmp_path, earlier, failure):
    path = tmp_path / "x.zip"
    if failure == "broken package":
        path.write_bytes(b"not a package")
    elif failure == "unsafe name":
        data = io.BytesIO()
        with zipfile.ZipFile(data, "w") as z:
            z.writestr("../SKILL.md", "x")
        path.write_bytes(data.getvalue())
    async with async_session_factory() as db:
        if earlier:
            skill = await db.get(Skill, world.id["skill"]["a"])
            (await db.get(SkillVersion, (await db.execute(
                SkillVersion.__table__.select().where(SkillVersion.skill_id == skill.id))).first().id)).version_hash = "old"
        else:
            skill = Skill(name="new", slug="new", current_version=1)
            db.add(skill)
        skill.status, skill.version_hash = "processing", "new"
        await db.flush()
        version = SkillVersion(skill_id=skill.id, version_number=2 if earlier else 1, version_hash="new")
        db.add(version)
        await db.commit()
        ids = skill.id, version.id
    await worker.ingest_skill_task({}, *map(str, ids), str(path), "x.zip")
    skill = await world.get(Skill, ids[0])
    assert (skill.status, skill.version_hash, skill.current_version) == (
        ("active", "old", 1) if earlier else ("archived", None, 1))
    assert await world.get(SkillVersion, ids[1]) is None
    assert not path.exists()
    await worker.ingest_skill_task({}, str(uuid.uuid4()), str(ids[1]), str(path), "x.zip")


async def test_a_new_package_never_takes_the_number_or_place_of_an_old_one(world, monkeypatch, tmp_path):
    """Version 1 is in use again while version 2 exists; and the form says "for everybody"."""
    monkeypatch.chdir(tmp_path)
    id_, slug = world.id["skill"]["a"], marker("skill", "a").lower()
    async with async_session_factory() as db:
        db.add(SkillVersion(skill_id=id_, version_number=2, version_hash="second", storage_path="two"))
        await db.commit()
    before = (await world.api("admin", "GET", f"/skills/{slug}")).json()
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr("SKILL.md", "new")
    for path, field, form in (("/skills/upload", "files", {"force": "true"}), (f"/skills/{slug}/reupload", "file", {})):
        data.seek(0)
        async with async_session_factory() as db:  # or the same content would be skipped
            (await db.get(Skill, id_)).version_hash = "x"
            await db.commit()
        answer = await world.api("admin", "POST", path, data=form, files={field: (f"{before['name']}.zip", data.read())})
        assert answer.status_code == 200, answer.text
    async with async_session_factory() as db:
        numbers = (await db.execute(
            select(SkillVersion.version_number).where(SkillVersion.skill_id == id_).order_by(SkillVersion.version_number)
        )).scalars().all()
    assert len(numbers) == len(set(numbers)) and numbers[-2:] == [3, 4]
    after = (await world.api("admin", "GET", f"/skills/{slug}")).json()
    assert [after[k] for k in ("department_ids", "knowledge_type_id", "scope_type")] == [
        before[k] for k in ("department_ids", "knowledge_type_id", "scope_type")]
