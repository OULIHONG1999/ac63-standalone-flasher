#ifndef _PORT_BOOT_KEY_H_
#define _PORT_BOOT_KEY_H_

/*
 * 开机 BOOT 检测脚
 *
 * 在 board_init() 极早期调用：把 CFG_BOOT_KEY_PIN 配成上拉输入并采样，
 * 若被外部下拉（按键/跳线/上位机拉低），直接软复位进 USB boot，
 * 枚举 4C4A:3442，可被自研下载器接管。
 *
 * 不占用串口 DTR，不依赖下载器小板的断电动作。
 */
void boot_key_check(void);

/*
 * 主动进 USB boot（软复位）。
 *
 * 与 boot_key_check() 走同一套 ROM tag 机制，区别只是触发源：
 *   - boot_key_check(): 上电时读 IO
 *   - port_boot_enter_usb(): 运行期由 CDC 命令触发（发 "boot"）
 *
 * 注意：本函数会导致芯片复位，调用后不再返回。
 * 必须在任务上下文调用，不要在中断里直接调。
 */
void port_boot_enter_usb(void);

#endif /* _PORT_BOOT_KEY_H_ */