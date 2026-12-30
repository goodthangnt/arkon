"""
A large batch must not hold back documents that are almost finished, and long scans
must be read fast enough. These run without a DB, Redis or a vision model.
"""

import ast
import asyncio
from datetime import datetime, timezone
from pathlib import Path

import fitz
import pytest

from app import worker
from app.services import kb_service
from app.utils.job_priority import queue_time


def test_later_steps_go_first():
    order = [
        "ingest_refine_task", "regenerate_plan_task", "ingest_map_reduce_task", "caption_images_task",
    ]
    times = [queue_time(task) for task in order]
    assert times == sorted(times)
    assert times[-1] < datetime.now(timezone.utc)
    assert queue_time("ingest_file_task") is None


def test_queued_jobs_keep_most_of_their_lifetime():
    """arq subtracts the time that a job is queued in the past from its lifetime."""
    lost = datetime.now(timezone.utc) - queue_time("ingest_refine_task")
    assert lost.total_seconds() * 1000 < worker.ARQ_JOB_TTL_MS / 2


def test_every_later_step_is_queued_with_its_priority():
    root = Path(worker.__file__).parent
    calls = 0
    for name in ("worker.py", "routers/sources.py", "ai/mrp/pipeline.py"):
        for node in ast.walk(ast.parse((root / name).read_text(encoding="utf-8"))):
            if not (isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "enqueue_job"):
                continue
            if isinstance(node.args[0], ast.Constant) and queue_time(node.args[0].value) is None:
                continue
            calls += 1
            assert "_defer_until" in [k.arg for k in node.keywords], f"{name}:{node.lineno}"
    assert calls == 7


@pytest.mark.asyncio
async def test_scanned_pages_are_read_in_parallel_and_stay_in_order():
    doc = fitz.open()
    for i in range(10):
        page = doc.new_page(width=100 + i, height=100)
        if i == 3:
            page.insert_text((10, 50), "typed")
    active = peak = 0

    class Vision:
        async def analyze_image(self, data, mime_type, prompt):
            nonlocal active, peak
            active += 1
            peak = max(peak, active)
            width = fitz.Pixmap(data).width // 2 - 100
            # Later pages answer first
            await asyncio.sleep((10 - width) / 200)
            active -= 1
            if width == 5:
                raise RuntimeError("unreadable")
            return f"page {width}"

    pages = await kb_service._extract_text_from_file(doc.tobytes(), "scan.pdf", Vision())
    expected = [f"page {i}" for i in range(10)]
    expected[3], expected[5] = "typed", ""
    assert [p["content"] for p in pages] == expected
    assert peak == kb_service._OCR_CONCURRENCY
