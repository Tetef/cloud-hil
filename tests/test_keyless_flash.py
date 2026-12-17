"""Flashing needs no key. A flash answer carries result_token and result_url.

The bench is mocked (same pattern as test_flash_limits): scp and ssh are blocked, the Pi is
never programmed. By default the flash host is "unreachable": the answer is 503 HOST_UNREACHABLE,
whose `detail` names the job and carries result_token and result_url, which is enough to test
reading it back. One test lets the request go as far as the (blocked) copy to the bench."""

from __future__ import annotations

import os
import sqlite3
import subprocess
import tempfile
import unittest
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-keyless-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, store  # noqa: E402
from cloudhil.app import app  # noqa: E402

_REAL_RUN = subprocess.run
TRACE: list[str] = []
_KEYS = [0]
_IPS = [0]


def _end_noop(sid, reason="test", locked=False):
    row = store.session_get(sid)
    if row and row.get("status") == "open":
        store.session_end(sid, {"ok": True, "reason": reason})
    return {"ok": True, "reason": reason}


def _run_guard(cmd, *args, **kwargs):
    flat = " ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd)
    program = any(tok in flat for tok in ("scp", "openocd", "pi_runner", "n6-ram", "lpc-flash"))
    ssh = flat == "ssh" or flat.startswith("ssh ")
    if program or ssh:
        if program:
            TRACE.append("prog")
        return subprocess.CompletedProcess(cmd if isinstance(cmd, list) else [str(cmd)], 1, "", "blocked")
    return _REAL_RUN(cmd, *args, **kwargs)


class KeylessFlashTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._guards = [
            patch("cloudhil.app._end_session", side_effect=_end_noop),
            patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")),
            patch("cloudhil.app.subprocess.run", side_effect=_run_guard),
            patch("cloudhil.app._pi_reachable", return_value=False),
            patch("cloudhil.app._ensure_pi_runner"),
        ]
        for guard in cls._guards:
            guard.start()
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)
        for guard in cls._guards:
            guard.stop()

    def setUp(self):
        # one address per test: the general rate limiter and the anonymous cap are per address
        _IPS[0] += 1
        self.ip = f"192.0.2.{_IPS[0]}"

    def _new_key(self) -> str:
        _KEYS[0] += 1  # registration is limited to 8 a minute per address
        reg = self.client.post(
            "/api/v1/agents/register",
            data={"label": "keyless-test"},
            headers={"X-Real-IP": f"198.51.100.{_KEYS[0] % 250 + 1}"},
        )
        self.assertEqual(reg.status_code, 200, reg.text)
        return reg.json()["api_key"]

    def _flash(self, ip=None, key=None, auth=None, **data):
        TRACE.clear()
        headers = {"X-Real-IP": ip or self.ip}
        if key:
            headers["Authorization"] = f"Bearer {key}"
        if auth:
            headers["Authorization"] = auth
        return self.client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "uart_seconds": "1", **data},
            files={"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers=headers,
        )

    def _handle(self, resp) -> dict:
        """job, result_token, result_url from the mocked 503 (the same fields sit in a 200 answer)."""
        self.assertEqual(resp.status_code, 503, resp.text)
        d = resp.json()["detail"]
        self.assertTrue(d["job"] and d["result_token"].startswith("cr_"), d)
        self.assertIn(f"/api/v1/jobs/{d['job']}?token={d['result_token']}", d["result_url"])
        return d

    def _get(self, job, token=None, bearer=None, ip=None):
        headers = {"X-Real-IP": ip or self.ip}
        if bearer:
            headers["Authorization"] = f"Bearer {bearer}"
        url = f"/api/v1/jobs/{job}" + (f"?token={token}" if token is not None else "")
        return self.client.get(url, headers=headers)

    def test_flash_without_authorization_reaches_the_bench(self):
        with patch("cloudhil.app._pi_reachable", return_value=True):
            resp = self._flash()
        # The mocked copy to the bench fails: 502 proves the request got that far.
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertIn("prog", TRACE)
        self._handle(self._flash())

    def test_token_reads_the_job_without_any_header(self):
        d = self._handle(self._flash())
        r = self._get(d["job"], token=d["result_token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["id"], d["job"])

    def test_result_url_is_a_plain_get(self):
        d = self._handle(self._flash())
        path = d["result_url"].split("/api/v1/", 1)[1]
        r = self.client.get("/api/v1/" + path, headers={"X-Real-IP": self.ip})
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["id"], d["job"])

    def test_token_as_bearer_works_too(self):
        d = self._handle(self._flash())
        r = self._get(d["job"], bearer=d["result_token"])
        self.assertEqual(r.status_code, 200, r.text)
        self.assertEqual(r.json()["id"], d["job"])

    def test_get_without_token_is_401_token_required(self):
        d = self._handle(self._flash())
        r = self._get(d["job"])
        self.assertEqual(r.status_code, 401, r.text)
        self.assertEqual(r.json()["detail"]["code"], "TOKEN_REQUIRED")

    def test_get_with_a_wrong_token_is_404(self):
        d = self._handle(self._flash())
        self.assertEqual(self._get(d["job"], token="cr_wrongwrongwrongwrong").status_code, 404)
        self.assertEqual(self._get(d["job"], bearer="cr_wrongwrongwrongwrong").status_code, 404)

    def test_anonymous_job_is_not_readable_with_somebody_elses_key(self):
        d = self._handle(self._flash())
        r = self._get(d["job"], bearer=self._new_key())
        self.assertEqual(r.status_code, 404, r.text)

    def test_keyed_job_reads_with_its_key_and_its_token_not_with_another_key(self):
        key, other = self._new_key(), self._new_key()
        d = self._handle(self._flash(key=key))
        self.assertEqual(self._get(d["job"], bearer=key).status_code, 200)
        self.assertEqual(self._get(d["job"], bearer=other).status_code, 404)
        self.assertEqual(self._get(d["job"], token=d["result_token"]).status_code, 200)

    def test_invalid_authorization_flashes_without_a_key_and_says_so(self):
        for auth in ("Bearer ch_notavalidkey", "Bearer cr_nottherightkind", "Basic abc", "Bearer "):
            d = self._handle(self._flash(auth=auth))
            self.assertEqual(d["key_warning"]["code"], "UNKNOWN_KEY", auth)
            # It is a flash without a key: its token reads it, no key does.
            self.assertEqual(self._get(d["job"], token=d["result_token"]).status_code, 200)
        with patch("cloudhil.app._pi_reachable", return_value=True):
            resp = self._flash(auth="Bearer ch_notavalidkey")
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertIn("prog", TRACE)
        self.assertEqual(resp.json()["detail"]["key_warning"]["code"], "UNKNOWN_KEY")

    def test_a_valid_key_carries_no_warning(self):
        d = self._handle(self._flash(key=self._new_key()))
        self.assertNotIn("key_warning", d)

    def test_revoked_style_key_flashes_without_a_key(self):
        key = self._new_key()
        d = self._handle(self._flash(key=key + "x"))
        self.assertEqual(d["key_warning"]["code"], "UNKNOWN_KEY")
        # The real key does not read it: it was not flashed with that key.
        self.assertEqual(self._get(d["job"], bearer=key).status_code, 404)

    def test_unknown_key_with_a_session_is_still_refused(self):
        resp = self._flash(auth="Bearer ch_notavalidkey", session="0123456789abcdef")
        self.assertEqual(resp.status_code, 401, resp.text)
        self.assertEqual(resp.json()["detail"]["code"], "UNKNOWN_KEY")
        self.assertNotIn("prog", TRACE)

    def test_unknown_key_counts_against_the_hourly_cap_without_key(self):
        ip = "203.0.113.201"
        appmod._anon_flash_hits.clear()
        with patch("cloudhil.app.ANON_FLASHES_PER_HOUR", 1):
            self._handle(self._flash(ip=ip, auth="Bearer ch_notavalidkey"))
            second = self._flash(ip=ip, auth="Bearer ch_notavalidkey")
            self.assertEqual(second.status_code, 429, second.text)
            self.assertEqual(second.json()["detail"]["code"], "RATE_LIMIT")
            self.assertEqual(second.json()["detail"]["key_warning"]["code"], "UNKNOWN_KEY")
        appmod._anon_flash_hits.clear()

    def test_session_without_key_is_401_key_required(self):
        resp = self._flash(session="0123456789abcdef")
        self.assertEqual(resp.status_code, 401, resp.text)
        self.assertEqual(resp.json()["detail"]["code"], "KEY_REQUIRED")
        self.assertNotIn("prog", TRACE)

    def test_hourly_cap_without_key_and_none_with_a_key(self):
        ip = "203.0.113.200"
        key = self._new_key()
        appmod._anon_flash_hits.clear()
        with patch("cloudhil.app.ANON_FLASHES_PER_HOUR", 2):
            self._handle(self._flash(ip=ip))
            self._handle(self._flash(ip=ip))
            third = self._flash(ip=ip)
            self.assertEqual(third.status_code, 429, third.text)
            self.assertEqual(third.json()["detail"]["code"], "RATE_LIMIT")
            self.assertNotIn("prog", TRACE)
            # a flash with a key from the same address is not capped
            self._handle(self._flash(ip=ip, key=key))
        appmod._anon_flash_hits.clear()

    def test_the_token_is_not_stored(self):
        d = self._handle(self._flash())
        token = d["result_token"]
        con = sqlite3.connect(store.DB)
        con.row_factory = sqlite3.Row
        try:
            row = con.execute("SELECT * FROM jobs WHERE id=?", (d["job"],)).fetchone()
        finally:
            con.close()
        self.assertEqual(row["access_hash"], store.token_hash(token))
        self.assertNotEqual(row["access_hash"], token)
        for col in row.keys():
            self.assertNotIn(token, str(row[col]), col)
        self.assertIsNone(row["key_hash"])

    def test_served_agents_md_describes_the_keyless_flow(self):
        text = self.client.get("/AGENTS.md", headers={"X-Real-IP": self.ip}).text
        self.assertIn("result_url", text)
        self.assertNotIn("A valid API key is required", text)
        self.assertNotIn("valid agent API key required", text)
        self.assertLess(text.index("GET /api/v1/boards"), text.index("POST /api/v1/agents/register"))
        for name in ("/install.md", "/SKILL.md", "/llms.txt"):
            body = self.client.get(name, headers={"X-Real-IP": self.ip}).text
            self.assertNotIn("A valid API key is required", body, name)
            self.assertIn("result_url", body, name)

    def test_llms_txt_does_not_contradict_itself_on_compiling_and_run_length(self):
        text = self.client.get("/llms.txt", headers={"X-Real-IP": self.ip}).text
        # the bench builds C sources sent as `source`, and a run lasts up to 10 minutes on every board
        self.assertIn("send C sources as `source`", text)
        self.assertIn("A run lasts at most 10 minutes", text)
        self.assertNotIn("No remote compile", text)
        self.assertNotIn("POST ELF/BIN only", text)
        self.assertNotIn("up to 20s then halt", text)


if __name__ == "__main__":
    unittest.main()


def test_a_successful_keyless_flash_answers_with_the_result_and_its_reference():
    """The 200 answer: the result, and what reads it again. The bench is faked as answering."""
    import subprocess as sp
    from unittest.mock import patch

    from fastapi.testclient import TestClient

    from cloudhil import app as appmod, store

    real_run = sp.run

    def bench_ok(cmd, *args, **kwargs):
        flat = " ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd)
        if any(tok in flat for tok in ("scp", "ssh", "openocd")):
            return sp.CompletedProcess(cmd if isinstance(cmd, list) else [str(cmd)], 0, "", "")
        return real_run(cmd, *args, **kwargs)

    def end_noop(sid, reason="test", locked=False):
        row = store.session_get(sid)
        if row and row.get("status") == "open":
            store.session_end(sid, {"ok": True, "reason": reason})
        return {"ok": True, "reason": reason}

    appmod._anon_flash_hits.clear()
    with patch("cloudhil.app.subprocess.run", side_effect=bench_ok), \
            patch("cloudhil.app._pi_reachable", return_value=True), \
            patch("cloudhil.app._ensure_pi_runner"), \
            patch("cloudhil.app._end_session", side_effect=end_noop), \
            TestClient(appmod.app) as client:
        resp = client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "uart_seconds": "1"},
            files={"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers={"X-Real-IP": "203.0.113.77"},
        )
        assert resp.status_code == 200, resp.text
        body = resp.json()
        assert body["ok"] is True and len(body["job"]) == 16
        assert body["result_token"].startswith("cr_")
        assert body["result_url"].endswith(f"/api/v1/jobs/{body['job']}?token={body['result_token']}")
        assert "summary" in body and "result" in body
        again = client.get(f"/api/v1/jobs/{body['job']}", params={"token": body["result_token"]},
                           headers={"X-Real-IP": "203.0.113.77"})
        assert again.status_code == 200, again.text
        assert again.json()["id"] == body["job"] and again.json()["summary"] == body["summary"]
        bare = client.get(f"/api/v1/jobs/{body['job']}", headers={"X-Real-IP": "203.0.113.77"})
        assert bare.status_code == 401 and bare.json()["detail"]["code"] == "TOKEN_REQUIRED"
