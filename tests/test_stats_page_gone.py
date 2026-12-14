"""The public /stats page is gone (2026-12-14); the counters API stays, without the administration kinds."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-stats-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import store
from cloudhil.app import _hits, app


@pytest.fixture(autouse=True)
def own_rate_budget():
    _hits.clear()
    yield
    _hits.clear()


def test_stats_page_is_gone_and_unlisted():
    with TestClient(app, follow_redirects=False) as client:
        for path in ("/stats", "/fr/stats", "/stats?token=x"):
            assert client.get(path, headers={"accept": "text/html"}).status_code == 404, path
        sitemap = client.get("/sitemap.xml").text
        assert "/stats" not in sitemap
        for path in ("/", "/fr/", "/api", "/quickstart"):
            assert 'href="/stats' not in client.get(path).text
            assert 'href="/fr/stats' not in client.get(path).text


def test_counters_api_stays_without_administration_kinds():
    store.event("admin_login_fail", "/admin/login", 401, None, {})
    store.event("flash", "/api/v1/jobs/flash", 200, None, {})
    with TestClient(app) as client:
        body = client.get("/api/v1/stats").json()
    assert {"events", "waitlist", "agent_keys", "jobs", "by_kind"} <= set(body)
    assert "recent" not in body
    assert body["by_kind"].get("flash", 0) >= 1
    assert not [kind for kind in body["by_kind"] if kind.startswith("admin_")]
