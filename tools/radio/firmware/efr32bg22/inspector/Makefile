# Bare-metal build of the EFR32BG22 inspector against Gecko SDK headers and a
# few emlib sources; no slc, no SDK initialisation. Run by
# ../../build-in-container.sh as: make GSDK=... BUILD=dir NAME=...
GSDK ?= /opt/gecko_sdk_4.4.6
BUILD ?= build
NAME ?= cube-bg22-inspector
PART ?= EFR32BG22C224F512IM40

# SL_TRUSTZONE_SECURE: the core stays in the secure state it resets in, and
# every peripheral is reached through its secure alias, so SystemInit leaves
# the SMU and SAU alone.
CC = arm-none-eabi-gcc
DEV = $(GSDK)/platform/Device/SiliconLabs/EFR32BG22

SRCS = inspector.c \
       $(DEV)/Source/system_efr32bg22.c \
       $(GSDK)/platform/emlib/src/em_cmu.c \
       $(GSDK)/platform/emlib/src/em_gpio.c \
       $(GSDK)/platform/emlib/src/em_usart.c \
       $(GSDK)/platform/emlib/src/em_emu.c \
       $(GSDK)/platform/emlib/src/em_system.c \
       $(GSDK)/platform/emlib/src/em_core.c

INC = -I. -I$(BUILD) \
      -I$(DEV)/Include \
      -I$(GSDK)/platform/CMSIS/Core/Include \
      -I$(GSDK)/platform/emlib/inc \
      -I$(GSDK)/platform/common/inc \
      -I$(GSDK)/platform/bootloader/api \
      -I$(GSDK)/platform/bootloader

CFLAGS = -mcpu=cortex-m33 -mthumb -mfpu=fpv5-sp-d16 -mfloat-abi=hard \
         -Os -g -std=c11 -Wall -Wextra -Wno-unused-parameter \
         -ffunction-sections -fdata-sections -fno-common \
         -D$(PART) -DNDEBUG -DSL_TRUSTZONE_SECURE $(INC)
LDFLAGS = -T link.ld -nostartfiles -Wl,--gc-sections -Wl,-Map=$(BUILD)/$(NAME).map \
          --specs=nano.specs -Wl,--entry=reset_handler -Wl,--defsym=__Vectors=vector_table

OBJS = $(addprefix $(BUILD)/,$(notdir $(SRCS:.c=.o)))
vpath %.c $(sort $(dir $(SRCS)))

$(BUILD)/$(NAME).out: $(OBJS) link.ld
	$(CC) $(CFLAGS) $(LDFLAGS) $(OBJS) -o $@

$(BUILD)/%.o: %.c | $(BUILD)
	$(CC) $(CFLAGS) -c $< -o $@

$(BUILD):
	mkdir -p $@

.PHONY: clean
clean:
	rm -rf $(BUILD)
