/* One 1024-point FFT and one 64-tap FIR, the same C in every build. Timed on the board in CPU cycles.
 * Startup, vectors and mailbox come from hello.h: the hello.c of Cloudhil, with its main() renamed hello_main().
 * out[0] FFT cycles, out[1] FIR cycles with 0.5f in the loop, out[2] the same FIR with 0.5 in its place,
 * out[3] check: peak bin of the FFT in the low half, FIR agreement in the high half. */
#include "hello.h"
#define N 1024
typedef struct { float re, im; } cpx;
static cpx a[N], w[N / 2];
static float in[256 + 64], h[64], o1[256], o2[256];

static uint32_t now(void) {
#if MAILBOX == 0x2003FF00u || MAILBOX == 0x341C0000u
    return REG(0xE0001004u); /* DWT CYCCNT */
#else
    return REG(0x40000024u); /* TIM2, one tick per CPU cycle */
#endif
}

static void timer(void) {
#if MAILBOX == 0x2003FF00u || MAILBOX == 0x341C0000u
    REG(0xE000EDFCu) |= 1u << 24;
    REG(0xE0001000u) |= 1u;
#else
#if MAILBOX == 0x2002FF00u
    REG(0x40023840u) |= 1u;
#else
    REG(0x580244E8u) |= 1u;
#endif
    (void)REG(0x40000000u);
    REG(0x40000028u) = 0;
    REG(0x4000002Cu) = 0xFFFFFFFFu;
    REG(0x40000014u) = 1;
    REG(0x40000000u) = 1;
#endif
}

__attribute__((noipa)) static void fft(cpx *x) {
    for (uint32_t i = 1, j = 0; i < N; i++) {
        uint32_t bit = N >> 1;
        for (; j & bit; bit >>= 1) j ^= bit;
        j ^= bit;
        if (i < j) { cpx t = x[i]; x[i] = x[j]; x[j] = t; }
    }
    for (uint32_t len = 2; len <= N; len <<= 1) {
        uint32_t half = len / 2, step = N / len;
        for (uint32_t i = 0; i < N; i += len)
            for (uint32_t k = 0; k < half; k++) {
                cpx u = x[i + k], v = x[i + k + half], t = w[k * step];
                float re = v.re * t.re - v.im * t.im, im = v.re * t.im + v.im * t.re;
                x[i + k].re = u.re + re; x[i + k].im = u.im + im;
                x[i + k + half].re = u.re - re; x[i + k + half].im = u.im - im;
            }
    }
}

__attribute__((noipa)) static void fir(float *y) {
    for (int n = 0; n < 256; n++) {
        float s = 0.0f;
        for (int k = 0; k < 64; k++) s += h[k] * in[n + k] * 0.5f;
        y[n] = s;
    }
}

/* The usual slip: 0.5 is a double, so the product and the sum are computed in double. */
__attribute__((noipa)) static void fir_double_constant(float *y) {
    for (int n = 0; n < 256; n++) {
        float s = 0.0f;
        for (int k = 0; k < 64; k++) s += h[k] * in[n + k] * 0.5;
        y[n] = s;
    }
}

int main(void) {
    volatile struct Mailbox *mb = (volatile struct Mailbox *)(uintptr_t)MAILBOX;
    mb->nn_magic = 0;
    timer();
    /* e^(-2 pi i k / N) by repeated rotation: no library call, the same table in every build */
    double c = 1.0, s = 0.0;
    const double cd = 0.99998117528260110909, sd = -0.00613588464915447527;
    for (int k = 0; k < N / 2; k++) {
        w[k].re = (float)c; w[k].im = (float)s;
        double t = c * cd - s * sd; s = c * sd + s * cd; c = t;
    }
    for (int i = 0; i < N; i++) { int p = (i * 37) & (N - 1); a[i].re = p < N / 2 ? w[p].re : -w[p - N / 2].re; a[i].im = 0.0f; }
    for (int i = 0; i < 320; i++) in[i] = (float)((i * 7) & 31) - 15.0f;
    for (int k = 0; k < 64; k++) h[k] = (float)(k < 32 ? k + 1 : 64 - k) * 0.0009765625f;
    uint32_t t0 = now(); fft(a);
    uint32_t t1 = now(); fir(o1);
    uint32_t t2 = now(); fir_double_constant(o2);
    uint32_t t3 = now();
    uint32_t peak = 0, same = 1; float best = 0.0f;
    for (uint32_t i = 0; i < N / 2; i++) { float m = a[i].re * a[i].re + a[i].im * a[i].im; if (m > best) { best = m; peak = i; } }
    for (int i = 0; i < 256; i++) { float d = o1[i] - o2[i]; if (d > 0.001f || d < -0.001f) same = 0; }
    mb->nn_out[0] = t1 - t0; mb->nn_out[1] = t2 - t1; mb->nn_out[2] = t3 - t2; mb->nn_out[3] = (same << 16) | peak;
    mb->nn_pass = peak == 37 && same; mb->nn_fail = !mb->nn_pass;
    __asm volatile("dsb");
    mb->nn_magic = NNOK;
    for (;;) __asm volatile("wfi");
}
