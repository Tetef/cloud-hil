# Same recipe as the build on the bench host. No prebuilt ELF.
CC := arm-none-eabi-gcc
COMMON := -mthumb -ffreestanding -nostdlib -Os -Wall

.PHONY: all clean
all: n6.elf f4.elf h7.elf lpc.elf

n6.elf: hello.c n6.ld
	$(CC) -mcpu=cortex-m55 -mthumb -mfloat-abi=hard -mfpu=auto -O2 -ffreestanding -nostdlib -Wall -T n6.ld -o $@ hello.c

f4.elf: hello.c f4.ld
	$(CC) $(COMMON) -mcpu=cortex-m4 -mfloat-abi=hard -mfpu=auto -T f4.ld -DMAILBOX=0x2002FF00 -o $@ hello.c

h7.elf: hello.c h7.ld
	$(CC) $(COMMON) -mcpu=cortex-m7 -mfloat-abi=hard -mfpu=auto -T h7.ld -DMAILBOX=0x2001FF00 -o $@ hello.c

lpc.elf: hello.c lpc.ld
	$(CC) $(COMMON) -mcpu=cortex-m33 -mfloat-abi=hard -mfpu=auto -T lpc.ld -DMAILBOX=0x2003FF00 -o $@ hello.c

clean:
	rm -f n6.elf f4.elf h7.elf lpc.elf
