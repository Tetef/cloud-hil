#!/bin/bash
# Flash-only on the Raspberry Pi. Never compile here.
# pyocd "load" skips AXISRAM (not in the DFP map); write PT_LOAD then run.
set -euo pipefail
if command -v arm-none-eabi-gcc >/dev/null 2>&1; then
  echo "REFUSING: ARM GCC present on Pi. Compile on VPS only." >&2
  exit 2
fi
ELF=${1:-/tmp/nn.elf}
test -f "$ELF"
echo "flash-only ELF=$(ls -l "$ELF")"
~/pyocd/bin/python - "$ELF" << 'PY'
import struct, sys, time
from pyocd.core.helpers import ConnectHelper

elf_path = sys.argv[1]
session = ConnectHelper.session_with_chosen_probe(
    unique_id="001E003D3234510337333934",
    target_override="stm32n657x0hxq",
    connect_mode="halt",
    frequency=2000000,
    options={"auto_unlock": False},
)
session.open()
t = session.target
if not t.is_halted():
    t.halt()
with open(elf_path, "rb") as f:
    data = f.read()
e_phoff = struct.unpack_from("<I", data, 28)[0]
e_phentsize = struct.unpack_from("<H", data, 42)[0]
e_phnum = struct.unpack_from("<H", data, 44)[0]
for i in range(e_phnum):
    off = e_phoff + i * e_phentsize
    p_type, p_offset, p_vaddr, p_paddr, p_filesz, p_memsz, p_flags, p_align = struct.unpack_from(
        "<IIIIIIII", data, off
    )
    if p_type != 1:
        continue
    if p_filesz:
        blob = data[p_offset : p_offset + p_filesz]
        if len(blob) % 4:
            blob += b"\x00" * (4 - len(blob) % 4)
        words = list(struct.unpack("<%dI" % (len(blob) // 4), blob))
        t.write_memory_block32(p_vaddr, words)
    if p_memsz > p_filesz:
        zlen = p_memsz - p_filesz
        if zlen % 4:
            zlen += 4 - zlen % 4
        t.write_memory_block32(p_vaddr + p_filesz, [0] * (zlen // 4))
sp = t.read32(0x34180400)
reset = t.read32(0x34180404)
t.write_core_register("sp", sp)
t.write_core_register("pc", reset | 1)
try:
    t.write32(0xE000ED08, 0x34180400)
except Exception:
    pass
t.resume()
time.sleep(0.3)
magic = t.read32(0x341C0018)
passed = t.read32(0x341C0010)
failed = t.read32(0x341C0014)
print(f"nn_magic={magic:#010x} nn_pass={passed} nn_fail={failed}")
session.close()
if magic != 0x4E4E4F4B or passed != 4 or failed != 0:
    raise SystemExit("NN mailbox mismatch")
print("NN XOR 4/4 OK on STM32N6")
PY
