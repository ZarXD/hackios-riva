# Xiaomi Redmi 5A (`riva`)

- SoC: Qualcomm MSM8917 (Snapdragon 425, 4× Cortex-A53, GICv2)
- RAM: 2 GB (`0x80000000–0x849FFFFF`, `0x8D500000–0xFFFFFFFF`)
- Display: 720×1280 (`ili9881c_ebbg_c3b_720p_video`), continuous splash framebuffer at `0x90000000`
- Stage 1 verified: OpenDuet UEFI + HakiOS `loader.efi` booted via `fastboot boot` (header v0, `BASE=0x80000000`, `page=2048`).
