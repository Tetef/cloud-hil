/* N6 AXISRAM. Same map as a working from-scratch ELF (not n6-nn/nn.elf). */
ENTRY(Reset_Handler)
MEMORY
{
  ROM (xrw) : ORIGIN = 0x34180400, LENGTH = 255K
  RAM (xrw) : ORIGIN = 0x341C0000, LENGTH = 256K
}
_estack = ORIGIN(RAM) + LENGTH(RAM);
SECTIONS
{
  .isr_vector : { KEEP(*(.isr_vector)) } > ROM
  .text : { *(.text*) *(.rodata*) } > ROM
  /* First 32 bytes of RAM = mailbox (out/pass/fail/magic). .bss after. */
  .bss : { . = 0x20; *(.bss*) *(COMMON) } > RAM
}
