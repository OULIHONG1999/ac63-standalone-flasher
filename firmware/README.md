# 固件侧：CDC 虚拟串口 + 开机 BOOT 检测

本目录分两部分：

| 路径 | 内容 |
| --- | --- |
| `apps_src/` | 可复用的固件源码（MIT 授权），待接进厂商 SDK |
| `README.md`（本文） | 接入步骤 + 镜像/loader 的获取方法 |

源码本身不含任何厂商代码，只调用 SDK 公开接口。

---

## 一、接入 apps_src

目标：板子跑起来后，插 USB 出现一个虚拟串口，能看到所有 `printf` 日志，并且能发一条命令直接进下载模式。

### 1. 放文件

把 `apps_src/port/` 整个目录拷到你 SDK 的 `apps/src/port/`：

```
apps/src/
├── config.h
└── port/
    ├── port_cdc.c        日志环形缓冲 + 命令通道
    ├── port_cdc.h
    ├── port_boot_key.c   开机 IO 检测 / 软复位进 boot
    └── port_boot_key.h
```

`port_cdc.h` 里写的是 `#include "../config.h"`，所以这两个文件必须放在 `apps/src/` 的下一层目录里，路径关系不能变。

### 2. 在 `config.h` 加 CDC 参数

```c
/* ======================= USB CDC 虚拟串口 ======================= */
#define CFG_CDC_LOG_RING_SIZE   4096   /* 日志环形缓冲字节数，必须是 2 的幂 */
#define CFG_CDC_LOG_FLUSH_MS    10     /* 冲刷周期 ms */
#define CFG_CDC_LOG_CHUNK       64     /* 单次提交上限，= CDC bulk 包大小 */
#define CFG_CDC_LOG_ECHO        1      /* 1 = 应用日志同时镜像到 CDC */
#define CFG_CDC_LOG_HEARTBEAT   0      /* 1 = 每 3s 一条心跳，验证通道用 */
```

`RING_SIZE` 决定能扛多少突发：4 KB 在 6.4 KB/s 的冲刷率下可吸收约 600 ms 的日志尖峰。串口没打开时数据只进不出，满了就丢新字节并计入 `s_drop`，不会卡住业务。

### 3. 打开 USB CDC 类

在板级配置头（如 `board_ac632n_demo_cfg.h`）里两个宏必须同时生效：

```c
#define TCFG_PC_ENABLE            ENABLE_THIS_MOUDLE   // PC 模块总闸
#define USB_DEVICE_CLASS_CONFIG   (CDC_CLASS)          // 声明成 CDC 虚拟串口
```

只开 `USB_DEVICE_CLASS_CONFIG` 不开 `TCFG_PC_ENABLE`，类配置不生效，设备不会枚举出串口。

### 4. 改 Makefile：让全工程 `printf` 都进 CDC

这是整套方案最关键的一步。

在 `apps/spp_and_le/board/bd19/Makefile` 的 `DEFINES :=` 里加一行：

```make
DEFINES := \
	-Dprintf=cdc_printf \
	...（原有的宏）
```

原理和为什么不能用别的办法，见 [`../docs/08_固件侧_CDC日志镜像原理.md`](../docs/08_固件侧_CDC日志镜像原理.md)。一句话：这个 SDK 的 LTO 把 `printf` 内部化成了 local 符号，链接期 `--wrap` 和定义同名函数都无效，只有预处理阶段的宏替换管用。

**⚠️ 改了 `DEFINES` 必须全量重编。** `make` 不追踪编译选项变化，增量编译会沿用旧宏，症状是改了却"没效果"。

### 5. 在 `app_main_init()` 里初始化

```c
#include "../port/port_cdc.h"

void app_main_init(void)
{
    /* ... 你原有的外设初始化 ... */
    port_cdc_init();          /* 注册冲刷定时器 + 延迟绑定 RX 回调 */

    CDC_LOG(">>> app init done\r\n");
}
```

`port_cdc_init()` 内部会：

1. 起一个 `CFG_CDC_LOG_FLUSH_MS` 周期的定时器，负责把环形缓冲搬给 USB；
2. 延迟 1 s 后绑定 RX 回调，并重试 3 次 —— 因为 SDK 的 `usb_start()` 在 `app_main_init` 之后才跑，会覆盖先注册的 handler，不重绑就收不到主机命令。

### 6. 在 `board_init()` 里加开机检测（可选）

如果想让板子在上电瞬间读一个 IO 决定是否进下载模式：

```c
#include "../port/port_boot_key.h"

void board_init()
{
    board_power_init();
    boot_key_check();        /* 必须在外设初始化之前，此时 IO 还没被占用 */

    /* ... 其余初始化 ... */
}
```

`port_boot_key.c` 里的 `CFG_BOOT_KEY_PIN` 改成你板子上实际的脚，默认 `IO_PORTB_08`，低电平触发，内部上拉，带 4 ms 二次确认防毛刺。

### 7. 验证

烧进去后插 USB，应该看到：

```powershell
Get-PnpDevice -PresentOnly | Where-Object { $_.InstanceId -match "4C4A" }
```

```
USB\VID_4C4A&PID_4155\...            USB Composite Device
USB\VID_4C4A&PID_4155&MI_00\...      USB 串行设备 (COM11)
```

打开这个 COM 口（115200，其实 CDC 波特率无所谓），应该立刻刷出启动日志。敲 `ping` 回车有回显，敲 `stat` 能看到缓冲统计。

| 命令 | 作用 |
| --- | --- |
| `boot` | 软复位进 USB 下载模式（`4C4A:3442`） |
| `stat` | 打印 `sent=/drop=/w=/r=`，排查丢日志 |
| `spam` | 打 300 行日志自测缓冲行为 |
| `log0` / `log1` | 关 / 开日志镜像 |
| 其它任意内容 | 原样回显 |

**PID 可能不同。** `4155` 是这个工程的配置值。你的板子枚举出来的 PID 是多少，就用多少 —— 工具侧用 `--cdc-id` 指定，不要改代码。

---

## 二、loader：`uboot_area_wire.bin`（约 23 KB）

芯片 ROM 只认 USB 存储协议，做不了擦写 flash 这种复杂事。必须先把一个小程序（loader）传进 RAM 跑起来，由它执行擦写。

拿到它的两条路：

**方式 A：抓自己的一次官方烧写**

```powershell
# 1. Wireshark 装 USBPcap，选上目标 USB 根集线器
# 2. 打开官方工具烧一次
# 3. 导出扁平数据
& "C:\Program Files\Wireshark\tshark.exe" -n --disable-protocol usbms,scsi `
    -r 抓包.pcapng -T fields -e frame.number -e frame.time_epoch `
    -e usb.endpoint_address -e usb.data_len -e usb.capdata > flat.txt

# 4. 抽出 FB/06 写入 RAM 的 46 个 512B 块，按地址顺序拼接成 uboot_area_wire.bin
```

更省事：`python tools/parse_usb.py 抓包.pcapng cmds.csv` 先确认有 46 条 `FB/06`，再从扁平数据里按顺序取这 46 个数据阶段的载荷拼起来，正好 23552 字节。

**方式 B：从官方工具的安装目录找**

部分版本的 `isd_download.exe` 旁边或资源段里带 loader，文件名不一定叫这个，可以按大小（23040 / 23552）和头部特征筛。

> 注意：`wire` 这个名字的含义是"上线版本" —— 它是加密后的形态，loader 自己在 RAM 里解开再执行。**不要试图解密它**，直接原样上传即可。

---

## 三、固件镜像：`jl_isd.bin`

由厂商 SDK 的打包工具生成，输入是 `app.bin` 加一份 `isd_config.ini`。

典型流程（需要 SDK 环境）：

```
cpu\bd19\tools\ 目录下执行打包脚本
→ 产出 cpu\bd19\tools\download\data_trans\jl_isd.bin
```

关键参数（`isd_config.ini` 片段）：

```ini
CHIP_NAME = AC632N;
ENTRY     = 0x1e00120;
DOWNLOAD_MODEL = USB;
[RESERVED_CONFIG]
PRCT_ADR = 0;
PRCT_LEN = 0x2000;      ; 保护区长度；设 0 则不保护
PRCT_OPT = 2;
[BURNER_PASSTHROUGH_CFG]
FLASH_WRITE_PROTECT = NO;
```

**镜像大小会随代码变。** 本工程实测：

| 配置 | 大小 | flash 占用（512 KB） |
| --- | --- | --- |
| 不开 CDC | 147456 B (`0x24000`) | 28% |
| 开 CDC + 日志镜像 | 233472 B (`0x39000`) | 45% |

多出的 86 KB 是 `printf` 完整实现（含浮点格式化）不再被 LTO 裁剪掉的代价。如果你的 flash 紧张，可以只对日志密集的几个文件单独开宏，而不是全局 `DEFINES`。

镜像末尾由打包工具盖一个 `ISDU` 标记块（本工程在 `0x21FF0`），自研工具回读比对时会自动跳过这一段 —— 那是下载工具自己盖的，芯片从 `0x0` 启动不依赖它。

---

## 四、第一次操作前必做

```powershell
python tools\jl_own.py dump baseline.bin
```

完整读一份 512 KB 基线存好。这是变砖后唯一的救命文件 —— 写到保护区内任何位置都可能让 bootloader 失效。

（写保护能不能恢复，见 [`../docs/04_踩坑与证伪清单.md`](../docs/04_踩坑与证伪清单.md) 里关于 SR 寄存器的部分。）