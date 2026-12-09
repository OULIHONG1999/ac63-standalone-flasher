#ifndef _PORT_CDC_H_
#define _PORT_CDC_H_

#include "typedef.h"
#include "../config.h"

void port_cdc_init(void);
void port_cdc_write(const u8 *buf, u32 len);
int  port_cdc_printf(const char *fmt, ...);

/* Makefile 里有 -Dprintf=cdc_printf，全工程 printf 都落到这里 */
int  cdc_printf(const char *fmt, ...);

/* 日志双写：
 * Makefile 的 DEFINES 里加了 -Dprintf=cdc_printf，
 * 所有参与编译的 .c 里的 printf(...) 在预处理阶段就被换成 cdc_printf(...)，
 * 同时写 UART0(PB07) 与 CDC 虚拟串口，业务代码不用改。
 *
 * 为什么不是链接期 --wrap：
 *   sdk.elf 里 printf/putchar/puts 全是 't'（LTO 内部化的 local 符号），
 *   链接期不产生外部引用，--wrap=printf 实测连 __wrap_printf 都不生成。
 *   同理，定义同名 printf 也不会被调用到。
 *
 * 因此 CDC_LOG 现在等价于 printf，保留这个名字只是为了让现有
 * 调用点不用动，也方便以后单独关掉镜像（CFG_CDC_LOG_ECHO=0）。
 *
 * 限制：SDK 库内部（btstack.a 等）调用的是它自己那份 local printf，
 *       预处理宏管不到，那部分日志仍只走 UART0。
 */
#if CFG_CDC_LOG_ECHO
#define CDC_LOG(fmt, ...)  printf(fmt, ##__VA_ARGS__)
#else
#define CDC_LOG(fmt, ...)  printf(fmt, ##__VA_ARGS__)
#endif

#endif /* _PORT_CDC_H_ */