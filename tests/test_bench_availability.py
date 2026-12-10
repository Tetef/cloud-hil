"""The bench is shown as it would serve a flash sent now, and every probe failure is kept with its cause."""
from __future__ import annotations

import os
import tempfile
import time
from unittest.mock import patch

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-avail-"))

import pytest
from starlette.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import pi_runner, store
from cloudhil.boards import BOARDS

ALL_USB = {b["usb_id"].lower() for b in BOARDS.values()}
OUTSIDE = "203.0.113.9"


@pytest.fixture()
def bench(monkeypatch):
    appmod._hits.clear()
    store.init()
    monkeypatch.setattr(appmod, "_pi_poller", lambda: None)
    saved_cache = dict(appmod._pi_cache)
    saved_health = {k: (type(v)(v) if isinstance(v, (set, list)) else v) for k, v in appmod._pi_health.items()}
    for name in ("durations", "failures", "changes"):
        saved_health[name] = list(appmod._pi_health[name])
        appmod._pi_health[name].clear()
    appmod._pi_health.update({"probes": 0, "failed": 0, "last_ok": 0.0, "last_usb": set()})
    with appmod._pi_lock:
        appmod._pi_cache.update({"pi": False, "usb": set(), "ts": 0.0, "wall": 0.0})
    yield
    for name in ("durations", "failures", "changes"):
        appmod._pi_health[name].clear()
        appmod._pi_health[name].extend(saved_health[name])
    appmod._pi_health.update({k: v for k, v in saved_health.items() if k not in ("durations", "failures", "changes")})
    appmod._pi_cache.update(saved_cache)
    appmod._hits.clear()


def _poll(result, why="", seconds=0.3):
    """One poll of the bench host, with the SSH replaced by its outcome."""

    def fake():
        appmod._pi_probe_note.update({"why": why, "s": seconds})
        return result

    with patch("cloudhil.app._pi_probe", side_effect=fake):
        appmod._refresh_pi_cache(blocking=True)


def _status(monkeypatch):
    monkeypatch.setattr(appmod, "_refresh_pi_cache", lambda blocking: None)
    with TestClient(appmod.app, base_url="https://cloudhil.com", client=("127.0.0.1", 50000)) as c:
        return c.get("/api/v1/status").json(), c.get("/api/v1/health").json()


def test_a_short_outage_does_not_take_the_boards_offline(bench, monkeypatch):
    monkeypatch.setattr(appmod, "_PI_GRACE", 60.0)
    _poll((True, set(ALL_USB)))
    _poll((False, set()), why="connect timeout", seconds=4.0)
    status, health = _status(monkeypatch)
    # A flash sent now waits for the host and is served: the boards are still shown ready.
    assert status["bench_state"] == "online"
    assert status["boards_ready"] == 4
    assert all(b["state"] == "ready" for b in status["boards"])
    # The bare probe is not hidden from the watchdog.
    assert health["pi"] is False


def test_past_the_wait_of_a_flash_the_bench_is_shown_offline(bench, monkeypatch):
    monkeypatch.setattr(appmod, "_PI_GRACE", 60.0)
    _poll((True, set(ALL_USB)))
    _poll((False, set()), why="connect timeout", seconds=4.0)
    appmod._pi_health["last_ok"] = time.monotonic() - 61
    status, _ = _status(monkeypatch)
    assert status["bench_state"] == "offline"
    assert status["boards_ready"] == 0


def test_a_host_that_never_answered_is_not_shown_online(bench, monkeypatch):
    monkeypatch.setattr(appmod, "_PI_GRACE", 60.0)
    _poll((False, set()), why="connection refused")
    status, _ = _status(monkeypatch)
    assert status["bench_state"] == "offline"


def test_a_missing_debug_probe_is_never_covered_by_the_grace(bench, monkeypatch):
    monkeypatch.setattr(appmod, "_PI_GRACE", 60.0)
    missing = BOARDS["nucleo-n6"]["usb_id"].lower()
    _poll((True, set(ALL_USB)))
    _poll((True, set(ALL_USB) - {missing}))
    status, _ = _status(monkeypatch)
    states = {b["id"]: b["state"] for b in status["boards"]}
    assert states["nucleo-n6"] == "probe_missing"
    assert status["bench_state"] == "degraded"


def test_failures_and_changes_are_kept_with_their_cause(bench, monkeypatch):
    missing = BOARDS["nucleo-n6"]["usb_id"].lower()
    _poll((True, set(ALL_USB)), seconds=0.4)
    _poll((False, set()), why="connect timeout", seconds=4.1)
    _poll((True, set(ALL_USB) - {missing}), seconds=0.5)
    monkeypatch.setattr(appmod, "_refresh_pi_cache", lambda blocking: None)
    with TestClient(appmod.app, base_url="https://cloudhil.com", client=("127.0.0.1", 50000)) as local:
        body = local.get("/internal/bench-health").json()
        assert local.get("/internal/bench-health", headers={"X-Real-IP": OUTSIDE}).status_code == 404
    assert body["probes"] == 3 and body["failed"] == 1
    assert body["failures"][0]["why"] == "connect timeout" and body["failures"][0]["s"] == 4.1
    kinds = [{k: v for k, v in c.items() if k != "at"} for c in body["changes"]]
    assert {"host": "down", "why": "connect timeout"} in kinds
    assert {"host": "up", "why": ""} in kinds
    assert {"probes_gone": [missing], "probes_back": []} in kinds
    assert body["probe_s"]["max"] == 0.5
    # the same changes are stored, so that they outlive a restart of the service
    stored = [{k: v for k, v in e.items() if k != "at"} for e in body["recorded"]]
    assert {"host": "down", "why": "connect timeout"} in stored
    with TestClient(appmod.app, base_url="https://cloudhil.com", client=("203.0.113.9", 50000)) as remote:
        assert remote.get("/internal/bench-health").status_code == 404
        assert remote.get("/internal/bench-info").status_code == 404
    spec = appmod.app.openapi()
    assert "/internal/bench-health" not in spec["paths"] and "/internal/bench-info" not in spec["paths"]


def test_an_ssh_error_is_kept_as_its_kind_and_never_as_its_text():
    assert appmod._ssh_failure_kind("ssh: connect to host 192.0.2.7 port 22: Connection timed out") == "connect timeout"
    assert appmod._ssh_failure_kind("ssh: connect to host 192.0.2.7 port 22: Connection refused") == "connection refused"
    assert appmod._ssh_failure_kind("something new from 192.0.2.7") == "other"


def test_the_host_report_runs_anywhere_and_carries_no_address():
    info = pi_runner.cmd_info(None)
    assert info["ok"] is True and info["arch"]
    assert set(info["tools"]) >= {"arm-none-eabi-gcc", "unshare", "bwrap"}
    assert pi_runner._no_addr("eth0 192.0.2.7 fe80::1ff:fe23:4567:890a b8:27:eb:00:11:22 ok") == "eth0 <addr> <addr> <addr> ok"
    assert pi_runner._no_addr("to 192.0.2.7:22 and 2001:db8:0:0:0:0:0:1 and ::1") == "to <addr>:22 and <addr> and <addr>"
    # what must stay readable: a time of day, a USB id, a temperature
    for kept in ("2026-12-08T17:32:38+0000 mesh down", "ID 0483:374b ST-LINK", "temp=48.3'C", "throttled=0x50000"):
        assert pi_runner._no_addr(kept) == kept


def test_one_connection_is_shared_when_a_socket_can_live_in_the_data_directory(monkeypatch):
    import stat
    import tempfile as tf
    from pathlib import Path

    root = Path(tf.mkdtemp(prefix="m", dir="/tmp"))
    monkeypatch.setattr(store, "ROOT", root)
    monkeypatch.setattr(appmod, "PI_HOST", "bench")
    monkeypatch.setattr(appmod, "PI_SSH", ["ssh", "-o", "BatchMode=yes", "bench"])
    monkeypatch.setattr(appmod, "PI_SSH_FAST", ["ssh", "-o", "ConnectTimeout=4", "bench"])
    monkeypatch.setattr(appmod, "_MUX_OPTS", [])
    monkeypatch.delenv("CLOUDHIL_SSH_MUX", raising=False)
    (root / "ssh").mkdir(mode=0o700)
    (root / "ssh" / "left-by-the-last-run").write_text("")
    assert appmod._enable_ssh_mux() is True
    assert stat.S_IMODE((root / "ssh").stat().st_mode) == 0o700
    assert list((root / "ssh").iterdir()) == []
    for line in (appmod.PI_SSH, appmod.PI_SSH_FAST):
        assert line[-1] == "bench"  # the host stays last: the options come before it
        assert "ControlMaster=auto" in line and f"ControlPath={root}/ssh/%C" in line
        assert "ServerAliveInterval=10" in line
    assert appmod._enable_ssh_mux() is True  # asked twice: the options are not added twice
    assert appmod.PI_SSH.count("ControlMaster=auto") == 1
    # closing the shared connection asks the master to exit, and never names anything but the host
    seen = []
    monkeypatch.setattr(appmod.subprocess, "run", lambda cmd, **kw: seen.append(cmd))
    appmod._drop_ssh_mux()
    assert seen and seen[0][0] == "ssh" and seen[0][-3:] == ["-O", "exit", "bench"]


def test_the_shared_connection_is_left_out_when_it_cannot_work(monkeypatch):
    import tempfile as tf
    from pathlib import Path

    for case in ("switched off", "no host", "path too long"):
        root = Path(tf.mkdtemp(prefix="m", dir="/tmp"))
        if case == "path too long":
            root = root / ("x" * 60)
            root.mkdir()
        monkeypatch.setattr(store, "ROOT", root)
        monkeypatch.setattr(appmod, "PI_HOST", "" if case == "no host" else "bench")
        monkeypatch.setattr(appmod, "PI_SSH", ["ssh", "bench"])
        monkeypatch.setattr(appmod, "PI_SSH_FAST", ["ssh", "bench"])
        monkeypatch.setattr(appmod, "_MUX_OPTS", [])
        if case == "switched off":
            monkeypatch.setenv("CLOUDHIL_SSH_MUX", "0")
        else:
            monkeypatch.delenv("CLOUDHIL_SSH_MUX", raising=False)
        assert appmod._enable_ssh_mux() is False, case
        assert appmod.PI_SSH == ["ssh", "bench"] and appmod._MUX_OPTS == [], case
        seen = []
        monkeypatch.setattr(appmod.subprocess, "run", lambda cmd, **kw: seen.append(cmd))
        appmod._drop_ssh_mux()
        assert seen == [], case


def test_bench_info_asks_the_host_at_most_once_a_minute(bench, monkeypatch):
    """The info request is heavy on the bench host: a caller that polls gets the kept answer."""
    calls = []

    def fake_pi_json(args, timeout=0):
        calls.append(args[-1])
        return {"ok": True, "parsed": {"ok": True, "uptime_s": 100 + len(calls)}}

    monkeypatch.setattr(appmod, "_pi_reachable", lambda: True)
    monkeypatch.setattr(appmod, "_ensure_pi_runner", lambda: None)
    monkeypatch.setattr(appmod, "_pi_json", fake_pi_json)
    monkeypatch.setitem(appmod._bench_info_last, "kept", (0.0, None))
    with TestClient(appmod.app, base_url="https://cloudhil.com", client=("127.0.0.1", 50000)) as local:
        first = local.get("/internal/bench-info").json()
        second = local.get("/internal/bench-info").json()
        third = local.get("/internal/bench-info").json()
        assert calls == ["info"]
        assert first == {"ok": True, "uptime_s": 101} and "cached_s" not in first
        assert second["uptime_s"] == 101 and second["cached_s"] >= 0 and third["uptime_s"] == 101
        # a minute later the host is asked again
        appmod._bench_info_last["kept"] = (time.monotonic() - appmod._BENCH_INFO_TTL - 1, first)
        fourth = local.get("/internal/bench-info").json()
        assert calls == ["info", "info"] and fourth == {"ok": True, "uptime_s": 102}
        # a failed request is not kept: the next call asks again
        appmod._bench_info_last["kept"] = (time.monotonic() - appmod._BENCH_INFO_TTL - 1, first)
        monkeypatch.setattr(appmod, "_pi_json", lambda args, timeout=0: {"ok": False, "parsed": None})
        monkeypatch.setattr(appmod, "_runner_sync_forget", lambda: None)
        assert local.get("/internal/bench-info").status_code == 502
        monkeypatch.setattr(appmod, "_pi_json", fake_pi_json)
        assert local.get("/internal/bench-info").json()["uptime_s"] == 103


def test_wifi_signal_is_read_from_the_kernel_when_the_tool_is_missing():
    text = (
        "Inter-| sta-|   Quality        |   Discarded packets               | Missed | WE\n"
        " face | tus | link level noise |  nwid  crypt   frag  retry   misc | beacon | 22\n"
        " wlan0: 0000   45.  -65.  -256        0      0      0      0      0        0\n"
    )
    assert pi_runner._wireless_level(text, "wlan0") == {"quality": "45/70", "signal": "-65 dBm"}
    assert pi_runner._wireless_level(text, "wlan1") == {}
    assert pi_runner._wireless_level("not readable: PermissionError", "wlan0") == {}
    assert pi_runner._wireless_level(" wlan0: 0000\n", "wlan0") == {}

