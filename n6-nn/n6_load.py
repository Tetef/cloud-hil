#!/usr/bin/env python3
"""Load nn.elf into STM32N6 AXISRAM via pyOCD even if ROM table is empty."""
import time
import traceback

from pyocd.core.helpers import ConnectHelper

SN = "001E003D3234510337333934"
ELF = "/tmp/nn.elf"
MAILBOX = 0x341C0000
AXISRAM = 0x34180400
CPUID = 0xE000ED00
DHCSR = 0xE000EDF0
DBGMCU = 0x44001000


def dump_mem(ap, addr, name):
    try:
        v = ap.read32(addr)
        print(f"  {name} @{addr:#010x} = {v:#010x}")
        return v
    except Exception as e:
        print(f"  {name} @{addr:#010x} FAIL {type(e).__name__}: {e}")
        return None


def main():
    session = ConnectHelper.session_with_chosen_probe(
        unique_id=SN,
        target_override="stm32n657x0hxq",
        connect_mode="under-reset",
        frequency=1000000,
        options={"auto_unlock": False, "allow_no_cores": True},
    )
    if session is None:
        raise SystemExit("no session")
    print("opening...")
    try:
        session.open()
        print("session.open OK")
    except Exception as e:
        print("session.open:", type(e).__name__, e)
        traceback.print_exc()

    target = session.target
    print("target", type(target), "cores", getattr(target, "cores", None), "aps", getattr(target, "aps", None))

    aps = getattr(target, "aps", {}) or {}
    for key, ap in aps.items():
        print(f"=== AP {key} {type(ap).__name__} idr={getattr(ap, 'idr', None)} ===")
        for addr, name in [
            (DBGMCU, "DBGMCU"),
            (DBGMCU + 4, "DBGMCU_CR"),
            (0x54001000, "DBGMCU_S"),
            (AXISRAM, "AXISRAM"),
            (MAILBOX, "MAILBOX"),
            (CPUID, "CPUID"),
            (DHCSR, "DHCSR"),
            (0xE00FE000, "ROM0"),
            (0xE00FEFD0, "ROMFD0"),
        ]:
            dump_mem(ap, addr, name)
        try:
            ap.write32(DBGMCU + 4, 0x00300007)
            print("  wrote DBGMCU_CR")
        except Exception as e:
            print("  write DBGMCU_CR", e)
        try:
            ap.write32(0x54001004, 0x00300007)
            print("  wrote DBGMCU_CR_S")
        except Exception as e:
            print("  write DBGMCU_CR_S", e)

    print("--- after DBGCLK ---")
    for key, ap in aps.items():
        dump_mem(ap, CPUID, f"AP{key} CPUID")
        dump_mem(ap, DHCSR, f"AP{key} DHCSR")
        dump_mem(ap, AXISRAM, f"AP{key} AXISRAM")

    # Try to instantiate a Cortex-M on AP1 and halt it.
    ap1 = aps.get(1) or aps.get((0, 1))
    if ap1 is None and aps:
        # keys may be APv1Address objects
        for k, v in aps.items():
            print("ap key", k, type(k))
            if str(k).endswith("1") or getattr(k, "apsel", None) == 1 or getattr(k, "address", None) == 1 << 24:
                ap1 = v
    print("chosen ap1", ap1)

    if ap1 is not None:
        try:
            from pyocd.coresight.cortex_m import CortexM
            core = CortexM(session, ap1, unique_id=0, core_num=0)
            print("CortexM created")
            try:
                core.init()
                print("core.init OK")
            except Exception as e:
                print("core.init", type(e).__name__, e)
            try:
                core.halt()
                print("halt OK")
            except Exception as e:
                print("halt", type(e).__name__, e)
            try:
                print("pc", core.read_core_register("pc"))
            except Exception as e:
                print("pc", e)
        except Exception as e:
            print("CortexM", type(e).__name__, e)
            traceback.print_exc()

        # Try loading ELF bytes into AXISRAM regardless
        try:
            with open(ELF, "rb") as f:
                data = f.read()
            print("elf bytes", len(data))
            # Parse ELF program headers with a tiny parser
            import struct
            e_phoff = struct.unpack_from("<I", data, 28)[0]
            e_phentsize = struct.unpack_from("<H", data, 42)[0]
            e_phnum = struct.unpack_from("<H", data, 44)[0]
            print("phoff", e_phoff, "phnum", e_phnum, "phentsize", e_phentsize)
            for i in range(e_phnum):
                off = e_phoff + i * e_phentsize
                p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from(
                    "<IIIIIIII", data, off
                )
                print(f"PHDR{i} type={p_type} vaddr={p_vaddr:#x} filesz={p_filesz:#x} memsz={p_memsz:#x}")
                if p_type != 1 or p_filesz == 0:
                    continue
                chunk = data[p_offset : p_offset + p_filesz]
                # pad to 4
                if len(chunk) % 4:
                    chunk += b"\x00" * (4 - len(chunk) % 4)
                try:
                    ap1.write_memory_block32(p_vaddr, list(struct.unpack("<%dI" % (len(chunk) // 4), chunk)))
                    print(f"  wrote {len(chunk)} bytes to {p_vaddr:#x} OK")
                    # read back first word
                    dump_mem(ap1, p_vaddr, "readback")
                except Exception as e:
                    print("  write_memory_block32", type(e).__name__, e)
                    # fallback write32 loop of first 16 words
                    words = struct.unpack("<%dI" % (len(chunk) // 4), chunk)
                    ok = 0
                    for wi, w in enumerate(words[:64]):
                        try:
                            ap1.write32(p_vaddr + 4 * wi, w)
                            ok += 1
                        except Exception as e2:
                            print(f"  write32 @{p_vaddr+4*wi:#x} {e2}")
                            break
                    print("  wrote", ok, "words")
                    dump_mem(ap1, p_vaddr, "readback")
        except Exception as e:
            print("elf load", type(e).__name__, e)
            traceback.print_exc()

    session.close()
    print("DONE")


if __name__ == "__main__":
    main()
