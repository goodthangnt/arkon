"""Order of document jobs in the arq queue.

arq runs the job with the oldest queue time first. In a large batch, the last steps
of the first documents would therefore wait until every other file has been read.
Later steps are queued as if they had been added earlier, so documents get finished
one after another and an approved plan does not wait behind new files.
"""

from datetime import datetime, timedelta, timezone
from typing import Optional

# Days ahead of new files. arq shortens a job's lifetime by the same amount, so these
# must stay far below ARQ_JOB_TTL_MS.
_DAYS_AHEAD = {
    "caption_images_task": 1,
    "ingest_map_reduce_task": 2,
    "regenerate_plan_task": 3,
    "ingest_refine_task": 4,
}


def queue_time(task: str) -> Optional[datetime]:
    """Value for `_defer_until` in `enqueue_job`; None keeps the normal order."""
    days = _DAYS_AHEAD.get(task)
    return datetime.now(timezone.utc) - timedelta(days=days) if days else None


def resume_time(task: str, after: datetime) -> datetime:
    """When to run a job again that has to wait until `after`; later steps go first."""
    return after + timedelta(seconds=30 - _DAYS_AHEAD.get(task, 0))
