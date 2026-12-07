OUTPUT_FORMAT("elf32-littlearm")
OUTPUT_ARCH(arm)
ENTRY(Reset_Handler)
SECTIONS {
  .text STUB_ORIGIN : {
    KEEP(*(.vectors))
    *(.text*)
    *(.rodata*)
  }
}
