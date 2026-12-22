"""Readable job result, raw log cut on whole lines, serial capture that covers the run."""
from __future__ import annotations

import importlib.util
import os
import sys
import tempfile
import threading
import time
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "src"))
os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-jobres-"))

from cloudhil import app as appmod  # noqa: E402

OPENOCD_LOG = "\n".join(
    ["Open On-Chip Debugger 0.12.0"]
    + [f"Info : line number {i} of a long programming log with some padding text" for i in range(60)]
    + ["Error: checksum mismatch - attempting binary compare", "** Verify Failed **"]
)


def test_log_is_cut_between_lines_and_says_so():
    out = appmod._bounded_log(OPENOCD_LOG)
    assert len(out) <= appmod._LOG_LIMIT + 60
    lines = out.splitlines()
    assert lines[0].startswith("[… ") and lines[0].endswith("omitted]")
    originals = set(OPENOCD_LOG.splitlines())
    assert all(ln in originals for ln in lines[1:])  # every kept line is whole
    assert lines[-1] == "** Verify Failed **"


def test_short_log_is_untouched():
    assert appmod._bounded_log("a\nb\n") == "a\nb"
    assert appmod._bounded_log("") == ""


def test_scrub_hides_probe_serial():
    assert appmod._scrub("adapter serial 0031ABC ok", "0031ABC") == "adapter serial SN ok"


def _ok_result():
    return {
        "mailbox": {"base": "0x2002ff00", "nn_magic": "0x4e4e4f4b", "nn_pass": 1, "nn_fail": 0,
                    "nn_out": ["0x00000001"], "ok": True},
        "uart": {"device": True, "bytes": 27, "text": "Cloudhil hello from nucleo-f4\r\n"},
        "erased": True,
        "run_s": 2.0,
        "duration_s": 14.2,
    }


def test_summary_of_a_successful_job():
    s = appmod._job_summary("nucleo-f4", "ok", _ok_result(), "Info : fine")
    assert s["ok"] is True and s["verdict"] == "pass" and s["cause"] is None
    assert s["serial"].startswith("Cloudhil hello") and s["serial_bytes"] == 27
    assert s["mailbox"] == {"ok": True, "magic": "0x4e4e4f4b", "pass": 1, "fail": 0, "out": ["0x00000001"]}
    assert s["duration_s"] == 14.2 and s["run_s"] == 2.0 and s["erased"] is True
    assert "14.2 s round trip" in s["text"] and "mailbox NNOK" in s["text"]


def test_summary_of_a_failed_job_gives_one_sentence():
    s = appmod._job_summary("nucleo-f4", "error", {"erased": True, "duration_s": 9.0}, appmod._bounded_log(OPENOCD_LOG))
    assert s["ok"] is False and s["verdict"] == "flash_failed"
    assert s["cause"] == "The image did not read back identical after programming."
    assert s["cause"].count(".") == 1 and "\n" not in s["cause"]
    assert s["text"].endswith(s["cause"])


def test_summary_without_mailbox_and_with_failed_checks():
    r = _ok_result()
    r["mailbox"] = {"nn_magic": "0x00000000", "ok": False}
    assert appmod._job_summary("disco-h7", "ok", r)["verdict"] == "no_mailbox"
    r = _ok_result()
    r["mailbox"]["nn_fail"] = 2
    s = appmod._job_summary("disco-h7", "ok", r)
    assert s["verdict"] == "fail" and "2 failed" in s["cause"]


def test_causes_for_early_stops_and_lost_debug():
    assert "unreachable" in appmod._failure_cause("pi unreachable", None)
    assert "busy" in appmod._failure_cause("busy", None)
    assert "quarantined" in appmod._failure_cause("", {"swd_lost": True})
    assert "outside" in appmod._failure_cause("", {"runner_error": "load address outside AXISRAM"})
    assert appmod._failure_cause("Error: something odd happened", None) == "The programmer reported: something odd happened."
    assert "raw log" in appmod._failure_cause("", None)


def test_old_jobs_get_a_summary_too():
    appmod.store.init()
    appmod.store.job_insert("00000000000000aa", "nucleo-f4", "error", "pi unreachable")
    appmod.store.job_insert("00000000000000ab", "nucleo-f4", "ok", "Info : done", None, _ok_result())
    with patch("cloudhil.app._bearer", return_value=None):
        bad = appmod.api_job("00000000000000aa", authorization="Bearer test")
        good = appmod.api_job("00000000000000ab", authorization="Bearer test")
    assert bad["status"] == "error" and bad["summary"]["ok"] is False and "unreachable" in bad["summary"]["cause"]
    assert bad["detail"] == bad["log"] == "pi unreachable"
    assert set(good) == {"id", "ts", "board", "status", "summary", "result", "log", "detail", "questions"}
    assert good["summary"]["verdict"] == "pass" and good["result"]["mailbox"]["ok"] is True


def test_runner_files_are_copied_once_then_cached():
    appmod._runner_sync_forget()
    with patch("cloudhil.app._copy_pi_runner") as copy:
        appmod._ensure_pi_runner()
        appmod._ensure_pi_runner()
        assert copy.call_count == 1
        appmod._runner_sync_forget()  # a failed job forces a fresh copy
        appmod._ensure_pi_runner()
        assert copy.call_count == 2
    appmod._runner_sync_forget()


def test_failed_copy_is_not_cached():
    appmod._runner_sync_forget()
    with patch("cloudhil.app._copy_pi_runner", side_effect=RuntimeError("down")) as copy:
        for _ in range(2):
            try:
                appmod._ensure_pi_runner()
            except RuntimeError:
                pass
        assert copy.call_count == 2
    appmod._runner_sync_forget()


def _runner():
    spec = importlib.util.spec_from_file_location("pi_runner_t", ROOT / "src/cloudhil/pi_runner.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


def test_capture_keeps_a_line_printed_right_at_boot():
    """The port is open before the 'firmware' writes: nothing printed at boot is lost."""
    runner = _runner()
    master, slave = os.openpty()
    try:
        with patch.object(runner, "_uart_tty", return_value=os.ttyname(slave)):
            cap = runner._UartCapture("SN")
            assert cap.listening
            os.write(master, b"boot line\n")  # written before any read loop
            cap.pump(0.3)
            out = cap.close()
        assert out["device"] is True and "boot line" in out["text"] and out["bytes"] >= 10
    finally:
        os.close(master)
        os.close(slave)


def test_capture_until_stop_file_covers_a_late_run():
    runner = _runner()
    master, slave = os.openpty()
    stop = Path(tempfile.mkdtemp()) / "stop"

    def firmware():
        time.sleep(0.5)  # "programming" takes a while, then the firmware talks
        os.write(master, b"late line\n")
        time.sleep(0.2)
        stop.write_text("")

    try:
        with patch.object(runner, "_uart_tty", return_value=os.ttyname(slave)):
            cap = runner._UartCapture("SN")
            threading.Thread(target=firmware, daemon=True).start()
            t0 = time.time()
            cap.pump(10.0, stop=stop.exists)
            took = time.time() - t0
            out = cap.close()
        assert "late line" in out["text"]
        assert took < 5.0  # stopped by the file, not by the long limit
    finally:
        os.close(master)
        os.close(slave)


def test_capture_without_port_reports_no_device():
    runner = _runner()
    with patch.object(runner, "_uart_tty", return_value=None):
        out = runner._read_uart("SN", 0.1)
    assert out == {"device": False, "bytes": 0, "text": ""}


def test_stop_path_is_allowlisted():
    runner = _runner()
    assert runner.STOP_RE.fullmatch("/tmp/cloudhil-0123456789abcdef.stop")
    assert not runner.STOP_RE.fullmatch("/tmp/cloudhil-0123456789abcdef.stop; rm -rf /")
    assert not runner.STOP_RE.fullmatch("/etc/passwd")


def test_selftest_is_refused_from_outside_and_through_the_proxy():
    from starlette.testclient import TestClient

    with TestClient(appmod.app, client=("203.0.113.9", 50000)) as remote:
        assert remote.post("/internal/selftest?board=nucleo-f4").status_code == 404
    with TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        r = local.post("/internal/selftest?board=nucleo-f4", headers={"X-Real-IP": "203.0.113.9"})
        assert r.status_code == 404
        r = local.post("/internal/selftest?board=nucleo-f4", headers={"X-Forwarded-For": "127.0.0.1"})
        assert r.status_code == 404
        assert local.post("/internal/selftest?board=not-a-board").status_code == 400
    assert "/internal/selftest" not in appmod.app.openapi()["paths"]


def test_selftest_flashes_only_the_official_hello(tmp_path):
    from starlette.testclient import TestClient

    hello = tmp_path / "nucleo-f4.elf"
    official = b"\x7fELF-official-hello" + b"\0" * 300  # big and fresh: startup keeps it
    hello.write_bytes(official)
    seen = {}

    def fake_flash(request, board, firmware, uart_seconds, session, *, key_hash, selftest=False, caches=False):
        seen.update(board=board, data=firmware.file.read(), name=firmware.filename,
                    key_hash=key_hash, selftest=selftest, uart=uart_seconds)
        return {"ok": True, "job": "0" * 16, "board": board}

    with patch.object(appmod, "HELLO_DIR", tmp_path), \
            patch("cloudhil.app._flash", side_effect=fake_flash), \
            TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        r = local.post("/internal/selftest?board=nucleo-f4&uart_seconds=3")
    assert r.status_code == 200 and r.json()["ok"] is True
    assert seen == {"board": "nucleo-f4", "data": official, "name": "hello.elf",
                    "key_hash": None, "selftest": True, "uart": "3"}


def test_public_flash_needs_no_key_and_a_bad_one_does_not_stop_it():
    from starlette.testclient import TestClient

    files = {"firmware": ("f4.elf", b"\x7fELF", "application/octet-stream")}
    with TestClient(appmod.app, client=("127.0.0.1", 50000)) as local:
        # No key: the request gets past authentication and stops at the (invalid) ELF.
        r = local.post("/api/v1/jobs/flash", data={"board": "nucleo-f4"}, files=files)
        assert r.status_code == 400
        assert "key_warning" not in r.json()["detail"]
        # A key that is sent but not valid: the same stop, and the answer says the key was not used.
        r = local.post("/api/v1/jobs/flash", data={"board": "nucleo-f4"}, files=files,
                       headers={"Authorization": "Bearer ch_notakey"})
    assert r.status_code == 400
    assert r.json()["detail"]["key_warning"]["code"] == "UNKNOWN_KEY"


def test_uart_answer_is_read_after_the_marker():
    out = 'noise\nCLOUDHIL_UART {"ok": true, "uart": {"device": true, "bytes": 5, "text": "hello"}}\n'
    assert appmod._parse_uart_line(out)["uart"]["text"] == "hello"
    assert appmod._parse_uart_line("CLOUDHIL_UART not json") == {}
    assert appmod._parse_uart_line("") == {}


def test_runner_signals_ready_before_listening_for_the_stop(tmp_path):
    runner = _runner()
    stop = "/tmp/cloudhil-00000000000000fe.stop"
    ready = Path("/tmp/cloudhil-00000000000000fe.ready")
    for f in (Path(stop), ready):
        f.unlink(missing_ok=True)
    master, slave = os.openpty()

    def firmware():
        for _ in range(100):  # the caller waits for the ready file, then runs
            if ready.exists():
                break
            time.sleep(0.02)
        os.write(master, b"after ready\n")
        time.sleep(0.2)
        Path(stop).write_text("")

    class Args:
        serial = "SN"
        uart_seconds = 0.5
        until = stop

    try:
        with patch.object(runner, "_uart_tty", return_value=os.ttyname(slave)):
            threading.Thread(target=firmware, daemon=True).start()
            out = runner.cmd_uart(Args())
        assert out["ok"] is True and "after ready" in out["uart"]["text"]
    finally:
        os.close(master)
        os.close(slave)
        for f in (Path(stop), ready):
            f.unlink(missing_ok=True)


DIRTY = """Info : flash size = 2048 KiB
CLOUDHIL_CHECK
\t#  0: 0x00000000 (0x4000 16kB) not erased
\t#  1: 0x00004000 (0x4000 16kB) erased
\t#  5: 0x00020000 (0x20000 128kB) not erased
CLOUDHIL_END
shutdown command invoked"""
BLANK = "CLOUDHIL_CHECK\n\tBank is erased\nCLOUDHIL_END\n"


def test_erase_check_output_is_parsed_or_refused():
    assert appmod._parse_erase_check(DIRTY) == {"blank": False, "dirty": [0, 5]}
    assert appmod._parse_erase_check(BLANK) == {"blank": True, "dirty": []}
    # Anything not understood means "do the full mass erase".
    assert appmod._parse_erase_check("") is None
    assert appmod._parse_erase_check("CLOUDHIL_CHECK\nError: target not halted\nCLOUDHIL_END") is None
    assert appmod._parse_erase_check("CLOUDHIL_CHECK\n\tBank is erased\n") is None  # cut log
    assert appmod._parse_erase_check(BLANK.replace("Bank", "#  3: 0x0000c000 (0x4000 16kB) not erased\nBank")) is None
    assert appmod._parse_erase_check("CLOUDHIL_CHECK\n#  2: 0x00008000 (0x4000 16kB) erase state unknown\nCLOUDHIL_END") == {"blank": False, "dirty": [2]}


def _cp(rc, err):
    import subprocess

    return subprocess.CompletedProcess([], rc, "", err)


def test_f4_erase_targets_written_sectors_then_checks_everything():
    calls = []

    def fake_ssh(args, timeout=20):
        calls.append(args[-1])
        return _cp(0, DIRTY if len(calls) == 1 else BLANK)

    with patch("cloudhil.app._ssh", side_effect=fake_ssh):
        out = appmod._openocd_erase("SN123", "stm32f4x")
    assert out["ok"] is True and out["recipe"].startswith("erase_sector 0..5")
    assert len(calls) == 2 and "flash erase_sector 0 0 5" in calls[1] and "mass_erase" not in calls[1]
    assert "flash erase_check 0" in calls[1]


def test_f4_erase_falls_back_to_mass_erase_when_not_proven_blank():
    calls = []

    def fake_ssh(args, timeout=20):
        calls.append(args[-1])
        if len(calls) == 1:
            return _cp(0, DIRTY)
        if len(calls) == 2:
            return _cp(0, DIRTY)  # still dirty after the sector erase
        return _cp(0, "mass erase complete")

    with patch("cloudhil.app._ssh", side_effect=fake_ssh):
        out = appmod._openocd_erase("SN123", "stm32f4x")
    assert out["ok"] is True and len(calls) == 3 and "stm32f2x mass_erase 0" in calls[2]

    calls.clear()

    def fake_ssh2(args, timeout=20):
        calls.append(args[-1])
        return _cp(1, "Error: open failed") if len(calls) == 1 else _cp(0, "ok")

    with patch("cloudhil.app._ssh", side_effect=fake_ssh2):
        out = appmod._openocd_erase("SN123", "stm32f4x")
    assert out["ok"] is True and "mass_erase" in calls[1]


def test_h7_erase_is_unchanged_mass_erase():
    calls = []

    def fake_ssh(args, timeout=20):
        calls.append(args[-1])
        return _cp(0, "ok")

    with patch("cloudhil.app._ssh", side_effect=fake_ssh):
        out = appmod._openocd_erase("SN123", "stm32h7x")
    assert out["ok"] is True and len(calls) == 1 and "stm32h7x mass_erase 0" in calls[0]


def test_raw_bin_is_programmed_at_the_flash_base():
    assert appmod._program_tcl("/tmp/cloudhil-0123456789abcdef.bin") == "program /tmp/cloudhil-0123456789abcdef.bin 0x08000000 verify"
    assert appmod._program_tcl("/tmp/cloudhil-0123456789abcdef.elf") == "program /tmp/cloudhil-0123456789abcdef.elf verify"
    assert appmod._program_tcl("/tmp/cloudhil-0123456789abcdef.hex") == "program /tmp/cloudhil-0123456789abcdef.hex verify"


def test_wrong_address_wins_over_the_verify_error_it_causes():
    log = "Warn : no flash bank found for address 0x00000000\n** Verify Started **\nError: checksum mismatch\n** Verify Failed **"
    assert appmod._failure_cause(log, {}) == "The image has data outside the memory this board accepts."


def test_openapi_documents_summary_and_round_trip():
    spec = appmod.app.openapi()
    flash = spec["paths"]["/api/v1/jobs/flash"]["post"]
    assert "summary" in flash["description"] and "under a minute" in flash["description"]
    assert flash["responses"]["200"]["content"]["application/json"]["example"]["summary"]["verdict"] == "pass"
    assert flash["responses"]["502"]["content"]["application/json"]["example"]["detail"]["summary"]["verdict"] == "flash_failed"
    job = spec["paths"]["/api/v1/jobs/{job_id}"]["get"]
    assert "log" in job["description"] and "detail" in job["description"]
    assert "/internal/selftest" not in spec["paths"]


def test_no_public_text_promises_a_result_in_20_seconds():
    import pathlib

    root = pathlib.Path(appmod.__file__).resolve().parents[2]
    files = ["AGENTS.md", "SKILL.md", "install.md", "README.md", "src/cloudhil/templates/home.html", "src/cloudhil/templates/quickstart.html"]
    bad = ("under 20 seconds", "moins de 20 secondes", "After ≤20s", "wait ≤20s", "waits at most 20 seconds", "attend au plus 20 secondes")
    for name in files:
        text = (root / name).read_text(encoding="utf-8")
        for phrase in bad:
            assert phrase not in text, (name, phrase)
    assert "under 20 seconds" not in appmod.LLMS_TEXT


def test_the_summary_says_the_clock_the_code_started_at():
    """Seen on 2026-12-09: a cycle count turned into milliseconds with the wrong clock (12 MHz, the
    UART clock of the hello, on a CPU that starts at 48). Every successful result now carries it."""
    from cloudhil.app import _job_summary
    from cloudhil.boards import BOARDS

    for board, mhz in (("lpc55569-evk", "48"), ("nucleo-f4", "16"), ("disco-h7", "64"), ("nucleo-n6", "64")):
        s = _job_summary(board, "ok", {"duration_s": 9.0, "run_s": 2.0, "erased": True})
        assert s["clock_hz_at_start"] == BOARDS[board]["clock_hz"] == int(mhz) * 1_000_000, board
        assert f"clock {mhz} MHz when your code started" in s["text"], board
    failed = _job_summary("nucleo-f4", "error", {"duration_s": 3.0}, "pi unreachable")
    assert "clock_hz_at_start" not in failed and "MHz" not in failed["text"]   # nothing ran: no clock to report
