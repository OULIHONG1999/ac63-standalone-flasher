# 固件侧：BOOT 按键进下载模式

目标：**不依赖串口 DTR、不依赖下载器小板，只要固件还能跑，就能靠一个 IO 电平让它自己跳进 USB boot。**

思路是「上电时读一个脚，被拉低就软复位进 boot」。这样产线烧录只要一根 USB 线，不用留 DTR 测试点。

---

## 1. 为什么要从固件侧做

现有的 DTR 方式（见 `docs/06`）依赖下载器小板模拟按键断电重启，链路长、时序敏感。固件侧自触发是把同一件事交给芯片自己做：

| | DTR 脉冲 | 固件侧 IO 检测 |
| --- | --- | --- |
| 依赖 | 下载器小板 + 串口线 | 只要固件在跑 |
| 时序 | 350ms 脉冲 + 启动窗口抢 D+ | 无时序问题 |
| 失败后果 | 芯片照常跑固件 | 芯片照常跑固件 |
| 前提 | 无 | 固件没跑飞 |

两者互补：正常烧录走 IO 检测，固件跑飞了再用 DTR 兜底。

---

## 2. 进 boot 的真实机制

ROM 启动时先查一个 8 字节 tag，查到就直接进对应模式。tag 放在 RAM `0x0800`，由 `nvram_set_boot_state()` 写入：

```
75 73 62 ed 63 81 67 ef      usb tag  → mode 2
```

ROM 的 `main()` 调用顺序（`cpu/bd19/tools/rom.lst`）：

```
osc_clk_init
call nvram_boot_state          ← 第一步就查 tag
if (r0 != 0) goto 模式分派      ← 命中就跳过后面所有初始化
   ↓ 只有 tag 为 0 才往下走
HWI_Install(usb_key_isr)       ← 装 USB 捕获中断
set_timer3_captrue_dp(0)
set_cap_timeout                ← 开启动窗口
```

模式分派（`main.c:101`）：

| mode | 行为 |
| --- | --- |
| 1 / 2 | `check_usb_sof()` → USB boot，枚举 `4C4A:3442` |
| 3 / 4 | `uart_upgrade_init()` → UART 升级 |
| 6 | ota tag → 正常从 flash 启动 |
| 0 / 其他 | 正常从 flash 启动 |

**关键点**：tag 路径在 `usb_key` 捕获之前生效，所以它完全绕过「断电重启 + 抢 D+ 窗口」那一套，不需要小板配合。

ROM 读完 tag 会把 `0x0800` 清零，所以这是个一次性标志，不会反复进 boot。

---

## 3. 实现

三个文件：

```
apps/src/port/port_boot_key.c     检测与跳转
apps/src/port/port_boot_key.h
apps/spp_and_le/board/bd19/board_ac632n_demo.c   board_init() 里加一行调用
apps/src/Makefile                               登记源文件
```

调用点放在 `board_init()` 的 `board_power_init()` 之后、其余外设初始化之前 —— 此时 IO 还没被 `devices_init()` / `port_protect()` 占用。

核心跳转函数与 SDK 的 `go_mask_usb_updata()`（`apps/common/device/usb/device/msd_upgrade.c:24`）等价：

```c
extern void nvram_set_boot_state(u32 state);
extern void ram_protect_close(void);
extern void hw_mmu_disable(void);
extern void p33_soft_reset(void);

AT(.volatile_ram_code)
static void boot_enter_usb(void)
{
    local_irq_disable();
    ram_protect_close();      // 不关，复位后 RAM 里的 tag 可能读不到
    hw_mmu_disable();
    nvram_set_boot_state(2);  // 2 = UPGRADE_USB_SOFT_KEY
    p33_soft_reset();         // 等价 JL_CLOCK->PWR_CON |= (1 << 4)
    while (1);
}
```

`AT(.volatile_ram_code)` 不能省：函数本身要在复位不敏感的 RAM 段里。

---

## 4. 防误触发

这个功能一旦误判，板子每次上电都进 boot、固件永远起不来，所以做了三层：

1. **内部上拉**：脚悬空读到 1，只有外部真的拉低才触发
2. **双次采样**：间隔 4ms 读两次，两次都是低才算数，滤掉上电毛刺
3. **上电稳定延时**：配置完 IO 先等 8ms 再读

`CFG_BOOT_KEY_ACTIVE` 可配极性（默认低电平触发）。

---

## 5. 接线与使用

默认检测脚是 `IO_PORTA_02`，改 `port_boot_key.c` 顶部的 `CFG_BOOT_KEY_PIN` 即可。

| 操作 | 结果 |
| --- | --- |
| 上电时该脚悬空 / 接高 | 正常跑固件 |
| 上电时该脚接 GND | 软复位进 boot，枚举 `4C4A:3442` |

进 boot 后直接用本仓库的下载器接管：

```bash
python ac63flash.py info
python ac63flash.py write 0x0 firmware.bin
python ac63flash.py run
```

注意：`ac63flash.py` 会自动按 DTR 脉冲进 boot，所以即使固件没在跑也能烧 —— 两条路互不冲突。

---

## 6. 实测（AC632N demo 板，检测脚 PB08）

编译烧录：

| 项 | 结果 |
| --- | --- |
| 编译 | 通过，`FLASH_BIN_SIZE 0x22000`，产物 139264 B |
| 烧录 | 34 扇区 / 139264 B / 117.6~120.5 KB/s，回读校验一致 |

两种上电行为：

| PB08 | 上电后 | 实测 |
| --- | --- | --- |
| 接 GND | 固件自己软复位进 boot | 枚举 `4C4A:3442`（`UBOOT1.00`），挂载 MSD 盘 `H: JLDebug_V0.1`，`ac63flash.py info` 返回 `FLASH_ID` 与 `0x0` 处 `AC632N` 签名 |
| 悬空 / 接高 | 正常跑固件 | 无 `4C4A` 枚举，`1544:464B` 正常；`run` 后 6 s 内无重入 boot |

几个判断依据值得记下来：

- **确认是新的一次枚举**：4C4A 的 `InstanceId` 从 `5&2FFDE795&0&3` 变成 `6&18AAB064&3&2`，不是残留设备。
- **确认固件侧代码真的执行了**：`run` 把芯片放回固件态后，若检测脚仍为低，固件会在启动后几秒内自己重新枚举 `4C4A`。这次没有出现，说明读到的是高电平，上拉与采样逻辑按预期工作。
- **`write` 不会自动复位**：烧完停在 boot 态属正常，要回固件态需显式 `run`。

---

## 7. 边界

| 项 | 说明 |
| --- | --- |
| 从 powerdown 唤醒 | 不走 `board_init()`，所以不检测。这是期望行为 |
| 固件跑飞 | IO 检测失效，只能用 DTR 脉冲 |
| 检测脚复用冲突 | 选脚前确认没有接 UART / ADC / 其它外设 |
| 各型号枚举值 | `UPGRADE_USB_SOFT_KEY` 在 SDK 不同文件里的 enum 顺序不同（`msd_upgrade.c` 里是 2，`chargestore.c` 里 `UPGRADE_UART_SOFT_KEY` 是 3），抄错会进错模式 |