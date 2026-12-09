"""Allowlisted benches. Flash args are fixed tuples — never interpolated from user input."""

from __future__ import annotations

import os
from pathlib import Path


def _boot_env() -> None:
    """Load repo .env if present (gitignored). Safe for a public clone with no file."""
    path = Path(__file__).resolve().parents[2] / ".env"
    try:
        if not path.is_file():
            return
        lines = path.read_text(encoding="utf-8").splitlines()
    except (OSError, PermissionError):
        return
    for raw in lines:
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, _, val = line.partition("=")
        key, val = key.strip(), val.strip().strip("'").strip('"')
        if key and key not in os.environ:
            os.environ[key] = val


_boot_env()

# Agent bulletin: out[4] @+0, pass @+0x10, fail @+0x14, magic @+0x18 (NNOK=0x4E4E4F4B).
NNOK = 0x4E4E4F4B
MAILBOX_BASE = {
    "nucleo-n6": 0x341C0000,
    "disco-h7": 0x2001FF00,  # DTCM, after MPU stub at 0x20000000
    "nucleo-f4": 0x2002FF00,  # SRAM3
    "lpc55569-evk": 0x2003FF00,
}

BOARDS: dict[str, dict] = {
    "nucleo-n6": {
        "id": "nucleo-n6",
        "name": "NUCLEO-N657X0-Q",
        "mcu": "STM32N657X0 (Cortex-M55)",
        "probe": "STLINK-V3",
        "usb_id": "0483:3754",
        "serial": "001E003D3234510337333934",
        "target": "stm32n6",
        "runner": "n6-ram",
        "flashable": True,
        "returns": ["mailbox", "uart"],
        "mailbox_base": "0x341c0000",
        "note": "AXISRAM only. Vectors 0x34180400, mailbox 0x341C0000. ELF scan, run of at most 10 minutes, then halt.",
        "clock_hz": 64_000_000,
        "clock": "64 MHz when your code starts: the internal oscillator (HSI), no PLL on "
        "(RCC_CFGR1 reads 0). Counted on the board on 2026-12-09: 63.7 MHz.",
        "caches": "Off when your code starts (CCR reads 0x00000201). Your code runs privileged on this board: "
        "turn them on in the firmware itself. `caches=on` is refused here.",
    },
    "disco-h7": {
        "id": "disco-h7",
        "name": "STM32H735G-DK",
        "mcu": "STM32H735 (Cortex-M7)",
        "probe": "STLINK-V3",
        "usb_id": "0483:374e",
        "serial": "003100163133510337363734",
        "target": "stm32h7x",
        "runner": "openocd",
        "flashable": True,
        "returns": ["mailbox", "uart"],
        "mailbox_base": "0x2001ff00",
        "note": "User ELF @ 0x08000000. MPU trampoline in DTCM. Mailbox 0x2001FF00. FLASH/DMA denied.",
        "clock_hz": 64_000_000,
        "clock": "64 MHz when your code starts: the internal oscillator (HSI), no PLL and no divider "
        "(RCC_CFGR and D1CFGR read 0), so one TIM2 tick is one CPU cycle. "
        "Counted on the board on 2026-12-09: 63.95 MHz.",
        "caches": "Off when your code starts, and your code cannot turn them on: it runs unprivileged and its "
        "writes to the cache registers are skipped without a fault. Send `caches=on` with the flash and the bench "
        "starts your code with the instruction and data caches enabled. `result.caches` says which state ran.",
    },
    "nucleo-f4": {
        "id": "nucleo-f4",
        "name": "NUCLEO-F429ZI",
        "mcu": "STM32F429ZI (Cortex-M4)",
        "probe": "ST-LINK/V2.1",
        "usb_id": "0483:374b",
        "serial": "0672FF535155878281145931",
        "target": "stm32f4x",
        "runner": "openocd",
        "flashable": True,
        "returns": ["mailbox", "uart"],
        "mailbox_base": "0x2002ff00",
        "note": "User ELF @ 0x08000000. MPU trampoline in SRAM3 @ 0x2002F000. Mailbox 0x2002FF00. FLASH/DMA denied.",
        "clock_hz": 16_000_000,
        "clock": "16 MHz when your code starts: the internal oscillator (HSI), no PLL and no divider "
        "(RCC_CFGR reads 0), so one TIM2 tick is one CPU cycle. "
        "Counted on the board on 2026-12-09: 15.7 MHz over a run window that is itself good to a few percent.",
        "caches": "None: the Cortex-M4 has no CPU cache. `caches=on` is refused here.",
    },
    "lpc55569-evk": {
        "id": "lpc55569-evk",
        "name": "NXP LPCXpresso55S69",
        "mcu": "LPC55S69 (Cortex-M33)",
        "probe": "LPC-LINK2 CMSIS-DAP",
        "usb_id": "1fc9:0090",
        "serial": "JSAYAQBQ",
        "target": "lpc55s69",
        "runner": "lpc-flash",
        "flashable": True,
        "returns": ["mailbox", "uart"],
        "mailbox_base": "0x2003ff00",
        "note": "App flash below PFR/CMPA. Mailbox 0x2003FF00. Chip erase on oneshot.",
        "clock_hz": 48_000_000,
        "clock": "48 MHz when your code starts: the 96 MHz internal oscillator (FRO) divided by 2 "
        "(MAINCLKSELA reads 3, AHBCLKDIV reads 1). Counted on the board on 2026-12-09: 48.35 MHz. "
        "The 12 MHz in the sample hello is the clock it gives its UART, not the CPU clock.",
        "caches": "None: the Cortex-M33 has no CPU cache. `caches=on` is refused here.",
    },
}

PUBLIC_BOARD_KEYS = (
    "id",
    "name",
    "mcu",
    "probe",
    "flashable",
    "returns",
    "mailbox_base",
    "note",
    "clock_hz",
    "clock",
    "caches",
    "pi_online",
    "probe_seen",
    "quarantined",
    "state",
    "probe_checked_at",
    "bench_busy",
    "hello_elf",
)

# Set CLOUDHIL_PI_HOST in gitignored .env on the VPS. Empty in a public clone.
PI_HOST = os.environ.get("CLOUDHIL_PI_HOST", "").strip()
PI_SSH = [
    "ssh",
    "-o",
    "BatchMode=yes",
    "-o",
    "ConnectTimeout=8",
    "-o",
    "StrictHostKeyChecking=accept-new",
    PI_HOST,
]
PI_RUNNER = "/home/pi/cloudhil-runner/pi_runner.py"
PI_PYOCD = "/home/pi/pyocd/bin/python"


def public_board(item: dict) -> dict:
    return {k: item[k] for k in PUBLIC_BOARD_KEYS if k in item}
