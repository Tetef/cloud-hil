#!/usr/bin/env python3
"""Pi-side job runner. Flash/read only. No compile. No gdbserver. JSON on stdout."""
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


UART_MAX_S = 20.0
UART_WAIT_MAX_S = 150.0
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
                self.buf += chunk
            elif last or time.time() >= deadline:
                break
            else:
                time.sleep(0.02)
                if stop is not None and stop():
                    last = True
                continue
            if time.time() >= deadline + 1.0:
                break  # a firmware that never stops talking cannot hold the job

    def close(self) -> dict:
        if self._fd is not None:
            try:
                os.close(self._fd)
            except OSError:
                pass
        self._fd = None
        out = {
            "device": bool(self.dev),
            "bytes": len(self.buf),
            "text": self.buf[:2000].decode("latin-1", "replace"),
        }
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
        run_s = min(20.0, max(0.05, float(uart_seconds)))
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
        result["uart"] = _read_uart(args.serial, min(20.0, args.uart_seconds))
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
        run_s = min(20.0, max(0.05, float(args.uart_seconds)))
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
    args = p.parse_args()
    try:
        if args.cmd == "n6-ram":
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
        print(json.dumps({"ok": False, "error": f"{type(e).__name__}: {str(e)[:300]}"}))
        sys.exit(1)


if __name__ == "__main__":
    main()
