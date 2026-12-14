/*
 * Minimal read-only Qualcomm sdhci-msm eMMC driver for Xiaomi Redmi 5A (riva, MSM8917).
 *
 * Uses the already-initialized eMMC controller at 0x07824900 (clocked and left in TRAN
 * state by Little Kernel) in pure PIO mode (CMD17 READ_SINGLE_BLOCK via BUFFER_DATA_PORT).
 *
 * 100% READ-ONLY BY CONSTRUCTION: no write commands exist in this file.
 * Parses the GPT at LBA 1..33 and publishes /dev/emmc_<name> and /dev/remmc_<name>
 * so HakiOS APFS root_apfs=emmc_<name> can mount directly from internal eMMC.
 */

#include <kern/clock.h>
#include <kern/kalloc.h>
#include <kern/locks.h>
#include <libkern/libkern.h>
#include <mach/mach_types.h>
#include <mach/vm_param.h>
#include <miscfs/devfs/devfs.h>
#include <pexpert/pexpert.h>
#include <sys/buf.h>
#include <sys/conf.h>
#include <sys/disk.h>
#include <sys/errno.h>
#include <sys/fcntl.h>
#include <sys/proc.h>
#include <sys/systm.h>
#include <sys/uio.h>
#include <vm/pmap.h>
#include "board.h"

extern vm_offset_t ml_io_map(vm_offset_t phys_addr, vm_size_t size);

#define EMMC_GCC_SDCC1_PA       0x01842000ULL
#define EMMC_GCC_CMD_RCGR_OFF   0x04ULL
#define EMMC_GCC_CFG_RCGR_OFF   0x08ULL
#define EMMC_GCC_M_OFF          0x0CULL
#define EMMC_GCC_N_OFF          0x10ULL
#define EMMC_GCC_D_OFF          0x14ULL
#define EMMC_GCC_APPS_CBCR_OFF  0x18ULL
#define EMMC_GCC_AHB_CBCR_OFF   0x1CULL
#define EMMC_MSM_PA             0x07824000ULL
#define EMMC_SDHCI_OFF          0x900ULL
#define EMMC_MMIO_SIZE          0x1000ULL
#define EMMC_SECTOR_SIZE        512U
#define EMMC_MAX_PARTS          64

/* Standard SDHCI 3.0 register offsets */
#define SDHCI_BLOCK_SIZE        0x04
#define SDHCI_BLOCK_COUNT       0x06
#define SDHCI_ARGUMENT          0x08
#define SDHCI_TRANSFER_MODE     0x0C
#define SDHCI_COMMAND           0x0E
#define SDHCI_RESPONSE0         0x10
#define SDHCI_BUFFER_DATA_PORT  0x20
#define SDHCI_PRESENT_STATE     0x24
#define SDHCI_HOST_CONTROL      0x28
#define SDHCI_POWER_CONTROL     0x29
#define SDHCI_CLOCK_CONTROL     0x2C
#define SDHCI_TIMEOUT_CONTROL   0x2E
#define SDHCI_SOFTWARE_RESET    0x2F
#define SDHCI_INT_STATUS        0x30
#define SDHCI_ERR_INT_STATUS    0x32
#define SDHCI_INT_ENABLE        0x34
#define SDHCI_ERR_INT_ENABLE    0x36
#define SDHCI_SIGNAL_ENABLE     0x38
#define SDHCI_ERR_SIGNAL_ENABLE 0x3A
#define SDHCI_CAPABILITIES      0x40
#define SDHCI_HOST_VERSION      0xFE

#define SDHCI_STATE_CMD_INHIBIT (1U << 0)
#define SDHCI_STATE_DAT_INHIBIT (1U << 1)

#define SDHCI_INT_CMD_COMPLETE  (1U << 0)
#define SDHCI_INT_XFER_COMPLETE (1U << 1)
#define SDHCI_INT_BUF_RD_READY  (1U << 5)
#define SDHCI_INT_ERROR         (1U << 15)

#define SDHCI_TRNS_READ         (1U << 4)
#define SDHCI_CMD_RESP_48       0x02U
#define SDHCI_CMD_CRC_CHK       0x08U
#define SDHCI_CMD_IDX_CHK       0x10U
#define SDHCI_CMD_DATA          0x20U

struct emmc_part {
	char name[40];
	uint64_t first_lba;
	uint64_t last_lba;
	uint64_t sectors;
	uint32_t bsize;
};

static LCK_GRP_DECLARE(emmc_lck_grp, "hakios-emmc");
static LCK_MTX_DECLARE(emmc_lock, &emmc_lck_grp);

static vm_offset_t emmc_gcc_base;
static vm_offset_t emmc_base;
static bool emmc_ready;
static struct emmc_part emmc_parts[EMMC_MAX_PARTS];
static uint32_t emmc_part_count;
static int emmc_bmajor = -1, emmc_cmajor = -1;

static inline uint32_t
rd32(uint32_t off)
{
	uint32_t v = *(volatile uint32_t *)(emmc_base + off);
	__builtin_arm_dsb(0xf);
	return v;
}

static inline void
wr32(uint32_t off, uint32_t v)
{
	__builtin_arm_dsb(0xf);
	*(volatile uint32_t *)(emmc_base + off) = v;
	__builtin_arm_dsb(0xf);
}

static inline uint64_t
emmc_deadline_us(uint64_t usec)
{
	uint64_t ticks = 0;
	nanoseconds_to_absolutetime(usec * 1000ULL, &ticks);
	return mach_absolute_time() + ticks;
}

static void
emmc_reset_lines(void)
{
	uint32_t v = rd32(SDHCI_CLOCK_CONTROL);
	wr32(SDHCI_CLOCK_CONTROL, v | (0x06U << 24)); /* SW_RESET CMD + DAT at byte 0x2F */
	uint64_t dl = emmc_deadline_us(50000);
	while (mach_absolute_time() < dl) {
		if (((rd32(SDHCI_CLOCK_CONTROL) >> 24) & 0x06U) == 0) {
			break;
		}
		__asm__ volatile ("yield");
	}
}

static void
emmc_set_clock(uint16_t div_val)
{
	/* Disable SD clock first, keep internal clock enabled */
	uint32_t clk = rd32(SDHCI_CLOCK_CONTROL) & 0xFFFF0000U;
	wr32(SDHCI_CLOCK_CONTROL, clk | 0x01U);
	uint64_t dl = emmc_deadline_us(50000);
	while (mach_absolute_time() < dl) {
		if (rd32(SDHCI_CLOCK_CONTROL) & 0x02U) {
			break;
		}
		__asm__ volatile ("yield");
	}
	/* SDHCI 3.0 10-bit divider: bits [7:0] -> [15:8], bits [9:8] -> [7:6] */
	uint16_t reg = (uint16_t)(((div_val & 0xFFU) << 8) | (((div_val >> 8) & 0x03U) << 6) | 0x01U);
	wr32(SDHCI_CLOCK_CONTROL, clk | reg);
	dl = emmc_deadline_us(50000);
	while (mach_absolute_time() < dl) {
		if (rd32(SDHCI_CLOCK_CONTROL) & 0x02U) {
			break;
		}
		__asm__ volatile ("yield");
	}
	wr32(SDHCI_CLOCK_CONTROL, clk | reg | 0x04U); /* SD_CLK_EN */
}

static uint32_t emmc_last_istat;

static int
emmc_send_cmd(uint32_t idx, uint32_t arg, uint32_t flags, uint32_t *resp0)
{
	uint64_t dl = emmc_deadline_us(100000);
	while (mach_absolute_time() < dl) {
		if ((rd32(SDHCI_PRESENT_STATE) & SDHCI_STATE_CMD_INHIBIT) == 0) {
			break;
		}
		__asm__ volatile ("yield");
	}
	emmc_last_istat = 0;
	wr32(SDHCI_INT_STATUS, 0xFFFFFFFFU);
	wr32(SDHCI_INT_ENABLE, 0xFFFF0033U);
	wr32(SDHCI_SIGNAL_ENABLE, 0x00000000U);
	wr32(SDHCI_ARGUMENT, arg);
	uint32_t cmd = ((idx & 0x3FU) << 8) | flags;
	wr32(SDHCI_TRANSFER_MODE, cmd << 16);

	dl = emmc_deadline_us(100000);
	while (mach_absolute_time() < dl) {
		uint32_t istat = rd32(SDHCI_INT_STATUS);
		if (istat & SDHCI_INT_ERROR) {
			emmc_last_istat = istat;
			wr32(SDHCI_INT_STATUS, istat);
			emmc_reset_lines();
			return EIO;
		}
		if (istat & SDHCI_INT_CMD_COMPLETE) {
			emmc_last_istat = istat;
			wr32(SDHCI_INT_STATUS, SDHCI_INT_CMD_COMPLETE);
			if (resp0 != NULL) {
				*resp0 = rd32(SDHCI_RESPONSE0);
			}
			return 0;
		}
		__asm__ volatile ("yield");
	}
	emmc_last_istat = rd32(SDHCI_INT_STATUS);
	emmc_reset_lines();
	return ETIMEDOUT;
}

static void
emmc_set_gcc_rate(bool init_400khz)
{
	if (emmc_gcc_base == 0) {
		return;
	}
	volatile uint32_t *cmd_rcgr = (volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_CMD_RCGR_OFF);
	volatile uint32_t *cfg_rcgr = (volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_CFG_RCGR_OFF);
	volatile uint32_t *reg_m    = (volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_M_OFF);
	volatile uint32_t *reg_n    = (volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_N_OFF);
	volatile uint32_t *reg_d    = (volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_D_OFF);

	if (init_400khz) {
		/* XO (19.2 MHz, SRC_SEL=0) / 12 (SRC_DIV=23) * (1/4) (MODE=2 dual-edge M=1,N=4,D=2) = 400 kHz */
		*reg_m = 1U;
		*reg_n = (~(4U - 1U)) & 0xFFU;
		*reg_d = (~(2U * 2U)) & 0xFFU;
		*cfg_rcgr = (2U << 12) | 23U;
	} else {
		/* XO (19.2 MHz, SRC_SEL=0) direct bypass (MODE=0, SRC_DIV=1) = 19.2 MHz */
		*reg_m = 0U;
		*reg_n = 0U;
		*reg_d = 0U;
		*cfg_rcgr = 0x00000001U;
	}
	__builtin_arm_dsb(0xf);
	*cmd_rcgr = (*cmd_rcgr) | 1U; /* UPDATE */
	__builtin_arm_dsb(0xf);
	uint64_t dl = emmc_deadline_us(50000);
	while (mach_absolute_time() < dl) {
		if (((*cmd_rcgr) & 1U) == 0) {
			break;
		}
		__asm__ volatile ("yield");
	}
}

static int
emmc_card_init(void)
{
	uint32_t resp = 0;

	/* Full SDHCI_RESET_ALL (0x01 at byte 0x2F) to clear any LK HS200/DLL/CQE state */
	wr32(SDHCI_CLOCK_CONTROL, (rd32(SDHCI_CLOCK_CONTROL) & 0x00FFFFFFU) | (0x01U << 24));
	uint64_t rdl = emmc_deadline_us(50000);
	while (mach_absolute_time() < rdl) {
		if (((rd32(SDHCI_CLOCK_CONTROL) >> 24) & 0x01U) == 0) {
			break;
		}
		__asm__ volatile ("yield");
	}
	/* Re-apply BUS_POWER=0x0B (1.8V + ON) and ACK Qualcomm CORE_PWRCTL */
	volatile uint32_t *msm_pwrctl_stat = (volatile uint32_t *)((emmc_base - EMMC_SDHCI_OFF) + 0xDC);
	volatile uint32_t *msm_pwrctl_clr  = (volatile uint32_t *)((emmc_base - EMMC_SDHCI_OFF) + 0xE4);
	volatile uint32_t *msm_pwrctl_ctl  = (volatile uint32_t *)((emmc_base - EMMC_SDHCI_OFF) + 0xE8);
	wr32(SDHCI_HOST_CONTROL, 0x00000B00U); /* 1-bit, non-HS, PWR=0x0B (1.8V + ON) */
	uint64_t pdl = emmc_deadline_us(50000);
	while (mach_absolute_time() < pdl) {
		uint32_t ps = *msm_pwrctl_stat;
		if (ps != 0) {
			*msm_pwrctl_clr = ps;
			__builtin_arm_dsb(0xf);
			*msm_pwrctl_ctl = 0x1U;
			__builtin_arm_dsb(0xf);
			break;
		}
		__asm__ volatile ("yield");
	}

	/* Clear HS200/DLL tuning bits [4:0], set CORE_HC_MCLK_SEL_DFLT (2 << 8), keep 1.8V IO_PAD (1 << 16) */
	uint32_t vspec = rd32(0x10C);
	wr32(0x10C, (vspec & ~0x0000031FU) | (2U << 8) | (1U << 16));
	uint32_t acmd_hc2 = rd32(0x3C);
	wr32(0x3C, acmd_hc2 & ~0x00070000U); /* HOST_CONTROL2.UHS_MODE_SEL = 0 (legacy/DS) */
	emmc_set_gcc_rate(true);
	emmc_set_clock(0); /* pass GCC 400 kHz through */
	uint32_t rcgr_cmd = emmc_gcc_base ? *(volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_CMD_RCGR_OFF) : 0;
	uint32_t rcgr_cfg = emmc_gcc_base ? *(volatile uint32_t *)(emmc_gcc_base + EMMC_GCC_CFG_RCGR_OFF) : 0;
	printf("emmc: 400kHz rcgr_cmd=0x%x rcgr_cfg=0x%x vspec=0x%x clk=0x%x\n",
	    rcgr_cmd, rcgr_cfg, rd32(0x10C), rd32(SDHCI_CLOCK_CONTROL) & 0xFFFFU);

	/* Wake eMMC if LK left it in SLEEP state: CMD5 AWAKE (RCA 2 & 1), then CMD0(0xF0F0F0F0) PRE_IDLE */
	(void)emmc_send_cmd(5, 0x00020000U, 0x03 | SDHCI_CMD_CRC_CHK | SDHCI_CMD_IDX_CHK, &resp);
	(void)emmc_send_cmd(5, 0x00010000U, 0x03 | SDHCI_CMD_CRC_CHK | SDHCI_CMD_IDX_CHK, &resp);
	(void)emmc_send_cmd(0, 0xF0F0F0F0U, 0x00, NULL);
	uint64_t wd = emmc_deadline_us(5000);
	while (mach_absolute_time() < wd) {
		__asm__ volatile ("yield");
	}

	/* CMD0: GO_IDLE_STATE (no response) */
	if (emmc_send_cmd(0, 0, 0x00, NULL) != 0) {
		printf("emmc: CMD0 failed istat=0x%x\n", emmc_last_istat);
		return EIO;
	}
	wd = emmc_deadline_us(5000);
	while (mach_absolute_time() < wd) {
		__asm__ volatile ("yield");
	}

	/* CMD1: SEND_OP_COND (R3: 48-bit resp, no CRC/IDX check) until card ready (bit 31) */
	uint64_t dl = emmc_deadline_us(1000000);
	bool ready = false;
	int cmd1_err = 0;
	while (mach_absolute_time() < dl) {
		cmd1_err = emmc_send_cmd(1, 0x40FF8080U, SDHCI_CMD_RESP_48, &resp);
		if (cmd1_err == 0 && (resp & 0x80000000U)) {
			ready = true;
			break;
		}
		uint64_t w = emmc_deadline_us(2000);
		while (mach_absolute_time() < w) {
			__asm__ volatile ("yield");
		}
	}
	if (!ready) {
		printf("emmc: CMD1 timeout err=%d resp=0x%x last_istat=0x%x pstate=0x%x\n",
		    cmd1_err, resp, emmc_last_istat, rd32(SDHCI_PRESENT_STATE));
		return ETIMEDOUT;
	}

	/* CMD2: ALL_SEND_CID (R2: 136-bit resp = 0x01 | CRC_CHK) */
	if (emmc_send_cmd(2, 0, 0x09, &resp) != 0) {
		printf("emmc: CMD2 failed\n");
		return EIO;
	}

	/* CMD3: SET_RELATIVE_ADDR (RCA = 1, R1) */
	if (emmc_send_cmd(3, 0x00010000U, SDHCI_CMD_RESP_48 | SDHCI_CMD_CRC_CHK | SDHCI_CMD_IDX_CHK, &resp) != 0) {
		printf("emmc: CMD3 failed\n");
		return EIO;
	}

	/* CMD7: SELECT_CARD (RCA = 1, R1b = 0x03 | CRC_CHK | IDX_CHK) -> TRAN state */
	if (emmc_send_cmd(7, 0x00010000U, 0x03 | SDHCI_CMD_CRC_CHK | SDHCI_CMD_IDX_CHK, &resp) != 0) {
		printf("emmc: CMD7 failed\n");
		return EIO;
	}

	/* CMD16: SET_BLOCKLEN = 512 */
	if (emmc_send_cmd(16, EMMC_SECTOR_SIZE, SDHCI_CMD_RESP_48 | SDHCI_CMD_CRC_CHK | SDHCI_CMD_IDX_CHK, &resp) != 0) {
		printf("emmc: CMD16 failed\n");
		return EIO;
	}

	/* Switch GCC clock to 19.2 MHz XO bypass for fast, tuning-free data transfer */
	emmc_set_gcc_rate(false);
	emmc_set_clock(0);
	printf("emmc: card init OK (RCA=1, TRAN, 512B, 19.2 MHz)\n");
	return 0;
}

static int
emmc_read_sector_locked(uint64_t lba, uint8_t *dst)
{
	uint64_t dl;
	uint32_t istat;

	/* Wait for CMD and DAT lines idle (100 ms max) */
	dl = emmc_deadline_us(100000);
	while (mach_absolute_time() < dl) {
		if ((rd32(SDHCI_PRESENT_STATE) & (SDHCI_STATE_CMD_INHIBIT | SDHCI_STATE_DAT_INHIBIT)) == 0) {
			break;
		}
		__asm__ volatile ("yield");
	}
	if ((rd32(SDHCI_PRESENT_STATE) & (SDHCI_STATE_CMD_INHIBIT | SDHCI_STATE_DAT_INHIBIT)) != 0) {
		printf("emmc: busy timeout pstate=0x%x\n", rd32(SDHCI_PRESENT_STATE));
		emmc_reset_lines();
		return EBUSY;
	}

	/* All 32-bit aligned writes (Qualcomm sdhci-msm AHB requirement).
	 * Do NOT touch SDHCI_CLOCK_CONTROL (0x2C) -- LK already configured clocks and
	 * touching 0x2C triggers Qualcomm PWRCTL handshake stall on MSM8917. */
	wr32(SDHCI_INT_STATUS, 0xFFFFFFFFU);
	wr32(SDHCI_INT_ENABLE, 0xFFFF0033U);     /* ERR_EN=0xFFFF, NORM_EN=CMD|XFER|BUF_RD_READY */
	wr32(SDHCI_SIGNAL_ENABLE, 0x00000000U);  /* pure polling, no IRQ */

	if (lba == 1) {
		printf("emmc: sending CMD17 lba=1...\n");
	}
	/* PIO single-block read (512 bytes): combined 32-bit writes */
	wr32(SDHCI_BLOCK_SIZE, (1U << 16) | EMMC_SECTOR_SIZE);
	wr32(SDHCI_ARGUMENT, (uint32_t)lba);
	uint32_t cmd = (17U << 8) | SDHCI_CMD_DATA | SDHCI_CMD_IDX_CHK | SDHCI_CMD_CRC_CHK | SDHCI_CMD_RESP_48;
	wr32(SDHCI_TRANSFER_MODE, (cmd << 16) | SDHCI_TRNS_READ);

	/* Wait for CMD_COMPLETE (100 ms max) */
	dl = emmc_deadline_us(100000);
	bool cmd_ok = false;
	while (mach_absolute_time() < dl) {
		istat = rd32(SDHCI_INT_STATUS);
		if (istat & SDHCI_INT_ERROR) {
			printf("emmc: CMD17 lba=%llu cmd istat=0x%x pstate=0x%x\n",
			    (unsigned long long)lba, istat, rd32(SDHCI_PRESENT_STATE));
			wr32(SDHCI_INT_STATUS, istat);
			emmc_reset_lines();
			return EIO;
		}
		if (istat & SDHCI_INT_CMD_COMPLETE) {
			wr32(SDHCI_INT_STATUS, SDHCI_INT_CMD_COMPLETE);
			cmd_ok = true;
			break;
		}
		__asm__ volatile ("yield");
	}
	if (!cmd_ok) {
		printf("emmc: CMD17 lba=%llu cmd timeout istat=0x%x pstate=0x%x\n",
		    (unsigned long long)lba, rd32(SDHCI_INT_STATUS), rd32(SDHCI_PRESENT_STATE));
		emmc_reset_lines();
		return ETIMEDOUT;
	}
	if (lba == 1) {
		printf("emmc: CMD17 cmd_complete resp0=0x%x\n", rd32(SDHCI_RESPONSE0));
	}

	/* Wait for BUFFER_READ_READY (100 ms max) */
	dl = emmc_deadline_us(100000);
	bool buf_ok = false;
	while (mach_absolute_time() < dl) {
		istat = rd32(SDHCI_INT_STATUS);
		if (istat & SDHCI_INT_ERROR) {
			printf("emmc: CMD17 lba=%llu data istat=0x%x pstate=0x%x\n",
			    (unsigned long long)lba, istat, rd32(SDHCI_PRESENT_STATE));
			wr32(SDHCI_INT_STATUS, istat);
			emmc_reset_lines();
			return EIO;
		}
		if (istat & SDHCI_INT_BUF_RD_READY) {
			wr32(SDHCI_INT_STATUS, SDHCI_INT_BUF_RD_READY);
			buf_ok = true;
			break;
		}
		__asm__ volatile ("yield");
	}
	if (!buf_ok) {
		printf("emmc: CMD17 lba=%llu buf timeout istat=0x%x pstate=0x%x\n",
		    (unsigned long long)lba, rd32(SDHCI_INT_STATUS), rd32(SDHCI_PRESENT_STATE));
		emmc_reset_lines();
		return ETIMEDOUT;
	}

	/* Read 512 bytes (128 x 32-bit words) from BUFFER_DATA_PORT */
	uint32_t *words = (uint32_t *)dst;
	for (uint32_t i = 0; i < EMMC_SECTOR_SIZE / 4; i++) {
		words[i] = rd32(SDHCI_BUFFER_DATA_PORT);
	}

	/* Wait for TRANSFER_COMPLETE (100 ms max) */
	dl = emmc_deadline_us(100000);
	while (mach_absolute_time() < dl) {
		istat = rd32(SDHCI_INT_STATUS);
		if (istat & SDHCI_INT_XFER_COMPLETE) {
			wr32(SDHCI_INT_STATUS, SDHCI_INT_XFER_COMPLETE);
			break;
		}
		if (istat & SDHCI_INT_ERROR) {
			wr32(SDHCI_INT_STATUS, istat);
			emmc_reset_lines();
			return EIO;
		}
		__asm__ volatile ("yield");
	}
	return 0;
}

static int
emmc_read_bytes(uint32_t part_idx, uint64_t byte_off, void *dst, size_t len)
{
	struct emmc_part *pt = &emmc_parts[part_idx];
	uint64_t part_bytes = pt->sectors * EMMC_SECTOR_SIZE;
	uint8_t secbuf[EMMC_SECTOR_SIZE];
	uint8_t *out = (uint8_t *)dst;
	size_t done = 0;
	int err = 0;

	if (byte_off >= part_bytes) {
		return 0;
	}
	if (len > part_bytes - byte_off) {
		len = (size_t)(part_bytes - byte_off);
	}

	lck_mtx_lock(&emmc_lock);
	while (done < len) {
		uint64_t cur = byte_off + done;
		uint64_t lba = pt->first_lba + (cur / EMMC_SECTOR_SIZE);
		size_t off_in_sec = (size_t)(cur % EMMC_SECTOR_SIZE);
		size_t chunk = EMMC_SECTOR_SIZE - off_in_sec;
		if (chunk > len - done) {
			chunk = len - done;
		}
		if (off_in_sec == 0 && chunk == EMMC_SECTOR_SIZE && (((uintptr_t)(out + done) & 3) == 0)) {
			err = emmc_read_sector_locked(lba, out + done);
		} else {
			err = emmc_read_sector_locked(lba, secbuf);
			if (err == 0) {
				bcopy(secbuf + off_in_sec, out + done, chunk);
			}
		}
		if (err != 0) {
			break;
		}
		done += chunk;
	}
	lck_mtx_unlock(&emmc_lock);
	return err;
}

/* ---- BSD block/char device interface (read-only) ---- */

static int
emmc_open(dev_t dev, int flags, __unused int devtype, __unused proc_t p)
{
	uint32_t part = (uint32_t)minor(dev);
	if (!emmc_ready || part >= emmc_part_count) {
		return ENXIO;
	}
	if (flags & FWRITE) {
		return EROFS;
	}
	return 0;
}

static int
emmc_close(__unused dev_t dev, __unused int flags, __unused int devtype, __unused proc_t p)
{
	return 0;
}

static void
emmc_strategy(buf_t bp)
{
	uint32_t part = (uint32_t)minor(buf_device(bp));
	if (!emmc_ready || part >= emmc_part_count) {
		buf_seterror(bp, ENXIO);
		buf_biodone(bp);
		return;
	}
	if (!(buf_flags(bp) & B_READ)) {
		buf_seterror(bp, EROFS);
		buf_biodone(bp);
		return;
	}
	uint64_t byte_off = (uint64_t)buf_blkno(bp) * emmc_parts[part].bsize;
	size_t count = (size_t)buf_count(bp);
	caddr_t addr = NULL;
	if (buf_map_range(bp, &addr) != 0 || addr == NULL) {
		buf_seterror(bp, EIO);
		buf_setresid(bp, buf_count(bp));
		buf_biodone(bp);
		return;
	}
	int err = emmc_read_bytes(part, byte_off, addr, count);
	buf_unmap_range(bp);
	if (err != 0) {
		buf_seterror(bp, err);
		buf_setresid(bp, buf_count(bp));
	} else {
		buf_setresid(bp, 0);
	}
	buf_biodone(bp);
}

static int
emmc_ioctl(dev_t dev, u_long cmd, caddr_t data, __unused int fflag, __unused proc_t p)
{
	uint32_t part = (uint32_t)minor(dev);
	if (!emmc_ready || part >= emmc_part_count) {
		return ENXIO;
	}
	switch (cmd) {
	case DKIOCGETBLOCKSIZE:
		*(uint32_t *)data = emmc_parts[part].bsize;
		return 0;
	case DKIOCSETBLOCKSIZE: {
		uint32_t req = *(uint32_t *)data;
		if (req < 512 || req > 4096 || (req & (req - 1)) != 0) {
			return EINVAL;
		}
		emmc_parts[part].bsize = req;
		return 0;
	}
	case DKIOCGETPHYSICALBLOCKSIZE:
		*(uint32_t *)data = EMMC_SECTOR_SIZE;
		return 0;
	case DKIOCGETBLOCKCOUNT:
		*(uint64_t *)data = (emmc_parts[part].sectors * EMMC_SECTOR_SIZE) / emmc_parts[part].bsize;
		return 0;
	case DKIOCISWRITABLE:
		*(uint32_t *)data = 0;
		return 0;
	case DKIOCGETMAXBLOCKCOUNTREAD:
		*(uint64_t *)data = 128;
		return 0;
	default:
		return ENOTTY;
	}
}

static int
emmc_psize(dev_t dev)
{
	uint32_t part = (uint32_t)minor(dev);
	return (emmc_ready && part < emmc_part_count) ? (int)emmc_parts[part].bsize : -1;
}

static int
emmc_cread(dev_t dev, struct uio *uio, __unused int ioflag)
{
	uint32_t part = (uint32_t)minor(dev);
	if (!emmc_ready || part >= emmc_part_count) {
		return ENXIO;
	}
	if (uio_offset(uio) < 0) {
		return EINVAL;
	}
	uint64_t size = emmc_parts[part].sectors * EMMC_SECTOR_SIZE;
	uint8_t *bounce = kalloc_data(4096, Z_WAITOK);
	if (bounce == NULL) {
		return ENOMEM;
	}
	int err = 0;
	while (err == 0 && uio_resid(uio) > 0 && (uint64_t)uio_offset(uio) < size) {
		uint64_t off = (uint64_t)uio_offset(uio);
		size_t chunk = (size_t)uio_resid(uio);
		if (chunk > 4096) {
			chunk = 4096;
		}
		if (chunk > size - off) {
			chunk = (size_t)(size - off);
		}
		err = emmc_read_bytes(part, off, bounce, chunk);
		if (err == 0) {
			err = uiomove((caddr_t)bounce, (int)chunk, uio);
		}
	}
	kfree_data(bounce, 4096);
	return err;
}

static const struct bdevsw emmc_bdevsw = {
	.d_open     = emmc_open,
	.d_close    = emmc_close,
	.d_strategy = emmc_strategy,
	.d_ioctl    = emmc_ioctl,
	.d_dump     = eno_dump,
	.d_psize    = emmc_psize,
	.d_type     = D_DISK,
};

static const struct cdevsw emmc_cdevsw = {
	.d_open     = emmc_open,
	.d_close    = emmc_close,
	.d_read     = emmc_cread,
	.d_write    = eno_rdwrt,
	.d_ioctl    = emmc_ioctl,
	.d_stop     = eno_stop,
	.d_reset    = eno_reset,
	.d_ttys     = NULL,
	.d_select   = eno_select,
	.d_mmap     = eno_mmap,
	.d_strategy = eno_strat,
	.d_reserved_1 = eno_getc,
	.d_reserved_2 = eno_putc,
	.d_type     = D_DISK,
};

static uint64_t
le64(const uint8_t *p)
{
	uint64_t v = 0;
	for (int i = 7; i >= 0; i--) {
		v = (v << 8) | p[i];
	}
	return v;
}

static uint32_t
le32(const uint8_t *p)
{
	return (uint32_t)p[0] | ((uint32_t)p[1] << 8) | ((uint32_t)p[2] << 16) | ((uint32_t)p[3] << 24);
}

void
hakios_emmc_init(void)
{
	if (hakios_board() == NULL || strcmp(hakios_board()->name, "riva") != 0) {
		return;
	}

	/* Ensure GCC_SDCC1_APPS_CLK (0x01842018) and AHB_CLK (0x0184201C) are enabled */
	vm_offset_t gcc_base = ml_io_map(EMMC_GCC_SDCC1_PA, EMMC_MMIO_SIZE);
	emmc_gcc_base = gcc_base;
	uint32_t gcc_before = 0, gcc_after = 0;
	if (gcc_base != 0) {
		volatile uint32_t *apps_cbcr = (volatile uint32_t *)(gcc_base + EMMC_GCC_APPS_CBCR_OFF);
		volatile uint32_t *ahb_cbcr = (volatile uint32_t *)(gcc_base + EMMC_GCC_AHB_CBCR_OFF);
		gcc_before = *apps_cbcr;
		__builtin_arm_dsb(0xf);
		*ahb_cbcr = (*ahb_cbcr) | 1U;
		*apps_cbcr = gcc_before | 1U;
		__builtin_arm_dsb(0xf);
		uint64_t dl = emmc_deadline_us(50000);
		while (mach_absolute_time() < dl) {
			gcc_after = *apps_cbcr;
			if ((gcc_after & 0x80000000U) == 0) {
				break;
			}
			__asm__ volatile ("yield");
		}
	}

	vm_offset_t msm_base = ml_io_map(EMMC_MSM_PA, EMMC_MMIO_SIZE);
	if (msm_base == 0) {
		printf("emmc: ml_io_map(0x%llx) failed\n", (unsigned long long)EMMC_MSM_PA);
		return;
	}
	emmc_base = msm_base + EMMC_SDHCI_OFF;

	volatile uint32_t *msm_hc_mode = (volatile uint32_t *)(msm_base + 0x78);
	volatile uint32_t *msm_pwrctl_stat = (volatile uint32_t *)(msm_base + 0xDC);
	volatile uint32_t *msm_pwrctl_clr = (volatile uint32_t *)(msm_base + 0xE4);
	volatile uint32_t *msm_pwrctl_ctl = (volatile uint32_t *)(msm_base + 0xE8);

	uint32_t hc_before = *msm_hc_mode;
	uint32_t pwrctl_before = *msm_pwrctl_stat;
	__builtin_arm_dsb(0xf);

	/* 1. Enable SDHCI Host Controller Mode (HC_MODE_EN | FF_CLK_SW_RST_DIS) */
	if ((hc_before & 1U) == 0) {
		*msm_hc_mode = hc_before | 0x2001U;
		__builtin_arm_dsb(0xf);
	}
	/* 2. Acknowledge any pending Qualcomm power-control handshake */
	if (pwrctl_before != 0) {
		*msm_pwrctl_clr = pwrctl_before;
		__builtin_arm_dsb(0xf);
		*msm_pwrctl_ctl = 0x1U; /* CORE_PWRCTL_BUS_SUCCESS */
		__builtin_arm_dsb(0xf);
	}

	/* 3. Re-enable Bus Power (0x0B = 1.8V + ON) and 8-bit width (0x20) if HC_MODE reset them */
	uint32_t hctl_cur = rd32(SDHCI_HOST_CONTROL);
	if (((hctl_cur >> 8) & 0xFFU) == 0) {
		wr32(SDHCI_HOST_CONTROL, (hctl_cur & 0xFFFF00FFU) | (0x0BU << 8));
		uint64_t pdl = emmc_deadline_us(50000);
		while (mach_absolute_time() < pdl) {
			uint32_t ps = *msm_pwrctl_stat;
			if (ps != 0) {
				*msm_pwrctl_clr = ps;
				__builtin_arm_dsb(0xf);
				*msm_pwrctl_ctl = 0x1U;
				__builtin_arm_dsb(0xf);
				break;
			}
			__asm__ volatile ("yield");
		}
	}

	/* 4. Re-enable Internal Clock + SD Clock (bits 0 and 2 of CLOCK_CONTROL) */
	uint32_t clk_cur = rd32(SDHCI_CLOCK_CONTROL);
	if ((clk_cur & 0x05U) != 0x05U) {
		wr32(SDHCI_CLOCK_CONTROL, (clk_cur & 0xFFFF0000U) | (clk_cur & 0xFF00U) | 0x01U);
		uint64_t cdl = emmc_deadline_us(50000);
		while (mach_absolute_time() < cdl) {
			if (rd32(SDHCI_CLOCK_CONTROL) & 0x02U) {
				break;
			}
			__asm__ volatile ("yield");
		}
		wr32(SDHCI_CLOCK_CONTROL, rd32(SDHCI_CLOCK_CONTROL) | 0x04U);
	}

	uint32_t hc_after = *msm_hc_mode;
	uint32_t pwrctl_after = *msm_pwrctl_stat;

	uint32_t vspec = rd32(0x10C);
	uint16_t ver = (uint16_t)(rd32(0xFC) >> 16);
	uint32_t caps = rd32(SDHCI_CAPABILITIES);
	uint32_t pstate = rd32(SDHCI_PRESENT_STATE);
	uint32_t hctl = rd32(SDHCI_HOST_CONTROL);
	uint16_t clk = (uint16_t)(rd32(SDHCI_CLOCK_CONTROL) & 0xFFFFU);
	uint8_t pwr = (uint8_t)((hctl >> 8) & 0xFFU);
	printf("emmc: sdhci-msm ver=0x%x pstate=0x%x hctl=0x%x clk=0x%x pwr=0x%x\n",
	    ver, pstate, hctl, clk, pwr);
	printf("emmc: gcc=0x%x->0x%x hc=0x%x->0x%x pwrctl=0x%x->0x%x vspec=0x%x\n",
	    gcc_before, gcc_after, hc_before, hc_after, pwrctl_before, pwrctl_after, vspec);
	(void)caps;

	lck_mtx_lock(&emmc_lock);
	int err = emmc_card_init();
	uint8_t hdr[EMMC_SECTOR_SIZE];
	if (err == 0) {
		err = emmc_read_sector_locked(1, hdr);
	}
	lck_mtx_unlock(&emmc_lock);
	if (err != 0) {
		printf("emmc: failed to read GPT header (LBA 1): err=%d\n", err);
		return;
	}
	if (le64(hdr) != 0x5452415020494645ULL) { /* "EFI PART" */
		printf("emmc: LBA 1 signature=0x%llx (expected EFI PART)\n", (unsigned long long)le64(hdr));
		return;
	}

	uint64_t part_lba = le64(hdr + 72);
	uint32_t num_entries = le32(hdr + 80);
	uint32_t entry_size = le32(hdr + 84);
	if (entry_size < 128 || entry_size > EMMC_SECTOR_SIZE) {
		printf("emmc: unexpected GPT entry_size=%u\n", entry_size);
		return;
	}
	uint32_t entries_per_sec = EMMC_SECTOR_SIZE / entry_size;
	uint32_t total_secs = (num_entries + entries_per_sec - 1) / entries_per_sec;
	if (total_secs > 32) {
		total_secs = 32;
	}

	uint8_t sec[EMMC_SECTOR_SIZE];
	for (uint32_t s = 0; s < total_secs && emmc_part_count < EMMC_MAX_PARTS; s++) {
		lck_mtx_lock(&emmc_lock);
		err = emmc_read_sector_locked(part_lba + s, sec);
		lck_mtx_unlock(&emmc_lock);
		if (err != 0) {
			break;
		}
		for (uint32_t e = 0; e < entries_per_sec && emmc_part_count < EMMC_MAX_PARTS; e++) {
			const uint8_t *ent = sec + e * entry_size;
			uint64_t type_lo = le64(ent);
			uint64_t type_hi = le64(ent + 8);
			if (type_lo == 0 && type_hi == 0) {
				continue;
			}
			uint64_t first_lba = le64(ent + 32);
			uint64_t last_lba = le64(ent + 40);
			if (last_lba < first_lba) {
				continue;
			}
			struct emmc_part *pt = &emmc_parts[emmc_part_count];
			pt->first_lba = first_lba;
			pt->last_lba = last_lba;
			pt->sectors = (last_lba - first_lba) + 1;
			pt->bsize = EMMC_SECTOR_SIZE;
			uint32_t n = 0;
			for (uint32_t c = 0; c < 36 && n < sizeof(pt->name) - 1; c++) {
				uint16_t ch = (uint16_t)ent[56 + c * 2] | ((uint16_t)ent[56 + c * 2 + 1] << 8);
				if (ch == 0) {
					break;
				}
				if (ch >= 'A' && ch <= 'Z') {
					ch = (uint16_t)(ch - 'A' + 'a');
				}
				if ((ch >= 'a' && ch <= 'z') || (ch >= '0' && ch <= '9') || ch == '_' || ch == '-') {
					pt->name[n++] = (char)ch;
				}
			}
			pt->name[n] = '\0';
			if (n == 0) {
				snprintf(pt->name, sizeof(pt->name), "p%u", emmc_part_count);
			}
			emmc_part_count++;
		}
	}

	emmc_bmajor = bdevsw_add(-1, &emmc_bdevsw);
	emmc_cmajor = (emmc_bmajor < 0) ? -1 : cdevsw_add_with_bdev(-1, &emmc_cdevsw, emmc_bmajor);
	if (emmc_bmajor < 0 || emmc_cmajor < 0) {
		printf("emmc: failed to register bdevsw/cdevsw\n");
		return;
	}

	emmc_ready = true;
	for (uint32_t i = 0; i < emmc_part_count; i++) {
		devfs_make_node(makedev(emmc_bmajor, i), DEVFS_BLOCK, UID_ROOT, GID_OPERATOR, 0640,
		    "emmc_%s", emmc_parts[i].name);
		devfs_make_node(makedev(emmc_cmajor, i), DEVFS_CHAR, UID_ROOT, GID_OPERATOR, 0640,
		    "remmc_%s", emmc_parts[i].name);
	}

	printf("emmc: GPT OK, %u partitions published as /dev/emmc_*\n", emmc_part_count);
	for (uint32_t i = 0; i < emmc_part_count; i++) {
		uint64_t mb = (emmc_parts[i].sectors * EMMC_SECTOR_SIZE) >> 20;
		if (mb >= 32 || strcmp(emmc_parts[i].name, "boot") == 0 || strcmp(emmc_parts[i].name, "darwin") == 0) {
			printf("emmc:   %-14s lba=%llu..%llu (%llu MB)\n",
			    emmc_parts[i].name,
			    (unsigned long long)emmc_parts[i].first_lba,
			    (unsigned long long)emmc_parts[i].last_lba,
			    (unsigned long long)mb);
		}
	}
}
