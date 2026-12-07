# Bare-metal build against Gecko SDK headers and a few of its sources; no slc,
# no SDK initialisation. Run by ../../build-in-container.sh as:
# make GSDK=... BUILD=dir NAME=... PART=...
CC = arm-none-eabi-gcc
DEV = $(GSDK)/platform/Device/SiliconLabs/EFR32MG12P

SRCS = nvm_reader.c cube_escape_hatch.c \
       $(DEV)/Source/system_efr32mg12p.c \
       $(GSDK)/platform/bootloader/api/btl_interface.c \
       $(GSDK)/platform/emlib/src/em_cmu.c \
       $(GSDK)/platform/emlib/src/em_core.c \
       $(GSDK)/platform/emlib/src/em_emu.c \
       $(GSDK)/platform/emlib/src/em_gpio.c \
       $(GSDK)/platform/emlib/src/em_system.c \
       $(GSDK)/platform/emlib/src/em_usart.c

INC = -I. -I$(DEV)/Include \
      -I$(GSDK)/platform/CMSIS/Core/Include \
      -I$(GSDK)/platform/emlib/inc \
      -I$(GSDK)/platform/common/inc \
      -I$(GSDK)/platform/bootloader/api \
      -I$(GSDK)/platform/bootloader/config \
      -I$(GSDK)/platform/bootloader

CFLAGS = -mcpu=cortex-m4 -mthumb -mfpu=fpv4-sp-d16 -mfloat-abi=hard \
         -Os -g -std=c11 -Wall -Wextra -Wno-unused-parameter \
         -ffunction-sections -fdata-sections -fno-common \
         -D$(PART) -DNDEBUG $(INC)
LDFLAGS = -T link.ld -nostartfiles -Wl,--gc-sections -Wl,-Map=$(BUILD)/$(NAME).map \
          --specs=nano.specs -Wl,--entry=reset_handler -Wl,--defsym=__Vectors=vector_table

OBJS = $(addprefix $(BUILD)/,$(notdir $(SRCS:.c=.o)))
vpath %.c $(sort $(dir $(SRCS)))

$(BUILD)/$(NAME).out: $(OBJS) link.ld
	$(CC) $(CFLAGS) $(LDFLAGS) $(OBJS) -o $@

$(BUILD)/%.o: %.c
	$(CC) $(CFLAGS) -c $< -o $@
