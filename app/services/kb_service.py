"""
Knowledge Base service — document ingestion via the LLM Wiki pipeline.

Pipeline: Upload → Extract text → Extract & caption images → Build outline →
Compile into wiki (LLM). No chunking, no per-chunk embeddings — embeddings now
live on WikiPage rows. Search is handled by app/services/wiki_service.py.

Provider-agnostic: uses ProviderRegistry to resolve embedding/LLM/vision
providers from app_config at runtime.
"""

import asyncio
import ipaddress
import socket
import tempfile
import uuid
from typing import Optional

import httpx
from loguru import logger
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.connection_check import safe_error
from app.ai.registry import ProviderRegistry
from app.ai.wiki_compiler import compile_source_into_wiki
from app.database.models import KnowledgeType, Source, SourceImage
from app.services.image_service import ImageInfo, extract_images
from app.services.source_outline import assemble_full_text, build_outline
from app.services.storage_service import storage_service

# Pages of a scanned file that are read at the same time
_OCR_CONCURRENCY = 4

# ---------------------------------------------------------------------------
# Ingestion pipeline
# ---------------------------------------------------------------------------

async def ingest_source(
    session: AsyncSession,
    source_id: uuid.UUID,
    file_data: Optional[bytes] = None,
    file_name: Optional[str] = None,
) -> Source:
    """
    Ingest a Source into the wiki:
      1. Upload original file to MinIO (if file)
      2. Extract text per page
      3. Extract images, caption with vision provider, inline captions
      4. Build heading-based outline → Source.outline_json
      5. Compile into wiki via LLM (creates/updates WikiPage rows)
    """
    source = await session.get(Source, source_id)
    if not source:
        raise ValueError(f"Source {source_id} not found")

    try:
        registry = ProviderRegistry(session)
        vision_provider = await registry.get_vision()

        source.status = "processing"
        await session.flush()

        # --- Step 1: Upload original file ---
        if file_data and file_name:
            minio_key = f"sources/{source_id}/original/{file_name}"
            storage_service.upload_file(
                object_name=minio_key,
                data=file_data,
                content_type=_guess_content_type(file_name),
            )
            source.minio_key = minio_key
            source.file_name = file_name
            source.file_size = len(file_data)

        # --- Step 2: Extract text per page ---
        if file_data and file_name:
            pages_data = await _extract_text_from_file(file_data, file_name, vision_provider=vision_provider)
        elif source.url:
            pages_data = await _extract_text_from_url(source.url)
        else:
            pages_data = []

        if not pages_data or not any((p.get("content") or "").strip() for p in pages_data):
            source.status = "error"
            source.error_message = "Could not extract text content from source"
            await session.flush()
            return source

        # --- Step 3: Extract & caption images, persist, inline markers ---
        images: list[ImageInfo] = []
        if file_data and file_name:
            images = extract_images(file_data, file_name, str(source_id))
            if vision_provider and images:
                for idx, img in enumerate(images, 1):
                    try:
                        if idx % 5 == 0 or idx == 1 or idx == len(images):
                            logger.info(f"Vision AI analyzing image {idx}/{len(images)}...")
                        img_bytes = storage_service.download_file(img.minio_key)
                        img.caption = await vision_provider.analyze_image(
                            img_bytes, img.content_type
                        )
                    except Exception as e:
                        logger.warning(f"Failed to analyze image {img.minio_key}: {e}")

            # Persist source_images rows so wiki content_md can reference by uuid.
            for img in images:
                row = SourceImage(
                    source_id=source_id,
                    minio_key=img.minio_key,
                    page_number=img.page_number,
                    image_index=img.image_index,
                    caption=img.caption,
                    content_type=img.content_type,
                    size_bytes=img.size_bytes,
                )
                session.add(row)
                await session.flush()  # populate row.id
                img.image_id = str(row.id)

        _inline_image_markers(pages_data, images)

        # --- Step 4: Build outline + assemble full_text ---
        source.outline_json = build_outline(pages_data)
        full_text, page_offsets = assemble_full_text(pages_data)
        source.full_text = full_text
        source.page_offsets = page_offsets

        # --- Step 5: Resolve KnowledgeType context ---
        kt_slug = kt_name = kt_desc = None
        if source.knowledge_type_id:
            kt = await session.get(KnowledgeType, source.knowledge_type_id)
            if kt:
                kt_slug = kt.slug
                kt_name = kt.name
                kt_desc = kt.description

        # --- Step 6: Compile into wiki ---
        result = await compile_source_into_wiki(
            session=session,
            source=source,
            full_text=full_text,
            knowledge_type_slug=kt_slug,
            knowledge_type_name=kt_name,
            knowledge_type_description=kt_desc,
        )

        source.status = "ready"
        source.error_message = None
        source.auto_recover_count = 0
        await session.flush()
        logger.success(
            f"Source {source_id} ingested into wiki: "
            f"+{result['pages_created']} pages, ~{result['pages_updated']} updated"
        )
        return source

    except Exception as e:
        logger.error(f"Ingestion failed for source {source_id}: {safe_error(e)}")
        source.status = "error"
        source.error_message = safe_error(e)[:500]
        await session.flush()
        raise


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

def _guess_content_type(file_name: str) -> str:
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    return {
        "pdf": "application/pdf",
        "docx": "application/vnd.openxmlformats-officedocument.wordprocessingml.document",
        "doc": "application/msword",
        "txt": "text/plain",
        "md": "text/markdown",
        "csv": "text/csv",
        "xlsx": "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet",
        "png": "image/png",
        "jpg": "image/jpeg",
        "jpeg": "image/jpeg",
        "gif": "image/gif",
        "webp": "image/webp",
    }.get(ext, "application/octet-stream")


def _sanitize_caption_for_alt(caption: str) -> str:
    """Make a caption safe to use inside markdown image alt text."""
    # Strip newlines + characters that would break `![alt](url)` parsing.
    cleaned = caption.replace("\n", " ").replace("\r", " ")
    cleaned = cleaned.replace("[", "(").replace("]", ")")
    return cleaned.strip()


def _inline_image_markers(pages_data: list[dict], images: list[ImageInfo]) -> None:
    """Inject markdown image markers into per-page text.

    Each image becomes `![caption](image://<uuid>)` appended at the end of the
    page it came from. The wiki compiler is instructed to preserve these
    markers in the most contextually-relevant wiki page, drop irrelevant ones,
    and never invent UUIDs. Mutates pages_data in place.
    """
    if not images:
        return

    by_page: dict[int, list[str]] = {}
    for img in images:
        if not img.image_id:
            continue
        alt = _sanitize_caption_for_alt(img.caption or "")
        marker = f"![{alt}](image://{img.image_id})"
        page_num = img.page_number or 1
        by_page.setdefault(page_num, []).append(marker)

    if not by_page:
        return

    for page in pages_data:
        pnum = page.get("page_number") or 1
        markers = by_page.get(pnum)
        if not markers:
            continue
        joined = "\n\n".join(markers)
        page["content"] = (page.get("content") or "") + f"\n\n{joined}\n"


async def _extract_text_from_file(
    file_data: bytes,
    file_name: str,
    vision_provider=None,
) -> list[dict]:
    """Extract text from a binary file, returning per-page records.

    When ``vision_provider`` is supplied (a VisionProvider instance) and a PDF
    page yields no text via PyMuPDF's native extraction, the page is rendered
    to an image and sent to the vision model for OCR.  This handles scanned /
    image-only PDFs that previously produced empty text → MAP phase failure.
    """
    ext = file_name.rsplit(".", 1)[-1].lower() if "." in file_name else ""
    pages_data: list[dict] = []

    if ext == "pdf":
        import fitz
        doc = fitz.open(stream=file_data, filetype="pdf")
        empty_pages: list[tuple[int, int]] = []  # (index, page_number)

        for i, page in enumerate(doc):  # type: ignore[arg-type]
            text = (page.get_text() or "").strip()
            pages_data.append({"content": text, "page_number": i + 1})
            if not text:
                empty_pages.append((i, i + 1))

        # --- Gemini Vision OCR fallback for empty pages ---
        if empty_pages and vision_provider:
            logger.info(
                f"OCR fallback: {len(empty_pages)}/{len(pages_data)} empty pages "
                f"in '{file_name}', using vision provider"
            )
            ocr_prompt = (
                "Extract ALL text from this document page exactly as written. "
                "Preserve the original layout, headings, tables, and formatting "
                "as closely as possible using markdown. If the page contains a "
                "table, reproduce it as a markdown table. If there is no text "
                "at all, respond with an empty string."
            )
            semaphore = asyncio.Semaphore(_OCR_CONCURRENCY)

            async def _read_page(idx: int, page_num: int) -> None:
                async with semaphore:
                    try:
                        # Render at 2x for better OCR quality, and only when it is this
                        # page's turn, so that few page images are in memory at once
                        pix = doc[idx].get_pixmap(matrix=fitz.Matrix(2, 2))
                        ocr_text = await vision_provider.analyze_image(
                            pix.tobytes("png"), mime_type="image/png", prompt=ocr_prompt,
                        )
                        if ocr_text and ocr_text.strip():
                            pages_data[idx]["content"] = ocr_text.strip()
                            logger.debug(f"OCR page {page_num}: {len(ocr_text)} chars")
                    except Exception as e:
                        logger.warning(f"OCR failed for page {page_num} of '{file_name}': {e}")

            await asyncio.gather(*(_read_page(idx, num) for idx, num in empty_pages))

        doc.close()
        return pages_data

    # --- Excel / Spreadsheet extraction ---
    if ext in ("xlsx", "xls", "csv"):
        try:
            import io
            import pandas as pd

            pages_data = []
            if ext == "csv":
                df = pd.read_csv(io.BytesIO(file_data))
                md = df.to_markdown(index=False)
                pages_data.append({"content": md or "", "page_number": 1})
            else:
                # Read all sheets
                xls = pd.ExcelFile(io.BytesIO(file_data))
                for sheet_idx, sheet_name in enumerate(xls.sheet_names):
                    try:
                        df = pd.read_excel(xls, sheet_name=sheet_name)
                        if df.empty:
                            continue
                        header = f"## Sheet: {sheet_name}\n\n"
                        md = df.to_markdown(index=False)
                        pages_data.append({
                            "content": header + (md or ""),
                            "page_number": sheet_idx + 1,
                        })
                    except Exception as e:
                        logger.warning(f"Failed to read sheet '{sheet_name}': {e}")
            if pages_data:
                return pages_data
            # Fall through if all sheets empty
        except Exception as e:
            logger.warning(f"Spreadsheet extraction failed for '{file_name}': {e}")
            # Fall through to content_core

    if ext == "docx":
        import io

        import mammoth
        try:
            result = mammoth.extract_raw_text(io.BytesIO(file_data))
            return [{"content": result.value or "", "page_number": 1}]
        except Exception:
            pass  # fall through to content_core

    if ext in ("txt", "md"):
        return [{"content": file_data.decode("utf-8", errors="ignore"), "page_number": 1}]

    # Other formats (doc, xlsx, pptx, ...): write to a temp file and let
    # content-core extract via file path. Passing raw bytes as "content"
    # doesn't work for binary formats — content-core expects a string there.
    import os
    import tempfile

    try:
        from content_core.content.extraction import extract_content
        suffix = f".{ext}" if ext else ""
        with tempfile.NamedTemporaryFile(suffix=suffix, delete=False) as tmp:
            tmp.write(file_data)
            tmp_path = tmp.name
        try:
            result = await extract_content({
                "file_path": tmp_path,
                "output_format": "markdown",
            })
            return [{"content": result.content or "", "page_number": 1}]
        finally:
            os.unlink(tmp_path)
    except Exception as e:
        logger.warning(f"content-core extraction failed for .{ext}: {e}")
        # Binary formats must not be decoded as UTF-8 — that produces garbage
        # with null bytes that PostgreSQL rejects. Return empty so the caller
        # can surface a clear "no text content" error instead of crashing.
        return [{"content": "", "page_number": 1}]





# Office types content-core can read, by the suffix it expects.
_FILE_SUFFIXES = {
    "application/pdf": ".pdf",
    "application/vnd.openxmlformats-officedocument.wordprocessingml.document": ".docx",
    "application/vnd.openxmlformats-officedocument.spreadsheetml.sheet": ".xlsx",
    "application/vnd.openxmlformats-officedocument.presentationml.presentation": ".pptx",
}
_MAX_URL_BYTES = 50 * 1024 * 1024


async def _public_ipv4(host: str, port: int) -> str:
    """Resolve a host and refuse it if any of its addresses is not public."""
    infos = await asyncio.to_thread(socket.getaddrinfo, host, port, 0, socket.SOCK_STREAM)
    addresses = [ipaddress.ip_address(i[4][0].split("%")[0]) for i in infos]
    if any(not a.is_global or a.is_multicast for a in addresses):
        raise ValueError("URLs pointing to internal addresses are not allowed")
    for a in addresses:
        if a.version == 4:
            return str(a)
    raise ValueError(f"{host} has no IPv4 address")


class _PublicOnlyTransport(httpx.AsyncBaseTransport):
    """Connects to the exact address that was checked, on every redirect hop.

    Checking the name and letting the client resolve it again would allow the
    name to point somewhere internal the second time.
    """

    def __init__(self) -> None:
        self._inner = httpx.AsyncHTTPTransport(limits=httpx.Limits(max_keepalive_connections=0))

    async def handle_async_request(self, request: httpx.Request) -> httpx.Response:
        host = request.url.host
        port = request.url.port or (443 if request.url.scheme == "https" else 80)
        address = await _public_ipv4(host, port)
        # The Host header is already set; SNI keeps certificate checks on the name
        return await self._inner.handle_async_request(httpx.Request(
            request.method,
            request.url.copy_with(host=address),
            headers=request.headers,
            stream=request.stream,
            extensions={**request.extensions, "sni_hostname": host},
        ))

    async def aclose(self) -> None:
        await self._inner.aclose()


async def _extract_text_from_url(url: str) -> list[dict]:
    """Extract text from a public URL — markdown output preferred.

    The page is fetched here rather than by content-core, which neither checks
    addresses nor keeps the URL private (it tries a third-party reader first).
    """
    body = bytearray()
    async with httpx.AsyncClient(
        transport=_PublicOnlyTransport(),
        follow_redirects=True,
        timeout=30,
        trust_env=False,
        # Some sites refuse the default client name
        headers={"User-Agent": "Mozilla/5.0 (compatible; Arkon/0.1)"},
    ) as client, client.stream("GET", url) as resp:
        resp.raise_for_status()
        content_type = resp.headers.get("content-type", "").split(";")[0].strip().lower()
        async for chunk in resp.aiter_bytes():
            body += chunk
            if len(body) > _MAX_URL_BYTES:
                raise ValueError("The page is larger than 50 MB")
        encoding = resp.encoding or "utf-8"

    suffix = _FILE_SUFFIXES.get(content_type)
    is_markup = content_type in ("", "text/html", "application/xhtml+xml")
    if not suffix and not is_markup and not content_type.startswith("text/"):
        raise ValueError(f"Unsupported content type: {content_type}")

    text = "" if suffix else body.decode(encoding, errors="replace")
    if not suffix and not is_markup:
        return [{"content": text, "page_number": 1}]

    try:
        from content_core.content.extraction import extract_content
        if suffix:
            with tempfile.NamedTemporaryFile(suffix=suffix) as tmp:
                tmp.write(body)
                tmp.flush()
                result = await extract_content({"file_path": tmp.name, "output_format": "markdown"})
        else:
            result = await extract_content({"content": text, "output_format": "markdown"})
        return [{"content": result.content or "", "page_number": 1}]
    except Exception as e:
        logger.warning(f"URL extraction failed for {url}: {e}")
        return [{"content": text, "page_number": 1}]
