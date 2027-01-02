"""Files of a skill as an AI reads them.

Packages differ: an uploaded one keeps its own folder, an approved contribution is
stored without "content/". So the `SKILL.md` nearest to the top decides where a skill
begins, and all names are relative to its folder.

The caller decides who may read a skill; nothing here knows about rights.
"""

import asyncio
import os
import uuid
from collections import OrderedDict
from dataclasses import dataclass
from typing import Optional

import yaml
from loguru import logger

from app.services.storage_service import storage_service

MAIN_FILE = "SKILL.md"
MAX_CHARS = 50_000
_MAX_BYTES = MAX_CHARS * 4  # the longest UTF-8 form of that many characters
_MAX_DESCRIPTION = 600
_CACHED_DESCRIPTIONS = 500

TEXT_EXTENSIONS = {
    ".py", ".md", ".txt", ".json", ".yaml", ".yml", ".sh", ".js", ".ts", ".tsx",
    ".html", ".css", ".sql", ".env", ".cfg", ".ini", ".xml", ".csv", ".bat", ".ps1"
}


def is_text_file(filename: str) -> bool:
    _, ext = os.path.splitext(filename.lower())
    return ext in TEXT_EXTENSIONS


@dataclass(frozen=True)
class SkillText:
    text: str
    shortened: bool
    other_files: list[str]


def _files(storage_path: str) -> dict[str, str]:
    """{name within the skill: name in the storage}"""
    prefix = storage_path.rstrip("/") + "/"
    names = [o.object_name for o in storage_service.list_objects(prefix) if not o.object_name.endswith("/")]
    main = min(
        (n for n in names if n.rsplit("/", 1)[-1].lower() == MAIN_FILE.lower()),
        key=lambda n: (n.count("/"), n), default=None,
    )
    if main is None:
        return {n.removeprefix(prefix): n for n in sorted(names)}
    root = main.rsplit("/", 1)[0] + "/"
    return {MAIN_FILE: main, **{n.removeprefix(root): n for n in sorted(names) if n.startswith(root) and n != main}}


def _read(storage_path: str, name: str) -> tuple[Optional[SkillText], list[str]]:
    files = _files(storage_path)
    if name not in files or not is_text_file(name):
        return None, list(files)
    text = storage_service.download_file(files[name], length=_MAX_BYTES + 1).decode("utf-8", errors="ignore")
    return SkillText(text[:MAX_CHARS], len(text) > MAX_CHARS, [f for f in files if f != name]), list(files)


async def read_text(storage_path: str, name: str = MAIN_FILE) -> tuple[Optional[SkillText], list[str]]:
    """One text file, or None when the skill has no text file with exactly this name; and all its names."""
    return await asyncio.to_thread(_read, storage_path, name)


def description_of(text: str) -> str:
    """The description in the header of a SKILL.md, in one line. Empty without a valid header."""
    lines = text.lstrip("\ufeff").splitlines()
    if not lines or lines[0].strip() != "---":
        return ""
    end = next((i for i, line in enumerate(lines[1:200], 1) if line.strip() == "---"), None)
    if end is None:
        return ""
    try:
        header = yaml.safe_load("\n".join(lines[1:end]))
    except (yaml.YAMLError, ValueError, RecursionError):
        return ""
    found = header.get("description") if isinstance(header, dict) else None
    if not isinstance(found, str):
        return ""
    found = " ".join(found.split())
    return found if len(found) <= _MAX_DESCRIPTION else found[:_MAX_DESCRIPTION].rstrip() + "…"


_descriptions: OrderedDict[tuple[uuid.UUID, int, str], str] = OrderedDict()


async def description(skill_id: uuid.UUID, version: int, storage_path: str) -> str:
    """The description of one version. A version never changes, so it is read once."""
    key = (skill_id, version, storage_path)
    if key in _descriptions:
        _descriptions.move_to_end(key)
        return _descriptions[key]
    try:
        found, _ = await read_text(storage_path)
    except Exception as e:  # one unreadable package must not hide the other skills
        logger.warning(f"Could not read skill {skill_id}: {e}")
        return ""
    _descriptions[key] = description_of(found.text) if found else ""
    while len(_descriptions) > _CACHED_DESCRIPTIONS:
        _descriptions.popitem(last=False)
    return _descriptions[key]
