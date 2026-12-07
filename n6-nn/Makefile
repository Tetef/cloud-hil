CC = arm-none-eabi-gcc
CFLAGS = -mcpu=cortex-m55 -mthumb -mfloat-abi=hard -mfpu=auto -O2 -ffreestanding -fno-builtin -Wall
LDFLAGS = -nostdlib -T n6.ld -Wl,-Map=nn.map

nn.elf: startup.c nn.c n6.ld
	$(CC) $(CFLAGS) $(LDFLAGS) startup.c nn.c -o nn.elf
	arm-none-eabi-size nn.elf
	arm-none-eabi-nm nn.elf | grep nn_
.PHONY: clean
clean:
	rm -f nn.elf nn.map
