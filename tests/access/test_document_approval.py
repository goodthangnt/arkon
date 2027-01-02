"""The way of a contributor's document: sent, refused, sent again, approved, and only then read."""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import delete, func, select, update

from app import worker
from app.database import async_session_factory
from app.database.models import AccessGrant, AuditLog, Employee, Notification, Source
from app.services.storage_service import storage_service
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")


def place(world, departments="A", type_="s"):
    return {
        "department_ids": ",".join(str(world.id["department"][d]) for d in departments),
        "knowledge_type_id": str(world.id["type"][type_]),
    }


async def send(world, person="contributor", **form):
    answer = await world.api(person, "POST", "/sources/upload", data={"title": "New offer", **place(world), **form},
                             files={"file": ("offer.txt", b"text")})
    assert answer.status_code == 200, answer.text
    return answer.json()


async def act(world, person, source_id, action, **body):
    if action in ("approve-upload", "reject-upload") and "updated_at" not in body:
        source = await world.get(Source, uuid.UUID(str(source_id)))
        body["updated_at"] = source.updated_at.isoformat() if source else ""
    return await world.api(person, "POST", f"/sources/{source_id}/{action}", json=body)


async def told(world, source_id):
    """{person: [type of notification, in order]} about one document"""
    names = {id_: name for name, id_ in world.id["person"].items()}
    async with async_session_factory() as db:
        rows = (await db.execute(
            select(Notification.recipient_id, Notification.type, Notification.body)
            .where(Notification.target_id == str(source_id)).order_by(Notification.created_at)
        )).all()
    found = {}
    for recipient, type_, body in rows:
        found.setdefault(names[recipient], []).append((type_, body))
    return found


async def test_the_whole_way(world):
    source = await send(world)
    id_ = source["id"]
    assert (source["status"], source["job_id"], source["progress_message"]) == ("awaiting_review", None, None)
    assert source["can_edit"] and not source["can_review"] and not source["can_resubmit"]
    asked = [("document.submitted", "Submitted by Person contributor")]
    assert await told(world, id_) == {"admin": asked, "manager": asked, "lead": asked}

    for person, status in (("viewer", 404), ("nobody", 404), ("manager", 200), ("contributor", 200)):
        answer = await world.api(person, "GET", f"/sources/{id_}")
        assert answer.status_code == status, person
        if status == 200:
            assert answer.json()["download_url"] and answer.json()["can_review"] == (person == "manager")

    assert (await act(world, "manager", id_, "reject-upload", reason="  ")).status_code == 400
    answer = await act(world, "manager", id_, "reject-upload", reason="Price list is old")
    assert (answer.status_code, answer.json()["status"]) == (200, "rejected")
    answer = (await world.api("contributor", "GET", f"/sources/{id_}")).json()
    assert answer["error_message"] == "Price list is old" and answer["can_resubmit"]
    assert (await told(world, id_))["contributor"] == [("document.rejected", "Price list is old")]

    for person in ("manager", "admin"):
        assert (await act(world, person, id_, "resubmit")).status_code == 403
    answer = await act(world, "contributor", id_, "resubmit")
    assert (answer.json()["status"], answer.json()["error_message"]) == ("awaiting_review", None)
    assert (await act(world, "contributor", id_, "resubmit")).status_code == 409
    assert (await told(world, id_))["lead"] == asked * 2
    assert not world.jobs, "no work before the approval"

    answer = await act(world, "manager", id_, "approve-upload")
    assert (answer.status_code, answer.json()["status"]) == (200, "pending")
    assert world.jobs == [("ingest_file_task", id_)]
    assert (await told(world, id_))["contributor"][-1] == ("document.approved", "Approved by Person manager")
    # Now it is like every other document: visible, and no longer changed by the sender
    assert (await world.api("viewer", "GET", f"/sources/{id_}")).status_code == 200
    assert not (await world.api("contributor", "GET", f"/sources/{id_}")).json()["can_edit"]
    for method in ("PATCH", "DELETE"):
        assert (await world.api("contributor", method, f"/sources/{id_}", json={"title": "x"})).status_code == 403
    async with async_session_factory() as db:
        actions = (await db.execute(
            select(AuditLog.action).where(AuditLog.resource_id == id_).order_by(AuditLog.timestamp)
        )).scalars().all()
    assert actions == ["create", "reject", "resubmit", "approve"]


async def test_an_address_is_opened_only_after_the_approval(world):
    answer = await world.api("contributor", "POST", "/sources/url", json={
        "url": "https://example.org/", "knowledge_type_id": str(world.id["type"]["s"]),
        "department_ids": [str(world.id["department"]["A"])],
    })
    assert answer.json()["status"] == "awaiting_review" and not world.jobs
    assert set(await told(world, answer.json()["id"])) == {"admin", "manager", "lead"}
    assert (await act(world, "lead", answer.json()["id"], "approve-upload")).status_code == 200
    assert world.jobs == [("ingest_url_task", answer.json()["id"])]


async def test_who_decides(world):
    ids = world.id["submission"]
    for action, body in (("approve-upload", {}), ("reject-upload", {"reason": "No"})):
        for person, key, status in (
            ("contributor", "as", 403), ("viewer", "as", 403), ("nobody", "as", 404),
            ("manager", "at", 404), ("manager", "abs", 404), ("lead", "abs", 404),  # one of two departments
            ("manager", "other", 409),  # refused already
        ):
            assert (await act(world, person, ids[key], action, **body)).status_code == status, (person, key)
        # Approved documents and unknown ones
        assert (await act(world, "manager", world.id["document"]["as"], action, **body)).status_code == 409
        assert (await act(world, "manager", world.id["document"]["bs"], action, **body)).status_code == 403
        assert (await act(world, "manager", uuid.uuid4(), action, **body)).status_code == 404
    assert not world.jobs


async def test_nobody_approves_the_own_document(world):
    """Also not after the sender became a manager."""
    id_ = world.id["submission"]["as"]
    async with async_session_factory() as db:
        await db.execute(update(Employee).where(Employee.email == "contributor@example.org").values(role="knowledge_manager"))
        await db.commit()
    for action, body in (("approve-upload", {}), ("reject-upload", {"reason": "No"})):
        assert (await act(world, "contributor", id_, action, **body)).status_code == 403
    assert not (await world.api("contributor", "GET", f"/sources/{id_}")).json()["can_review"]


async def test_two_decisions_at_once_start_one_job(world):
    id_ = str(world.id["submission"]["as"])
    answers = await asyncio.gather(*(act(world, p, id_, "approve-upload") for p in ("admin", "manager", "lead")))
    assert sorted(a.status_code for a in answers) == [200, 409, 409]
    assert world.jobs == [("ingest_file_task", id_)]


async def test_deleting_and_approving_at_once(world):
    id_ = str(world.id["submission"]["as"])
    approve, delete = await asyncio.gather(
        act(world, "manager", id_, "approve-upload"), world.api("contributor", "DELETE", f"/sources/{id_}"),
    )
    assert (approve.status_code, delete.status_code) in ((200, 403), (404, 200))
    assert len(world.jobs) == (approve.status_code == 200)


async def test_a_repeated_upload_asks_and_starts_nothing_again(world):
    upload_id = str(uuid.uuid4())
    first = await send(world, upload_id=upload_id)
    for action, body, status in (
        (None, {}, "awaiting_review"), ("reject-upload", {"reason": "No"}, "rejected"),
        ("resubmit", {}, "awaiting_review"), ("approve-upload", {}, "pending"),
    ):
        if action:
            person = "contributor" if action == "resubmit" else "manager"
            assert (await act(world, person, first["id"], action, **body)).status_code == 200
        again = await send(world, upload_id=upload_id)
        assert (again["id"], again["status"]) == (first["id"], status)
    assert len((await told(world, first["id"]))["manager"]) == 2
    assert len(world.jobs) == 1


async def test_the_sender_changes_the_place(world, monkeypatch):
    id_ = world.id["submission"]["abs"]
    a, b = (str(world.id["department"][d]) for d in "AB")
    path = f"/sources/{id_}"
    for change, status in (
        ({"department_ids": [b]}, 403), ({"knowledge_type_id": str(world.id["type"]["t"])}, 403),
        ({"department_ids": []}, 403), ({"title": "Better"}, 200), ({"department_ids": [a]}, 200),
    ):
        answer = await world.api("contributor", "PATCH", path, json=change)
        assert answer.status_code == status, (change, answer.text)
    assert (answer.json()["title"], answer.json()["department_ids"], answer.json()["status"]) == (
        "Better", [a], "awaiting_review")
    # Only the new place has a manager for it
    assert {p for p, n in (await told(world, id_)).items() if n[-1][0] == "document.submitted"} >= {"manager", "lead"}
    assert (await world.api("manager", "GET", path)).status_code == 200
    # A reviewer may correct the type; that hides it from those without the right
    assert (await world.api("lead", "PATCH", path, json={"knowledge_type_id": str(world.id["type"]["t"])})).status_code == 200
    for person in ("manager", "contributor"):
        assert (await world.api(person, "GET", path)).status_code == 404

    removed = []
    monkeypatch.setattr(storage_service, "delete_prefix", removed.append)
    own = world.id["submission"]["as"]
    assert (await world.api("contributor", "DELETE", f"/sources/{own}")).status_code == 200
    assert removed == [f"sources/{own}/"] and await world.get(Source, own) is None
    assert not world.jobs


async def test_a_sender_who_lost_the_right_cannot_send_again(world):
    id_ = world.id["submission"]["bs"]
    assert not (await world.api("contributor", "GET", f"/sources/{id_}")).json()["can_resubmit"]
    assert (await act(world, "contributor", id_, "resubmit")).status_code == 403
    # A viewer sent it in an earlier role
    assert (await act(world, "viewer", world.id["submission"]["other"], "resubmit")).status_code == 403
    assert not (await world.api("viewer", "GET", f"/sources/{world.id['submission']['other']}")).json()["can_edit"]


async def test_the_sender_hears_nothing_about_a_hidden_document(world):
    id_ = world.id["submission"]["at"]
    before = len((await told(world, id_))["contributor"])
    assert (await act(world, "lead", id_, "reject-upload", reason="No")).status_code == 200
    assert len((await told(world, id_))["contributor"]) == before


async def test_the_document_stays_when_the_account_goes(world):
    id_ = world.id["submission"]["as"]
    path = f"/employees/{world.id['person']['contributor']}"
    assert (await world.api("admin", "DELETE", path)).status_code == 200
    answer = await world.api("manager", "GET", f"/sources/{id_}")
    assert answer.json()["can_review"] and answer.json()["contributed_by_name"] is None
    assert (await act(world, "manager", id_, "approve-upload")).status_code == 200


async def test_other_actions_do_not_know_a_waiting_document(world):
    for key in ("as", "other"):
        id_ = world.id["submission"][key]
        for action, body in (("retry", {}), ("approve-extraction", {}), ("plan/approve", {}), ("plan/reject", {"note": "x"})):
            for person in ("admin", "manager"):
                assert (await act(world, person, id_, action, **body)).status_code == 404
            assert (await act(world, "contributor", id_, action, **body)).status_code == 403
    assert not world.jobs


async def test_sweeps_leave_waiting_documents_alone(world, monkeypatch):
    async def nothing_queued():
        return set()

    async with async_session_factory() as db:
        await db.execute(update(Source).where(Source.id.in_(world.id["submission"].values())).values(
            created_at=datetime.now(timezone.utc) - timedelta(days=400),
            updated_at=datetime.now(timezone.utc) - timedelta(days=400),
        ))
        await db.commit()
    monkeypatch.setattr(worker, "_queued_source_ids", nothing_queued)
    await worker.sweep_stuck_processing_cron({})
    await worker.cleanup_orphan_awaiting_approval_cron({})
    async with async_session_factory() as db:
        states = dict((await db.execute(
            select(Source.status, func.count()).where(Source.id.in_(world.id["submission"].values())).group_by(Source.status)
        )).tuples().all())
    assert states == {"awaiting_review": 3, "rejected": 2}


async def test_the_filter_finds_them_for_the_reviewer_only(world):
    for person, keys in (("manager", {"as"}), ("lead", {"as", "at"}), ("viewer", set()), ("contributor", {"as", "abs"})):
        answer = (await world.api(person, "GET", "/sources", params={"status": "awaiting_review"})).json()
        assert answer["total"] == len(keys)
        assert all(any(marker("submission", k) in i["title"] for k in keys) for i in answer["items"])


@pytest.mark.parametrize("edit", [{"title": "Other"}, {"department_ids": "AB"}])
async def test_a_decision_is_about_what_the_reviewer_saw(world, edit):
    source = await send(world)
    edit = {k: v if k == "title" else [str(world.id["department"][d]) for d in v] for k, v in edit.items()}
    async with async_session_factory() as db:  # the sender may also send to B
        await db.execute(update(AccessGrant).where(AccessGrant.employee_id == world.id["person"]["contributor"])
                         .values(can_upload=True))
        await db.commit()
    assert (await world.api("contributor", "PATCH", f"/sources/{source['id']}", json=edit)).status_code == 200
    for action, body in (("approve-upload", {}), ("reject-upload", {"reason": "No"})):
        answer = await act(world, "admin", source["id"], action, updated_at=source["updated_at"], **body)
        assert answer.status_code == 409
        assert (await world.api("admin", "POST", f"/sources/{source['id']}/{action}", json=body)).status_code == 422
    assert not world.jobs
    assert (await act(world, "admin", source["id"], "approve-upload")).status_code == 200


async def test_a_right_that_ends_while_the_decision_waits(world):
    id_ = str(world.id["submission"]["as"])
    seen = (await world.get(Source, uuid.UUID(id_))).updated_at.isoformat()
    async with async_session_factory() as db:
        await db.execute(select(Source.id).where(Source.id == uuid.UUID(id_)).with_for_update())
        waiting = asyncio.create_task(act(world, "manager", id_, "approve-upload", updated_at=seen))
        await asyncio.sleep(0.5)
        assert not waiting.done()
        async with async_session_factory() as other:
            await other.execute(delete(AccessGrant).where(AccessGrant.employee_id == world.id["person"]["manager"]))
            await other.commit()
        await db.rollback()
    assert (await waiting).status_code == 404
    assert (await world.get(Source, uuid.UUID(id_))).status == "awaiting_review" and not world.jobs


async def test_an_edit_keeps_departments_that_the_sender_cannot_see(world):
    id_ = world.id["submission"]["abs"]
    async with async_session_factory() as db:
        await db.execute(delete(AccessGrant).where(
            AccessGrant.employee_id == world.id["person"]["contributor"],
            AccessGrant.department_id == world.id["department"]["B"]))
        await db.commit()
    seen = (await world.api("contributor", "GET", f"/sources/{id_}")).json()["department_ids"]
    assert seen == [str(world.id["department"]["A"])]
    answer = await world.api("contributor", "PATCH", f"/sources/{id_}", json={"title": "New", "department_ids": seen})
    assert answer.status_code == 200
    found = (await world.api("admin", "GET", f"/sources/{id_}")).json()
    assert found["title"] == "New" and len(found["department_ids"]) == 2
    assert (await act(world, "manager", id_, "approve-upload")).status_code == 404


@pytest.mark.parametrize("task", [worker.ingest_file_task, worker.ingest_url_task, worker.ingest_map_reduce_task])
async def test_no_job_reads_a_document_before_the_approval(world, monkeypatch, task):
    monkeypatch.setattr(storage_service, "download_file", lambda *_, **__: pytest.fail("read"))
    for key in ("as", "bs"):
        id_ = world.id["submission"][key]
        before = (await world.get(Source, id_)).status
        await task({"job_id": "an earlier retry"}, str(id_))
        assert (await world.get(Source, id_)).status == before


@pytest.mark.parametrize("url", ["javascript:alert(1)", "data:text/html,x", "file:///etc/passwd", "//example.org", "https://", "http://[x", ""])
async def test_only_web_addresses(world, url):
    for person in ("contributor", "admin"):
        answer = await world.api(person, "POST", "/sources/url", json={
            "url": url, "knowledge_type_id": str(world.id["type"]["s"]),
            "department_ids": [str(world.id["department"]["A"])]})
        assert answer.status_code == 400
