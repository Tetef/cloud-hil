#include <stdint.h>
#ifndef MAILBOX
#define MAILBOX 0x2002FF00
#endif
#define REG(a) (*(volatile uint32_t *)(a))
#define RCC_AHB1ENR REG(0x40023830u)
#define RCC_APB1ENR REG(0x40023840u)
#define CRC_DR  REG(0x40023000u)
#define CRC_CR  REG(0x40023008u)
#define TIM2_CR1 REG(0x40000000u)
#define TIM2_CNT REG(0x40000024u)
#define TIM2_PSC REG(0x40000028u)
#define TIM2_EGR REG(0x40000014u)
#define GPIOD_MODER REG(0x40020C00u)
#define GPIOD_AFRH  REG(0x40020C24u)
#define U3_SR  REG(0x40004800u)
#define U3_DR  REG(0x40004804u)
#define U3_BRR REG(0x40004808u)
#define U3_CR1 REG(0x4000480Cu)

typedef struct { uint32_t out[4], pass, fail, magic; } mbox_t;
#define MB ((volatile mbox_t *)MAILBOX)

static uint8_t buf[4096];

static void putc_(char c){ while(!(U3_SR & 0x80)); U3_DR = c; }
static void puts_(const char *s){ while(*s) putc_(*s++); }
static void puthex(uint32_t v){ for(int i=28;i>=0;i-=4){ int d=(v>>i)&15; putc_(d<10?'0'+d:'a'+d-10);} }
static void putdec(uint32_t v){ char t[11]; int n=0; do{t[n++]='0'+v%10;v/=10;}while(v); while(n) putc_(t[--n]); }

static uint32_t rbit(uint32_t x){ __asm volatile("rbit %0,%1":"=r"(x):"r"(x)); return x; }

static uint32_t crc_hw(const uint8_t *p, uint32_t n){
  CRC_CR = 1;                         /* reset to 0xFFFFFFFF */
  const uint32_t *w = (const uint32_t *)p;
  for (uint32_t i = 0; i < n/4; i++) CRC_DR = rbit(w[i]);
  return rbit(CRC_DR) ^ 0xFFFFFFFFu;
}
static uint32_t crc_sw(const uint8_t *p, uint32_t n){
  uint32_t c = 0xFFFFFFFFu;
  for (uint32_t i = 0; i < n; i++){
    c ^= p[i];
    for (int k = 0; k < 8; k++) c = (c >> 1) ^ (0xEDB88320u & -(c & 1));
  }
  return ~c;
}

void main(void){
  RCC_AHB1ENR |= (1u<<3) | (1u<<12);  /* GPIOD, CRC */
  RCC_APB1ENR |= (1u<<18) | 1u;       /* USART3, TIM2 */
  GPIOD_MODER = (GPIOD_MODER & ~(3u<<16)) | (2u<<16);
  GPIOD_AFRH  = (GPIOD_AFRH & ~0xFu) | 7u;
  U3_BRR = 139; U3_CR1 = (1u<<13)|(1u<<3);
  puts_("crc start\r\n");
  for (uint32_t i = 0; i < 4096; i++) buf[i] = (uint8_t)(i*31+7);

  TIM2_PSC = 0; TIM2_EGR = 1; TIM2_CR1 = 1;
  uint32_t t0 = TIM2_CNT;
  uint32_t h = crc_hw(buf, 4096);
  uint32_t th = TIM2_CNT - t0;
  t0 = TIM2_CNT;
  uint32_t s = crc_sw(buf, 4096);
  uint32_t ts = TIM2_CNT - t0;

  puts_("hw crc=0x"); puthex(h); puts_(" cycles="); putdec(th); puts_("\r\n");
  puts_("sw crc=0x"); puthex(s); puts_(" cycles="); putdec(ts); puts_("\r\n");
  MB->out[0]=th; MB->out[1]=ts; MB->out[2]=h; MB->out[3]=s;
  int ok = (h == 0x5d1c4ee3u && s == h);
  MB->pass = ok; MB->fail = !ok; MB->magic = 0x4E4E4F4Bu;
  for(;;);
}
extern uint32_t _estack;
void Reset_Handler(void){ main(); }
__attribute__((section(".isr_vector"),used)) const void *vectors[] = { &_estack, Reset_Handler };
