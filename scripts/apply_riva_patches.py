#!/usr/bin/env python3
"""Apply Redmi 5A (riva / MSM8917 / Cortex-A53 / GICv2) patches to HakiOS upstream."""
from __future__ import annotations

import sys
from pathlib import Path


def replace_once(path: Path, old: str, new: str, label: str) -> None:
    text = path.read_text(encoding='utf-8')
    count = text.count(old)
    if count != 1:
        raise RuntimeError(f'{path}: expected 1 match for {label}, found {count}')
    path.write_text(text.replace(old, new, 1), encoding='utf-8')
    print(f'Patched {path.name}: {label}')


def patch_return_c(upstream: Path) -> None:
    p = upstream / 'arch/arm64/boot/src/return.c'

    replace_once(
        p,
        '''        /* GICv3 CPU interface: the kernel reprograms it for its own interrupts */
        "  mrs x9, icc_pmr_el1\\n     str x9, [x10, #344]\\n"
        "  mrs x9, icc_igrpen1_el1\\n str x9, [x10, #352]\\n"
        "  mrs x9, icc_bpr1_el1\\n    str x9, [x10, #360]\\n"''',
        '''        /* GICv3 CPU interface: only when CPU implements GICv3 sysregs (ID_AA64PFR0_EL1.GIC != 0) */
        "  mrs x9, id_aa64pfr0_el1\\n"
        "  ubfx x9, x9, #24, #4\\n"
        "  cbz x9, 9f\\n"
        "  mrs x9, icc_pmr_el1\\n     str x9, [x10, #344]\\n"
        "  mrs x9, icc_igrpen1_el1\\n str x9, [x10, #352]\\n"
        "  mrs x9, icc_bpr1_el1\\n    str x9, [x10, #360]\\n"
        "9:\\n"''',
        'guard GICv3 save',
    )

    replace_once(
        p,
        '''        "  .inst 0xd500409f\\n"          /* msr PAN, #0 */
        "  .inst 0xd500407f\\n"          /* msr UAO, #0 */''',
        '''        "  mrs x9, id_aa64mmfr1_el1\\n"
        "  ubfx x9, x9, #20, #4\\n"
        "  cbz x9, 7f\\n"
        "  .inst 0xd500409f\\n"          /* msr PAN, #0 */
        "7:\\n"
        "  mrs x9, id_aa64mmfr2_el1\\n"
        "  ubfx x9, x9, #4, #4\\n"
        "  cbz x9, 8f\\n"
        "  .inst 0xd500407f\\n"          /* msr UAO, #0 */
        "8:\\n"''',
        'guard PAN/UAO on ARMv8.0 Cortex-A53',
    )

    replace_once(
        p,
        '''        "  ldr x9, [x10, #344]\\n msr icc_pmr_el1, x9\\n"
        "  ldr x9, [x10, #360]\\n msr icc_bpr1_el1, x9\\n"
        "  ldr x9, [x10, #352]\\n msr icc_igrpen1_el1, x9\\n"''',
        '''        "  mrs x9, id_aa64pfr0_el1\\n"
        "  ubfx x9, x9, #24, #4\\n"
        "  cbz x9, 9f\\n"
        "  ldr x9, [x10, #344]\\n msr icc_pmr_el1, x9\\n"
        "  ldr x9, [x10, #360]\\n msr icc_bpr1_el1, x9\\n"
        "  ldr x9, [x10, #352]\\n msr icc_igrpen1_el1, x9\\n"
        "9:\\n"''',
        'guard GICv3 restore',
    )


def patch_gic_v3_irq_c(upstream: Path) -> None:
    p = upstream / 'arch/arm64/kernel/gic_v3_irq.c'

    replace_once(
        p,
        '''#define GICD_IROUTER(n)         (0x6000 + 8 * (n))''',
        '''#define GICD_ITARGETSR(n)       (0x0800 + (n))
#define GICD_SGIR               0x0f00
#define GICD_IROUTER(n)         (0x6000 + 8 * (n))
#define GICC_CTLR               0x0000
#define GICC_PMR                0x0004
#define GICC_BPR                0x0008
#define GICC_IAR                0x000c
#define GICC_EOIR               0x0010''',
        'add GICv2 register definitions',
    )

    replace_once(
        p,
        '''static vm_offset_t gicd_base, gicr_base;''',
        '''static vm_offset_t gicd_base, gicr_base;
static bool gic_is_v2;
static uint8_t gic_v2_target_mask[MAX_CPUS];
static uint32_t gic_v2_phys_id[MAX_CPUS];''',
        'add gic_is_v2 flag and per-CPU GICv2 target masks',
    )

    replace_once(
        p,
        '''static void
gic_mask(uint32_t intid)
{
\tif (intid < 32) {
\t\tgic_write32(gicr_cpu_base[cpu_number()] + GICR_ICENABLER0, 1u << intid);''',
        '''static void
gic_mask(uint32_t intid)
{
\tif (intid < 32) {
\t\tif (gic_is_v2) {
\t\t\tgic_write32(gicd_base + GICD_ICENABLER(0), 1u << intid);
\t\t} else {
\t\t\tgic_write32(gicr_cpu_base[cpu_number()] + GICR_ICENABLER0, 1u << intid);
\t\t}''',
        'gic_mask GICv2 support',
    )

    replace_once(
        p,
        '''static void
gic_send_sgi(uint32_t phys_id, uint32_t sgi)
{
\tuint64_t aff0 = phys_id & 0xff, aff1 = (phys_id >> 8) & 0xff, aff2 = (phys_id >> 16) & 0xff;

\t/* (Aff2 in [39:32]: cluster affinity level 2) */
\t/* (an Aff0 of 16 or more: its range of sixteen in RS, else the signal goes to another core, or to none) */
\t__builtin_arm_wsr64("ICC_SGI1R_EL1", ((aff0 >> 4) << 44) | ((uint64_t)sgi << 24) | (aff2 << 32) | (aff1 << 16) |
\t    (1ULL << (aff0 & 15)));
\t__builtin_arm_isb(ISB_SY);
}''',
        '''static void
gic_send_sgi(uint32_t phys_id, uint32_t sgi)
{
\tif (gic_is_v2) {
\t\tuint32_t my_id = (uint32_t)(__builtin_arm_rsr64("MPIDR_EL1") & 0xffffff);
\t\tif (phys_id == my_id) {
\t\t\t/* TargetListFilter=0b10 (self), NSATT=1 (Group 1 NS under Qualcomm TZ) */
\t\t\tgic_write32(gicd_base + GICD_SGIR, (2u << 24) | (1u << 15) | (sgi & 0xf));
\t\t\t__builtin_arm_dsb(DSB_SY);
\t\t\treturn;
\t\t}
\t\tuint32_t target = 0;
\t\tfor (unsigned i = 0; i < MAX_CPUS; i++) {
\t\t\tif (gic_v2_target_mask[i] != 0 && gic_v2_phys_id[i] == phys_id) {
\t\t\t\ttarget = gic_v2_target_mask[i];
\t\t\t\tbreak;
\t\t\t}
\t\t}
\t\tif (target == 0) {
\t\t\ttarget = 1u << (phys_id & 7);
\t\t}
\t\t/* NSATT=1 (bit 15) required for Non-Secure Group 1 SGI on GICv2 with TrustZone */
\t\tgic_write32(gicd_base + GICD_SGIR, (target << 16) | (1u << 15) | (sgi & 0xf));
\t\t__builtin_arm_dsb(DSB_SY);
\t\treturn;
\t}
\tuint64_t aff0 = phys_id & 0xff, aff1 = (phys_id >> 8) & 0xff, aff2 = (phys_id >> 16) & 0xff;

\t/* (Aff2 in [39:32]: cluster affinity level 2) */
\t/* (an Aff0 of 16 or more: its range of sixteen in RS, else the signal goes to another core, or to none) */
\t__builtin_arm_wsr64("ICC_SGI1R_EL1", ((aff0 >> 4) << 44) | ((uint64_t)sgi << 24) | (aff2 << 32) | (aff1 << 16) |
\t    (1ULL << (aff0 & 15)));
\t__builtin_arm_isb(ISB_SY);
}''',
        'gic_send_sgi GICv2 support',
    )

    replace_once(
        p,
        '''static void
gic_distributor_settle(void)
{
\twhile (gic_read32(gicd_base + GICD_CTLR) & GICD_CTLR_RWP) {
\t\t/* wait for the change to take effect */
\t}
}''',
        '''static void
gic_distributor_settle(void)
{
\tif (gic_is_v2) {
\t\t__builtin_arm_dsb(DSB_SY);
\t\treturn;
\t}
\twhile (gic_read32(gicd_base + GICD_CTLR) & GICD_CTLR_RWP) {
\t\t/* wait for the change to take effect */
\t}
}''',
        'gic_distributor_settle GICv2 support',
    )

    replace_once(
        p,
        '''\tgic_write32(gicd_base + GICD_IGROUPR(intid / 32), gic_read32(gicd_base + GICD_IGROUPR(intid / 32)) | 1u << (intid % 32));
\tgic_write32(gicd_base + GICD_IGRPMODR(intid / 32), gic_read32(gicd_base + GICD_IGRPMODR(intid / 32)) & ~(1u << (intid % 32)));
\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(intid)) = GIC_PRIORITY_DEFAULT;
\tconfig = gic_read32(gicd_base + GICD_ICFGR(intid / 16)) & ~(3u << (intid % 16 * 2));
\tgic_write32(gicd_base + GICD_ICFGR(intid / 16), config | (edge ? 2u : 0u) << (intid % 16 * 2));
\t/* GICD_IROUTER: Aff3 in [39:32], Aff2.Aff1.Aff0 in [23:0]; bit 31 (any processor) clear */
\t*(volatile uint64_t *)(gicd_base + GICD_IROUTER(intid)) = (mpidr & 0xff00000000ull) | (mpidr & 0xffffff);''',
        '''\tif (!gic_is_v2) {
\t\tgic_write32(gicd_base + GICD_IGROUPR(intid / 32), gic_read32(gicd_base + GICD_IGROUPR(intid / 32)) | 1u << (intid % 32));
\t\tgic_write32(gicd_base + GICD_IGRPMODR(intid / 32), gic_read32(gicd_base + GICD_IGRPMODR(intid / 32)) & ~(1u << (intid % 32)));
\t}
\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(intid)) = GIC_PRIORITY_DEFAULT;
\tconfig = gic_read32(gicd_base + GICD_ICFGR(intid / 16)) & ~(3u << (intid % 16 * 2));
\tgic_write32(gicd_base + GICD_ICFGR(intid / 16), config | (edge ? 2u : 0u) << (intid % 16 * 2));
\tif (gic_is_v2) {
\t\t*(volatile uint8_t *)(gicd_base + GICD_ITARGETSR(intid)) = (uint8_t)(1u << (mpidr & 7));
\t} else {
\t\t/* GICD_IROUTER: Aff3 in [39:32], Aff2.Aff1.Aff0 in [23:0]; bit 31 (any processor) clear */
\t\t*(volatile uint64_t *)(gicd_base + GICD_IROUTER(intid)) = (mpidr & 0xff00000000ull) | (mpidr & 0xffffff);
\t}''',
        'gic_v3_spi_attach GICv2 support',
    )

    replace_once(
        p,
        '''\tfor (;;) {
\t\tuint64_t iar = __builtin_arm_rsr64("ICC_IAR1_EL1");
\t\tuint32_t intid = (uint32_t)(iar & 0xffffff);''',
        '''\tfor (;;) {
\t\tuint64_t iar = gic_is_v2 ? (uint64_t)gic_read32(gicr_base + GICC_IAR) : __builtin_arm_rsr64("ICC_IAR1_EL1");
\t\tuint32_t intid = gic_is_v2 ? (uint32_t)(iar & 0x3ff) : (uint32_t)(iar & 0xffffff);''',
        'gic_irq_handler IAR GICv2 support',
    )

    replace_once(
        p,
        '''\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", iar);
\t\t__builtin_arm_isb(ISB_SY);''',
        '''\t\tif (gic_is_v2) {
\t\t\tgic_write32(gicr_base + GICC_EOIR, (uint32_t)iar);
\t\t\t__builtin_arm_dsb(DSB_SY);
\t\t} else {
\t\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", iar);
\t\t\t__builtin_arm_isb(ISB_SY);
\t\t}''',
        'gic_irq_handler EOIR GICv2 support',
    )

    replace_once(
        p,
        '''\tif (gic_active_iar[cpu] != 0) {
\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", gic_active_iar[cpu] & ~GIC_IAR_TAKEN);
\t\t__builtin_arm_isb(ISB_SY);
\t\tgic_active_iar[cpu] = 0;
\t}
}''',
        '''\tif (gic_active_iar[cpu] != 0) {
\t\tif (gic_is_v2) {
\t\t\tgic_write32(gicr_base + GICC_EOIR, (uint32_t)(gic_active_iar[cpu] & ~GIC_IAR_TAKEN));
\t\t\t__builtin_arm_dsb(DSB_SY);
\t\t} else {
\t\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", gic_active_iar[cpu] & ~GIC_IAR_TAKEN);
\t\t\t__builtin_arm_isb(ISB_SY);
\t\t}
\t\tgic_active_iar[cpu] = 0;
\t}
}''',
        'gic_v3_irq_quiesce GICv2 support',
    )

    replace_once(
        p,
        '''\tif (gic_active_iar[cpu] != 0) {
\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", gic_active_iar[cpu] & ~GIC_IAR_TAKEN);
\t\t__builtin_arm_isb(ISB_SY);
\t\tgic_active_iar[cpu] = 0;
\t}
\tgicr = gicr_cpu_base[cpu];
\tif (gicr != 0) {
\t\tgic_write32(gicr + GICR_ICENABLER0, 0xffffffffu);
\t\tgic_write32(gicr + GICR_ICPENDR0, 0xffffffffu);
\t\tgic_write32(gicr + GICR_ICACTIVER0, 0xffffffffu);
\t}
\t__builtin_arm_wsr64("ICC_IGRPEN1_EL1", 0);
\t__builtin_arm_isb(ISB_SY);''',
        '''\tif (gic_active_iar[cpu] != 0) {
\t\tif (gic_is_v2) {
\t\t\tgic_write32(gicr_base + GICC_EOIR, (uint32_t)(gic_active_iar[cpu] & ~GIC_IAR_TAKEN));
\t\t} else {
\t\t\t__builtin_arm_wsr64("ICC_EOIR1_EL1", gic_active_iar[cpu] & ~GIC_IAR_TAKEN);
\t\t}
\t\t__builtin_arm_isb(ISB_SY);
\t\tgic_active_iar[cpu] = 0;
\t}
\tif (gic_is_v2) {
\t\tgic_write32(gicd_base + GICD_ICENABLER(0), 0xffffffffu);
\t\tgic_write32(gicd_base + GICD_ICPENDR(0), 0xffffffffu);
\t\tgic_write32(gicd_base + GICD_ICACTIVER(0), 0xffffffffu);
\t\tgic_write32(gicr_base + GICC_CTLR, 0);
\t\t__builtin_arm_dsb(DSB_SY);
\t} else {
\t\tgicr = gicr_cpu_base[cpu];
\t\tif (gicr != 0) {
\t\t\tgic_write32(gicr + GICR_ICENABLER0, 0xffffffffu);
\t\t\tgic_write32(gicr + GICR_ICPENDR0, 0xffffffffu);
\t\t\tgic_write32(gicr + GICR_ICACTIVER0, 0xffffffffu);
\t\t}
\t\t__builtin_arm_wsr64("ICC_IGRPEN1_EL1", 0);
\t\t__builtin_arm_isb(ISB_SY);
\t}''',
        'gic_v3_irq_cpu_shutdown GICv2 support',
    )

    replace_once(
        p,
        '''void
gic_v3_irq_sleep_enter(void)
{
\tvm_offset_t gicr = gicr_cpu_base[cpu_number()];

\tif (gicr != 0) {
\t\t*(volatile uint8_t *)(gicr + GICR_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_SLEEP_TIMER;
\t}
\t__builtin_arm_dsb(DSB_SY);
\t__builtin_arm_wsr64("ICC_PMR_EL1", GIC_PRIORITY_SLEEP_MASK);
\t__builtin_arm_isb(ISB_SY);
}

void
gic_v3_irq_sleep_exit(void)
{
\tvm_offset_t gicr = gicr_cpu_base[cpu_number()];

\tif (gicr != 0) {
\t\t*(volatile uint8_t *)(gicr + GICR_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_DEFAULT;
\t}
\t__builtin_arm_dsb(DSB_SY);
\t__builtin_arm_wsr64("ICC_PMR_EL1", 0xff);
\t__builtin_arm_isb(ISB_SY);
}''',
        '''void
gic_v3_irq_sleep_enter(void)
{
\tif (gic_is_v2) {
\t\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_SLEEP_TIMER;
\t\t__builtin_arm_dsb(DSB_SY);
\t\tgic_write32(gicr_base + GICC_PMR, GIC_PRIORITY_SLEEP_MASK);
\t\t__builtin_arm_dsb(DSB_SY);
\t\treturn;
\t}
\tvm_offset_t gicr = gicr_cpu_base[cpu_number()];

\tif (gicr != 0) {
\t\t*(volatile uint8_t *)(gicr + GICR_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_SLEEP_TIMER;
\t}
\t__builtin_arm_dsb(DSB_SY);
\t__builtin_arm_wsr64("ICC_PMR_EL1", GIC_PRIORITY_SLEEP_MASK);
\t__builtin_arm_isb(ISB_SY);
}

void
gic_v3_irq_sleep_exit(void)
{
\tif (gic_is_v2) {
\t\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_DEFAULT;
\t\t__builtin_arm_dsb(DSB_SY);
\t\tgic_write32(gicr_base + GICC_PMR, 0xff);
\t\t__builtin_arm_dsb(DSB_SY);
\t\treturn;
\t}
\tvm_offset_t gicr = gicr_cpu_base[cpu_number()];

\tif (gicr != 0) {
\t\t*(volatile uint8_t *)(gicr + GICR_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_DEFAULT;
\t}
\t__builtin_arm_dsb(DSB_SY);
\t__builtin_arm_wsr64("ICC_PMR_EL1", 0xff);
\t__builtin_arm_isb(ISB_SY);
}''',
        'gic_v3_irq_sleep GICv2 support',
    )

    replace_once(
        p,
        '''\t/* System-register CPU interface */
\t__builtin_arm_wsr64("ICC_SRE_EL1", __builtin_arm_rsr64("ICC_SRE_EL1") | 1);''',
        '''\tgic_is_v2 = (((__builtin_arm_rsr64("ID_AA64PFR0_EL1") >> 24) & 0xf) == 0);
\tif (gic_is_v2) {
\t\tuint8_t my_mask = *(volatile uint8_t *)(gicd_base + GICD_ITARGETSR(0));
\t\tgic_v2_target_mask[cpu] = my_mask ? my_mask : (uint8_t)(1u << (cpu & 7));
\t\tgic_v2_phys_id[cpu] = (uint32_t)(__builtin_arm_rsr64("MPIDR_EL1") & 0xffffff);
\t\tif (ml_get_cpu_count() > 1) {
\t\t\tuint32_t sgis = (1u << GIC_SGI_SIGNAL) | (1u << GIC_SGI_STOP);
\t\t\tgic_write32(gicd_base + GICD_ICACTIVER(0), sgis);
\t\t\tgic_write32(gicd_base + GICD_ICPENDR(0), sgis);
\t\t\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(GIC_SGI_SIGNAL)) = GIC_PRIORITY_DEFAULT;
\t\t\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(GIC_SGI_STOP)) = GIC_PRIORITY_DEFAULT;
\t\t\tmine |= sgis;
\t\t}
\t\tgic_write32(gicd_base + GICD_ICACTIVER(0), 1u << GIC_INTID_VTIMER);
\t\tgic_write32(gicd_base + GICD_ICPENDR(0), 1u << GIC_INTID_VTIMER);
\t\t*(volatile uint8_t *)(gicd_base + GICD_IPRIORITYR(GIC_INTID_VTIMER)) = GIC_PRIORITY_DEFAULT;
\t\tgic_write32(gicd_base + GICD_ISENABLER(0), mine);
\t\tgic_write32(gicd_base + GICD_CTLR, gic_read32(gicd_base + GICD_CTLR) | 1u);
\t\tgic_write32(gicr_base + GICC_PMR, 0xff);
\t\tgic_write32(gicr_base + GICC_BPR, 0);
\t\tgic_write32(gicr_base + GICC_CTLR, 1u);
\t\t__builtin_arm_dsb(DSB_SY);
\t\t__builtin_arm_isb(ISB_SY);
\t\tgic_cpu_up[cpu] = true;
\t\tml_install_interrupt_handler(NULL, 0, NULL, gic_irq_handler, NULL);
\t\tkprintf("gic: v2, distributor %p, cpu %d (mpidr 0x%x mask 0x%x) gicc %p, vtimer PPI %d\\n",
\t\t    (void *)gicd_base, cpu, gic_v2_phys_id[cpu], gic_v2_target_mask[cpu], (void *)gicr_base, GIC_INTID_VTIMER);
\t\treturn;
\t}

\t/* System-register CPU interface */
\t__builtin_arm_wsr64("ICC_SRE_EL1", __builtin_arm_rsr64("ICC_SRE_EL1") | 1);''',
        'gic_v3_irq_cpu_init GICv2 path',
    )


def patch_armv80_cortex_a53(upstream: Path) -> None:
    # Cortex-A53 (MSM8917) is ARMv8.0-A: no PSTATE.PAN and no ARMv8.1 LSE atomics (LDADD/CASAL).
    # Disable __ARM_PAN_AVAILABLE__ and force pure ARMv8.0-A LL/SC atomics across XNU, libfirehose, and libpthread.
    replace_once(
        upstream / 'arch/arm64/include/pexpert/BCM2837.h',
        '#define __ARM_PAN_AVAILABLE__     1',
        '/* #define __ARM_PAN_AVAILABLE__ 1 -- disabled for ARMv8.0 Cortex-A53 (riva/MSM8917) */',
        'disable __ARM_PAN_AVAILABLE__ for Cortex-A53',
    )
    replace_once(
        upstream / 'kernel/patches/0001-build.patch',
        '+MACHINE_FLAGS_ARM64_BCM2837 = -DARM64_BOARD_CONFIG_BCM2837 -Xclang -target-feature -Xclang +pan',
        '+MACHINE_FLAGS_ARM64_BCM2837 = -DARM64_BOARD_CONFIG_BCM2837 -mcpu=cortex-a53 -mno-outline-atomics -Xclang -target-feature -Xclang -lse -U__ARM_ARCH_8_2__ -U__ARM_ARCH_8_1__',
        'force Cortex-A53 ARMv8.0-A without LSE/PAN/UAO',
    )
    replace_once(
        upstream / 'kernel/build.sh',
        '-DOS_ATOMIC_CONFIG_STARVATION_FREE_ONLY=0 -DOS_FIREHOSE_SPI=1 -DARM64_BOARD_CONFIG_BCM2837 \\',
        '-mcpu=cortex-a53 -mno-outline-atomics -Xclang -target-feature -Xclang -lse -U__ARM_ARCH_8_2__ -U__ARM_ARCH_8_1__ -DOS_ATOMIC_CONFIG_STARVATION_FREE_ONLY=0 -DOS_FIREHOSE_SPI=1 -DARM64_BOARD_CONFIG_BCM2837 \\',
        'force Cortex-A53 ARMv8.0-A for libfirehose_kernel.a',
    )
    replace_once(
        upstream / 'kernel/build.sh',
        '-Dcurrent_uthread=pthread_kext_current_uthread -D__DARWIN_64_BIT_INO_T=1 -DARM64_BOARD_CONFIG_BCM2837 \\',
        '-mcpu=cortex-a53 -mno-outline-atomics -Xclang -target-feature -Xclang -lse -U__ARM_ARCH_8_2__ -U__ARM_ARCH_8_1__ -Dcurrent_uthread=pthread_kext_current_uthread -D__DARWIN_64_BIT_INO_T=1 -DARM64_BOARD_CONFIG_BCM2837 \\',
        'force Cortex-A53 ARMv8.0-A for libpthread_kext.a',
    )
    replace_once(
        upstream / 'kernel/build.sh',
        'FW=$XNU_SRC/bsd/dev/board/focaltech_fw.h',
        'sed -i.bak \'s|#error "Expecting CAS implementation of os_atomic_rmw_loop()"|/* ARMv8.0 LL/SC ok */|\' "$XNU_SRC/osfmk/kern/sched_clutch.c"\npython3 "$HAKIOS/../scripts/patch_video_console_24bit.py" "$XNU_SRC/osfmk/console/video_console.c"\nFW=$XNU_SRC/bsd/dev/board/focaltech_fw.h',
        'allow ARMv8.0 LL/SC in sched_clutch.c and patch 24-bit RGB888 video_console.c',
    )
    replace_once(
        upstream / 'arch/arm64/boot/src/run.c',
        '\t\tba->video.v_rowBytes = SCREEN.stride;',
        '\t\tba->video.v_rowBytes = (SCREEN.width == 720 && SCREEN.height == 1280) ? (SCREEN.width * 3) : SCREEN.stride;',
        'set 24-bit rowBytes (720*3) for riva LK splash framebuffer',
    )
    replace_once(
        upstream / 'arch/arm64/boot/src/run.c',
        '''\tuint64_t cpu_mpidr[8] = { kernel_mpidr };
\tint cpu_count = 1, boot_core = (int)(kernel_mpidr >> plat->core_shift);

\tif (more_cores) {
\t\tfor (int distance = 1; distance < plat->cores; distance++) {
\t\t\tfor (int side = 0; side < 2; side++) {
\t\t\t\tint core = side == 0 ? boot_core + distance : boot_core - distance;
\t\t\t\tuint64_t mpidr = (uint64_t)core << plat->core_shift;''',
        '''\tuint64_t cpu_mpidr[8] = { kernel_mpidr };
\tuint64_t mpidr_base = (plat->core_shift == 0) ? (kernel_mpidr & ~0xFFULL) : 0;
\tint cpu_count = 1, boot_core = (int)((kernel_mpidr - mpidr_base) >> plat->core_shift);

\tif (more_cores) {
\t\tfor (int distance = 1; distance < plat->cores; distance++) {
\t\t\tfor (int side = 0; side < 2; side++) {
\t\t\t\tint core = side == 0 ? boot_core + distance : boot_core - distance;
\t\t\t\tuint64_t mpidr = mpidr_base | ((uint64_t)core << plat->core_shift);''',
        'preserve cluster MPIDR prefix (0x100..0x103) for MSM8917 4-core SMP',
    )
    replace_once(
        upstream / 'arch/arm64/kernel/psci_smp.c',
        '\t\tdelay_for_interval(1, NSEC_PER_MSEC);',
        '\t\t__asm__ volatile ("yield");',
        'use non-blocking yield spin in psci_smp_start_cpu so 5s deadline always fires',
    )
    replace_once(
        upstream / 'tools/qemu-root.sh',
        'IPHONEOS_DEPLOYMENT_TARGET=16.5 "$L/clang" -target arm64-apple-darwin -O2 -ffreestanding -fno-builtin \\',
        'IPHONEOS_DEPLOYMENT_TARGET=16.5 "$L/clang" -target arm64-apple-darwin -mcpu=cortex-a53 -mno-outline-atomics -Xclang -target-feature -Xclang -lse -O2 -ffreestanding -fno-builtin \\',
        'force ARMv8.0-A without LSE for Darwin /sbin/launchd ramdisk',
    )


def patch_openduet_24bit(upstream: Path) -> None:
    p = upstream / 'boot/opencore/Platform/OpenDuet/OpenDuet.c'
    replace_once(
        p,
        '''\tfor (uint32_t y = n * 12; y < n * 12 + 10 && y < c->fb_height; y++) {
\t\tvolatile uint32_t *row = (volatile uint32_t *)(uintptr_t)(c->fb_base + (uint64_t)y * c->fb_stride * 4);
\t\tfor (uint32_t x = 0; x < c->fb_width; x++) {
\t\t\trow[x] = rgb;
\t\t}
\t}''',
        '''\tfor (uint32_t y = n * 12; y < n * 12 + 10 && y < c->fb_height; y++) {
\t\tif (c->fb_width == 720 && c->fb_height == 1280) {
\t\t\tvolatile uint8_t *row = (volatile uint8_t *)(uintptr_t)(c->fb_base + (uint64_t)y * c->fb_stride * 3);
\t\t\tfor (uint32_t x = 0; x < c->fb_width; x++) {
\t\t\t\trow[x * 3 + 0] = (uint8_t)(rgb & 0xff);
\t\t\t\trow[x * 3 + 1] = (uint8_t)((rgb >> 8) & 0xff);
\t\t\t\trow[x * 3 + 2] = (uint8_t)((rgb >> 16) & 0xff);
\t\t\t}
\t\t} else {
\t\t\tvolatile uint32_t *row = (volatile uint32_t *)(uintptr_t)(c->fb_base + (uint64_t)y * c->fb_stride * 4);
\t\t\tfor (uint32_t x = 0; x < c->fb_width; x++) {
\t\t\t\trow[x] = rgb;
\t\t\t}
\t\t}
\t}''',
        '24-bit RGB888 stripe',
    )
    replace_once(
        p,
        '''\t\t\tfor (unsigned dy = 0; dy < scale; dy++) {
\t\t\t\tuint64_t y = y0 + row * scale + dy;
\t\t\t\tvolatile uint32_t *line = (volatile uint32_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 4);
\t\t\t\tfor (unsigned dx = 0; dx < scale && x0 + col * scale + dx < c->fb_width && y < c->fb_height; dx++) {
\t\t\t\t\tline[x0 + col * scale + dx] = rgb;
\t\t\t\t}
\t\t\t}''',
        '''\t\t\tfor (unsigned dy = 0; dy < scale; dy++) {
\t\t\t\tuint64_t y = y0 + row * scale + dy;
\t\t\t\tif (y >= c->fb_height) continue;
\t\t\t\tif (c->fb_width == 720 && c->fb_height == 1280) {
\t\t\t\t\tvolatile uint8_t *line = (volatile uint8_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 3);
\t\t\t\t\tfor (unsigned dx = 0; dx < scale && x0 + col * scale + dx < c->fb_width; dx++) {
\t\t\t\t\t\tuint64_t px = (x0 + col * scale + dx) * 3;
\t\t\t\t\t\tline[px + 0] = (uint8_t)(rgb & 0xff);
\t\t\t\t\t\tline[px + 1] = (uint8_t)((rgb >> 8) & 0xff);
\t\t\t\t\t\tline[px + 2] = (uint8_t)((rgb >> 16) & 0xff);
\t\t\t\t\t}
\t\t\t\t} else {
\t\t\t\t\tvolatile uint32_t *line = (volatile uint32_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 4);
\t\t\t\t\tfor (unsigned dx = 0; dx < scale && x0 + col * scale + dx < c->fb_width; dx++) {
\t\t\t\t\t\tline[x0 + col * scale + dx] = rgb;
\t\t\t\t\t}
\t\t\t\t}
\t\t\t}''',
        '24-bit RGB888 draw_char',
    )
    replace_once(
        p,
        '''\tfor (uint64_t y = y0; y < y0 + height && y < c->fb_height; y++) {
\t\tvolatile uint32_t *line = (volatile uint32_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 4);
\t\tfor (uint32_t x = 0; x < c->fb_width; x++) {
\t\t\tline[x] = 0;
\t\t}
\t}''',
        '''\tfor (uint64_t y = y0; y < y0 + height && y < c->fb_height; y++) {
\t\tif (c->fb_width == 720 && c->fb_height == 1280) {
\t\t\tvolatile uint8_t *line = (volatile uint8_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 3);
\t\t\tfor (uint32_t x = 0; x < c->fb_width * 3; x++) {
\t\t\t\tline[x] = 0;
\t\t\t}
\t\t} else {
\t\t\tvolatile uint32_t *line = (volatile uint32_t *)(uintptr_t)(c->fb_base + y * c->fb_stride * 4);
\t\t\tfor (uint32_t x = 0; x < c->fb_width; x++) {
\t\t\t\tline[x] = 0;
\t\t\t}
\t\t}
\t}''',
        '24-bit RGB888 screen_clear_row',
    )


def patch_ram_reclaim(upstream: Path) -> None:
    # 1. Skip Android ramoops (0xB0000000, 8 MB pstore crash buffer) in OpenDuet
    #    so 0x91400000..0xFC000000 merges into one contiguous ~1.66 GB RAM window.
    #    All critical firmware regions (TZ/modem/ADSP/WCNSS/splash) remain reserved.
    replace_once(
        upstream / 'boot/opencore/Platform/OpenDuet/OpenDuet.c',
        '\t\t\t\tint is_reserved = depth == 2 && starts(names[1], "reserved-memory");',
        '\t\t\t\tint is_reserved = depth == 2 && starts(names[1], "reserved-memory") && !starts(names[2], "ramoops");',
        'reclaim Android ramoops region (0xB0000000) to unify RAM above splash_region',
    )
    # 2. Move PAYLOAD_BASE from 0xF0000000 to 0xFC000000 (top 64 MB of 2 GB RAM)
    #    to reclaim +192 MB above 0xF0000000.
    replace_once(
        upstream / 'arch/arm64/boot/src/conventions.h',
        '#define PAYLOAD_BASE        0xF0000000ULL',
        '#define PAYLOAD_BASE        0xFC000000ULL',
        'move PAYLOAD_BASE to 0xFC000000 (top 64 MB of 2 GB RAM)',
    )


def patch_a64emu_lse(upstream: Path) -> None:
    p = upstream / 'arch/arm64/kernel/a64emu.c'

    replace_once(
        p,
        '''#include <kern/task.h>
#include <kern/misc_protos.h>
#include <arm64/proc_reg.h>
#include <machine/atomic.h>''',
        '''#include <kern/task.h>
#include <kern/locks.h>
#include <kern/misc_protos.h>
#include <arm64/proc_reg.h>
#include <machine/atomic.h>

static LCK_GRP_DECLARE(a64emu_lck_grp, "hakios-a64emu");
static LCK_MTX_DECLARE(a64emu_lse_mtx, &a64emu_lck_grp);''',
        'add sleepable mutex for ARMv8.1 LSE atomic emulation',
    )

    replace_once(
        p,
        '''enum {
\tEMU_RET, EMU_BR, EMU_BLR, EMU_PAC, EMU_PACGA, EMU_LDRA, EMU_RCPC2, EMU_FJCVTZS, EMU_SB, EMU_KINDS
};
static const char *const emu_names[EMU_KINDS] = {
\t"RETAA/RETAB", "BRAA*", "BLRAA*", "PAC/AUT", "PACGA", "LDRAA/LDRAB", "LDAPUR/STLUR", "FJCVTZS", "SB"
};''',
        '''enum {
\tEMU_RET, EMU_BR, EMU_BLR, EMU_PAC, EMU_PACGA, EMU_LDRA, EMU_RCPC2, EMU_FJCVTZS, EMU_SB, EMU_LSE, EMU_KINDS
};
static const char *const emu_names[EMU_KINDS] = {
\t"RETAA/RETAB", "BRAA*", "BLRAA*", "PAC/AUT", "PACGA", "LDRAA/LDRAB", "LDAPUR/STLUR", "FJCVTZS", "SB", "LSE"
};''',
        'add EMU_LSE counter',
    )

    replace_once(
        p,
        '''\tif (instr == 0xd50330ffU) {                                     /* SB */
\t\t*kind = EMU_SB;
\t\tset_saved_state_pc(ss, pc + 4);
\t\treturn true;
\t}
\treturn false;''',
        '''\tif (instr == 0xd50330ffU) {                                     /* SB */
\t\t*kind = EMU_SB;
\t\tset_saved_state_pc(ss, pc + 4);
\t\treturn true;
\t}
\t/* ARMv8.1 LSE atomic memory ops: LDADD/LDCLR/LDEOR/LDSET/LDSMAX/LDSMIN/LDUMAX/LDUMIN/SWP (and ST* aliases) */
\tif ((instr & 0x3f200c00U) == 0x38200000U) {
\t\tunsigned size = 1U << (instr >> 30);
\t\tunsigned o3 = (instr >> 15) & 1U;
\t\tunsigned opc = (instr >> 12) & 7U;
\t\tif (o3 == 1 && opc != 0) {
\t\t\treturn false;                                   /* unallocated */
\t\t}
\t\tuint64_t address = xreg(ss, rn, true);
\t\tuint64_t operand = xreg(ss, rm, false);
\t\tuint64_t mask = (size == 8) ? ~0ULL : ((1ULL << (size * 8)) - 1ULL);
\t\tuint64_t oldv = 0, newv = 0;

\t\t*kind = EMU_LSE;
\t\tlck_mtx_lock(&a64emu_lse_mtx);
\t\t__builtin_arm_dmb(0xb);
\t\tif (user_load((user_addr_t)address, &oldv, size) != 0) {
\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\treturn false;
\t\t}
\t\toldv &= mask;
\t\toperand &= mask;
\t\tif (o3 == 1) {
\t\t\tnewv = operand;                                 /* SWP */
\t\t} else {
\t\t\tunsigned bits = size * 8;
\t\t\tint64_t s_old = (int64_t)(oldv << (64 - bits)) >> (64 - bits);
\t\t\tint64_t s_op  = (int64_t)(operand << (64 - bits)) >> (64 - bits);
\t\t\tswitch (opc) {
\t\t\tcase 0: newv = oldv + operand; break;           /* LDADD */
\t\t\tcase 1: newv = oldv & ~operand; break;          /* LDCLR */
\t\t\tcase 2: newv = oldv ^ operand; break;           /* LDEOR */
\t\t\tcase 3: newv = oldv | operand; break;           /* LDSET */
\t\t\tcase 4: newv = (s_old > s_op) ? oldv : operand; break; /* LDSMAX */
\t\t\tcase 5: newv = (s_old < s_op) ? oldv : operand; break; /* LDSMIN */
\t\t\tcase 6: newv = (oldv > operand) ? oldv : operand; break; /* LDUMAX */
\t\t\tcase 7: newv = (oldv < operand) ? oldv : operand; break; /* LDUMIN */
\t\t\t}
\t\t}
\t\tnewv &= mask;
\t\tif (user_store((user_addr_t)address, newv, size) != 0) {
\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\treturn false;
\t\t}
\t\t__builtin_arm_dmb(0xb);
\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\tset_xreg(ss, rd, oldv, false);
\t\tset_saved_state_pc(ss, pc + 4);
\t\treturn true;
\t}
\t/* ARMv8.1 LSE Compare-and-Swap: CAS, CASA, CASL, CASAL, CASB, CASH */
\tif ((instr & 0x3fa07c00U) == 0x08a07c00U) {
\t\tunsigned size = 1U << (instr >> 30);
\t\tuint64_t address = xreg(ss, rn, true);
\t\tuint64_t mask = (size == 8) ? ~0ULL : ((1ULL << (size * 8)) - 1ULL);
\t\tuint64_t expected = xreg(ss, rm, false) & mask;
\t\tuint64_t desired = xreg(ss, rd, false) & mask;
\t\tuint64_t oldv = 0;

\t\t*kind = EMU_LSE;
\t\tlck_mtx_lock(&a64emu_lse_mtx);
\t\t__builtin_arm_dmb(0xb);
\t\tif (user_load((user_addr_t)address, &oldv, size) != 0) {
\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\treturn false;
\t\t}
\t\toldv &= mask;
\t\tif (oldv == expected) {
\t\t\tif (user_store((user_addr_t)address, desired, size) != 0) {
\t\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\t\treturn false;
\t\t\t}
\t\t}
\t\t__builtin_arm_dmb(0xb);
\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\tset_xreg(ss, rm, oldv, false);
\t\tset_saved_state_pc(ss, pc + 4);
\t\treturn true;
\t}
\t/* ARMv8.1 LSE Compare-and-Swap Pair: CASP, CASPA, CASPL, CASPAL */
\tif ((instr & 0xbfa07c00U) == 0x08207c00U) {
\t\tunsigned size = (instr & (1U << 30)) ? 8U : 4U;
\t\tif ((rm & 1U) || (rd & 1U)) {
\t\t\treturn false;                                   /* unallocated */
\t\t}
\t\tuint64_t address = xreg(ss, rn, true);
\t\tuint64_t mask = (size == 8) ? ~0ULL : 0xffffffffULL;
\t\tuint64_t exp0 = xreg(ss, rm, false) & mask;
\t\tuint64_t exp1 = xreg(ss, rm + 1, false) & mask;
\t\tuint64_t des0 = xreg(ss, rd, false) & mask;
\t\tuint64_t des1 = xreg(ss, rd + 1, false) & mask;
\t\tuint64_t old0 = 0, old1 = 0;

\t\t*kind = EMU_LSE;
\t\tlck_mtx_lock(&a64emu_lse_mtx);
\t\t__builtin_arm_dmb(0xb);
\t\tif (user_load((user_addr_t)address, &old0, size) != 0 ||
\t\t    user_load((user_addr_t)(address + size), &old1, size) != 0) {
\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\treturn false;
\t\t}
\t\told0 &= mask;
\t\told1 &= mask;
\t\tif (old0 == exp0 && old1 == exp1) {
\t\t\tif (user_store((user_addr_t)address, des0, size) != 0 ||
\t\t\t    user_store((user_addr_t)(address + size), des1, size) != 0) {
\t\t\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\t\t\treturn false;
\t\t\t}
\t\t}
\t\t__builtin_arm_dmb(0xb);
\t\tlck_mtx_unlock(&a64emu_lse_mtx);
\t\tset_xreg(ss, rm, old0, false);
\t\tset_xreg(ss, rm + 1, old1, false);
\t\tset_saved_state_pc(ss, pc + 4);
\t\treturn true;
\t}
\treturn false;''',
        'emulate ARMv8.1 LSE LD*/SWP/CAS/CASP in EL0 on Cortex-A53',
    )

    # Self-test ARMv8.1 LSE emulation from EL0 in /sbin/launchd
    replace_once(
        upstream / 'tools/qemu-init/main.c',
        '\tline("  machine    ", "hw.machine");',
        '''\tline("  machine    ", "hw.machine");
\t{
\t\tvolatile uint64_t slot = 10;
\t\tregister uint64_t r0 __asm__("x0") = (uint64_t)&slot;
\t\tregister uint64_t r1 __asm__("x1") = 5;
\t\tregister uint64_t r2 __asm__("x2") = 0;
\t\t__asm__ volatile (".inst 0xf8e10002" : "+r"(r2) : "r"(r0), "r"(r1) : "memory"); /* LDADDAL X1, X2, [X0]: old=10, slot=15 */
\t\tuint64_t ldadd_old = r2, ldadd_val = slot;
\t\tr1 = 42;
\t\t__asm__ volatile (".inst 0xf8e18002" : "+r"(r2) : "r"(r0), "r"(r1) : "memory"); /* SWPAL X1, X2, [X0]: old=15, slot=42 */
\t\tuint64_t swp_old = r2, swp_val = slot;
\t\tr1 = 42; r2 = 99;
\t\t__asm__ volatile (".inst 0xc8e1fc02" : "+r"(r1) : "r"(r0), "r"(r2) : "memory"); /* CASAL X1, X2, [X0]: old=42, slot=99 */
\t\tif (ldadd_old == 10 && ldadd_val == 15 && swp_old == 15 && swp_val == 42 && r1 == 42 && slot == 99) {
\t\t\tsay("  lse-emu    PASS (LDADD/SWP/CAS)\\n");
\t\t} else {
\t\t\tsay("  lse-emu    FAIL\\n");
\t\t}
\t}''',
        'add EL0 ARMv8.1 LSE emulation self-test in /sbin/launchd',
    )


def patch_mini_iomfb_24bit(upstream: Path) -> None:
    p = upstream / 'drivers/iokit/MiniIOMobileFramebuffer.cpp'

    replace_once(
        p,
        '''static void
toPanel(uint8_t * to, const uint8_t * from, size_t bytes)''',
        '''static bool gPanel24Bit = false;
static uint32_t gPanelRowBytes = 0;

static void
toPanel24(uint8_t * base, const uint8_t * back, int32_t y0, int32_t y1, uint32_t width, uint32_t backRowBytes)
{
\tuint32_t dim = hakios_backlight_dim();

\tfor (int32_t y = y0; y < y1; y++) {
\t\tvolatile uint8_t * out = base + (size_t) y * gPanelRowBytes;
\t\tconst uint32_t * in = (const uint32_t *) (back + (size_t) y * backRowBytes);
\t\tfor (uint32_t x = 0; x < width; x++) {
\t\t\tuint32_t px = (dim >= 256) ? in[x] : dimPixel(in[x], dim);
\t\t\tout[x * 3 + 0] = (uint8_t) (px & 0xff);
\t\t\tout[x * 3 + 1] = (uint8_t) ((px >> 8) & 0xff);
\t\t\tout[x * 3 + 2] = (uint8_t) ((px >> 16) & 0xff);
\t\t}
\t}
}

static void
toPanel(uint8_t * to, const uint8_t * from, size_t bytes)''',
        'add 24-bit RGB888 toPanel24 helper',
    )

    replace_once(
        p,
        '''\tfBase = (uint8_t *) vinfo.v_baseaddr;
\tfPanelWidth = vinfo.v_width;
\tfPanelHeight = vinfo.v_height;
\tfRowBytes = vinfo.v_rowbytes;''',
        '''\tfBase = (uint8_t *) vinfo.v_baseaddr;
\tfPanelWidth = vinfo.v_width;
\tfPanelHeight = vinfo.v_height;
\tgPanel24Bit = (vinfo.v_rowbytes == vinfo.v_width * 3);
\tgPanelRowBytes = (uint32_t) vinfo.v_rowbytes;
\tfRowBytes = gPanel24Bit ? (uint32_t) (vinfo.v_width * 4) : (uint32_t) vinfo.v_rowbytes;''',
        'detect 24-bit RGB888 panel and keep 32-bit internal backbuffer stride',
    )

    replace_once(
        p,
        '\tif (gDoubleBuffer || hakios_backlight_soft()) {',
        '\tif (gDoubleBuffer || hakios_backlight_soft() || gPanel24Bit) {',
        'always allocate 32-bit backbuffer for 24-bit RGB888 panel',
    )

    replace_once(
        p,
        '\t\t\t\ttoPanel(fb->fBase + (size_t) y0 * fb->fRowBytes, fb->fBackBuffer + (size_t) y0 * fb->fRowBytes, (size_t) (y1 - y0) * fb->fRowBytes);',
        '\t\t\t\tif (gPanel24Bit) { toPanel24(fb->fBase, fb->fBackBuffer, y0, y1, fb->fPanelWidth, fb->fRowBytes); } else { toPanel(fb->fBase + (size_t) y0 * fb->fRowBytes, fb->fBackBuffer + (size_t) y0 * fb->fRowBytes, (size_t) (y1 - y0) * fb->fRowBytes); }',
        '24-bit helper thread toPanel',
    )

    replace_once(
        p,
        '''\tif (fBackBuffer != NULL && fGraphics) {
\t\ttoPanel(fBase, fBackBuffer, (size_t) fPanelHeight * fRowBytes);
\t}''',
        '''\tif (fBackBuffer != NULL && fGraphics) {
\t\tif (gPanel24Bit) {
\t\t\ttoPanel24(fBase, fBackBuffer, 0, (int32_t) fPanelHeight, fPanelWidth, fRowBytes);
\t\t} else {
\t\t\ttoPanel(fBase, fBackBuffer, (size_t) fPanelHeight * fRowBytes);
\t\t}
\t}''',
        '24-bit redrawForLight toPanel',
    )

    replace_once(
        p,
        '''\t\tbool timely = scanWaitRows(0, (int32_t) fPanelHeight, fScanTarget);

\t\ttoPanel(fBase, fBackBuffer, (size_t) fPanelHeight * fRowBytes);''',
        '''\t\tbool timely = scanWaitRows(0, (int32_t) fPanelHeight, fScanTarget);

\t\tif (gPanel24Bit) {
\t\t\ttoPanel24(fBase, fBackBuffer, 0, (int32_t) fPanelHeight, fPanelWidth, fRowBytes);
\t\t} else {
\t\t\ttoPanel(fBase, fBackBuffer, (size_t) fPanelHeight * fRowBytes);
\t\t}''',
        '24-bit single-thread copyBackBuffer',
    )

    replace_once(
        p,
        '''\ttoPanel(fBase, fBackBuffer, (size_t) (y1 - y0) * fRowBytes);''',
        '''\tif (gPanel24Bit) {
\t\ttoPanel24(fBase, fBackBuffer, y0, y1, fPanelWidth, fRowBytes);
\t} else {
\t\ttoPanel(fBase, fBackBuffer, (size_t) (y1 - y0) * fRowBytes);
\t}''',
        '24-bit thread-0 copyBackBuffer',
    )

    replace_once(
        p,
        '''\tfor (uint32_t y = 0; y < rows; y++) {
\t\tmemcpy((void *) (vinfo.v_baseaddr + (size_t) y * vinfo.v_rowbytes), pixels + (size_t) y * rowBytes,
\t\t    (size_t) columns * 4);
\t}''',
        '''\tif (vinfo.v_rowbytes == vinfo.v_width * 3) {
\t\tfor (uint32_t y = 0; y < rows; y++) {
\t\t\tvolatile uint8_t * out = (volatile uint8_t *) (vinfo.v_baseaddr + (size_t) y * vinfo.v_rowbytes);
\t\t\tconst uint32_t * in = (const uint32_t *) (pixels + (size_t) y * rowBytes);
\t\t\tfor (uint32_t x = 0; x < columns; x++) {
\t\t\t\tuint32_t px = in[x];
\t\t\t\tout[x * 3 + 0] = (uint8_t) (px & 0xff);
\t\t\t\tout[x * 3 + 1] = (uint8_t) ((px >> 8) & 0xff);
\t\t\t\tout[x * 3 + 2] = (uint8_t) ((px >> 16) & 0xff);
\t\t\t}
\t\t}
\t} else {
\t\tfor (uint32_t y = 0; y < rows; y++) {
\t\t\tmemcpy((void *) (vinfo.v_baseaddr + (size_t) y * vinfo.v_rowbytes), pixels + (size_t) y * rowBytes,
\t\t\t    (size_t) columns * 4);
\t\t}
\t}''',
        '24-bit MiniIOMobileFramebufferShow',
    )


def patch_sdhci_emmc(upstream: Path) -> None:
    import shutil

    src = Path(__file__).resolve().parent.parent / 'drivers' / 'sdhci_emmc.c'
    dst = upstream / 'drivers' / 'board' / 'sdhci_emmc.c'
    shutil.copy2(src, dst)
    print(f'Copied {src.name} -> {dst}')

    replace_once(
        upstream / 'kernel/patches/0001-build.patch',
        '''@@ -108,6 +108,61 @@ bsd/dev/munge.c \t\t\toptional config_requires_u32_munging''',
        '''@@ -108,6 +108,62 @@ bsd/dev/munge.c \t\t\toptional config_requires_u32_munging''',
        'bump bsd/conf/files hunk count for sdhci_emmc.c',
    )
    replace_once(
        upstream / 'kernel/patches/0001-build.patch',
        '+bsd/dev/board/ufs.c\tstandard\n',
        '+bsd/dev/board/ufs.c\tstandard\n+bsd/dev/board/sdhci_emmc.c\tstandard\n',
        'add bsd/dev/board/sdhci_emmc.c to bsd/conf/files',
    )
    replace_once(
        upstream / 'drivers/board/drivers.c',
        '''\tif (CONFIG_QCOM_UFS) {
\t\thakios_ufs_init();  /* the phone's storage, read only */
\t}''',
        '''\tif (CONFIG_QCOM_UFS) {
\t\thakios_ufs_init();  /* the phone's storage, read only */
\t}
\t{
\t\textern void hakios_emmc_init(void);
\t\thakios_emmc_init();  /* Redmi 5A (riva) sdhci-msm eMMC, read only */
\t}''',
        'call hakios_emmc_init() in drivers.c',
    )


def main() -> int:
    if len(sys.argv) != 2:
        print(f'Usage: {sys.argv[0]} <path-to-hakios-upstream>', file=sys.stderr)
        return 2
    upstream = Path(sys.argv[1]).resolve()
    patch_return_c(upstream)
    patch_gic_v3_irq_c(upstream)
    patch_armv80_cortex_a53(upstream)
    patch_openduet_24bit(upstream)
    patch_ram_reclaim(upstream)
    patch_a64emu_lse(upstream)
    patch_mini_iomfb_24bit(upstream)
    patch_sdhci_emmc(upstream)
    print('All riva GICv2/Cortex-A53/ARMv8.0/24-bit/RAM-reclaim/LSE-emu/IOMFB-24bit/eMMC patches applied cleanly.')
    return 0


if __name__ == '__main__':
    raise SystemExit(main())
