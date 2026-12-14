#!/usr/bin/env python3
"""Log exact panic_format_str and panic_caller via loader_log_line() in panic_trap_to_debugger()."""
from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    p = Path(sys.argv[1])
    text = p.read_text(encoding='utf-8')
    if '!!! PANIC cpu=' in text:
        print('debug.c already patched')
        return 0
    needle = '\t/* call machine-layer panic handler */\n\tml_panic_trap_to_debugger('
    if text.count(needle) != 1:
        raise RuntimeError(f'ml_panic_trap_to_debugger call not found uniquely in {p} (count={text.count(needle)})')
    inject = (
        '\t{\n'
        '\t\textern void loader_log_line(const char *line);\n'
        '\t\tchar _pbuf[220];\n'
        '\t\tsnprintf(_pbuf, sizeof(_pbuf), "!!! PANIC cpu=%d caller=0x%lx fmt=%s\\n",\n'
        '\t\t    cpu_number(), (unsigned long)panic_caller, panic_format_str ? panic_format_str : "(null)");\n'
        '\t\tloader_log_line(_pbuf);\n'
        '\t}\n'
    )
    p.write_text(text.replace(needle, inject + needle, 1), encoding='utf-8')
    print('Patched debug.c panic_trap_to_debugger() to log panic string immediately.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
