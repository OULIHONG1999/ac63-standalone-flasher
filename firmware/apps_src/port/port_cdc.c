#include "system/includes.h"
#include "system/timer.h"
#include "usb/device/cdc.h"
#include "port_cdc.h"
#include "port_boot_key.h"

/*
 * CDC 虚拟串口：日志镜像 + 命令通道
 * ---------------------------------
 * 上行（设备 -> PC）：
 *   应用日志经 CDC_LOG(...) 进环形缓冲，定时器每 CFG_CDC_LOG_FLUSH_MS 提交一块。
 *
 * 下行（PC -> 设备）：
 *   "boot"       -> 软复位进 USB boot（4C4A:3442），之后可直接烧录，无需接线
 *   "log0"/"log1"-> 关闭 / 打开日志镜像
 *   其它内容      -> 原样回显，用于链路自测
 */

#define RING_SIZE   CFG_CDC_LOG_RING_SIZE
#define RING_MASK   (RING_SIZE - 1)

/* 冲刷失败（主机没开串口 / DTR 未置位）连续这么多次后丢弃本批，避免缓冲长期占满 */
#define FLUSH_GIVEUP_CNT    50      /* 50 * 10ms = 500ms */

/* RX 回调绑定：usb_start() 在 app_main_init 之后才跑，会覆盖我们注册的 handler，
 * 所以延迟并重复绑定几次，确保最终生效的是本模块的。 */
#define BIND_FIRST_DELAY_MS 1000
#define BIND_RETRY_MS       1000
#define BIND_RETRY_MAX      3

static u8  s_ring[RING_SIZE] __attribute__((aligned(4)));
static volatile u32 s_w;
static volatile u32 s_r;
static volatile u32 s_drop;     /* 缓冲满被丢弃的字节数 */
static volatile u32 s_sent;     /* 已提交给主机的字节数 */
static u16 s_flush_timer;
static u8  s_inited;
static u8  s_log_on = 1;
static u8  s_bind_try;
static u8  s_booting;           /* boot 命令防重入 */
static u16 s_spam_idx;          /* 洪水自测进度 */
static u16 s_spam_timer;        /* 洪水自测定时器 */
static u8  s_stat_req;          /* stat 请求：中断里置位，flush 任务里输出 */

/* ---------------- 上行：日志镜像 ---------------- */

/* 临界区：保存调用前的中断状态，避免在中断里调用时误开中断 */
static inline int cdc_enter_critical(void)
{
    int was_off = cpu_irq_disabled();
    if (!was_off) {
        CPU_CRITICAL_ENTER();
    }
    return was_off;
}

static inline void cdc_exit_critical(int was_off)
{
    if (!was_off) {
        CPU_CRITICAL_EXIT();
    }
}

/*
 * 单写指针 + 单读指针的无锁环形缓冲：
 *   - s_w 只由生产者（任意上下文，printf 所在处）推进，在临界区内完成；
 *   - s_r 只由消费者（cdc_flush_cb 任务）推进，也在临界区内完成。
 * 两端各管一个指针，就不会出现「中断把冲刷任务的游标改回去」这种撕裂。
 *
 * 缓冲满时丢弃新数据（s_drop 累加），而不是回退 s_r。
 * 洪水场景下宁可少几行日志，也不能破坏队列结构。
 */
static void ring_push(const u8 *buf, u32 len)
{
    u32 i, w;
    int was_off;

    if (!buf || !len) {
        return;
    }

    was_off = cdc_enter_critical();

    w = s_w;
    for (i = 0; i < len; i++) {
        u32 next = (w + 1) & RING_MASK;
        if (next == s_r) {
            s_drop += (len - i);
            break;
        }
        s_ring[w] = buf[i];
        w = next;
    }
    s_w = w;

    cdc_exit_critical(was_off);
}

void port_cdc_write(const u8 *buf, u32 len)
{
    if (!buf || !len) {
        return;
    }
    ring_push(buf, len);
}

int port_cdc_printf(const char *fmt, ...)
{
    char tmp[128];
    int n;
    va_list ap;

    if (!s_log_on) {
        return 0;
    }

    va_start(ap, fmt);
    n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);

    if (n > 0) {
        if (n > (int)sizeof(tmp) - 1) {
            n = sizeof(tmp) - 1;
        }
        ring_push((const u8 *)tmp, (u32)n);
    }
    return n;
}

static void cdc_flush_cb(void *priv)
{
    u8 tmp[CFG_CDC_LOG_CHUNK];
    u32 n = 0;
    u32 rr = s_r;
    u32 w  = s_w;       /* 快照：本轮只搬运开始那一刻已写入的内容 */

    /* stat 请求在这里处理：本函数在任务上下文，可以做 sprintf。
     * 中断里只置标志，绝不格式化。 */
    if (s_stat_req) {
        char line[96];
        s_stat_req = 0;
        sprintf(line, "stat: sent=%u drop=%u w=%u r=%u\r\n",
                (unsigned)s_sent, (unsigned)s_drop,
                (unsigned)s_w, (unsigned)s_r);
        port_cdc_write((const u8 *)line, strlen(line));
        w = s_w;        /* 新写入的内容也要带上，重取快照 */
    }

    while (rr != w && n < sizeof(tmp)) {
        tmp[n++] = s_ring[rr];
        rr = (rr + 1) & RING_MASK;
    }

    if (n) {
        /* cdc_write_data 内部要拿 USB 互斥量，不能关中断执行 */
        u32 sent = cdc_write_data(0, tmp, n);

        if (sent) {
            int was_off = cdc_enter_critical();
            s_r = (s_r + sent) & RING_MASK;
            s_sent += sent;
            cdc_exit_critical(was_off);
        }
        /* sent == 0：主机没就绪（串口没打开 / DTR 没置位），
         * 数据留在缓冲里下一轮重试；真满了由 ring_push 丢新数据。 */
    }

    sys_timer_re_run(s_flush_timer);
}

/* ---------------- 下行：命令通道 ---------------- */

static void cdc_send_str(const char *s);   /* 前置声明：spam 回调要先用 */

static void cdc_boot_cmd_cb(void *priv)
{
    /* 在任务上下文执行，不在中断里复位 */
    port_boot_enter_usb();
}

/* 日志洪水自测：分批发，每 20ms 打 20 行，共 300 行（约 17KB）。
 *
 * 为什么不一次性连发：瞬时把 17KB 全塞进 ring 会让 USB 侧来不及消费，
 * 实测会导致主机端 read 抛 ClearCommError。分批发更接近真实 BLE 日志节奏，
 * 同时仍然远超 4KB 缓冲和 6.4KB/s 的冲刷能力，足以验证丢包路径。
 */
static void cdc_spam_cb(void *priv)
{
    int i;

    for (i = 0; i < 20 && s_spam_idx < 300; i++, s_spam_idx++) {
        cdc_printf("[spam] line %03d ABCDEFGHIJKLMNOPQRSTUVWXYZ 0123456789\r\n",
                   s_spam_idx);
    }

    if (s_spam_idx < 300) {
        sys_timer_re_run(s_spam_timer);   /* 回调里必须用 re_run，重复 add 不生效 */
    } else {
        s_spam_idx = 0;
        cdc_send_str("spam done\r\n");
    }
}

static void cdc_send_str(const char *s)
{
    /* 只入环形缓冲，交给定时冲刷统一发送。
     * 本函数可能在 USB 中断上下文中调用，若在这里直接 cdc_write_data，
     * 会和任务上下文的 flush 抢 mutex_data，导致回显随机丢失。 */
    port_cdc_write((const u8 *)s, strlen(s));
}

static void cdc_rx_handler(struct usb_device_t *usb_device)
{
    u8 buf[64];
    u32 n;

    n = cdc_read_data(0, buf, sizeof(buf) - 1);
    if (!n) {
        return;
    }
    if (n > sizeof(buf) - 1) {
        n = sizeof(buf) - 1;
    }
    buf[n] = 0;

    /* boot：软复位进 USB boot */
    if (n >= 4 && !memcmp(buf, "boot", 4)) {
        if (s_booting) {
            return;             /* 已经安排过一次，避免连发叠加多个定时器 */
        }
        s_booting = 1;
        cdc_send_str("entering usb boot...\r\n");
        sys_timer_add(NULL, cdc_boot_cmd_cb, 60);
        return;
    }

    /* spam：触发一次日志洪水，用于压测缓冲行为 */
    if (n >= 4 && !memcmp(buf, "spam", 4)) {
        s_spam_idx = 0;
        cdc_send_str("spam: 300 lines...\r\n");
        s_spam_timer = sys_timer_add(NULL, cdc_spam_cb, 20);
        return;
    }

    /* stat：查看缓冲与流量统计，排查丢日志用。
 * 中断里只置标志，格式化与输出在 flush 任务里完成。 */
    if (n >= 4 && !memcmp(buf, "stat", 4)) {
        s_stat_req = 1;
        return;
    }

    /* log0 / log1：关闭 / 打开日志镜像 */
    if (n >= 3 && !memcmp(buf, "log", 3)) {
        if (n >= 4 && buf[3] == '0') {
            s_log_on = 0;
            cdc_send_str("log off\r\n");
        } else if (n >= 4 && buf[3] == '1') {
            s_log_on = 1;
            cdc_send_str("log on\r\n");
        } else {
            cdc_send_str("usage: boot | log0 | log1\r\n");
        }
        return;
    }

    /* 其余原样回显 */
    port_cdc_write(buf, n);
}

static void cdc_bind_cb(void *priv)
{
    cdc_set_wakeup_handler(cdc_rx_handler);
    if (++s_bind_try < BIND_RETRY_MAX) {
        sys_timer_add(NULL, cdc_bind_cb, BIND_RETRY_MS);
    }
}

/* ---------------- 初始化 ---------------- */

void port_cdc_init(void)
{
    if (s_inited) {
        return;
    }
    s_inited = 1;
    s_w = 0;
    s_r = 0;
    s_drop = 0;
    s_sent = 0;
    s_log_on = 1;
    s_bind_try = 0;
    s_booting = 0;
    s_spam_idx = 0;

    s_flush_timer = sys_timer_add(NULL, cdc_flush_cb, CFG_CDC_LOG_FLUSH_MS);
    sys_timer_add(NULL, cdc_bind_cb, BIND_FIRST_DELAY_MS);
}

/* ---------------- 全局 printf 镜像 ----------------
 * Makefile 的 DEFINES 里有 -Dprintf=cdc_printf，所以所有参与编译的 .c
 * 里的 printf(...) 都会变成 cdc_printf(...)，一处不改代码就完成双写。
 *
 * 为什么不用 --wrap：sdk.elf 里 printf 是 t（LTO 内部化的 local 符号），
 * 链接期不产生外部引用，--wrap=printf 实测完全无效（__wrap_printf 都不生成）。
 *
 * 为什么不用定义同名 printf 覆盖：同样是 local 符号，定义会撞 multiple
 * definition，或者被 LTO 忽略。
 *
 * 限制：库内部（btstack.a 等）调用的是它自己那份 local printf，
 * 宏替换管不到，那部分日志仍只走 UART0。
 */
#undef printf          /* 本文件要调真 printf 转发给 UART0，不能递归 */

int cdc_printf(const char *fmt, ...)
{
    /* 128 字节而不是 160：printf 会在蓝牙中断里被调用，
     * 中断栈不宽裕，控制单帧栈占用。超长日志会被截断，可接受。 */
    char tmp[128];
    va_list ap;
    int n;

    if (!fmt) {
        return 0;
    }

    va_start(ap, fmt);
    n = vsnprintf(tmp, sizeof(tmp), fmt, ap);
    va_end(ap);

    if (n < 0) {
        return 0;
    }
    if (n > (int)sizeof(tmp) - 1) {
        n = sizeof(tmp) - 1;    /* 超长截断，避免越界 */
        tmp[n] = 0;
    }

    if (s_log_on && n > 0) {
        port_cdc_write((const u8 *)tmp, n);
    }

    /* 真 printf，照旧输出到 UART0，原有调试习惯不变 */
    printf("%s", tmp);
    return n;
}