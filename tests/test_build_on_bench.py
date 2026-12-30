"""C sources sent in place of an image: built on the bench host inside a sandbox, then flashed like any ELF."""
from __future__ import annotations

import base64
import io
import os
import re
import shutil
import subprocess as sp
import tarfile
import tempfile
from pathlib import Path
from unittest.mock import patch

os.environ.setdefault("CLOUDHIL_DATA", tempfile.mkdtemp(prefix="cloudhil-build-"))

import pytest
from fastapi.testclient import TestClient

from cloudhil import app as appmod
from cloudhil import pi_runner, store
from cloudhil.firmware import assert_safe_image

REPO = Path(__file__).resolve().parents[1]
HELLO = REPO / "hello"
BOARDS = {"nucleo-f4": "f4.ld", "disco-h7": "h7.ld", "lpc55569-evk": "lpc.ld", "nucleo-n6": "n6.ld"}
GCC = shutil.which("arm-none-eabi-gcc")
IP = "203.0.113.61"


# --- the bench side ------------------------------------------------------------------

def test_the_command_is_the_documented_one_and_takes_nothing_from_the_caller_but_names():
    make = (HELLO / "Makefile").read_text()
    for board, cpu in (("nucleo-f4", "cortex-m4"), ("disco-h7", "cortex-m7"), ("lpc55569-evk", "cortex-m33"), ("nucleo-n6", "cortex-m55")):
        cmd = pi_runner.build_command(board, "-Os", ["main.c", "util.h", "start.s"])
        assert cmd[0] == "arm-none-eabi-gcc" and f"-mcpu={cpu}" in cmd
        assert f"-mcpu={cpu}" in make
        for flag in ("-mthumb", "-ffreestanding", "-nostdlib"):
            assert flag in cmd and flag in make
        mailbox = next(a for a in cmd if a.startswith("-DMAILBOX="))
        if board != "nucleo-n6":
            assert mailbox in make
        assert cmd[cmd.index("-T") + 1] == "cloudhil.ld"
        # the header is on disk for #include, it is not a translation unit
        assert "main.c" in cmd and "start.s" in cmd and "util.h" not in cmd
    for bad in ("-specs=x.c", "../x.c", "a/b.c", "x.ld", "x.py", ".hidden.c", "x.c ", "@args.c", ""):
        with pytest.raises(ValueError):
            pi_runner.build_command("nucleo-f4", "-Os", [bad])
    for bad_opt in ("-O9", "-fplugin=x", "Os", "-Os -wrapper sh", ""):
        with pytest.raises(ValueError):
            pi_runner.build_command("nucleo-f4", bad_opt, ["main.c"])
    with pytest.raises(ValueError):
        pi_runner.build_command("nucleo-f4", "-Os", ["only.h"])
    with pytest.raises(ValueError):
        pi_runner.build_command("my-board", "-Os", ["main.c"])


def test_the_compiler_is_shut_in():
    box = pi_runner.sandbox_command("/tmp/cloudhil-build-0123456789abcdef", "/home/x/toolchain", ["/toolchain/bin/arm-none-eabi-gcc", "--version"])
    assert box[0] == "bwrap"
    for flag in ("--unshare-all", "--die-with-parent", "--new-session", "--clearenv"):
        assert flag in box
    assert "--share-net" not in box
    # what the compiler can see: /usr and the toolchain read-only, its own directory, a fresh /tmp
    binds = [(box[i], box[i + 1], box[i + 2]) for i, a in enumerate(box) if a in ("--bind", "--ro-bind")]
    assert binds == [
        ("--ro-bind", "/usr", "/usr"),
        ("--ro-bind", "/home/x/toolchain", "/toolchain"),
        ("--bind", "/tmp/cloudhil-build-0123456789abcdef", "/work"),
    ]
    limits = box[box.index("/usr/bin/prlimit") : box.index("--")]
    assert any(a.startswith("--cpu=") for a in limits) and any(a.startswith("--as=") for a in limits)
    assert any(a.startswith("--fsize=") for a in limits) and any(a.startswith("--nproc=") for a in limits)


def _tar(members) -> io.BytesIO:
    buf = io.BytesIO()
    with tarfile.open(fileobj=buf, mode="w") as tar:
        for name, data, kind in members:
            info = tarfile.TarInfo(name)
            if kind == "link":
                info.type = tarfile.SYMTYPE
                info.linkname = data
                tar.addfile(info)
            else:
                info.size = len(data)
                tar.addfile(info, io.BytesIO(data))
    buf.seek(0)
    return buf


def test_the_bench_checks_the_files_itself():
    ok = pi_runner._read_sources(_tar([("cloudhil.ld", b"SECTIONS{}", "file"), ("main.c", b"int main(void){return 0;}", "file")]))
    assert set(ok) == {"cloudhil.ld", "main.c"}
    refused = [
        [("main.c", b"x", "file")],  # no linker script
        [("cloudhil.ld", b"", "file"), ("../main.c", b"x", "file")],
        [("cloudhil.ld", b"", "file"), ("/etc/passwd.c", b"x", "file")],
        [("cloudhil.ld", b"", "file"), ("main.c", "/etc/passwd", "link")],
        [("cloudhil.ld", b"", "file"), ("evil.ld", b"x", "file")],
        [("cloudhil.ld", b"", "file"), ("main.c", b"x", "file"), ("main.c", b"y", "file")],
        [("cloudhil.ld", b"", "file"), ("big.c", b"x" * (pi_runner.BUILD_MAX_BYTES + 1), "file")],
        [("cloudhil.ld", b"", "file")] + [(f"f{i}.c", b"x", "file") for i in range(pi_runner.BUILD_MAX_FILES + 1)],
    ]
    for members in refused:
        with pytest.raises(ValueError):
            pi_runner._read_sources(_tar(members))


def test_the_archive_is_pinned_to_the_published_checksum():
    assert pi_runner.TOOLCHAIN_URL.startswith("https://developer.arm.com/")
    assert pi_runner.TOOLCHAIN_URL.endswith(pi_runner.TOOLCHAIN_NAME + ".tar.xz")
    assert re.fullmatch(r"[0-9a-f]{64}", pi_runner.TOOLCHAIN_SHA256)
    assert "aarch64-arm-none-eabi" in pi_runner.TOOLCHAIN_NAME


def _local_build(board: str, files: dict[str, bytes], opt: str = "-Os") -> tuple[int, bytes, str]:
    """The same compiler line, run here without the sandbox (this server has no bubblewrap)."""
    with tempfile.TemporaryDirectory() as tmp:
        for name, data in files.items():
            (Path(tmp) / name).write_bytes(data)
        shutil.copy(HELLO / BOARDS[board], Path(tmp) / "cloudhil.ld")
        shutil.copy(HELLO / "stubs.c", Path(tmp) / "cloudhil_stubs.c")
        log, rc = "", 0
        for step in pi_runner.build_steps(board, opt, [*files, "cloudhil_stubs.c"]):
            r = sp.run(step, cwd=tmp, capture_output=True, text=True, timeout=60)
            log += r.stdout + r.stderr
            rc = r.returncode
            if rc:
                break
        out = Path(tmp) / "out.elf"
        return rc, (out.read_bytes() if out.is_file() and not rc else b""), log


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
@pytest.mark.parametrize("board", sorted(BOARDS))
def test_the_official_hello_builds_with_that_command_and_passes_the_image_checks(board):
    rc, elf, log = _local_build(board, {"hello.c": (HELLO / "hello.c").read_bytes()}, "-O2" if board == "nucleo-n6" else "-Os")
    assert rc == 0 and elf, log
    assert_safe_image(board, "build.elf", elf)


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
def test_two_files_and_the_maths_library_link():
    main = b'#include <math.h>\n#include <string.h>\n#include "util.h"\n' + (HELLO / "hello.c").read_bytes().replace(
        b"int main(void) {", b"int main(void) {\n    volatile float x = 2.0f; volatile char buf[8]; memset((void *)buf, 0, 8); (void)sqrtf(x); (void)twice(3);", 1
    )
    rc, elf, log = _local_build("nucleo-f4", {"main.c": main, "util.h": b"int twice(int);\n", "util.c": b"int twice(int a){return 2*a;}\n"})
    assert rc == 0 and elf, log


# --- the service side ----------------------------------------------------------------

@pytest.fixture()
def client():
    appmod._hits.clear()
    appmod._anon_flash_hits.clear()
    store.init()
    with TestClient(appmod.app, base_url="https://cloudhil.com") as c:
        yield c
    appmod._hits.clear()
    appmod._anon_flash_hits.clear()


def _post(client, files, data=None):
    return client.post(
        "/api/v1/jobs/flash",
        data={"board": "nucleo-f4", "uart_seconds": "1", **(data or {})},
        files=files,
        headers={"X-Real-IP": IP},
    )


def test_bad_sources_are_refused_before_the_bench_is_asked(client):
    with patch("cloudhil.app._pi_build") as build, patch("cloudhil.app._pi_reachable", return_value=True):
        cases = [
            ([("source", ("../../etc/passwd", b"x", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("main.py", b"x", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("cloudhil_stubs.c", b"x", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("cloudhil.c", b"x", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("only.h", b"x", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("main.c", b"x" * (appmod.BUILD_MAX_BYTES + 1), "text/plain"))], "SOURCE_REJECTED"),
            ([("source", ("a.c", b"x", "text/plain")), ("source", ("a.c", b"y", "text/plain"))], "SOURCE_REJECTED"),
            ([("source", (f"f{i}.c", b"x", "text/plain")) for i in range(appmod.BUILD_MAX_FILES + 1)], "SOURCE_REJECTED"),
            ([("source", ("main.c", b"x", "text/plain")), ("firmware", ("fw.elf", b"\x7fELF", "application/octet-stream"))], "SOURCE_REJECTED"),
        ]
        for files, code in cases:
            appmod._anon_flash_hits.clear()
            r = _post(client, files)
            assert r.status_code == 400, r.text
            assert r.json()["detail"]["code"] == code
        appmod._anon_flash_hits.clear()
        r = _post(client, [("source", ("main.c", b"x", "text/plain"))], {"optimize": "-fplugin=x"})
        assert r.status_code == 400 and r.json()["detail"]["code"] == "SOURCE_REJECTED"
        build.assert_not_called()
    appmod._anon_flash_hits.clear()
    r = client.post("/api/v1/jobs/flash", data={"board": "nucleo-f4"}, headers={"X-Real-IP": IP})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "ELF_REJECTED"
    assert "source" in r.json()["detail"]["hint"]


def test_a_refused_build_gives_the_compiler_log_and_flashes_nothing(client):
    answer = {"ok": False, "stage": "compile", "error": "the compiler refused the sources",
              "command": "arm-none-eabi-gcc -mcpu=cortex-m4 -o out.elf main.c", "log": "main.c:1:1: error: expected ';'", "seconds": 0.4}
    with patch("cloudhil.app._pi_build", return_value=answer), patch("cloudhil.app._pi_reachable", return_value=True), \
            patch("cloudhil.app._ensure_pi_runner"), patch("cloudhil.app._flash") as flash:
        r = _post(client, [("source", ("main.c", b"int main(void){ return 0 }", "text/plain"))])
    assert r.status_code == 400, r.text
    d = r.json()["detail"]
    assert d["code"] == "BUILD_FAILED" and "error: expected" in d["build"]["log"]
    assert d["build"]["command"].startswith("arm-none-eabi-gcc")
    assert "Nothing was flashed" in d["hint"]
    flash.assert_not_called()


def test_a_bench_without_compiler_says_to_compile_locally(client):
    with patch("cloudhil.app._pi_build", return_value={"ok": False, "stage": "toolchain", "error": "no compiler on the bench host"}), \
            patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._ensure_pi_runner"):
        r = _post(client, [("source", ("main.c", b"int main(void){return 0;}", "text/plain"))])
    assert r.status_code == 503, r.text
    d = r.json()["detail"]
    assert d["code"] == "BUILD_UNAVAILABLE" and "Compile locally" in d["hint"]


def test_the_sources_travel_as_one_archive_with_our_linker_script(client):
    seen = {}

    def fake_run(cmd, *args, **kwargs):
        seen["cmd"] = " ".join(map(str, cmd))
        with tarfile.open(fileobj=io.BytesIO(kwargs["input"]), mode="r") as tar:
            seen["members"] = {m.name: tar.extractfile(m).read() for m in tar}
        return sp.CompletedProcess(cmd, 0, b'{"ok": false, "stage": "compile", "error": "x", "log": "", "command": "c"}\n', b"")

    with patch("cloudhil.app.subprocess.run", side_effect=fake_run):
        got = appmod._pi_build("0123456789abcdef", "disco-h7", "-O2", {"main.c": b"int main(void){return 0;}", "util.h": b""})
    assert got["stage"] == "compile"
    assert "build --id 0123456789abcdef --board disco-h7 --opt=-O2" in seen["cmd"]
    assert set(seen["members"]) == {"cloudhil.ld", "cloudhil_stubs.c", "main.c", "util.h"}
    assert seen["members"]["cloudhil_stubs.c"] == (HELLO / "stubs.c").read_bytes()
    assert seen["members"]["cloudhil.ld"] == (HELLO / "h7.ld").read_bytes()


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
def test_built_sources_are_flashed_like_an_uploaded_elf_and_the_answer_says_how_they_were_built(client):
    rc, elf, log = _local_build("nucleo-f4", {"hello.c": (HELLO / "hello.c").read_bytes()})
    assert rc == 0, log
    command = " ".join(pi_runner.build_command("nucleo-f4", "-Os", ["hello.c"]))
    answer = {"ok": True, "command": command, "log": "", "seconds": 0.6, "elf_bytes": len(elf), "elf_base64": base64.b64encode(elf).decode()}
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

    with patch("cloudhil.app._pi_build", return_value=answer) as build, patch("cloudhil.app.subprocess.run", side_effect=bench_ok), \
            patch("cloudhil.app._pi_reachable", return_value=True), patch("cloudhil.app._ensure_pi_runner"), \
            patch("cloudhil.app._end_session", side_effect=end_noop):
        r = _post(client, [("source", ("hello.c", (HELLO / "hello.c").read_bytes(), "text/plain"))])
    assert r.status_code == 200, r.text
    body = r.json()
    assert build.call_args.args[1:3] == ("nucleo-f4", "-Os")
    assert set(build.call_args.args[3]) == {"hello.c"}
    assert body["ok"] is True and body["result_token"].startswith("cr_")
    assert body["build"]["where"] == "bench host" and body["build"]["command"] == command
    assert body["build"]["elf_bytes"] == len(elf)
    assert "Compiling locally is the better way" in body["build"]["note"]
    assert "elf_base64" not in body["build"]


def test_the_mcp_tool_takes_sources_as_text(client):
    answer = {"ok": False, "stage": "compile", "error": "the compiler refused the sources", "command": "c", "log": "main.c:1: error", "seconds": 0.1}
    call = {"jsonrpc": "2.0", "id": 1, "method": "tools/call", "params": {"name": "flash_elf", "arguments": {
        "board": "nucleo-f4", "sources": [{"name": "main.c", "text": "int main(void){ return 0 }"}]}}}
    with patch("cloudhil.app._pi_build", return_value=answer) as build, patch("cloudhil.app._pi_reachable", return_value=True), \
            patch("cloudhil.app._ensure_pi_runner"):
        r = client.post("/mcp", json=call, headers={"Accept": "application/json, text/event-stream", "X-Real-IP": IP})
    assert r.status_code == 200, r.text
    result = r.json()["result"]
    assert result["isError"] is True and "BUILD_FAILED" in result["content"][0]["text"]
    assert build.call_args.args[3] == {"main.c": b"int main(void){ return 0 }"}
    tools = {t["name"]: t for t in client.post("/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "tools/list"}, headers={"Accept": "application/json, text/event-stream", "X-Real-IP": IP}).json()["result"]["tools"]}
    assert "sources" in tools["flash_elf"]["inputSchema"]["properties"]
    assert "compiling locally stays the better way" in tools["flash_elf"]["description"]


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
def test_the_stubs_are_linked_only_when_newlib_asks_for_them():
    hello = (HELLO / "hello.c").read_bytes()
    rc, plain, log = _local_build("nucleo-f4", {"hello.c": hello})
    assert rc == 0, log
    with tempfile.TemporaryDirectory() as tmp:
        (Path(tmp) / "hello.c").write_bytes(hello)
        shutil.copy(HELLO / "f4.ld", Path(tmp) / "cloudhil.ld")
        r = sp.run(pi_runner.build_command("nucleo-f4", "-Os", ["hello.c"]), cwd=tmp, capture_output=True, text=True, timeout=60)
        assert r.returncode == 0, r.stderr
        bare = (Path(tmp) / "out.elf").read_bytes()
    # the official hello uses no library: with or without the stubs at hand, the same image size
    assert len(plain) == len(bare)
    steps = pi_runner.build_steps("nucleo-f4", "-Os", ["hello.c", "cloudhil_stubs.c"])
    assert [s[0] for s in steps] == ["arm-none-eabi-gcc", "arm-none-eabi-ar", "arm-none-eabi-gcc"]
    assert "cloudhil_stubs.c" not in steps[-1] and "-lcloudhil_stubs" in steps[-1]


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
def test_initialised_variables_are_counted_so_that_a_flash_board_can_refuse_them():
    hello = (HELLO / "hello.c").read_bytes()
    with_data = hello.replace(b"int main(void) {", b"volatile int counter = 5;\nint main(void) {\n    counter++;", 1)
    rc, plain, log = _local_build("nucleo-f4", {"main.c": hello})
    assert rc == 0, log
    rc, held, log = _local_build("nucleo-f4", {"main.c": with_data})
    assert rc == 0, log
    assert pi_runner.initialised_data_bytes(plain) == 0
    assert pi_runner.initialised_data_bytes(held) == 4
    assert pi_runner.initialised_data_bytes(b"not an elf") == 0
    assert pi_runner.initialised_data_bytes(held[:60]) == 0
    assert "nucleo-n6" not in pi_runner.BUILD_FLASH_BOOT and "nucleo-f4" in pi_runner.BUILD_FLASH_BOOT


def test_the_bench_command_line_is_one_the_runner_accepts():
    """The level starts with a dash: it must reach the runner as one argument with its option."""
    import json
    import shlex
    import sys

    seen = {}

    def fake_run(cmd, *args, **kwargs):
        seen["remote"] = cmd[-1]
        seen["input"] = kwargs["input"]
        return sp.CompletedProcess(cmd, 0, b"", b"")

    with patch("cloudhil.app.subprocess.run", side_effect=fake_run):
        appmod._pi_build("0123456789abcdef", "nucleo-f4", "-Os", {"main.c": b"int main(void){return 0;}"})
    remote = shlex.split(seen["remote"])
    at = remote.index("build")
    runner = Path(pi_runner.__file__)
    r = sp.run([sys.executable, str(runner), *remote[at:]], input=seen["input"], capture_output=True, timeout=30)
    assert r.returncode == 0, r.stderr.decode()[-300:]
    answer = json.loads(r.stdout.decode().strip().splitlines()[-1])
    # this machine has no toolchain in the runner's home: the runner says so, in its own words
    assert answer["ok"] is False and answer["stage"] in ("toolchain", "sandbox")


def test_a_build_that_never_ends_is_killed_and_leaves_nothing_behind(monkeypatch):
    """The wall-clock limit: the compiler is killed, the answer says so, the sources are gone."""
    import argparse
    import sys
    import time

    seen = {}

    def fake_run(cmd, *args, **kwargs):
        seen["input"] = kwargs["input"]
        return sp.CompletedProcess(cmd, 0, b"", b"")

    with patch("cloudhil.app.subprocess.run", side_effect=fake_run):
        appmod._pi_build("0123456789abcdef", "nucleo-f4", "-Os", {"main.c": b"int main(void){return 0;}"})

    class Stdin:
        buffer = io.BytesIO(seen["input"])

    monkeypatch.setattr(sys, "stdin", Stdin)
    monkeypatch.setattr(pi_runner, "_toolchain_state", lambda: {"state": "ready"})
    monkeypatch.setattr(pi_runner.shutil if hasattr(pi_runner, "shutil") else shutil, "which", lambda name: "/usr/bin/" + name)
    monkeypatch.setattr(pi_runner, "sandbox_command", lambda workdir, toolchain, inner: ["/bin/sh", "-c", "sleep 30 & sleep 30"])
    monkeypatch.setattr(pi_runner, "BUILD_SECONDS", 1)
    started = time.monotonic()
    answer = pi_runner.cmd_build(argparse.Namespace(id="0123456789abcdef", board="nucleo-f4", opt="-Os", fpu="hard"))
    assert time.monotonic() - started < 10
    assert answer["ok"] is False and answer["stage"] == "compile"
    assert answer["error"] == "the build took more than 1 s"
    assert "elf_base64" not in answer
    assert not Path("/tmp/cloudhil-build-0123456789abcdef").exists()


# --- the FPU -------------------------------------------------------------------------

def test_a_build_uses_the_fpu_unless_it_would_stop_the_board():
    """An FFT sent as sources was built in software and reported as the speed of the chip (2026-12-30)."""
    for board in BOARDS:
        hard, soft = (pi_runner.build_command(board, "-O2", ["main.c"], fpu=mode) for mode in ("hard", "soft"))
        assert "-mfloat-abi=hard" in hard and "-mfpu=auto" in hard and pi_runner.build_command(board, "-O2", ["main.c"]) == hard
        assert "-mfloat-abi=soft" in soft and "-mfpu=auto" not in soft
    with pytest.raises(ValueError):
        pi_runner.build_command("nucleo-f4", "-O2", ["main.c"], fpu="hard -fplugin=x")
    plain = {"main.c": b"int main(void){return 0;}"}
    hello = {"hello.c": (HELLO / "hello.c").read_bytes()}
    for board in BOARDS:
        assert appmod._fpu_mode(board, "", hello) == "hard" and appmod._fpu_mode(board, "SOFT", hello) == "soft"
        # this one starts with its FPU off: a build for it would stop at the first float
        assert appmod._fpu_mode(board, "", plain) == ("soft" if board == "lpc55569-evk" else "hard")
        assert appmod._fpu_mode(board, "hard", plain) == "hard"
    assert appmod._fpu_mode("lpc55569-evk", "", {"main.c": b"SCB->CPACR |= 0xFu << 20;"}) == "hard"


def test_the_answer_says_which_floating_point_ran(client):
    answer = {"ok": True, "elf_base64": base64.b64encode(b"\x7fELF").decode(), "command": "arm-none-eabi-gcc", "seconds": 0.1}
    with patch("cloudhil.app._pi_build", return_value=answer) as build, patch("cloudhil.app._pi_reachable", return_value=True), \
            patch("cloudhil.app._ensure_pi_runner"):
        one = {"main.c": b"int main(void){return 0;}"}
        _elf, told = appmod._build_on_bench("lpc55569-evk", "-Os", one, "soft", True)
        assert told["fpu"] == "soft" and "0xE000ED88" in told["note"]
        _elf, told = appmod._build_on_bench("lpc55569-evk", "-Os", one, "soft", False)      # the caller chose it
        assert told["fpu"] == "soft" and "0xE000ED88" not in told["note"]
        _elf, told = appmod._build_on_bench("nucleo-f4", "-Os", one, "hard", True)
        assert told["fpu"] == "hard" and build.call_args.args[-1] == "hard"
    r = _post(client, [("source", ("main.c", b"x", "text/plain"))], {"fpu": "-mfpu=x"})
    assert r.status_code == 400 and r.json()["detail"]["code"] == "SOURCE_REJECTED"


@pytest.mark.skipif(not GCC, reason="no arm-none-eabi-gcc on this machine")
@pytest.mark.parametrize("board", sorted(BOARDS))
def test_float_code_links_for_the_fpu_on_the_four_boards(board):
    main = b"#include <math.h>\n" + (HELLO / "hello.c").read_bytes().replace(
        b"int main(void) {", b"int main(void) {\n    volatile float x = 2.0f; x = x * 3.0f + sinf(x); volatile double d = 2.0; d = d * 3.0;", 1)
    rc, elf, log = _local_build(board, {"main.c": main}, "-O2")
    assert rc == 0 and elf, log
    assert b"__aeabi_fmul" not in elf


# --- the same request in JSON --------------------------------------------------------

def test_the_flash_route_takes_json_at_the_same_address(client):
    """Agents with an HTTP tool and no curl wrote the multipart by hand and were refused (2026-12-30)."""
    url, ip = "/api/v1/jobs/flash", {"X-Real-IP": IP}
    seen = {}

    def flash(request, board, firmware, uart_seconds, session, **kw):
        seen.update(board=board, seconds=uart_seconds, plan=kw["plan"], caches=kw["caches"],
                    image=firmware.file.read() if firmware else None)
        return {"ok": True, "status": seen.get("status", "ok"), "job": "x"}

    with patch("cloudhil.app._flash_or_start", side_effect=flash):
        r = client.post(url, headers=ip, json={"board": "nucleo-f4", "sources": [{"name": "main.c", "text": "int main(void){}"}],
                                               "optimize": "O2", "fpu": "soft", "uart_seconds": 3})
        assert r.status_code == 200 and r.json()["questions"], r.text
        assert seen["board"] == "nucleo-f4" and float(seen["seconds"]) == 3 and seen["image"] is None
        assert seen["plan"] == ("-O2", {"main.c": b"int main(void){}"}, "soft", False)
        r = client.post(url, headers=ip, json={"board": "disco-h7", "elf_base64": base64.b64encode(b"\x7fELF").decode(), "caches": "on"})
        assert r.status_code == 200 and seen["image"] == b"\x7fELF" and seen["plan"] is None and seen["caches"] is True
        seen["status"] = "running"
        assert client.post(url, headers=ip, json={"board": "nucleo-f4", "elf_base64": "f0VMRg=="}).status_code == 202
    refused = [
        ({"content": b"{", "headers": {**ip, "content-type": "application/json"}}, "BODY_REJECTED"),
        ({"json": [1], "headers": ip}, "BODY_REJECTED"),
        ({"json": {"board": "nucleo-f4", "firmware": "x"}, "headers": ip}, "BODY_REJECTED"),
        ({"json": {"board": "nope", "elf_base64": "f0VMRg=="}, "headers": ip}, "ELF_REJECTED"),
        ({"json": {"board": 3, "sources": [{"name": "a.c", "text": "x"}]}, "headers": ip}, "SOURCE_REJECTED"),
        ({"json": {"board": "nucleo-f4", "sources": [{"name": "a.c"}]}, "headers": ip}, "SOURCE_REJECTED"),
        ({"json": {"board": "nucleo-f4"}, "headers": ip}, "ELF_REJECTED"),
        ({"json": {"board": "nucleo-f4", "elf_base64": "f0VMRg==", "session": "s"}, "headers": ip}, "KEY_REQUIRED"),
    ]
    for args, code in refused:
        appmod._anon_flash_hits.clear()
        r = client.post(url, **args)
        assert r.status_code in (400, 401) and r.json()["detail"]["code"] == code, r.text
        assert "github.com" in r.text                       # every refusal says where to write
    # a multipart written by hand with bare newlines: refused as before, with the way out
    r = client.post(url, content=b'--B\nContent-Disposition: form-data; name="board"\n\nnucleo-f4\n--B--\n',
                    headers={**ip, "content-type": "multipart/form-data; boundary=B"})
    assert r.status_code == 400 and r.json()["detail"] == "There was an error parsing the body"
    assert "application/json" in client.get("/openapi.json").text and "JSON" in r.json()["hint"]
    assert "/flash/json" not in client.get("/openapi.json").text
