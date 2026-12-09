"""/.well-known/mcp.json: what open MCP directories look for on the domain before they list a server."""
from __future__ import annotations

import json
import os
import tempfile
from pathlib import Path

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-wk-"))

from starlette.testclient import TestClient

from cloudhil import siteconf
from cloudhil.app import _hits, app

REPO = Path(__file__).resolve().parent.parent


def test_it_repeats_server_json_under_the_canonical_name():
    saved = (siteconf.canonical(), list(siteconf._aliases))
    siteconf.set_site("https://cloudhil.tech", ["https://cloudhil.com"])
    try:
        with TestClient(app, follow_redirects=False) as client:
            entry = json.loads((REPO / "server.json").read_text(encoding="utf-8"))
            for host in ("cloudhil.tech", "cloudhil.com"):       # never redirected: machines read it
                _hits.clear()
                res = client.get("/.well-known/mcp.json", headers={"host": host})
                assert res.status_code == 200 and res.headers["content-type"].startswith("application/json"), host
                got = res.json()
                assert got["server"]["version"] == entry["version"]
                assert got["server"]["description"] == entry["description"]
                assert got["server"]["endpoints"] == {"streamable-http": "https://cloudhil.tech/mcp"}
                assert got["server"]["homepage"] == "https://cloudhil.tech"
                assert got["install"] == {"remote": "https://cloudhil.tech/mcp", "guide": "https://cloudhil.tech/install.md"}
                assert got["registry"] == {"mcp": entry["name"]}
            _hits.clear()
            assert client.get("/install.md", headers={"host": "cloudhil.tech"}).status_code == 200
    finally:
        siteconf.set_site(*saved)
        _hits.clear()
