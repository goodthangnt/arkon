"""
The first document of a department or workspace also creates its index and log page.

Runs without a DB.
"""

import uuid

import pytest

from app.services import wiki_service


class _FakeDb:
    def __init__(self):
        self.added = []

    async def execute(self, _statement):
        class Result:
            def all(self):
                return []
        return Result()

    def add(self, row):
        self.added.append(row)

    async def flush(self):
        pass


@pytest.mark.asyncio
@pytest.mark.parametrize("write,page_type", [
    (lambda db, scope: wiki_service.regenerate_index(db, **scope), "index"),
    (lambda db, scope: wiki_service.append_log(db, "entry", **scope), "log"),
])
async def test_reserved_page_is_created_in_a_new_scope(monkeypatch, write, page_type):
    async def no_page(*_, **__):
        return None

    monkeypatch.setattr(wiki_service, "get_page_by_slug", no_page)
    db = _FakeDb()
    scope = {"scope_type": "department", "scope_id": uuid.uuid4()}
    page = await write(db, scope)
    assert db.added == [page]
    assert page.page_type == page_type
    assert (page.scope_type, page.scope_id) == ("department", scope["scope_id"])
