/* EFR32BG22 inspector: application at 0x6000, after the 24 kB Gecko
 * bootloader (Gecko SDK btl_interface.h, SDID 205). Every BG22 has 32 kB of
 * RAM and at least 352 kB of flash. The first 16 bytes of RAM are left alone:
 * the Gecko bootloader's reset cause lives at 0x20000000. */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x00006000, LENGTH = 0x00052000
  RAM   (rwx) : ORIGIN = 0x20000010, LENGTH = 0x00007FF0
}

__stack_top = 0x20008000;

SECTIONS
{
  .text :
  {
    KEEP(*(.vectors))
    *(.text*)
    *(.rodata*)
    . = ALIGN(4);
  } > FLASH

  .ARM.exidx : { *(.ARM.exidx*) } > FLASH

  __data_load = LOADADDR(.data);
  .data :
  {
    . = ALIGN(4);
    __data_start = .;
    *(.data*)
    . = ALIGN(4);
    __data_end = .;
  } > RAM AT > FLASH

  .bss (NOLOAD) :
  {
    . = ALIGN(4);
    __bss_start = .;
    *(.bss*)
    *(COMMON)
    . = ALIGN(4);
    __bss_end = .;
  } > RAM

  /* Keep at least 4 kB for the stack. */
  ASSERT(__bss_end + 0x1000 <= __stack_top, "RAM overflow")
}
