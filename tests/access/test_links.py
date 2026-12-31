"""Links to hidden pages: shown without the name, and stored unchanged when somebody saves the text."""

import re

import pytest
from sqlalchemy import update

from app.database import async_session_factory
from app.database.models import WikiPage
from tests.access.world import marker

pytestmark = pytest.mark.asyncio(loop_scope="session")

HIDDEN = "[[concept/zqpageatzq|Prices of 2027]]"
DEAD = "[[concept/never-written]]"
RESTRICTED = re.compile(r"\[\[restricted/([0-9a-f]+)\]\]")


async def write(world, key, text):
    async with async_session_factory() as db:
        await db.execute(update(WikiPage).where(WikiPage.id == world.id["page"][key]).values(content_md=text))
        await db.commit()


async def read(world, person, key) -> str:
    answer = await world.api(person, "GET", f"/wiki/pages/{world.slug(key)}")
    return answer.json()["content_md"]


async def save_by_api(world, text):
    answer = await world.api("manager", "PUT", f"/wiki/pages/{world.slug('as')}", json={"content_md": text})
    return answer.status_code == 200, answer.text


async def save_by_mcp(world, text):
    answer = await world.tool("manager", "edit_wiki_page", slug=world.slug("as"), content_md=text)
    return answer.startswith("Page `"), answer


async def save_by_draft(world, text):
    answer = await world.api("manager", "POST", f"/wiki/pages/{world.slug('as')}/drafts", json={"content_md": text})
    if answer.status_code != 201:
        return False, answer.text
    draft = answer.json()
    assert draft["content_md"] == text
    # The reviewer edits the text once more, with the same markers
    answer = await world.api("admin", "POST", f"/wiki/drafts/{draft['id']}/approve", json={})
    return answer.status_code == 200, answer.text


async def save_by_edited_approval(world, text):
    answer = await world.api("manager", "POST", f"/wiki/drafts/{world.id['draft']['as']}/approve", json={
        "edited_content_md": text, "allow_conflict": True,
    })
    return answer.status_code == 200, answer.text


WAYS = [save_by_api, save_by_mcp, save_by_draft, save_by_edited_approval]


@pytest.mark.parametrize("save", WAYS)
async def test_saving_puts_the_original_links_back(world, save):
    await write(world, "as", f"First {HIDDEN} and {DEAD}.")
    text = await read(world, "manager", "as")
    assert len(RESTRICTED.findall(text)) == 2 and "Prices" not in text and "never" not in text
    by_mcp = await world.tool("manager", "read_wiki_page", slug=world.slug("as"))
    assert by_mcp.startswith(text)
    ok, answer = await save(world, text.replace("First", "Second"))
    assert ok, answer
    assert "Prices" not in answer and "never-written" not in answer or save is save_by_draft
    assert (await world.page("as")).content_md == f"Second {HIDDEN} and {DEAD}."


@pytest.mark.parametrize("save", WAYS)
async def test_an_unknown_marker_is_refused(world, save):
    await write(world, "as", f"First {HIDDEN}")
    await write(world, "bs", f"Other {HIDDEN}")
    foreign = RESTRICTED.search(await read(world, "manager", "bs"))[0]
    assert foreign not in await read(world, "manager", "as")  # the mark belongs to one page
    for marker_text in (foreign, "[[restricted/0123456789abcdef]]", "[[restricted/x|y]]"):
        ok, answer = await save(world, f"First {marker_text}")
        assert not ok and "marker for a hidden link" in answer
    assert (await world.page("as")).content_md == f"First {HIDDEN}"


async def test_a_new_page_cannot_contain_a_marker(world):
    body = {"title": "New", "slug": "concept/new", **world.scope("A"),
            "knowledge_type_slugs": [marker("type", "s").lower()], "content_md": "[[restricted/0123456789abcdef]]"}
    for path in ("/wiki/pages", "/wiki/drafts/create"):
        assert (await world.api("manager", "POST", path, json=body)).status_code == 400
    assert "marker for a hidden link" in await world.tool("manager", "create_wiki_page", **body)
    answer = await world.api("manager", "POST", "/wiki/pages", json={**body, "slug": "restricted/x", "content_md": "x"})
    assert answer.status_code == 422


async def test_hidden_and_missing_pages_look_the_same(world):
    shown = []
    for link in ("[[concept/zqpageatzq]]", "[[concept/zqpagexxzq]]"):
        await write(world, "as", f"See {link}.")
        shown.append([
            RESTRICTED.sub("MARK", await read(world, "manager", "as")),
            RESTRICTED.sub("MARK", await world.tool("manager", "read_wiki_page", slug=world.slug("as"))),
        ])
    assert shown[0] == shown[1] and "MARK" in shown[0][0]


async def test_a_search_for_words_of_a_hidden_link_finds_nothing(world):
    await write(world, "as", f"See {HIDDEN}")
    assert "No wiki pages match" in await world.tool("manager", "list_wiki_pages", query="Prices of 2027")
    assert world.slug("as") in await world.tool("admin", "list_wiki_pages", query="Prices of 2027")
