// SPDX-License-Identifier: MIT
//
// Read-only inspector firmware for the Cube-2v0-EU's EFR32BG22.
//
// It exists to learn what the stock firmware never reports: the part
// (DEVINFO), the bootloader (dump of 0x0-0x6000), the manufacturing tokens
// (user data page), and whether debug access is locked (the VSE's
// configuration status bits). See docs/ai/updating-to-bluetooth-HCI.md.
//
// It is deliberately bare-metal: no SDK initialisation runs, so nothing that
// depends on board values we do not know yet (HFXO, CTUNE, DC-DC) can hang it.
// It writes nothing to flash.
//
// Ways back into the bootloader, both needing nothing but this file:
//   - BGAPI system_reset(1) (20 01 01 01 01), as on the stock NCP;
//   - the escape hatch: the host holds a UART break (its TX low, so this
//     chip's PA06 low) across nRESET. reset_handler() checks PA06 before
//     anything else, even before RAM is initialised.
//
// Protocol: BGAPI framing at 115200 8N1, no flow control, on USART0
// (TX PA05, RX PA06). Commands it answers:
//   class 0x01 id 0x00  system_hello            -> u16 result 0
//   class 0x01 id 0x01  system_reset(u8 mode)   -> no response; mode 1 = bootloader
//   class 0xFF id 0x00  inspector_identify      -> u16 0, ASCII identity
//   class 0xFF id 0x01  inspector_peek(u32 addr, u8 len 1..128)
//                                               -> u16 0, len bytes
// At start it sends event class 0xFF id 0x00 with the same identity, and
// u32 RSTCAUSE (EMU->RSTCAUSE) appended after a NUL.
// A peek of an unmapped address faults; the fault handler resets the chip,
// so the host sees the boot event again instead of an answer.
//
// AI-assisted: written with Claude Code.

#include <stdbool.h>
#include <stdint.h>
#include <string.h>

#include "em_device.h"
#include "em_cmu.h"
#include "em_gpio.h"
#include "em_usart.h"
#include "application_properties.h"

#include "build_id.h"

#define HATCH_PORT        0u      // gpioPortA
#define HATCH_PIN         6u      // PA06: USART RX, driven by the host's UART0 TX
// The waits are loop iterations, not timer ticks: the DWT cycle counter does
// not count in the secure state when secure debug is disabled (a debug-locked
// chip), and a wait on it would never end. Each iteration reads GPIO->DIN,
// at least 2 core cycles; counting as if the core ran at 80 MHz, the most
// this chip runs at, makes every wait at least as long as named. At the
// 20 MHz reset clock they last several times longer: the hold is then about
// 0.5-1 s, so the host keeps the break for 3 s.
#define HATCH_LOOPS_PER_MS  40000u
#define HATCH_SETTLE_MS     2u
#define HATCH_HOLD_MS       50u

#define BOOTLOADER_RESET_CAUSE_ADDR   SRAM_BASE   // BootloaderResetCause_t
#define BOOTLOADER_RESET_REASON_BOOTLOAD 0x0202u
#define BOOTLOADER_RESET_SIGNATURE_VALID 0xF00Fu

#define IDENTITY "cube-bg22-inspector " BUILD_ID

// --------------------------------------------------------------------------
// Vector table, application properties, start-up
// --------------------------------------------------------------------------

extern uint32_t __stack_top, __data_load, __data_start, __data_end, __bss_start, __bss_end;
int main(void);
void reset_handler(void);
void fault_handler(void);

const ApplicationProperties_t sl_app_properties = {
  .magic = APPLICATION_PROPERTIES_MAGIC,
  .structVersion = APPLICATION_PROPERTIES_VERSION,
  .signatureType = APPLICATION_SIGNATURE_NONE,
  .signatureLocation = 0,
  .app = {
    .type = APPLICATION_TYPE_BLUETOOTH_APP,
    .version = 1,
    .capabilities = 0,
    .productId = { 'c', 'u', 'b', 'e', '-', 'b', 'g', '2', '2', '-', 'i', 'n', 's', 'p', 0, 0 },
  },
  .cert = 0,
  .longTokenSectionAddress = 0,
};

// 16 core vectors. Word 13 (reserved in ARMv8-M) points to the application
// properties, which the Gecko bootloader looks for. No interrupt is used.
__attribute__((section(".vectors"), used))
const void *const vector_table[16] = {
  &__stack_top,
  (void *)reset_handler,
  (void *)fault_handler,  // NMI
  (void *)fault_handler,  // HardFault
  (void *)fault_handler,  // MemManage
  (void *)fault_handler,  // BusFault
  (void *)fault_handler,  // UsageFault
  (void *)fault_handler,  // SecureFault
  0, 0, 0,
  (void *)fault_handler,  // SVC
  (void *)fault_handler,  // DebugMon
  &sl_app_properties,     // word 13
  (void *)fault_handler,  // PendSV
  (void *)fault_handler,  // SysTick
};

__attribute__((noreturn)) static void reboot_into_bootloader(void)
{
  volatile uint32_t *cause = (volatile uint32_t *)BOOTLOADER_RESET_CAUSE_ADDR;
  // BootloaderResetCause_t { uint16_t reason; uint16_t signature; }
  *cause = ((uint32_t)BOOTLOADER_RESET_SIGNATURE_VALID << 16) | BOOTLOADER_RESET_REASON_BOOTLOAD;
  __DSB();
  NVIC_SystemReset();
}

void fault_handler(void)
{
  NVIC_SystemReset();
}

static bool pa06_low(void)
{
  return ((GPIO->P[HATCH_PORT].DIN >> HATCH_PIN) & 1u) == 0u;
}

// Busy-wait about `ms` (see HATCH_LOOPS_PER_MS); always ends. With
// `while_low`, give up (false) as soon as PA06 reads high.
static bool hatch_wait(uint32_t ms, bool while_low)
{
  for (uint32_t n = ms * HATCH_LOOPS_PER_MS; n; n--) {
    bool low = pa06_low();  // volatile read: the loop is not optimised away
    if (while_low && !low) {
      return false;
    }
  }
  return true;
}

// Runs before RAM initialisation, on the stack only, touching nothing but the
// GPIO clock and PA06's mode, both put back afterwards.
static void escape_hatch_check(void)
{
  uint32_t clken0 = CMU->CLKEN0;
  uint32_t model = GPIO->P[HATCH_PORT].MODEL;
  uint32_t dout = GPIO->P[HATCH_PORT].DOUT;

  CMU->CLKEN0 = clken0 | CMU_CLKEN0_GPIO;

  GPIO->P[HATCH_PORT].DOUT = dout | (1u << HATCH_PIN);  // pull-up
  GPIO->P[HATCH_PORT].MODEL = (model & ~_GPIO_P_MODEL_MODE6_MASK)
                              | (_GPIO_P_MODEL_MODE6_INPUTPULL << _GPIO_P_MODEL_MODE6_SHIFT);
  hatch_wait(HATCH_SETTLE_MS, false);
  bool held = pa06_low() && hatch_wait(HATCH_HOLD_MS, true);

  GPIO->P[HATCH_PORT].MODEL = model;
  GPIO->P[HATCH_PORT].DOUT = dout;
  if (held) {
    reboot_into_bootloader();
  }
  CMU->CLKEN0 = clken0;
}

__attribute__((noreturn)) void reset_handler(void)
{
  escape_hatch_check();

  SCB->VTOR = (uint32_t)vector_table;
  // Let bus, memory and usage faults reach fault_handler (and reset) as
  // themselves rather than escalate; either way the chip resets.
  SCB->SHCSR |= SCB_SHCSR_BUSFAULTENA_Msk | SCB_SHCSR_MEMFAULTENA_Msk | SCB_SHCSR_USGFAULTENA_Msk;

  uint32_t *src = &__data_load;
  for (uint32_t *dst = &__data_start; dst < &__data_end; ) {
    *dst++ = *src++;
  }
  for (uint32_t *dst = &__bss_start; dst < &__bss_end; ) {
    *dst++ = 0;
  }
  SystemInit();
  main();
  NVIC_SystemReset();
  while (1) {
  }
}

// --------------------------------------------------------------------------
// UART and BGAPI framing
// --------------------------------------------------------------------------

static void uart_init(void)
{
  // HFRCODPLL at 19 MHz, tuned from DEVINFO, as SYSCLK. Whatever the
  // bootloader left behind, the baud rate is then computed from a known clock.
  CMU_ClockEnable(cmuClock_GPIO, true);
  CMU_ClockEnable(cmuClock_USART0, true);
  CMU_HFRCODPLLBandSet(cmuHFRCODPLLFreq_19M0Hz);
  CMU_ClockSelectSet(cmuClock_SYSCLK, cmuSelect_HFRCODPLL);

  GPIO_PinModeSet(gpioPortA, 5, gpioModePushPull, 1);  // TX, idle high
  GPIO_PinModeSet(gpioPortA, 6, gpioModeInputPull, 1); // RX

  USART_InitAsync_TypeDef init = USART_INITASYNC_DEFAULT;
  init.baudrate = 115200;
  USART_InitAsync(USART0, &init);

  GPIO->USARTROUTE[0].TXROUTE = (gpioPortA << _GPIO_USART_TXROUTE_PORT_SHIFT)
                                | (5u << _GPIO_USART_TXROUTE_PIN_SHIFT);
  GPIO->USARTROUTE[0].RXROUTE = (gpioPortA << _GPIO_USART_RXROUTE_PORT_SHIFT)
                                | (6u << _GPIO_USART_RXROUTE_PIN_SHIFT);
  GPIO->USARTROUTE[0].ROUTEEN = GPIO_USART_ROUTEEN_TXPEN | GPIO_USART_ROUTEEN_RXPEN;
}

static void uart_send(const uint8_t *data, size_t len)
{
  while (len--) {
    USART_Tx(USART0, *data++);
  }
}

static void uart_flush(void)
{
  while (!(USART0->STATUS & USART_STATUS_TXC)) {
  }
}

static uint8_t uart_recv(void)
{
  // Clear overrun and framing errors (a host break, for example) and keep
  // reading; the frame parser resynchronises on its own.
  while (!(USART0->STATUS & USART_STATUS_RXDATAV)) {
  }
  return (uint8_t)USART0->RXDATA;
}

static void bgapi_send(uint8_t type, uint8_t cls, uint8_t id,
                       const uint8_t *payload, uint16_t len)
{
  uint8_t hdr[4] = { (uint8_t)(type | ((len >> 8) & 7u)), (uint8_t)len, cls, id };
  uart_send(hdr, sizeof hdr);
  uart_send(payload, len);
}

static void respond(uint8_t cls, uint8_t id, uint16_t result, const uint8_t *data, uint16_t len)
{
  static uint8_t buf[2 + 128 + 64];
  buf[0] = (uint8_t)result;
  buf[1] = (uint8_t)(result >> 8);
  if (len) {
    memcpy(&buf[2], data, len);
  }
  bgapi_send(0x20, cls, id, buf, (uint16_t)(2 + len));
}

#define CLASS_SYSTEM     0x01u
#define CLASS_INSPECTOR  0xFFu
#define RESULT_INVALID_PARAM 0x0180u
#define RESULT_NOT_IMPLEMENTED 0x0183u

static void handle(uint8_t cls, uint8_t id, const uint8_t *p, uint16_t len)
{
  if (cls == CLASS_SYSTEM && id == 0x00) {
    respond(cls, id, 0, 0, 0);
  } else if (cls == CLASS_SYSTEM && id == 0x01) {
    uint8_t mode = len >= 1 ? p[0] : 0;
    uart_flush();
    if (mode == 1) {
      reboot_into_bootloader();
    }
    NVIC_SystemReset();
  } else if (cls == CLASS_INSPECTOR && id == 0x00) {
    respond(cls, id, 0, (const uint8_t *)IDENTITY, sizeof IDENTITY - 1);
  } else if (cls == CLASS_INSPECTOR && id == 0x01) {
    if (len != 5 || p[4] == 0 || p[4] > 128) {
      respond(cls, id, RESULT_INVALID_PARAM, 0, 0);
      return;
    }
    uint32_t addr = (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
    uint8_t n = p[4];
    uint8_t out[128];
    // Word reads where aligned: peripheral registers want 32-bit accesses.
    for (uint8_t i = 0; i < n; ) {
      uint32_t a = addr + i;
      if ((a & 3u) == 0 && n - i >= 4) {
        uint32_t w = *(volatile const uint32_t *)a;
        memcpy(&out[i], &w, 4);
        i += 4;
      } else {
        out[i] = *(volatile const uint8_t *)a;
        i += 1;
      }
    }
    respond(cls, id, 0, out, n);
  } else {
    respond(cls, id, RESULT_NOT_IMPLEMENTED, 0, 0);
  }
}

int main(void)
{
  uint32_t rstcause = EMU->RSTCAUSE;
  uart_init();
  CMU_ClockEnable(cmuClock_SYSCFG, true);  // for SYSCFG->ROOTDATA1 (VSE mailbox)

  uint8_t boot[sizeof IDENTITY + 4];
  memcpy(boot, IDENTITY, sizeof IDENTITY);  // includes the NUL
  memcpy(&boot[sizeof IDENTITY], &rstcause, 4);
  bgapi_send(0xA0, CLASS_INSPECTOR, 0x00, boot, sizeof boot);

  static uint8_t payload[2047];
  while (1) {
    uint8_t h0 = uart_recv();
    if (h0 & 0x80 || (h0 & 0x78) != 0x20) {
      continue;  // not a command header: resynchronise
    }
    uint8_t h1 = uart_recv();
    uint8_t cls = uart_recv();
    uint8_t id = uart_recv();
    uint16_t len = (uint16_t)(((h0 & 7u) << 8) | h1);
    for (uint16_t i = 0; i < len; i++) {
      payload[i] = uart_recv();
    }
    handle(cls, id, payload, len);
  }
}
