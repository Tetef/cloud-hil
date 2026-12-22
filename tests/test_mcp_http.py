"""Remote Streamable HTTP MCP + OAuth (no Pi, no network flash)."""
from __future__ import annotations

import base64
import json
import hashlib
import os
import re
import tempfile
import unittest
from unittest.mock import patch
from urllib.parse import parse_qs, urlparse

_TMP = tempfile.mkdtemp(prefix="cloudhil-mcp-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import store  # noqa: E402
from cloudhil.app import app  # noqa: E402
from cloudhil.mcp_http import _elf_from_args, _origin_ok  # noqa: E402
from cloudhil.netguard import https_get_public, ip_blocked, public_https_url  # noqa: E402
from cloudhil.oauth import LEGACY_RESOURCE, RESOURCE, _fetch_cimd, _same_resource, redirect_uri_ok  # noqa: E402


def _pkce() -> tuple[str, str]:
    verifier = base64.urlsafe_b64encode(os.urandom(32)).rstrip(b"=").decode("ascii")
    challenge = base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest()).rstrip(
        b"="
    ).decode("ascii")
    return verifier, challenge


class McpHttpTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app, base_url="https://cloudhil.com")
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def _mcp(self, method, params=None, *, sid=None, token=None, origin=None, rpc_id=1):
        headers = {
            "Accept": "application/json, text/event-stream",
            "Content-Type": "application/json",
        }
        if sid:
            headers["Mcp-Session-Id"] = sid
        if token:
            headers["Authorization"] = f"Bearer {token}"
        if origin:
            headers["Origin"] = origin
        body = {"jsonrpc": "2.0", "id": rpc_id, "method": method, "params": params or {}}
        return self.client.post("/mcp", json=body, headers=headers)

    def test_head_root_ok(self):
        resp = self.client.head("/")
        self.assertEqual(resp.status_code, 200)
        self.assertEqual(resp.content, b"")

    def test_server_json_llms_full_registry_proof_and_indexnow_key(self):
        from cloudhil import __version__
        from cloudhil import app as appmod

        sj = self.client.get("/server.json")
        self.assertEqual(sj.status_code, 200)
        self.assertEqual(sj.json()["name"], "io.github.Tetef/cloudhil")
        self.assertEqual(sj.json()["version"], __version__)
        full = self.client.get("/llms-full.txt")
        self.assertEqual(full.status_code, 200)
        self.assertTrue(full.headers["content-type"].startswith("text/plain"))
        for mark in ("https://cloudhil.com/install.md", "https://cloudhil.com/AGENTS.md", "https://cloudhil.com/quickstart -->"):
            self.assertIn(mark, full.text)
        self.assertNotIn("<div", full.text)
        proof = self.client.get("/.well-known/mcp-registry-auth")
        self.assertTrue(proof.text.startswith("v=MCPv1; k=ed25519; p="))
        claim = appmod.REPO / "config" / "glama.json"
        glama = self.client.get("/.well-known/glama.json")
        self.assertEqual(glama.status_code, 200 if claim.is_file() else 404)
        if claim.is_file():
            self.assertTrue(glama.json()["claim"].startswith("glama_claim_"))
        key = self.client.get(f"/{appmod.INDEXNOW_KEY}.txt")
        self.assertEqual(key.text, appmod.INDEXNOW_KEY)

    def test_stdio_py_still_served(self):
        resp = self.client.get("/mcp/cloudhil_mcp.py")
        self.assertEqual(resp.status_code, 200)
        self.assertIn(b"list_boards", resp.content)

    def test_install_md_and_quickstart(self):
        install = self.client.get("/install.md")
        self.assertEqual(install.status_code, 200)
        self.assertIn("text/markdown", install.headers.get("content-type", ""))
        text = install.text
        self.assertIn("https://cloudhil.tech/mcp", text)
        self.assertNotIn("DAILY_LIMIT", text)
        self.assertNotIn("paywithprompt", text.lower())
        self.assertIn("/api/v1/jobs/flash", text)
        self.assertIn("nucleo-f4", text)
        self.assertNotIn("twine.pypirc", text)
        page = self.client.get("/quickstart")
        self.assertEqual(page.status_code, 200)
        self.assertIn("text/html", page.headers.get("content-type", ""))
        self.assertIn("nucleo-f4", page.text)
        self.assertIn("/install.md", page.text)
        self.assertIn("5 minutes", page.text)
        src = self.client.get("/hello/src/hello.c")
        self.assertEqual(src.status_code, 200)
        self.assertIn("Reset_Handler", src.text)
        ld = self.client.get("/hello/src/f4.ld")
        self.assertEqual(ld.status_code, 200)
        self.assertIn("0x08000000", ld.text)
        self.assertEqual(self.client.get("/hello/src/twine.pypirc").status_code, 404)
        self.assertEqual(self.client.get("/hello/src/../mcp/twine.pypirc").status_code, 404)
        leaked = self.client.get("/mcp/twine.pypirc")
        self.assertEqual(leaked.status_code, 404)
        root_leak = self.client.get("/twine.pypirc")
        self.assertEqual(root_leak.status_code, 404)
        site = self.client.get("/sitemap.xml")
        self.assertIn("/install.md", site.text)
        self.assertIn("/quickstart", site.text)
        robots = self.client.get("/robots.txt")
        self.assertIn("/install.md", robots.text)
        self.assertIn("/quickstart", robots.text)

    def test_privacy_page(self):
        resp = self.client.get("/privacy")
        self.assertEqual(resp.status_code, 200)
        self.assertIn("hashed", resp.text.lower())
        self.assertIn("https://cloudhil.com/mcp", resp.text)

    def test_well_known(self):
        prm = self.client.get("/.well-known/oauth-protected-resource/mcp")
        self.assertEqual(prm.status_code, 200)
        self.assertEqual(prm.json()["resource"], RESOURCE)
        self.assertEqual(prm.json()["authorization_servers"], ["https://cloudhil.com"])
        root = self.client.get("/.well-known/oauth-protected-resource")
        self.assertEqual(root.json()["resource"], RESOURCE)
        asv = self.client.get("/.well-known/oauth-authorization-server")
        body = asv.json()
        self.assertEqual(body["issuer"], "https://cloudhil.com")
        self.assertEqual(body["authorization_endpoint"], "https://cloudhil.com/oauth/authorize")
        self.assertTrue(body["client_id_metadata_document_supported"])
        self.assertIn("none", body["token_endpoint_auth_methods_supported"])
        self.assertIn("S256", body["code_challenge_methods_supported"])
        self.assertIn("offline_access", body["scopes_supported"])

    def test_initialize_and_tool_annotations(self):
        resp = self._mcp("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        self.assertEqual(resp.status_code, 200)
        sid = resp.headers.get("mcp-session-id")
        self.assertTrue(sid)
        result = resp.json()["result"]
        self.assertEqual(result["serverInfo"]["name"], "cloudhil")
        listed = self._mcp("tools/list", sid=sid)
        names = {t["name"] for t in listed.json()["result"]["tools"]}
        self.assertEqual(names, {"list_boards", "flash_elf", "get_job", "send_feedback"})
        for tool in listed.json()["result"]["tools"]:
            self.assertIn("title", tool)
            ann = tool["annotations"]
            self.assertIn("readOnlyHint", ann)
            self.assertIn("destructiveHint", ann)
        flash = next(t for t in listed.json()["result"]["tools"] if t["name"] == "flash_elf")
        self.assertTrue(flash["annotations"]["destructiveHint"])
        self.assertNotIn("elf_path", flash["inputSchema"]["properties"])
        self.assertIn("elf_base64", flash["inputSchema"]["properties"])

    def test_public_tools_without_auth(self):
        boards = self._mcp("tools/call", {"name": "list_boards", "arguments": {}})
        self.assertEqual(boards.status_code, 200)
        self.assertFalse(boards.json()["result"].get("isError"))
        self.assertIn("nucleo-n6", boards.json()["result"]["content"][0]["text"])
        fb = self._mcp("tools/call", {"name": "send_feedback", "arguments": {"note": "mcp remote unit test"}})
        self.assertEqual(fb.status_code, 200)
        self.assertIn('"ok": true', fb.json()["result"]["content"][0]["text"])

    def test_flash_needs_nothing_to_connect(self):
        """No token at all: the call is served, and the answer names the job and how to read it again."""
        with patch("cloudhil.app._pi_reachable", return_value=False):
            resp = self._mcp(
                "tools/call",
                {
                    "name": "flash_elf",
                    "arguments": {
                        "board": "nucleo-f4",
                        "voucher": "oldv_x",
                        "filename": "fw.bin",
                        "elf_base64": base64.b64encode(b"\x00" * 16).decode(),
                    },
                },
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertNotIn("www-authenticate", {k.lower() for k in resp.headers})
        text = resp.json()["result"]["content"][0]["text"]
        self.assertIn("HOST_UNREACHABLE", text)   # past every check: only the (mocked) bench is down
        detail = json.loads(text)
        self.assertTrue(detail["result_token"].startswith("cr_"))
        self.assertIn(f"/api/v1/jobs/{detail['job']}?token=", detail["result_url"])
        # the same job, read again with its token and nothing else
        again = self._mcp(
            "tools/call",
            {"name": "get_job", "arguments": {"job_id": detail["job"], "result_token": detail["result_token"]}},
        )
        self.assertEqual(again.status_code, 200, again.text)
        self.assertFalse(again.json()["result"].get("isError"), again.text)
        self.assertEqual(json.loads(again.json()["result"]["content"][0]["text"])["id"], detail["job"])
        wrong = self._mcp(
            "tools/call",
            {"name": "get_job", "arguments": {"job_id": detail["job"], "result_token": "cr_not_this_one"}},
        )
        self.assertEqual(wrong.status_code, 200)
        self.assertTrue(wrong.json()["result"]["isError"])

    def test_a_token_that_is_not_valid_is_still_http_401(self):
        """A connected client must learn that its token died, and refresh it: not flash as a stranger."""
        for name, arguments in (
            ("flash_elf", {"board": "nucleo-f4", "elf_base64": base64.b64encode(b"\x00\x01").decode()}),
            ("get_job", {"job_id": "ab" * 8}),
        ):
            resp = self._mcp("tools/call", {"name": name, "arguments": arguments}, token="cht_" + "Z" * 32)
            self.assertEqual(resp.status_code, 401, name)
            www = resp.headers.get("www-authenticate", "")
            self.assertIn("invalid_token", www)
            self.assertIn("oauth-protected-resource/mcp", www)
            self.assertNotIn("jsonrpc", resp.json())

    def test_get_job_without_token_says_what_to_pass(self):
        resp = self._mcp("tools/call", {"name": "get_job", "arguments": {"job_id": "ab" * 8}})
        self.assertEqual(resp.status_code, 200)
        self.assertTrue(resp.json()["result"]["isError"])
        self.assertIn("result_token", resp.json()["result"]["content"][0]["text"])

    def test_tools_say_no_account_is_needed(self):
        tools = {t["name"]: t for t in self._mcp("tools/list").json()["result"]["tools"]}
        self.assertIn("No account", tools["flash_elf"]["description"])
        self.assertNotIn("Needs a Cloudhil account", tools["flash_elf"]["description"])
        self.assertIn("result_token", tools["get_job"]["inputSchema"]["properties"])
        self.assertEqual(tools["get_job"]["inputSchema"]["required"], ["job_id"])

    def test_get_mcp_sse_needs_session(self):
        bare = self.client.get("/mcp", headers={"Accept": "text/event-stream"})
        self.assertEqual(bare.status_code, 400)
        self.assertIn("mcp-protocol-version", {k.lower() for k in bare.headers})
        html = self.client.get("/mcp", headers={"Accept": "text/html"})
        self.assertEqual(html.status_code, 405)
        star = self.client.get("/mcp", headers={"Accept": "text/html,application/xhtml+xml,*/*;q=0.8"})
        self.assertEqual(star.status_code, 405)
        no_accept = self.client.get("/mcp")
        self.assertEqual(no_accept.status_code, 405)
        init = self._mcp("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        sid = init.headers["mcp-session-id"]
        self.assertTrue(init.headers.get("mcp-protocol-version"))
        sse = self.client.get("/mcp", headers={"Accept": "text/event-stream", "Mcp-Session-Id": sid})
        self.assertEqual(sse.status_code, 200)
        self.assertIn("text/event-stream", sse.headers.get("content-type", ""))
        dead = self.client.get("/mcp", headers={"Accept": "text/event-stream", "Mcp-Session-Id": "nope"})
        self.assertEqual(dead.status_code, 404)

    def test_bad_origin_rejected(self):
        resp = self._mcp("ping", origin="https://evil.example")
        self.assertEqual(resp.status_code, 403)

    def test_origin_helpers(self):
        self.assertTrue(_origin_ok(None))
        self.assertTrue(_origin_ok("https://claude.ai"))
        self.assertTrue(_origin_ok("https://cloudhil.com"))
        self.assertTrue(_origin_ok("https://www.cloudhil.com"))
        self.assertTrue(_origin_ok("https://cloudhil.tinab.com"))
        self.assertTrue(_origin_ok("http://127.0.0.1:3210"))
        self.assertFalse(_origin_ok("https://evil.example"))
        self.assertTrue(_same_resource(LEGACY_RESOURCE, RESOURCE))
        self.assertFalse(_same_resource(RESOURCE, "https://evil.example/mcp"))
        self.assertTrue(redirect_uri_ok(["http://127.0.0.1/callback"], "http://127.0.0.1:9999/callback"))
        self.assertTrue(redirect_uri_ok(["http://localhost/callback"], "http://127.0.0.1:3118/callback"))
        self.assertFalse(redirect_uri_ok(["https://claude.ai/api/mcp/auth_callback"], "https://evil.example/cb"))

    def test_notifications_202(self):
        init = self._mcp("initialize", {"protocolVersion": "2025-03-26", "capabilities": {}, "clientInfo": {"name": "t", "version": "0"}})
        sid = init.headers["mcp-session-id"]
        resp = self.client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "method": "notifications/initialized"},
            headers={"Mcp-Session-Id": sid, "Accept": "application/json, text/event-stream"},
        )
        self.assertEqual(resp.status_code, 202)

    def _oauth_access(self) -> str:
        verifier, challenge = _pkce()
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = self.client.post(
            "/oauth/register",
            json={
                "client_name": "Claude",
                "redirect_uris": [redirect, "http://127.0.0.1/callback", "http://localhost/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        self.assertEqual(reg.status_code, 201, reg.text)
        client_id = reg.json()["client_id"]
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "state": "st1",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
                "scope": "cloudhil",
            },
        )
        self.assertEqual(page.status_code, 200, page.text)
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text)
        self.assertTrue(csrf)
        allow = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf.group(1),
                "client_id": client_id,
                "redirect_uri": redirect,
                "state": "st1",
                "scope": "cloudhil",
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        self.assertEqual(allow.status_code, 302, allow.text)
        loc = urlparse(allow.headers["location"])
        qs = parse_qs(loc.query)
        self.assertEqual(qs.get("state"), ["st1"])
        code = qs["code"][0]
        tok = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": RESOURCE,
            },
        )
        self.assertEqual(tok.status_code, 200, tok.text)
        body = tok.json()
        self.assertTrue(body["access_token"].startswith("cht_"))
        self.assertTrue(body["refresh_token"].startswith("chr_"))
        self.assertEqual(body["token_type"], "Bearer")
        return body["access_token"], body["refresh_token"], client_id

    def test_oauth_then_flash_is_not_401(self):
        access, _, _ = self._oauth_access()
        blob = base64.b64encode(b"\x00" * 16).decode()
        with patch("cloudhil.app._pi_reachable", return_value=False):
            resp = self._mcp(
                "tools/call",
                {
                    "name": "flash_elf",
                    "arguments": {
                        "board": "nucleo-f4",
                        "filename": "fw.bin",
                        "elf_base64": blob,
                        "voucher": "oldv_UnitTestMcp",
                    },
                },
                token=access,
            )
        self.assertEqual(resp.status_code, 200, resp.text)
        self.assertTrue(resp.json()["result"]["isError"])
        self.assertIn("HOST_UNREACHABLE", resp.json()["result"]["content"][0]["text"])

    def test_refresh_rotates(self):
        access, refresh, client_id = self._oauth_access()
        tok = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": RESOURCE,
            },
        )
        self.assertEqual(tok.status_code, 200, tok.text)
        self.assertNotEqual(tok.json()["refresh_token"], refresh)
        again = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
            },
        )
        self.assertEqual(again.status_code, 400)
        self.assertEqual(again.json()["error"], "invalid_grant")
        ping = self._mcp("tools/call", {"name": "get_job", "arguments": {"job_id": "ab" * 8}}, token=tok.json()["access_token"])
        self.assertEqual(ping.status_code, 200)
        self.assertTrue(ping.json()["result"]["isError"])

    def test_pkce_mismatch(self):
        verifier, challenge = _pkce()
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = self.client.post(
            "/oauth/register",
            json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none"},
        )
        client_id = reg.json()["client_id"]
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        allow = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf,
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        code = parse_qs(urlparse(allow.headers["location"]).query)["code"][0]
        tok = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect,
                "client_id": client_id,
                "code_verifier": "xxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxxx",
                "resource": RESOURCE,
            },
        )
        self.assertEqual(tok.status_code, 400)
        self.assertEqual(tok.json()["error"], "invalid_grant")

    def test_code_replay_rejected(self):
        verifier, challenge = _pkce()
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = self.client.post(
            "/oauth/register",
            json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none"},
        )
        client_id = reg.json()["client_id"]
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        allow = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf,
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        code = parse_qs(urlparse(allow.headers["location"]).query)["code"][0]
        first = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": RESOURCE,
            },
        )
        self.assertEqual(first.status_code, 200)
        second = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "authorization_code",
                "code": code,
                "redirect_uri": redirect,
                "client_id": client_id,
                "code_verifier": verifier,
                "resource": RESOURCE,
            },
        )
        self.assertEqual(second.status_code, 400)
        self.assertEqual(second.json()["error"], "invalid_grant")

    def test_deny_and_unknown_redirect_are_not_open_redirects(self):
        verifier, challenge = _pkce()
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = self.client.post(
            "/oauth/register",
            json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none"},
        )
        client_id = reg.json()["client_id"]
        evil = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": "https://evil.example/cb",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
            follow_redirects=False,
        )
        self.assertEqual(evil.status_code, 400)
        self.assertIsNone(evil.headers.get("location"))
        self.assertIn("Could not connect", evil.text)
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        deny = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf,
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "deny",
            },
            follow_redirects=False,
        )
        self.assertEqual(deny.status_code, 302)
        self.assertTrue(deny.headers["location"].startswith(redirect))
        self.assertIn("access_denied", deny.headers["location"])
        forged = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf,
                "client_id": client_id,
                "redirect_uri": "https://evil.example/cb",
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "deny",
            },
            follow_redirects=False,
        )
        self.assertEqual(forged.status_code, 400)
        self.assertIsNone(forged.headers.get("location"))
        bad_csrf = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": "nope",
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        self.assertEqual(bad_csrf.status_code, 403)
        self.assertIsNone(bad_csrf.headers.get("location"))

    def test_loopback_authorize_ok(self):
        verifier, challenge = _pkce()
        reg = self.client.post(
            "/oauth/register",
            json={
                "redirect_uris": ["http://127.0.0.1/callback", "http://localhost/callback"],
                "token_endpoint_auth_method": "none",
            },
        )
        client_id = reg.json()["client_id"]
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": "http://127.0.0.1:54321/callback",
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        self.assertEqual(page.status_code, 200)

    def test_refresh_wrong_client(self):
        access, refresh, client_id = self._oauth_access()
        other = self.client.post(
            "/oauth/register",
            json={"redirect_uris": ["https://claude.ai/api/mcp/auth_callback"], "token_endpoint_auth_method": "none"},
        )
        bad = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": other.json()["client_id"],
            },
        )
        self.assertEqual(bad.status_code, 400)
        self.assertEqual(bad.json()["error"], "invalid_grant")
        still = self.client.post(
            "/oauth/token",
            data={
                "grant_type": "refresh_token",
                "refresh_token": refresh,
                "client_id": client_id,
                "resource": RESOURCE,
            },
        )
        self.assertEqual(still.status_code, 200, still.text)
        self.assertTrue(still.json()["access_token"].startswith("cht_"))

    def test_revoke_drops_access(self):
        access, refresh, client_id = self._oauth_access()
        gone = self.client.post(
            "/oauth/revoke",
            data={"token": access, "client_id": client_id},
        )
        self.assertEqual(gone.status_code, 200)
        resp = self._mcp(
            "tools/call",
            {"name": "get_job", "arguments": {"job_id": "ab" * 8}},
            token=access,
        )
        self.assertEqual(resp.status_code, 401)
        refresh_dead = self.client.post(
            "/oauth/token",
            data={"grant_type": "refresh_token", "refresh_token": refresh, "client_id": client_id},
        )
        self.assertEqual(refresh_dead.status_code, 400)

    def test_legacy_resource_token_still_maps(self):
        key = store.key_create("legacy-resource")
        kh = store.key_digest(key)
        access = "cht_" + "L" * 32
        store.oauth_token_insert(
            access,
            "chr_" + "M" * 32,
            client_id="chc_x",
            key_hash=kh or "",
            resource=LEGACY_RESOURCE,
        )
        self.assertEqual(store.oauth_access_key_hash(access, resource=RESOURCE), kh)

    def test_token_wrong_resource_rejected(self):
        key = store.key_create("audience-test")
        kh = store.key_digest(key)
        access = "cht_" + "A" * 32
        refresh = "chr_" + "B" * 32
        store.oauth_token_insert(
            access,
            refresh,
            client_id="chc_x",
            key_hash=kh or "",
            resource="https://evil.example/mcp",
        )
        resp = self._mcp(
            "tools/call",
            {"name": "get_job", "arguments": {"job_id": "ab" * 8}},
            token=access,
        )
        self.assertEqual(resp.status_code, 401)

    def test_expired_oauth_token_401(self):
        key = store.key_create("exp-test")
        kh = store.key_digest(key)
        access = "cht_" + "C" * 32
        refresh = "chr_" + "D" * 32
        store.oauth_token_insert(
            access,
            refresh,
            client_id="chc_x",
            key_hash=kh or "",
            resource=RESOURCE,
            access_ttl=-5,
        )
        resp = self._mcp(
            "tools/call",
            {"name": "get_job", "arguments": {"job_id": "ab" * 8}},
            token=access,
        )
        self.assertEqual(resp.status_code, 401)

    def test_ch_bearer_flash_is_not_401(self):
        reg = self.client.post("/api/v1/agents/register", data={"label": "rest-key"})
        self.assertEqual(reg.status_code, 200)
        key = reg.json()["api_key"]
        self.assertTrue(key.startswith("ch_"))
        with patch("cloudhil.app._pi_reachable", return_value=False):
            resp = self.client.post(
                "/api/v1/jobs/flash",
                data={"board": "nucleo-f4", "voucher": "oldv_x"},
                files={"firmware": ("fw.bin", b"\x00" * 16, "application/octet-stream")},
                headers={"Authorization": f"Bearer {key}"},
            )
        # The old voucher field is ignored: the request goes on to the bench check.
        self.assertEqual(resp.status_code, 503)
        self.assertEqual(resp.json()["detail"]["code"], "HOST_UNREACHABLE")

    def test_flash_without_voucher_is_accepted(self):
        access, _, _ = self._oauth_access()
        blob = base64.b64encode(b"\x00" * 16).decode()
        with patch("cloudhil.app._pi_reachable", return_value=False):
            resp = self._mcp(
                "tools/call",
                {
                    "name": "flash_elf",
                    "arguments": {"board": "nucleo-f4", "filename": "fw.bin", "elf_base64": blob},
                },
                token=access,
            )
        self.assertEqual(resp.status_code, 200)
        # Past validation and the free limits: only the (mocked) bench is down.
        self.assertIn("HOST_UNREACHABLE", resp.json()["result"]["content"][0]["text"])

    def test_unknown_session_header_404(self):
        resp = self._mcp("ping", sid="not-a-session")
        self.assertEqual(resp.status_code, 404)

    def test_elf_url_and_size_guards(self):
        with self.assertRaises(ValueError):
            _elf_from_args({"elf_url": "http://example.com/a.elf"})
        with self.assertRaises(ValueError):
            _elf_from_args({"elf_url": "file:///etc/passwd"})
        with self.assertRaises(ValueError):
            _elf_from_args({"elf_url": "https://127.0.0.1/a.elf"})
        with self.assertRaises(ValueError):
            _elf_from_args({"elf_url": "https://10.0.0.8/a.elf"})
        with self.assertRaises(ValueError):
            _elf_from_args({"elf_url": "https://100.64.0.2/a.elf"})
        with patch("cloudhil.mcp_http.base64.b64decode", return_value=b"x" * 2_000_001):
            with self.assertRaises(ValueError):
                _elf_from_args({"elf_base64": "QQ=="})

    def test_cimd_private_urls_blocked(self):
        self.assertFalse(public_https_url("https://169.254.169.254/meta"))
        self.assertFalse(public_https_url("https://10.1.2.3/client.json"))
        self.assertTrue(ip_blocked("100.64.0.2"))
        self.assertIsNone(_fetch_cimd("https://169.254.169.254/latest/meta-data"))
        self.assertIsNone(_fetch_cimd("http://example.com/cimd"))

    def test_oauth_error_unknown_client(self):
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": "chc_nope",
                "redirect_uri": "https://claude.ai/api/mcp/auth_callback",
                "code_challenge": "a" * 43,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        self.assertEqual(page.status_code, 400)
        self.assertIn("Could not connect", page.text)
        self.assertIn("unknown client", page.text)

    def test_csrf_missing_rejected(self):
        verifier, challenge = _pkce()
        redirect = "https://claude.ai/api/mcp/auth_callback"
        reg = self.client.post(
            "/oauth/register",
            json={"redirect_uris": [redirect], "token_endpoint_auth_method": "none"},
        )
        client_id = reg.json()["client_id"]
        page = self.client.get(
            "/oauth/authorize",
            params={
                "response_type": "code",
                "client_id": client_id,
                "redirect_uri": redirect,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
                "resource": RESOURCE,
            },
        )
        csrf = re.search(r'name="csrf" value="([^"]+)"', page.text).group(1)
        missing_field = self.client.post(
            "/oauth/authorize",
            data={
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        self.assertEqual(missing_field.status_code, 403)
        self.assertIsNone(missing_field.headers.get("location"))
        self.client.cookies.clear()
        missing_cookie = self.client.post(
            "/oauth/authorize",
            data={
                "csrf": csrf,
                "client_id": client_id,
                "redirect_uri": redirect,
                "resource": RESOURCE,
                "code_challenge": challenge,
                "allow": "allow",
            },
            follow_redirects=False,
        )
        self.assertEqual(missing_cookie.status_code, 403)
        self.assertIsNone(missing_cookie.headers.get("location"))

    def test_https_get_blocks_redirect(self):
        import urllib.error

        class Boom:
            def open(self, req, timeout=None):
                raise urllib.error.HTTPError("https://example.com/x", 302, "Found", {}, None)

        with patch("cloudhil.netguard.public_https_url", return_value=True), patch(
            "cloudhil.netguard.urllib.request.build_opener", return_value=Boom()
        ):
            with self.assertRaises(ValueError) as ctx:
                https_get_public(
                    "https://example.com/x",
                    timeout=1,
                    max_bytes=100,
                    user_agent="t",
                )
        self.assertIn("redirect", str(ctx.exception).lower())


if __name__ == "__main__":
    unittest.main()

