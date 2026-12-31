"""Links to the original files name the encoding of texts. Runs without MinIO."""

from urllib.parse import parse_qs, urlsplit

import pytest
from minio import Minio

from app.services.storage_service import StorageService


@pytest.mark.parametrize("name,expected", [
    ("sources/1/original/quy-dinh.md", "text/plain; charset=utf-8"),
    ("sources/1/original/GHI-CHU.TXT", "text/plain; charset=utf-8"),
    ("sources/1/original/bang.csv", "text/csv; charset=utf-8"),
    ("sources/1/original/trang.html", None),
    ("sources/1/original/van-ban.pdf", None),
])
def test_links_to_texts_name_their_encoding(name, expected):
    storage = StorageService()
    storage._presign_client = Minio("files.example", "access", "secret-key", region="us-east-1")
    query = parse_qs(urlsplit(storage.get_presigned_url(name)).query)
    assert query.get("response-content-type") == ([expected] if expected else None)
