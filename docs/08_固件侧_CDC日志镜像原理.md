# 固件侧：CDC 日志镜像原理

把 `printf` 的输出同时送到 UART0 和一个 USB 虚拟串口。看起来是个小需求，在这个 SDK 上要绕三道坎。本文讲清楚每道坎是什么、试过哪些走不通的路、最后为什么选现在这个方案。

配套源码见 [`../firmware/apps_src/port/port_cdc.c`](../firmware/apps_src/port/port_cdc.c)。

---

## 1. 整体结构

```
业务代码 printf(...)
   │  预处理阶段被替换成 cdc_printf(...)
   ▼
cdc_printf  ──┬──► vsnprintf 到栈缓冲 128B ──► ring_push（任意上下文）
              └──► 真 printf ──► UART0 (PB07)，原有调试习惯不变
                                        │
                                        ▼
                              ┌──────────────────┐
                              │  ring[4096]      │  单写指针 + 单读指针
                              │  s_w / s_r       │  各自在临界区内推进
                              └──────────────────┘
                                        │
                    cdc_flush_cb（10 ms 定时器，任务上下文）
                                        │
                                        ▼
                              cdc_write_data() ──► USB CDC IN 端点 ──► PC
                                        ▲
                              cdc_rx_handler（USB 中断）
                                        │
                    命令：boot / stat / spam / log0 / log1 / 回显
```

两个方向的设计约束完全不同：上行是**高频、可能来自中断、不能阻塞**；下行是**低频、在中断里、不能干重活**。

---

## 2. 第一道坎：让 `printf` 能被替换

### 现象

想在 `printf` 外面包一层，把输出同时送 CDC。常规做法有三种，先说结论：**只有第三种能用**。

### 试过但不行的路

**（a）链接期 `--wrap=printf`**

理论上 `--wrap=printf` 会把所有 `printf` 调用改到 `__wrap_printf`，原函数变成 `__real_printf`。实际加上后：

- 符号表里 `__wrap_printf` 压根没生成
- 日志一条没多

原因：**LTO 把 `printf` 内部化成了 local 符号**。

```
$ nm sdk.elf | grep -w printf
00000000 t printf        <-- 小写 t = local，不是全局 T
```

`--wrap` 只对**未定义的外部引用**生效。符号已经是 local，链接期不存在"外部引用"这回事，wrap 无从下手。

**（b）自己定义一个同名 `printf`**

同样因为 SDK 里已经有一份 local 的 `printf`，再定义一个要么撞 multiple definition，要么被 LTO 直接忽略（取决于链接顺序），行为不可预期。

**（c）`objcopy --redefine-sym`**

能把符号改名，但改完所有调用点都指向新的，`__real_printf` 那条路依然要重新实现一遍 printf，等于把标准库重写一次，不划算。

### 为什么符号会变 local

Makefile 第 466 行：

```make
LFLAGS := ... \
	--plugin-opt=-dont-used-symbol-list=malloc,free,sprintf,printf,puts,putchar \
```

这一行告诉 LTO：这几个符号**只在本编译单元内使用，不许导出**。目的是让链接器能把没被用到的库函数整个裁掉，省 flash。副作用就是它们全变成 local `t`。

去掉这一行可以让符号重新变成全局的，`--wrap` 就能用了 —— 但那会让 LTO 裁剪失效，体积同样会涨，而且改动的是 SDK 公共构建配置，影响面更大。不划算。

### 最终方案：预处理阶段的宏替换

`DEFINES` 里加一行：

```make
-Dprintf=cdc_printf
```

预处理阶段所有 `printf(` 变成 `cdc_printf(`。这是**编译期文本替换**，跟链接器、跟符号可见性完全无关，LTO 怎么优化都管不着。

`port_cdc.c` 自己需要调真正的 `printf` 来转发 UART0，所以文件顶部：

```c
#undef printf      /* 本文件要调真 printf，不能递归 */

int cdc_printf(const char *fmt, ...)
{
    ...
    printf("%s", tmp);   /* 这里的 printf 已经是 UART0 那个 */
}
```

### 代价

`printf` 完整实现（含浮点格式化）不再被 LTO 裁掉：

| 配置 | 体积 |
| --- | --- |
| 不开 CDC | 147456 B |
| 开 CDC + 宏替换 | 233472 B |

**+86 KB。** 512 KB flash 上占 45%，可以接受。如果 flash 紧张，可以只在日志密集的那几个 `.c` 上用 `#define printf cdc_printf` 局部替换，而不是全局 `DEFINES`。

### 覆盖范围

**能覆盖**：所有参与本次编译的 `.c`，包括 `apps/common`、`apps/spp_and_le/examples` 这些 SDK 应用层源码。实测蓝牙栈的 `[BLE_TRANS]` 日志也全进了 CDC。

**覆盖不了**：预编译库（`btstack.a` 等）内部调用的是它自己那份 local `printf`，预处理宏管不到，那部分日志仍只走 UART0。

> **改了 `DEFINES` 必须全量重编。** `make` 不追踪编译选项，增量编译沿用旧宏，症状是"改了没效果"。

---

## 3. 第二道坎：中断与任务抢指针

### 问题

`printf` 可能在**蓝牙中断**里被调用，而冲刷在**定时器任务**里跑。两者共用环形缓冲，最初的实现是这样的：

```c
/* 有问题的版本 */
static void ring_push(const u8 *buf, u32 len)
{
    for (i = 0; i < len; i++) {
        u32 next = (s_w + 1) & RING_MASK;
        if (next == s_r) {
            s_r = (s_r + 1) & RING_MASK;   /* ← 满了就挪读指针腾地方 */
        }
        s_ring[s_w] = buf[i];
        s_w = next;
    }
}
```

`if (next == s_r) s_r++` 这行的意思是"满了丢掉最老的，给新数据让位"。问题在于 `s_r` **同时**由冲刷任务推进：

- 中断里：`s_r++`（腾空间）
- 任务里：`s_r += sent`（消费掉已发出去的）

两条路径没有任何互斥，日志密集时队列结构会被撕裂 —— 表现为偶发乱码、或整段日志消失、或读指针跑到写指针前面把未读数据当成垃圾跳过。

### 修法：单写单读

改成标准 SPSC（single producer / single consumer）模型：

- `s_w` **只**由生产者推进
- `s_r` **只**由消费者推进
- 两端各自在临界区内完成

```c
static void ring_push(const u8 *buf, u32 len)
{
    u32 i, w;
    int was_off;

    if (!buf || !len) return;

    was_off = cdc_enter_critical();

    w = s_w;
    for (i = 0; i < len; i++) {
        u32 next = (w + 1) & RING_MASK;
        if (next == s_r) {          /* 满：丢新数据，可读部分一个字节都不动 */
            s_drop += (len - i);
            break;
        }
        s_ring[w] = buf[i];
        w = next;
    }
    s_w = w;

    cdc_exit_critical(was_off);
}
```

**满时丢弃新数据，绝不回退读指针。** 洪水场景下宁可少几行日志，也不能破坏队列结构。丢了几个字节由 `s_drop` 记账，`stat` 命令随时可查。

### 临界区要保存中断状态

不能直接 `CPU_CRITICAL_ENTER()` / `EXIT()`，因为如果 `printf` 本来就在中断里被调用，`EXIT` 会把中断**打开**——嵌套就炸了。

```c
static inline int cdc_enter_critical(void)
{
    int was_off = cpu_irq_disabled();    /* 进来之前中断是不是已经关了 */
    if (!was_off) {
        CPU_CRITICAL_ENTER();
    }
    return was_off;
}

static inline void cdc_exit_critical(int was_off)
{
    if (!was_off) {                      /* 原来没关，才恢复 */
        CPU_CRITICAL_EXIT();
    }
}
```

对应 SDK 的 `cpu_irq_disabled()`（`include_lib/driver/cpu/bd19/asm/cpu.h:79`）与 `CPU_SR_ALLOC` / `CPU_CRITICAL_ENTER` / `CPU_CRITICAL_EXIT`（同文件 217–230 行）。

---

## 4. 冲刷任务

```c
static void cdc_flush_cb(void *priv)
{
    u8 tmp[CFG_CDC_LOG_CHUNK];     /* 64 字节 = CDC bulk 包大小 */
    u32 rr = s_r;
    u32 w  = s_w;                  /* 快照：本轮只搬开始那一刻已有的内容 */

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
    }

    sys_timer_re_run(s_flush_timer);
}
```

三个要点：

**先取快照再搬运。** 如果不快照、直接边读 `s_w` 边搬，搬运途中 `printf` 又写进来，`rr` 和 `w` 的相对关系会变，可能重复读或漏读。

**`cdc_write_data` 不能关中断调用。** 它内部要拿 USB 互斥量，关中断拿信号量会死锁。

**`sent` 可能小于 `n`。** 主机没就绪（串口没打开 / DTR 没置位）时返回 0，数据留在缓冲里下轮重试。只有真满了才由 `ring_push` 丢新数据——这样串口没开也不会把设备卡住。

**续期必须用 `sys_timer_re_run`。** 在这个 SDK 里，回调内对同一函数再调 `sys_timer_add` **不生效**（实测：定时器不再触发）。所有自续期定时器都要用 `re_run`。

---

## 5. 下行：命令通道

`cdc_rx_handler` 是 USB 中断回调，这里有一条铁律：**只做最轻的动作，绝不阻塞、绝不格式化**。

```c
static void cdc_rx_handler(struct usb_device_t *usb_device)
{
    u8 buf[64];
    u32 n = cdc_read_data(0, buf, sizeof(buf) - 1);
    ...
    if (n >= 4 && !memcmp(buf, "boot", 4)) {
        if (s_booting) return;                  /* 防重入 */
        s_booting = 1;
        cdc_send_str("entering usb boot...\r\n");
        sys_timer_add(NULL, cdc_boot_cmd_cb, 60);   /* 抬到任务上下文复位 */
        return;
    }
    if (n >= 4 && !memcmp(buf, "stat", 4)) {
        s_stat_req = 1;                          /* 只置标志，格式化在 flush 里做 */
        return;
    }
    ...
    port_cdc_write(buf, n);                      /* 其它原样回显 */
}
```

### `stat` 为什么必须搬到任务里

最初 `stat` 直接在中断里 `sprintf` 再写出去，实测**每查一次，主机端 `s.read()` 立刻抛**：

```
ClearCommError (PermissionError(13, '设备不识别此命令。'))
```

中断被 `sprintf` 拖长，USB 时序错乱，主机侧驱动认为设备异常。改成只置 `s_stat_req` 标志、格式化与输出全在 `cdc_flush_cb`（任务上下文）完成，问题消失。

### `boot` 为什么要延迟 60 ms

复位函数会关中断、关 MMU、改 RAM 保护、写 boot tag，然后软复位。这些动作**不能**在 USB 中断上下文直接做 —— 中断栈和被中断的 USB 事务都会崩。所以中断里只挂一个 60 ms 的定时器，真正复位在任务上下文执行。

`s_booting` 标志防重入：连按会叠加多个定时器，状态机就乱了。

### RX 回调为什么要延迟绑定三次

SDK 的 `usb_start()` 在 `app_main_init()` **之后**才跑，它会重新注册 CDC 的 handler，把先注册的覆盖掉。所以：

```c
#define BIND_FIRST_DELAY_MS 1000
#define BIND_RETRY_MS       1000
#define BIND_RETRY_MAX      3

static void cdc_bind_cb(void *priv)
{
    cdc_set_wakeup_handler(cdc_rx_handler);
    if (++s_bind_try < BIND_RETRY_MAX) {
        sys_timer_add(NULL, cdc_bind_cb, BIND_RETRY_MS);
    }
}
```

1 秒后绑一次，之后每秒补绑，共三次，确保最终生效的是本模块的。

---

## 6. 软复位进 USB boot

`port_boot_key.c` 里的核心函数：

```c
AT(.volatile_ram_code)
void port_boot_enter_usb(void)
{
    local_irq_disable();                    /* 防复位前被打断 */
    ram_protect_close();                    /* 否则复位后 RAM 0x800 的 tag 可能读不到 */
    hw_mmu_disable();
    nvram_set_boot_state(BOOT_STATE_USB);   /* 2 = UPGRADE_USB_SOFT_KEY */
    p33_soft_reset();

    while (1) { }
}
```

顺序不能改。写 RAM `0x800` 的 8 字节 boot tag，ROM 启动时读它决定进哪个模式。这与 SDK 自带的 `go_mask_usb_updata()`（`msd_upgrade.c:24`）等价。

函数放在 `.volatile_ram_code` 段，避免复位瞬间代码失效。

两个触发源共用这套机制：

- `boot_key_check()`：上电时读 IO，被下拉就进（需要在 `board_init()` 里调）
- `port_boot_enter_usb()`：运行期由 CDC 的 `boot` 命令触发

---

## 7. 自测设施

### `spam`：为什么必须分批发

一次把 300 行（17 KB）全塞进 ring，实测会让 USB 侧来不及消费，主机端直接抛 `ClearCommError`。

现在分 15 批、每 20 ms 打 20 行：

```c
static void cdc_spam_cb(void *priv)
{
    for (int i = 0; i < 20 && s_spam_idx < 300; i++, s_spam_idx++) {
        cdc_printf("[spam] line %03d ...\r\n", s_spam_idx);
    }
    if (s_spam_idx < 300) {
        sys_timer_re_run(s_spam_timer);
    } else {
        s_spam_idx = 0;
        cdc_send_str("spam done\r\n");
    }
}
```

这样既远超 4 KB 缓冲和 6.4 KB/s 的冲刷能力（足以验证丢包路径），又不会把 USB 打崩，更接近真实 BLE 日志的节奏。

### `stat`：排查丢日志的第一手

```
stat: sent=1269 drop=0 w=1269 r=1269
```

| 字段 | 含义 |
| --- | --- |
| `sent` | 已提交给主机的字节数 |
| `drop` | 因缓冲满丢弃的字节数 |
| `w` / `r` | 写/读指针。正常流动时两者接近，长期差距大说明主机没在收 |

`drop` 长期不为 0 说明日志量超过 6.4 KB/s 的冲刷上限，要么调小 `FLUSH_MS`，要么调大 `RING_SIZE`。

---

## 8. 已知限制

**单条 printf 上限 128 字节。** 栈缓冲是 128 字节（不是 160，因为 `printf` 会在蓝牙中断里被调用，中断栈不宽裕），超长会被截断。

**吞吐上限约 6.4 KB/s。** `FLUSH_MS=10`、`CHUNK=64` 的理论值。真实业务日志远低于这个量级。

**串口没开时数据只进不出。** 缓冲满了丢新字节并计入 `drop`，不会阻塞业务。

**预编译库的日志进不来。** 见第 2 节"覆盖范围"。

---

## 9. 一页速查

| 问题 | 答案 |
| --- | --- |
| `printf` 怎么替换的 | Makefile `DEFINES` 加 `-Dprintf=cdc_printf`（预处理宏） |
| 为什么不用 `--wrap` | LTO 把 `printf` 变成 local `t`，链接期无外部引用 |
| 缓冲满了怎么办 | 丢新字节 + `s_drop++`，绝不动读指针 |
| 临界区怎么写 | `cpu_irq_disabled()` 存状态 + `CPU_CRITICAL_ENTER/EXIT` |
| 定时器怎么续期 | `sys_timer_re_run(id)`，重复 `sys_timer_add` 不生效 |
| 中断里能干什么 | 只置标志 / 入队，不格式化、不阻塞、不复位 |
| RX 收不到命令 | `usb_start()` 覆盖了 handler，要延迟重绑 3 次 |
| 日志丢了吗 | 发 `stat` 看 `drop` |