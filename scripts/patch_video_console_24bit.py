#!/usr/bin/env python3
"""Patch XNU osfmk/console/video_console.c to render cleanly on 24-bit RGB888 framebuffers
(detected when vinfo.v_rowbytes == vinfo.v_width * 3, as on Xiaomi Redmi 5A LK splash)."""
from __future__ import annotations

import re
import sys
from pathlib import Path


def main() -> int:
    p = Path(sys.argv[1])
    text = p.read_text(encoding='utf-8')
    if '/* riva 24-bit RGB888 */' in text:
        print('video_console.c already patched for 24-bit RGB888')
        return 0

    # 1. Clamp v_rowscanbytes to v_rowbytes when 24-bit (width * 3)
    m = re.search(r'vinfo\.v_rowscanbytes\s*=\s*\(\(vinfo\.v_depth\s*\+\s*7\)\s*/\s*8\)\s*\*\s*vinfo\.v_width;', text)
    if not m:
        raise RuntimeError('Could not find v_rowscanbytes assignment in video_console.c')
    text = (
        text[:m.end()]
        + '\n\tif (vinfo.v_rowbytes == vinfo.v_width * 3) { vinfo.v_rowscanbytes = vinfo.v_rowbytes; } /* riva 24-bit RGB888 */'
        + text[m.end():]
    )

    # 2. Add 24-bit fast path inside vc_paint_char_32
    needle = '\twhere = (uint32_t*)(vinfo.v_baseaddr +\n\t    (yy * ISO_CHAR_HEIGHT * vinfo.v_rowbytes) +\n\t    (xx * ISO_CHAR_WIDTH * 4));'
    if text.count(needle) != 1:
        raise RuntimeError(f'Could not find vc_paint_char_32 where= block (count={text.count(needle)})')

    patch_24 = '''\tif (vinfo.v_rowbytes == vinfo.v_width * 3) {
\t\tunsigned char *where24 = (unsigned char *)(vinfo.v_baseaddr +
\t\t    (yy * ISO_CHAR_HEIGHT * vinfo.v_rowbytes) +
\t\t    (xx * ISO_CHAR_WIDTH * 3));
\t\tfor (i = 0; i < ISO_CHAR_HEIGHT; i++) {
\t\t\tunsigned char *store24 = where24;
\t\t\tint x;
\t\t\tfor (x = 0; x < 8; x++) {
\t\t\t\tuint32_t val = *theChar++;
\t\t\t\tif (attrs & ATTR_REVERSE) { val = ~val; }
\t\t\t\tif (attrs & ATTR_UNDER && i == ISO_CHAR_HEIGHT - 1) { val = 0xFFFFFFFF; }
\t\t\t\tval = (vc_color_back & ~val) | (vc_color_fore & val);
\t\t\t\tstore24[0] = (unsigned char)(val & 0xFF);
\t\t\t\tstore24[1] = (unsigned char)((val >> 8) & 0xFF);
\t\t\t\tstore24[2] = (unsigned char)((val >> 16) & 0xFF);
\t\t\t\tstore24 += 3;
\t\t\t}
\t\t\twhere24 += vinfo.v_rowbytes;
\t\t}
\t\treturn;
\t}
''' + needle

    text = text.replace(needle, patch_24, 1)

    # 3. Guard vc_reverse_cursor when 24-bit so it doesn't corrupt pixels at 4-byte offset
    cursor_needle = 'vc_reverse_cursor(unsigned int xx, unsigned int yy)\n{\n\tuint32_t *where;\n\tint line, col;\n\n\tif (!vinfo.v_depth) {'
    if text.count(cursor_needle) == 1:
        text = text.replace(
            cursor_needle,
            'vc_reverse_cursor(unsigned int xx, unsigned int yy)\n{\n\tuint32_t *where;\n\tint line, col;\n\n\tif (!vinfo.v_depth || vinfo.v_rowbytes == vinfo.v_width * 3) {',
            1,
        )

    p.write_text(text, encoding='utf-8')
    print('Patched video_console.c for crisp 24-bit RGB888 output!')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
