#!/usr/bin/env python3
"""Log exact panic string + PC via kprintf() (which goes straight into OpenDuet's loader log)."""
from __future__ import annotations

import sys
from pathlib import Path


def patch_debug_c(p: Path) -> None:
    text = p.read_text(encoding='utf-8')
    if '!!! PANIC cpu=' in text:
        return
    needle = '\t/* call machine-layer panic handler */\n\tml_panic_trap_to_debugger('
    if text.count(needle) != 1:
        raise RuntimeError(f'ml_panic_trap_to_debugger not found uniquely in {p}')
    inject = (
        '\t{\n'
        '\t\tkprintf("!!! PANIC cpu=%d caller=0x%lx fmt=%s\\n",\n'
        '\t\t    cpu_number(), (unsigned long)panic_caller, panic_format_str ? panic_format_str : "(null)");\n'
        '\t}\n'
    )
    p.write_text(text.replace(needle, inject + needle, 1), encoding='utf-8')
    print('Patched debug.c with kprintf panic log.')


def patch_model_dep_c(p: Path) -> None:
    text = p.read_text(encoding='utf-8')
    if '!!! XCALL cpu=' in text:
        return
    needle = 'kprintf("%s: cpu_signal failed. cpu=%d ret=%d proceed=%d\\n", __func__, cpu, ret, proceed_on_sync_failure);'
    if text.count(needle) != 1:
        raise RuntimeError(f'cpu_signal failed kprintf not found uniquely in {p}')
    inject = (
        'kprintf("!!! XCALL cpu=%d pc=0x%llx str=%s\\n", cpu_number(), '
        '(unsigned long long)(cpu_data_ptr->cpu_int_state ? get_saved_state_pc(cpu_data_ptr->cpu_int_state) : 0), '
        'debugger_panic_str ? debugger_panic_str : "(null)");\n\t\t\t\t'
    )
    p.write_text(text.replace(needle, inject + needle, 1), encoding='utf-8')
    print('Patched model_dep.c with kprintf XCALL panic+PC log.')


def main() -> int:
    xnu_src = Path(sys.argv[1])
    patch_debug_c(xnu_src / 'osfmk/kern/debug.c')
    patch_model_dep_c(xnu_src / 'osfmk/arm/model_dep.c')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
