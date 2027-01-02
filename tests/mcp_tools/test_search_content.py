"""`search_wiki` must hand over the facts, not only one-line summaries."""

import asyncio
import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace
from unittest.mock import AsyncMock

import pytest

from app.mcp import logging as mcp_logging
from app.mcp.search_content import (
    CONTENT_MARKER,
    MAX_PAGES,
    MAX_TOTAL_CHARS,
    render_page_contents,
)
from app.mcp.server import create_mcp_server
from app.services.access import Access
from app.services.mcp_auth_service import ResolvedIdentity


def _page(slug, content, summary="Short summary"):
    return SimpleNamespace(
        slug=slug, title=slug, summary=summary, content_md=content,
        page_type="concept", knowledge_type_slugs=[], id=uuid.uuid4(), scope_id=None,
    )


def test_contents_come_in_rank_order_and_stop_after_the_page_limit():
    out = render_page_contents([_page(f"p{i}", f"text {i}") for i in range(MAX_PAGES + 2)])
    assert out.startswith(CONTENT_MARKER)
    assert [out.index(f"text {i}") for i in range(MAX_PAGES)] == sorted(
        out.index(f"text {i}") for i in range(MAX_PAGES)
    )
    assert f"text {MAX_PAGES}" not in out


def test_long_page_is_cut_at_a_section_and_names_what_is_missing():
    big = "# T\n\n## Prices\n" + "a" * 15_000 + "\n\n## Prepayment\n" + "b" * 15_000
    out = render_page_contents([_page("policy", big)])
    assert "a" * 15_000 in out
    assert "bbb" not in out
    assert "Left out: Prepayment." in out
    assert 'read_wiki_page("policy")' in out


def test_one_huge_section_is_cut_at_a_line_end():
    rows = "\n".join(f"| pack {i:05d} | 230.000 |" for i in range(3_000))
    out = render_page_contents([_page("table", "## Prices\n" + rows)])
    assert len(out) < MAX_TOTAL_CHARS + 500
    assert "Page shortened" in out
    shown = [line for line in out.splitlines() if line.startswith("| pack")]
    assert shown and all(line.endswith("| 230.000 |") for line in shown)


def test_total_size_is_limited_over_all_pages():
    out = render_page_contents([_page(f"p{i}", "## S\n" + "x\n" * 7_000) for i in range(3)])
    assert len(out) < MAX_TOTAL_CHARS + 1_000


def test_no_marker_without_content():
    assert render_page_contents([]) == ""
    assert render_page_contents([_page("empty", None)]) == ""


@pytest.fixture
def search(monkeypatch):
    """Call the real `search_wiki` tool with stubbed search results."""
    from app.ai import registry
    from app import database
    from app.services import wiki_service

    logged = []

    async def run(pages):
        identity = ResolvedIdentity(
            employee_id=uuid.uuid4(), employee_name="Test User", access=Access(uuid.uuid4(), is_admin=True),
        )

        async def get_identity():
            return identity, None

        async def hits(*args, **kwargs):
            return [(p, 0.7) for p in pages]

        async def nothing(*args, **kwargs):
            return []

        async def embed(_text):
            return [0.0]

        async def get_embedding(self, task=None):
            return SimpleNamespace(embed=embed)

        async def persist(**kwargs):
            logged.append(kwargs)

        @asynccontextmanager
        async def session():
            yield None

        monkeypatch.setattr("app.services.knowledge_query.uses_passages", AsyncMock(return_value=False))
        monkeypatch.setattr("app.mcp.tools._get_identity", get_identity)
        monkeypatch.setattr(database, "async_session_factory", session)
        monkeypatch.setattr(registry.ProviderRegistry, "get_embedding", get_embedding)
        monkeypatch.setattr(wiki_service, "search_pages_semantic", hits)
        monkeypatch.setattr(wiki_service, "search_source_chunks_semantic", nothing)
        monkeypatch.setattr(mcp_logging, "_persist_log", persist)

        tool = await create_mcp_server().get_tool("search_wiki")
        text = await tool.fn(query="giá lắp trọn gói HFC")
        await asyncio.sleep(0)
        return text, logged[-1]

    return lambda pages: asyncio.run(run(pages))


def test_one_search_returns_prices_that_the_summary_does_not_mention(search):
    text, _ = search([_page("net-tron-goi-hfc", "| Eco | 230.000 đồng |\n\nPHM 110.000 đồng")])
    assert "230.000 đồng" in text
    assert "110.000 đồng" in text


def test_words_in_page_text_do_not_change_the_logged_outcome(search):
    _, row = search([_page("rules", "Access denied without a card. No results before Monday.")])
    assert row["status"] == "ok"
    assert row["result_count"] == 1
