"""
Ingesting a document again must replace the images of the earlier attempt: they are
unique per document, so adding them a second time fails.

Runs without a DB, Redis or MinIO.
"""

import uuid
from contextlib import asynccontextmanager
from types import SimpleNamespace

import pytest
from sqlalchemy.sql.dml import Delete

import app.database
from app import worker
from app.database.models import Source, SourceImage
from app.services import image_service, kb_service
from app.services.storage_service import storage_service


class _FakeDb:
    def __init__(self, source):
        self.source = source
        self.images = []

    async def get(self, *_):
        return self.source

    async def execute(self, statement):
        assert isinstance(statement, Delete) and statement.table.name == "source_images"
        assert list(statement.compile().params.values()) == [self.source.id]
        self.images = []

    def add(self, row):
        assert isinstance(row, SourceImage)
        taken = {(i.source_id, i.image_index) for i in self.images}
        assert (row.source_id, row.image_index) not in taken, "unique constraint"
        row.id = uuid.uuid4()
        self.images.append(row)

    async def flush(self):
        pass

    async def commit(self):
        pass


@pytest.mark.asyncio
async def test_second_ingestion_replaces_the_images(monkeypatch):
    source = Source(id=uuid.uuid4(), file_name="a.docx", minio_key="k", status="pending")
    db = _FakeDb(source)

    @asynccontextmanager
    async def session():
        yield db

    async def pages(*_, **__):
        return [{"content": "Hello", "page_number": 1}]

    async def nothing(*_):
        pass

    async def enqueue(*_, **__):
        return "job"

    def images(*_):
        return [
            image_service.ImageInfo(
                minio_key=f"k{i}", page_number=1, image_index=i,
                content_type="image/png", size_bytes=1,
            )
            for i in range(2)
        ]

    monkeypatch.setattr(app.database, "async_session_factory", session)
    monkeypatch.setattr(kb_service, "_extract_text_from_file", pages)
    monkeypatch.setattr(image_service, "extract_images", images)
    monkeypatch.setattr(storage_service, "download_file", lambda _key: b"")
    monkeypatch.setattr(worker, "ProgressTracker", lambda _id: SimpleNamespace(update=nothing))
    monkeypatch.setattr(worker, "enqueue_post_extraction_pipeline", enqueue)

    for _ in range(2):
        result = await worker.ingest_file_task({}, str(source.id))
        assert result["images"] == len(db.images) == 2
        assert all(f"image://{row.id}" in source.full_text for row in db.images)
