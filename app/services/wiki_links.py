"""
Links to pages that a reader may not see.

A wiki text may link to a page of a knowledge type that the reader has no right
for. Everybody except admins gets such a link as `[[restricted/<token>]]`. A
link to a page that does not exist looks the same, or the difference would
reveal which hidden pages exist. The token is a keyed hash, so it says nothing
about the target, and saving a text puts the original links back.
"""

import hashlib
import hmac
import uuid
from collections.abc import Iterable
from typing import Optional

from sqlalchemy import and_, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database.models import WikiPage, WikiPageDraft
from app.services.access import Access, draft_target, page_clause
from app.services.wiki_service import WIKILINK_RE, extract_wikilinks

PREFIX = "restricted/"


class UnknownLinkError(ValueError):
    def __init__(self):
        super().__init__(
            "The text contains a marker for a hidden link that is not in the stored page. "
            "Reload the page and make the change again."
        )


def _token(owner: uuid.UUID, link: str) -> str:
    key = hashlib.sha256(b"wiki links:" + settings.secret_key.encode()).digest()
    return hmac.new(key, f"{owner}:{link}".encode(), hashlib.sha256).hexdigest()[:16]


class LinkMask:
    """Knows which of the linked pages one reader may see."""

    def __init__(self, access: Access, visible: frozenset = frozenset()):
        self._admin = access.is_admin
        self._visible = visible

    @classmethod
    async def load(cls, db: AsyncSession, access: Access, texts: Iterable[Optional[str]]) -> "LinkMask":
        """`texts` are all texts that `show` will be called with."""
        slugs = set() if access.is_admin else {s for t in texts for s in extract_wikilinks(t or "")}
        if not slugs:
            return cls(access)
        rows = await db.execute(
            select(WikiPage.scope_id, WikiPage.slug).where(WikiPage.slug.in_(slugs), page_clause(access, "view"))
        )
        return cls(access, frozenset(rows.tuples().all()))

    def show(self, owner: uuid.UUID, scope_id: Optional[uuid.UUID], text: Optional[str]) -> str:
        """The text as this reader may see it. `owner` is the page, or the draft of a new page."""
        if self._admin or not text:
            return text or ""

        def replace(match):
            if (scope_id, match[1].strip()) in self._visible:
                return match[0]
            return f"[[{PREFIX}{_token(owner, match[0])}]]"

        return WIKILINK_RE.sub(replace, text)


async def render_visible(
    db: AsyncSession, access: Access, render, scope_type: Optional[str], scope_id: Optional[uuid.UUID],
) -> str:
    """Index or briefing (`render`) of one scope, made of the pages that this reader may see."""
    scope_type = scope_type or "global"
    content = await render(db, and_(
        page_clause(access, "view"),
        WikiPage.scope_type == scope_type,
        WikiPage.scope_id.is_not_distinct_from(scope_id),
    ))
    mask = await LinkMask.load(db, access, [content])
    # The text belongs to no page. With the reader as owner its marks are useless elsewhere.
    return mask.show(access.employee_id, scope_id, content)


def show_draft(mask: LinkMask, draft: WikiPageDraft, text: Optional[str]) -> str:
    """Text of a draft or of one of its rounds, with `draft.page` loaded."""
    _, scope_id, _ = draft_target(draft, draft.page)
    return mask.show(draft.page_id or draft.id, scope_id, text)


def restore_draft_links(draft: WikiPageDraft, text: str) -> str:
    """The text that somebody edited, starting from the draft or from its page."""
    return restore_links(
        draft.page_id or draft.id, text, draft.content_md, draft.page.content_md if draft.page else None,
    )


def restore_links(owner: uuid.UUID, text: str, *stored: Optional[str]) -> str:
    """Put the original links back into a text that a reader edited.

    Only links of the `stored` texts are known. Any other marker is refused, so
    that nobody can try out tokens.
    """
    if f"[[{PREFIX}" not in text:
        return text
    known = {_token(owner, m[0]): m[0] for t in stored for m in WIKILINK_RE.finditer(t or "")}

    def replace(match):
        slug = match[1].strip()
        if not slug.startswith(PREFIX):
            return match[0]
        if slug[len(PREFIX):] not in known:
            raise UnknownLinkError()
        return known[slug[len(PREFIX):]]

    return WIKILINK_RE.sub(replace, text)
