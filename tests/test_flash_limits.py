"""Flashing needs no voucher and has no daily limit.

The bench is mocked: scp and ssh are blocked, the Pi is never programmed."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-limits-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, store  # noqa: E402
from cloudhil.app import app  # noqa: E402

OLD_VOUCHER = "oldv_OldClientStillSendsThis99"
_REAL_RUN = subprocess.run
TRACE: list[str] = []
_KEYS = [0]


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


def _seed(n: int, *, ip: str, key_hash: str | None, via: str = "api") -> None:
    """n flashes of today that already reached the bench."""
    for i in range(n):
        store.flash_log(f"seed{i:04d}", "nucleo-f4", True, key_hash, "", store.ip_hash(ip), "public", via)


class FlashLimitTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._guards = [
            patch("cloudhil.app._end_session", side_effect=_end_noop),
            patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")),
            patch("cloudhil.app.subprocess.run", side_effect=_run_guard),
            patch("cloudhil.app._pi_reachable", return_value=True),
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

    def _new_key(self) -> str:
        _KEYS[0] += 1  # registration is rate limited per address: one address per key
        reg = self.client.post(
            "/api/v1/agents/register",
            data={"label": "limits-test"},
            headers={"X-Real-IP": f"198.51.100.{_KEYS[0] % 250 + 1}"},
        )
        self.assertEqual(reg.status_code, 200, reg.text)
        return reg.json()["api_key"]

    def _flash(self, key: str, ip: str, **data):
        TRACE.clear()
        return self.client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "uart_seconds": "1", **data},
            files={"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers={"Authorization": f"Bearer {key}", "X-Real-IP": ip},
        )

    def test_no_daily_limit_code_left(self):
        for name in ("FLASHES_PER_IP_PER_DAY", "FLASHES_PER_KEY_PER_DAY", "_enforce_daily_limit", "_utc_day_bounds"):
            self.assertFalse(hasattr(appmod, name), name)
        self.assertFalse(hasattr(store, "flash_count_since"))

    def test_flash_needs_no_api_key_and_an_unknown_one_does_not_stop_it(self):
        files = {"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")}
        resp = self.client.post(
            "/api/v1/jobs/flash", data={"board": "nucleo-f4"}, files=files,
            headers={"X-Real-IP": "203.0.113.5"},
        )
        # No key: past authentication, the mocked copy to the bench fails.
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertNotIn("key_warning", resp.json()["detail"])
        resp = self.client.post(
            "/api/v1/jobs/flash", data={"board": "nucleo-f4"}, files=files,
            headers={"X-Real-IP": "203.0.113.5", "Authorization": "Bearer ch_notakey"},
        )
        # An unknown key: the flash goes as far as without one, and the answer says why.
        self.assertEqual(resp.status_code, 502, resp.text)
        warning = resp.json()["detail"]["key_warning"]
        self.assertEqual(warning["code"], "UNKNOWN_KEY")
        self.assertIn("ran without a key", warning["message"])
        self.assertIn("drop the Authorization header", warning["hint"])
        self.assertNotIn("required", resp.text)

    def test_flash_without_voucher_reaches_the_bench(self):
        resp = self._flash(self._new_key(), "203.0.113.11")
        # The mocked copy to the bench fails: 502 proves the request got that far.
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertIn("prog", TRACE)

    def test_old_clients_voucher_is_ignored_and_pay_with_prompt_never_called(self):
        def no_network(*_a, **_k):
            raise AssertionError("no outgoing HTTP call is expected for a flash")

        with patch("urllib.request.urlopen", side_effect=no_network), patch(
            "urllib.request.OpenerDirector.open", side_effect=no_network
        ):
            resp = self._flash(self._new_key(), "203.0.113.12", voucher=OLD_VOUCHER)
            junk = self._flash(self._new_key(), "203.0.113.13", voucher="not-even-shaped-like-one")
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertEqual(junk.status_code, 502, junk.text)
        self.assertIn("prog", TRACE)
        self.assertNotIn(OLD_VOUCHER, resp.text)
        for path in Path(_TMP).rglob("*"):
            if path.is_file():
                self.assertNotIn(OLD_VOUCHER.encode(), path.read_bytes(), path.name)

    def test_voucher_parameter_is_ignored_and_no_longer_documented(self):
        spec = self.client.get("/openapi.json").json()
        schema = spec["paths"]["/api/v1/jobs/flash"]["post"]["requestBody"]["content"]["multipart/form-data"]["schema"]
        ref = schema["$ref"].rsplit("/", 1)[-1]
        self.assertNotIn("voucher", spec["components"]["schemas"][ref]["properties"])
        self.assertNotIn("voucher", self.client.get("/openapi.json").text.lower())
        self.assertNotIn("checks_and_voucher_s", self.client.get("/openapi.json").text)

    def test_more_than_ten_flashes_a_day_from_one_address_and_key_are_not_refused(self):
        ip = "203.0.113.21"
        key = self._new_key()
        digest = store.key_digest(key)
        _seed(12, ip=ip, key_hash=digest)  # 12 flashes already logged today, same address, same key
        resp = self._flash(key, ip, voucher=OLD_VOUCHER)
        # 502 = the mocked copy to the bench failed: the request got to the board, no 429.
        self.assertEqual(resp.status_code, 502, resp.text)
        self.assertNotIn("DAILY_LIMIT", resp.text)
        self.assertIn("prog", TRACE)
        again = self._flash(key, ip)
        self.assertEqual(again.status_code, 502, again.text)

    def test_selftest_still_reaches_the_bench(self):
        ip = "127.0.0.1"
        TRACE.clear()
        import tempfile as _t

        with _t.TemporaryDirectory() as d:
            (Path(d) / "nucleo-f4.elf").write_bytes(b"\x7fELF-official-hello" + b"\0" * 300)
            with patch.object(appmod, "HELLO_DIR", Path(d)), patch.object(appmod, "assert_safe_image"), TestClient(
                app, client=(ip, 50000)
            ) as local:
                resp = local.post("/internal/selftest?board=nucleo-f4&uart_seconds=1")
        self.assertNotEqual(resp.status_code, 429, resp.text)
        self.assertIn("prog", TRACE, resp.text)


if __name__ == "__main__":
    unittest.main()
