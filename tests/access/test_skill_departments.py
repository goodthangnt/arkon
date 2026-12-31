"""A contribution never moves a skill between departments, and nobody makes one global but admins."""

import io
import zipfile

import pytest
from sqlalchemy import select

from app.database import async_session_factory
from app.database.models import SkillContribution, SkillDepartment
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")


def package(name="new-skill"):
    data = io.BytesIO()
    with zipfile.ZipFile(data, "w") as z:
        z.writestr(f"{name}/SKILL.md", f"---\nname: {name}\ndescription: Does something useful\n---\n\nText\n")
    return {"file": (f"{name}.zip", data.getvalue(), "application/zip")}


async def departments(world, skill_id):
    async with async_session_factory() as db:
        ids = set((await db.execute(
            select(SkillDepartment.department_id).where(SkillDepartment.skill_id == skill_id)
        )).scalars())
    return {k for k, i in world.id["department"].items() if i in ids}


async def contribution(id_):
    async with async_session_factory() as db:
        return await db.get(SkillContribution, id_)


async def test_approving_keeps_the_departments(world):
    skill = world.id["skill"]["a"]
    answer = await world.api("manager", "POST", f"/skill-contributions/{world.id['contribution']['a']}/approve")
    assert answer.status_code == 200, answer.text
    assert await departments(world, skill) == {"A"}


async def test_a_zip_for_an_existing_skill_keeps_the_departments(world):
    skill, slug = world.id["skill"]["a"], marker("skill", "a").lower()
    answer = await world.api("manager", "POST", f"/skills/{slug}/reupload", files=package())
    assert answer.status_code == 200, answer.text
    id_ = answer.json()["contribution_id"]
    answer = await world.api("lead", "POST", f"/skill-contributions/{id_}/approve")
    # `lead` has the right for department A too, but the new one may still be a private draft
    assert answer.status_code in (200, 400, 404), answer.text
    assert await departments(world, skill) == {"A"}
    for hidden, status in (("b", 403), ("ab", 403), ("global", 403)):
        slug = marker("skill", hidden).lower()
        assert (await world.api("manager", "POST", f"/skills/{slug}/reupload", files=package())).status_code == status


async def test_a_new_skill_needs_departments_of_the_own_scope(world):
    ids = {k: str(v) for k, v in world.id["department"].items()}
    for wanted, ok in ((["A"], True), (["B"], False), (["A", "B"], False), ([], False)):
        form = {"department_ids": [ids[d] for d in wanted]}
        name = f"skill-{len(wanted)}{'-'.join(wanted).lower()}"
        file = package(name)["file"]
        answer = await world.api("manager", "POST", "/skills/upload", data=form, files={"files": file})
        assert answer.status_code == (200 if ok else 403), answer.text
        if ok:
            stored = await contribution(answer.json()["results"][0]["contribution_id"])
            assert stored.scope_ids == form["department_ids"]
        answer = await world.api("manager", "POST", "/skill-contributions", json={
            "title": f"New {name}", "scope_type": "department" if wanted else "global", "scope_ids": form["department_ids"],
        })
        assert answer.status_code == (200 if ok else 403), answer.text


async def test_a_contribution_takes_its_departments_from_the_skill(world):
    answer = await world.api("manager", "POST", "/skill-contributions", json={
        "skill_id": str(world.id["skill"]["a"]), "base_version": 1, "title": "Better",
        "scope_type": "department", "scope_ids": [str(world.id["department"]["B"])],
    })
    assert answer.status_code == 200, answer.text
    assert (await contribution(answer.json()["id"])).scope_ids is None
    for skill, status in (("b", 403), ("ab", 403), ("global", 403)):
        answer = await world.api("manager", "POST", "/skill-contributions", json={
            "skill_id": str(world.id["skill"][skill]), "base_version": 1, "title": f"Better {skill}",
        })
        assert answer.status_code == status, (skill, answer.text)


async def test_a_reviewer_cannot_choose_other_departments(world):
    path = f"/skill-contributions/{world.id['contribution']['a']}/approve"
    ids = {k: str(v) for k, v in world.id["department"].items()}
    for choice in (
        {"final_scope_type": "global"}, {"final_scope_ids": []}, {"final_scope_type": "department", "final_scope_ids": []},
        {"final_scope_type": "department", "final_scope_ids": [ids["B"]]}, {"final_scope_ids": [ids["A"], ids["B"]]},
    ):
        answer = await world.api("manager", "POST", path, json=choice)
        assert answer.status_code == 403, (choice, answer.text)
    assert await departments(world, world.id["skill"]["a"]) == {"A"}
    answer = await world.api("admin", "POST", path, json={"final_scope_type": "department", "final_scope_ids": [ids["B"]]})
    assert answer.status_code == 200, answer.text
    assert await departments(world, world.id["skill"]["a"]) == {"B"}


async def test_editing_a_skill_cannot_move_it(world):
    path = f"/skills/{marker('skill', 'a').lower()}"
    ids = {k: str(v) for k, v in world.id["department"].items()}
    for change in (
        {"department_ids": []}, {"department_ids": [ids["B"]]}, {"department_ids": [ids["A"], ids["B"]]},
        {"scope_type": "global"}, {"scope_type": "global", "department_ids": []}, {"department_ids": None},
        {"scope_type": "department", "scope_id": ids["B"]}, {"scope_id": None},
    ):
        answer = await world.api("manager", "PATCH", path, json=change)
        assert answer.status_code == 403, (change, answer.text)
    # Given twice, the two must not contradict each other
    await world.api("manager", "PATCH", path, json={"scope_type": "global", "department_ids": [ids["A"]]})
    assert await departments(world, world.id["skill"]["a"]) == {"A"}
