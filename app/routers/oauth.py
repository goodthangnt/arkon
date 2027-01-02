"""
OAuth 2.1 router — Authorization Code + PKCE flow for Claude Desktop MCP.

Endpoints:
  GET  /.well-known/oauth-authorization-server  — server metadata (RFC 8414)
  POST /oauth/register                           — dynamic client registration (RFC 7591)
  GET  /oauth/authorize                          — show login form
  POST /oauth/authorize                          — submit credentials, issue code
  POST /oauth/token                              — exchange code for MCP token
"""

from html import escape
from urllib.parse import urlencode, urlsplit

from fastapi import APIRouter, Depends, Form, HTTPException, Request, status
from fastapi.responses import HTMLResponse, JSONResponse, RedirectResponse
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import settings
from app.database import get_db
from app.services.auth_service import authenticate_employee
from app.services.oauth_service import OAuthService

# Two routers: one mounts at root (for .well-known), one at /oauth
wellknown_router = APIRouter()
router = APIRouter()


# ---------------------------------------------------------------------------
# OAuth server metadata (RFC 8414)
# ---------------------------------------------------------------------------

@wellknown_router.get("/.well-known/oauth-authorization-server")
async def oauth_metadata(request: Request):
    base = str(request.base_url).rstrip("/")
    return {
        "issuer": base,
        "authorization_endpoint": f"{base}/oauth/authorize",
        "token_endpoint": f"{base}/oauth/token",
        "registration_endpoint": f"{base}/oauth/register",
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code"],
        "code_challenge_methods_supported": ["S256"],
        "token_endpoint_auth_methods_supported": ["none"],
    }


# ---------------------------------------------------------------------------
# OAuth Protected Resource metadata (RFC 9728)
#
# Advertises that /mcp is an OAuth-protected resource and points clients
# (Claude Desktop, etc.) at the authorization server. Returned in the
# WWW-Authenticate header on 401 responses from /mcp so clients can
# auto-discover the OAuth flow.
# ---------------------------------------------------------------------------

@wellknown_router.get("/.well-known/oauth-protected-resource")
async def oauth_protected_resource_metadata(request: Request):
    base = str(request.base_url).rstrip("/")
    return {
        "resource": f"{base}/mcp",
        "authorization_servers": [base],
        "bearer_methods_supported": ["header"],
        "scopes_supported": [],
        "resource_name": "Arkon MCP",
        "resource_documentation": f"{base}/docs",
    }


# RFC 9728 §3.1 encodes the resource path into the well-known URL: for
# resource https://host/mcp the metadata location is
# /.well-known/oauth-protected-resource/mcp. Serve the same document there
# so clients that follow that convention also find it.
@wellknown_router.get("/.well-known/oauth-protected-resource/mcp")
async def oauth_protected_resource_metadata_path_suffix(request: Request):
    return await oauth_protected_resource_metadata(request)


# ---------------------------------------------------------------------------
# Dynamic client registration (RFC 7591)
# ---------------------------------------------------------------------------

def _is_allowed_redirect_uri(uri: object) -> bool:
    """Registration is anonymous, so an open redirect list would let anyone
    collect authorization codes through the genuine login page."""
    if not isinstance(uri, str):
        return False
    allowed = {u.strip() for u in settings.oauth_allowed_redirect_uris.split(",") if u.strip()}
    if uri in allowed:
        return True
    try:
        parts = urlsplit(uri)
        host = parts.hostname
    except ValueError:
        return False
    # Backslashes and userinfo are parsed differently by browsers
    if "\\" in uri or "@" in parts.netloc:
        return False
    return parts.scheme == "http" and host in {"localhost", "127.0.0.1"}


@router.post("/register", status_code=201)
async def register_client(
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    body = await request.json()
    name = body.get("client_name", "Claude Desktop")
    redirect_uris = body.get("redirect_uris", [])

    if not redirect_uris:
        raise HTTPException(status_code=400, detail="redirect_uris required")
    if not isinstance(redirect_uris, list) or not all(map(_is_allowed_redirect_uri, redirect_uris)):
        raise HTTPException(status_code=400, detail="invalid_redirect_uri")

    svc = OAuthService(db)
    client = await svc.register_client(name, redirect_uris)
    await db.commit()

    base = str(request.base_url).rstrip("/")
    return {
        "client_id": client.client_id,
        "client_name": client.name,
        "redirect_uris": client.redirect_uris,
        "grant_types": ["authorization_code"],
        "response_types": ["code"],
        "token_endpoint_auth_method": "none",
        "registration_client_uri": f"{base}/oauth/register/{client.client_id}",
    }


# ---------------------------------------------------------------------------
# Authorization endpoint
# ---------------------------------------------------------------------------

# Same cookie as the portal, see frontend/src/lib/i18n/core.ts
LANGUAGE_COOKIE = "arkon_lang"
LANGUAGES = {"vi": "Tiếng Việt", "en": "English"}
LOGIN_TEXTS = {
    "vi": {
        "product": "Trung tâm tri thức",
        "tagline": "Trung tâm điều hành AI doanh nghiệp",
        "sign_in": "Đăng nhập",
        "password": "Mật khẩu",
        "enter_password": "Nhập mật khẩu",
        "footer": "Triển khai nội bộ",
        "wrong_login": "Email hoặc mật khẩu không đúng.",
    },
    "en": {
        "product": "Knowledge Center",
        "tagline": "Enterprise AI Control Center",
        "sign_in": "Sign in",
        "password": "Password",
        "enter_password": "Enter password",
        "footer": "On-Premise Deployment",
        "wrong_login": "Invalid email or password.",
    },
}


def _language(request: Request) -> str:
    """The language chosen by the link on the page, else the one of the portal."""
    for value in (request.query_params.get("lang"), request.cookies.get(LANGUAGE_COOKIE)):
        if value in LANGUAGES:
            return value
    return "vi"


def _login_form(
    client_id: str,
    redirect_uri: str,
    state: str,
    code_challenge: str,
    code_challenge_method: str,
    error: str = "",
    language: str = "vi",
) -> str:
    text = LOGIN_TEXTS[language]
    other = "en" if language == "vi" else "vi"
    other_url = escape("?" + urlencode({
        "client_id": client_id,
        "redirect_uri": redirect_uri,
        "response_type": "code",
        "code_challenge": code_challenge,
        "code_challenge_method": code_challenge_method,
        "state": state,
        "lang": other,
    }), quote=True)
    # These values come from the query string of an anonymous request
    client_id, redirect_uri, state, code_challenge, code_challenge_method, error = (
        escape(v, quote=True)
        for v in (client_id, redirect_uri, state, code_challenge, code_challenge_method, error)
    )
    error_html = f'<p class="error">{error}</p>' if error else ""
    organization = escape(settings.arkon_brand_name.strip(), quote=True)
    title = f"{organization} - {text['product']}" if organization else text["product"]
    # Without a brand the API may run on an address that serves no images
    icon_html = '<link rel="icon" href="/brand/icon.png">' if organization else ""
    logo_html = f'<img src="/brand/logo.png" alt="{organization}">' if organization else ""
    return f"""<!DOCTYPE html>
<html lang="{language}">
<head>
  <meta charset="UTF-8">
  <meta name="viewport" content="width=device-width, initial-scale=1.0">
  <title>{title} — {text['sign_in']}</title>
  {icon_html}
  <link rel="preconnect" href="https://fonts.googleapis.com">
  <link rel="preconnect" href="https://fonts.gstatic.com" crossorigin>
  <link href="https://fonts.googleapis.com/css2?family=Be+Vietnam+Pro:wght@600&family=Manrope:wght@400;500;600&display=swap" rel="stylesheet">
  <style>
    *, *::before, *::after {{ box-sizing: border-box; margin: 0; padding: 0; }}
    body {{
      min-height: 100vh;
      display: flex;
      align-items: center;
      justify-content: center;
      background: #f5f8fb;
      font-family: 'Manrope', ui-sans-serif, system-ui, sans-serif;
      color: #1b2a38;
    }}
    .wrap {{
      width: 100%;
      max-width: 420px;
      padding: 0 24px;
    }}
    .brand {{
      text-align: center;
      margin-bottom: 32px;
    }}
    .brand img {{ height: 96px; width: auto; margin-bottom: 16px; }}
    .brand h1 {{
      font-family: 'Be Vietnam Pro', ui-sans-serif, system-ui, sans-serif;
      font-size: 28px;
      font-weight: 600;
      color: #1b2a38;
      line-height: 1.2;
      margin-bottom: 6px;
    }}
    .brand p {{
      font-size: 13px;
      color: #4a5b6b;
    }}
    .card {{
      background: #ffffff;
      border: 1px solid #d5dee7;
      border-radius: 14px;
      padding: 36px 32px;
      box-shadow: 0 2px 12px rgba(27,42,56,0.06);
    }}
    .card h2 {{
      font-family: 'Be Vietnam Pro', ui-sans-serif, system-ui, sans-serif;
      font-size: 20px;
      font-weight: 600;
      color: #1b2a38;
      margin-bottom: 24px;
    }}
    label {{
      display: block;
      font-size: 13px;
      font-weight: 500;
      color: #4a5b6b;
      margin-bottom: 6px;
    }}
    input[type=email], input[type=password] {{
      width: 100%;
      padding: 10px 14px;
      background: #ffffff;
      border: 1px solid #7b8ea0;
      border-radius: 8px;
      color: #1b2a38;
      font-family: 'Manrope', sans-serif;
      font-size: 14px;
      margin-bottom: 18px;
      outline: none;
      transition: border-color 0.15s, box-shadow 0.15s;
    }}
    input:focus {{
      border-color: #165d9a;
      box-shadow: 0 0 0 3px rgba(22,93,154,0.25);
    }}
    .error {{
      background: #fdecec;
      border: 1px solid #e9a9a9;
      color: #b91c1c;
      border-radius: 8px;
      padding: 10px 14px;
      font-size: 13px;
      margin-bottom: 18px;
    }}
    button {{
      width: 100%;
      padding: 11px;
      background: #165d9a;
      border: none;
      border-radius: 8px;
      color: #fff;
      font-family: 'Manrope', sans-serif;
      font-size: 14px;
      font-weight: 600;
      cursor: pointer;
      transition: background 0.15s;
      margin-top: 4px;
    }}
    button:hover {{ background: #124c7e; }}
    .footer {{
      text-align: center;
      font-size: 12px;
      color: #4a5b6b;
      margin-top: 20px;
    }}
    .footer a {{ color: #165d9a; }}
  </style>
</head>
<body>
  <div class="wrap">
    <div class="brand">
      {logo_html}
      <h1>{text['product']}</h1>
      <p>{text['tagline']}</p>
    </div>
    <div class="card">
      <h2>{text['sign_in']}</h2>
      {error_html}
      <form method="post">
        <input type="hidden" name="client_id" value="{client_id}">
        <input type="hidden" name="redirect_uri" value="{redirect_uri}">
        <input type="hidden" name="state" value="{state}">
        <input type="hidden" name="code_challenge" value="{code_challenge}">
        <input type="hidden" name="code_challenge_method" value="{code_challenge_method}">
        <label for="email">Email</label>
        <input id="email" type="email" name="email" placeholder="name@example.com" required autofocus>
        <label for="password">{text['password']}</label>
        <input id="password" type="password" name="password" placeholder="{text['enter_password']}" required>
        <button type="submit">{text['sign_in']}</button>
      </form>
    </div>
    <p class="footer">{text['footer']}</p>
    <p class="footer"><a href="{other_url}" lang="{other}">{LANGUAGES[other]}</a></p>
  </div>
</body>
</html>"""


@router.get("/authorize", response_class=HTMLResponse)
async def authorize_get(
    request: Request,
    client_id: str,
    redirect_uri: str,
    response_type: str,
    code_challenge: str,
    code_challenge_method: str = "S256",
    state: str = "",
    db: AsyncSession = Depends(get_db),
):
    if response_type != "code":
        raise HTTPException(status_code=400, detail="unsupported_response_type")
    if code_challenge_method != "S256":
        raise HTTPException(status_code=400, detail="unsupported_code_challenge_method")

    svc = OAuthService(db)
    client = await svc.get_client(client_id)
    if not client:
        raise HTTPException(status_code=400, detail="invalid_client")
    if redirect_uri not in client.redirect_uris or not _is_allowed_redirect_uri(redirect_uri):
        raise HTTPException(status_code=400, detail="invalid_redirect_uri")

    language = _language(request)
    response = HTMLResponse(_login_form(
        client_id, redirect_uri, state, code_challenge, code_challenge_method, language=language,
    ))
    if request.query_params.get("lang") == language:
        response.set_cookie(
            LANGUAGE_COOKIE, language, max_age=365 * 24 * 3600, path="/", samesite="lax", httponly=True,
        )
    return response


@router.post("/authorize", response_class=HTMLResponse)
async def authorize_post(
    request: Request,
    client_id: str = Form(...),
    redirect_uri: str = Form(...),
    state: str = Form(""),
    code_challenge: str = Form(...),
    code_challenge_method: str = Form("S256"),
    email: str = Form(...),
    password: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    svc = OAuthService(db)
    client = await svc.get_client(client_id)
    if not client or redirect_uri not in client.redirect_uris:
        raise HTTPException(status_code=400, detail="invalid_client")
    if not _is_allowed_redirect_uri(redirect_uri):
        raise HTTPException(status_code=400, detail="invalid_redirect_uri")

    employee = await authenticate_employee(db, email, password)
    if not employee:
        language = _language(request)
        return HTMLResponse(
            content=_login_form(
                client_id, redirect_uri, state, code_challenge, code_challenge_method,
                error=LOGIN_TEXTS[language]["wrong_login"], language=language,
            ),
            status_code=401,
        )

    code = await svc.create_auth_code(
        client_id=client_id,
        employee_id=employee.id,
        redirect_uri=redirect_uri,
        code_challenge=code_challenge,
        code_challenge_method=code_challenge_method,
    )
    await db.commit()

    params = {"code": code}
    if state:
        params["state"] = state
    return RedirectResponse(
        url=f"{redirect_uri}?{urlencode(params)}",
        status_code=302,
    )


# ---------------------------------------------------------------------------
# Token endpoint
# ---------------------------------------------------------------------------

@router.post("/token")
async def token(
    grant_type: str = Form(...),
    code: str = Form(...),
    redirect_uri: str = Form(...),
    client_id: str = Form(...),
    code_verifier: str = Form(...),
    db: AsyncSession = Depends(get_db),
):
    if grant_type != "authorization_code":
        raise HTTPException(status_code=400, detail="unsupported_grant_type")

    svc = OAuthService(db)
    access_token = await svc.exchange_code(
        code=code,
        client_id=client_id,
        redirect_uri=redirect_uri,
        code_verifier=code_verifier,
    )

    return JSONResponse({
        "access_token": access_token,
        "token_type": "bearer",
    })
