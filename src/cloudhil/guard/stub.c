/* Cloudhil privileged trampoline. MPU + unprivileged jump to user Reset_Handler.
 * Compiled on the VPS (arm-none-eabi-gcc). Never compiled on the Pi. */
#include <stdint.h>

#if defined(BOARD_F4)
/* CCM (0x10000000) is data-only on STM32F4: fetching there double-faults.
 * Keep the stub in SRAM3, below the mailbox at 0x2002FF00. */
#define STUB_BASE 0x2002F000u
#define USER_VTOR 0x08000000u
#define MPU_V7 1
#elif defined(BOARD_H7)
#define STUB_BASE 0x20000000u
#define USER_VTOR 0x08000000u
#define MPU_V7 1
#elif defined(BOARD_N6)
#define STUB_BASE 0x34000000u
#define USER_VTOR 0x34180400u
#define MPU_V8 1
#else
#error "BOARD_F4, BOARD_H7, or BOARD_N6"
#endif

#define STUB_SIZE 0x800u

#define SCB_CPACR (*(volatile uint32_t *)0xE000ED88u)
#define SCB_VTOR (*(volatile uint32_t *)0xE000ED08u)
#define SCB_SHCSR (*(volatile uint32_t *)0xE000ED24u)
#define SCB_CFSR (*(volatile uint32_t *)0xE000ED28u)
#define SCB_MMFAR (*(volatile uint32_t *)0xE000ED34u)
#define MPU_CTRL (*(volatile uint32_t *)0xE000ED94u)
#define MPU_RNR (*(volatile uint32_t *)0xE000ED98u)
#define MPU_RBAR (*(volatile uint32_t *)0xE000ED9Cu)
#define MPU_RASR (*(volatile uint32_t *)0xE000EDA0u)
#define MPU_RLAR (*(volatile uint32_t *)0xE000EDA0u)
#define MPU_MAIR0 (*(volatile uint32_t *)0xE000EDC0u)

#if defined(BOARD_H7)
/* Run options: one word right after the eight vectors (a reserved slot of the table), zero
 * in this image. The bench writes it after it has loaded the image and before the core runs.
 * Bit 0: start the user code with the instruction and data caches on. Unprivileged code
 * cannot do that itself: the cache registers sit in the system control space, where its
 * writes are skipped (measured on 2026-12-09: CCR read 0 before and after, same timing). */
#define RUN_OPTS (*(volatile uint32_t *)(STUB_BASE + 0x20u))
#define OPT_CACHES 1u
#define SCB_CCR (*(volatile uint32_t *)0xE000ED14u)
#define SCB_CCSIDR (*(volatile uint32_t *)0xE000ED80u)
#define SCB_CSSELR (*(volatile uint32_t *)0xE000ED84u)
#define SCB_ICIALLU (*(volatile uint32_t *)0xE000EF50u)
#define SCB_DCISW (*(volatile uint32_t *)0xE000EF60u)
#endif

void Reset_Handler(void);
void HardFault_Handler(void);
void MemManage_Handler(void);
void memmanage_c(uint32_t *frame);

__attribute__((section(".vectors"), used))
const uint32_t vectors[] = {
    STUB_BASE + STUB_SIZE,
    (uint32_t)Reset_Handler,
    (uint32_t)HardFault_Handler,
    (uint32_t)HardFault_Handler,
    (uint32_t)MemManage_Handler,
    (uint32_t)HardFault_Handler,
    (uint32_t)HardFault_Handler,
    0,
#if defined(BOARD_H7)
    0, /* RUN_OPTS: read through its address, never through this array */
#endif
};

static void lock_spin(void) {
    for (;;) {
        __asm volatile("wfi");
    }
}

#if defined(MPU_V7)
static void mpu_v7(uint32_t idx, uint32_t base, uint32_t size_log2, uint32_t ap, uint32_t xn) {
    uint32_t rasr = (xn ? (1u << 28) : 0) | (ap << 24) | ((size_log2 - 1u) << 1) | 1u;
    if (!xn) {
        /* Fetching from Strongly-ordered memory faults. The stub is AP=2
         * (privileged only) and used to overlap a cacheable region, so it
         * must stay Normal or the handler double-faults before main. */
        rasr |= (1u << 17) | (1u << 16); /* C | B */
    }
    MPU_RNR = idx;
    MPU_RBAR = base;
    MPU_RASR = rasr;
}

static void setup_mpu(void) {
    MPU_CTRL = 0;
#if defined(BOARD_F4)
    mpu_v7(0, 0x08000000u, 21, 3, 0); /* 2 MiB flash, unpriv RWX */
    mpu_v7(1, 0x20000000u, 18, 3, 1); /* 256 KiB SRAM */
    mpu_v7(2, 0x10000000u, 16, 3, 0); /* 64 KiB CCM (stub executes here) */
    mpu_v7(3, 0x40000000u, 29, 3, 1); /* periph 512 MiB, unpriv RW */
    mpu_v7(4, 0x40023C00u, 10, 0, 1); /* FLASH regs 1 KiB deny */
    mpu_v7(5, 0x40026000u, 13, 0, 1); /* DMA1/2 8 KiB deny */
    mpu_v7(6, 0x42478000u, 15, 0, 1); /* FLASH bit-band 32 KiB deny */
    mpu_v7(7, STUB_BASE, 11, 2, 0);   /* stub 2 KiB priv-RW unpriv-RO */
#elif defined(BOARD_H7)
    mpu_v7(0, 0x08000000u, 20, 3, 0); /* 1 MiB flash */
    mpu_v7(1, 0x20000000u, 17, 3, 0); /* 128 KiB DTCM (stub executes here) */
    mpu_v7(2, 0x24000000u, 17, 3, 1); /* 128 KiB AXI (H72x/H73x) */
    if (RUN_OPTS & OPT_CACHES) {
        /* The data cache serves Normal memory only, and a never-execute region is
         * Strongly-ordered above. With the caches asked for, AXI SRAM is Normal,
         * write-back and write-allocate (TEX=001 C=1 B=1), still never executable. */
        MPU_RNR = 2;
        MPU_RASR |= (1u << 19) | (1u << 17) | (1u << 16);
    }
    mpu_v7(3, 0x00000000u, 16, 3, 0); /* 64 KiB ITCM */
    mpu_v7(4, 0x40000000u, 29, 3, 1); /* periph */
    mpu_v7(5, 0x52000000u, 14, 0, 1); /* MDMA+FLASH 16 KiB deny */
    mpu_v7(6, 0x40020000u, 12, 0, 1); /* DMA1/2 4 KiB deny */
    mpu_v7(7, STUB_BASE, 11, 2, 0);
#endif
    __asm volatile("dsb");
    MPU_CTRL = 5u; /* ENABLE | PRIVDEFENA */
    __asm volatile("dsb\n isb");
}
#endif

#if defined(BOARD_H7)
/* Same order as CMSIS SCB_EnableICache then SCB_EnableDCache: invalidate, then enable. */
static void caches_on(void) {
    __asm volatile("dsb\n isb");
    SCB_ICIALLU = 0;
    __asm volatile("dsb\n isb");
    SCB_CCR |= 1u << 17; /* IC */
    __asm volatile("dsb\n isb");
    SCB_CSSELR = 0; /* level 1, data cache */
    __asm volatile("dsb");
    uint32_t id = SCB_CCSIDR;
    uint32_t sets = (id >> 13) & 0x7FFFu;
    do {
        uint32_t ways = (id >> 3) & 0x3FFu;
        do {
            SCB_DCISW = ((sets << 5) & 0x3FE0u) | (ways << 30);
        } while (ways-- != 0u);
    } while (sets-- != 0u);
    __asm volatile("dsb");
    SCB_CCR |= 1u << 16; /* DC */
    __asm volatile("dsb\n isb");
}
#endif

#if defined(MPU_V8) && !defined(BOARD_N6)
static void mpu_v8(uint32_t idx, uint32_t base, uint32_t limit, uint32_t ap, uint32_t xn, uint32_t attr) {
    MPU_RNR = idx;
    MPU_RBAR = (base & ~0x1Fu) | ((ap & 3u) << 1) | (xn & 1u);
    MPU_RLAR = (limit & ~0x1Fu) | ((attr & 7u) << 1) | 1u;
}

static void setup_mpu(void) {
    MPU_CTRL = 0;
    MPU_MAIR0 = 0x00FFu;
    mpu_v8(0, 0x34000000u, 0x342FFFE0u, 1, 0, 0);
    mpu_v8(1, STUB_BASE, STUB_BASE + STUB_SIZE - 32u, 2, 0, 0);
    __asm volatile("dsb");
    MPU_CTRL = 5u;
    __asm volatile("dsb\n isb");
}
#endif

static int pc_readable(uint32_t pc) {
    pc &= ~1u;
    if (pc >= STUB_BASE && pc + 4u <= STUB_BASE + STUB_SIZE) {
        return 1;
    }
#if defined(BOARD_N6)
    return pc >= 0x34000000u && pc < 0x34300000u;
#elif defined(BOARD_H7)
    return (pc >= 0x08000000u && pc < 0x08100000u) || (pc >= 0x20000000u && pc < 0x20020000u) ||
           (pc >= 0x24000000u && pc < 0x24020000u) || (pc < 0x00010000u);
#else
    return (pc >= 0x08000000u && pc < 0x08200000u) || (pc >= 0x10000000u && pc < 0x10010000u) ||
           (pc >= 0x20000000u && pc < 0x20050000u);
#endif
}

void memmanage_c(uint32_t *frame) {
    /* Skip the faulting insn: PPB (VTOR/CPACR) and denied FLASH/BSEC/DMA
     * become no-ops. The write never completes. HIL continues. */
    uint32_t cfsr = SCB_CFSR;
    uint32_t pc = frame[6];
    uint32_t addr = pc & ~1u;
    if (!pc_readable(addr)) {
        SCB_CFSR = cfsr;
        lock_spin();
        return;
    }
    uint16_t h = *(const uint16_t *)addr;
    frame[6] = pc + (((h & 0xF800u) >= 0xE800u) ? 4u : 2u);
    SCB_CFSR = cfsr;
    (void)SCB_MMFAR;
}

__attribute__((naked)) void MemManage_Handler(void) {
    __asm volatile(
        "tst lr, #4\n"
        "ite eq\n"
        "mrseq r0, msp\n"
        "mrsne r0, psp\n"
        "push {lr}\n"
        "bl memmanage_c\n"
        "pop {pc}\n");
}

__attribute__((naked)) void HardFault_Handler(void) {
    __asm volatile(
        "tst lr, #4\n"
        "ite eq\n"
        "mrseq r0, msp\n"
        "mrsne r0, psp\n"
        "push {lr}\n"
        "bl memmanage_c\n"
        "pop {pc}\n");
}

void Reset_Handler(void) {
    SCB_SHCSR |= (1u << 16) | (1u << 17) | (1u << 18);
    SCB_CPACR |= (0xFu << 20);
    SCB_VTOR = STUB_BASE;
#if defined(BOARD_N6)
    /* nPRIV + our vectors. BSEC is secure-privileged on N6; MPU v8 left off
     * so AXISRAM TinyML still runs. DWT watchpoints cover OTPCR. */
#else
    setup_mpu();
#endif
#if defined(BOARD_H7)
    if (RUN_OPTS & OPT_CACHES) {
        caches_on();
    }
#endif
    uint32_t sp = *(volatile uint32_t *)USER_VTOR;
    uint32_t pc = *(volatile uint32_t *)(USER_VTOR + 4u);
    __asm volatile("msr msp, %0" ::"r"(sp) : "memory");
    {
        uint32_t control = 1u; /* nPRIV, MSP */
        __asm volatile("msr control, %0\n isb" ::"r"(control) : "memory");
    }
    __asm volatile("bx %0" ::"r"(pc) : "memory");
    lock_spin();
}
