"""A run on a board lasts up to ten minutes.

Up to 20 s the flash answer waits for the result, as it always has. A longer run is answered at
once (202) with the job's reference and read back with result_url: nobody holds a request open
for ten minutes. The bench is never touched here: `_flash` is replaced, or the Pi is mocked."""

from __future__ import annotations

import os
import secrets
import tempfile
import threading
import time
import unittest
from unittest.mock import patch

_TMP = os.environ.get("CLOUDHIL_DATA") or tempfile.mkdtemp(prefix="cloudhil-longrun-")
os.environ.setdefault("CLOUDHIL_DATA", _TMP)

from fastapi import HTTPException  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from cloudhil import app as appmod, pi_runner, store  # noqa: E402
from cloudhil.app import app  # noqa: E402

_IPS = [0]
FW = {"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")}


class _Bench:
    """Stands for `_flash`: takes the job, optionally waits, stores the result like the real one."""

    def __init__(self, *, wait: threading.Event | None = None, refuse: HTTPException | None = None, start: bool = True):
        self.wait, self.refuse, self.start = wait, refuse, start
        self.calls: list[dict] = []

    def __call__(self, request, board, firmware, uart_seconds, session, *, key_hash, selftest=False, preset=None, caches=False):
        self.calls.append(
            {"board": board, "uart_seconds": uart_seconds, "preset": preset, "caches": caches, "bytes": firmware.file.read()}
        )
        if self.refuse is not None and not self.start:
            raise self.refuse
        if preset and preset.get("on_start"):
            preset["on_start"]()
        if self.wait is not None:
            self.wait.wait(10)
        if self.refuse is not None:
            raise self.refuse
        job = (preset or {}).get("job") or secrets.token_hex(8)
        token = (preset or {}).get("token") or "cr_short"
        result = {"uart": {"device": True, "bytes": 5, "text": "hello"}, "erased": True, "run_s": float(uart_seconds)}
        store.job_insert(job, board, "ok", "log", key_hash, result, access_hash=store.token_hash(token))
        return {"ok": True, "job": job, "result_token": token, "board": board, "result": result}


class LongRunTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.client = TestClient(app)
        cls.client.__enter__()

    @classmethod
    def tearDownClass(cls):
        cls.client.__exit__(None, None, None)

    def setUp(self):
        _IPS[0] += 1
        self.ip = f"192.0.2.{_IPS[0]}"  # the caps are per address: one address per test

    def _post(self, seconds, ip=None, **data):
        return self.client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "uart_seconds": str(seconds), **data},
            files=FW,
            headers={"X-Real-IP": ip or self.ip},
        )

    def test_the_ceiling_is_ten_minutes(self):
        self.assertEqual(appmod._uart_seconds("600"), 600.0)
        self.assertEqual(appmod._uart_seconds("601"), 600.0)
        self.assertEqual(appmod._uart_seconds("86400"), 600.0)
        self.assertEqual(appmod._uart_seconds("20"), 20.0)
        self.assertEqual(appmod._uart_seconds("-3"), 0.0)
        self.assertEqual(pi_runner.UART_MAX_S, appmod.RUN_MAX_S)
        # the capture on the bench host outlasts the longest run it serves
        self.assertGreater(pi_runner.UART_WAIT_MAX_S, pi_runner.UART_MAX_S)

    def test_a_run_of_twenty_seconds_is_still_waited_for(self):
        bench = _Bench()
        with patch("cloudhil.app._flash", bench):
            r = self._post(20)
        self.assertEqual(r.status_code, 200, r.text)
        self.assertIsNone(bench.calls[0]["preset"])
        self.assertNotIn("status", r.json())

    def test_a_long_run_is_answered_at_once_then_read_back(self):
        gate = threading.Event()
        bench = _Bench(wait=gate)
        with patch("cloudhil.app._flash", bench), patch("cloudhil.app._LONG_FIRST_WAIT", 0.3):
            t0 = time.monotonic()
            r = self._post(120)
            self.assertLess(time.monotonic() - t0, 5)
            self.assertEqual(r.status_code, 202, r.text)
            first = r.json()
            self.assertEqual(first["status"], "running")
            self.assertTrue(first["ok"] and first["result_token"].startswith("cr_"))
            self.assertEqual(first["run_s"], 120.0)
            self.assertGreaterEqual(first["poll_after_s"], 100)
            self.assertIsNone(first["summary"]["ok"])
            self.assertNotIn("result", first)
            job, token = first["job"], first["result_token"]
            self.assertIn(f"/api/v1/jobs/{job}?token={token}", first["result_url"])
            # the image was read before the answer left: the request is over, the run is not
            self.assertEqual(bench.calls[0]["bytes"], b"\x00\x01\x02\x03")

            live = self.client.get(f"/api/v1/jobs/{job}", params={"token": token})
            self.assertEqual(live.status_code, 200, live.text)
            self.assertEqual(live.json()["status"], "running")
            self.assertEqual(live.json()["id"], job)
            # the reference is the token: without it, or with another, the job does not exist
            self.assertEqual(self.client.get(f"/api/v1/jobs/{job}", params={"token": "cr_other"}).status_code, 404)
            self.assertEqual(self.client.get(f"/api/v1/jobs/{job}").status_code, 401)

            gate.set()
            for _ in range(50):
                done = self.client.get(f"/api/v1/jobs/{job}", params={"token": token}).json()
                if done["status"] == "ok":
                    break
                time.sleep(0.05)
        self.assertEqual(done["status"], "ok", done)
        self.assertEqual(done["summary"]["serial"], "hello")
        self.assertTrue(done["summary"]["erased"])

    def test_a_long_run_waiting_for_the_bench_says_queued(self):
        entry = {"state": "queued", "board": "nucleo-f4", "accepted": time.time() - 4, "started": 0.0, "run_s": 300.0}
        view = appmod._long_view(entry)
        self.assertEqual(view["status"], "queued")
        self.assertEqual(view["summary"]["verdict"], "queued")
        entry.update(state="running", started=time.time() - 10)
        view = appmod._long_view(entry)
        self.assertEqual(view["status"], "running")
        self.assertTrue(300 <= view["poll_after_s"] <= 320, view)
        entry["started"] = time.time() - 400  # past its time: come back soon, not in five minutes
        self.assertEqual(appmod._long_view(entry)["poll_after_s"], 10)

    def test_a_refusal_known_at_once_comes_back_on_the_post(self):
        refusal = HTTPException(400, {"code": "ELF_REJECTED", "message": "firmware 1 B .. 2 MiB"})
        with patch("cloudhil.app._flash", _Bench(refuse=refusal, start=False)):
            r = self._post(300)
        self.assertEqual(r.status_code, 400, r.text)
        self.assertEqual(r.json()["detail"]["code"], "ELF_REJECTED")

    def test_a_long_run_that_fails_later_is_read_as_an_error(self):
        gate = threading.Event()
        refusal = HTTPException(500, {"code": "INTERNAL", "message": "bench fell over"})
        with patch("cloudhil.app._flash", _Bench(wait=gate, refuse=refusal)), patch("cloudhil.app._LONG_FIRST_WAIT", 0.3):
            first = self._post(60).json()
            gate.set()
            for _ in range(50):
                got = self.client.get(f"/api/v1/jobs/{first['job']}", params={"token": first["result_token"]}).json()
                if got["status"] == "error":
                    break
                time.sleep(0.05)
        self.assertEqual(got["status"], "error", got)
        self.assertFalse(got["summary"]["ok"])
        self.assertIn("bench fell over", got["summary"]["text"])
        self.assertIn("the bench took the job", got["summary"]["text"])

    def test_one_caller_gets_thirty_minutes_of_long_runs_an_hour(self):
        with patch("cloudhil.app._flash", _Bench()):
            for _ in range(3):  # 3 x 600 s = the whole allowance
                self.assertEqual(self._post(600).status_code, 200)
            over = self._post(600)
            self.assertEqual(over.status_code, 429, over.text)
            self.assertEqual(over.json()["detail"]["code"], "RATE_LIMIT")
            self.assertIn("30 minutes", over.json()["detail"]["message"])
            # a short run is not counted, and another caller is not concerned
            self.assertEqual(self._post(20).status_code, 200)
            self.assertEqual(self._post(600, ip="198.51.100.77").status_code, 200)

    def test_a_run_the_board_never_ran_gives_its_time_back(self):
        busy = HTTPException(429, {"code": "BOARD_BUSY", "message": "flash bench busy"})
        with patch("cloudhil.app._flash", _Bench(refuse=busy, start=False)):
            for _ in range(5):
                r = self._post(600)
                self.assertEqual(r.json()["detail"]["code"], "BOARD_BUSY", r.text)

    def test_a_bench_held_by_a_long_run_answers_busy_at_once(self):
        held, release = threading.Event(), threading.Event()

        def holder():
            with appmod._flash_lock:
                held.set()
                release.wait(20)

        t = threading.Thread(target=holder, daemon=True)
        t.start()
        self.assertTrue(held.wait(5))
        try:
            with (
                patch("cloudhil.app._pi_reachable_within", return_value=True),
                patch("cloudhil.app._ensure_pi_runner"),
                patch.dict(appmod._bench_run, {"until": time.time() + 480}),
            ):
                t0 = time.monotonic()
                r = self._post(1)
                waited = time.monotonic() - t0
        finally:
            release.set()
            t.join(5)
        self.assertEqual(r.status_code, 429, r.text)
        d = r.json()["detail"]
        self.assertEqual(d["code"], "BOARD_BUSY")
        self.assertTrue(400 < d["retry_after_s"] <= 480, d)
        self.assertIn("held by a longer run", d["cause"])
        self.assertLess(waited, 10, "the caller was kept waiting for a bench that would not be free in time")

    def test_a_session_is_not_ended_while_another_run_holds_the_bench(self):
        class Held:
            def acquire(self, *a, **k):
                return False

            def release(self):
                raise AssertionError("never acquired")

        sid = "c0ffee0000000001"
        store.session_create(sid, "disco-h7", "", 1, oneshot=True)
        with patch("cloudhil.app._flash_lock", Held()), patch("cloudhil.app._erase_board", side_effect=AssertionError("erase")):
            out = appmod._end_session(sid, "idle")
        self.assertEqual(out.get("error"), "busy")
        row = store.session_get(sid)
        # still open: it will be ended, and the board erased, once the bench is free
        self.assertEqual(row["status"], "open")
        self.assertGreater(int(row["expires"]), int(time.time()) + 30)
        store.session_end(sid, {"ok": True, "reason": "test"})

    def test_holding_a_session_never_shortens_it(self):
        sid = "c0ffee0000000002"
        store.session_create(sid, "lpc55569-evk", "", 500, oneshot=True)
        before = int(store.session_get(sid)["expires"])
        store.session_hold(sid, 10)
        self.assertEqual(int(store.session_get(sid)["expires"]), before)
        store.session_hold(sid, 900)
        self.assertGreater(int(store.session_get(sid)["expires"]), before + 300)
        store.session_end(sid, {"ok": True, "reason": "test"})

    def test_the_host_is_not_probed_while_a_flash_holds_the_bench(self):
        """The probe gets no answer while the programmer talks to a board: it would record the
        host as down in the middle of every flash."""
        with patch("cloudhil.app._pi_probe", side_effect=AssertionError("probed during a flash")):
            appmod._flash_marker(True)
            try:
                with appmod._pi_lock:
                    appmod._pi_cache.update(pi=True, ts=0.0)
                failed = appmod._pi_health["failed"]
                appmod._refresh_pi_cache(blocking=True)
                self.assertTrue(appmod._pi_cache["pi"])
                self.assertGreater(appmod._pi_cache["ts"], 0.0)  # fresh: nobody else probes either
                self.assertEqual(appmod._pi_health["failed"], failed)
            finally:
                appmod._flash_marker(False)
        with patch("cloudhil.app._pi_probe", return_value=(True, set())) as probe:
            appmod._refresh_pi_cache(blocking=True)
            self.assertTrue(probe.called)  # the bench is free again: the probe is back

    def test_the_marker_read_by_the_watchdog_follows_the_bench(self):
        appmod._flash_marker(True)
        self.assertTrue(appmod._marker_on.is_set() and appmod.FLASH_MARKER.exists())
        appmod._flash_marker(False)
        self.assertFalse(appmod._marker_on.is_set() or appmod.FLASH_MARKER.exists())


class SerialCaptureTests(unittest.TestCase):
    """Ten minutes at 115200 baud is megabytes: the capture keeps the start and the end, counts the rest."""

    def _capture(self):
        cap = pi_runner._UartCapture.__new__(pi_runner._UartCapture)
        cap.dev, cap.buf, cap.tail, cap.total, cap.error, cap._fd = "/dev/null", b"", b"", 0, "", None
        return cap

    def test_a_short_output_is_whole(self):
        cap = self._capture()
        cap._keep(b"hello\r\n")
        out = cap.close()
        self.assertEqual((out["bytes"], out["text"]), (7, "hello\r\n"))
        self.assertNotIn("tail", out)

    def test_a_long_output_keeps_its_start_and_its_end(self):
        cap = self._capture()
        cap._keep(b"START" + b"a" * 1000)
        for _ in range(3000):
            cap._keep(b"x" * 997)
        cap._keep(b"RESULT=42\r\n")
        out = cap.close()
        total = 5 + 1000 + 3000 * 997 + 11
        self.assertEqual(out["bytes"], total)
        self.assertTrue(out["text"].startswith("START") and len(out["text"]) == pi_runner.UART_HEAD)
        self.assertTrue(out["tail"].endswith("RESULT=42\r\n") and len(out["tail"]) == pi_runner.UART_TAIL)
        self.assertEqual(out["skipped_bytes"], total - pi_runner.UART_HEAD - pi_runner.UART_TAIL)
        # nothing but the two ends is held
        self.assertLessEqual(len(cap.buf) + len(cap.tail), pi_runner.UART_HEAD + pi_runner.UART_TAIL)

    def test_the_end_reaches_the_summary(self):
        result = {"uart": {"device": True, "bytes": 9000, "text": "boot", "tail": "RESULT=42"}, "erased": True}
        summary = appmod._job_summary("nucleo-f4", "ok", result)
        self.assertEqual(summary["serial_tail"], "RESULT=42")
        self.assertEqual(summary["serial_bytes"], 9000)
        self.assertNotIn("serial_tail", appmod._job_summary("nucleo-f4", "ok", {"uart": {"bytes": 4, "text": "boot"}}))


if __name__ == "__main__":
    unittest.main()


class DetachedRunTest(unittest.TestCase):
    """Above 20 s the runner is started detached on the flash host and read back afterwards."""

    def _run(self, answers, run_s=40.0, tag="0123456789abcdef", alive=True):
        import subprocess as sp

        from cloudhil import app as appmod

        calls = []

        def fake(cmd, **kw):
            calls.append(cmd[-1])
            nxt = answers.pop(0) if answers else ("CLOUDHIL_WAIT\n", "", 0)
            if isinstance(nxt, Exception):
                raise nxt
            out, err, code = nxt
            return sp.CompletedProcess(cmd, code, out, err)

        clock = {"t": 0.0}

        def nap(s):
            clock["t"] += s

        with (
            patch("cloudhil.app.subprocess.run", fake),
            patch("cloudhil.app.time.sleep", nap),
            patch("cloudhil.app.time.monotonic", lambda: clock["t"]),
            patch("cloudhil.app._host_link_alive", lambda: alive),
        ):
            got = appmod._pi_json_run(["py", "runner", "lpc-flash", "--elf", "/tmp/x y.elf"], run_s, tag)
        return got, calls, clock["t"]

    def test_short_run_is_one_command_as_before(self):
        from cloudhil import app as appmod

        with patch("cloudhil.app._pi_json", return_value={"ok": True}) as one:
            self.assertEqual(appmod._pi_json_run(["a"], 20.0, "0123456789abcdef"), {"ok": True})
        one.assert_called_once_with(["a"], timeout=170)

    def test_long_run_is_started_then_read_back(self):
        import subprocess as sp

        done = 'CLOUDHIL_DONE 0\n{"ok": true, "mailbox": {"ok": true}}\n'
        got, calls, waited = self._run([
            ("CLOUDHIL_STARTED\n", "", 0),
            ("CLOUDHIL_WAIT\n", "", 0),
            sp.TimeoutExpired("ssh", 15),  # the connection is lost for a while
            ("", "ssh: connection lost", 255),
            (done, "", 0),
        ])
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["parsed"]["mailbox"], {"ok": True})
        self.assertIn("nohup setsid sh -c", calls[0])
        self.assertIn("'/tmp/x y.elf'", calls[0].replace("'\"'\"'", "'"))  # the path stays one word
        self.assertIn("/tmp/cloudhil-0123456789abcdef.run", calls[0])
        self.assertGreaterEqual(waited, 40.0)  # nothing is asked of the host while the firmware runs

    def test_runner_that_failed_says_so(self):
        got, _, _ = self._run([("CLOUDHIL_STARTED\n", "", 0), ('CLOUDHIL_DONE 1\n{"ok": false, "error": "RuntimeError: x"}\n', "", 0)])
        self.assertFalse(got["ok"])
        self.assertEqual(got["parsed"]["error"], "RuntimeError: x")
        self.assertEqual(got["returncode"], 1)

    def test_host_that_answers_without_a_result_ends_after_the_grace(self):
        got, calls, waited = self._run([("CLOUDHIL_STARTED\n", "", 0)])  # then CLOUDHIL_WAIT for ever
        self.assertFalse(got["ok"])
        self.assertIn("has no answer from the run", got["detail"])
        self.assertEqual(got["returncode"], 1)  # the run is lost; the link is not
        self.assertLess(waited, 40.0 + 150.0 + 10.0)

    def test_host_that_does_not_answer_is_waited_for_much_longer(self):
        import subprocess as sp

        down = [sp.TimeoutExpired("ssh", 15)] * 60  # four minutes without the host, past the short grace
        done = 'CLOUDHIL_DONE 0\n{"ok": true}\n'
        got, calls, waited = self._run([("CLOUDHIL_STARTED\n", "", 0), *down, (done, "", 0)])
        self.assertTrue(got["ok"], got)
        self.assertEqual(got["host_link"]["reads_lost"], 60)
        self.assertGreater(waited, 40.0 + 150.0)

    def test_host_that_never_comes_back_ends_as_a_lost_host(self):
        import subprocess as sp

        got, calls, waited = self._run([("CLOUDHIL_STARTED\n", "", 0), *([sp.TimeoutExpired("ssh", 15)] * 400)])
        self.assertFalse(got["ok"])
        self.assertEqual(got["returncode"], 255)
        self.assertIn("no answer from the flash host within 940 s", got["detail"])
        self.assertIn("CLOUDHIL_EXIT 255", got["detail"])

    def test_start_that_fails_is_not_waited_for(self):
        got, calls, waited = self._run([("", "ssh: no route", 255)])
        self.assertFalse(got["ok"])
        self.assertEqual(len(calls), 1)
        self.assertEqual(waited, 0.0)
        self.assertIn("CLOUDHIL_EXIT 255", got["detail"])

    def test_bad_tag_never_reaches_a_shell(self):
        got, calls, _ = self._run([], tag="x; rm -rf /")
        self.assertFalse(got["ok"])
        self.assertEqual(calls, [])

    def test_link_is_counted_during_the_run(self):
        done = 'CLOUDHIL_DONE 0\n{"ok": true}\n'
        got, _, _ = self._run([("CLOUDHIL_STARTED\n", "", 0), (done, "", 0)], run_s=120.0, alive=False)
        self.assertTrue(got["ok"])
        self.assertEqual(got["host_link"], {"checks": 5, "lost": 5, "reads_lost": 0})
        got, _, _ = self._run([("CLOUDHIL_STARTED\n", "", 0), (done, "", 0)], run_s=120.0, alive=True)
        self.assertEqual(got["host_link"]["lost"], 0)


class DetachedShellTest(unittest.TestCase):
    """The wrapper itself, run by a real shell on this machine in place of the flash host."""

    def _go(self, cmd, run_s=21.0):
        tag = secrets.token_hex(8)
        real_sleep = time.sleep

        def nap(s):
            real_sleep(min(s, 0.2))  # the run is short here; the waits are not what is tested

        with (
            patch("cloudhil.app.PI_SSH", ["sh", "-c"]),
            patch("cloudhil.app._host_link_alive", lambda: True),
            patch("cloudhil.app._wait_run", lambda run_s, t0: {"checks": 0, "lost": 0}),
            patch("cloudhil.app.time.sleep", nap),
        ):
            got = appmod._run_detached(cmd, run_s, tag)
        for ext in ("", ".part", ".err", ".rc"):
            self.assertFalse(os.path.exists(f"/tmp/cloudhil-{tag}.run{ext}"), ext)  # nothing is left behind
        return got

    def test_output_error_and_status_come_back(self):
        got = self._go("echo one; echo two >&2; sleep 0.3; echo three")
        self.assertEqual(got["stdout"].split(), ["one", "three"])
        self.assertEqual(got["stderr"].strip(), "two")
        self.assertEqual(got["returncode"], 0)

    def test_a_script_that_exits_by_itself_still_reports(self):
        # the programmer's script ends with `exit $rc`: it must not skip the status file
        got = self._go("echo CLOUDHIL_UART '{}'; rc=3; exit $rc")
        self.assertEqual(got["returncode"], 3)
        self.assertIn("CLOUDHIL_UART", got["stdout"])

    def test_background_job_and_wait_as_in_the_programmer_script(self):
        got = self._go("(sleep 0.2; echo late) > /dev/null & n=0; while [ $n -lt 2 ]; do n=$((n+1)); done; echo ran $n; wait; exit 0")
        self.assertEqual(got["stdout"].strip(), "ran 2")
        self.assertEqual(got["returncode"], 0)

