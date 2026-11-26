################################################################################
#
# Rockchip loader binaries (Cube-2v0-EU overlay)
#
# Same as upstream HAOS rockchip-blobs, but the RK3328 DDR TPL (ram_init.bin)
# is taken from Armbian's rkbin — rk3328_ddr_933MHz_v1.16.bin — matching the
# futurehome-cube2v0eu-boardsupport Makefile, instead of rockchip-linux/rkbin's 333MHz blob.
#
################################################################################

ROCKCHIP_BLOBS_VERSION = $(call qstrip,$(BR2_PACKAGE_ROCKCHIP_BLOBS_VERSION))
ROCKCHIP_BLOBS_SOURCE = $(ROCKCHIP_BLOBS_VERSION).tar.gz
ROCKCHIP_BLOBS_SITE = https://github.com/rockchip-linux/rkbin/archive
ROCKCHIP_BLOBS_LICENSE = PROPRIETARY
ROCKCHIP_BLOBS_INSTALL_IMAGES = YES

CUBE2V0_DDR_TPL_ARMBIAN_REV = 7b17ce34c575e86c2bbd411a85274937ad819145
CUBE2V0_DDR_TPL_FILENAME = rk3328_ddr_933MHz_v1.16.bin
ROCKCHIP_BLOBS_EXTRA_DOWNLOADS = \
	https://raw.githubusercontent.com/armbian/rkbin/$(CUBE2V0_DDR_TPL_ARMBIAN_REV)/rk33/$(CUBE2V0_DDR_TPL_FILENAME)

define ROCKCHIP_BLOBS_INSTALL_IMAGES_CMDS
	$(INSTALL) -D -m 0644 $(@D)/$(BR2_PACKAGE_ROCKCHIP_BLOBS_ATF) \
		$(BINARIES_DIR)/bl31.elf
	$(INSTALL) -D -m 0644 $(ROCKCHIP_BLOBS_DL_DIR)/$(CUBE2V0_DDR_TPL_FILENAME) \
		$(BINARIES_DIR)/ram_init.bin
endef

$(eval $(generic-package))
