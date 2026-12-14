# hackios-riva

Experimental [HakiOS](https://github.com/oosexgang/hakios-xnu-kernel) (Apple XNU / Darwin) bring-up for **Xiaomi Redmi 5A (`riva`, Qualcomm MSM8917 / Snapdragon 425, 2 GB RAM)**.

## Target Hardware (`riva`)
- **SoC**: Qualcomm MSM8917 (`qcom,msm8917-qrd-sku5`, ARM64 Cortex-A53, 4 cores)
- **RAM**: ~1.87 GB (`0x80000000–0x849FFFFF`, `0x8D500000–0xFFFFFFFF`)
- **Display**: `ili9881c_ebbg_c3b_720p_video` (720×1280), `splash_region` at `0x90000000` (20 MB)
- **Bootloader**: LK (Android boot image header v0, `BASE=0x80000000`, `page=2048`, appended DTB)
- **UART**: `0x078B0000` (`msm_hsl_uart`), **eMMC**: `0x07824900`

## Milestones
- [x] Hardware recon & DTB dump from Redmi 5A
- [ ] **Stage 1**: Boot OpenDuet UEFI + `loader.efi` via `fastboot boot` (stripes + framebuffer console on screen)
- [ ] **Stage 2**: Add `riva` board package (`arch/arm64/boot/dts/riva/`) & build XNU kernel on GitHub Actions (`macos-latest`)
- [ ] **Stage 3**: Boot XNU + minimal Darwin userland within 2 GB RAM
