"""
AI pre-review — permissive layer that annotates wiki drafts before human review.

Public entry points:
    run_async_checks(draft_id)   -> None  (L1 + L2 + L3 + L4; called from arq worker)

The output JSON shape is documented in `runner.py`.
"""

from app.services.ai_review.runner import run_async_checks  # noqa: F401
