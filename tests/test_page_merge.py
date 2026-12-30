"""A page shared by several documents never loses content. Runs without a DB or an LLM."""

import asyncio
import uuid

import pytest

from app.ai.mrp import merger

OLD = "# Invoice\n\n" + "Old fact about the threshold. " * 10
NEW = "# Invoice\n\n" + "New fact about the form. " * 10


class FakeLLM:
    def __init__(self, answer="", delay=0, error=None):
        self.answer, self.delay, self.error = answer, delay, error

    async def generate(self, *_, **__):
        await asyncio.sleep(self.delay)
        if self.error:
            raise self.error
        return self.answer


@pytest.mark.asyncio
@pytest.mark.parametrize("llm", [
    None,
    FakeLLM(delay=5),
    FakeLLM(error=RuntimeError("router down")),
    FakeLLM(answer="too short"),
])
async def test_both_versions_stay_when_merging_fails(monkeypatch, llm):
    monkeypatch.setattr(merger, "MERGE_TIMEOUT", 0.05)
    merged = await merger.merge_page_content(llm, OLD, NEW, "invoice")
    assert "Old fact" in merged and "New fact" in merged
    assert merged.count("# Invoice") == 1


@pytest.mark.asyncio
async def test_a_good_merge_is_used():
    answer = OLD + NEW
    assert await merger.merge_page_content(FakeLLM(answer), OLD, NEW, "invoice") == answer.strip()


def test_repeated_content_is_not_added_twice():
    assert merger.keep_both(OLD + NEW, NEW) == (OLD + NEW).strip()
    assert merger.keep_both(OLD, OLD + NEW) == (OLD + NEW).strip()


def test_which_pages_need_a_merge():
    me, other = uuid.uuid4(), uuid.uuid4()
    assert not merger.has_content_of_others([me], me)
    assert merger.has_content_of_others([other], me)
    assert merger.has_content_of_others([me, other], me)
    assert merger.has_content_of_others([], me)
