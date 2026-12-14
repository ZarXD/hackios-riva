#!/usr/bin/env python3
"""Print panic format string and CPU number immediately in panic() before DebuggerXCallEnter."""
from __future__ import annotations

import sys
from pathlib import Path


def main() -> int:
    p = Path(sys.argv[1])
    text = p.read_text(encoding='utf-8')
    if '!!! PANIC cpu' in text:
        print('debug.c already patched')
        return 0
    needle = 'void\npanic(const char *str, ...)\n{\n\tva_list panic_str_args;'
    if text.count(needle) != 1:
        raise RuntimeError(f'panic() not found uniquely in {p} (count={text.count(needle)})')
    repl = (
        'void\npanic(const char *str, ...)\n{\n\tva_list panic_str_args;\n'
        '\tprintf("!!! PANIC cpu %d: %s\\n", cpu_number(), str ? str : "(null)");'
    )
    p.write_text(text.replace(needle, repl, 1), encoding='utf-8')
    print('Patched debug.c to print panic format string immediately.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
