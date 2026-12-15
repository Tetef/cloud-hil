"""The optional OAuth connection names the host it was reached on, from a fixed list only."""
from __future__ import annotations

import base64
import hashlib
import os
import re
import tempfile
from urllib.parse import parse_qs, urlparse

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-oauthhost-"))

import pytest  # noqa: E402
from starlette.testclient import TestClient  # noqa: E402

from cloudhil import store  # noqa: E402
from cloudhil.app import _hits, app  # noqa: E402
from cloudhil.oauth import RESOURCE, TECH_RESOURCE, _same_resource, origin_for  # noqa: E402

REDIRECT = "https://claude.ai/api/mcp/auth_callback"


@pytest.fixture()
def client():
    with TestClient(app, follow_redirects=False) as c:
        _hits.clear()
        yield c
    _hits.clear()


def _pkce():
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(b"=").decode("ascii")
    return verifier, challenge


def test_origin_comes_from_a_fixed_list_never_from_the_header():
    assert origin_for("cloudhil.tech") == "https://cloudhil.tech"
    assert origin_for("CloudHIL.tech:443") == "https://cloudhil.tech"
    assert origin_for("cloudhil.com") == "https://cloudhil.com"
    assert origin_for("cloudhil.tinab.com") == "https://cloudhil.tinab.com"
    for other in ("evil.example", "cloudhil.tech.evil.example", "", None, "cloudhil.tech@evil.example"):
        assert origin_for(other) == "https://cloudhil.com"


def test_well_known_documents_follow_the_host(client):
    for host, origin in (("cloudhil.tech", "https://cloudhil.tech"), ("cloudhil.com", "https://cloudhil.com")):
        for path in ("/.well-known/oauth-protected-resource", "/.well-known/oauth-protected-resource/mcp"):
            body = client.get(path, headers={"host": host}).json()
            assert body["resource"] == origin + "/mcp"
            assert body["authorization_servers"] == [origin]
        asv = client.get("/.well-known/oauth-authorization-server", headers={"host": host}).json()
        assert asv["issuer"] == origin
        for key in ("authorization_endpoint", "token_endpoint", "registration_endpoint", "revocation_endpoint"):
            assert asv[key].startswith(origin + "/oauth/"), key
    odd = client.get("/.well-known/oauth-authorization-server", headers={"host": "evil.example"}).json()
    assert odd["issuer"] == "https://cloudhil.com"
    assert "evil" not in str(odd)


def test_resource_names_are_ours_only():
    assert _same_resource(TECH_RESOURCE, RESOURCE)
    assert _same_resource("https://cloudhil.tinab.com/mcp", TECH_RESOURCE)
    assert not _same_resource(TECH_RESOURCE, "https://evil.example/mcp")
    assert not _same_resource(TECH_RESOURCE, "https://cloudhil.tech.evil.example/mcp")


def _connect(client, host: str, resource: str):
    verifier, challenge = _pkce()
    h = {"host": host}
    reg = client.post("/oauth/register", json={"client_name": "t", "redirect_uris": [REDIRECT]}, headers=h)
    assert reg.status_code == 201, reg.text
    cid = reg.json()["client_id"]
    params = {"response_type": "code", "client_id": cid, "redirect_uri": REDIRECT, "state": "s",
              "code_challenge": challenge, "code_challenge_method": "S256", "resource": resource}
    page = client.get("/oauth/authorize", params=params, headers=h)
    assert page.status_code == 200, page.text
    csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
    client.cookies.set("csrf", csrf)
    allow = client.post("/oauth/authorize", headers=h, data={
        "csrf": csrf, "client_id": cid, "redirect_uri": REDIRECT, "state": "s", "scope": "cloudhil",
        "resource": resource, "code_challenge": challenge, "allow": "allow"})
    assert allow.status_code == 302, allow.text
    code = parse_qs(urlparse(allow.headers["location"]).query)["code"][0]
    tok = client.post("/oauth/token", headers=h, data={
        "grant_type": "authorization_code", "code": code, "redirect_uri": REDIRECT, "client_id": cid,
        "code_verifier": verifier, "resource": resource})
    assert tok.status_code == 200, tok.text
    return tok.json()["access_token"]


def test_a_connector_set_on_the_tech_address_connects_and_its_token_is_good_on_both_names(client):
    access = _connect(client, "cloudhil.tech", TECH_RESOURCE)
    assert store.oauth_access_key_hash(access, resource=TECH_RESOURCE)
    assert store.oauth_access_key_hash(access, resource=RESOURCE)
    assert not store.oauth_access_key_hash(access, resource="https://evil.example/mcp")


def test_the_com_connection_still_works(client):
    access = _connect(client, "cloudhil.com", RESOURCE)
    assert store.oauth_access_key_hash(access, resource=TECH_RESOURCE)


def test_a_foreign_resource_is_refused(client):
    h = {"host": "cloudhil.tech"}
    reg = client.post("/oauth/register", json={"redirect_uris": [REDIRECT]}, headers=h).json()
    _, challenge = _pkce()
    page = client.get("/oauth/authorize", headers=h, params={
        "response_type": "code", "client_id": reg["client_id"], "redirect_uri": REDIRECT,
        "code_challenge": challenge, "resource": "https://evil.example/mcp"})
    assert page.status_code == 400


def test_an_invalid_token_challenge_points_at_the_host_asked(client):
    body = {"jsonrpc": "2.0", "id": 1, "method": "tools/call",
            "params": {"name": "get_job", "arguments": {"job_id": "ab" * 8}}}
    for host in ("cloudhil.tech", "cloudhil.com"):
        res = client.post("/mcp", json=body, headers={"host": host, "authorization": "Bearer cht_" + "Z" * 32})
        assert res.status_code == 401
        assert f"https://{host}/.well-known/oauth-protected-resource/mcp" in res.headers["www-authenticate"]
