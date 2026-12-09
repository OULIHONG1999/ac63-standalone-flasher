# 固件侧：用硬件 PWM 驱动一颗指示灯

烧写链路打通之后，顺手把板载指示灯做成呼吸灯。这块的坑和下载链路完全不同，值得单独记一笔 —— 因为 SDK 里**看起来能用**的接口，实际上不能用。

目标：`PB06` 上的 LED，1 kHz PWM，呼吸效果，不占用 CPU。

---

## 一、试过但失败的四种方式

按尝试顺序：

### 1. SDK 的 `pwm_led`（PLED）库 —— 不亮

按官方板级初始化 + `PWM_LED_CLK_BTOSC_24M` + 官方预置模式，一个都不亮。

根因后来判明：`cpu/bd19/pwm_led.c` 只是**参考实现**，真正链接的是预编译库 `cpu.a`（约 1 MB），整个工程里根本没有 `pwm_led.o`。照抄源码改参数不会生效。

### 2. 直写 `JL_PLED` 寄存器 —— 不亮

按参考实现抄 `CON0/CON1/CON2/CON3 + BRI/DUTY` 的序列，寄存器值写进去了，回读也对，灯就是不亮。

### 3. `mcpwm_init()` 通道 0 —— 不亮

```c
mcpwm_init(&pwm, 0);                      // h_pin=PB06, 1kHz
gpio_set_fun_output_port(PB06, FO_MCPWM_CH0H, 1, 1);
```

**根因**：`mcpwm_init()` 只做 `gpio_set_fun_output_port` + 方向设置，**没有调 `gpio_set_die()`** —— pad 的数字通路压根没打开。

而 `timer_pwm_init()` 是完整配置：复用 + `gpio_set_die` + 上下拉 + 方向。

### 4. `JL_TIMER1` + `timer_pwm_init()` —— 寄存器被改

这次寄存器确实配上了，但回读发现 `PRD` 在 6000/9000/12000/24000 之间跳变、`CON` 的使能位 `BIT(0)` 被清掉。

**根因**：`JL_TIMER1` 是 SDK `delay_us/delay_ms` 的专用定时器。代码里任何一次延时都会重写它。

### 5. 最终方案：`JL_TIMER3` + `timer_pwm_init()` —— 成功

```c
/* 1 kHz = 24 MHz / 4 分频 / 6000 */
timer_pwm_init(JL_TIMER3, 1000, 0, 1000);   /* fre, duty, port */
```

回读确认：`CON = 0x9911`、`PRD = 6000`、`PB6_OUT` 复用值 `62`。

---

## 二、关键寄存器事实

### OMAP 复用编码不是裸功能号

这是最容易栽的一条。复用寄存器的值是：

```
寄存器值 = (功能号 << 2) | 2
```

| 功能 | FO 编号 | 应该写入的值 |
| --- | --- | --- |
| `FO_TMR3_PWM` | 15 | **62** |
| `FO_TMR1_PWM` | 13 | **54** |
| `FO_MCPWM_CH0H` | 32 | **130** |

曾经"强制写 15"，结果被解码成功能号 3，复用配错，灯彻底不亮，白耗一轮。

### 定时器占用情况

| 定时器 | 用途 | 能否拿来做 PWM |
| --- | --- | --- |
| TIMER0 | iokey / SD 复用延时（条件性） | 谨慎 |
| TIMER1 | `delay_us/delay_ms` 专用 | **禁用** |
| TIMER2 | audio_pwm（`AUDIO_PWM_SOURCE==0` 时） | 看配置 |
| TIMER3 | 同上 | 本工程空闲，**可用** |

判断依据是 `AUDIO_PWM_SOURCE` 宏。走 MCPWM 时（值 1），TIMER2/3 都空着。

### `CON` 寄存器位

| 位 | 含义 |
| --- | --- |
| `BIT(0)` | 计数使能 |
| `BIT(4)` | 分频选择 |
| `BIT(8)` | PWM 输出使能 |
| `BIT(11) | BIT(12)` | 时钟源 STD_24M |
| `BIT(14)` | 清 pending |
| `BIT(15)` | pending 标志 |

`timer_pwm_init` 的等价写法：

```c
CON |= (0b110 << 10);        /* STD_24M */
CON |= (0b0001 << 4);        /* 4 分频 */
PRD  = 24000000 / (4 * fre);
CON |= BIT(8);               /* PWM 输出 */
CON |= (0b01 << 0);          /* 开始计数 */
```

---

## 三、呼吸效果

不用改频率，只用 20 ms tick 改占空比：

```c
static uint16_t s_duty, s_dir;

void port_pwm_led_tick(void)          /* 每 20 ms 调一次 */
{
    if (s_dir) {
        if (s_duty + 10 >= BRIGHT_MAX) { s_duty = BRIGHT_MAX; s_dir = 0; }
        else s_duty += 10;
    } else {
        if (s_duty <= 10) { s_duty = 0; s_dir = 1; }
        else s_duty -= 10;
    }
    set_timer_pwm_duty(JL_TIMER3, s_duty);
}
```

`BRIGHT_MAX = 500`（对应 PRD 6000 的占空比上限，留了余量避免 100% 时出现异常）。

三角波比正弦更省：没有三角函数，没有浮点，一次比较一次赋值。

---

## 四、调试手段的转折

一开始只能靠"灯亮没亮"判断，效率极低。

后来发现板子有个虚拟 JTAG 串口能出 `printf`（1000000 波特），于是改成固件每秒打印一次寄存器：

```
CON=0x9911 PRD=6000 PWM=312 OMAP=62 ISR=0
```

这一步直接把"猜"变成"读"。特别是 `ISR` 计数 —— 它一次性证明了 `sys_usec_timer_add()` 在本 SDK 不可用（返回 0，ISR 永不触发）。

**看日志必须"先开串口再触发重启"**，否则收到 0 字节：启动日志在打开端口之前就打完了。

---

## 五、移植到别的板子要改什么

| 项 | 说明 |
| --- | --- |
| 引脚 | 换 `CFG_PWM_LED_PIN`，并确认该引脚没被 flash / UART 复用 |
| 极性 | `ACTIVE_LOW` 取决于电路：直接灌电流还是经三极管/MOS |
| 定时器 | 换一个没被占用的（先查 `AUDIO_PWM_SOURCE` 与 iokey 配置） |
| 亮度上限 | 受限流电阻限制，别照抄 500 |
| 频率 | 1 kHz 对指示灯够用；要拍视频不闪就上 2–3 kHz |

**灯的电路形态必须实测确认**：是否经三极管/MOS、共阳还是共阴、限流电阻多大。当前工程用高电平点亮（`ACTIVE_LOW = 0`），换板必须按实际电路调整，否则表现为"能配寄存器但不亮"。