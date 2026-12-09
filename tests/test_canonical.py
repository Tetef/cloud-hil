"""Canonical name: substitution in served content, 301 for HTML pages on alias hosts only."""

from __future__ import annotations

import os
import tempfile

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-canon-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import siteconf
from cloudhil.app import _hits, app

COM = "https://cloudhil.com"
TECH = "https://cloudhil.tech"
HTML_PATHS = ("/", "/fr/", "/quickstart", "/fr/quickstart", "/api", "/fr/api", "/privacy", "/terms", "/stats")


@pytest.fixture(autouse=True)
def own_rate_budget():
    _hits.clear()
    yield
    _hits.clear()


@pytest.fixture
def tech():
    saved = (siteconf.canonical(), list(siteconf._aliases))
    siteconf.set_site(TECH, [COM])
    with TestClient(app, follow_redirects=False) as client:
        yield client
    siteconf.set_site(*saved)


def test_html_pages_redirect_from_alias(tech):
    for path in HTML_PATHS:
        res = tech.get(path, headers={"host": "cloudhil.com"})
        assert res.status_code == 301, path
        assert res.headers["location"] == TECH + path


def test_query_string_is_kept(tech):
    res = tech.get("/quickstart?x=1&y=a", headers={"host": "cloudhil.com"})
    assert res.status_code == 301
    assert res.headers["location"] == TECH + "/quickstart?x=1&y=a"


def test_canonical_host_serves_tech_only(tech):
    for path in HTML_PATHS:
        res = tech.get(path, headers={"host": "cloudhil.tech"})
        assert res.status_code == 200, path
        assert TECH in res.text
        assert COM not in res.text.replace("@cloudhil.com", ""), path


def test_unknown_host_is_never_redirected(tech):
    for host in ("127.0.0.1:8090", "testserver"):
        assert tech.get("/", headers={"host": host}).status_code == 200


def test_everything_else_answers_on_both_hosts(tech):
    for host in ("cloudhil.com", "cloudhil.tech"):
        h = {"host": host}
        for path in ("/llms.txt", "/AGENTS.md", "/install.md", "/SKILL.md", "/server.json", "/robots.txt",
                     "/sitemap.xml", "/openapi.json", "/mcp/cloudhil_mcp.py", "/api/v1/health",
                     "/.well-known/ai-plugin.json", "/.well-known/mcp-registry-auth"):
            _hits.clear()
            assert tech.get(path, headers=h).status_code == 200, (host, path)
        res = tech.post("/mcp", json={"jsonrpc": "2.0", "id": 1, "method": "ping"}, headers=h)
        assert res.status_code not in (301, 302, 307, 308), host
        res = tech.post("/api/v1/waitlist", data={}, headers=h)
        assert res.status_code not in (301, 302, 307, 308), host


def test_served_files_use_canonical_name(tech):
    for path in ("/llms.txt", "/llms-full.txt", "/AGENTS.md", "/install.md", "/SKILL.md", "/server.json",
                 "/sitemap.xml", "/robots.txt", "/openapi.json", "/.well-known/ai-plugin.json",
                 "/mcp/cloudhil_mcp.py"):
        _hits.clear()
        body = tech.get(path, headers={"host": "cloudhil.com"}).text
        assert TECH in body, path
        assert COM not in body.replace("@cloudhil.com", ""), path
    # the registry name is not a URL and must not change
    assert "io.github.Tetef/cloudhil" in tech.get("/server.json").text


def test_mcp_instructions_use_canonical_name(tech):
    body = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
            "params": {"protocolVersion": "2025-06-18", "capabilities": {}, "clientInfo": {"name": "t", "version": "1"}}}
    text = tech.post("/mcp", json=body).json()["result"]["instructions"]
    assert TECH + "/AGENTS.md" in text and COM not in text


def test_default_is_com_and_never_redirects():
    assert siteconf.canonical() == COM
    with TestClient(app, follow_redirects=False) as client:
        res = client.get("/", headers={"host": "cloudhil.com"})
        assert res.status_code == 200
        assert COM in res.text
        assert "cloudhil.tech" not in client.get("/llms.txt").text
