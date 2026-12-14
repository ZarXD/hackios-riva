#!/usr/bin/env python3
"""Pack Stage 2 boot image for Xiaomi Redmi 5A (riva, MSM8917, 2GB RAM) with real XNU kernel."""
from __future__ import annotations

import argparse
import sys
from pathlib import Path


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument('--hakios', required=True, type=Path)
    ap.add_argument('--dtb', required=True, type=Path)
    ap.add_argument('--loader', required=True, type=Path)
    ap.add_argument('--kernel', required=True, type=Path)
    ap.add_argument('--ramdisk', type=Path, help='Optional minimal ramdisk image')
    ap.add_argument('--out', required=True, type=Path)
    ap.add_argument('--cmdline', default='cpus=1 -v serial=3 debug=0x14e keepsyms=1')
    args = ap.parse_args()

    oc_dir = args.hakios / 'boot' / 'opencore'
    sys.path.insert(0, str(oc_dir))

    from Library import OcBootImageLib, OcDuetLib  # type: ignore

    # MSM8917 LK header v0 uses BASE=0x80000000, page=2048.
    OcBootImageLib.BASE = 0x80000000

    args.out.mkdir(parents=True, exist_ok=True)
    duet_bin = args.out / 'OpenDuet.bin'
    OcDuetLib.build(duet_bin)
    duet = duet_bin.read_bytes()

    entries = [
        ('loader.efi', args.loader.read_bytes()),
        ('kernel', args.kernel.read_bytes()),
    ]
    if args.ramdisk and args.ramdisk.exists():
        entries.append(('ramdisk', args.ramdisk.read_bytes()))

    payload = OcBootImageLib.payload(entries, cmdline=args.cmdline)
    print(f'Payload size: {len(payload)} bytes (entries: {[n for n, _ in entries]})')

    dtb = args.dtb.read_bytes()
    fb = (0x90000000, 720, 1280, 720)

    img = OcDuetLib.boot_image(
        duet=duet,
        payload=payload,
        dtb=dtb,
        fb=fb,
        header_version=0,
        payload_base=0xFC000000,
        page=2048,
    )
    out_img = args.out / 'riva-xnu-stage2.img'
    out_img.write_bytes(img)
    print(f'Wrote {out_img}: {len(img)} bytes')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
