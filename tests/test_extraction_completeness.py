"""
A document must not be compiled from only some of its parts, and long documents must
get the time that they need. Runs without a DB or an LLM.
"""

import asyncio
import uuid
from types import SimpleNamespace

import pytest

from app import worker
from app.ai.mrp import mapper, reducer

CHUNKS = [mapper.DocumentChunk(i, i * 10, i * 10 + 10, "", f"part {i}") for i in range(4)]


class FakeSession:
    def __init__(self):
        self.rows = []
        self.source = SimpleNamespace(pipeline_phase=None, pipeline_strategy=None)

    async def get(self, *_):
        return self.source

    async def execute(self, _):
        return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: list(self.rows)))

    def add(self, row):
        self.rows.append(row)

    async def commit(self):
        pass


class FakeTracker:
    async def update(self, *_):
        pass


@pytest.fixture
def run(monkeypatch):
    session = FakeSession()
    calls = []
    monkeypatch.setattr(mapper, "build_chunks", lambda *_: CHUNKS)

    async def _run(failures: dict[int, int]):
        """`failures` says how many times each part fails before it succeeds."""
        calls.clear()

        async def extract(_llm, chunk):
            calls.append(chunk.index)
            if failures.get(chunk.index, 0) > 0:
                failures[chunk.index] -= 1
                raise asyncio.TimeoutError
            return {"concepts": []}

        monkeypatch.setattr(mapper, "extract_chunk", extract)
        _, rows = await mapper.run_map_phase(session, uuid.uuid4(), "text", None, FakeTracker(), None)
        return [r.chunk_index for r in rows]

    return SimpleNamespace(map=_run, session=session, calls=calls)


@pytest.mark.asyncio
async def test_a_part_that_fails_once_is_repeated(run):
    assert await run.map({2: 1}) == [0, 1, 2, 3]
    assert sorted(run.calls) == [0, 1, 2, 2, 3]


@pytest.mark.asyncio
async def test_a_missing_part_stops_the_document_and_retry_adds_only_that_part(run):
    with pytest.raises(ValueError, match=r"1 of 4 parts .*TimeoutError"):
        await run.map({1: 2})
    assert run.session.source.pipeline_phase == "map"  # Retry resumes the extraction
    assert [r.status for r in run.session.rows] == ["done", "error", "done", "done"]

    assert await run.map({}) == [0, 1, 2, 3]
    assert run.calls == [1]


def _job_timeout(name: str) -> float:
    return next(f for f in worker.WorkerSettings.functions if getattr(f, "name", "") == name).timeout_s


def test_the_job_outlasts_extraction_and_planning_of_a_long_document():
    rounds = -(-24 // mapper.MAX_MAP_CONCURRENCY)
    needed = rounds * mapper.EXTRACT_TIMEOUT + 2 * reducer.RESOLVE_TIMEOUT + reducer.PLANNING_TIMEOUT
    assert _job_timeout("ingest_map_reduce_task") >= needed


def test_writing_has_time_for_the_largest_plan():
    # Measured: 35 pages in 480 seconds; a plan has up to 200 pages
    assert _job_timeout("ingest_refine_task") > 200 * 480 / 35


@pytest.mark.asyncio
async def test_a_plan_that_takes_too_long_says_so(monkeypatch):
    class SlowLLM:
        async def generate(self, *_, **__):
            await asyncio.sleep(5)

    monkeypatch.setattr(reducer, "PLANNING_TIMEOUT", 0.01)
    source = SimpleNamespace(title="Doc", file_name=None, id=1)
    with pytest.raises(ValueError, match="did not finish the compilation plan"):
        await reducer.run_planning_call(SlowLLM(), source, "standard", [], [], {}, None, None)
