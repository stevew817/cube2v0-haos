// SPDX-License-Identifier: MIT
//
// NVM reader for the Cube-2v0-EU's EFR32MG12.
//
// The stock firmware has no command that reads its NVM3 area, which holds the
// Zigbee network. A GBL flash erases only the pages it writes, so this small
// image can replace the stock application and still find that area intact.
// `cube_radio.py nvm-backup efr32mg12` flashes it, reads the area, and leaves
// it running until another firmware is flashed.
//
// It is bare metal: no SDK initialisation, no HFXO, no DC-DC, no interrupts.
// It has no code that writes or erases flash, and it reads nothing outside
// the NVM3 area.
//
// Ways back into the bootloader:
//   - Futurehome command 0x0006, as on the stock firmware;
//   - the PA4 escape hatch, checked before the UART is touched.
//
// Protocol: Futurehome AA frames at 115200 8N1, no flow control, on USART0
// (TX PA0, RX PA1). See docs/ai/original-radio-fw.md, "Frame format".
//   0x0000 ping     -> 04 (ready), like the stock firmware
//   0x0002 version  -> "cube", 01, 00. The stock version is bytes 3-5.
//   0x0006          -> 00, then reboot into the bootloader
//   0x1F00 read(u32 address, u8 length 1-128; little-endian)
//                   -> 00, the address, the data; or 01 if out of range
//
// AI-assisted: written with Claude Code.

#include <stdbool.h>
#include <stddef.h>
#include <stdint.h>
#include <string.h>

#include "em_device.h"
#include "em_cmu.h"
#include "em_gpio.h"
#include "em_usart.h"
#include "btl_interface.h"
#include "application_properties.h"

#include "cube_escape_hatch.h"

#define NVM_START   0x000F7000u
#define NVM_END     0x00100000u
#define READ_MAX    128u

#define KIND_REQUEST   0x20u
#define KIND_RESPONSE  0x40u
#define SIG_PING       0x0000u
#define SIG_VERSION    0x0002u
#define SIG_BOOTLOADER 0x0006u
#define SIG_READ       0x1F00u

// Longest gap between two bytes of one frame, in polling loops: at least
// 20 ms at 19 MHz. After that a half-received frame is dropped, so noise that
// looks like a frame start can't swallow later requests.
#define BYTE_TIMEOUT_LOOPS 100000u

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
    .type = APPLICATION_TYPE_MCU,
    .version = 1,
    .capabilities = 0,
    .productId = { 'c', 'u', 'b', 'e', '-', 'n', 'v', 'm', '-', 'r', 'e', 'a', 'd', 'e', 'r', 0 },
  },
  .cert = 0,
  .longTokenSectionAddress = 0,
};

// The 16 core vectors. Word 13 points to the application properties, which
// the Gecko bootloader looks for. No interrupt is used.
__attribute__((section(".vectors"), used))
const void *const vector_table[16] = {
  &__stack_top,
  (void *)reset_handler,
  (void *)fault_handler,  // NMI
  (void *)fault_handler,  // HardFault
  (void *)fault_handler,  // MemManage
  (void *)fault_handler,  // BusFault
  (void *)fault_handler,  // UsageFault
  0, 0, 0, 0,
  (void *)fault_handler,  // SVC
  (void *)fault_handler,  // DebugMon
  &sl_app_properties,     // word 13
  (void *)fault_handler,  // PendSV
  (void *)fault_handler,  // SysTick
};

void fault_handler(void)
{
  NVIC_SystemReset();
}

__attribute__((noreturn)) void reset_handler(void)
{
  // The hatch needs SystemCoreClock, which lives in .data.
  uint32_t *src = &__data_load;
  for (uint32_t *dst = &__data_start; dst < &__data_end; ) {
    *dst++ = *src++;
  }
  for (uint32_t *dst = &__bss_start; dst < &__bss_end; ) {
    *dst++ = 0;
  }
  SystemInit();
  SCB->VTOR = (uint32_t)vector_table;
  cube_escape_hatch_check();
  main();
  NVIC_SystemReset();
  while (1) {
  }
}

static void uart_init(void)
{
  // HFRCO at 19 MHz with its factory calibration. It is the reset clock;
  // setting it again makes the baud rate independent of the bootloader.
  CMU_HFRCOBandSet(cmuHFRCOFreq_19M0Hz);
  CMU_ClockSelectSet(cmuClock_HF, cmuSelect_HFRCO);
  CMU_ClockEnable(cmuClock_HFPER, true);
  CMU_ClockEnable(cmuClock_GPIO, true);
  CMU_ClockEnable(cmuClock_USART0, true);

  GPIO_PinModeSet(gpioPortA, 0, gpioModePushPull, 1);   // TX, idle high
  GPIO_PinModeSet(gpioPortA, 1, gpioModeInputPull, 1);  // RX

  USART_InitAsync_TypeDef init = USART_INITASYNC_DEFAULT;
  init.baudrate = 115200;
  USART_InitAsync(USART0, &init);
  USART0->ROUTELOC0 = USART_ROUTELOC0_TXLOC_LOC0 | USART_ROUTELOC0_RXLOC_LOC0;
  USART0->ROUTEPEN = USART_ROUTEPEN_TXPEN | USART_ROUTEPEN_RXPEN;
}

// Next received byte. With `timeout`, give up after BYTE_TIMEOUT_LOOPS.
static bool uart_recv(uint8_t *byte, bool timeout)
{
  uint32_t left = BYTE_TIMEOUT_LOOPS;
  while (!(USART0->STATUS & USART_STATUS_RXDATAV)) {
    if (timeout && --left == 0) {
      return false;
    }
  }
  *byte = (uint8_t)USART0->RXDATA;
  return true;
}

static void respond(uint16_t sig, const uint8_t *payload, uint8_t len)
{
  uint8_t hdr[4] = { 0xAA, len, (uint8_t)(KIND_RESPONSE | (sig >> 8)), (uint8_t)sig };
  uint8_t sum = 0;
  for (size_t i = 0; i < sizeof hdr; i++) {
    sum += hdr[i];
    USART_Tx(USART0, hdr[i]);
  }
  for (size_t i = 0; i < len; i++) {
    sum += payload[i];
    USART_Tx(USART0, payload[i]);
  }
  USART_Tx(USART0, (uint8_t)-sum);
  while (!(USART0->STATUS & USART_STATUS_TXC)) {
  }
}

static void handle_read(const uint8_t *p, uint8_t len)
{
  uint8_t out[5 + READ_MAX] = { 1 };
  uint32_t addr = 0;
  uint32_t n = 0;
  if (len == 5) {
    memcpy(&addr, p, 4);
    n = p[4];
  }
  if (n == 0 || n > READ_MAX || addr < NVM_START || addr > NVM_END - n) {
    respond(SIG_READ, out, 1);
    return;
  }
  out[0] = 0;
  memcpy(&out[1], &addr, 4);
  memcpy(&out[5], (const void *)addr, n);
  respond(SIG_READ, out, (uint8_t)(5 + n));
}

int main(void)
{
  static const uint8_t ready[] = { 0x04 };
  static const uint8_t ok[] = { 0x00 };
  static const uint8_t version[] = { 'c', 'u', 'b', 'e', 1, 0 };
  static uint8_t f[5 + 255];

  uart_init();
  while (1) {
    if (!uart_recv(&f[0], false) || f[0] != 0xAA || !uart_recv(&f[1], true)) {
      continue;
    }
    size_t size = 5u + f[1];
    uint8_t sum = (uint8_t)(f[0] + f[1]);
    size_t i = 2;
    while (i < size && uart_recv(&f[i], true)) {
      sum += f[i++];
    }
    if (i < size || sum != 0 || (f[2] & 0xE0u) != KIND_REQUEST) {
      continue;
    }
    switch (((f[2] & 0x1Fu) << 8) | f[3]) {
      case SIG_PING:
        respond(SIG_PING, ready, sizeof ready);
        break;
      case SIG_VERSION:
        respond(SIG_VERSION, version, sizeof version);
        break;
      case SIG_BOOTLOADER:
        respond(SIG_BOOTLOADER, ok, sizeof ok);
        bootloader_rebootAndInstall();
        break;
      case SIG_READ:
        handle_read(&f[4], f[1]);
        break;
      default:
        break;
    }
  }
}
