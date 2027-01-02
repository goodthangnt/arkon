"""
Guards for running Arkon on a public address: no route may answer anonymously by
accident, and the OAuth page must not reflect input.

These run without a DB or Redis.
"""

import ast
import importlib
import re
import socket
from html import unescape
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qsl

import httpx
import pytest
from fastapi.routing import APIRoute

from app.ai import registry as registry_module
from app.ai.providers.base import ProviderConfig
from app.ai.providers.openai_provider import OpenAILLM
from app.main import app
from app.routers import oauth, rbac
from app.routers.oauth import _is_allowed_redirect_uri, _login_form
from app.services import auth_service, kb_service
from app.services.auth_service import get_current_user
from app.services.storage_service import safe_content_type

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


LOGIN_QUERY = {
    "client_id": "c1", "redirect_uri": "http://localhost:5000/cb", "response_type": "code",
    "code_challenge": "abc", "state": '"><script>x&y',
}


@pytest.fixture
def oauth_client(monkeypatch):
    """The login page without a database; nobody can sign in."""
    async def get_client(_self, _client_id):
        return SimpleNamespace(redirect_uris=[LOGIN_QUERY["redirect_uri"]])

    async def nobody(*_):
        return None

    monkeypatch.setattr(oauth.OAuthService, "get_client", get_client)
    monkeypatch.setattr(oauth, "authenticate_employee", nobody)
    monkeypatch.setitem(app.dependency_overrides, oauth.get_db, lambda: None)
    return httpx.AsyncClient(transport=httpx.ASGITransport(app=app), base_url="http://test")


@pytest.mark.asyncio
@pytest.mark.parametrize("lang,cookie,expected", [
    (None, None, "vi"), (None, "en", "en"), (None, "xx", "vi"),
    ("en", None, "en"), ("vi", "en", "vi"), ("xx", "en", "en"), ('"><script>', None, "vi"),
])
async def test_login_page_language(oauth_client, lang, cookie, expected):
    params = {**LOGIN_QUERY, **({"lang": lang} if lang else {})}
    headers = {"cookie": f"arkon_lang={cookie}"} if cookie else {}
    async with oauth_client as client:
        page = await client.get("/oauth/authorize", params=params, headers=headers)
        form = {k: v for k, v in LOGIN_QUERY.items() if k != "response_type"}
        refused = await client.post(
            "/oauth/authorize", headers=headers, params=params,
            data={**form, "email": "a@example.org", "password": "x"},
        )
    assert page.status_code == 200 and refused.status_code == 401
    for html in (page.text, refused.text):
        assert f'<html lang="{expected}">' in html
        assert "<script" not in html
    assert oauth.LOGIN_TEXTS[expected]["wrong_login"] in refused.text
    assert ("set-cookie" in page.headers) == (lang == expected)


@pytest.mark.asyncio
async def test_language_link_keeps_the_request(oauth_client):
    async with oauth_client as client:
        html = (await client.get("/oauth/authorize", params=LOGIN_QUERY)).text
        link = unescape(re.search(r'href="(\?[^"]+)"', html).group(1))
        assert dict(parse_qsl(link[1:])) == {**LOGIN_QUERY, "code_challenge_method": "S256", "lang": "en"}
        assert '<html lang="en">' in (await client.get(f"/oauth/authorize{link}")).text


@pytest.mark.parametrize("language", ["vi", "en"])
@pytest.mark.parametrize("organization", ["", 'Acme"<b>'])
def test_login_form_shows_the_brand(monkeypatch, organization, language):
    monkeypatch.setattr(oauth.settings, "arkon_brand_name", organization)
    html = _login_form(*["x"] * 5, language=language)
    assert oauth.LOGIN_TEXTS[language]["product"] in html
    assert "Arkon" not in html
    if organization:
        assert 'src="/brand/logo.png"' in html and 'href="/brand/icon.png"' in html
        assert "<b>" not in html and "&lt;b&gt;" in html
    else:
        assert "<img" not in html and "/brand/" not in html


def test_gateway_lets_the_login_page_load_only_its_own_images():
    template = Path(oauth.__file__).parents[2] / "deploy" / "gateway.conf.template"
    location = template.read_text(encoding="utf-8").split("location = /oauth/authorize {")[1].split("}")[0]
    policy = re.search(r'Content-Security-Policy "([^"]+)"', location).group(1)
    assert "default-src 'none'" in policy
    assert "img-src 'self';" in policy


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


def _fake_network(monkeypatch, resolve, handler):
    """`resolve` maps a host to an address; `handler` answers the actual connection."""
    monkeypatch.setattr(
        kb_service.socket, "getaddrinfo",
        lambda host, port, *_, **__: [
            (socket.AF_INET, socket.SOCK_STREAM, 6, "", (resolve(host), port))
        ],
    )
    monkeypatch.setattr(httpx, "AsyncHTTPTransport", lambda **_: httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_redirect_to_internal_address_is_refused(monkeypatch):
    seen = []

    def handler(request):
        seen.append(request.url.host)
        return httpx.Response(302, headers={"location": "http://10.0.0.1/secret"})

    _fake_network(monkeypatch, lambda h: "93.184.215.14" if h == "public.example" else h, handler)
    with pytest.raises(ValueError, match="internal"):
        await kb_service._extract_text_from_url("http://public.example/")
    assert seen == ["93.184.215.14"]


@pytest.mark.asyncio
async def test_connects_to_the_address_that_was_checked(monkeypatch):
    """A name that turns internal after the check must not be resolved again."""
    answers = iter(["93.184.215.14", "10.0.0.1"])
    seen = []

    def handler(request):
        seen.append((request.url.host, request.headers["host"], request.extensions["sni_hostname"]))
        return httpx.Response(200, text="ok")

    _fake_network(monkeypatch, lambda _h: next(answers), handler)
    content = await kb_service._extract_text_from_url("https://public.example/")
    assert content[0]["content"] == "ok"
    assert seen == [("93.184.215.14", "public.example", "public.example")]


@pytest.mark.asyncio
async def test_public_html_page_becomes_markdown(monkeypatch):
    page = "<html><head><script>x()</script></head><body><h1>Quy trình</h1><p>Nội dung</p></body></html>"
    _fake_network(monkeypatch, lambda _h: "93.184.215.14", lambda _r: httpx.Response(200, html=page))
    content = (await kb_service._extract_text_from_url("http://public.example/"))[0]["content"]
    assert "# Quy trình" in content and "Nội dung" in content
    assert "<" not in content and "x()" not in content


@pytest.mark.asyncio
@pytest.mark.parametrize("response,message", [
    ({"content": b"x" * 101, "headers": {"content-type": "text/plain"}}, "larger"),
    ({"content": b"\x00", "headers": {"content-type": "application/zip"}}, "Unsupported"),
])
async def test_oversized_and_binary_pages_are_refused(monkeypatch, response, message):
    monkeypatch.setattr(kb_service, "_MAX_URL_BYTES", 100)
    _fake_network(monkeypatch, lambda _h: "93.184.215.14", lambda _r: httpx.Response(200, **response))
    with pytest.raises(ValueError, match=message):
        await kb_service._extract_text_from_url("http://public.example/")


# --- Stored files ----------------------------------------------------------

@pytest.mark.parametrize("content_type", [
    "text/html", "TEXT/HTML; charset=utf-8", "image/svg+xml", "application/xhtml+xml",
    "text/xml", "application/javascript", "", None,
])
def test_executable_types_are_stored_as_downloads(content_type):
    assert safe_content_type(content_type) == "application/octet-stream"


@pytest.mark.parametrize("content_type", ["application/pdf", "image/png", "text/plain"])
def test_preview_types_are_kept(content_type):
    assert safe_content_type(content_type) == content_type


def test_long_password_is_accepted():
    password = "ă" * 60
    assert auth_service.verify_password(password, auth_service.hash_password(password))


# --- Imports inside functions ----------------------------------------------

def test_every_internal_import_resolves():
    """Imports inside functions fail only when called, so check them all here."""
    missing = []
    root = Path(rbac.__file__).parents[2]
    for path in (root / "app").rglob("*.py"):
        for node in ast.walk(ast.parse(path.read_text(encoding="utf-8"))):
            if not isinstance(node, ast.ImportFrom) or node.level or not (node.module or "").startswith("app"):
                continue
            module = importlib.import_module(node.module)
            for alias in node.names:
                if hasattr(module, alias.name):
                    continue
                try:
                    importlib.import_module(f"{node.module}.{alias.name}")
                except ImportError:
                    missing.append(f"{path.name}:{node.lineno} {node.module}.{alias.name}")
    assert not missing


# --- Self-hosted embedding model -------------------------------------------

@pytest.mark.asyncio
@pytest.mark.parametrize("spec_id,expected", [
    ("openai/P40/BAAI/bge-m3", None),
    ("openai/text-embedding-3-small", 1536),
])
async def test_dimensions_sent_only_when_supported(monkeypatch, spec_id, expected):
    class FakeConfig:
        def __init__(self, _db):
            pass

        async def get(self, _key):
            return "value"

        async def get_many(self, keys):
            return dict.fromkeys(keys, "value")

    monkeypatch.setattr("app.services.config_service.ConfigService", FakeConfig)
    config = await registry_module.ProviderRegistry(None)._load_embedding_config(spec_id=spec_id)
    assert config.dimensions == expected


@pytest.mark.parametrize("base_url,value,expected", [
    ("http://router.example/v1", 0, 0.01),
    ("http://router.example/v1", 0.3, 0.3),
    (None, 0, 0),
])
def test_routers_never_get_zero_temperature(base_url, value, expected):
    llm = OpenAILLM(ProviderConfig(provider="openai", api_key="x", model_id="m", base_url=base_url))
    assert llm._temperature(value) == expected
