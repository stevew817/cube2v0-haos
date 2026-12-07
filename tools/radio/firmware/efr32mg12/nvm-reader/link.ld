/* EFR32MG12P432F1024: the application starts at 0; the bootloader has its own
 * flash region. The image must stay far below the NVM3 area at 0xF7000, so
 * FLASH is only 16 kB. The first 16 bytes of RAM are left alone: the Gecko
 * bootloader's reset cause is at 0x20000000. */
MEMORY
{
  FLASH (rx)  : ORIGIN = 0x00000000, LENGTH = 0x00004000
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

  ASSERT(__bss_end + 0x1000 <= __stack_top, "RAM overflow")
}
