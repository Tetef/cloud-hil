"""Reject firmware that programs option bytes, OTP, or MMIO (silicon lock)."""
from __future__ import annotations

import struct

from fastapi import HTTPException

# STM32 option-byte unlock (OPTKEYR) and FLASH keyring. Little-endian on the wire.
OPTKEY1 = bytes.fromhex("3b2a1908")  # 0x08192A3B
OPTKEY2 = bytes.fromhex("7f6e5d4c")  # 0x4C5D6E7F
FLASH_KEY1 = bytes.fromhex("23016745")  # 0x45670123
FLASH_KEY2 = bytes.fromhex("ab89efcd")  # 0xCDEF89AB

# Application flash/RAM only. No option bytes, OTP, FLASH_OPTCR, BSEC.
LOAD_ALLOW: dict[str, list[tuple[int, int]]] = {
    "nucleo-n6": [(0x34000000, 0x34300000)],
    "nucleo-f4": [
        (0x08000000, 0x08200000),
        (0x10000000, 0x10010000),
        (0x20000000, 0x20050000),
    ],
    "disco-h7": [
        (0x08000000, 0x08100000),
        (0x00000000, 0x00010000),
        (0x20000000, 0x20020000),
        (0x24000000, 0x24080000),
    ],
    # LPC55S69 flash below PFR/CMPA/CFPA (0x9DE00+). SRAM 320 KiB.
    "lpc55569-evk": [
        (0x00000000, 0x0009D000),
        (0x20000000, 0x20050000),
    ],
}

# Explicit denylist for lock/fuse windows (belt and suspenders).
LOAD_DENY = [
    (0x1FF00000, 0x20000000),  # STM32 system/otp/option
    (0x40000000, 0x60000000),  # peripherals, FLASH_OPTCR, BSEC, H7 FLASH
    (0x50000000, 0x58000000),
    (0x0009DE00, 0x000A0000),  # LPC55S69 PFR/CFPA/CMPA
    (0x1009DE00, 0x100A0000),  # Secure alias of LPC PFR
]


def _ok(addr: int, size: int, allow: list[tuple[int, int]]) -> bool:
    if size <= 0:
        return True
    end = addr + size
    if end < addr:
        return False
    for a, b in LOAD_DENY:
        if addr < b and end > a:
            return False
    return any(lo <= addr and end <= hi for lo, hi in allow)


def _elf_segments(data: bytes) -> list[tuple[int, int]]:
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise HTTPException(400, "invalid ELF")
    ei_class = data[4]
    if ei_class == 1:
        phoff = struct.unpack_from("<I", data, 28)[0]
        phentsize, phnum = struct.unpack_from("<HH", data, 42)
        fmt, need = "<IIIIIIII", 32
    elif ei_class == 2:
        phoff = struct.unpack_from("<Q", data, 32)[0]
        phentsize, phnum = struct.unpack_from("<HH", data, 54)
        fmt, need = "<IIQQQQQQ", 56
    else:
        raise HTTPException(400, "invalid ELF")
    segs = []
    for i in range(phnum):
        off = phoff + i * phentsize
        if off + need > len(data):
            raise HTTPException(400, "truncated ELF")
        rec = struct.unpack_from(fmt, data, off)
        p_type = rec[0]
        if ei_class == 1:
            p_vaddr, p_paddr, p_filesz, p_memsz = rec[2], rec[3], rec[4], rec[5]
        else:
            p_vaddr, p_paddr, p_filesz, p_memsz = rec[3], rec[4], rec[5], rec[6]
        if p_type != 1:
            continue
        span = max(p_filesz, p_memsz)
        if span:
            segs.append((p_vaddr, span))
            if p_paddr != p_vaddr:
                segs.append((p_paddr, span))
    return segs


def _hex_segments(data: bytes) -> list[tuple[int, int]]:
    text = data.decode("ascii", "replace")
    base = 0
    segs: list[tuple[int, int]] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith(":"):
            continue
        try:
            blob = bytes.fromhex(line[1:])
        except ValueError:
            raise HTTPException(400, "invalid HEX")
        if len(blob) < 5:
            raise HTTPException(400, "invalid HEX")
        ln, off_hi, rec = blob[0], struct.unpack_from(">H", blob, 1)[0], blob[3]
        if rec == 0x00:
            segs.append((base + off_hi, ln))
        elif rec == 0x04 and ln == 2:
            base = struct.unpack_from(">H", blob, 4)[0] << 16
        elif rec == 0x05:
            pass
        elif rec == 0x01:
            break
    return segs


def _elf_payload(data: bytes) -> bytes:
    if len(data) < 52 or data[:4] != b"\x7fELF":
        raise HTTPException(400, "invalid ELF")
    ei_class = data[4]
    if ei_class == 1:
        phoff = struct.unpack_from("<I", data, 28)[0]
        phentsize, phnum = struct.unpack_from("<HH", data, 42)
        fmt, need = "<IIIIIIII", 32
    elif ei_class == 2:
        phoff = struct.unpack_from("<Q", data, 32)[0]
        phentsize, phnum = struct.unpack_from("<HH", data, 54)
        fmt, need = "<IIQQQQQQ", 56
    else:
        raise HTTPException(400, "invalid ELF")
    chunks: list[bytes] = []
    for i in range(phnum):
        off = phoff + i * phentsize
        if off + need > len(data):
            raise HTTPException(400, "truncated ELF")
        rec = struct.unpack_from(fmt, data, off)
        p_type = rec[0]
        if ei_class == 1:
            p_offset, p_filesz = rec[1], rec[4]
        else:
            p_offset, p_filesz = rec[2], rec[5]
        if p_type != 1 or not p_filesz:
            continue
        end = p_offset + p_filesz
        if end > len(data):
            raise HTTPException(400, "truncated ELF")
        chunks.append(data[p_offset:end])
    return b"".join(chunks)


def _hex_payload(data: bytes) -> bytes:
    text = data.decode("ascii", "replace")
    chunks: list[bytes] = []
    for raw in text.splitlines():
        line = raw.strip()
        if not line.startswith(":"):
            continue
        try:
            blob = bytes.fromhex(line[1:])
        except ValueError:
            raise HTTPException(400, "invalid HEX")
        if len(blob) < 5:
            raise HTTPException(400, "invalid HEX")
        ln, rec = blob[0], blob[3]
        if rec == 0x00:
            chunks.append(blob[4 : 4 + ln])
        elif rec == 0x01:
            break
    return b"".join(chunks)


def _scan_lock_constants(payload: bytes) -> None:
    has_opt = OPTKEY1 in payload and OPTKEY2 in payload
    has_flash = FLASH_KEY1 in payload and FLASH_KEY2 in payload
    if has_opt:
        raise HTTPException(
            400,
            "firmware contains FLASH option-byte unlock keys (blocks RDP/OTP lock)",
        )
    if has_flash:
        raise HTTPException(
            400,
            "firmware contains FLASH unlock keys (runtime flash/option programming denied)",
        )


def assert_safe_image(board_id: str, filename: str, data: bytes) -> None:
    allow = LOAD_ALLOW.get(board_id)
    if not allow:
        raise HTTPException(400, "no load map for board")
    name = (filename or "").lower()
    if name.endswith(".elf"):
        segs = _elf_segments(data)
    elif name.endswith(".hex"):
        segs = _hex_segments(data)
    elif name.endswith(".bin"):
        if board_id in {"nucleo-n6", "lpc55569-evk"}:
            raise HTTPException(400, f"{board_id} requires an ELF")
        segs = [(0x08000000, len(data))]
    else:
        raise HTTPException(400, "firmware must be .elf .bin or .hex")
    if not segs:
        raise HTTPException(400, "no loadable segments")
    for addr, size in segs:
        if not _ok(addr, size, allow):
            raise HTTPException(
                400,
                f"firmware load {addr:#x}+{size:#x} outside application flash/RAM (blocks RDP/OTP lock)",
            )
    if name.endswith(".elf"):
        payload = _elf_payload(data)
    elif name.endswith(".hex"):
        payload = _hex_payload(data)
    else:
        payload = data
    _scan_lock_constants(payload)
