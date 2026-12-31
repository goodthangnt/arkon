"""
When the AI quota is used up, a document waits and continues by itself, and nothing
made without the AI reaches the wiki. Runs without a DB or an LLM.
"""

import asyncio
import uuid
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import httpx
import openai
import pytest

from app import database, worker
from app.ai import quota
from app.ai.mrp import merger, writer
from app.ai.providers.base import ProviderConfig, ProviderType
from app.ai.providers.openai_provider import OpenAILLM, OpenAIVision


def refusal(reset_at=None, retry_after=6682, status=429):
    error = {"message": "Quota preflight blocked (reset after 1h 51m 22s)", "retry_after": retry_after}
    if reset_at:
        error["reset_at"] = reset_at.strftime("%Y-%m-%dT%H:%M:%S.000Z")
    return httpx.Response(status, json={"error": error})


def provider(cls, answer):
    """A real provider whose HTTP requests are answered by `answer`."""
    p = cls(ProviderConfig(provider=ProviderType.OPENAI, api_key="k", model_id="m"))
    p._client = openai.AsyncOpenAI(
        api_key="k", base_url="http://ai.test/v1", max_retries=0,
        http_client=httpx.AsyncClient(transport=httpx.MockTransport(answer)),
    )
    return p


def in_seconds(moment):
    return (moment - datetime.now(timezone.utc)).total_seconds()


@pytest.mark.asyncio
async def test_a_refusal_stops_all_later_calls_of_the_job():
    reset_at = (datetime.now(timezone.utc) + timedelta(hours=2)).replace(microsecond=0)
    requests = []

    def answer(request):
        requests.append(request)
        return refusal(reset_at)

    llm, vision = provider(OpenAILLM, answer), provider(OpenAIVision, answer)
    with quota.job_scope() as scope:
        with pytest.raises(quota.QuotaExhausted):
            await asyncio.create_task(llm.generate("a"))
        with pytest.raises(quota.QuotaExhausted):  # not an empty image description
            await vision.analyze_image(b"x")
        with pytest.raises(quota.QuotaExhausted):
            quota.check()
    assert len(requests) == 1
    assert scope.blocked.reset_at == reset_at

    quota.check()  # the next job starts fresh
    with pytest.raises(openai.RateLimitError):  # and other callers see the original error
        await llm.generate("a")


@pytest.mark.asyncio
@pytest.mark.parametrize("response, seconds", [
    (refusal(), 6682),
    (refusal(datetime(2020, 1, 1)), 6682),
    (httpx.Response(429, text="busy", headers={"retry-after": "90"}), 90),
    (httpx.Response(429, text="busy"), quota.DEFAULT_WAIT.total_seconds()),
])
async def test_reset_time_of_other_refusals(response, seconds):
    with quota.job_scope() as scope:
        with pytest.raises(quota.QuotaExhausted):
            await provider(OpenAILLM, lambda _: response).generate("a")
    assert in_seconds(scope.blocked.reset_at) == pytest.approx(seconds, abs=5)


@pytest.mark.asyncio
async def test_other_errors_are_not_about_the_quota():
    with quota.job_scope() as scope:
        with pytest.raises(openai.AuthenticationError):
            await provider(OpenAILLM, lambda _: refusal(status=401)).generate("a")
    assert scope.blocked is None


class FakeSession:
    source = None

    async def __aenter__(self):
        return self

    async def __aexit__(self, *_):
        return False

    async def get(self, *_):
        return self.source

    async def execute(self, _):
        return SimpleNamespace(
            scalar_one_or_none=lambda: self.source and self.source.job_id,
            first=lambda: None, scalar=lambda: None,
        )

    async def commit(self):
        pass


@pytest.fixture
def queue(monkeypatch):
    """The document and the jobs that are queued for it."""
    jobs = []

    async def enqueue_job(name, *args, **options):
        jobs.append((name, args, options))

    async def pool():
        return SimpleNamespace(enqueue_job=enqueue_job)

    source = SimpleNamespace(status="processing", error_message=None, progress_message="", job_id="first")
    monkeypatch.setattr(FakeSession, "source", source)
    monkeypatch.setattr(database, "async_session_factory", FakeSession)
    monkeypatch.setattr(worker, "get_arq_pool", pool)
    return SimpleNamespace(source=source, jobs=jobs)


def refused_job(hours):
    @worker.waits_for_quota
    async def ingest_refine_task(ctx, source_id):
        with quota.watch():
            response = refusal(datetime.now(timezone.utc) + timedelta(hours=hours))
            response.request = httpx.Request("POST", "http://ai.test")
            raise openai.RateLimitError("refused", response=response, body=response.json()["error"])

    return ingest_refine_task


@pytest.mark.asyncio
@pytest.mark.parametrize("hours, wait", [(0.1, 360), (48, 1800)])
async def test_a_refused_job_is_queued_again(queue, hours, wait):
    sid = str(uuid.uuid4())
    result = await refused_job(hours)({"job_id": "first"}, sid)

    assert result["status"] == "waiting_for_quota"
    [(name, args, options)] = queue.jobs
    assert (name, args) == ("ingest_refine_task", (sid,))
    assert in_seconds(options["_defer_until"]) == pytest.approx(wait + 30, abs=10)
    assert queue.source.status == "pending"
    assert queue.source.error_message is None
    assert "Continues by itself after 20" in queue.source.progress_message
    assert queue.source.job_id == options["_job_id"]


@pytest.mark.asyncio
async def test_a_waiting_job_of_a_deleted_or_requeued_document_does_not_run(queue):
    queue.source.job_id = "newer"
    assert await refused_job(1)({"job_id": "quota-old"}, str(uuid.uuid4())) is None
    assert queue.jobs == []


@pytest.mark.asyncio
async def test_other_errors_still_fail_the_job(queue):
    @worker.waits_for_quota
    async def task(ctx, source_id):
        raise ValueError("broken file")

    with pytest.raises(ValueError, match="broken file"):
        await task({}, str(uuid.uuid4()))
    assert queue.jobs == []


def test_every_document_job_waits_for_the_quota():
    for name in ("ingest_file_task", "ingest_url_task", "caption_images_task",
                 "ingest_map_reduce_task", "ingest_refine_task"):
        task = getattr(worker, name)
        assert task.__qualname__ == name  # the name under which arq finds the job
        assert task.__wrapped__


@pytest.mark.asyncio
async def test_a_refused_merge_does_not_store_both_versions():
    llm = provider(OpenAILLM, lambda _: refusal())
    with quota.job_scope():
        with pytest.raises(quota.QuotaExhausted):
            await merger.merge_page_content(llm, "# A\n" + "old text " * 20, "# A\n" + "new text " * 20, "a")


class FakeTracker:
    async def update(self, *_):
        pass


@pytest.fixture
def refine(monkeypatch):
    monkeypatch.setattr(database, "async_session_factory", FakeSession)
    plan = SimpleNamespace(plan_json={"pages": [{"slug": s, "title": s.upper()} for s in ("a", "b", "c")]})
    source = SimpleNamespace(id=uuid.uuid4(), scope_type="global", scope_id=None, outline_json=None)
    written = []

    async def run(failures):
        written.clear()

        async def write(_llm, plan_item, *_, **__):
            written.append(plan_item["slug"])
            if failures.get(plan_item["slug"], 0) > 0:
                failures[plan_item["slug"]] -= 1
                raise TimeoutError("slow")
            return f"text {plan_item['slug']}", "", []

        monkeypatch.setattr(writer, "_write_page_simple", write)
        pages = await writer.run_refine_phase(
            FakeSession(), source, plan, [], "text", SimpleNamespace(config=None), None, None, FakeTracker(),
        )
        return [p.content_md for p in pages]

    return SimpleNamespace(run=run, plan=plan, written=written)


@pytest.mark.asyncio
async def test_a_page_that_cannot_be_written_stops_the_document(refine):
    with pytest.raises(ValueError, match=r"1 of 3 wiki pages .*TimeoutError"):
        await refine.run({"b": 2})
    assert [d["slug"] for d in refine.plan.plan_json["_page_drafts"]] == ["a", "c"]

    assert await refine.run({}) == ["text a", "text b", "text c"]
    assert refine.written == ["b"]

    assert await refine.run({}) == ["text a", "text b", "text c"]
    assert refine.written == []


@pytest.mark.asyncio
async def test_error_notes_stored_as_pages_are_written_again(refine):
    await refine.run({})
    refine.plan.plan_json["_page_drafts"][2]["content_md"] = "# C\n\n(Page generation failed: RateLimitError: x)"
    assert await refine.run({}) == ["text a", "text b", "text c"]
    assert refine.written == ["c"]
