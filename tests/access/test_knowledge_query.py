"""
Search over passages: everybody finds exactly what they may see, a hidden name gives the
same answer as a name that does not exist, and every change of a text counts at once.
"""

import uuid
from types import SimpleNamespace

import pytest
from sqlalchemy import func, select, text, update

from app.ai.registry import ProviderRegistry
from app.database import async_session_factory
from app.database.models import (
    EmbeddingJob,
    PassageVector,
    SearchPassage,
    Source,
    WikiPage,
)
from app.services import knowledge_query, passages, wiki_service
from app.services.access import access_of
from app.services.config_service import ConfigService
from tests.access.test_no_leaks import assert_clean, found
from tests.access.world import (
    EVERYTHING,
    OTHERS,
    PEOPLE,
    SEES,
    SPEC,
    VECTOR,
    marker,
)

pytestmark = pytest.mark.asyncio(loop_scope="session")


class Model:
    """A search model that answers every text alike, and can fail."""

    def __init__(self, spec_id=SPEC.id, fails_after=None):
        self.config = SimpleNamespace(extra={"spec_id": spec_id})
        self.fails_after, self.texts = fails_after, []

    async def embed(self, text_):
        return (await self.embed_batch([text_]))[0]

    async def embed_batch(self, texts):
        if self.fails_after is not None and len(self.texts) >= self.fails_after:
            raise RuntimeError("out of memory")
        self.texts += texts
        return [VECTOR for _ in texts]


@pytest.fixture
def model(monkeypatch):
    model = Model()

    async def get_embedding(*_, **__):
        return model

    monkeypatch.setattr(ProviderRegistry, "get_embedding", get_embedding)
    return model


async def prepare(engine="passages"):
    async with async_session_factory() as db:
        await passages.update_passages(db)
        await ConfigService(db).set(passages.SEARCH_ENGINE_KEY, engine)
        await db.commit()


async def search(world, person, question, **options):
    access = access_of(await world.employee(person))
    async with async_session_factory() as db:
        return (await knowledge_query.search(db, access, question, **{"limit": 200, **options})).hits


@pytest.mark.parametrize("person", PEOPLE)
@pytest.mark.parametrize("by_meaning", [True, False])
async def test_everybody_finds_exactly_what_they_may_see(world, model, person, by_meaning):
    await prepare()
    hits = await search(world, person, "text of common words page document", by_meaning=by_meaning)
    shown = "\n".join(f"{h.title} {h.slug} {h.label} {h.text}" for h in hits)
    assert found("document", shown) == SEES[person]["document"]
    assert {h.owner_id for h in hits if h.kind == "page"} == {world.id["page"][k] for k in SEES[person]["page"]}
    assert not found("submission", shown)
    if person != "admin":
        assert_clean(world, person, "search", shown)


@pytest.mark.parametrize("person", OTHERS)
async def test_a_hidden_name_is_like_one_that_does_not_exist(world, model, person):
    """Visible pages link to all pages, with their titles."""
    await prepare()
    for key in EVERYTHING["page"] - SEES[person]["page"]:
        for name in (marker("page", key), f"About {marker('page', key)}", f"concept {marker('page', key)}"):
            other = name.replace(marker("page", key), "zqnowherezq")
            hits = await search(world, person, name, by_meaning=False)
            assert hits == await search(world, person, other, by_meaning=False), (person, name)


async def test_the_search_model_gets_no_names_of_linked_pages(world, model):
    await prepare()
    by_slug = [t for t in model.texts if f"Text of {marker('page', 'as')}" in t]
    assert len(by_slug) == 1 and found("page", by_slug[0]) == {"as"}


@pytest.mark.parametrize("person", PEOPLE)
async def test_the_mcp_tool_keeps_its_form(world, model, person):
    await prepare()
    answer = await world.tool(person, "search_wiki", query="common text words", top_k=50)
    pages = {k for k in EVERYTHING["page"] if f"📘 `{world.slug(k)}`" in answer}
    assert pages == SEES[person]["page"] and found("document", answer) == SEES[person]["document"]
    if person != "admin":
        assert_clean(world, person, "search_wiki", answer)


async def has(db, word, model_=WikiPage):
    return await db.scalar(
        select(func.count()).select_from(SearchPassage).join(model_, model_.search_hash == SearchPassage.owner_hash)
        .where(SearchPassage.words.contains([word])))


async def writer_edit(db, page, person):
    await wiki_service.direct_edit_page(db, page, person, "Chỉ còn cá ngừ")


async def writer_compile(db, page, person):
    await wiki_service.apply_update(
        db, page, "Chỉ còn cá ngừ", page.summary, page.title, page.knowledge_type_slugs[0], uuid.uuid4())


async def writer_rollback(db, page, person):
    await wiki_service.direct_edit_page(db, page, person, "Chỉ còn cá ngừ")
    await wiki_service.direct_edit_page(db, page, person, "Khác")
    await wiki_service.rollback_to_revision(db, page, page.version - 1, person)


@pytest.mark.parametrize("write", [writer_edit, writer_compile, writer_rollback])
async def test_a_change_counts_in_the_same_transaction(world, model, write):
    word = marker("page", "as").lower()
    async with async_session_factory() as db:
        assert await has(db, f"of {word}") == 2  # summary and text
        page = await db.get(WikiPage, world.id["page"]["as"])
        await write(db, page, world.id["person"]["admin"])
        assert await has(db, "cá ngừ") == 1 and await has(db, f"of {word}") == 1  # the summary still has it
        await db.rollback()
    async with async_session_factory() as db:
        assert await has(db, "cá ngừ") == 0


async def test_a_new_title_counts_for_pages_and_documents(world):
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        source = await db.get(Source, world.id["document"]["as"])
        page.title, source.title = "Tên lạ", "Tên lạ khác"
        await db.commit()
        assert await has(db, "tên lạ") >= 2 and await has(db, "lạ khác", Source) >= 2
        assert await has(db, f"document {marker('document', 'as')}".lower(), Source) == 0


async def test_unchanged_passages_keep_their_vector(world, model):
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        parts = [f"## Phần {i}\n" + f"Nội dung {i}. " * 60 for i in range(6)]
        page.content_md = "\n".join(parts)
        await db.commit()
    await prepare()
    model.texts.clear()
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        page.content_md = "\n".join([*parts[:3], "## Mới\n" + "Chèn vào. " * 60, *parts[3:]])
        await db.commit()
    await prepare()
    assert len(model.texts) == 1 and "Chèn vào" in model.texts[0]


async def test_a_change_past_the_application_hides_the_passages_until_they_are_written_again(world, model):
    await prepare()
    async with async_session_factory() as db:
        await db.execute(text("UPDATE wiki_pages SET content_md = 'Viết thẳng' WHERE id = :id"),
                         {"id": world.id["page"]["as"]})
        await db.commit()
    assert world.id["page"]["as"] not in {h.owner_id for h in await search(world, "viewer", "text of")}
    await prepare()
    assert world.id["page"]["as"] in {h.owner_id for h in await search(world, "viewer", "viết thẳng", by_meaning=False)}


async def test_the_end_of_a_long_page_is_found(world, model):
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        page.content_md = "Mở đầu. " * 12_500 + "\n\nMã số cuối là kỳ lân 777/2026."
        await db.commit()
    hit = (await search(world, "viewer", "kỳ lân 777/2026", by_meaning=False))[0]
    assert hit.owner_id == world.id["page"]["as"] and "kỳ lân" in hit.text and hit.start_char > 90_000


async def test_words_are_the_answer_when_the_search_model_fails(world, model):
    await prepare()
    model.fails_after = 0
    access = access_of(await world.employee("viewer"))
    async with async_session_factory() as db:
        result = await knowledge_query.search(db, access, "text of page")
    assert result.words_only and result.hits and all(h.similarity is None for h in result.hits)
    assert "khớp từ khóa" in await world.tool("viewer", "search_wiki", query="text of page")


async def test_at_most_three_passages_of_one_text(world, model):
    async with async_session_factory() as db:
        page = await db.get(WikiPage, world.id["page"]["as"])
        page.content_md = "\n".join(f"## {i}\n" + "giá cước internet. " * 60 for i in range(9))
        await db.commit()
    await prepare()
    owners = [h.owner_id for h in await search(world, "viewer", "giá cước internet")]
    assert owners.count(world.id["page"]["as"]) == 3


# --- Filling and switching -------------------------------------------------

async def test_an_interrupted_fill_goes_on(world, model, monkeypatch):
    monkeypatch.setattr(passages, "VECTORS_PER_ROUND", 8)
    model.fails_after = 16
    async with async_session_factory() as db:
        await passages.update_passages(db)
        total = await db.scalar(select(func.count()).select_from(SearchPassage))
        assert await passages.count_without_vector(db, SPEC.id) == total - 16
    model.fails_after = None
    await prepare()
    async with async_session_factory() as db:
        assert (await passages.coverage(db, SPEC.id)).complete
    assert len(model.texts) == total


async def test_the_switch_waits_for_all_data(world, model):
    async with async_session_factory() as db:
        await db.execute(text("DELETE FROM search_passages"))  # as after the upgrade
        await db.commit()
    body = {"engine": "passages"}
    assert world.slug("as") in await world.tool("viewer", "search_wiki", query="x")  # the former search works
    assert (await world.api("admin", "PUT", "/settings/search", json=body)).status_code == 409
    await prepare(engine="pages")
    state = (await world.api("admin", "GET", "/settings/search")).json()
    assert state["complete"] and state["engine"] == "pages" and state["texts_missing"] == 0
    assert (await world.api("admin", "PUT", "/settings/search", json=body)).json()["engine"] == "passages"
    assert (await world.api("admin", "PUT", "/settings/search", json={"engine": "pages"})).status_code == 200


async def test_two_models_side_by_side_until_the_job_ends(world, model):
    other = "openai/P40/BAAI/bge-m3"
    await prepare()
    async with async_session_factory() as db:
        job = EmbeddingJob(model_spec_id=other, status="running")
        db.add(job)
        await db.commit()
        await passages.fill_vectors(db, other, Model(other), 60)

        async def models():
            return set((await db.execute(select(PassageVector.model_spec_id).distinct())).scalars())

        await passages.remove_old_vectors(db, SPEC.id)
        assert await models() == {SPEC.id, other}
        await db.execute(update(EmbeddingJob).values(status="cancelled"))
        await passages.remove_old_vectors(db, SPEC.id)
        assert await models() == {SPEC.id}
