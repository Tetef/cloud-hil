#!/usr/bin/env python3
"""Pi-side job runner. Flash/read, read-only facts about the host, and a build of C sources shut in a sandbox. No gdbserver. JSON on stdout."""
from __future__ import annotations

import argparse
import json
import os
import re
import struct
import sys
import time
from pathlib import Path

N6_SERIAL_RE = re.compile(r"^[0-9A-Za-z]+$")
ELF_RE = re.compile(r"^/tmp/cloudhil-[0-9a-f]{16}\.elf$")
IMG_RE = re.compile(r"^/tmp/cloudhil-[0-9a-f]{16}\.(elf|bin)$")
LPC_TARGET = "lpc55s69"
MAILBOX = 0x341C0000
LPC_MAILBOX = 0x2003FF00
VECTOR = 0x34180400
NNOK = 0x4E4E4F4B
N6_TARGET = "stm32n657x0hxq"
PYOCD = "/home/pi/pyocd/bin/python"
STUB_N6 = Path(__file__).with_name("guard-n6.bin")
STUB_N6_BASE = 0x34000000


def _die(msg: str, code: int = 2) -> None:
    print(json.dumps({"ok": False, "error": msg}), file=sys.stdout)
    sys.exit(code)


def _uart_tty(serial: str) -> str | None:
    """Match the probe serial in by-id names. Prefer -if01 (LPC-LINK2 CDC, not HID)."""
    base = Path("/dev/serial/by-id")
    if not base.is_dir():
        return None
    hits = [p for p in base.iterdir() if serial in p.name]
    hits.sort(key=lambda p: (0 if p.name.endswith("-if01") else 1, p.name))
    for p in hits:
        try:
            return str(p.resolve())
        except OSError:
            continue
    return None


UART_MAX_S = 600.0  # the longest run on a board (10 minutes)
UART_WAIT_MAX_S = UART_MAX_S + 150.0
UART_HEAD = 2000  # the first bytes of the serial output are always given back
UART_TAIL = 2000  # and the last ones, when the output is longer than that
STOP_RE = re.compile(r"^/tmp/cloudhil-[0-9a-f]{16}\.stop$")


def _open_serial(dev: str) -> int:
    """Open a tty read-only as raw 115200 8N1. Standard library only.

    A tty opened without this keeps the kernel defaults (9600 baud, line mode):
    the probe then decodes the board's 115200 stream as noise and read() waits
    for a newline that never comes. That was the empty `uart` on every board.
    """
    import termios

    fd = os.open(dev, os.O_RDONLY | os.O_NOCTTY | os.O_NONBLOCK)
    try:
        attrs = termios.tcgetattr(fd)
        attrs[0] = 0  # iflag: no translation, no flow control
        attrs[1] = 0  # oflag
        attrs[2] = termios.CS8 | termios.CREAD | termios.CLOCAL  # 8N1, ignore modem lines
        attrs[3] = 0  # lflag: raw, no echo, no line buffering
        attrs[4] = termios.B115200
        attrs[5] = termios.B115200
        attrs[6][termios.VMIN] = 0
        attrs[6][termios.VTIME] = 0
        termios.tcsetattr(fd, termios.TCSANOW, attrs)
        termios.tcflush(fd, termios.TCIFLUSH)  # drop bytes left from a previous run
    except Exception:
        os.close(fd)
        raise
    return fd


class _UartCapture:
    """Serial capture that is already listening when the firmware starts.

    Open the port first, start the firmware second: a line printed at boot is
    kept. Bytes left over from a previous run are dropped at open time.
    """

    def __init__(self, serial: str):
        self.dev = _uart_tty(serial)
        self.buf = b""
        self.tail = b""  # the last bytes, kept apart once the output outgrows the head
        self.total = 0
        self.error = ""
        self._fd = None
        if not self.dev:
            return
        try:
            self._fd = _open_serial(self.dev)
        except Exception as exc:
            self.error = f"{type(exc).__name__}: {str(exc)[:120]}"

    @property
    def listening(self) -> bool:
        return self._fd is not None

    def pump(self, seconds: float, stop=None) -> None:
        """Read for `seconds`, or until stop() is true (then one last read)."""
        if not self.listening:
            if stop is None:
                time.sleep(max(0.0, seconds))
            return
        deadline = time.time() + max(0.0, seconds)
        last = False
        while True:
            try:
                chunk = os.read(self._fd, 4096)
            except BlockingIOError:
                chunk = b""
            except OSError as exc:
                self.error = f"{type(exc).__name__}: {str(exc)[:120]}"
                break
            if chunk:
                self._keep(chunk)
            elif last or time.time() >= deadline:
                break
            else:
                time.sleep(0.02)
                if stop is not None and stop():
                    last = True
                continue
            if time.time() >= deadline + 1.0:
                break  # a firmware that never stops talking cannot hold the job

    def _keep(self, chunk: bytes) -> None:
        """Count every byte; keep the first UART_HEAD and the last UART_TAIL. A run of ten
        minutes at 115200 baud is several megabytes: it is never held whole in memory."""
        self.total += len(chunk)
        room = UART_HEAD - len(self.buf)
        if room > 0:
            self.buf += chunk[:room]
            chunk = chunk[room:]
        if chunk:
            self.tail = (self.tail + chunk)[-UART_TAIL:]

    def close(self) -> dict:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
        self._fd = None
        out = {
            "device": bool(self.dev),
            "bytes": self.total,
            "text": self.buf[:UART_HEAD].decode("latin-1", "replace"),
        }
        if self.tail:
            # Longer than the head: the end of the output is given too, where a long test prints its result.
            out["tail"] = self.tail.decode("latin-1", "replace")
            out["skipped_bytes"] = max(0, self.total - len(self.buf) - len(self.tail))
        if self.error:
            # The port exists but could not be read: say so instead of a silent 0 bytes.
            out["error"] = self.error
        return out


def _read_uart(serial: str, seconds: float) -> dict:
    seconds = max(0.0, min(UART_MAX_S, float(seconds)))
    cap = _UartCapture(serial)
    if seconds > 0:
        cap.pump(seconds)
    return cap.close()


def cmd_uart(args: argparse.Namespace) -> dict:
    if not N6_SERIAL_RE.fullmatch(args.serial):
        _die("bad serial")
    until = getattr(args, "until", None)
    if not until:
        return {"ok": True, "uart": _read_uart(args.serial, args.uart_seconds)}
    # Listen for the whole job: the caller creates the stop file when the
    # programmer exits, so the window always covers the run on the board.
    if not STOP_RE.fullmatch(until):
        _die("bad stop path")
    cap = _UartCapture(args.serial)
    # Tell the caller the port is open: it starts the programmer only then.
    try:
        Path(until[: -len(".stop")] + ".ready").touch()
    except OSError:
        pass
    cap.pump(UART_WAIT_MAX_S, stop=lambda: os.path.exists(until))
    return {"ok": True, "uart": cap.close()}


def _n6_connect(serial: str, connect_mode: str = "halt"):
    from pyocd.core.helpers import ConnectHelper

    # halt only. under-reset on this N6 closed AP1 until a power cycle.
    try:
        session = ConnectHelper.session_with_chosen_probe(
            unique_id=serial,
            target_override=N6_TARGET,
            connect_mode=connect_mode or "halt",
            frequency=2000000,
            options={"auto_unlock": False},
        )
        if session is None:
            _die("probe not found")
        session.open()
        return session
    except Exception as exc:
        _die(f"n6 connect: {type(exc).__name__}: {str(exc)[:200]}")


def _n6_watch_bsec(t) -> None:
    """Watch BSEC OTPCR only. Do not touch AP_UNLOCK/DBGCR (debug-kill registers)."""
    try:
        from pyocd.core.target import Target

        wtype = getattr(getattr(Target, "WatchpointType", None), "WRITE", None)
        if wtype is None:
            return
    except Exception:
        return
    for addr in (0x46009C04, 0x56009C04):
        try:
            t.set_watchpoint(addr, 4, wtype)
        except Exception:
            pass


def _load_n6(elf_path: str, serial: str, uart_seconds: float = 0.8) -> dict:
    session = _n6_connect(serial)
    t = session.target
    try:
        if not t.is_halted():
            t.halt()
        with open(elf_path, "rb") as f:
            data = f.read()
        if len(data) < 64 or data[:4] != b"\x7fELF":
            _die("not an ELF")
        e_entry = struct.unpack_from("<I", data, 24)[0]
        e_phoff = struct.unpack_from("<I", data, 28)[0]
        e_phentsize = struct.unpack_from("<H", data, 42)[0]
        e_phnum = struct.unpack_from("<H", data, 44)[0]
        loaded = 0
        for i in range(e_phnum):
            off = e_phoff + i * e_phentsize
            p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from(
                "<IIIIIIII", data, off
            )
            if p_type != 1:
                continue
            if p_vaddr < 0x34000000 or (p_vaddr + max(p_filesz, p_memsz)) > 0x34300000:
                _die("load address outside AXISRAM")
            if p_paddr and (p_paddr < 0x34000000 or p_paddr > 0x34300000):
                _die("load paddr outside AXISRAM")
            if p_filesz:
                blob = data[p_offset : p_offset + p_filesz]
                if len(blob) % 4:
                    blob += b"\x00" * (4 - len(blob) % 4)
                words = list(struct.unpack("<%dI" % (len(blob) // 4), blob))
                t.write_memory_block32(p_vaddr, words)
                loaded += len(blob)
            if p_memsz > p_filesz:
                zlen = p_memsz - p_filesz
                if zlen % 4:
                    zlen += 4 - zlen % 4
                t.write_memory_block32(p_vaddr + p_filesz, [0] * (zlen // 4))
        # No C trampoline / nPRIV on N6: that closed AP1 until a power cycle.
        # ELF load + OTPCR watch + halt/erase/quarantine remain.
        sp = t.read32(VECTOR)
        reset = t.read32(VECTOR + 4)
        if (sp & 0xFFF00000) == 0x34100000 or (sp & 0xFFF00000) == 0x34200000:
            t.write_core_register("sp", sp)
            t.write_core_register("pc", reset | 1)
        else:
            t.write_core_register("pc", e_entry | 1)
        try:
            t.write32(0xE000ED08, VECTOR)
        except Exception:
            pass
        _n6_watch_bsec(t)
        run_s = min(UART_MAX_S, max(0.05, float(uart_seconds)))
        cap = _UartCapture(serial)  # listening before the firmware starts
        t.resume()
        cap.pump(run_s)
        uart = cap.close()
        swd_lost = False
        halted = False
        try:
            t.halt()
            halted = bool(t.is_halted())
        except Exception:
            swd_lost = True
            halted = False
        mailbox = None if swd_lost else _pack_mailbox(t, MAILBOX, floats=True)
        return {
            "ok": not swd_lost,
            "loaded": loaded,
            "mailbox": mailbox,
            "entry": f"{e_entry:#010x}",
            "uart": uart,
            "halted": halted,
            "guard": True,
            "swd_lost": swd_lost,
        }
    finally:
        try:
            session.close()
        except Exception:
            pass


def cmd_n6(args: argparse.Namespace) -> dict:
    if not N6_SERIAL_RE.fullmatch(args.serial):
        _die("bad serial")
    if not ELF_RE.fullmatch(args.elf):
        _die("bad elf path")
    if not Path(args.elf).is_file():
        _die("elf missing")
    result = _load_n6(args.elf, args.serial, args.uart_seconds)
    if "uart" not in result:
        result["uart"] = _read_uart(args.serial, min(UART_MAX_S, args.uart_seconds))
    return result


def _n6_session(serial: str):
    if not N6_SERIAL_RE.fullmatch(serial):
        _die("bad serial")
    return _n6_connect(serial)


def _pack_mailbox(t, base: int, floats: bool = False) -> dict | None:
    try:
        outs = [t.read32(base + 4 * i) for i in range(4)]
        passed = t.read32(base + 0x10)
        failed = t.read32(base + 0x14)
        magic = t.read32(base + 0x18)
    except Exception:
        return None
    box = {
        "base": f"{base:#010x}",
        "nn_magic": f"{magic:#010x}",
        "nn_pass": passed,
        "nn_fail": failed,
        "nn_out": [f"{w:#010x}" for w in outs],
        "ok": magic == NNOK,
    }
    if floats:
        box["nn_out_f"] = [
            round(struct.unpack("<f", struct.pack("<I", w))[0], 5) for w in outs
        ]
    return box


def _zero_mailbox(t, base: int) -> None:
    try:
        t.write_memory_block32(base, [0] * 7)
    except Exception:
        for i in range(7):
            try:
                t.write32(base + 4 * i, 0)
            except Exception:
                pass


def _mailbox_snapshot(t) -> dict:
    return _pack_mailbox(t, MAILBOX) or {
        "nn_magic": "0x00000000",
        "nn_pass": 0,
        "nn_fail": 0,
    }


def cmd_n6_peek(args: argparse.Namespace) -> dict:
    session = _n6_session(args.serial)
    t = session.target
    try:
        if not t.is_halted():
            t.halt()
        snap = _mailbox_snapshot(t)
        return {"ok": True, "mailbox": snap}
    finally:
        session.close()


def cmd_n6_erase(args: argparse.Namespace) -> dict:
    """Wipe AXISRAM2 then hardware-reset. No gdbserver. Leaves no user image."""
    session = _n6_session(args.serial)
    t = session.target
    try:
        if not t.is_halted():
            t.halt()
        before = _mailbox_snapshot(t)
        zeros = [0] * 256
        wiped = 0
        # Vectors @ 0x34180400 and mailbox @ 0x341C0000 (cover 320 KiB).
        for off in range(0, 0x50000, 1024):
            t.write_memory_block32(0x34180000 + off, zeros)
            wiped += 1024
        after_zero = _mailbox_snapshot(t)
        try:
            t.reset()
        except Exception:
            try:
                session.probe.reset()
            except Exception:
                pass
        magic = str(after_zero.get("nn_magic", "")).lower()
        ok = magic in {"0x00000000", "0x0"}
        return {
            "ok": ok,
            "wiped": wiped,
            "before": before,
            "after_zero": after_zero,
        }
    finally:
        try:
            session.close()
        except Exception:
            pass


def _lpc_session(serial: str):
    """Connect LPC55S69, halt CPU0 (Secure AP#0). CPU1 is optional."""
    from pyocd.core.helpers import ConnectHelper

    if not N6_SERIAL_RE.fullmatch(serial):
        _die("bad serial")
    session = ConnectHelper.session_with_chosen_probe(
        unique_id=serial,
        target_override=LPC_TARGET,
        connect_mode="halt",
        frequency=2000000,
        options={
            "primary_core": 0,
            "auto_unlock": False,
            "resume_on_disconnect": False,
            "enable_multicore_debug": False,
        },
    )
    if session is None:
        _die("probe not found")
    try:
        session.open()
        t = session.target
        try:
            t.selected_core = 0
        except Exception:
            pass
        cpu0 = (getattr(t, "cores", None) or {}).get(0)
        if cpu0 is not None:
            try:
                if not cpu0.is_halted():
                    cpu0.halt()
            except Exception:
                pass
        return session
    except Exception:
        try:
            session.close()
        except Exception:
            pass
        raise


def cmd_lpc_flash(args: argparse.Namespace) -> dict:
    from pyocd.flash.file_programmer import FileProgrammer

    if not N6_SERIAL_RE.fullmatch(args.serial):
        _die("bad serial")
    if not ELF_RE.fullmatch(args.elf):
        _die("bad elf path")
    if not Path(args.elf).is_file():
        _die("elf missing")
    session = None
    try:
        session = _lpc_session(args.serial)
        t = session.target
        try:
            t.selected_core = 0
        except Exception:
            pass
        if not t.is_halted():
            t.halt()
        FileProgrammer(session).program(args.elf)
        try:
            t.reset_and_halt()
        except Exception:
            try:
                t.halt()
            except Exception:
                pass
        try:
            sp = t.read32(0)
            reset = t.read32(4)
            if 0x20000000 <= (sp & 0xFFFF0000) <= 0x20040000:
                t.write_core_register("sp", sp)
                t.write_core_register("pc", reset | 1)
        except Exception:
            pass
        _zero_mailbox(t, LPC_MAILBOX)
        run_s = min(UART_MAX_S, max(0.05, float(args.uart_seconds)))
        cap = _UartCapture(args.serial)  # listening before the firmware starts
        t.resume()
        cap.pump(run_s)
        uart = cap.close()
        halted = False
        swd_lost = False
        mailbox = None
        try:
            t.halt()
            halted = bool(t.is_halted())
            mailbox = _pack_mailbox(t, LPC_MAILBOX)
        except Exception:
            swd_lost = True
        return {
            "ok": not swd_lost,
            "uart": uart,
            "mailbox": mailbox,
            "halted": halted,
            "guard": False,
            "swd_lost": swd_lost,
        }
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


def cmd_lpc_erase(args: argparse.Namespace) -> dict:
    """CHIP erase of app flash. Do not reset: blank vectors lock up the M33."""
    from pyocd.flash.eraser import FlashEraser

    session = None
    try:
        session = _lpc_session(args.serial)
        t = session.target
        try:
            t.selected_core = 0
        except Exception:
            pass
        if not t.is_halted():
            t.halt()
        FlashEraser(session, FlashEraser.Mode.CHIP).erase()
        try:
            if not t.is_halted():
                t.halt()
        except Exception:
            pass
        return {"ok": True, "kind": "lpc-flash"}
    finally:
        if session is not None:
            try:
                session.close()
            except Exception:
                pass


_ADDR_RES = (
    re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{2}[:-]){5}[0-9A-Fa-f]{2}(?![0-9A-Fa-f:])"),  # hardware address
    re.compile(r"(?<![0-9.])(?:\d{1,3}\.){3}\d{1,3}(?![0-9.])"),  # IPv4
    re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){4,7}[0-9A-Fa-f]{1,4}(?![0-9A-Fa-f:])"),  # IPv6, five groups or more
    re.compile(r"(?<![0-9A-Fa-f:])(?:[0-9A-Fa-f]{1,4}:){0,6}[0-9A-Fa-f]{0,4}::(?:[0-9A-Fa-f]{1,4}:){0,6}[0-9A-Fa-f]{0,4}"),  # IPv6 with ::
)


def _no_addr(text: str) -> str:
    """Addresses never leave the host in a diagnostic. A time of day (12:34:56) is not one."""
    out = text or ""
    for pattern in _ADDR_RES:
        out = pattern.sub("<addr>", out)
    return out


def _sh(cmd: list[str], timeout: float = 8.0) -> tuple[int, str]:
    import subprocess

    try:
        r = subprocess.run(cmd, capture_output=True, text=True, timeout=timeout)
        return r.returncode, _no_addr(((r.stdout or "") + (r.stderr or "")).strip())
    except FileNotFoundError:
        return 127, "not installed"
    except Exception as exc:  # timeout, permission
        return -1, type(exc).__name__


def _wireless_level(text: str, dev: str) -> dict:
    """Link quality and signal of `dev`, from the text of /proc/net/wireless: no tool needed.

    A line reads `wlan0: 0000   45.  -65.  -256  0 ...`: status, link quality, level in dBm, noise.
    """
    for line in text.splitlines():
        name, sep, rest = line.strip().partition(":")
        if not sep or name.strip() != dev:
            continue
        cols = rest.split()
        out: dict = {}
        if len(cols) >= 3:
            quality, level = cols[1].rstrip("."), cols[2].rstrip(".")
            if quality.isdigit():
                out["quality"] = f"{quality}/70"
            if level.lstrip("-").isdigit():
                out["signal"] = f"{level} dBm"
        return out
    return {}


def _read(path: str, limit: int = 4000) -> str:
    try:
        return _no_addr(Path(path).read_text(errors="replace")[-limit:])
    except OSError as exc:
        return f"<{type(exc).__name__}>"


def cmd_info(args: argparse.Namespace) -> dict:
    """Read-only facts about this host for the operator. Changes nothing."""
    import platform
    import shutil

    out: dict = {"ok": True, "arch": platform.machine(), "kernel": platform.release(), "python": platform.python_version()}
    for line in _read("/etc/os-release").splitlines():
        if line.startswith("PRETTY_NAME="):
            out["os"] = line.split("=", 1)[1].strip('"')
    out["model"] = _read("/proc/device-tree/model", 120).strip("\x00\n ")
    try:
        up = float(Path("/proc/uptime").read_text().split()[0])
        out["uptime_s"] = int(up)
        out["booted_at"] = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime(time.time() - up))
    except (OSError, ValueError):
        pass
    out["cpus"] = os.cpu_count()
    try:
        out["load"] = [round(x, 2) for x in os.getloadavg()]
    except OSError:
        pass
    mem = {}
    for line in _read("/proc/meminfo", 100000).splitlines():
        key, _, rest = line.partition(":")
        if key in ("MemTotal", "MemAvailable", "SwapTotal", "SwapFree"):
            mem[key] = int(rest.split()[0]) // 1024
    out["mem_mb"] = mem
    disk = {}
    for where in ("/", str(Path.home()), "/tmp"):
        try:
            u = shutil.disk_usage(where)
            disk[where if where != str(Path.home()) else "home"] = {"free_mb": u.free // 2**20, "total_mb": u.total // 2**20}
        except OSError:
            pass
    out["disk"] = disk
    tools = {}
    for name in (
        "arm-none-eabi-gcc", "arm-none-eabi-objcopy", "arm-none-eabi-size", "make", "bwrap", "unshare", "prlimit",
        "timeout", "systemd-run", "firejail", "docker", "podman", "uhubctl", "openocd", "curl", "wget", "tar", "xz", "sha256sum", "vcgencmd",
    ):
        tools[name] = bool(shutil.which(name))
    out["tools"] = tools
    if tools["arm-none-eabi-gcc"]:
        out["gcc"] = _sh(["arm-none-eabi-gcc", "--version"])[1].splitlines()[:1]
        rc, text = _sh(["arm-none-eabi-gcc", "-print-file-name=libc.a"])
        out["gcc_libc"] = text if "/" in text else "none"
    # Can an unprivileged process shut itself in? (needed before any compile is offered here)
    out["userns"] = {
        "unprivileged_userns_clone": _read("/proc/sys/kernel/unprivileged_userns_clone", 8).strip(),
        "max_user_namespaces": _read("/proc/sys/user/max_user_namespaces", 16).strip(),
        "apparmor_restrict": _read("/proc/sys/kernel/apparmor_restrict_unprivileged_userns", 8).strip(),
        "unshare_user_mount_net": _sh(["unshare", "--user", "--map-root-user", "--mount", "--net", "--pid", "--fork", "true"])[0],
        "bwrap": _sh(["bwrap", "--ro-bind", "/", "/", "--unshare-all", "true"])[0],
    }
    out["lsm"] = _read("/sys/kernel/security/lsm", 200).strip()
    out["sudo_without_password"] = _sh(["sudo", "-n", "true"])[0] == 0
    out["apt"] = {
        "gcc-arm-none-eabi": [l.strip() for l in _sh(["apt-cache", "policy", "gcc-arm-none-eabi"])[1].splitlines()[1:3]],
        "libnewlib-arm-none-eabi": [l.strip() for l in _sh(["apt-cache", "policy", "libnewlib-arm-none-eabi"])[1].splitlines()[1:3]],
    }
    # Power and heat: an under-voltage is the usual reason a USB debug probe drops off a Pi.
    out["power"] = {
        "throttled": _sh(["vcgencmd", "get_throttled"])[1],
        "temp": _sh(["vcgencmd", "measure_temp"])[1],
    }
    rc, text = _sh(["lsusb"])
    out["usb"] = [re.sub(r"^Bus (\d+) Device \d+: ", r"bus \1: ", l) for l in text.splitlines()][:40]
    rc, text = _sh(["lsusb", "-t"])
    out["usb_tree"] = text.splitlines()[:60]
    # What the host's own network watchdog did (pi_mesh_reconnect.sh), newest last.
    out["mesh_reboots"] = _read("/var/lib/cloudhil-mesh/reboots.log", 1500).splitlines()[-12:]
    rc, text = _sh(["journalctl", "--no-pager", "-q", "-o", "short-iso", "-n", "40", "-t", "cloudhil-mesh"], timeout=12)
    out["mesh_log"] = text.splitlines()[-40:] if rc == 0 else [f"journal not readable ({rc})"]
    rc, text = _sh(["journalctl", "--no-pager", "-q", "-o", "short-iso", "-k", "-n", "400"], timeout=12)
    if rc == 0:
        keep = [l for l in text.splitlines() if re.search(r"usb .*(disconnect|new .* device|reset|over-current|error)|voltage|thrott", l, re.I)]
        out["kernel_usb_log"] = keep[-40:]
    else:
        out["kernel_usb_log"] = [f"kernel log not readable ({rc})"]
    rc, text = _sh(["systemctl", "list-timers", "--all", "--no-pager"], timeout=8)
    out["timers"] = [l.strip()[:160] for l in text.splitlines() if re.search(r"cloudhil|mesh", l, re.I)][:8]
    rc, _ = _sh(["curl", "-s", "-o", "/dev/null", "-m", "8", "https://developer.arm.com/"], timeout=10)
    out["internet"] = rc == 0
    # How this host reaches the network: the kind of link and, on Wi-Fi, its signal. No name, no address.
    link: dict = {}
    rc, text = _sh(["ip", "-o", "route", "show", "default"])
    m = re.search(r"\bdev (\S+)", text)
    if m:
        dev = m.group(1)
        wifi = Path(f"/sys/class/net/{dev}/wireless").exists()
        link["kind"] = "wifi" if wifi else ("ethernet" if dev.startswith(("eth", "en")) else "other")
        if wifi:
            rc, text = _sh(["iw", "dev", dev, "link"])
            for line in text.splitlines():
                line = line.strip()
                if line.startswith(("signal:", "tx bitrate:", "rx bitrate:", "freq:")):
                    key, _, val = line.partition(":")
                    link[key.replace(" ", "_")] = val.strip()[:40]
            if "signal" not in link:
                # No `iw` on this host, or nothing from it: the kernel gives the figure itself.
                link.update(_wireless_level(_read("/proc/net/wireless", 800), dev))
            link["retries"] = _read(f"/sys/class/net/{dev}/statistics/tx_errors", 20).strip()
    out["link"] = link
    out["toolchain"] = _toolchain_state()["state"]
    return out


# --- Build on this host -------------------------------------------------------------
# An option for a caller that has no compiler. The compiler only ever runs inside
# bubblewrap: no network, no home directory, no /etc, a fresh /tmp, CPU, memory and file
# size limits. The caller chooses the files and an optimisation level, never a flag.
TOOLCHAIN_NAME = "arm-gnu-toolchain-14.2.rel1-aarch64-arm-none-eabi"
TOOLCHAIN_URL = f"https://developer.arm.com/-/media/Files/downloads/gnu/14.2.rel1/binrel/{TOOLCHAIN_NAME}.tar.xz"
# As published by Arm next to the archive (.sha256asc), read on 2026-12-08.
TOOLCHAIN_SHA256 = "87330bab085dd8749d4ed0ad633674b9dc48b237b61069e3b481abd364d0a684"
TOOLCHAIN_BYTES = 151967360
TOOLCHAIN_ROOT = Path.home() / "cloudhil-toolchain"
TOOLCHAIN_DIR = TOOLCHAIN_ROOT / TOOLCHAIN_NAME
TOOLCHAIN_OK = TOOLCHAIN_ROOT / f"{TOOLCHAIN_NAME}.ok"
TOOLCHAIN_LOG = TOOLCHAIN_ROOT / "install.log"
TOOLCHAIN_LOCK = TOOLCHAIN_ROOT / "install.pid"

# Sent by the service with the caller's files; a caller cannot name a file so.
LINKER_SCRIPT = "cloudhil.ld"
STUBS_SOURCE = "cloudhil_stubs.c"  # weak system-call defaults, linked only when libc or libm asks for them
SOURCE_NAME_RE = re.compile(r"^[A-Za-z0-9_][A-Za-z0-9_.-]{0,63}\.(c|h|s|S)$")
BUILD_ID_RE = re.compile(r"^[0-9a-f]{16}$")
BUILD_MAX_FILES = 16
BUILD_MAX_BYTES = 262144
BUILD_SECONDS = 40
BUILD_OPT = ("-Os", "-O0", "-O1", "-O2", "-O3", "-Og")
# The command of hello/Makefile for each board. MAILBOX is the address of the result mailbox.
BUILD_BOARDS = {
    "nucleo-f4": ["-mcpu=cortex-m4", "-mthumb", "-DMAILBOX=0x2002FF00"],
    "disco-h7": ["-mcpu=cortex-m7", "-mthumb", "-DMAILBOX=0x2001FF00"],
    "lpc55569-evk": ["-mcpu=cortex-m33", "-mthumb", "-DMAILBOX=0x2003FF00"],
    "nucleo-n6": ["-mcpu=cortex-m55", "-mthumb", "-DMAILBOX=0x341C0000"],
}
# The four chips have an FPU. The service says which one a build uses (see _fpu_mode in app.py).
BUILD_FPU = {"hard": ["-mfloat-abi=hard", "-mfpu=auto"], "soft": ["-mfloat-abi=soft"]}
# These boards start from flash, and the hello's linker script has no initialised-data
# section: a variable with a non-zero initial value would sit in RAM with nothing to copy
# its value there. nucleo-n6 is loaded into RAM whole, so its data arrives with the image.
BUILD_FLASH_BOOT = ("nucleo-f4", "disco-h7", "lpc55569-evk")


def initialised_data_bytes(elf: bytes) -> int:
    """Bytes of writable, initialised sections (.data and the like) in a 32-bit little-endian ELF."""
    if len(elf) < 52 or elf[:4] != b"\x7fELF" or elf[4] != 1 or elf[5] != 1:
        return 0
    shoff, = struct.unpack_from("<I", elf, 32)
    shentsize, shnum = struct.unpack_from("<HH", elf, 46)
    total = 0
    for i in range(min(shnum, 4096)):
        off = shoff + i * shentsize
        if shentsize < 40 or off + 40 > len(elf):
            break
        _name, kind, flags, _addr, _offset, size = struct.unpack_from("<IIIIII", elf, off)
        if kind == 1 and (flags & 0x3) == 0x3:  # PROGBITS, writable and allocated
            total += size
    return total


def build_command(board: str, opt: str, sources: list[str], fpu: str = "hard") -> list[str]:
    """The compiler line for a board. Nothing in it comes from the caller but file names and -O."""
    if board not in BUILD_BOARDS:
        raise ValueError("unknown board")
    if opt not in BUILD_OPT:
        raise ValueError("unknown optimisation level")
    if fpu not in BUILD_FPU:
        raise ValueError("unknown floating point mode")
    for name in sources:
        if not SOURCE_NAME_RE.match(name):
            raise ValueError("bad file name")
    units = sorted(n for n in sources if n.endswith((".c", ".s", ".S")) and n != STUBS_SOURCE)
    if not units:
        raise ValueError("no .c or .s file to compile")
    stubs = ["-lcloudhil_stubs"] if STUBS_SOURCE in sources else []
    return [
        "arm-none-eabi-gcc",
        *BUILD_BOARDS[board],
        *BUILD_FPU[fpu],
        "-ffreestanding",
        "-nostdlib",
        opt,
        "-Wall",
        "-T",
        LINKER_SCRIPT,
        "-o",
        "out.elf",
        *units,
        "-L.",
        "-Wl,--no-warn-rwx-segments",
        "-Wl,--start-group",
        "-lm",
        "-lc",
        "-lgcc",
        *stubs,
        "-Wl,--end-group",
    ]


def build_steps(board: str, opt: str, sources: list[str], fpu: str = "hard") -> list[list[str]]:
    """Every command of a build, in order: the stubs library when its source is there, then the compiler line."""
    main = build_command(board, opt, sources, fpu)
    steps: list[list[str]] = []
    if STUBS_SOURCE in sources:
        steps.append(
            ["arm-none-eabi-gcc", *BUILD_BOARDS[board], *BUILD_FPU[fpu], "-ffreestanding", "-Os", "-c", STUBS_SOURCE, "-o", "cloudhil_stubs.o"]
        )
        steps.append(["arm-none-eabi-ar", "rcs", "libcloudhil_stubs.a", "cloudhil_stubs.o"])
    steps.append(main)
    return steps


def sandbox_command(workdir: str, toolchain: str, inner: list[str]) -> list[str]:
    """bubblewrap around one command: it sees /usr (read-only), the toolchain (read-only) and its own directory."""
    return [
        "bwrap",
        "--unshare-all",
        "--die-with-parent",
        "--new-session",
        "--clearenv",
        "--hostname", "build",
        "--ro-bind", "/usr", "/usr",
        "--symlink", "usr/bin", "/bin",
        "--symlink", "usr/lib", "/lib",
        "--ro-bind", toolchain, "/toolchain",
        "--bind", workdir, "/work",
        "--proc", "/proc",
        "--dev", "/dev",
        "--size", "67108864", "--tmpfs", "/tmp",
        "--chdir", "/work",
        "--setenv", "PATH", "/toolchain/bin:/usr/bin",
        "--setenv", "HOME", "/work",
        "--setenv", "TMPDIR", "/tmp",
        "--setenv", "LC_ALL", "C",
        "/usr/bin/prlimit", "--cpu=25", "--as=805306368", "--fsize=20971520", "--nproc=128", "--nofile=256", "--core=0",
        "--",
        *inner,
    ]


def _toolchain_state() -> dict:
    gcc = TOOLCHAIN_DIR / "bin" / "arm-none-eabi-gcc"
    if TOOLCHAIN_OK.is_file() and gcc.is_file():
        return {"state": "ready"}
    try:
        pid = int(TOOLCHAIN_LOCK.read_text().strip())
        os.kill(pid, 0)
        return {"state": "installing"}
    except (OSError, ValueError):
        pass
    if TOOLCHAIN_LOG.is_file():
        return {"state": "failed", "log": _read(str(TOOLCHAIN_LOG), 600).splitlines()[-6:]}
    return {"state": "absent"}


def cmd_toolchain(args: argparse.Namespace) -> dict:
    """State of the compiler on this host; --install fetches it (once) in the background."""
    import shutil
    import subprocess

    state = _toolchain_state()
    if getattr(args, "install", False) and state["state"] in ("absent", "failed"):
        free = shutil.disk_usage(str(Path.home())).free
        if free < 6 * 2**30:
            return {"ok": False, "error": "less than 6 GiB free", "state": state["state"]}
        TOOLCHAIN_ROOT.mkdir(mode=0o755, exist_ok=True)
        with open(TOOLCHAIN_LOG, "w") as log:
            child = subprocess.Popen(
                [sys.executable, str(Path(__file__).resolve()), "toolchain-fetch"],
                stdin=subprocess.DEVNULL,
                stdout=log,
                stderr=log,
                start_new_session=True,
            )
        TOOLCHAIN_LOCK.write_text(str(child.pid))
        state = {"state": "installing"}
    out = {"ok": True, **state, "toolchain": TOOLCHAIN_NAME}
    if state["state"] == "ready":
        out["compiler"] = _sh([str(TOOLCHAIN_DIR / "bin" / "arm-none-eabi-gcc"), "--version"])[1].splitlines()[:1]
        rc, text = _sh(sandbox_command("/tmp", str(TOOLCHAIN_DIR), ["/toolchain/bin/arm-none-eabi-gcc", "--version"]), timeout=20)
        out["sandbox"] = "ok" if rc == 0 else f"failed ({rc}): {text[-300:]}"
    if state["state"] == "installing":
        try:
            part = TOOLCHAIN_ROOT / f"{TOOLCHAIN_NAME}.tar.xz.part"
            out["downloaded_bytes"] = part.stat().st_size
            out["of_bytes"] = TOOLCHAIN_BYTES
        except OSError:
            out["step"] = "unpacking"
    return out


def cmd_toolchain_fetch(args: argparse.Namespace) -> dict:
    """Download the pinned archive, check its SHA-256, unpack it. Run detached by cmd_toolchain."""
    import hashlib
    import shutil
    import subprocess

    part = TOOLCHAIN_ROOT / f"{TOOLCHAIN_NAME}.tar.xz.part"
    stage = TOOLCHAIN_ROOT / "unpacking"
    try:
        print("download", flush=True)
        subprocess.run(
            ["curl", "-fsSL", "--retry", "3", "--max-time", "1500", "--proto", "=https", "-o", str(part), TOOLCHAIN_URL],
            check=True,
        )
        digest = hashlib.sha256()
        with open(part, "rb") as fh:
            for block in iter(lambda: fh.read(1 << 20), b""):
                digest.update(block)
        if digest.hexdigest() != TOOLCHAIN_SHA256:
            part.unlink(missing_ok=True)
            print("checksum does not match the published one: nothing unpacked", flush=True)
            return {"ok": False, "error": "checksum mismatch"}
        print("checksum ok, unpack", flush=True)
        shutil.rmtree(stage, ignore_errors=True)
        stage.mkdir()
        subprocess.run(["nice", "-n", "15", "tar", "-xJf", str(part), "-C", str(stage), "--no-same-owner"], check=True)
        shutil.rmtree(TOOLCHAIN_DIR, ignore_errors=True)
        (stage / TOOLCHAIN_NAME).rename(TOOLCHAIN_DIR)
        shutil.rmtree(stage, ignore_errors=True)
        part.unlink(missing_ok=True)
        TOOLCHAIN_OK.write_text(TOOLCHAIN_SHA256 + "\n")
        print("ready", flush=True)
        return {"ok": True}
    finally:
        TOOLCHAIN_LOCK.unlink(missing_ok=True)


def _read_sources(stream, limit: int = BUILD_MAX_BYTES) -> dict[str, bytes]:
    """The tar the service sends on stdin: plain files only, known names, bounded sizes."""
    import tarfile

    files: dict[str, bytes] = {}
    total = 0
    with tarfile.open(fileobj=stream, mode="r|") as tar:
        for member in tar:
            name = member.name
            if not member.isreg():
                raise ValueError("only plain files")
            if name != LINKER_SCRIPT and not SOURCE_NAME_RE.match(name):
                raise ValueError("bad file name")
            if name in files:
                raise ValueError("file sent twice")
            if sum(1 for n in files if n not in (LINKER_SCRIPT, STUBS_SOURCE)) >= BUILD_MAX_FILES and name not in (LINKER_SCRIPT, STUBS_SOURCE):
                raise ValueError("too many files")
            total += member.size
            if member.size > limit or total > limit + 65536:
                raise ValueError("sources too large")
            fh = tar.extractfile(member)
            files[name] = fh.read(member.size + 1) if fh else b""
    if LINKER_SCRIPT not in files:
        raise ValueError("no linker script")
    return files


def cmd_build(args: argparse.Namespace) -> dict:
    """Compile the sources read from stdin for one board, inside the sandbox. Answers the ELF in base64."""
    import base64
    import shutil
    import signal
    import subprocess

    if not BUILD_ID_RE.match(args.id or ""):
        _die("bad build id")
    if _toolchain_state()["state"] != "ready":
        return {"ok": False, "error": "no compiler on the bench host", "stage": "toolchain"}
    if not shutil.which("bwrap"):
        return {"ok": False, "error": "no sandbox on the bench host", "stage": "sandbox"}
    try:
        files = _read_sources(sys.stdin.buffer)
        steps = build_steps(args.board, args.opt, [n for n in files if n != LINKER_SCRIPT], args.fpu)
        command = steps[-1]
    except (ValueError, OSError, EOFError) as exc:
        return {"ok": False, "error": str(exc)[:200], "stage": "input"}
    work = Path(f"/tmp/cloudhil-build-{args.id}")
    shutil.rmtree(work, ignore_errors=True)
    work.mkdir(mode=0o700)
    started = time.monotonic()
    try:
        for name, data in files.items():
            (work / name).write_bytes(data)
        raw, timed_out, failed = b"", False, False
        deadline = time.monotonic() + BUILD_SECONDS
        for step in steps:
            proc = subprocess.Popen(
                sandbox_command(str(work), str(TOOLCHAIN_DIR), ["/toolchain/bin/" + step[0], *step[1:]]),
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.STDOUT,
                start_new_session=True,
            )
            try:
                part, _ = proc.communicate(timeout=max(1.0, deadline - time.monotonic()))
            except subprocess.TimeoutExpired:
                try:
                    os.killpg(proc.pid, signal.SIGKILL)
                except OSError:
                    pass
                part, _ = proc.communicate()
                timed_out = True
            raw += part
            if timed_out or proc.returncode != 0:
                failed = True
                break
        log = _no_addr(raw.decode("utf-8", "replace"))[-12000:]
        out: dict = {
            "ok": False,
            "stage": "compile",
            "command": " ".join(command),
            "log": log,
            "seconds": round(time.monotonic() - started, 2),
        }
        elf = work / "out.elf"
        if timed_out:
            out["error"] = f"the build took more than {BUILD_SECONDS} s"
        elif failed or not elf.is_file():
            out["error"] = "the compiler refused the sources"
        elif elf.is_symlink() or elf.stat().st_size > 2_000_000:
            out["error"] = "the ELF is larger than 2 MB"
        else:
            data = elf.read_bytes()
            held = initialised_data_bytes(data) if args.board in BUILD_FLASH_BOOT else 0
            if held:
                out["error"] = (
                    f"{held} bytes of initialised variables (.data): this board starts from flash and the bench's linker "
                    "script, the hello's, has no section to hold their initial values. Make them const, set them in code, "
                    "or compile locally with your own linker script and startup. A library call can bring such data with "
                    "it (sqrtf does, through errno)."
                )
            else:
                out.update({"ok": True, "elf_bytes": len(data), "elf_base64": base64.b64encode(data).decode()})
                out.pop("stage")
        return out
    finally:
        shutil.rmtree(work, ignore_errors=True)


def main() -> None:
    p = argparse.ArgumentParser(prog="cloudhil-pi-runner")
    sub = p.add_subparsers(dest="cmd", required=True)
    n6 = sub.add_parser("n6-ram")
    n6.add_argument("--serial", required=True)
    n6.add_argument("--elf", required=True)
    n6.add_argument("--uart-seconds", type=float, default=0.8)
    u = sub.add_parser("uart")
    u.add_argument("--serial", required=True)
    u.add_argument("--uart-seconds", type=float, default=0.5)
    u.add_argument("--until", default="")
    er = sub.add_parser("n6-erase")
    er.add_argument("--serial", required=True)
    pk = sub.add_parser("n6-peek")
    pk.add_argument("--serial", required=True)
    lf = sub.add_parser("lpc-flash")
    lf.add_argument("--serial", required=True)
    lf.add_argument("--elf", required=True)
    lf.add_argument("--uart-seconds", type=float, default=0.8)
    le = sub.add_parser("lpc-erase")
    le.add_argument("--serial", required=True)
    sub.add_parser("info")
    tc = sub.add_parser("toolchain")
    tc.add_argument("--install", action="store_true")
    sub.add_parser("toolchain-fetch")
    bd = sub.add_parser("build")
    bd.add_argument("--id", required=True)
    bd.add_argument("--board", required=True)
    bd.add_argument("--opt", default="-Os")
    bd.add_argument("--fpu", default="hard")
    args = p.parse_args()
    try:
        if args.cmd == "info":
            print(json.dumps(cmd_info(args)))
        elif args.cmd == "toolchain":
            print(json.dumps(cmd_toolchain(args)))
        elif args.cmd == "toolchain-fetch":
            print(json.dumps(cmd_toolchain_fetch(args)))
        elif args.cmd == "build":
            print(json.dumps(cmd_build(args)))
        elif args.cmd == "n6-ram":
            print(json.dumps(cmd_n6(args)))
        elif args.cmd == "n6-erase":
            print(json.dumps(cmd_n6_erase(args)))
        elif args.cmd == "n6-peek":
            print(json.dumps(cmd_n6_peek(args)))
        elif args.cmd == "lpc-flash":
            print(json.dumps(cmd_lpc_flash(args)))
        elif args.cmd == "lpc-erase":
            print(json.dumps(cmd_lpc_erase(args)))
        else:
            print(json.dumps(cmd_uart(args)))
    except SystemExit:
        raise
    except Exception as e:
        print(json.dumps({"ok": False, "error": _no_addr(f"{type(e).__name__}: {str(e)[:300]}")}))
        sys.exit(1)


if __name__ == "__main__":
    main()
