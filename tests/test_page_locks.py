"""Documents that share pages lock them in the same order. Runs without a DB."""

import uuid
import zlib
from types import SimpleNamespace

import pytest

from app.services import wiki_service


class FakeSession:
    """Answers the hash query and records the locks in the order they are taken."""

    def __init__(self):
        self.locks = []

    async def execute(self, statement):
        params = list(statement.compile().params.values())
        if len(params) == 1 and isinstance(params[0], list):
            hashes = [zlib.crc32(name.encode()) for name in params[0]]
            return SimpleNamespace(scalars=lambda: SimpleNamespace(all=lambda: hashes))
        self.locks.append(params[0])


@pytest.mark.asyncio
async def test_lock_order_does_not_depend_on_the_document():
    a, b = uuid.uuid4(), uuid.uuid4()
    keys = [(slug, "department", dep) for dep in (a, b) for slug in ("x", "y", "z")]
    first, second = FakeSession(), FakeSession()
    await wiki_service.lock_pages(first, keys)
    await wiki_service.lock_pages(second, keys[::-1])
    assert first.locks == second.locks == sorted(first.locks)
    assert len(first.locks) == 6 + 2  # the pages and the index of both departments
