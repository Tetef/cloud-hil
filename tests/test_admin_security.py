from __future__ import annotations

import os
import tempfile

_TMP = tempfile.mkdtemp(prefix="cloudhil-admin-")
os.environ["CLOUDHIL_DATA"] = _TMP

import pytest
from starlette.testclient import TestClient

from cloudhil import store
from cloudhil.app import ADMIN_COOKIE, _admin_login_fails, app


@pytest.fixture(autouse=True)
def clean_rate_limit():
    store.init()
    _admin_login_fails.clear()
    yield
    _admin_login_fails.clear()


def test_docs_closed_and_openapi_public_in_prod():
    with TestClient(app, base_url="https://cloudhil.com") as client:
        # Swagger UI and ReDoc stay closed; /docs points to the API page, written from the schema.
        for closed in ("/redoc", "/api/docs", "/api/redoc"):
            assert client.get(closed).status_code == 404, closed
        for old, target in (("/docs", "/api"), ("/fr/docs", "/fr/api")):
            r = client.get(old, follow_redirects=False)
            assert r.status_code == 302 and r.headers["location"] == target
        # Read-only schema is public and lists no admin route.
        schema = client.get("/openapi.json")
        assert schema.status_code == 200
        paths = schema.json()["paths"]
        assert "/api/v1/jobs/flash" in paths
        assert not [p for p in paths if p.startswith("/admin")]


def test_admin_routes_require_auth():
    with TestClient(app, base_url="https://cloudhil.com") as client:
        # API requests without cookie / token return 401
        r_admin = client.get("/admin", headers={"Accept": "application/json"})
        assert r_admin.status_code == 401

        r_quar = client.get("/admin/quarantine", headers={"Accept": "application/json"})
        assert r_quar.status_code == 401

        # HTML requests without cookie redirect to /admin/login (302)
        r_html = client.get("/admin", headers={"Accept": "text/html"}, follow_redirects=False)
        assert r_html.status_code == 302
        assert r_html.headers["location"] == "/admin/login"


def test_admin_login_rate_limiter_and_cookie(monkeypatch):
    # Mock store.admin_token()
    monkeypatch.setattr(store, "admin_token", lambda: "super-secret-admin-token")
    with TestClient(app, base_url="https://cloudhil.com") as client:
        # 4 failed attempts return 401
        for i in range(4):
            r = client.post("/admin/login", data={"password": "wrong-password"})
            assert r.status_code == 401, f"Attempt {i+1} should be 401"

        # 5th failed attempt triggers 429 lockout
        r5 = client.post("/admin/login", data={"password": "wrong-password"})
        assert r5.status_code == 429

        # 6th attempt remains locked out (429)
        r6 = client.post("/admin/login", data={"password": "super-secret-admin-token"})
        assert r6.status_code == 429

        # Accessing /admin is also blocked by lockout
        r_admin = client.get("/admin")
        assert r_admin.status_code == 429

        # Clear lockout and test successful login
        _admin_login_fails.clear()
        r_success = client.post("/admin/login", data={"password": "super-secret-admin-token"}, follow_redirects=False)
        assert r_success.status_code in (200, 303)

        # Check session cookie attributes
        set_cookie = r_success.headers.get("set-cookie", "")
        assert ADMIN_COOKIE in set_cookie
        assert "httponly" in set_cookie.lower()
        assert "secure" in set_cookie.lower()
        assert "samesite=lax" in set_cookie.lower()
