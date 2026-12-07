#!/usr/bin/env python3
"""Low-level STM32N6 DAP poke via pyOCD. Flash-only; no compile."""
import sys
import time

from pyocd.core.session import Session
from pyocd.coresight.ap import AccessPort, APv1Address
from pyocd.coresight.coresight_target import CoreSightTarget
from pyocd.coresight.dap import DebugPort
from pyocd.probe.aggregator import DebugProbeAggregator
from pyocd.probe.debug_probe import DebugProbe

SN = "001E003D3234510337333934"
DBGMCU = 0x44001000
DBGMCU_S = 0x54001000
AXISRAM = 0x34180400
MAILBOX = 0x341C0000
CPUID = 0xE000ED00


def find_probe():
    probes = DebugProbeAggregator.get_all_connected_probes()
    for p in probes:
        uid = getattr(p, "unique_id", "") or ""
        print(f"probe: {p.description!r} uid={uid!r}")
        if SN in uid:
            return p
    raise SystemExit(f"ST-LINK {SN} not found")


def try_read(ap, addr, label):
    try:
        v = ap.read32(addr)
        print(f"  READ {label} @ {addr:#010x} = {v:#010x}")
        return v
    except Exception as e:
        print(f"  READ {label} @ {addr:#010x} FAIL: {type(e).__name__}: {e}")
        return None


def try_write(ap, addr, val, label):
    try:
        ap.write32(addr, val)
        print(f"  WRITE {label} @ {addr:#010x} = {val:#010x} OK")
        return True
    except Exception as e:
        print(f"  WRITE {label} @ {addr:#010x} FAIL: {type(e).__name__}: {e}")
        return False


def dump_aps(dp, hold_reset, probe):
    print(f"\n===== dump_aps hold_reset={hold_reset} =====")
    if hold_reset:
        try:
            probe.assert_reset(True)
            print("SRST held")
            time.sleep(0.05)
        except Exception as e:
            print("assert_reset:", e)
    aps = {}
    for apsel in range(0, 4):
        try:
            ap = AccessPort.create(dp, APv1Address(apsel))
            if hasattr(ap, "init"):
                try:
                    ap.init()
                except Exception as e:
                    print(f"AP#{apsel} init: {e}")
            print(f"AP#{apsel} idr={ap.idr:#010x} class={type(ap).__name__}")
            aps[apsel] = ap
        except Exception as e:
            print(f"AP#{apsel} FAIL: {type(e).__name__}: {e}")

    addrs = [
        (DBGMCU, "DBGMCU_ID"),
        (DBGMCU + 4, "DBGMCU_CR"),
        (DBGMCU_S, "DBGMCU_ID_S"),
        (AXISRAM, "AXISRAM"),
        (CPUID, "CPUID"),
        (0xE00FE000, "ROMTBL"),
        (MAILBOX, "MAILBOX"),
        (0xE00FEFD0, "ROMTBL_pyocd"),
    ]
    for apsel, ap in aps.items():
        print(f"--- reads via AP#{apsel} ---")
        for addr, name in addrs:
            try_read(ap, addr, name)
        print(f"--- DBGCLK via AP#{apsel} ---")
        try_write(ap, DBGMCU + 4, 0x00300007, "DBGMCU_CR")
        try_write(ap, DBGMCU_S + 4, 0x00300007, "DBGMCU_CR_S")

    if hold_reset:
        try:
            probe.assert_reset(False)
            print("SRST released")
            time.sleep(0.1)
        except Exception as e:
            print("deassert:", e)
        print("--- after SRST release ---")
        for apsel, ap in aps.items():
            try_read(ap, CPUID, f"AP{apsel} CPUID")
            try_read(ap, AXISRAM, f"AP{apsel} AXISRAM")
            try_read(ap, DBGMCU, f"AP{apsel} DBGMCU")
    return aps


def main():
    probe = find_probe()
    session = Session(
        probe,
        options={
            "target_override": "cortex_m",
            "connect_mode": "halt",
            "frequency": 1000000,
            "auto_unlock": False,
        },
    )
    session.open(init_board=False)
    print("session open")
    probe.connect(protocol=DebugProbe.Protocol.SWD)
    print("SWD connected")

    target = CoreSightTarget(session)
    dp = DebugPort(probe, target)
    dp.connect(DebugProbe.Protocol.SWD)
    print("DebugPort connected, dpidr", dp.dpidr)
    try:
        dp.power_up_debug()
        print("debug power up")
    except Exception as e:
        print("power_up_debug:", e)

    dump_aps(dp, hold_reset=False, probe=probe)
    dump_aps(dp, hold_reset=True, probe=probe)

    session.close()
    print("DONE")


if __name__ == "__main__":
    try:
        main()
    except Exception:
        import traceback
        traceback.print_exc()
        sys.exit(1)
