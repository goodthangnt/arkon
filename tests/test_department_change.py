"""
Changing the departments of a finished document removes its wiki pages, so the job
that is queued afterwards must be one that writes them again.

Runs without a DB or Redis.
"""

import uuid
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.ai.mrp import pipeline
from app.database.models import Source
from app.routers import sources as sources_router
from app.services import wiki_service


@pytest.mark.asyncio
@pytest.mark.parametrize("phase,task", [
    ("commit", "ingest_refine_task"),
    (None, "ingest_map_reduce_task"),
])
async def test_pages_are_written_again_after_the_change_is_saved(monkeypatch, phase, task):
    now = datetime.now(timezone.utc)
    source = Source(
        id=uuid.uuid4(), title="a", status="ready", pipeline_phase=phase, progress=100,
        scope_type="global", preserve_verbatim=False, created_at=now, updated_at=now,
    )
    events = []

    class Db:
        async def get(self, *_):
            return source

        async def execute(self, _statement):
            return SimpleNamespace(
                scalars=lambda: SimpleNamespace(all=lambda: [uuid.uuid4()]),
                scalar_one=lambda: source,
            )

        def add(self, row):
            events.append(type(row).__name__)

        async def flush(self):
            pass

        async def commit(self):
            events.append("commit")

    async def scopes(*_):
        return []

    async def detach(*_):
        events.append("detach")

    async def count(*_):
        return 0

    async def enqueue_job(name, source_id, **_):
        assert source_id == str(source.id)
        events.append(name)
        return SimpleNamespace(job_id="new-job")

    async def pool():
        return SimpleNamespace(enqueue_job=enqueue_job)

    monkeypatch.setattr(pipeline, "_resolve_wiki_scopes", scopes)
    monkeypatch.setattr(wiki_service, "detach_source_from_wiki", detach)
    monkeypatch.setattr(sources_router, "_wiki_page_count", count)
    monkeypatch.setattr(sources_router, "get_arq_pool", pool)

    user = SimpleNamespace(id=uuid.uuid4(), role="admin", global_role="admin", department_ids=[])
    body = sources_router.SourceUpdate(department_ids=[uuid.uuid4()])
    response = await sources_router.update_source(source.id, body, Db(), user)

    assert response.status == "processing"
    assert response.job_id == "new-job"
    assert events == ["detach", "SourceDepartment", "AuditLog", "commit", task, "commit"]
