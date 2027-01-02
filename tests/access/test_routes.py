"""Every route has a written role, and people without it get 403 before anything is looked up."""

import re
import uuid

import pytest
from fastapi.routing import APIRoute

from app.main import app
from app.services.auth_service import (
    get_current_user,
    require_admin,
    require_manager,
    require_submitter,
)
from tests.access.world import PEOPLE

ROUTES = {
    "nobody signed in": """
        GET /auth/status
        GET /health
        POST /auth/login
    """,
    # The answer is limited to what the person may see
    "signed in": """
        DELETE /my/mcp-token
        DELETE /chat/conversations/{conversation_id}
        DELETE /chat/files/{file_id}
        GET /auth/me
        GET /chat/choices
        GET /chat/conversations
        GET /chat/conversations/{conversation_id}
        GET /chat/files/{file_id}
        GET /chat/messages/{message_id}/sources/{number}
        GET /chat/models
        GET /departments
        GET /knowledge-types
        GET /my/mcp-token/status
        GET /notifications
        GET /notifications/unread-count
        GET /skill-contributions
        GET /skill-contributions/check
        GET /skill-contributions/{contribution_id}
        GET /skill-contributions/{contribution_id}/diff-status
        GET /skill-contributions/{contribution_id}/files
        GET /skill-contributions/{contribution_id}/files/content
        GET /skills
        GET /skills/{skill_id}/files
        GET /skills/{skill_id}/files/content
        GET /skills/{slug}
        GET /skills/{slug}/versions
        GET /sources
        GET /sources/selectable
        GET /sources/{source_id}
        GET /sources/{source_id}/progress
        GET /wiki/branches
        GET /wiki/branches/{branch_id}
        GET /wiki/drafts
        GET /wiki/drafts/{draft_id}
        GET /wiki/drafts/{draft_id}/rounds
        GET /wiki/graph
        GET /wiki/hot
        GET /wiki/index
        GET /wiki/my-scopes
        GET /wiki/pages
        GET /wiki/pages/{slug:path}
        GET /wiki/pages/{slug:path}/drafts
        GET /wiki/pages/{slug:path}/revisions
        POST /auth/change-password
        POST /chat/conversations
        POST /chat/conversations/{conversation_id}/files
        POST /chat/conversations/{conversation_id}/messages
        POST /chat/messages/{message_id}/stop
        PUT /chat/messages/{message_id}/rating
        POST /my/mcp-token
        POST /notifications/read-all
        POST /notifications/{notification_id}/read
        POST /wiki/images/resolve
    """,
    # And the right for the place of the document
    "submitter": """
        DELETE /sources/{source_id}
        PATCH /sources/{source_id}
        POST /sources/upload
        POST /sources/url
        POST /sources/{source_id}/resubmit
    """,
    # And the right to change the object
    "manager": """
        DELETE /skill-contributions/{contribution_id}
        DELETE /skill-contributions/{contribution_id}/files
        DELETE /skills/{slug}
        DELETE /wiki/pages/{slug:path}
        GET /admin/skill-contributions
        GET /sources/{source_id}/plan
        PATCH /skills/{slug}
        PATCH /wiki/drafts/{draft_id}/content
        PATCH /wiki/pages/{slug:path}/status
        POST /skill-contributions
        POST /skill-contributions/{contribution_id}/approve
        POST /skill-contributions/{contribution_id}/reject
        POST /skill-contributions/{contribution_id}/rename
        POST /skill-contributions/{contribution_id}/request-changes
        POST /skill-contributions/{contribution_id}/resubmit
        POST /skill-contributions/{contribution_id}/submit
        POST /skill-contributions/{contribution_id}/upload
        POST /skill-contributions/{contribution_id}/withdraw
        POST /skills/inspect-zip
        POST /skills/upload
        POST /skills/{slug}/reupload
        POST /skills/{slug}/set-latest
        POST /sources/{source_id}/approve-extraction
        POST /sources/{source_id}/approve-upload
        POST /sources/{source_id}/plan/approve
        POST /sources/{source_id}/plan/regenerate
        POST /sources/{source_id}/plan/reject
        POST /sources/{source_id}/reject-upload
        POST /sources/{source_id}/retry
        POST /wiki/branches
        POST /wiki/branches/{branch_id}/close
        POST /wiki/branches/{branch_id}/merge
        POST /wiki/branches/{branch_id}/rebase/{draft_id}
        POST /wiki/branches/{branch_id}/submit
        POST /wiki/drafts/bulk-approve
        POST /wiki/drafts/create
        POST /wiki/drafts/{draft_id}/approve
        POST /wiki/drafts/{draft_id}/reject
        POST /wiki/drafts/{draft_id}/request-changes
        POST /wiki/drafts/{draft_id}/withdraw
        POST /wiki/pages
        POST /wiki/pages/{slug:path}/drafts
        PUT /skill-contributions/{contribution_id}/files
        PUT /wiki/pages/{slug:path}
    """,
    "admin": """
        DELETE /departments/{dept_id}
        DELETE /employees/{emp_id}
        DELETE /employees/{emp_id}/departments/{dept_id}
        DELETE /employees/{emp_id}/token
        DELETE /knowledge-types/{kt_id}
        DELETE /notes/{note_id}
        DELETE /settings/chat-models
        GET /admin/stats/content
        GET /admin/stats/contribution
        GET /admin/stats/export/{section}.csv
        GET /admin/stats/gaps
        GET /admin/stats/overview
        GET /admin/stats/usage
        GET /audit/log
        GET /dashboard/stats
        GET /employees
        GET /notes
        GET /settings
        GET /settings/chat-models
        GET /settings/chat-models/offered
        GET /settings/chat-models/usage
        GET /settings/chat-styles
        GET /settings/embeddings/catalog
        GET /settings/embeddings/jobs/{job_id}
        GET /settings/embeddings/status
        GET /settings/llm/catalog
        GET /settings/omniroute
        GET /settings/providers
        GET /settings/search
        GET /settings/vision/catalog
        GET /wiki/lint
        GET /wiki/log
        GET /wiki/orphaned
        PATCH /employees/{emp_id}/toggle
        PATCH /knowledge-types/reorder
        POST /admin/stats/rollup
        POST /departments
        POST /employees
        POST /employees/{emp_id}/departments
        POST /employees/{emp_id}/token
        POST /knowledge-types
        POST /notes
        POST /settings/embeddings/jobs/{job_id}/cancel
        POST /settings/embeddings/switch
        POST /settings/llm/switch
        POST /settings/omniroute/models
        POST /settings/omniroute/test
        POST /settings/test-embedding
        POST /settings/test-llm
        POST /settings/test-providers
        POST /settings/test-vision
        POST /settings/vision/switch
        POST /wiki/hot/rebuild
        POST /wiki/pages/{slug:path}/revisions/{version}/rollback
        PUT /departments/{dept_id}
        PUT /employees/{emp_id}
        PUT /knowledge-types/{kt_id}
        PUT /settings
        PUT /settings/chat-models
        PUT /settings/chat-models/search
        PUT /settings/chat-styles/departments/{department_id}
        PUT /settings/chat-styles/skills/{skill_id}
        PUT /settings/omniroute
        PUT /settings/search
    """,
}
GATES = {tuple(line.split()): role for role, lines in ROUTES.items() for line in lines.strip().splitlines()}


def calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from calls(dep)


def routes():
    for route in app.routes:
        if isinstance(route, APIRoute) and route.path.startswith("/api/"):
            for method in route.methods:
                yield (method, route.path.removeprefix("/api")), set(calls(route.dependant))


def test_every_route_has_the_written_role():
    found = {}
    for key, checks in routes():
        found[key] = (
            "admin" if require_admin in checks else "manager" if require_manager in checks
            else "submitter" if require_submitter in checks
            else "signed in" if get_current_user in checks else "nobody signed in"
        )
    assert found == GATES


REFUSED = {
    "submitter": ["viewer"], "manager": ["viewer", "contributor"], "admin": ["viewer", "contributor", "nobody", "lead"],
}


@pytest.mark.asyncio(loop_scope="session")
async def test_people_without_the_role_are_refused(world):
    assert PEOPLE["lead"][0] == PEOPLE["nobody"][0] == "knowledge_manager"
    for (method, path), role in GATES.items():
        for person in REFUSED.get(role, []):
            url = re.sub(r"\{(\w+)[^}]*\}", lambda m: "1" if m[1] == "version" else str(uuid.uuid4()), path)
            answer = await world.api(person, method, url, json={})
            assert answer.status_code == 403, (person, method, path, answer.text)
            assert answer.json()["detail"] in (
                "Admin access required", "Your role can only view", "Your role can only view and submit documents",
            )
