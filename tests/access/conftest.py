"""
These tests need a real Postgres, because half of every access rule is SQL.
`TEST_DATABASE_URL` must point to a throwaway database with the newest schema.
"""

import os
from types import SimpleNamespace

import pytest
import pytest_asyncio

HAS_DB = bool(os.environ.get("TEST_DATABASE_URL"))

if not HAS_DB and os.environ.get("REQUIRE_DB_TESTS") == "1":
    raise pytest.UsageError("REQUIRE_DB_TESTS is set, but TEST_DATABASE_URL is not")
if HAS_DB and os.environ.get("DATABASE_URL") != os.environ["TEST_DATABASE_URL"]:
    raise pytest.UsageError("DATABASE_URL must be the throwaway database as well")


def pytest_collection_modifyitems(items):
    here = os.path.dirname(__file__)
    for item in items:
        if str(item.path).startswith(here) and not HAS_DB:
            item.add_marker(pytest.mark.skip(reason="needs TEST_DATABASE_URL"))


@pytest_asyncio.fixture(loop_scope="session")
async def world(monkeypatch):
    """A fresh set of objects in the database. Only the network is replaced."""
    from app import worker
    from app.ai.registry import ProviderRegistry
    from app.mcp import logging as mcp_logging
    from app.routers import sources
    from app.services import skill_service
    from app.services.storage_service import storage_service
    from tests.access.world import VECTOR, build

    w = await build()

    async def enqueue_job(name, *args, **_):
        w.jobs.append((name, *args))
        return SimpleNamespace(job_id=f"job-{len(w.jobs)}")

    async def pool():
        return SimpleNamespace(enqueue_job=enqueue_job)

    async def embed(_text):
        return VECTOR

    async def get_embedding(*_, **__):
        return SimpleNamespace(embed=embed)

    async def nothing(*_, **__):
        pass

    def list_objects(_bucket, prefix="", **_):
        return [SimpleNamespace(object_name=f"{prefix}SKILL.md", size=1, etag="x", is_dir=False, last_modified=None)]

    monkeypatch.setattr(worker, "get_arq_pool", pool)
    monkeypatch.setattr(sources, "get_arq_pool", pool)
    monkeypatch.setattr(skill_service, "get_arq_pool", pool)
    monkeypatch.setattr(ProviderRegistry, "get_embedding", get_embedding)
    monkeypatch.setattr(mcp_logging, "_persist_log", nothing)
    monkeypatch.setattr("fastmcp.server.dependencies.get_http_request", lambda: w.request)
    monkeypatch.setattr(storage_service, "get_presigned_url", lambda key, **_: f"https://files.example/{key}")
    monkeypatch.setattr(storage_service, "download_file", lambda key, **_: f"File {key}".encode())
    monkeypatch.setattr(storage_service, "upload_file", lambda *_, **__: None)
    monkeypatch.setattr(storage_service, "upload_stream_async", nothing)
    monkeypatch.setattr(storage_service, "delete_prefix", lambda *_: None)
    monkeypatch.setattr(storage_service, "delete_object", lambda *_: None)
    monkeypatch.setattr(storage_service, "copy_prefix", lambda *_: None)
    monkeypatch.setattr(storage_service, "calculate_prefix_hash", lambda prefix: f"{hash(prefix):064x}"[-64:])
    monkeypatch.setattr(storage_service, "list_objects", lambda prefix, **_: list_objects(None, prefix))
    monkeypatch.setattr(storage_service, "_client", SimpleNamespace(list_objects=list_objects), raising=False)
    return w
