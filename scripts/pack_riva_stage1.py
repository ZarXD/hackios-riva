#!/usr/bin/env python3
"""Pack Stage 1 boot images for Xiaomi Redmi 5A (riva, MSM8917, 2GB RAM).

Uses HakiOS OpenCore's OpenDuet UEFI shim + Android boot image header v0
with MSM8917 LK base address (0x80000000, page 2048) and appended riva.dtb.
"""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--hakios', required=True, type=Path, help='Path to hakios-xnu-kernel checkout')
    ap.add_argument('--dtb', required=True, type=Path, help='Path to riva.dtb')
    ap.add_argument('--loader', type=Path, help='Optional path to built loader.efi')
    ap.add_argument('--out', required=True, type=Path, help='Output directory')
    ap.add_argument('--fb-base', type=lambda s: int(s, 0), default=0x90000000)
    ap.add_argument('--width', type=int, default=720)
    ap.add_argument('--height', type=int, default=1280)
    ap.add_argument('--stride', type=int, default=720)
    ap.add_argument('--payload-base', type=lambda s: int(s, 0), default=0xF0000000)
    args = ap.parse_args()

    oc_dir = args.hakios / 'boot' / 'opencore'
    sys.path.insert(0, str(oc_dir))

    from Library import OcBootImageLib, OcDuetLib  # type: ignore

    # Critical for MSM8917 LK (header v0): RAM starts at 0x80000000, not 0x10000000.
    OcBootImageLib.BASE = 0x80000000

    args.out.mkdir(parents=True, exist_ok=True)
    duet_bin = args.out / 'OpenDuet.bin'
    OcDuetLib.build(duet_bin)
    duet = duet_bin.read_bytes()
    print(f'Built OpenDuet.bin: {len(duet)} bytes')

    dtb = args.dtb.read_bytes()
    fb = (args.fb_base, args.width, args.height, args.stride)
    print(f'Target: riva (MSM8917) BASE=0x80000000 fb={hex(fb[0])} {fb[1]}x{fb[2]} stride={fb[3]} dtb={len(dtb)}B')

    # 1. OpenDuet-only smoke test image (verifies LK -> OpenDuet -> MMU -> Framebuffer)
    img_only = OcDuetLib.boot_image(
        duet=duet,
        payload=b'',
        dtb=dtb,
        fb=fb,
        header_version=0,
        payload_base=args.payload_base,
        page=2048,
    )
    only_path = args.out / 'riva-openduet-only.img'
    only_path.write_bytes(img_only)
    print(f'Wrote {only_path}: {len(img_only)} bytes')

    # 2. OpenDuet + loader.efi image (verifies UEFI -> PE32+ loader.efi execution)
    if args.loader and args.loader.exists():
        loader_bytes = args.loader.read_bytes()
        payload = OcBootImageLib.payload(
            [('loader.efi', loader_bytes)],
            cmdline='-v debug=0x14e serial=3',
        )
        img_loader = OcDuetLib.boot_image(
            duet=duet,
            payload=payload,
            dtb=dtb,
            fb=fb,
            header_version=0,
            payload_base=args.payload_base,
            page=2048,
        )
        loader_img_path = args.out / 'riva-loader.img'
        loader_img_path.write_bytes(img_loader)
        print(f'Wrote {loader_img_path}: {len(img_loader)} bytes (loader.efi={len(loader_bytes)}B)')

    return 0


if __name__ == '__main__':
    raise SystemExit(main())
