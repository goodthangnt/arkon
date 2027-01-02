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

        async def halves(llm, chunk):
            return await extract(llm, chunk)

        monkeypatch.setattr(mapper, "extract_chunk", extract)
        monkeypatch.setattr(mapper, "extract_in_halves", halves)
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
    halvings = 3  # 20,000 characters down to MIN_SPLIT_CHARS
    needed = (rounds + halvings) * mapper.EXTRACT_TIMEOUT + 2 * reducer.RESOLVE_TIMEOUT
    needed += reducer.PLANNING_ATTEMPTS * reducer.PLANNING_TIMEOUT
    assert _job_timeout("ingest_map_reduce_task") >= needed


def test_writing_has_time_for_the_largest_plan():
    # A plan has up to 200 pages. Measured while five documents shared pages: 99 pages were
    # written in 16 minutes, and merged, partly several times, in over 104 minutes.
    assert _job_timeout("ingest_refine_task") > 1.25 * 200 / 99 * (16 + 104) * 60


@pytest.mark.asyncio
async def test_a_job_stopped_by_its_time_limit_says_so(monkeypatch):
    source = SimpleNamespace(full_text="text", knowledge_type_id=None)

    class Session:
        async def __aenter__(self):
            return self

        async def __aexit__(self, *_):
            return False

        async def get(self, *_, **__):
            return source

        async def commit(self):
            pass

    async def never_ends(**_):
        await asyncio.Event().wait()

    monkeypatch.setattr("app.database.async_session_factory", Session)
    monkeypatch.setattr("app.ai.mrp.pipeline.run_refine_pipeline", never_ends)
    with pytest.raises(asyncio.TimeoutError):
        await asyncio.wait_for(worker.ingest_refine_task({}, str(uuid.uuid4())), 0.05)
    assert source.status == "error"
    assert source.error_message.startswith("The job was stopped before it finished")
    assert source.progress_message == f"Error: {source.error_message}"


@pytest.mark.asyncio
async def test_a_plan_that_takes_too_long_says_so(monkeypatch):
    class SlowLLM:
        async def generate(self, *_, **__):
            await asyncio.sleep(5)

    monkeypatch.setattr(reducer, "PLANNING_TIMEOUT", 0.01)
    source = SimpleNamespace(title="Doc", file_name=None, id=1)
    with pytest.raises(ValueError, match="did not finish the compilation plan"):
        await reducer.run_planning_call(SlowLLM(), source, "standard", [], [], {}, None, None)


def test_halves_cover_the_whole_part():
    body = "".join(f"line {i} of the list\n" for i in range(400))
    prefix = mapper.OVERLAP_SEPARATOR + "before\n"
    chunk = mapper.DocumentChunk(1, 1000, 1000 + len(body), "s", prefix + body, len(prefix))
    a, b = mapper.split_chunk(chunk)
    assert (a.start_char, a.end_char, b.end_char) == (1000, b.start_char, chunk.end_char)
    assert a.text[a.overlap_prefix_len:] + b.text[b.overlap_prefix_len:] == body
    assert len(a.text) - a.overlap_prefix_len == a.end_char - a.start_char
    assert a.text.endswith("\n")


@pytest.mark.asyncio
async def test_a_part_is_halved_until_the_ai_is_fast_enough(monkeypatch):
    sizes = []

    async def extract(_llm, chunk):
        sizes.append(chunk.end_char - chunk.start_char)
        if sizes[-1] > 5000:
            raise asyncio.TimeoutError
        return {"concepts": [{"absolute_offset": chunk.start_char}], "topics": ["t"]}

    monkeypatch.setattr(mapper, "extract_chunk", extract)
    chunk = mapper.DocumentChunk(0, 0, 16000, "", "x" * 16000)
    merged = await mapper.extract_in_halves(None, chunk)
    assert [c["absolute_offset"] for c in merged["concepts"]] == [0, 4000, 8000, 12000]
    assert merged["topics"] == ["t"] * 4


@pytest.mark.asyncio
async def test_halving_ends(monkeypatch):
    async def extract(*_):
        raise asyncio.TimeoutError

    monkeypatch.setattr(mapper, "extract_chunk", extract)
    with pytest.raises(asyncio.TimeoutError):
        await mapper.extract_in_halves(None, mapper.DocumentChunk(0, 0, 16000, "", "x" * 16000))


@pytest.mark.asyncio
async def test_an_unreadable_plan_is_requested_again():
    class LLM:
        def __init__(self, *answers):
            self.answers, self.prompts = list(answers), []

        async def generate(self, prompt, **_):
            self.prompts.append(prompt)
            return self.answers.pop(0)

    bad, good = '{"pages": [{"title": "Luật "X" mới"}]}', '{"pages": [{"title": "X"}]}'
    source = SimpleNamespace(title="Doc", file_name=None, id=1)
    args = (source, "standard", [], [], {}, None, None)

    llm = LLM(bad, good)
    assert (await reducer.run_planning_call(llm, *args))["pages"] == [{"title": "X"}]
    assert "not valid JSON" in llm.prompts[1] and "not valid JSON" not in llm.prompts[0]
    with pytest.raises(ValueError, match="unreadable compilation plan 2 times"):
        await reducer.run_planning_call(LLM(bad, "[]"), *args)
