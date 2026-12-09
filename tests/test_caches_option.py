"""`caches=on` on disco-h7: the start-up stub turns the instruction and data caches on.

Measured on the real board on 2026-12-09: code that runs behind the stub is unprivileged and
cannot do it itself (its writes to the cache registers are skipped, the timing does not move).
So the bench offers it, off by default. What the answer says about the caches is read back from
the core after the run, and the option is refused, never ignored, where it means nothing.
The bench is never touched here."""

from __future__ import annotations

import os
import re
import subprocess
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-caches-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, mcp_http, store  # noqa: E402
from cloudhil.app import app  # noqa: E402

_IPS = [0]
_REAL_RUN = subprocess.run
# A Cortex-M image the safety scan accepts: stack in AXI SRAM, reset vector in flash.
H7_BIN = (0x24020000).to_bytes(4, "little") + (0x08000009).to_bytes(4, "little") + b"\xfe\xe7" * 8
MBX = "CLOUDHIL_MBX 00000001 00000002 00000003 00000004 00000001 00000000 4e4e4f4b"


def _end_noop(sid, reason="test", locked=False):
    row = store.session_get(sid)
    if row and row.get("status") == "open":
        store.session_end(sid, {"ok": True, "reason": reason})
    return {"ok": True, "reason": reason}


class _Host:
    """Stands for the flash host: keeps the programmer's script, answers what a run would print."""

    def __init__(self, ccr: int | None):
        self.ccr = ccr
        self.scripts: list[str] = []

    def __call__(self, cmd, *args, **kwargs):
        flat = " ".join(map(str, cmd)) if isinstance(cmd, (list, tuple)) else str(cmd)
        if "openocd" in flat:
            self.scripts.append(flat)
            said = [MBX, "CLOUDHIL_OPT 0x0000aaf0"]
            if self.ccr is not None:
                said.insert(0, f"CLOUDHIL_CCR 0x{self.ccr:08x}")
            return subprocess.CompletedProcess(cmd, 0, "CLOUDHIL_UART {}\n", "\n".join(said) + "\n")
        if flat.startswith("ssh") or "scp" in flat:
            return subprocess.CompletedProcess(cmd, 0, "", "")
        return _REAL_RUN(cmd, *args, **kwargs)


class CachesOptionTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls._guards = [
            patch("cloudhil.app._end_session", side_effect=_end_noop),
            patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")),
            patch("cloudhil.app._pi_reachable", return_value=True),
            patch("cloudhil.app._pi_reachable_within", return_value=True),
            patch("cloudhil.app._ensure_pi_runner"),
            patch("cloudhil.app._scp_pi"),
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
        _IPS[0] += 1
        self.ip = f"192.0.2.{_IPS[0]}"  # the caps are per address: one address per test

    def _flash(self, host, board="disco-h7", **data):
        with patch("cloudhil.app.subprocess.run", side_effect=host):
            return self.client.post(
                "/api/v1/jobs/flash",
                data={"board": board, "uart_seconds": "1", **data},
                files={"firmware": ("fw.bin", H7_BIN, "application/octet-stream")},
                headers={"X-Real-IP": self.ip},
            )

    def test_the_field_reads_on_and_off_and_nothing_else(self):
        for word in ("", "off", "OFF", "0", "false"):
            self.assertFalse(appmod._caches_on("disco-h7", word), word)
        for word in ("on", "ON", " on ", "1", "true"):
            self.assertTrue(appmod._caches_on("disco-h7", word), word)
        with self.assertRaises(HTTPException) as bad:
            appmod._caches_on("disco-h7", "fast")
        self.assertEqual(bad.exception.status_code, 400)
        self.assertEqual(bad.exception.detail["code"], "OPTION_REJECTED")

    def test_off_is_never_refused_whatever_the_board(self):
        for board in appmod.BOARDS:
            self.assertFalse(appmod._caches_on(board, "off"), board)
            self.assertFalse(appmod._caches_on(board, ""), board)

    def test_on_is_refused_with_the_reason_where_it_means_nothing(self):
        host = _Host(ccr=None)
        for board, why in (("nucleo-f4", "no CPU cache"), ("lpc55569-evk", "no CPU cache"), ("nucleo-n6", "privileged")):
            r = self._flash(host, board=board, caches="on")
            self.assertEqual(r.status_code, 400, r.text)
            detail = r.json()["detail"]
            self.assertEqual(detail["code"], "OPTION_REJECTED", detail)
            self.assertIn(why, detail["message"])
            self.assertIn("disco-h7", detail["message"])
        self.assertEqual(host.scripts, [], "a refused option must not reach the bench")
        # every board of the bench has its reason
        self.assertEqual(set(appmod._CACHES_WHY_NOT) | set(appmod.CACHES_BOARDS), set(appmod.BOARDS))

    def test_a_run_without_the_option_does_not_write_the_option_word(self):
        host = _Host(ccr=0x00040200)
        r = self._flash(host)
        self.assertEqual(r.status_code, 200, r.text)
        script = host.scripts[0]
        self.assertNotIn("mww 0x20000020", script)
        self.assertIn("CLOUDHIL_CCR", script)  # the state is read back on every disco-h7 run
        body = r.json()
        self.assertEqual(body["result"]["caches"], "off")
        self.assertNotIn("caches_asked", body["result"])
        self.assertIn("caches off", body["summary"]["text"])

    def test_on_writes_the_option_word_after_the_stub_and_before_the_run(self):
        host = _Host(ccr=0x00070200)
        r = self._flash(host, caches="on")
        self.assertEqual(r.status_code, 200, r.text)
        script = host.scripts[0]
        load, word, run = script.index("load_image"), script.index("mww 0x20000020 0x1"), script.index("resume")
        self.assertTrue(load < word < run, script)
        # only where the stub's image holds 0: an older stub has code at that place
        self.assertIn("if {[mrw 0x20000020] == 0}", script)
        body = r.json()
        self.assertEqual(body["result"]["caches"], "on")
        self.assertIn("caches on", body["summary"]["text"])

    def test_the_answer_reports_what_the_core_says_not_what_was_asked(self):
        host = _Host(ccr=0x00040200)  # asked on, and the core still has both caches off
        r = self._flash(host, caches="on")
        self.assertEqual(r.status_code, 200, r.text)
        body = r.json()
        self.assertEqual(body["result"]["caches"], "off")
        self.assertEqual(body["result"]["caches_asked"], "on")
        self.assertIn("do not report this run as cached", body["summary"]["text"])
        # one cache out of two is not "on"
        r = self._flash(_Host(ccr=0x00060200), caches="on")
        self.assertEqual(r.json()["result"]["caches"], "off")

    def test_no_state_is_claimed_when_the_core_was_not_read(self):
        r = self._flash(_Host(ccr=None))
        self.assertEqual(r.status_code, 200, r.text)
        self.assertNotIn("caches", r.json()["result"])
        self.assertNotIn("caches", r.json()["summary"]["text"])

    def test_a_long_run_carries_the_option(self):
        seen = {}

        def bench(request, board, firmware, uart_seconds, session, *, key_hash, selftest=False, preset=None, caches=False):
            seen["caches"] = caches
            raise HTTPException(503, {"code": "HOST_UNREACHABLE", "message": "test"})

        with patch("cloudhil.app._flash", bench):
            r = self.client.post(
                "/api/v1/jobs/flash",
                data={"board": "disco-h7", "uart_seconds": "60", "caches": "on"},
                files={"firmware": ("fw.bin", H7_BIN, "application/octet-stream")},
                headers={"X-Real-IP": self.ip},
            )
        self.assertEqual(r.status_code, 503, r.text)
        self.assertIs(seen["caches"], True)

    def test_the_mcp_tool_offers_the_same_option(self):
        tool = next(t for t in mcp_http.TOOLS if t["name"] == "flash_elf")
        prop = tool["inputSchema"]["properties"]["caches"]
        self.assertEqual(prop["enum"], ["on", "off"])
        self.assertIn("disco-h7", prop["description"])
        self.assertNotIn("caches", tool["inputSchema"]["required"])

    def test_the_stub_reads_its_option_where_the_service_writes_it(self):
        stub = (Path(appmod.__file__).parent / "guard" / "stub.c").read_text(encoding="utf-8")
        base = int(re.search(r"#elif defined\(BOARD_H7\)\n#define STUB_BASE (0x[0-9A-Fa-f]+)u", stub).group(1), 16)
        offset = int(re.search(r"#define RUN_OPTS \(\*\(volatile uint32_t \*\)\(STUB_BASE \+ (0x[0-9A-Fa-f]+)u\)\)", stub).group(1), 16)
        self.assertEqual(base + offset, appmod._H7_RUN_OPTS)
        # the word is the ninth of the vector table: a reserved slot, zero in the image
        self.assertEqual(offset, 8 * 4)

    def test_the_boards_say_their_clock_and_their_caches(self):
        boards = self.client.get("/api/v1/boards", headers={"X-Real-IP": self.ip}).json()
        boards = boards.get("boards", boards)
        for b in boards:
            self.assertRegex(b["clock"], r"\d+ MHz", b["id"])
            self.assertTrue(b["caches"], b["id"])
        h7 = next(b for b in boards if b["id"] == "disco-h7")
        self.assertIn("caches=on", h7["caches"])
        # counted on the boards on 2026-12-08 and 2026-12-09, not taken from a datasheet
        self.assertEqual(
            {b["id"]: b["clock_hz"] for b in boards},
            {"nucleo-n6": 64_000_000, "disco-h7": 64_000_000, "nucleo-f4": 16_000_000, "lpc55569-evk": 48_000_000},
        )
        lpc = next(b for b in boards if b["id"] == "lpc55569-evk")
        self.assertIn("not the CPU clock", lpc["clock"])  # the hello's 12 MHz is its UART clock


if __name__ == "__main__":
    unittest.main()
