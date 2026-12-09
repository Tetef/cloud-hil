"""A board whose erase failed is given to nobody until it is erased.

Seen on 2026-12-09: the flash host stopped answering at the end of a run, the erase failed, and
the session was recorded as ended with the firmware still on the board. The session now stays
open (the board answers "busy" to anybody else) and the sweeper tries the erase again."""

from __future__ import annotations

import os
import tempfile
import time
import unittest
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-erase-owed-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from cloudhil import app as appmod, store  # noqa: E402

store.init()

FAIL = {"ok": False, "error": "TimeoutExpired"}
DONE = {"ok": True, "kind": "openocd"}


class EraseOwedTest(unittest.TestCase):
    def setUp(self):
        appmod._erase_tries.clear()
        # Sweeper threads left by the apps of other test files must find nothing to end here:
        # they would end these sessions in the middle of a test, with its patches in place.
        for name in ("sessions_open", "sessions_expired"):
            quiet = patch(f"cloudhil.store.{name}", return_value=[])
            quiet.start()
            self.addCleanup(quiet.stop)

    def _open(self, sid, board="nucleo-f4"):
        # A long life: the sweeper of another test's app must not end it in the middle of this one.
        store.session_create(sid, board, "", 500, oneshot=True)
        self.addCleanup(lambda: (store.session_end(sid, {"ok": True, "reason": "test"}), store.board_quarantine_clear(board)))

    def test_failed_erase_keeps_the_board_and_is_tried_again(self):
        sid = "e7a5e00000000001"
        self._open(sid)
        with patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            out = appmod._end_session(sid, "oneshot")
        self.assertFalse(out["ok"])
        self.assertTrue(out["retry"])
        row = store.session_get(sid)
        self.assertEqual(row["status"], "open")  # nobody else is given this board
        self.assertGreaterEqual(int(row["expires"]), int(time.time()) + 25)
        self.assertEqual(appmod._erase_tries[sid], 1)
        self.assertEqual(store.session_open_on_board("nucleo-f4")["id"], sid)
        # the host is back: the next pass of the sweeper erases and ends the session
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", return_value=dict(DONE)) as erase:
            out = appmod._end_session(sid, "idle")
        erase.assert_called_once()
        self.assertTrue(out["ok"])
        self.assertEqual(store.session_get(sid)["status"], "ended")
        self.assertNotIn(sid, appmod._erase_tries)

    def test_no_retry_is_attempted_while_the_host_does_not_answer(self):
        sid = "e7a5e00000000002"
        self._open(sid, "disco-h7")
        with patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            appmod._end_session(sid, "oneshot")
        with patch("cloudhil.app._pi_reachable", return_value=False), patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")):
            out = appmod._end_session(sid, "idle")
        self.assertEqual(out.get("error"), "bench host unreachable")
        self.assertEqual(store.session_get(sid)["status"], "open")

    def test_the_wait_between_tries_grows_up_to_five_minutes(self):
        sid = "e7a5e00000000003"
        self._open(sid, "lpc55569-evk")
        waits = []
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", return_value=dict(FAIL)), patch(
            "cloudhil.app.store.session_hold", side_effect=lambda s, n: waits.append(n)
        ):
            for _ in range(6):
                appmod._end_session(sid, "idle")
        self.assertEqual(waits, [30, 60, 120, 300, 300, 300])

    def test_after_too_many_failures_the_board_is_set_aside(self):
        sid = "e7a5e00000000004"
        self._open(sid, "nucleo-n6")
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            for _ in range(appmod._ERASE_TRIES):
                appmod._end_session(sid, "idle")
        self.assertEqual(store.session_get(sid)["status"], "ended")
        self.assertEqual(store.board_quarantine_reason("nucleo-n6"), "erase failed")  # still given to nobody

    def test_an_outage_of_the_host_never_sets_a_board_aside(self):
        sid = "e7a5e00000000007"
        self._open(sid, "disco-h7")
        with patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            appmod._end_session(sid, "oneshot")
        waits = []
        with patch("cloudhil.app._pi_reachable", return_value=False), patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")), patch(
            "cloudhil.app.store.session_hold", side_effect=lambda s, n: waits.append(n)
        ):
            for _ in range(3 * appmod._ERASE_TRIES):
                appmod._end_session(sid, "idle")
        self.assertEqual(set(waits), {60})
        self.assertEqual(appmod._erase_tries[sid], 1)
        self.assertEqual(store.session_get(sid)["status"], "open")
        self.assertIsNone(store.board_quarantine_reason("disco-h7"))

    def test_a_board_already_set_aside_is_not_retried(self):
        sid = "e7a5e00000000005"
        self._open(sid, "nucleo-f4")
        store.board_quarantine("nucleo-f4", "swd lost after flash")
        with patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            out = appmod._end_session(sid, "oneshot")
        self.assertNotIn("retry", out)
        self.assertEqual(store.session_get(sid)["status"], "ended")

    def test_a_successful_erase_ends_the_session_as_before(self):
        sid = "e7a5e00000000006"
        self._open(sid, "disco-h7")
        with patch("cloudhil.app._erase_board", return_value=dict(DONE)):
            out = appmod._end_session(sid, "oneshot")
        self.assertTrue(out["ok"])
        self.assertEqual(store.session_get(sid)["status"], "ended")


    def test_the_result_says_the_erase_is_owed(self):
        box = {"nn_magic": "0x4e4e4f4b", "nn_pass": 1, "nn_fail": 0, "nn_out": [], "ok": True}
        base = {"mailbox": box, "uart": {"bytes": 3, "text": "ok\n"}, "run_s": 2.0, "duration_s": 9.0, "erased": False}
        owed = appmod._job_summary("nucleo-f4", "ok", {**base, "erase_retry": True})
        self.assertIn("board not erased yet", owed["text"])
        self.assertIn("given to nobody else", owed["text"])
        self.assertFalse(owed["erased"])
        plain = appmod._job_summary("nucleo-f4", "ok", dict(base))
        self.assertIn("board not erased.", plain["text"])



class SetAsideRecheckTest(unittest.TestCase):
    """A board the service set aside itself comes back when an erase succeeds."""

    def tearDown(self):
        for bid in ("disco-h7", "nucleo-f4"):
            store.board_quarantine_clear(bid)

    def test_board_comes_back_when_the_erase_succeeds(self):
        store.board_quarantine("disco-h7", "swd lost after flash")
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", return_value=dict(DONE)) as erase:
            appmod._recheck_set_aside()
        erase.assert_called_once()
        self.assertIsNone(store.board_quarantine_reason("disco-h7"))

    def test_board_stays_aside_when_the_erase_fails(self):
        store.board_quarantine("disco-h7", "swd lost after flash")
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", return_value=dict(FAIL)):
            appmod._recheck_set_aside()
        self.assertEqual(store.board_quarantine_reason("disco-h7"), "swd lost after flash")

    def test_board_set_aside_by_a_person_is_left_alone(self):
        store.board_quarantine("nucleo-f4", "maintenance")
        with patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")):
            appmod._recheck_set_aside()
        self.assertEqual(store.board_quarantine_reason("nucleo-f4"), "maintenance")

    def test_nothing_is_tried_while_the_host_does_not_answer(self):
        store.board_quarantine("disco-h7", "erase failed")
        with patch("cloudhil.app._pi_reachable", return_value=False), patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")):
            appmod._recheck_set_aside()
        self.assertEqual(store.board_quarantine_reason("disco-h7"), "erase failed")


class LostHostTest(unittest.TestCase):
    def test_a_lost_connection_is_not_reported_as_lost_debug_access(self):
        out = appmod._job_summary("disco-h7", "error", {"host_lost": True, "swd_lost": False, "erased": False, "erase_retry": True}, "CLOUDHIL_EXIT 255")
        self.assertIn("connection to the flash host was lost", out["text"])
        self.assertNotIn("quarantined", out["text"])
        self.assertIn("board not erased yet", out["text"])



def test_a_held_board_says_why_and_when_to_try_again():
    """A caller who opened no session is not told "board has an open session"."""
    import time as _time

    from fastapi import HTTPException

    from cloudhil import app as appmod

    now = int(_time.time())
    cases = [
        # (session row, erase tries known, run in progress) -> (word in the message, delay)
        ({"id": "a" * 16, "oneshot": 1, "expires": now + 120}, 2, 0, "erased after the previous run", 130),
        ({"id": "b" * 16, "oneshot": 1, "expires": now + 200}, 0, 30, "another run holds this board", 45),
        ({"id": "c" * 16, "oneshot": 1, "expires": now + 50}, 0, 0, "another run holds this board", 60),
        ({"id": "d" * 16, "oneshot": 0, "expires": now + 80}, 0, 0, "in a session", 90),
        ({"id": "e" * 16, "oneshot": 1, "expires": now - 5}, 1, 0, "erased after the previous run", 10),
    ]
    for row, tries, running, word, delay in cases:
        appmod._erase_tries.clear()
        if tries:
            appmod._erase_tries[row["id"]] = tries
        appmod._bench_run["until"] = _time.time() + running if running else 0.0
        try:
            appmod._board_held("disco-h7", row)
        except HTTPException as exc:
            detail = exc.detail
            assert exc.status_code == 409 and detail["code"] == "BOARD_BUSY", detail
            assert word in detail["message"], detail
            assert "open session" not in detail["message"], detail
            assert abs(detail["retry_after_s"] - delay) <= 2, (detail, delay)
            assert str(detail["retry_after_s"]) in detail["hint"] and "/api/v1/boards" in detail["hint"], detail
        else:
            raise AssertionError("a held board must be refused")
    appmod._erase_tries.clear()
    appmod._bench_run["until"] = 0.0


if __name__ == "__main__":
    unittest.main()
