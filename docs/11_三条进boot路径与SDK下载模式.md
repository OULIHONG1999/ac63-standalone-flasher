# 11 三条进 boot 路径与 SDK 下载模式的关系

这份文档把散在各处的几块拼起来：固件侧的两个入口、上位机的下载工具、
以及 SDK 里"下载模式"到底是怎么被触发和接管的。

先给结论：**三条路径看着完全不同，最后都收敛到同一行代码**——
往 RAM `0x800` 写一个 boot tag，然后软复位。

## 11.1 SDK 里"下载模式"的本来面目

SDK 内部把升级入口定义成一个枚举（`apps/common/device/usb/device/msd_upgrade.c`）：

```
UPGRADE_NULL          0   正常启动
UPGRADE_USB_HARD_KEY  1   硬件按键触发
UPGRADE_USB_SOFT_KEY  2   软件触发（我们用的就是这个值）
UPGRADE_UART_KEY      3   串口触发
```

值 `2` 被写进 RAM `0x800` 的 boot tag，**ROM 在下次启动时读它决定去哪**。
这就是关键：所谓"进下载模式"不是留在固件里跑一个下载循环，而是**留一个标记、
重启、让 ROM 把你带去另一条启动路径**。

SDK 自己封装的函数长这样（`msd_upgrade.c:24`）：

```c
void go_mask_usb_updata(void)
{
    local_irq_disable();          // 关中断，防止复位前被打断
    ram_protect_close();          // 关 RAM 写保护
    hw_mmu_disable();             // 关 MMU
    nvram_set_boot_state(UPGRADE_USB_SOFT_KEY);
    JL_CLOCK->PWR_CON |= (1 << 4);   // ← 见 11.7，我们没做这一步
    while (1);
}
```

它还有第二个入口：`private_scsi_cmd()` 收到 `0xFB` / `0xFD` / `0xFC` 这三个
SCSI 操作码时也会调 `go_mask_usb_updata()`。这条是**官方下载器在 MSD 模式下**
用的路——设备已经以 U 盘形态枚举，上位机发一个特殊 SCSI 命令，设备就地跳进
下载模式。我们走的是 CDC，不经过这里，但它能解释"为什么官方工具不需要按按键"。

## 11.2 进 boot 之后芯片是什么样子

复位后芯片跑的不是你的固件，是 **flash 里 0x0 起的 uboot**。此时：

- USB 重新枚举成 `VID_4C4A&PID_3442`，字符串描述符 `BD19` / `UBOOT1.00`
- 在 Windows 里表现为一个 **RAW 盘**（如 `F:`），容量 0 字节，不能拖拽
- 只认 **16 字节 CDB**（SCSI 透传），不认 U 盘文件系统
- flash 操作能力很弱，真正干活的是后面推上来的 loader

所以「下载模式」= uboot 提供的一条最小命令通道，不是完整的烧录器。

## 11.3 三条进 boot 的路径

**路径 A：DTR 拉低（杰理官方下载器的做法）**

官方下载器的虚拟串口**没有真正的 DTR 引脚能引到 boot 脚**，必须另接一颗物理
串口（CH9102 等），把 DTR 焊到 boot 检测脚上。PC 拉低 DTR → 下载器断电重启 →
复位瞬间采样到低电平 → ROM 判定为硬件按键 → 进 boot。

本质上 DTR 只是"电子版的手指"，按的还是那颗物理升级键。

**路径 B：固件开机检测 IO（`firmware/apps_src/port/port_boot_key.c`）**

上电后、时钟刚初始化完就采样一个 IO（默认 `PB08`），配置成上拉输入：

- 脚悬空读到 1 → 正常启动
- 外部真拉低到 0 → 二次确认（4 ms 防毛刺）→ 调 `port_boot_enter_usb()`

`port_boot_enter_usb()` 就是 11.1 那段代码的复刻，只差最后一个时钟位。
这条路径**不需要那根 DTR 线**，按住按键上电即可。

**路径 C：CDC 发命令（`firmware/apps_src/port/port_cdc.c`）**

固件正常跑起来、CDC 枚举成 `4C4A:4155`（如 `COM11`）后，上位机往串口写
`boot` 四个字节，设备回一句 `entering usb boot...`，然后 60 ms 后调
`port_boot_enter_usb()`。

这条最方便：**设备已经在跑、不用碰硬件、不用断电**，一条命令就跳进去。
上位机侧对应 `reburn.send_boot()`。

**三条路径的交汇点**：

```
A: DTR -> 硬件采样 -> ROM 直接判硬件按键 tag=1
B: IO 检测  -> port_boot_enter_usb() -┐
C: CDC 命令 -> port_boot_enter_usb() -┴-> nvram_set_boot_state(2) -> 软复位
                                                            ↓
                                              ROM 读到 tag=2，进 USB 下载态
```

A 走的是 ROM 自己的硬件按键分支，B 和 C 走的是软件分支，**最终态完全一样**。

## 11.4 镜像、loader、flash 布局：实测对上的关系

实测三个文件（2026-12-10，当前工程）：

```
jl_isd.bin          233472 B (0x39000)   整片烧录镜像
bd19loader.bin       23040 B              SDKB 自带 loader
uboot_area_wire.bin  23552 B              我们实际推给芯片的 loader
```

比对结果：

- `uboot_area_wire.bin` 的**前 23040 字节与 `bd19loader.bin` 逐字节相同**，
  末尾多 512 字节 → 它就是 SDK loader 加了个尾巴，不是另一个东西
- `jl_isd.bin` 里**搜不到 loader 的头部特征** → loader 不在镜像里，是烧录时
  由上位机单独推到 RAM `0x2000` 再跳转执行
- `jl_isd.bin` 头部是 isd 封装：`3E 17 BF 1D` + ASCII `0.01` + `AC632N`，
  说明它是打包产物（uboot 区 + app + 参数合并），不是裸 `app.bin`

flash 侧的关键地址：

- `0x0` 起：整片烧写起点，`jl_isd.bin` 原样落到这里
- `0x2000`：loader 的**运行地址**（RAM，不是 flash）
- `0x21FF0 ~ 0x22000`：芯片维护的标记块，回读校验要跳过，写了会被芯片自己改回
- 整片 `0x80000`（512 KB），擦除粒度 `0x1000`（4 KB）

## 11.5 完整链路串起来

```
上电
 │
 ├─ ROM 读 RAM 0x800 的 boot tag
 │
 ├─ tag = 0（正常）
 │    └─ flash 0x0 的 uboot 启动
 │         └─ 校验并跳到 app
 │              └─ user_main() -> app_main_init()
 │                   ├─ ws2812b / PWM / BLE / KEY 初始化
 │                   ├─ port_cdc_init()  ← CDC 起来了，COM11 可用
 │                   └─ tick 定时器开跑
 │
 └─ tag = 2（下载）
      └─ uboot 进 USB 下载态，枚举 4C4A:3442（RAW 盘）
           │
           ├─ 上位机 open_disk() 拿到盘句柄
           ├─ 推 loader 23552 B -> RAM 0x2000，跳转执行
           ├─ 解锁写保护（FC/09 + FC/0A + FC/14）
           ├─ 逐扇区擦 + 写（FB/01 擦，FB/04 写，CRC16 校验）
           ├─ 整片回读比对（FD/05，跳过 0x21FF0 标记块）
           └─ 复位（FC/0C）-> 回到 tag=0 的正常分支
```

烧一次固件的全过程，就是"从上面那棵树的左支，跳到右支，再回到左支"。

## 11.6 配套文件一览

固件侧（要放进你自己的工程）：

- `firmware/apps_src/port/port_boot_key.c` / `.h` —— 路径 B，开机 IO 检测
- `firmware/apps_src/port/port_cdc.c` / `.h` —— 路径 C，CDC 命令通道 + 日志镜像
- 接入方法见 `firmware/README.md`（七步）

上位机侧（都在 `tools/`）：

- `flasher_gui.py` —— 图形界面，选固件后一键下载，六步带进度
- `reburn.py` —— 一条命令闭环，零参数可用
- `ac63flash.py` —— 协议层，SCSI 透传 + CDB，可单独当命令行工具
- `jl_lib.py` / `jl_own.py` —— 拆分版实现，与单文件版可互换
- `stress_test.py` —— 链路压测
- `cdc_keepalive.py` —— 占住 CDC 端口，避免主机把空闲端口挂起

文档对应关系：

- 协议字节级细节 → `01_协议规格.md`
- 怎么一步步复现 → `03_复现步骤.md`
- 固件侧按键进 boot → `07_固件侧_BOOT按键进下载模式.md`
- 固件侧 CDC 日志 → `08_固件侧_CDC日志镜像原理.md`
- 空闲掉线问题 → `10_空闲时CDC掉线排查.md`

## 11.7 一个还没对齐的细节

我们的 `port_boot_enter_usb()` 比 SDK 的 `go_mask_usb_updata()` 少了这一行：

```c
JL_CLOCK->PWR_CON |= (1 << 4);
```

SDK 在写完 boot tag 之后、进死循环之前，会把这个时钟寄存器位置 1；
我们的版本直接 `p33_soft_reset()`。

目前两条路径（B / C）实测都能稳定进 boot，说明这一步**不是必需的**，
但它可能是"某些供电/时钟状态下复位不干净"的保险。属于已知差异，记录在此，
后续如果遇到偶发进不去 boot，优先回来看这一行。

另外我们的版本多了一步 `p33_soft_reset()` 调用（SDK 那版靠 `while(1)` 等复位），
作用等价。