#include "system/includes.h"
#include "app_config.h"
#include "port_boot_key.h"

/* ==================== 可配置项 ==================== */

/* 检测脚：改成你板子上实际接按键 / 跳线 / 测试点的 IO。
 * 注意不要与 PB06（指示灯）、PB09（WS2812B）冲突。 */
#ifndef CFG_BOOT_KEY_PIN
#define CFG_BOOT_KEY_PIN            IO_PORTB_08
#endif

/* 触发极性：0 = 低电平（下拉）进 boot；1 = 高电平进 boot */
#define CFG_BOOT_KEY_ACTIVE         0

/* 上电后等电平稳定的时间（ms） */
#define CFG_BOOT_KEY_SETTLE_MS      8

/* 二次确认间隔（ms），防止上电毛刺误触发 */
#define CFG_BOOT_KEY_CONFIRM_MS     4

/* 是否打印诊断日志 */
#define CFG_BOOT_KEY_LOG            1

/* ==================== ROM 接口 ==================== */

/* 写 RAM 0x800 的 8 字节 boot tag，ROM 启动时读它决定进哪个模式。
 * 2 = UPGRADE_USB_SOFT_KEY（与 msd_upgrade.c 里一致）。 */
extern void nvram_set_boot_state(u32 state);
extern void ram_protect_close(void);
extern void hw_mmu_disable(void);
extern void p33_soft_reset(void);

#define BOOT_STATE_USB              2

/*
 * 进 USB boot。
 *
 * 顺序不能改：
 *   1. 关中断          —— 防止复位前被打断
 *   2. 关 RAM 保护     —— 否则复位后 RAM 0x800 的 tag 可能读不到
 *   3. 关 MMU
 *   4. 写 boot tag
 *   5. 软复位
 *
 * 函数放在 .volatile_ram_code 段，避免复位瞬间代码失效。
 * 与 SDK 的 go_mask_usb_updata()（msd_upgrade.c:24）等价。
 */
AT(.volatile_ram_code)
void port_boot_enter_usb(void)
{
    local_irq_disable();
    ram_protect_close();
    hw_mmu_disable();
    nvram_set_boot_state(BOOT_STATE_USB);
    p33_soft_reset();

    while (1) {
        /* 复位从这里开始生效，走不到这里 */
    }
}

/* ==================== 入口 ==================== */

void boot_key_check(void)
{
    int first, second;

    /* 上拉输入。内部上拉是关键：脚悬空时读到 1，不会误进 boot，
     * 只有外部真的拉低才触发。 */
    gpio_set_die(CFG_BOOT_KEY_PIN, 1);
    gpio_set_direction(CFG_BOOT_KEY_PIN, 1);        /* 1 = 输入 */
    gpio_set_pull_down(CFG_BOOT_KEY_PIN, 0);
    gpio_set_pull_up(CFG_BOOT_KEY_PIN, 1);

    delay(CFG_BOOT_KEY_SETTLE_MS);

    first = gpio_read(CFG_BOOT_KEY_PIN);
    if (first != CFG_BOOT_KEY_ACTIVE) {
#if CFG_BOOT_KEY_LOG
        printf(">>>[BOOT_KEY] level=%d, normal boot\n", first);
#endif
        return;
    }

    delay(CFG_BOOT_KEY_CONFIRM_MS);
    second = gpio_read(CFG_BOOT_KEY_PIN);

#if CFG_BOOT_KEY_LOG
    printf(">>>[BOOT_KEY] level=%d/%d, %s\n", first, second,
           (second == CFG_BOOT_KEY_ACTIVE) ? "enter USB boot" : "glitch ignored");
#endif

    if (second == CFG_BOOT_KEY_ACTIVE) {
        port_boot_enter_usb();
    }
}