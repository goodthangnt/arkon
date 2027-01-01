"""
Uploading a document twice with the same upload_id must give one document, one
audit entry and one ingestion job, whatever failed the first time.

These run without a DB, Redis or MinIO.
"""

import io
import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest
from fastapi import HTTPException, UploadFile
from sqlalchemy.exc import IntegrityError

from app.config import settings
from app.database.models import AuditLog, Department, Source, SourceDepartment
from app.routers import sources as sources_router
from app.services.storage_service import storage_service

UPLOAD_ID = uuid.uuid4()
TYPE_ID = uuid.uuid4()
DEPARTMENT_ID = uuid.uuid4()
CONTENT = b"hello world"


def _user():
    return SimpleNamespace(id=uuid.uuid4(), role="admin")


class _FakeDb:
    """Keeps added objects; a failed savepoint drops what was added inside it."""

    def __init__(self):
        self.objects = []
        self.missing = set()  # ids that db.get does not find
        self.reject_insert = False
        self.updates = []
        self.winner = None  # row of a parallel request, visible once ours was rejected

    def rows(self, model):
        return [o for o in self.objects if isinstance(o, model)]

    def add(self, obj):
        self.objects.append(obj)

    async def get(self, _model, key):
        return None if key in self.missing else SimpleNamespace(id=key)

    async def flush(self):
        if self.reject_insert:
            raise IntegrityError("insert", {}, Exception("rejected"))

    async def commit(self):
        pass

    async def refresh(self, *_):
        pass

    @asynccontextmanager
    async def begin_nested(self):
        before = list(self.objects)
        try:
            yield
        except BaseException:
            self.objects = before + ([self.winner] if self.winner else [])
            raise

    async def execute(self, statement):
        """Applies an UPDATE if the row is still in the state that it names."""
        params = statement.compile().params
        self.updates.append((str(statement), set(params)))
        for row in self.rows(Source):
            expected = {k[:-2]: v for k, v in params.items() if k.endswith("_1")}
            if all(getattr(row, k) == v for k, v in expected.items()):
                for k, v in params.items():
                    if not k.endswith("_1"):
                        setattr(row, k, v)

    async def load_source(self, source_id):
        source = next((s for s in self.rows(Source) if s.id == source_id), None)
        if source is not None and source.created_at is None:
            source.created_at = source.updated_at = datetime.now(timezone.utc)
            source.departments = [
                d for d in self.rows(SourceDepartment) if d.source_id == source_id
            ]
            for d in source.departments:
                d.department = Department(id=d.department_id, name="A")
        return source


class _Env:
    def __init__(self):
        self.db = _FakeDb()
        self.loads = 0
        self.stored = []
        self.deleted = []
        self.jobs = []
        self.storage_error = None
        self.queue_error = None

    async def upload(self, user, *, upload_id=UPLOAD_ID, content=CONTENT, **changes):
        file = UploadFile(io.BytesIO(content), size=len(content), filename="a.txt")

        async def read(*_):
            raise AssertionError("the whole file must not be loaded into memory")

        file.read = read
        form = {
            "title": None, "knowledge_type_id": str(TYPE_ID),
            "department_ids": str(DEPARTMENT_ID),
            "preserve_verbatim": False,
        }
        return await sources_router.upload_source(
            file=file, upload_id=upload_id, db=self.db, user=user, **(form | changes),
        )

    @property
    def source(self):
        (source,) = self.db.rows(Source)
        return source


@pytest.fixture
def env(monkeypatch):
    env = _Env()

    async def load(db, source_id):
        env.loads += 1
        return await db.load_source(source_id)

    async def store(key, stream, length, _content_type):
        if env.storage_error:
            raise env.storage_error
        assert stream.read() == CONTENT and length == len(CONTENT)
        env.stored.append(key)

    async def enqueue_job(task, source_id, _job_id=None):
        if env.queue_error:
            raise env.queue_error
        env.jobs.append((task, source_id, _job_id))

    async def pool():
        return SimpleNamespace(enqueue_job=enqueue_job)

    monkeypatch.setattr(sources_router, "_load_source", load)
    monkeypatch.setattr(sources_router, "get_arq_pool", pool)
    monkeypatch.setattr(storage_service, "upload_stream_async", store)
    monkeypatch.setattr(storage_service, "delete_object", env.deleted.append)
    return env


@pytest.mark.asyncio
async def test_new_upload_creates_one_document_and_one_job(env):
    user = _user()
    response = await env.upload(user)
    source = env.source
    assert response.id == source.id == uuid.uuid5(user.id, str(UPLOAD_ID))
    assert response.status == "pending"
    assert env.stored == [source.minio_key] == [f"sources/{source.id}/original/a.txt"]
    assert env.jobs == [("ingest_file_task", str(source.id), source.job_id)]
    assert source.job_id
    assert len(env.db.rows(AuditLog)) == 1
    assert [d.department_id for d in env.db.rows(SourceDepartment)] == [DEPARTMENT_ID]


@pytest.mark.asyncio
async def test_two_people_never_share_a_document(env):
    first = await env.upload(_user())
    second = await env.upload(_user())
    assert first.id != second.id
    assert len(env.db.rows(Source)) == 2


@pytest.mark.asyncio
async def test_upload_without_id_always_creates_a_document(env):
    user = _user()
    first = await env.upload(user, upload_id=None)
    second = await env.upload(user, upload_id=None)
    assert first.id != second.id
    assert len(env.jobs) == 2


@pytest.mark.asyncio
@pytest.mark.parametrize("unknown", [TYPE_ID, DEPARTMENT_ID])
async def test_unknown_reference_is_refused_before_storing(env, unknown):
    env.db.missing.add(unknown)
    with pytest.raises(HTTPException) as exc:
        await env.upload(_user())
    assert exc.value.status_code == 400
    assert not env.stored and not env.db.objects and not env.jobs


@pytest.mark.asyncio
async def test_repeat_returns_the_same_document(env):
    user = _user()
    first = await env.upload(user)
    second = await env.upload(user)
    assert second.id == first.id
    assert len(env.stored) == len(env.db.rows(Source)) == len(env.db.rows(AuditLog)) == 1
    # Both name the same job, and arq runs a job id once
    assert len({job_id for _, _, job_id in env.jobs}) == 1
    # The row looks fresh to the sweep, and only if no other request changed it
    ((sql, params),) = env.db.updates
    assert "updated_at=now()" in sql
    assert {"status_1", "job_id_1"} <= params


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"content": CONTENT + b"!"},
    {"knowledge_type_id": str(uuid.uuid4())},
    {"preserve_verbatim": True},
    {"department_ids": str(uuid.uuid4())},
    {"department_ids": None},
])
async def test_repeat_with_other_details_conflicts(env, changes):
    user = _user()
    await env.upload(user)
    env.jobs.clear()
    with pytest.raises(HTTPException) as exc:
        await env.upload(user, **changes)
    assert exc.value.status_code == 409
    assert len(env.stored) == 1 and not env.jobs


@pytest.mark.asyncio
@pytest.mark.parametrize("changes", [
    {"status": "processing"},
    {"status": "plan_ready"},
    {"status": "ready"},
    {"status": "pending", "job_id": "job-of-a-retry"},
    {"status": "error", "job_id": "job-of-a-retry"},
    {"status": "error", "extracted_token_count": 10},
    {"status": "error", "auto_recover_count": settings.max_auto_recover_attempts},
])
async def test_repeat_leaves_a_handled_document_alone(env, changes):
    user = _user()
    await env.upload(user)
    env.jobs.clear()
    for name, value in changes.items():
        setattr(env.source, name, value)
    response = await env.upload(user)
    assert response.status == changes["status"]
    assert not env.jobs


@pytest.mark.asyncio
async def test_repeat_requeues_a_document_that_was_never_read(env):
    user = _user()
    await env.upload(user)
    first_job = env.source.job_id
    env.source.status = "error"
    env.source.error_message = "The processing job was lost."
    env.jobs.clear()
    response = await env.upload(user)
    assert response.status == "pending"
    assert response.error_message is None
    assert env.source.job_id != first_job
    ((_, params),) = env.db.updates
    assert {"status_1", "job_id_1"} <= params
    assert env.jobs == [("ingest_file_task", str(response.id), env.source.job_id)]
    assert len(env.stored) == 1


@pytest.mark.asyncio
async def test_storage_failure_leaves_nothing_behind(env):
    env.storage_error = OSError("storage is down")
    with pytest.raises(OSError):
        await env.upload(_user())
    assert not env.db.objects and not env.jobs


@pytest.mark.asyncio
async def test_repeat_queues_the_job_after_a_queue_failure(env):
    user = _user()
    env.queue_error = ConnectionError("queue is down")
    with pytest.raises(ConnectionError):
        await env.upload(user)
    assert env.source.status == "pending"
    env.queue_error = None
    await env.upload(user)
    assert env.jobs == [("ingest_file_task", str(env.source.id), env.source.job_id)]
    assert len(env.db.rows(AuditLog)) == 1


@pytest.mark.asyncio
async def test_parallel_upload_returns_the_row_that_won(env):
    user = _user()
    await env.upload(user)
    winner = env.source
    winner_job = winner.job_id
    env.db.objects = []
    env.db.winner = winner
    env.db.reject_insert = True
    response = await env.upload(user)
    assert response.id == winner.id
    assert env.source is winner
    assert not env.deleted
    assert {job_id for _, _, job_id in env.jobs} == {winner_job}


@pytest.mark.asyncio
async def test_rejected_insert_removes_the_stored_file(env):
    env.db.reject_insert = True
    with pytest.raises(HTTPException) as exc:
        await env.upload(_user())
    assert exc.value.status_code == 400
    assert env.deleted == env.stored and len(env.stored) == 1
    assert not env.db.objects and not env.jobs


@pytest.mark.asyncio
@pytest.mark.parametrize("role,can_upload,granted_type,status", [
    ("knowledge_manager", True, TYPE_ID, None),
    ("knowledge_manager", False, TYPE_ID, 403),
    ("knowledge_manager", True, uuid.uuid4(), 403),
    ("viewer", True, TYPE_ID, 403),
])
async def test_target_is_checked_before_any_lookup(env, role, can_upload, granted_type, status):
    grant = SimpleNamespace(
        department_id=DEPARTMENT_ID, knowledge_type_id=granted_type, can_upload=can_upload,
        knowledge_type=SimpleNamespace(slug="sop"),
    )
    user = SimpleNamespace(id=uuid.uuid4(), role=role, grants=[grant], skill_blocks=[])
    if status is None:
        assert (await env.upload(user)).can_edit
        return
    with pytest.raises(HTTPException) as exc:
        await env.upload(user)
    assert exc.value.status_code == status
    assert env.loads == 0 and not env.stored
