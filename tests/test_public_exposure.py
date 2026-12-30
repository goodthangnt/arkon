"""
Guards for running Arkon on a public address: no route may answer anonymously by
accident, the OAuth page must not reflect input, and roles must not escalate.

These run without a DB or Redis.
"""

import socket
from types import SimpleNamespace

import httpx
import pytest
from fastapi import HTTPException
from fastapi.routing import APIRoute

from app.ai import registry as registry_module
from app.main import app
from app.routers import rbac
from app.routers.oauth import _is_allowed_redirect_uri, _login_form
from app.services import kb_service
from app.services.auth_service import get_current_user

# API routes that are public on purpose.
PUBLIC_API_ROUTES = {"/api/auth/login", "/api/auth/status", "/api/health"}


def _calls(dependant):
    for dep in dependant.dependencies:
        yield dep.call
        yield from _calls(dep)


def _iter_api_routes():
    return [
        r for r in app.routes
        if isinstance(r, APIRoute) and r.path.startswith("/api/")
    ]


def test_every_api_route_requires_login():
    routes = _iter_api_routes()
    assert len(routes) > 50, "route discovery is broken"
    anonymous = {
        r.path for r in routes if get_current_user not in _calls(r.dependant)
    }
    assert anonymous <= PUBLIC_API_ROUTES


# --- OAuth -----------------------------------------------------------------

@pytest.mark.parametrize("field", range(6))
def test_login_form_escapes_every_value(field):
    payload = '"><script>alert(1)</script>'
    values = ["x"] * 6
    values[field] = payload
    html = _login_form(*values)
    assert "<script" not in html
    assert "&lt;script&gt;" in html


@pytest.mark.parametrize("uri", [
    "https://claude.ai/api/mcp/auth_callback",
    "http://localhost:5000/callback",
    "http://127.0.0.1:33418/",
])
def test_redirect_uri_allowed(uri):
    assert _is_allowed_redirect_uri(uri)


@pytest.mark.parametrize("uri", [
    "https://example.org/cb",
    "http://localhost.example.org/cb",
    "http://localhost@example.org/cb",
    "http://example.org\\@localhost/cb",
    "https://claude.ai/other",
    "https://claude.ai.example.org/api/mcp/auth_callback",
    "javascript:alert(1)",
    "http://[broken",
    "",
    None,
    {"a": 1},
])
def test_redirect_uri_rejected(uri):
    assert not _is_allowed_redirect_uri(uri)


@pytest.mark.asyncio
async def test_register_rejects_foreign_redirect():
    transport = httpx.ASGITransport(app=app)
    async with httpx.AsyncClient(transport=transport, base_url="http://test") as client:
        for uris in (["https://example.org/cb"], "https://claude.ai/api/mcp/auth_callback"):
            resp = await client.post("/oauth/register", json={"redirect_uris": uris})
            assert resp.status_code == 400


# --- Roles -----------------------------------------------------------------

def _person(role="employee", global_role="viewer"):
    return SimpleNamespace(role=role, global_role=global_role)


MANAGER = _person(global_role="knowledge_manager")


@pytest.mark.parametrize("admin", [_person(role="admin"), _person(global_role="admin")])
def test_only_admins_manage_admins(admin):
    for kwargs in ({"target": admin}, {"target": MANAGER, "body": admin}, {"body": admin}):
        with pytest.raises(HTTPException) as exc:
            rbac._require_admin_for_admin(MANAGER, **kwargs)
        assert exc.value.status_code == 403
        rbac._require_admin_for_admin(admin, **kwargs)


def test_manager_can_still_manage_employees():
    rbac._require_admin_for_admin(MANAGER, _person(), _person(global_role="contributor"))


class _FakeDb:
    """Returns one employee and fails on any write."""

    def __init__(self, employee):
        self.employee = employee

    async def get(self, *_):
        return self.employee


ADMIN_ID = "00000000-0000-0000-0000-000000000001"


@pytest.mark.asyncio
@pytest.mark.parametrize("call", [
    lambda db, body: rbac.create_employee(body, db, MANAGER),
    lambda db, body: rbac.update_employee(ADMIN_ID, body, db, MANAGER),
    lambda db, body: rbac.delete_employee(ADMIN_ID, db, MANAGER),
    lambda db, body: rbac.add_employee_department(ADMIN_ID, None, db, MANAGER),
    lambda db, body: rbac.remove_employee_department(ADMIN_ID, ADMIN_ID, db, MANAGER),
    lambda db, body: rbac.toggle_employee(ADMIN_ID, db, MANAGER),
    lambda db, body: rbac.generate_mcp_token(ADMIN_ID, db, MANAGER),
    lambda db, body: rbac.revoke_mcp_token(ADMIN_ID, db, MANAGER),
])
async def test_every_employee_write_is_guarded(call):
    body = rbac.EmployeeCreate(
        name="x", email="x@example.org", password="long-enough", role="admin"
    )
    with pytest.raises(HTTPException) as exc:
        await call(_FakeDb(_person(role="admin")), body)
    assert exc.value.status_code == 403


# --- URL sources -----------------------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("url", [
    "http://127.0.0.1/",
    "http://10.0.0.1:3000/",
    "http://169.254.169.254/latest/meta-data/",
    "http://[::1]/",
    "http://localhost:5055/health",
])
async def test_internal_urls_are_refused(url):
    with pytest.raises(ValueError, match="internal"):
        await kb_service._extract_text_from_url(url)


@pytest.mark.asyncio
async def test_redirect_to_internal_address_is_refused(monkeypatch):
    def resolve(host, port, *_, **__):
        ip = "93.184.215.14" if host == "public.example" else host
        return [(socket.AF_INET, socket.SOCK_STREAM, 6, "", (ip, port))]

    monkeypatch.setattr(kb_service.socket, "getaddrinfo", resolve)
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://10.0.0.1/secret"})

    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real_client(transport=httpx.MockTransport(handler), **kw),
    )
    with pytest.raises(ValueError, match="internal"):
        await kb_service._extract_text_from_url("http://public.example/")
    assert seen == ["public.example"]


@pytest.mark.asyncio
async def test_public_html_page_becomes_markdown(monkeypatch):
    monkeypatch.setattr(
        kb_service.socket, "getaddrinfo",
        lambda host, port, *_, **__: [(socket.AF_INET, socket.SOCK_STREAM, 6, "", ("93.184.215.14", port))],
    )
    page = "<html><head><script>x()</script></head><body><h1>Quy trình</h1><p>Nội dung</p></body></html>"
    real_client = httpx.AsyncClient
    monkeypatch.setattr(
        httpx, "AsyncClient",
        lambda **kw: real_client(
            transport=httpx.MockTransport(lambda _r: httpx.Response(200, html=page)), **kw
        ),
    )
    content = (await kb_service._extract_text_from_url("http://public.example/"))[0]["content"]
    assert "# Quy trình" in content and "Nội dung" in content
    assert "<" not in content and "x()" not in content


# --- Self-hosted embedding model -------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("spec_id,expected", [
    ("openai/text-embedding-bge-m3", None),
    ("openai/text-embedding-3-small", 1536),
])
async def test_dimensions_sent_only_when_supported(monkeypatch, spec_id, expected):
    class FakeConfig:
        def __init__(self, _db):
            pass

        async def get(self, _key):
            return "value"

    monkeypatch.setattr("app.services.config_service.ConfigService", FakeConfig)
    config = await registry_module.ProviderRegistry(None)._load_embedding_config(spec_id=spec_id)
    assert config.dimensions == expected
