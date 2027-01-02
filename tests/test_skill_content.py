"""Reading the files of a skill package, whatever folders it was packed with."""

import uuid
from types import SimpleNamespace

import pytest

from app.services import skill_content
from app.services.storage_service import storage_service

HEADER = "---\nname: x\ndescription: {}\n---\n\nText"


@pytest.fixture
def stored(monkeypatch):
    files, reads = {}, []

    def download(name, length=0):
        reads.append(name)
        return files[name][:length or None]

    monkeypatch.setattr(storage_service, "list_objects", lambda prefix, **_: [
        SimpleNamespace(object_name=n) for n in files if n.startswith(prefix)])
    monkeypatch.setattr(storage_service, "download_file", download)
    monkeypatch.setattr(skill_content, "_descriptions", type(skill_content._descriptions)())
    return SimpleNamespace(files=files, reads=reads)


@pytest.mark.asyncio
@pytest.mark.parametrize("folder", ["", "my-skill/", "a/b/"])
async def test_names_begin_at_the_main_file(stored, folder):
    for name in ("SKILL.md", "ref/prices.md", "logo.png", "examples/SKILL.md"):
        stored.files[f"skills/1/content/{folder}{name}"] = name.encode()
    stored.files["skills/1/contentious/SKILL.md"] = b"another skill"
    found, names = await skill_content.read_text("skills/1/content")
    assert found.text == "SKILL.md" and not found.shortened
    assert names == ["SKILL.md", "examples/SKILL.md", "logo.png", "ref/prices.md"]
    found, _ = await skill_content.read_text("skills/1/content/", "ref/prices.md")
    assert found.text == "ref/prices.md" and "SKILL.md" in found.other_files


@pytest.mark.asyncio
async def test_only_text_files_with_exactly_this_name(stored):
    stored.files.update({
        "skills/1/x/skill.md": b"main", "skills/1/x/logo.png": b"\x89", "skills/1/top.md": b"above",
        "skills/2/SKILL.md": b"secret",
    })
    assert (await skill_content.read_text("skills/1"))[0].text == "main"
    for name in ("logo.png", "../top.md", "top.md", "../../2/SKILL.md", "/SKILL.md", "x/skill.md", "", "skill.md/"):
        assert (await skill_content.read_text("skills/1", name))[0] is None, name
    assert stored.reads == ["skills/1/x/skill.md"]
    assert await skill_content.read_text("skills/3") == (None, [])


@pytest.mark.asyncio
async def test_long_files_are_shortened(stored):
    stored.files["s/SKILL.md"] = ("ữ" * (skill_content.MAX_CHARS + 5)).encode()
    found, _ = await skill_content.read_text("s")
    assert found.shortened and found.text == "ữ" * skill_content.MAX_CHARS


@pytest.mark.parametrize("text,expected", [
    (HEADER.format("Giá cước"), "Giá cước"),
    ("\ufeff" + HEADER.format("With a mark"), "With a mark"),
    (HEADER.format('"Price: list"').replace("\n", "\r\n"), "Price: list"),
    (HEADER.format(">\n  two\n  lines"), "two lines"),
    (HEADER.format("a: b: c"), ""), (HEADER.format("[1, 2]"), ""), (HEADER.format("!!python/name:os.system"), ""),
    ("# No header", ""), ("---\ndescription: never closed", ""), ("---\n- list\n---", ""), ("", ""),
])
def test_description(text, expected):
    assert skill_content.description_of(text) == expected


def test_long_descriptions_are_shortened():
    found = skill_content.description_of(HEADER.format("x" * 5000))
    assert len(found) == 601 and found.endswith("…")


@pytest.mark.asyncio
async def test_a_description_is_read_once_per_version(stored, monkeypatch):
    stored.files["s/SKILL.md"] = HEADER.format("One").encode()
    id_ = uuid.uuid4()
    for _ in range(2):
        assert await skill_content.description(id_, 1, "s") == "One"
    assert len(stored.reads) == 1
    await skill_content.description(id_, 2, "s")
    assert len(stored.reads) == 2
    # A failure is not remembered
    monkeypatch.setattr(storage_service, "list_objects", lambda *_, **__: 1 / 0)
    assert await skill_content.description(id_, 3, "s") == ""
    assert len(skill_content._descriptions) == 2
