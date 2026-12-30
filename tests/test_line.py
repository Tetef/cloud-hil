"""The line in front of the bench: first come first served, and nobody is sent away because it is busy.

`_flash` is replaced: no bench is touched."""
from __future__ import annotations

import os
import secrets
import tempfile
import threading
import time

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-line-"))

import pytest
from fastapi import HTTPException
from fastapi.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import store

FW = {"firmware": ("fw.bin", b"\x00\x01\x02\x03", "application/octet-stream")}


class Bench:
    """Stands for `_flash`. Each run ends when its gate opens; the order of the runs is kept."""

    def __init__(self):
        self.gates: dict[str, threading.Event] = {}
        self.order: list[str] = []
        self.now = self.most = 0
        self.refuse: dict[str, HTTPException] = {}
        self.lock = threading.Lock()

    def __call__(self, request, board, firmware, uart_seconds, session, *, key_hash, selftest=False, preset=None, caches=False):
        name = firmware.file.read().decode("latin-1")
        with self.lock:
            self.order.append(name)
            self.now += 1
            self.most = max(self.most, self.now)
        try:
            if name in self.refuse:
                raise self.refuse[name]
            if preset:
                preset["on_start"]()
            self.gates.get(name, _OPEN).wait(20)
            job, token = (preset["job"], preset["token"]) if preset else (secrets.token_hex(8), "cr_direct")
            result = {"uart": {"device": True, "bytes": 5, "text": name}, "erased": True}
            store.job_insert(job, board, "ok", "log", key_hash, result, access_hash=store.token_hash(token))
            return {"ok": True, "job": job, "result_token": token, "board": board, "result": result}
        finally:
            with self.lock:
                self.now -= 1


_OPEN = threading.Event()
_OPEN.set()


@pytest.fixture()
def bench(monkeypatch):
    store.init()
    b = Bench()
    monkeypatch.setattr(appmod, "_flash", b)
    monkeypatch.setattr(appmod, "_admit_image", lambda board, fw, caches=False: (fw.filename, fw.file.read()))
    monkeypatch.setattr(appmod, "_pi_snapshot", lambda: (True, set()))
    monkeypatch.setattr(appmod, "_LONG_FIRST_WAIT", 0.3)
    appmod._line.clear()
    appmod._hits.clear()
    appmod._anon_flash_hits.clear()
    appmod._long_run_seconds.clear()
    yield b
    for g in b.gates.values():
        g.set()
    until(lambda: not appmod._line)


@pytest.fixture()
def client(bench):
    with TestClient(appmod.app) as c:
        yield c


def until(true, seconds=10):
    end = time.monotonic() + seconds
    while not true():
        assert time.monotonic() < end, "waited too long"
        time.sleep(0.02)


def post(client, name, ip="192.0.2.1", seconds=2, board="nucleo-f4"):
    return client.post(
        "/api/v1/jobs/flash",
        data={"board": board, "uart_seconds": str(seconds)},
        files={"firmware": (f"{name}.bin", name.encode(), "application/octet-stream")},
        headers={"X-Real-IP": ip},
    )


def behind(client, name, **kw):
    """Send a flash from another thread; returns the list its answer lands in."""
    got: list = []
    t = threading.Thread(target=lambda: got.append(post(client, name, **kw)), daemon=True)
    t.start()
    return got


def read(client, first):
    return client.get(f"/api/v1/jobs/{first['job']}", params={"token": first["result_token"]}).json()


def test_a_free_bench_answers_as_before(client, bench):
    r = post(client, "A")
    assert r.status_code == 200 and "status" not in r.json()
    assert appmod._line == []


def test_a_near_turn_is_waited_for_in_the_same_request(client, bench):
    bench.gates["A"] = threading.Event()
    a = behind(client, "A")
    until(lambda: bench.order == ["A"])
    b = behind(client, "B", ip="192.0.2.2")
    until(lambda: len(appmod._line) == 2)
    time.sleep(0.6)
    assert not b and bench.order == ["A"]                 # still waiting, not refused, not started
    bench.gates["A"].set()
    until(lambda: a and b)
    assert (a[0].status_code, b[0].status_code) == (200, 200)
    assert b[0].json()["result"]["uart"]["text"] == "B"
    assert bench.most == 1


def test_a_far_turn_is_answered_with_a_place_and_runs_in_order(client, bench):
    bench.gates["A"] = threading.Event()
    a = post(client, "A", seconds=300).json()             # a long run holds the bench
    assert a["status"] == "running"
    b, c = post(client, "B", ip="192.0.2.2"), post(client, "C", ip="192.0.2.3", board="disco-h7")
    assert (b.status_code, c.status_code) == (202, 202), (b.text, c.text)
    b, c = b.json(), c.json()
    assert (b["status"], b["ahead"], c["ahead"]) == ("queued", 1, 2)
    assert 250 < b["start_in_s"] <= 330 and c["start_in_s"] > b["start_in_s"]
    assert "do not send it again" in b["hint"] and "1 flash ahead" in b["summary"]["text"]
    assert read(client, c)["ahead"] == 2
    line = client.get("/api/v1/status").json()["line"]
    assert line["flashes"] == 3 and line["start_in_s"] > c["start_in_s"]
    bench.gates["A"].set()
    until(lambda: read(client, c)["status"] == "ok")
    assert bench.order == ["A", "B", "C"] and bench.most == 1
    assert read(client, b)["summary"]["serial"] == "B"
    assert client.get("/api/v1/status").json()["line"] == {"flashes": 0, "start_in_s": 0}


def test_what_is_wrong_with_an_image_is_said_at_once_even_from_the_line(client, bench, monkeypatch):
    bench.gates["A"] = threading.Event()
    assert post(client, "A", seconds=300).status_code == 202

    def refuse(board, fw, caches=False):
        raise HTTPException(400, {"code": "ELF_REJECTED", "message": "no"})

    monkeypatch.setattr(appmod, "_admit_image", refuse)
    assert post(client, "B", ip="192.0.2.2").status_code == 400
    assert len(appmod._line) == 1


def test_the_line_has_an_end_and_one_caller_cannot_fill_it(client, bench, monkeypatch):
    bench.gates["A"] = threading.Event()
    assert post(client, "A", seconds=300).status_code == 202
    for i in range(appmod.LINE_MAX_PER_CALLER - 1):
        assert post(client, f"a{i}").status_code == 202
    over = post(client, "one more")
    assert over.status_code == 429
    d = over.json()["detail"]
    assert d["code"] == "BOARD_BUSY" and d["retry_after_s"] >= 15 and "already have 5" in d["message"]
    assert post(client, "other", ip="192.0.2.9").status_code == 202
    monkeypatch.setattr(appmod, "LINE_MAX", 6)
    full = post(client, "late", ip="192.0.2.10")
    assert full.status_code == 429 and "line for the bench is full" in full.json()["detail"]["message"]


def test_a_refused_job_leaves_its_place(client, bench):
    bench.gates["A"] = threading.Event()
    bench.refuse["B"] = HTTPException(409, {"code": "BOARD_BUSY", "message": "another caller holds this board in a session"})
    assert post(client, "A", seconds=300).status_code == 202
    b, c = post(client, "B", ip="192.0.2.2").json(), post(client, "C", ip="192.0.2.3").json()
    bench.gates["A"].set()
    until(lambda: read(client, c)["status"] == "ok")
    got = read(client, b)
    assert got["status"] == "error" and "not run" in got["summary"]["text"]
    assert appmod._line == []


def test_a_bench_that_goes_away_holds_nobody_behind_somebody_else(client, bench):
    bench.gates["A"] = threading.Event()
    away = HTTPException(503, {"code": "HOST_UNREACHABLE", "message": "flash host unreachable"})
    assert post(client, "A", seconds=300).status_code == 202
    bench.gates["C"] = bench.gates["D"] = threading.Event()
    bench.refuse["B"] = away
    b, c, d = (post(client, n, ip=f"192.0.2.{i}").json() for i, n in enumerate("BCD", 2))
    bench.gates["A"].set()
    until(lambda: set(bench.order) == set("ABCD"))        # C and D no longer wait for one another
    assert read(client, b)["status"] == "error"
    bench.gates["C"].set()
    until(lambda: read(client, d)["status"] == "ok" and read(client, c)["status"] == "ok")


def test_with_the_bench_host_away_the_line_is_not_used(client, bench, monkeypatch):
    monkeypatch.setattr(appmod, "_pi_snapshot", lambda: (False, set()))
    bench.gates["A"] = threading.Event()
    a = behind(client, "A")
    until(lambda: bench.order == ["A"])
    assert post(client, "B", ip="192.0.2.2").status_code == 200
    bench.gates["A"].set()
    until(lambda: bool(a))


def test_sources_wait_for_their_turn_and_the_build_is_told(client, bench, monkeypatch):
    built = []

    def build(board, opt, files, fpu, by_default):
        built.append((board, opt, sorted(files), list(bench.order)))
        if b"broken" in files["main.c"]:
            raise HTTPException(400, {"code": "BUILD_FAILED", "message": "main.c:1", "build": {"log": "main.c:1: error"}})
        return appmod._MemUpload("build.elf", b"S"), {"where": "bench host", "log": ""}

    monkeypatch.setattr(appmod, "_build_on_bench", build)

    def send(text, ip):
        return client.post(
            "/api/v1/jobs/flash",
            data={"board": "nucleo-f4", "uart_seconds": "2"},
            files=[("source", ("main.c", text, "text/plain"))],
            headers={"X-Real-IP": ip},
        )

    r = send(b"int main;", "192.0.2.2")                   # a free bench: as before
    assert r.status_code == 200 and r.json()["build"]["where"] == "bench host"
    r = send(b"broken", "192.0.2.2")
    assert r.status_code == 400 and r.json()["detail"]["build"]["log"]
    bench.gates["A"] = threading.Event()
    assert post(client, "A", seconds=300).status_code == 202
    good, bad = send(b"int main;", "192.0.2.3").json(), send(b"broken", "192.0.2.4").json()
    assert good["status"] == bad["status"] == "queued" and len(built) == 2
    bench.gates["A"].set()
    until(lambda: read(client, bad)["status"] == "error")
    done = read(client, good)
    assert done["status"] == "ok" and done["build"]["where"] == "bench host"
    assert read(client, bad)["error"]["build"]["log"] == "main.c:1: error"
    assert built[2][3][-1] == "A"                         # built after the run before it, not during


def test_two_callers_alike_keep_two_places():
    appmod._line.clear()
    a, b = appmod._line_join("a:x", 2), appmod._line_join("a:x", 2)
    a["through"] = b["through"] = False
    assert appmod._line_first(a) and not appmod._line_first(b)
    appmod._line_leave(b)
    assert appmod._line_first(a) and len(appmod._line) == 1
    appmod._line_leave(a)
    assert appmod._line == []
