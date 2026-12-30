/* Cloudhil agent hello. Compiled locally or on the bench host, with the lines of /AGENTS.md.
 * Mailbox (pi_runner): out[4] @ base+0, pass @+0x10, fail @+0x14, magic @+0x18 NNOK.
 * Serial: two lines at 115200 8N1 on the probe's virtual COM port -> result.uart.
 * The board is picked from MAILBOX, so the documented compile lines stay as they are.
 * Do not flash n6-nn/nn.elf as proof of a new network. */
#include <stdint.h>

#ifndef MAILBOX
#define MAILBOX 0x341C0000u
#endif
#define NNOK 0x4E4E4F4Bu

extern uint32_t _estack;
void Reset_Handler(void);
int main(void);

__attribute__((section(".isr_vector"), used))
const uint32_t vectors[2] = {(uint32_t)&_estack, (uint32_t)Reset_Handler};

struct Mailbox {
    uint32_t nn_out[4]; /* +0x00 */
    uint32_t nn_pass;   /* +0x10 */
    uint32_t nn_fail;   /* +0x14 */
    uint32_t nn_magic;  /* +0x18 NNOK */
} __attribute__((packed));

#define REG(a) (*(volatile uint32_t *)(uintptr_t)(a))

/* Polled TX only. Every wait is bounded: a silent port never blocks the mailbox. */
#if MAILBOX == 0x2002FF00u
/* NUCLEO-F429ZI: USART3 on PD8 (TX) / PD9 (RX), AF7, to the ST-LINK VCP. HSI 16 MHz. */
#define BOARD "nucleo-f4"
static void uart_init(void) {
    REG(0x40023830u) |= 1u << 3;  /* RCC_AHB1ENR: GPIOD */
    REG(0x40023840u) |= 1u << 18; /* RCC_APB1ENR: USART3 */
    REG(0x40020C00u) = (REG(0x40020C00u) & ~(0xFu << 16)) | (0xAu << 16); /* PD8/PD9 alternate */
    REG(0x40020C24u) = (REG(0x40020C24u) & ~0xFFu) | 0x77u;               /* AF7 */
    REG(0x40004808u) = 139;                    /* BRR: 16 MHz / 115200 */
    REG(0x4000480Cu) = (1u << 13) | (1u << 3); /* CR1: UE | TE */
}
static void uart_putc(char c) {
    for (uint32_t n = 200000; n && !(REG(0x40004800u) & (1u << 7)); n--) { /* SR.TXE */
    }
    REG(0x40004804u) = (uint8_t)c; /* DR */
}
#elif MAILBOX == 0x2001FF00u
/* STM32H735G-DK: USART3 on PD8 (TX) / PD9 (RX), AF7, to the ST-LINK VCP. HSI 64 MHz. */
#define BOARD "disco-h7"
static void uart_init(void) {
    REG(0x580244E0u) |= 1u << 3;  /* RCC_AHB4ENR: GPIOD */
    REG(0x580244E8u) |= 1u << 18; /* RCC_APB1LENR: USART3 */
    REG(0x58020C00u) = (REG(0x58020C00u) & ~(0xFu << 16)) | (0xAu << 16);
    REG(0x58020C24u) = (REG(0x58020C24u) & ~0xFFu) | 0x77u;
    REG(0x4000480Cu) = 556;                  /* BRR: 64 MHz / 115200 */
    REG(0x40004800u) = (1u << 3) | (1u << 0); /* CR1: TE | UE */
}
static void uart_putc(char c) {
    for (uint32_t n = 400000; n && !(REG(0x4000481Cu) & (1u << 7)); n--) { /* ISR.TXE */
    }
    REG(0x40004828u) = (uint8_t)c; /* TDR */
}
#elif MAILBOX == 0x2003FF00u
/* LPC55S69-EVK: Flexcomm0 USART on PIO0_30 (TX) / PIO0_29 (RX), to the LPC-LINK2 VCOM. UART clock: FRO 12 MHz (the CPU itself starts at 48 MHz). */
#define BOARD "lpc55569-evk"
static void uart_init(void) {
    REG(0x40000220u) = 1u << 13; /* AHBCLKCTRLSET0: IOCON */
    REG(0x40000224u) = 1u << 11; /* AHBCLKCTRLSET1: FC0 */
    REG(0x40000144u) = 1u << 11; /* PRESETCTRLCLR1: FC0 out of reset */
    REG(0x400002B0u) = 2;        /* FCCLKSEL0: FRO 12 MHz */
    REG(0x40086FF8u) = 1;        /* PSELID: USART */
    REG(0x40086028u) = 12;       /* OSR: 13 samples per bit */
    REG(0x40086020u) = 7;        /* BRG: 12 MHz / 13 / 8 = 115385 */
    REG(0x40086E00u) = (1u << 16) | 1u; /* FIFOCFG: flush TX, enable TX */
    REG(0x40086000u) = 0x5;      /* CFG: enable, 8 data bits */
    REG(0x40001074u) = 0x101;    /* PIO0_29: function 1, digital (after the USART drives TX high) */
    REG(0x40001078u) = 0x101;    /* PIO0_30: function 1, digital */
}
static void uart_putc(char c) {
    for (uint32_t n = 200000; n && !(REG(0x40086E04u) & (1u << 5)); n--) { /* FIFOSTAT.TXNOTFULL */
    }
    REG(0x40086E20u) = (uint8_t)c; /* FIFOWR */
}
#else
/* NUCLEO-N657X0-Q: USART1 on PE5 (TX) / PE6 (RX), AF7, to the ST-LINK VCP. HSI 64 MHz, secure aliases. */
#define BOARD "nucleo-n6"
static uint32_t n6_uart; /* set in uart_init (.bss is not zeroed here) */
static void uart_init(void) {
    n6_uart = 0x52001000u;
    REG(0x56028A5Cu) = 1u << 4; /* RCC_AHB4ENSR: GPIOE */
    REG(0x56028A6Cu) = 1u << 4; /* RCC_APB2ENSR: USART1 */
    REG(0x56021000u) = (REG(0x56021000u) & ~(0xFu << 10)) | (0xAu << 10); /* PE5/PE6 alternate */
    REG(0x56021020u) = (REG(0x56021020u) & ~(0xFFu << 20)) | (0x77u << 20); /* AF7 */
    uint32_t cfgr2 = REG(0x56028024u); /* PCLK2 = 64 MHz >> HPRE >> PPRE2 */
    uint32_t pclk = 64000000u >> (((cfgr2 >> 20) & 7u) + ((cfgr2 >> 4) & 7u));
    uint32_t brr = (pclk + 57600u) / 115200u;
    REG(n6_uart + 0x0Cu) = brr;
    REG(n6_uart + 0x00u) = (1u << 3) | (1u << 0); /* CR1: TE | UE */
    if (!(REG(n6_uart + 0x00u) & 1u)) { /* not reachable as secure: use the non-secure alias */
        n6_uart = 0x42001000u;
        REG(n6_uart + 0x0Cu) = brr;
        REG(n6_uart + 0x00u) = (1u << 3) | (1u << 0);
    }
}
static void uart_putc(char c) {
    for (uint32_t n = 400000; n && !(REG(n6_uart + 0x1Cu) & (1u << 7)); n--) { /* ISR.TXE */
    }
    REG(n6_uart + 0x28u) = (uint8_t)c; /* TDR */
}
#endif

static void uart_puts(const char *s) {
    while (*s) {
        uart_putc(*s++);
    }
}

int hello_main(void) {
    volatile struct Mailbox *mb = (volatile struct Mailbox *)(uintptr_t)MAILBOX;
    mb->nn_out[0] = 1;
    mb->nn_out[1] = 2;
    mb->nn_out[2] = 3;
    mb->nn_out[3] = 4;
    mb->nn_pass = 1;
    mb->nn_fail = 0;
    mb->nn_magic = NNOK;
    __asm volatile("dsb" ::: "memory");
    /* Mailbox first, serial second: the verdict never depends on the port. */
    uart_init();
    /* Let the line rest high before the first start bit, or the probe's
     * receiver frames the first characters wrong (seen on the LPC-LINK2). */
    for (volatile uint32_t i = 0; i < 200000u; i++) {
    }
    uart_puts("Cloudhil hello from " BOARD "\r\n");
    uart_puts("mailbox NNOK written, out=1 2 3 4, pass=1 fail=0\r\n");
    for (;;) {
        __asm volatile("wfi");
    }
}

void Reset_Handler(void) {
    /* VTOR: N6 vectors live at 0x34180400 (AXISRAM). F4/H7 trampoline already points at 0x08000000. */
#ifdef SET_VTOR
    *(volatile uint32_t *)0xE000ED08u = (uint32_t)SET_VTOR;
#else
    if (MAILBOX == 0x341C0000u) {
        *(volatile uint32_t *)0xE000ED08u = 0x34180400u;
    }
#endif
    /* FPU CP10/CP11 full access (required with -mfloat-abi=hard). */
    *(volatile uint32_t *)0xE000ED88u |= (0xFu << 20);
    __asm volatile("dsb\n isb");
    main();
    for (;;) {
    }
}
