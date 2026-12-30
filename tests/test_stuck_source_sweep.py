"""
The sweep must leave a document alone while its job is in the queue, and must make
it retryable once the job is gone.

These run without a DB or Redis.
"""

import uuid
from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import pytest
from arq.constants import job_key_prefix
from arq.jobs import serialize_job

import app.database
from app import worker
from app.database.models import Source
from app.routers import sources as sources_router


class _Queue:
    """The two Redis reads that the sweep needs."""

    def __init__(self):
        self.jobs = {}
        self.error = None

    def add(self, *args, task="ingest_file_task", expired=False):
        data = None if expired else serialize_job(task, args, {}, None, 1)
        self.jobs[f"job-{len(self.jobs)}"] = data

    async def zrange(self, name, _start, _end):
        if self.error:
            raise self.error
        assert name == "arq:queue"
        return [job_id.encode() for job_id in self.jobs]

    async def mget(self, keys):
        return [self.jobs[key.removeprefix(job_key_prefix)] for key in keys]


@pytest.fixture
def env(monkeypatch):
    env = SimpleNamespace(queue=_Queue(), rows=[], commits=0, statements=[])

    async def execute(statement):
        env.statements.append(statement)
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(env.rows)))

    async def commit():
        env.commits += 1

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(execute=execute, commit=commit)

    async def pool():
        return env.queue

    monkeypatch.setattr(worker, "get_arq_pool", pool)
    monkeypatch.setattr(app.database, "async_session_factory", session)
    return env


def _stale(status, **fields):
    return Source(**({
        "id": uuid.uuid4(), "status": status, "auto_recover_count": 0,
        "minio_key": "sources/x/original/a.txt",
    } | fields))


@pytest.mark.asyncio
@pytest.mark.parametrize("status", ["pending", "processing"])
async def test_document_with_a_queued_job_is_left_alone(env, status):
    source = _stale(status)
    env.rows = [source]
    env.queue.add(str(source.id))
    await worker.sweep_stuck_processing_cron({})
    assert source.status == status
    assert source.error_message is None
    assert env.commits == 0


@pytest.mark.asyncio
async def test_only_documents_without_a_job_are_flagged(env):
    waiting, lost = _stale("pending"), _stale("pending")
    env.rows = [waiting, lost]
    env.queue.add(str(waiting.id))
    await worker.sweep_stuck_processing_cron({})
    assert (waiting.status, lost.status) == ("pending", "error")


@pytest.mark.asyncio
async def test_dead_processing_document_counts_as_an_attempt(env):
    source = _stale("processing", auto_recover_count=1)
    env.rows = [source]
    await worker.sweep_stuck_processing_cron({})
    assert source.status == "error"
    assert source.auto_recover_count == 2
    assert env.commits == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("fields,message", [
    ({}, "Retry"),
    ({"minio_key": None, "url": "https://example.org/"}, "Retry"),
    ({"minio_key": None}, "upload it again"),
])
async def test_lost_pending_document_tells_what_to_do(env, fields, message):
    source = _stale("pending", **fields)
    env.rows = [source]
    await worker.sweep_stuck_processing_cron({})
    assert source.status == "error"
    assert source.auto_recover_count == 0
    assert message in source.error_message
    assert source.progress_message == source.error_message


@pytest.mark.asyncio
async def test_expired_job_counts_as_no_job(env):
    source = _stale("pending")
    env.rows = [source]
    env.queue.add(str(source.id), expired=True)
    await worker.sweep_stuck_processing_cron({})
    assert source.status == "error"


@pytest.mark.asyncio
async def test_jobs_without_arguments_are_ignored(env):
    source = _stale("pending")
    env.rows = [source]
    env.queue.add(task="cron:daily_stats_rollup_cron")
    env.queue.add(str(source.id))
    await worker.sweep_stuck_processing_cron({})
    assert source.status == "pending"


@pytest.mark.asyncio
async def test_unreadable_queue_changes_nothing(env):
    source = _stale("processing")
    env.rows = [source]
    env.queue.error = ConnectionError("queue is down")
    with pytest.raises(ConnectionError):
        await worker.sweep_stuck_processing_cron({})
    assert source.status == "processing"
    assert not env.statements and env.commits == 0


@pytest.mark.asyncio
async def test_sweep_looks_at_waiting_and_running_documents(env):
    await worker.sweep_stuck_processing_cron({})
    (statement,) = env.statements
    assert ["pending", "processing"] in [
        sorted(v) for v in statement.compile().params.values() if isinstance(v, (list, tuple))
    ]
    # A document that was just stored has no job yet; only the cutoff protects it
    assert "sources.updated_at <" in str(statement)
    (cutoff,) = [v for v in statement.compile().params.values() if isinstance(v, datetime)]
    assert datetime.now(timezone.utc) - cutoff >= timedelta(minutes=30)


@pytest.mark.asyncio
@pytest.mark.parametrize("job_id,runs", [
    ("ingest-x-old", False), ("ingest-x-new", True), ("job-of-a-retry", True),
])
async def test_job_of_a_deleted_document_does_not_run(monkeypatch, job_id, runs):
    """No file in storage makes the task stop right after the check."""
    source = _stale("pending", job_id="ingest-x-new", minio_key=None)

    async def get(*_):
        return source

    @asynccontextmanager
    async def session():
        yield SimpleNamespace(get=get)

    monkeypatch.setattr(app.database, "async_session_factory", session)
    task = worker.ingest_file_task({"job_id": job_id}, str(source.id))
    if runs:
        with pytest.raises(ValueError, match="no file"):
            await task
    else:
        assert await task is None


def test_sweep_does_not_wait_behind_documents():
    def crons(worker_settings):
        return {job.coroutine for job in worker_settings.cron_jobs}

    assert worker.sweep_stuck_processing_cron in crons(worker.SkillWorkerSettings)
    assert worker.sweep_stuck_processing_cron not in crons(worker.WorkerSettings)


@pytest.mark.asyncio
@pytest.mark.parametrize("module", [worker, sources_router])
async def test_queued_jobs_outlive_a_long_queue(monkeypatch, module):
    seen = {}

    async def create_pool(_settings, **kwargs):
        seen.update(kwargs)
        return object()

    monkeypatch.setattr(module, "_arq_pool", None)
    monkeypatch.setattr(module, "create_pool", create_pool)
    await module.get_arq_pool()
    assert seen == {"expires_extra_ms": worker.ARQ_JOB_TTL_MS}
