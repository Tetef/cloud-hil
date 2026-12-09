"""A board set aside answers 503 BOARD_QUARANTINED as before; the answer now names the boards that are ready.

Seen on 2026-12-09: the debug probe of one board left the bench. The three other boards flashed
fine, but the refusal did not say so, and an agent had no reason to try another board."""

from __future__ import annotations

import os
import tempfile
import unittest
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-set-aside-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, store  # noqa: E402
from cloudhil.app import _hits, app  # noqa: E402

store.init()


def _live(states: dict) -> list[dict]:
    return [{"id": bid, "state": state} for bid, state in states.items()]


class SetAsideHintTest(unittest.TestCase):
    def setUp(self):
        _hits.clear()
        self.client = TestClient(app, base_url="https://cloudhil.com")
        self.addCleanup(lambda: [store.board_quarantine_clear(bid) for bid in appmod.BOARDS])

    def _flash(self, board: str):
        return self.client.post(
            "/api/v1/jobs/flash",
            data={"board": board, "uart_seconds": "1"},
            files={"firmware": ("fw.elf", b"\x00\x01\x02\x03", "application/octet-stream")},
            headers={"X-Real-IP": "198.51.100.61"},
        )

    def test_the_refusal_names_the_boards_that_are_ready(self):
        store.board_quarantine("disco-h7", "swd lost after flash")
        live = _live({"nucleo-n6": "ready", "disco-h7": "quarantined", "nucleo-f4": "ready", "lpc55569-evk": "offline"})
        with patch("cloudhil.app._boards_live", return_value=live):
            resp = self._flash("disco-h7")
        self.assertEqual(resp.status_code, 503, resp.text)
        d = resp.json()["detail"]
        self.assertEqual((d["code"], d["message"]), ("BOARD_QUARANTINED", "board quarantined after debug loss"))  # as before
        self.assertEqual(d["ready_boards"], ["nucleo-n6", "nucleo-f4"])
        self.assertIn("Ready now: nucleo-n6, nucleo-f4.", d["hint"])
        self.assertIn("GET /api/v1/boards", d["hint"])
        self.assertIn("every ten minutes", d["hint"])            # the service set it aside: it tries again itself

    def test_a_board_set_aside_by_a_person_promises_no_retry(self):
        store.board_quarantine("nucleo-f4", "maintenance")
        live = _live({"nucleo-n6": "offline", "disco-h7": "offline", "nucleo-f4": "quarantined", "lpc55569-evk": "offline"})
        with patch("cloudhil.app._boards_live", return_value=live):
            d = self._flash("nucleo-f4").json()["detail"]
        self.assertEqual(d["code"], "BOARD_QUARANTINED")
        self.assertEqual(d["ready_boards"], [])
        self.assertIn("No other board is ready right now.", d["hint"])
        self.assertNotIn("ten minutes", d["hint"])

    def test_the_refusal_does_not_fail_when_the_list_cannot_be_read(self):
        store.board_quarantine("disco-h7", "erase failed")
        with patch("cloudhil.app._boards_live", side_effect=RuntimeError("no list")):
            resp = self._flash("disco-h7")
        self.assertEqual(resp.status_code, 503, resp.text)
        self.assertEqual(resp.json()["detail"]["code"], "BOARD_QUARANTINED")


if __name__ == "__main__":
    unittest.main()
