"""OAuth 2.1 authorization server for the Cloudhil remote MCP connector."""
from __future__ import annotations

import base64
import hashlib
import json
import re
import secrets
import time
import urllib.parse
from collections import defaultdict, deque
from typing import Annotated
from urllib.parse import urlparse

from fastapi import FastAPI, Form, Header, HTTPException, Request
from fastapi.responses import JSONResponse, RedirectResponse

from cloudhil import __version__, store
from cloudhil.netguard import https_get_public, public_https_url

ISSUER = "https://cloudhil.com"  # the default origin, for a host that is not one of ours
LEGACY_ORIGIN = "https://cloudhil.tinab.com"
TECH_ORIGIN = "https://cloudhil.tech"
RESOURCE = f"{ISSUER}/mcp"
LEGACY_RESOURCE = f"{LEGACY_ORIGIN}/mcp"
TECH_RESOURCE = f"{TECH_ORIGIN}/mcp"
# The only hosts the service names itself with. The Host header of a request is looked up
# in this list; it is never copied into an answer.
_ORIGIN_BY_HOST = {
    "cloudhil.tech": TECH_ORIGIN,
    "cloudhil.com": ISSUER,
    "cloudhil.tinab.com": LEGACY_ORIGIN,
}
# One service under three names: a token or a code issued for one resource name is good for the others.
_RESOURCE_OK = {f"{origin}/mcp" for origin in _ORIGIN_BY_HOST.values()}
AUTHORIZE = f"{ISSUER}/oauth/authorize"
TOKEN = f"{ISSUER}/oauth/token"
REGISTER = f"{ISSUER}/oauth/register"
SCOPE = "cloudhil"
_CIMD_TTL = 3600.0
_cimd_cache: dict[str, tuple[float, dict]] = {}
_LOOPBACK = {"127.0.0.1", "localhost", "::1"}
_reg_hits: dict[str, deque[float]] = defaultdict(deque)
_tok_hits: dict[str, deque[float]] = defaultdict(deque)
_authz_hits: dict[str, deque[float]] = defaultdict(deque)


def origin_for(host_header: str | None) -> str:
    """The origin the service announces for the host a request came to.

    Only a host from the fixed list gives its own origin; any other value (or none)
    gives the default one. The header is compared, never used as it is.
    """
    host = (host_header or "").strip().lower()
    if host.count(":") == 1:
        host = host.split(":", 1)[0]
    return _ORIGIN_BY_HOST.get(host, ISSUER)


def www_authenticate(origin: str = ISSUER) -> str:
    """The WWW-Authenticate challenge of an invalid token, pointing at the resource metadata of that origin."""
    origin = origin if origin in _ORIGIN_BY_HOST.values() else ISSUER
    return (
        'Bearer error="invalid_token", '
        'error_description="The access token is not valid or has expired", '
        f'resource_metadata="{origin}/.well-known/oauth-protected-resource/mcp", '
        f'scope="{SCOPE}"'
    )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def pkce_s256(verifier: str) -> str:
    return _b64url(hashlib.sha256(verifier.encode("ascii")).digest())


def _same_resource(stored: str, presented: str) -> bool:
    """True when both values are the same MCP resource, including the old host."""
    a = (stored or "").rstrip("/")
    b = (presented or "").rstrip("/")
    if a == b:
        return True
    return a in _RESOURCE_OK and b in _RESOURCE_OK


def redirect_uri_ok(allowed: list[str], requested: str) -> bool:
    if not requested or not allowed:
        return False
    if requested in allowed:
        return True
    req = urlparse(requested)
    if req.scheme != "http":
        return False
    host = (req.hostname or "").lower()
    if host not in _LOOPBACK:
        return False
    req_path = req.path or "/"
    for item in allowed:
        got = urlparse(item)
        if got.scheme != "http":
            continue
        ah = (got.hostname or "").lower()
        if ah not in _LOOPBACK:
            continue
        if (got.path or "/") != req_path:
            continue
        if host == ah or {host, ah} <= {"127.0.0.1", "localhost"}:
            return True
    return False


def _fetch_cimd(url: str) -> dict | None:
    now = time.monotonic()
    hit = _cimd_cache.get(url)
    if hit and now - hit[0] < _CIMD_TTL:
        return hit[1]
    if not public_https_url(url):
        return None
    try:
        raw = https_get_public(
            url,
            timeout=8,
            max_bytes=65536,
            user_agent=f"cloudhil-oauth/{__version__}",
            extra_headers={"Accept": "application/json"},
        )
    except ValueError:
        return None
    try:
        doc = json.loads(raw.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        return None
    if not isinstance(doc, dict) or doc.get("client_id") != url:
        return None
    uris = doc.get("redirect_uris")
    if not isinstance(uris, list) or not all(isinstance(u, str) for u in uris):
        return None
    _cimd_cache[url] = (now, doc)
    return doc


def resolve_client(client_id: str) -> dict | None:
    if not client_id:
        return None
    row = store.oauth_client_get(client_id)
    if row:
        return row
    if client_id.startswith("https://"):
        doc = _fetch_cimd(client_id)
        if not doc:
            return None
        uris = [u for u in doc["redirect_uris"] if isinstance(u, str)][:16]
        existing = store.oauth_client_get(client_id)
        if not existing:
            store.oauth_client_insert(
                client_id,
                uris,
                client_name=str(doc.get("client_name") or "Claude")[:120],
                token_endpoint_auth_method="none",
                cimd=True,
            )
        return store.oauth_client_get(client_id)
    return None


def protected_resource_metadata(origin: str = ISSUER) -> dict:
    return {
        "resource": f"{origin}/mcp",
        "authorization_servers": [origin],
        "bearer_methods_supported": ["header"],
        "scopes_supported": [SCOPE],
    }


def authorization_server_metadata(origin: str = ISSUER) -> dict:
    return {
        "issuer": origin,
        "authorization_endpoint": f"{origin}/oauth/authorize",
        "token_endpoint": f"{origin}/oauth/token",
        "registration_endpoint": f"{origin}/oauth/register",
        "revocation_endpoint": f"{origin}/oauth/revoke",
        "scopes_supported": [SCOPE, "offline_access"],
        "response_types_supported": ["code"],
        "grant_types_supported": ["authorization_code", "refresh_token"],
        "token_endpoint_auth_methods_supported": ["none", "client_secret_post", "client_secret_basic"],
        "code_challenge_methods_supported": ["S256"],
        "client_id_metadata_document_supported": True,
        "resource_indicators_supported": True,
    }


def _json(payload: dict, status: int = 200) -> JSONResponse:
    return JSONResponse(
        payload,
        status_code=status,
        headers={"Cache-Control": "no-store", "Pragma": "no-cache"},
    )


def _oauth_error(error: str, description: str, status: int = 400) -> JSONResponse:
    return _json({"error": error, "error_description": description}, status)


def _basic_client(authorization: str | None) -> tuple[str, str]:
    if not authorization or not authorization.lower().startswith("basic "):
        return "", ""
    try:
        raw = base64.b64decode(authorization.split(" ", 1)[1].strip()).decode("utf-8")
    except (ValueError, UnicodeDecodeError):
        return "", ""
    cid, _, secret = raw.partition(":")
    return urllib.parse.unquote(cid), urllib.parse.unquote(secret)


def _client_auth(
    client_id: str,
    client_secret: str,
    authorization: str | None,
) -> dict | None:
    basic_id, basic_secret = _basic_client(authorization)
    cid = basic_id or client_id
    secret = basic_secret or client_secret
    row = resolve_client(cid)
    if not row:
        return None
    method = row.get("token_endpoint_auth_method") or "none"
    if method == "none" or not row.get("client_secret_hash"):
        return row if cid == row["client_id"] else None
    if not secret or not store.oauth_client_secret_ok(row["client_id"], secret):
        return None
    return row


def _oauth_rate(request: Request, bucket: dict, limit: int):
    from cloudhil.app import _client_ip, _rate_bucket

    try:
        _rate_bucket(bucket, _client_ip(request), limit, 60.0)
    except HTTPException:
        return True
    return False


def _html_err(request, templates, message: str, status: int = 400):
    return templates.TemplateResponse(
        request,
        "oauth_error.html",
        {"message": message, "version": __version__},
        status_code=status,
    )


def _safe_redirect(client: dict | None, redirect_uri: str, params: dict) -> RedirectResponse | None:
    allowed = (client or {}).get("redirect_uris") or []
    if not redirect_uri_ok(allowed, redirect_uri):
        return None
    dest = redirect_uri + ("&" if "?" in redirect_uri else "?") + urllib.parse.urlencode(params)
    return RedirectResponse(dest, status_code=302)


def mount(app: FastAPI) -> None:
    from cloudhil.app import CONTACT_EMAIL, _csrf_set, templates

    @app.get("/.well-known/oauth-protected-resource")
    @app.get("/.well-known/oauth-protected-resource/mcp")
    def oauth_prm(request: Request):
        return JSONResponse(
            protected_resource_metadata(origin_for(request.headers.get("host"))),
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.get("/.well-known/oauth-authorization-server")
    def oauth_as(request: Request):
        return JSONResponse(
            authorization_server_metadata(origin_for(request.headers.get("host"))),
            headers={"Cache-Control": "public, max-age=300"},
        )

    @app.post("/oauth/register")
    async def oauth_register(request: Request):
        if _oauth_rate(request, _reg_hits, 20):
            return _oauth_error("temporarily_unavailable", "rate limit", 429)
        try:
            body = await request.json()
        except Exception:
            return _oauth_error("invalid_client_metadata", "JSON object required")
        if not isinstance(body, dict):
            return _oauth_error("invalid_client_metadata", "JSON object required")
        uris = body.get("redirect_uris") or []
        if not isinstance(uris, list) or not uris or not all(isinstance(u, str) and u for u in uris):
            return _oauth_error("invalid_redirect_uri", "redirect_uris required")
        if len(uris) > 16:
            return _oauth_error("invalid_redirect_uri", "too many redirect_uris")
        for uri in uris:
            parsed = urlparse(uri)
            if parsed.scheme not in {"https", "http"}:
                return _oauth_error("invalid_redirect_uri", "https or loopback http only")
            host = (parsed.hostname or "").lower()
            if parsed.scheme == "http" and host not in _LOOPBACK:
                return _oauth_error("invalid_redirect_uri", "http is only for loopback")
            if parsed.scheme == "https" and host in _LOOPBACK:
                return _oauth_error("invalid_redirect_uri", "loopback must be http")
        method = (body.get("token_endpoint_auth_method") or "none").strip()
        if method not in {"none", "client_secret_post", "client_secret_basic"}:
            method = "none"
        client_id = "chc_" + secrets.token_urlsafe(18)
        secret = None
        if method != "none":
            secret = "chs_" + secrets.token_urlsafe(24)
        store.oauth_client_insert(
            client_id,
            [u.strip() for u in uris],
            client_secret=secret,
            client_name=str(body.get("client_name") or "")[:120],
            token_endpoint_auth_method=method,
        )
        out = {
            "client_id": client_id,
            "client_id_issued_at": int(time.time()),
            "redirect_uris": uris,
            "token_endpoint_auth_method": method,
            "grant_types": ["authorization_code", "refresh_token"],
            "response_types": ["code"],
            "client_name": str(body.get("client_name") or "")[:120],
        }
        if secret:
            out["client_secret"] = secret
        return JSONResponse(out, status_code=201)

    @app.get("/oauth/authorize")
    def oauth_authorize_get(
        request: Request,
        response_type: str = "",
        client_id: str = "",
        redirect_uri: str = "",
        state: str = "",
        scope: str = "",
        code_challenge: str = "",
        code_challenge_method: str = "",
        resource: str = "",
    ):
        token = secrets.token_urlsafe(18)
        if _oauth_rate(request, _authz_hits, 60):
            return _html_err(request, templates, "too many sign-in attempts, wait a minute", 429)
        err = _authorize_validate(
            response_type,
            client_id,
            redirect_uri,
            code_challenge,
            code_challenge_method,
            resource,
        )
        if err:
            return _html_err(request, templates, err, 400)
        client = resolve_client(client_id)
        host = urlparse(client_id).hostname if client_id.startswith("https://") else None
        app_name = host or (client or {}).get("client_name") or "the application"
        resp = templates.TemplateResponse(
            request,
            "oauth_consent.html",
            {
                "version": __version__,
                "csrf": token,
                "client_id": client_id,
                "redirect_uri": redirect_uri,
                "state": state,
                "scope": scope or SCOPE,
                "resource": resource or f"{origin_for(request.headers.get('host'))}/mcp",
                "code_challenge": code_challenge,
                "app_name": app_name,
                "contact": CONTACT_EMAIL,
            },
        )
        _csrf_set(resp, token)
        return resp

    @app.post("/oauth/authorize")
    def oauth_authorize_post(
        request: Request,
        client_id: Annotated[str, Form()] = "",
        redirect_uri: Annotated[str, Form()] = "",
        state: Annotated[str, Form()] = "",
        scope: Annotated[str, Form()] = "",
        resource: Annotated[str, Form()] = "",
        code_challenge: Annotated[str, Form()] = "",
        csrf: Annotated[str, Form()] = "",
        allow: Annotated[str, Form()] = "",
    ):
        if _oauth_rate(request, _authz_hits, 30):
            return _html_err(request, templates, "too many sign-in attempts, wait a minute", 429)
        cookie = request.cookies.get("csrf") or ""
        if not csrf or not cookie or not secrets.compare_digest(cookie, csrf):
            return _html_err(request, templates, "session expired, reload the page", 403)
        err = _authorize_validate(
            "code",
            client_id,
            redirect_uri,
            code_challenge,
            "S256",
            resource,
        )
        if err:
            return _html_err(request, templates, err, 400)
        client = resolve_client(client_id)
        if allow.strip().lower() not in {"1", "allow", "yes"}:
            params = {"error": "access_denied"}
            if state:
                params["state"] = state
            bounced = _safe_redirect(client, redirect_uri, params)
            if bounced is None:
                return _html_err(request, templates, "redirect_uri is not registered", 400)
            return bounced
        key = store.key_create("claude-connector")
        key_hash = store.key_digest(key) or ""
        code = "cho_" + secrets.token_urlsafe(24)
        store.oauth_code_insert(
            code,
            client_id=client_id,
            redirect_uri=redirect_uri,
            code_challenge=code_challenge,
            resource=(resource or f"{origin_for(request.headers.get('host'))}/mcp").rstrip("/"),
            key_hash=key_hash,
        )
        store.event("oauth_consent", "/oauth/authorize", 200, None, {"client": client_id[:80]})
        params = {"code": code}
        if state:
            params["state"] = state
        bounced = _safe_redirect(client, redirect_uri, params)
        if bounced is None:
            return _html_err(request, templates, "redirect_uri is not registered", 400)
        return bounced

    @app.post("/oauth/token")
    async def oauth_token(
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
    ):
        if _oauth_rate(request, _tok_hits, 60):
            return _oauth_error("temporarily_unavailable", "rate limit", 429)
        form = dict(await request.form())
        grant = str(form.get("grant_type") or "")
        client_id = str(form.get("client_id") or "")
        client_secret = str(form.get("client_secret") or "")
        row = _client_auth(client_id, client_secret, authorization)
        if not row:
            return _oauth_error("invalid_client", "unknown client", 401)
        if grant == "authorization_code":
            return _token_code(row, form)
        if grant == "refresh_token":
            return _token_refresh(row, form)
        return _oauth_error("unsupported_grant_type", "authorization_code or refresh_token")

    @app.post("/oauth/revoke")
    async def oauth_revoke(
        request: Request,
        authorization: Annotated[str | None, Header()] = None,
    ):
        if _oauth_rate(request, _tok_hits, 30):
            return _oauth_error("temporarily_unavailable", "rate limit", 429)
        form = dict(await request.form())
        client_id = str(form.get("client_id") or "")
        client_secret = str(form.get("client_secret") or "")
        if not _client_auth(client_id, client_secret, authorization):
            return _oauth_error("invalid_client", "unknown client", 401)
        token = str(form.get("token") or "")
        store.oauth_revoke(token)
        return JSONResponse({}, status_code=200)


def _authorize_validate(
    response_type: str,
    client_id: str,
    redirect_uri: str,
    code_challenge: str,
    code_challenge_method: str,
    resource: str,
) -> str | None:
    if response_type != "code":
        return "response_type must be code"
    client = resolve_client(client_id)
    if not client:
        return "unknown client"
    if not redirect_uri_ok(client.get("redirect_uris") or [], redirect_uri):
        return "redirect_uri is not registered"
    if (code_challenge_method or "S256") != "S256":
        return "code_challenge_method must be S256"
    if not code_challenge or len(code_challenge) < 43 or len(code_challenge) > 128:
        return "PKCE S256 code_challenge required"
    if not re.fullmatch(r"[A-Za-z0-9_-]+", code_challenge):
        return "PKCE S256 code_challenge required"
    res = (resource or RESOURCE).rstrip("/")
    if res not in _RESOURCE_OK:
        return f"resource must be {TECH_RESOURCE} (or {RESOURCE})"
    return None


def _token_code(client: dict, form: dict) -> JSONResponse:
    code = str(form.get("code") or "")
    redirect_uri = str(form.get("redirect_uri") or "")
    verifier = str(form.get("code_verifier") or "")
    resource = str(form.get("resource") or RESOURCE).rstrip("/")
    row = store.oauth_code_take(code)
    if not row:
        return _oauth_error("invalid_grant", "code is invalid or expired")
    if row["client_id"] != client["client_id"]:
        return _oauth_error("invalid_grant", "code was issued to another client")
    if row["redirect_uri"] != redirect_uri:
        return _oauth_error("invalid_grant", "redirect_uri mismatch")
    if not verifier or pkce_s256(verifier) != row["code_challenge"]:
        return _oauth_error("invalid_grant", "PKCE verification failed")
    if not _same_resource(row["resource"], resource):
        return _oauth_error("invalid_grant", "resource mismatch")
    return _issue_tokens(client["client_id"], row["key_hash"], row["resource"])


def _token_refresh(client: dict, form: dict) -> JSONResponse:
    refresh = str(form.get("refresh_token") or "")
    resource = str(form.get("resource") or "").rstrip("/")
    row = store.oauth_refresh_take(refresh, client_id=client["client_id"])
    if not row:
        return _oauth_error("invalid_grant", "refresh token is invalid or expired")
    if resource and not _same_resource(row["resource"], resource):
        return _oauth_error("invalid_grant", "resource mismatch")
    return _issue_tokens(row["client_id"], row["key_hash"], row["resource"])


def _issue_tokens(client_id: str, key_hash: str, resource: str) -> JSONResponse:
    access = "cht_" + secrets.token_urlsafe(32)
    refresh = "chr_" + secrets.token_urlsafe(32)
    store.oauth_token_insert(
        access,
        refresh,
        client_id=client_id,
        key_hash=key_hash,
        resource=resource,
    )
    return _json(
        {
            "access_token": access,
            "token_type": "Bearer",
            "expires_in": 3600,
            "refresh_token": refresh,
            "scope": SCOPE,
        }
    )
