"""
MRP Pipeline orchestrator.

Two entry points:
  run_mrp_pipeline()     — Phase 0-2 (MAP + REDUCE). Ends at plan_review status.
                           If mrp_auto_approve_plan=True, immediately enqueues
                           ingest_refine_task; otherwise waits for human approval.

  run_refine_pipeline()  — Phase 3-5 (REFINE + VERIFY + COMMIT).
                           Called from ingest_refine_task after plan is approved.

Phase 5 (COMMIT) is implemented inline here. It reuses existing wiki_service
functions (apply_create / apply_update) and embedding_storage utilities.
"""

import asyncio
import uuid
from dataclasses import replace
from typing import Optional

from loguru import logger
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.ai import quota
from app.ai.connection_check import safe_error
from app.ai.mrp.mapper import run_map_phase
from app.ai.mrp.reducer import run_reduce_phase
from app.ai.mrp.verifier import run_verify_phase
from app.ai.mrp.writer import PageWriteResult, run_refine_phase
from app.services.wiki_service import lock_pages
from app.utils.job_priority import queue_time
from app.utils.progress import ProgressTracker

MAX_MERGE_CONCURRENCY = 4   # merges of one document at a time
MERGE_ROUNDS = 5            # after that, merge with the pages locked

MAX_SLUG = 300              # length of the column

PageKey = tuple[str, str, Optional[uuid.UUID]]  # slug in the plan, scope type, scope id


async def _resolve_wiki_scopes(session: AsyncSession, source) -> list[tuple[str, Optional[uuid.UUID]]]:
    """Return the list of (scope_type, scope_id) tuples to commit wiki pages into.

    Project scope takes priority. If source has department assignments, one scope
    per department. Falls back to global.

    Reads scope_type / scope_id fresh from DB rather than from the in-memory
    `source` object: PATCH /sources/{id} may have changed scope while the
    worker held a stale copy (session uses expire_on_commit=False). Mixing
    in-memory scope with DB-read departments would commit wiki pages to the
    wrong scope and could leak visibility.
    """
    from app.database.models import Source as SourceModel
    from app.database.models import SourceDepartment

    row = (await session.execute(
        select(SourceModel.scope_type, SourceModel.scope_id).where(SourceModel.id == source.id)
    )).one_or_none()
    if row is None:
        return [("global", None)]
    scope_type, scope_id = row
    if scope_type == "project":
        return [("project", scope_id)]
    rows = (await session.execute(
        select(SourceDepartment.department_id).where(SourceDepartment.source_id == source.id)
    )).all()
    dept_ids = [r[0] for r in rows]
    if dept_ids:
        return [("department", did) for did in dept_ids]
    return [("global", None)]


# ---------------------------------------------------------------------------
# Phase 5 — COMMIT
# ---------------------------------------------------------------------------

async def _read_pages(session: AsyncSession, slugs: set[str], scopes: list, refresh: bool = False) -> dict:
    """Return {(slug, scope type, scope id): page} of the pages that exist.

    With `refresh`, also bring the pages that this session loaded earlier up to
    date, together with the index and the log of each scope.
    """
    from app.database.models import WikiPage
    from app.services import wiki_service

    reserved = (wiki_service.INDEX_SLUG, wiki_service.LOG_SLUG) if refresh else ()
    pages = (await session.execute(
        select(WikiPage)
        .where(WikiPage.slug.in_([*slugs, *reserved]))
        .execution_options(populate_existing=True)
    )).scalars().all()
    wanted = set(scopes)
    return {
        (p.slug, p.scope_type, p.scope_id): p for p in pages
        if (p.scope_type, p.scope_id) in wanted and p.slug in slugs
    }


def _slug_choices(slug: str, type_slug: Optional[str]) -> list[str]:
    """The slug itself, then the same slug with the knowledge type of the document."""
    suffix = f"--{type_slug or 'untyped'}"
    base = slug[:MAX_SLUG - len(suffix) - 3] + suffix
    return [slug, base, *(f"{base}-{n}" for n in range(2, 10))]


def _choose_slugs(drafts, scope, pages: dict, type_slug: Optional[str]) -> dict[str, str]:
    """{slug in the plan: slug to write} for one scope.

    A document is never merged into a page of another knowledge type: readers of
    that page would lose it, and readers of the new type would get text they have
    no right for. It gets a page of its own with the type in the name.
    """
    from app.services import wiki_service

    chosen: dict[str, str] = {}
    for slug in drafts:
        free = None
        for choice in _slug_choices(slug, type_slug):
            if choice in chosen.values():
                continue
            page = pages.get((choice, *scope))
            if page is None:
                free = free or choice
            elif wiki_service.fits(page.knowledge_type_slugs, type_slug):
                chosen[slug] = choice
                break
        else:
            if free is None:
                raise ValueError(f"No free name is left for the wiki page '{slug}'")
            chosen[slug] = free
    return chosen


def _follow_renames(text: str, chosen: dict[str, str]) -> str:
    """Point the links between pages of one document to the names that were chosen."""
    from app.services.wiki_service import WIKILINK_RE

    def replace_link(match):
        slug = match[1].strip()
        new = chosen.get(slug, slug)
        return match[0] if new == slug else match[0].replace(match[1], new, 1)

    return WIKILINK_RE.sub(replace_link, text)


async def run_commit_phase(
    session: AsyncSession,
    source,
    page_results: list[PageWriteResult],
    plan,
    embedding_provider,
    embedding_spec,
    kt_slug: Optional[str],
    tracker: ProgressTracker,
) -> dict:
    """
    Write all pages to the DB atomically and update embeddings.

    Merging with existing pages takes the AI minutes, so it is done before any
    page is locked. The pages are then locked and written in one short
    transaction. A page that another document changed in the meantime is merged
    again. Any failure rolls back the whole document: no page is left out.
    """
    from app.ai.mrp.merger import has_content_of_others, keep_both, merge_page_content
    from app.ai.registry import ProviderRegistry
    from app.database.models import Source
    from app.services import wiki_service
    from app.services.embedding_storage import (
        compute_content_hash,
        embedding_input_text,
        upsert_page_embedding,
    )

    wiki_scopes = await _resolve_wiki_scopes(session, source)

    total_created = 0
    total_updated = 0

    merge_llm = None
    try:
        merge_llm = await ProviderRegistry(session).get_llm()
    except Exception as exc:
        logger.warning(f"MRP COMMIT: could not load LLM for merge: {safe_error(exc)}")

    drafts: dict[str, PageWriteResult] = {}
    for pr in page_results:
        if pr.slug in drafts:
            pr = replace(pr, content_md=keep_both(drafts[pr.slug].content_md, pr.content_md))
        drafts[pr.slug] = pr
    keys: list[PageKey] = [(slug, st, sid) for st, sid in wiki_scopes for slug in drafts]
    choices = {choice for slug in drafts for choice in _slug_choices(slug, kt_slug)}

    await tracker.update(95, f"Committing {len(drafts)} pages to wiki ({len(wiki_scopes)} scope(s))...")

    # {key: (what the page was made from, final content, embedding)}
    prepared: dict[PageKey, tuple] = {}
    semaphore = asyncio.Semaphore(MAX_MERGE_CONCURRENCY)

    def _basis(key: PageKey, pages: dict, chosen: dict) -> tuple:
        """Slug to write, existing text, its documents, and the draft with its final links."""
        slug = chosen[key[1:]][key[0]]
        page = pages.get((slug, *key[1:]))
        draft = _follow_renames(drafts[key[0]].content_md, chosen[key[1:]])
        return slug, page.content_md if page else None, tuple(page.source_ids or ()) if page else (), draft

    async def _prepare(key: PageKey, basis: tuple) -> None:
        pr = drafts[key[0]]
        slug, existing, source_ids, final = basis
        vector = None
        async with semaphore:
            # Also when this source is compiled again: other sources may have
            # added to the page in the meantime.
            if existing and len(existing.strip()) > 100 and has_content_of_others(source_ids, source.id):
                final = await merge_page_content(merge_llm, existing, final, slug)
            if embedding_provider is not None and embedding_spec is not None:
                try:
                    vector = await embedding_provider.embed(embedding_input_text(pr.title, pr.summary, final))
                except quota.QuotaExhausted:
                    raise
                except Exception as exc:
                    logger.warning(f"MRP COMMIT embed failed for '{slug}' scope={key[1]}: {safe_error(exc)}")
        prepared[key] = (basis, final, vector)

    for attempt in range(MERGE_ROUNDS + 1):
        # The lock includes the index of each scope, so the choice of names holds as well
        await lock_pages(session, keys)
        pages = await _read_pages(session, choices, wiki_scopes)
        chosen = {scope: _choose_slugs(drafts, scope, pages, kt_slug) for scope in wiki_scopes}
        current = {k: _basis(k, pages, chosen) for k in keys}
        changed = [k for k in keys if k not in prepared or prepared[k][0] != current[k]]
        if not changed:
            break
        if attempt < MERGE_ROUNDS:
            await session.commit()  # releases the locks while the AI works
            if attempt:
                logger.info(f"MRP COMMIT: {len(changed)} pages changed meanwhile, merging again for source={source.id}")
        # In the last round the locks stay, so that the pages cannot change again
        await asyncio.gather(*[_prepare(k, current[k]) for k in changed])

    # The text was prepared for this type and these departments
    if (
        await wiki_service.type_slug_of(session, source.id) != kt_slug
        or set(await _resolve_wiki_scopes(session, source)) != set(wiki_scopes)
    ):
        raise ValueError("The department or knowledge type changed while the document was processed. Retry it.")

    pages = await _read_pages(session, choices, wiki_scopes, refresh=True)

    for scope_type, scope_id in wiki_scopes:
        pages_created = 0
        pages_updated = 0

        for pr in drafts.values():
            (slug, *_), content, vector = prepared[(pr.slug, scope_type, scope_id)]
            page = pages.get((slug, scope_type, scope_id))
            if page is not None:
                await wiki_service.apply_update(
                    session,
                    page,
                    new_content_md=content,
                    summary=pr.summary,
                    title=pr.title,
                    type_slug=kt_slug,
                    source_id=source.id,
                    status=getattr(pr, "status", None),
                )
                pages_updated += 1
            else:
                page = await wiki_service.apply_create(
                    session,
                    slug=slug,
                    title=pr.title,
                    page_type=pr.page_type,
                    content_md=content,
                    summary=pr.summary,
                    knowledge_type_slugs=[kt_slug] if kt_slug else [],
                    source_ids=[source.id],
                    scope_type=scope_type,
                    scope_id=scope_id,
                    status=getattr(pr, "status", "seed"),
                )
                pages_created += 1

            await session.flush()
            if vector is not None:
                content_hash = compute_content_hash(page.title, page.summary, page.content_md)
                await upsert_page_embedding(session, page.id, embedding_spec, vector, content_hash)

        await wiki_service.regenerate_index(session, scope_type=scope_type, scope_id=scope_id)
        # regenerate_hot_cache is disabled to save resources and LLM costs

        log_entry = (
            f"MRP: ingested '{source.title or source.file_name or str(source.id)}': "
            f"+{pages_created} created, ~{pages_updated} updated"
        )
        await wiki_service.append_log(session, log_entry, scope_type=scope_type, scope_id=scope_id)

        total_created += pages_created
        total_updated += pages_updated

    pages_created = total_created
    pages_updated = total_updated

    # Mark plan and source as done
    if plan is not None:
        plan.status = "done"

    src = await session.get(Source, source.id)
    if src:
        src.pipeline_phase = "commit"
        src.status = "ready"
        src.progress = 100
        src.progress_message = "Done"
        src.error_message = None
        src.auto_recover_count = 0

    await session.commit()

    logger.success(
        f"MRP COMMIT complete: +{pages_created} created, ~{pages_updated} updated "
        f"for source={source.id}"
    )
    return {"pages_created": pages_created, "pages_updated": pages_updated}


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------

async def _load_plan(session: AsyncSession, source_id: uuid.UUID):
    """Load SourceCompilationPlan for a source."""
    from app.database.models import SourceCompilationPlan
    return (await session.execute(
        select(SourceCompilationPlan).where(SourceCompilationPlan.source_id == source_id)
    )).scalar_one_or_none()


async def _load_chunk_extracts(session: AsyncSession, source_id: uuid.UUID) -> list:
    """Load all done SourceChunkExtract rows for a source."""
    from app.database.models import SourceChunkExtract
    rows = (await session.execute(
        select(SourceChunkExtract).where(
            SourceChunkExtract.source_id == source_id,
            SourceChunkExtract.status == "done",
        )
    )).scalars().all()
    return list(rows)


async def _get_embedding_spec(registry):
    """Get the active embedding spec for use in COMMIT. Returns (provider, spec) or (None, None)."""
    try:
        spec_id = await registry.get_active_embedding_spec_id()
        if not spec_id:
            return None, None
        from app.ai.embedding_catalog import get_spec
        spec = get_spec(spec_id)
        provider = await registry.get_embedding(task="document", spec_id=spec_id)
        return provider, spec
    except Exception as exc:
        logger.warning(f"MRP: could not load embedding spec: {exc}")
        return None, None


# ---------------------------------------------------------------------------
# Entry point 1: Phase 0-2
# ---------------------------------------------------------------------------

async def run_mrp_pipeline(
    session: AsyncSession,
    source,
    full_text: str,
    tracker: ProgressTracker,
    registry,
    kt_slug: Optional[str],
    kt_name: Optional[str],
    kt_desc: Optional[str],
) -> dict:
    """
    Orchestrate Phase 0 (Triage) → Phase 1 (MAP) → Phase 2 (REDUCE).

    Saves plan to DB with status 'pending_review'. If mrp_auto_approve_plan=True,
    immediately enqueues ingest_refine_task; otherwise returns {"status": "plan_ready"}.

    Resume: if source.pipeline_phase == 'plan_review' and plan already exists
    (e.g. after a crash in MAP/REDUCE), re-enter at REDUCE rather than re-doing MAP.
    """
    from app.config import settings
    from app.database.models import Source

    source_id = source.id

    # Resume check: if already at plan_review or beyond, don't re-run MAP+REDUCE
    current_phase = source.pipeline_phase
    if current_phase == "plan_review":
        plan = await _load_plan(session, source_id)
        if plan and plan.status in ("pending_review", "approved"):
            logger.info(f"MRP: source={source_id} already at plan_review, skipping MAP+REDUCE")
            if plan.status == "approved" or settings.mrp_auto_approve_plan:
                return await _auto_trigger_refine(source_id, plan)
            return {"status": "plan_ready", "plan_id": str(plan.id)}

    if current_phase in ("refine", "verify", "commit"):
        logger.info(f"MRP: source={source_id} already in {current_phase} phase, skipping")
        return {"status": f"already_in_{current_phase}"}

    # Provision LLM + embedding
    llm = await registry.get_llm()
    embedding_provider = None
    try:
        embedding_provider = await registry.get_embedding(task="document")
    except Exception:
        logger.warning(f"MRP: no embedding provider for source={source_id}")

    # Phase 0 + 1: MAP
    strategy, chunk_extracts = await run_map_phase(
        session=session,
        source_id=source_id,
        full_text=full_text,
        outline_json=source.outline_json,
        tracker=tracker,
        llm=llm,
    )

    if not chunk_extracts:
        raise ValueError(f"MAP phase produced no successful chunks for source={source_id}")

    # Phase 2: REDUCE
    src = await session.get(Source, source_id)
    if src:
        src.pipeline_phase = "reduce"
        await session.commit()

    plan = await run_reduce_phase(
        session=session,
        source=source,
        chunk_extracts=chunk_extracts,
        llm=llm,
        embedding_provider=embedding_provider,
        kt_name=kt_name,
        kt_desc=kt_desc,
        tracker=tracker,
    )

    await tracker.update(80, "Compilation plan ready")

    if settings.mrp_auto_approve_plan:
        return await _auto_trigger_refine(source_id, plan)

    return {"status": "plan_ready", "plan_id": str(plan.id)}


async def _auto_trigger_refine(source_id: uuid.UUID, plan) -> dict:
    """Auto-approve plan and enqueue ingest_refine_task."""
    from datetime import datetime, timezone

    from app.worker import get_arq_pool

    # Mark plan as approved
    try:
        from app.database import async_session_factory
        async with async_session_factory() as sess:
            from app.database.models import Source, SourceCompilationPlan
            p = await sess.get(SourceCompilationPlan, plan.id)
            if p and p.status == "pending_review":
                p.status = "approved"
                p.review_note = "Auto-approved"
                p.reviewed_at = datetime.now(timezone.utc)
            src = await sess.get(Source, source_id)
            if src:
                src.status = "processing"
                src.progress_message = "Plan approved — waiting to write wiki pages..."
            await sess.commit()
    except Exception as exc:
        logger.warning(f"MRP auto-approve state update failed: {exc}")

    pool = await get_arq_pool()
    task_name = "ingest_refine_task"
    job = await pool.enqueue_job(task_name, str(source_id), _defer_until=queue_time(task_name))
    return {"status": "plan_auto_approved", "job_id": job.job_id if job else None}


# ---------------------------------------------------------------------------
# Entry point 2: Phase 3-5
# ---------------------------------------------------------------------------

async def run_refine_pipeline(
    session: AsyncSession,
    source,
    full_text: str,
    tracker: ProgressTracker,
    registry,
    kt_slug: Optional[str],
    kt_name: Optional[str],
    kt_desc: Optional[str],
) -> dict:
    """
    Orchestrate Phase 3 (REFINE) → Phase 4 (VERIFY) → Phase 5 (COMMIT).

    Called from ingest_refine_task after the plan is approved.
    Resumes from 'verify' or 'commit' phase if interrupted.
    """
    from app.database.models import Source

    source_id = source.id
    current_phase = source.pipeline_phase

    # Load plan — fail fast if not approved
    plan = await _load_plan(session, source_id)
    if plan is None:
        raise ValueError(f"No compilation plan found for source={source_id}")
    if plan.status not in ("approved", "in_progress", "done"):
        raise ValueError(
            f"Plan for source={source_id} is not approved (status={plan.status}). "
            "Approve the plan before running REFINE."
        )

    # Load chunk extracts (needed for evidence assembly and coverage check)
    chunk_extracts = await _load_chunk_extracts(session, source_id)

    # Provision providers
    llm = await registry.get_llm()
    embedding_provider = None
    embedding_spec = None
    try:
        embedding_provider, embedding_spec = await _get_embedding_spec(registry)
    except Exception:
        pass

    # Phase 3: REFINE. Resuming later phases also passes here: written pages are reused.
    if current_phase not in ("verify", "commit"):
        src = await session.get(Source, source_id)
        if src:
            src.pipeline_phase = "refine"
        plan.status = "in_progress"
        await session.commit()

    page_results = await run_refine_phase(
        session=session,
        source=source,
        plan=plan,
        chunk_extracts=chunk_extracts,
        full_text=full_text,
        llm=llm,
        embedding_provider=embedding_provider,
        kt_slug=kt_slug,
        tracker=tracker,
    )

    src = await session.get(Source, source_id)
    if src:
        src.pipeline_phase = "verify"
    await session.commit()

    # Phase 4: VERIFY
    page_results = await run_verify_phase(
        session=session,
        source=source,
        page_results=page_results,
        chunk_extracts=chunk_extracts,
        full_text=full_text,
        llm=llm,
        embedding_provider=embedding_provider,
        tracker=tracker,
    )

    quota.check()  # the checks above skip pages whose AI call failed

    # Writing can take an hour. With a key that was replaced meanwhile, the pages would
    # be saved without vectors and could not be found.
    embedding_provider, embedding_spec = await _get_embedding_spec(registry)

    # Phase 5: COMMIT
    return await run_commit_phase(
        session=session,
        source=source,
        page_results=page_results,
        plan=plan,
        embedding_provider=embedding_provider,
        embedding_spec=embedding_spec,
        kt_slug=kt_slug,
        tracker=tracker,
    )
