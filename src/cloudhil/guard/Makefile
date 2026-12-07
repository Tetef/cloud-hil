CC := arm-none-eabi-gcc
OBJCOPY := arm-none-eabi-objcopy
CFLAGS := -mthumb -mcpu=cortex-m4 -ffreestanding -nostdlib -Os -fno-builtin -Wall -Wextra

.PHONY: all clean
all: f4.bin h7.bin n6.bin

%.bin: %.elf
	$(OBJCOPY) -O binary $< $@

f4.elf: stub.c stub.ld
	$(CC) $(CFLAGS) -DBOARD_F4 -T stub.ld -Wl,--defsym=STUB_ORIGIN=0x2002F000 -o $@ stub.c

h7.elf: stub.c stub.ld
	$(CC) $(CFLAGS) -DBOARD_H7 -T stub.ld -Wl,--defsym=STUB_ORIGIN=0x20000000 -o $@ stub.c

n6.elf: stub.c stub.ld
	$(CC) $(CFLAGS) -DBOARD_N6 -T stub.ld -Wl,--defsym=STUB_ORIGIN=0x34000000 -o $@ stub.c

clean:
	rm -f f4.elf h7.elf n6.elf f4.bin h7.bin n6.bin
