"""
AI pre-review runner — orchestrates L1-L4 checks and produces a single JSON
verdict written to wiki_page_drafts.ai_check_results.

JSON shape:
{
  "version": 2,
  "summary": {"pass": int, "warn": int, "fail": int, "skipped": int},
  "checks": [
    {
      "id": str,            # stable identifier e.g. "pii.email"
      "layer": "L1"|"L2"|"L3"|"L4",
      "severity": "block"|"warn",
      "status": "pass"|"warn"|"fail"|"skipped",
      "message": str|null,
      "matches": list,       # list of strings or {slug, score, ...}
      ...layer-specific fields
    },
    ...
  ]
}

Permissive mode: nothing in this module blocks submission. Even a "fail"
status only annotates the draft so the human reviewer sees the flag.
"""

import uuid
from dataclasses import dataclass, field
from datetime import datetime, timezone
from typing import Optional

from loguru import logger
from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai.connection_check import is_provider_error, safe_error
from app.database.models import WikiPage, WikiPageDraft, WikiPageRevision
from app.services import wiki_service
from app.services.access import UNTYPED, draft_target, types_within
from app.services.wiki_links import PREFIX

# Results without this version were made by comparing with pages of every type.
# They may name pages that a reviewer has no right for.
RESULT_VERSION = 2


@dataclass
class CheckResult:
    id: str
    layer: str
    severity: str
    status: str
    message: Optional[str] = None
    matches: list = field(default_factory=list)
    extra: dict = field(default_factory=dict)

    def to_dict(self) -> dict:
        d = {
            "id": self.id,
            "layer": self.layer,
            "severity": self.severity,
            "status": self.status,
            "message": self.message,
            "matches": self.matches,
        }
        d.update(self.extra)
        return d


AiReviewResults = dict  # the JSONB shape documented above


def _summarise(checks: list[dict]) -> dict:
    counts = {"pass": 0, "warn": 0, "fail": 0, "skipped": 0}
    for c in checks:
        status = c.get("status", "pass")
        if status in counts:
            counts[status] += 1
    return counts


def _build(checks: list[dict]) -> AiReviewResults:
    return {
        "version": RESULT_VERSION,
        "summary": _summarise(checks),
        "checks": checks,
    }


async def _for_review(db: AsyncSession, draft: WikiPageDraft, page: Optional[WikiPage], condition) -> tuple[str, set[str]]:
    """The draft text to check, and the linked slugs that exist.

    Links that were on the page already and lead to a page of another knowledge
    type are replaced by a marker. The results are shown to people who may not
    know about that page.
    """
    targets = wiki_service.extract_wikilinks(draft.content_md)
    existing = set((await db.execute(
        select(WikiPage.slug).where(WikiPage.slug.in_(targets), condition)
    )).scalars())
    if page is None:
        return draft.content_md, existing
    stored = (await db.execute(
        select(WikiPageRevision.content_md).where(WikiPageRevision.page_id == page.id)
    )).scalars().all()
    known = {slug for text in [page.content_md, *stored] for slug in wiki_service.extract_wikilinks(text or "")}
    text = wiki_service.WIKILINK_RE.sub(
        lambda m: f"[[{PREFIX}link]]" if m[1].strip() in known - existing else m[0], draft.content_md,
    )
    return text, existing


# ---------------------------------------------------------------------------
# Async entrypoint — invoked by the arq worker. Loads the draft, runs L3+L4,
# merges results with whatever L1+L2 stored already, writes back.
# ---------------------------------------------------------------------------

async def run_async_checks(draft_id: str, expected_round: Optional[int] = None) -> None:
    """Worker entry. Self-contained — opens its own session.

    Runs ALL four layers (L1 regex, L2 structural, L3 semantic, L4 LLM). The
    submit path no longer runs anything synchronously, so this is the only
    place AI checks execute.

    `expected_round` is the draft's `revision_round` at enqueue time. If the
    draft has been resubmitted by the time we finish (round bumped), we drop
    our stale verdict — a newer job is already queued for the new content.
    """
    from app.database import async_session_factory
    from app.services.ai_review import (
        llm_checks,
        regex_checks,
        semantic_checks,
        structural_checks,
    )

    try:
        did = uuid.UUID(draft_id)
    except (ValueError, TypeError):
        logger.warning(f"ai_pre_review_draft: invalid draft id {draft_id!r}")
        return

    async with async_session_factory() as db:
        draft = await db.get(WikiPageDraft, did)
        if draft is None:
            logger.info(f"ai_pre_review_draft: draft {did} not found (deleted?)")
            return
        # Don't re-run on terminal states — by the time we got picked up
        # the draft may have been approved/withdrawn.
        if draft.status not in ("pending",):
            logger.info(f"ai_pre_review_draft: draft {did} status={draft.status}, skipping")
            return

        draft.ai_check_status = "running"
        await db.commit()

        page = await db.get(WikiPage, draft.page_id) if draft.page_id else None
        self_slug = page.slug if page else (draft.suggested_metadata or {}).get("slug")
        scope_type, scope_id, types = draft_target(draft, page)
        condition = and_(
            WikiPage.scope_type == scope_type,
            WikiPage.scope_id.is_not_distinct_from(scope_id),
            types_within(types or [UNTYPED]),
        )
        content_md, existing = await _for_review(db, draft, page, condition)
        title = page.title if page else (draft.suggested_metadata or {}).get("title", "")
        page_type = page.page_type if page else (
            (draft.suggested_metadata or {}).get("page_type") or "concept"
        )

        new_checks: list[dict] = []
        # L1 + L2 — cheap, always succeed. Run them first so even if L3/L4
        # crashes the draft still has regex/structural verdicts attached.
        try:
            new_checks.extend(regex_checks.run(content_md))
            new_checks.extend(structural_checks.run(content_md, self_slug, existing))
        except Exception as e:
            logger.opt(exception=not is_provider_error(e)).error(f"ai_pre_review_draft: L1/L2 failure: {safe_error(e)}")
            new_checks.append({
                "id": "runner.l12_error",
                "layer": "L2",
                "severity": "warn",
                "status": "skipped",
                "message": f"L1/L2 checks crashed: {safe_error(e)}",
                "matches": [],
            })

        try:
            new_checks.extend(await semantic_checks.run(
                db, content_md=content_md,
                self_page_id=draft.page_id,
                condition=condition,
                draft_kind=draft.draft_kind or "edit",
            ))
            new_checks.extend(await llm_checks.run(
                db, content_md=content_md, title=title, page_type=page_type,
            ))
        except Exception as e:
            logger.opt(exception=not is_provider_error(e)).error(f"ai_pre_review_draft: unexpected failure: {safe_error(e)}")
            new_checks.append({
                "id": "runner.error",
                "layer": "L4",
                "severity": "warn",
                "status": "skipped",
                "message": f"AI review crashed: {safe_error(e)}",
                "matches": [],
            })

        # Resubmit race guard: if the author resubmitted while we were running,
        # `revision_round` will have bumped. Our verdict is for OLD content, so
        # drop it — a newer job is already queued for the new content.
        if expected_round is not None:
            await db.refresh(draft, ["revision_round", "status"])
            current_round = int(draft.revision_round or 0)
            if current_round != expected_round:
                logger.info(
                    f"ai_pre_review_draft: draft={did} round changed "
                    f"({expected_round} → {current_round}), dropping stale verdict"
                )
                return
            if draft.status != "pending":
                logger.info(
                    f"ai_pre_review_draft: draft={did} no longer pending "
                    f"(status={draft.status}), dropping verdict"
                )
                return

        # Worker is now the sole writer of ai_check_results — replace, don't merge.
        results = _build(new_checks)
        draft.ai_check_results = results
        summary = results["summary"]
        if summary["fail"] > 0:
            draft.ai_check_status = "failed"
        elif summary["warn"] > 0:
            draft.ai_check_status = "warned"
        else:
            draft.ai_check_status = "passed"
        draft.ai_checked_at = datetime.now(timezone.utc)
        await db.commit()
        logger.info(
            f"ai_pre_review_draft: draft={did} → {draft.ai_check_status} "
            f"({summary['pass']} pass / {summary['warn']} warn / {summary['fail']} fail)"
        )
