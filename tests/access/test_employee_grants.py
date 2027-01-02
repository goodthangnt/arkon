"""Giving and taking rights: who may do it, what is written down, and two admins at once."""

import asyncio

import pytest
from sqlalchemy import select

from app.database import async_session_factory
from app.database.models import AccessGrant, AuditLog, Employee
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")


def body(world, person, role, **grants):
    return {
        "name": f"Person {person}", "email": f"{person}@example.org", "role": role,
        "grants": [{
            "department_id": str(world.id["department"][k[0]]), "knowledge_type_id": str(world.id["type"][k[1]]),
            "can_upload": v,
        } for k, v in grants.items()],
    }


async def save(world, person, role, by="admin", **grants):
    return await world.api(by, "PUT", f"/employees/{world.id['person'][person]}", json=body(world, person, role, **grants))


async def audit():
    async with async_session_factory() as db:
        return [r for r in (await db.execute(
            select(AuditLog.reason).where(AuditLog.resource_type == "access_grant").order_by(AuditLog.timestamp)
        )).scalars()]


async def test_every_changed_pair_is_written_down(world):
    a, b, s, t = [marker(*x) for x in (("department", "A"), ("department", "B"), ("type", "s"), ("type", "t"))]
    # Before: A/s with upload, B/s to view
    assert (await save(world, "manager", "knowledge_manager", As=False, At=True)).status_code == 200
    assert sorted(await audit()) == [
        f"Access removed: {b} / {s}", f"View allowed: {a} / {s}", f"View and upload allowed: {a} / {t}",
    ]
    assert (await save(world, "manager", "knowledge_manager", As=False, At=True)).status_code == 200
    assert len(await audit()) == 3
    people = (await world.api("admin", "GET", "/employees")).json()["items"]
    grants = next(p for p in people if p["email"] == "manager@example.org")["grants"]
    assert [(g["department_name"], g["knowledge_type_name"], g["can_upload"]) for g in grants] == [
        (a, s, False), (a, t, True),
    ]


async def test_saving_without_grants_keeps_them(world):
    data = body(world, "manager", "knowledge_manager")
    del data["grants"]
    path = f"/employees/{world.id['person']['manager']}"
    assert (await world.api("admin", "PUT", path, json=data)).status_code == 200
    assert not await audit()
    assert len((await world.employee("manager")).grants) == 2


async def test_wrong_input_changes_nothing(world):
    good = body(world, "manager", "knowledge_manager", As=True)
    unknown = {**good["grants"][0], "department_id": str(world.id["type"]["s"])}
    path = f"/employees/{world.id['person']['manager']}"
    for data in (
        {**good, "role": "owner"}, {**good, "grants": good["grants"] * 2}, {**good, "grants": [unknown]},
        {**good, "department_ids": [str(world.id["type"]["s"])]},
    ):
        assert (await world.api("admin", "PUT", path, json=data)).status_code == 400
    assert not await audit() and len((await world.employee("manager")).grants) == 2


async def test_only_admins_give_rights(world):
    for person in ("manager", "lead", "viewer", "nobody"):
        assert (await save(world, person, "admin", by=person, As=True)).status_code == 403
        assert (await world.api(person, "GET", "/employees")).status_code == 403


async def test_the_role_decides_whether_an_upload_right_counts(world):
    slug = world.slug("as")
    for role, status in (("viewer", 403), ("contributor", 403), ("knowledge_manager", 200)):
        assert (await save(world, "viewer", role, As=True)).status_code == 200
        answer = await world.api("viewer", "PUT", f"/wiki/pages/{slug}", json={"content_md": "x"})
        assert answer.status_code == status
        profile = (await world.api("viewer", "GET", "/auth/me")).json()
        assert profile["role"] == role
        assert [(g["can_upload"], g["can_submit"]) for g in profile["grants"]] == [
            (role == "knowledge_manager", role == "contributor")]


async def test_skills_are_switched_off_and_on_for_one_account(world):
    path, slug = f"/employees/{world.id['person']['manager']}", marker("skill", "a").lower()
    off = str(world.id["skill"]["a"])
    data = {k: v for k, v in body(world, "manager", "knowledge_manager").items() if k != "grants"}

    async def saved(blocked):
        answer = await world.api("admin", "PUT", path, json={**data, **blocked})
        people = (await world.api("admin", "GET", "/employees")).json()["items"]
        return answer.status_code, next(p for p in people if p["email"] == "manager@example.org")["blocked_skill_ids"]

    assert await saved({"blocked_skill_ids": [off]}) == (200, [off])
    assert (await world.api("manager", "GET", f"/skills/{slug}")).status_code == 404
    assert (await world.api("lead", "GET", f"/skills/{slug}")).status_code == 200
    assert await saved({}) == (200, [off])
    unknown = str(world.id["type"]["s"])
    assert await saved({"blocked_skill_ids": [off, unknown]}) == (400, [off])
    assert await saved({"blocked_skill_ids": []}) == (200, [])
    assert (await world.api("manager", "GET", f"/skills/{slug}")).status_code == 200
    name = f"Skill {marker('skill', 'a')}"
    assert await audit() == [f"Skill switched off: {name}", f"Skill switched on: {name}"]


async def test_an_admin_has_every_skill(world):
    data = {**body(world, "lead", "admin"), "blocked_skill_ids": [str(world.id["skill"]["a"])]}
    path = f"/employees/{world.id['person']['lead']}"
    assert (await world.api("admin", "PUT", path, json=data)).status_code == 400
    assert (await world.api("admin", "PUT", path, json={**data, "role": "knowledge_manager"})).status_code == 200
    for more in ({}, {"blocked_skill_ids": []}):
        del data["blocked_skill_ids"]
        data |= more
        assert (await world.api("admin", "PUT", path, json=data)).status_code == 200
        data.setdefault("blocked_skill_ids", None)
    slug = marker("skill", "a").lower()
    assert (await world.api("lead", "GET", f"/skills/{slug}")).status_code == 200
    # Like the grants, the choice applies again in the next role
    del data["blocked_skill_ids"]
    assert (await world.api("admin", "PUT", path, json={**data, "role": "knowledge_manager"})).status_code == 200
    assert (await world.api("lead", "GET", f"/skills/{slug}")).status_code == 404


async def test_two_admins_who_save_at_once_lose_nothing(world):
    answers = await asyncio.gather(
        save(world, "nobody", "knowledge_manager", As=True, At=True),
        save(world, "nobody", "knowledge_manager", Bs=True),
    )
    assert [a.status_code for a in answers] == [200, 200]
    async with async_session_factory() as db:
        rows = (await db.execute(
            select(AccessGrant).where(AccessGrant.employee_id == world.id["person"]["nobody"])
        )).scalars().all()
    # The later one wins as a whole; the two are never mixed
    assert {(r.department_id, r.knowledge_type_id) for r in rows} in (
        {(world.id["department"]["A"], world.id["type"][t]) for t in "st"},
        {(world.id["department"]["B"], world.id["type"]["s"])},
    )


async def test_the_last_admin_stays(world):
    assert (await save(world, "admin", "viewer")).status_code == 409
    path = f"/employees/{world.id['person']['admin']}"
    assert (await world.api("admin", "PATCH", f"{path}/toggle")).status_code == 409
    assert (await world.api("admin", "DELETE", path)).status_code == 400

    assert (await save(world, "lead", "admin")).status_code == 200
    answers = await asyncio.gather(save(world, "admin", "viewer"), save(world, "lead", "viewer", by="lead"))
    # Depending on the order, the slower one is refused as the last admin or as no admin any more
    assert sorted(a.status_code for a in answers) in ([200, 409], [200, 403])
    async with async_session_factory() as db:
        assert len((await db.execute(select(Employee.id).where(Employee.role == "admin"))).all()) == 1


async def test_belonging_to_a_department_gives_no_right(world):
    path = f"/employees/{world.id['person']['nobody']}/departments"
    department = str(world.id["department"]["A"])
    assert (await world.api("admin", "POST", path, json={"department_id": department})).status_code == 201
    assert (await world.api("nobody", "GET", "/sources")).json()["total"] == 0
    assert (await world.api("nobody", "GET", "/wiki/pages")).json() == []


async def test_an_unused_type_goes_with_its_rights(world):
    made = (await world.api("admin", "POST", "/knowledge-types", json={"name": "Spare"})).json()
    async with async_session_factory() as db:
        db.add(AccessGrant(
            employee_id=world.id["person"]["nobody"], department_id=world.id["department"]["A"], knowledge_type_id=made["id"],
        ))
        await db.commit()
    assert (await world.api("admin", "DELETE", f"/knowledge-types/{made['id']}")).status_code == 200
    assert not (await world.employee("nobody")).grants
