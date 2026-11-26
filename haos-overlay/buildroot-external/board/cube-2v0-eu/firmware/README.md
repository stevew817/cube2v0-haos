# Rockchip firmware for Cube-2v0-EU

Firmware is fetched at build time into Buildroot’s download cache (`BR2_DL_DIR` / `/cache/dl`).

## ATF (BL31)

Downloaded with `BR2_PACKAGE_ROCKCHIP_BLOBS` from `rockchip-linux/rkbin`
(same commit as Home Assistant Green):

- `bin/rk33/rk322xh_bl31_v1.49.elf` → `bl31.elf`

## DDR TPL (ram_init.bin)

Matches `futurehome-cube2v0eu-boardsupport` (`DDR_BLOB ?= rk3328_ddr_933MHz_v1.16.bin`):

- JIT download via `ROCKCHIP_BLOBS_EXTRA_DOWNLOADS` in the overlaid
  [`package/rockchip-blobs/rockchip-blobs.mk`](../../../package/rockchip-blobs/rockchip-blobs.mk)
- URL: Armbian `rkbin` `rk33/rk3328_ddr_933MHz_v1.16.bin` at the pinned
  `CUBE2V0_DDR_TPL_ARMBIAN_REV`
- Installed as `ram_init.bin` for U-Boot (`ROCKCHIP_TPL=ram_init.bin`)

