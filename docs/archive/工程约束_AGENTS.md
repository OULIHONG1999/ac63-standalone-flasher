> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# AGENTS.md — 工作区操作手册（AI Agent / 后续开发者）

> 开始任何修改前先读一遍。正式版本在 `fw-AC63_BT_SDK_下载器/AGENTS.md`，
> 工作区根目录 `AGENTS.md` 是副本；**改完本文件必须同步复制到根目录**。

---

## 1. 项目定位

杰理 **AC632N（bd19）** LED 灯带控制器项目，配套一块**自研下载器板**
（AC6321 + SGM7227 模拟开关 + LDO/PMOS）。

下载器板只复刻官方下载器的"触发"能力：

```
接管目标 USB → 目标掉电 → SPI+DMA 发 usbkey → 上电 → 读 DP/DM 判断 ACK → 切给 PC
```

烧录由 PC 完成，下载器 MCU **不做 USB Host、不跑 BOT/SCSI**。

---

## 2. 术语

| 说法 | 指代 |
|---|---|
| 下载器 / 下载器板子 | 自研下载器板（AC6321） |
| 官方下载器 | 杰理官方 USB 下载器（`VID_1544 / PID_464B`） |
| 目标芯片 / 目标板 | 被烧录的 AC632N / bd19 |
| worker | PC 端常驻高权限任务进程（`tools/jl_worker.py`） |

---

## 3. 目录与文档地图

| 路径 | 内容 |
|---|---|
| `fw-AC63_BT_SDK/` | 目标芯片（灯带控制器）固件 SDK |
| `fw-AC63_BT_SDK_下载器/` | **下载器固件工程（主要开发区）** |
| `fw-AC63_BT_SDK_下载器/apps/src/` | 用户代码层（app / port / driver） |
| `fw-AC63_BT_SDK/docs/` | 烧录协议、逆向分析（15 篇） |
| `fw-AC63_BT_SDK/tools/` | PC 端工具（worker、抓包、Frida） |
| `fw-AC63_BT_SDK/jltool/` | **重构版工具**（core / cli，service、gui 预留） |
| `refs/` | 开源参考（jielie / PY32 / FM-1 / 立创采集） |
| `sch_schematic1_2026-12-04.pdf` | 下载器原理图 |

**下载器文档（`fw-AC63_BT_SDK_下载器/docs/`）**

| 文件 | 用途 |
|---|---|
| `杰理下载器资料整合.md` | **总纲**，先看这份 |
| `资料索引.md` | 全部资料的位置索引 |
| `开发日志.md` | **过程记录（倒序，最新在最上面）** |
| `工程配置与示例对照.md` | `CONFIG_APP_*` → `ACTION_*` → `examples/` 映射 |
| `USB能力调研.md` | SDK 的 Host/MSC/PHY 能力 |
| `开源方案调研.md` | kagaimiq / PY32 / 立创 V2,V3 / FM-1 |
| `历史实现分析.md` | 旧 `fw-AC63_GP_MCU` 原型分析（未跑通） |
| `RTOS影响分析.md` | 任务化、临界区、WDT |

**目标芯片文档（`fw-AC63_BT_SDK/docs/`）重点**

| 文件 | 用途 |
|---|---|
| `烧录调试完整记录.md` | PC 端烧录协议总入口 |
| `MCU烧录协议总表.md` | 命令表（移植用） |
| `BD19-UBOOT-MSC协议.md` | ROM MSC/SCSI 细节 |
| `DTR触发进Boot实测.md` | DTR 触发实测 |

---

### 4.0 重构版工具（jltool）

**启动服务（管理员，一次）**

```powershell
cd fw-AC63_BT_SDK
python -m jltool.cli.main serve
```

**客户端命令（普通权限）**

```powershell
python -m jltool.cli.main status
python -m jltool.cli.main info
python -m jltool.cli.main boot
python -m jltool.cli.main phase1
python -m jltool.cli.main flash --reset
python -m jltool.cli.main read --addr 0x0 --len 0x2000
python -m jltool.cli.main raw --opcode 0xFC --sub 0x0C --addr 0x9C4
```

- 架构：`cli → service（127.0.0.1:9527 JSON-RPC）→ core`
- 提权只在 `serve` 一次；GUI 以后直接复用 `service/client.py`

## 4. 快速开始

### 4.1 构建下载器固件

```powershell
$env:PATH = "C:\JL\mc\bin;C:\msys64\usr\bin;C:\JL\pi32\bin;" + $env:PATH
cd fw-AC63_BT_SDK_下载器
make ac632n_spp_and_le
```

- GNU Make 3.80 不支持 `$(file ...)`，board Makefile 已设 `LINK_AT ?= 0`；
- 需要 `mkdir_win.exe`（已从 msys 复制到 `C:\JL\mc\bin`）；
- 产物：`cpu/bd19/tools/app.bin`、`cpu/bd19/tools/download/data_trans/jl_isd.bin`。

### 4.2 PC 端烧录/测试

```powershell
# 首次：提权启动 worker（只弹一次 UAC）
powershell -File fw-AC63_BT_SDK\tools\jl_restart_worker.ps1

# 之后免提权
python fw-AC63_BT_SDK\tools\jl_job.py ping
python fw-AC63_BT_SDK\tools\jl_job.py boot        # DTR 触发进 boot
python fw-AC63_BT_SDK\tools\jl_job.py phase1      # 加载 uboot 并跳转
python fw-AC63_BT_SDK\tools\jl_job.py flashall    # 全片烧录
python fw-AC63_BT_SDK\tools\jl_job.py raw opcode=0xFC sub=0x0C addr=0x9C4 din=1 dlen=16   # 复位
```

### 4.3 串口

| 用途 | 端口 | 波特率 | 说明 |
|---|---|---|---|
| 触发进 boot | `COM7`（CH9102） | 115200 | `DTR=1` 保持 0.35s |
| 芯片日志 | `COM4` | 1,000,000 | 下载器板日志脚 **PA00**；灯带板是 PB07 |

---

## 5. 开发规则（必须遵守）

### 5.1 工作流程

1. **动手前**：读本文 → `杰理下载器资料整合.md` → 相关专题文档；
2. **改代码**：只改 `apps/src/` 与必要的 board 配置；不要随意动 SDK 库；
3. **改完**：`make ac632n_spp_and_le` 必须通过；
4. **记录**：在 `docs/开发日志.md` **顶部**追加一条（时间节点 / 背景 / 问题 / 解决 / 结果）；
5. **提交**：中文提交信息，`type(scope): 描述`。

### 5.2 禁止事项

- ❌ 未编译通过就提交；
- ❌ 未上板验证却在文档里写"已验证/已跑通"；
- ❌ 同时打开多个 `CONFIG_APP_*`；
- ❌ 未确认就声称"完成"——没验证的写成"未验证/待测"；
- ❌ 改动 SDK 源文件后不记录原因。

### 5.3 验证口径

| 说法 | 含义 |
|---|---|
| 编译通过 | `make` 成功，产物生成 |
| 已验证 | 有实测数据（日志/波形/回读）支撑 |
| 未验证 | 只编译过，没上板 |

---

## 6. 下载器固件结构

```
apps/src/
├── config.h              # 引脚 / 时序参数
├── app/
│   ├── app_main.c        # os_task_create(dl_task) + 初始化
│   └── app_downloader.c  # 状态机 + 灯语 + 按键处理
├── port/
│   ├── port_power.c      # PB03 LDO/目标供电
│   └── port_mux.c        # PA01/02/05/06 SGM7227
└── driver/
    ├── usbkey.c          # usb1_iomode + SPI1 DMA 发 0x16EF
    ├── spi_cfg.c         # spi1_p_data → DP1/DM1，50kHz
    ├── boot_check.c      # DP/DM 双低判定
    ├── led.c             # 五种灯语
    └── key.c             # KEY_MODE / KEY_RESET 消抖
```

状态机：`TAKEOVER → POWER_OFF → SEND_KEY → HANDOFF → DONE`，ACK 连续 3 次确认。

---

## 7. 关键事实（别再踩）

| 项 | 结论 |
|---|---|
| usbkey | `0x16EF`，MSB first，**D+ 时钟 / D- 数据**，约 50kHz |
| ACK | **DP、DM 同时为低**（旧实现：双低持续 100 次） |
| 上拉 | 检测脚需 **<4.7k** 外部上拉 |
| 掉电 | ≥250ms（目标板电容大时 2500ms） |
| usbkey 引脚 | USB1 DP1/DM1（`usb1_iomode(1)` 切普通 IO） |
| SPI 配置 | 必须覆盖 `spi1_p_data` 到 DP1/DM1，SDK 默认 PB06/PB07/PB05 |
| AT 串口 | `UART_DB` 占用 PA01/02/05/06，**与 mux 冲突**；当前 AT app 关闭 |
| 日志脚 | 下载器板 **PA00**（灯带板 PB07） |
| 写保护块 | 0x21FF0 的 "ISDU" 16 字节由芯片侧维护，不用写 |
| 写保护（重要） | **实测保护范围 0x0–0x1FFFF（低 128KB）**，`FC/13` 擦 / `FB/04` 写**静默失败**（status 仍返回 0，回读不变）→ 写完必须回读校验。官方工具的「更新写保护参数成功」**不代表已解开**（实测清不掉）。机制是 SPI flash 状态寄存器 BP 位（见 `fw-AC63_BT_SDK/docs/写保护命令逆向.md`） |
| 擦除/写入 | `FC/13` 擦除；`FB/04` 写入，tail = CRC16-XMODEM 大端 |
| 读取/复位 | `FD/05` 读（需先 phase1 跳转）；`FC/0C` 复位（addr=延时 ms，**也需先 phase1**，ROM 阶段返回 CHECK CONDITION） |

### 7.1 控制台编码（中文乱码）

**结论：控制台保持 GBK（936），只在调用 `usbipd` 时临时切 UTF-8。**

| 工具 | 输出编码 | 说明 |
|---|---|---|
| `usbipd` | UTF-8 | 用 `usbstat` 查看（自动临时切换） |
| 杰理工具链（make / isd_download / download.bat） | GBK | 必须保持 936，否则乱码 |
| 我们的 Python 脚本 | — | `jl_lib.py` / `jltool` 已显式按 UTF-8 解码 usbipd |

**正确做法**

```powershell
chcp 936          # 默认就用 GBK
usbstat           # 查看 USB 状态（内部临时切 UTF-8）
```

**不要**把整个控制台切成 65001，否则杰理工具输出会变成乱码。

---

## 8. 宏配置

- 选 app：`apps/spp_and_le/include/app_config.h` 的 `CONFIG_APP_*`，**只能一个为 1**；
- 当前 `CONFIG_APP_SPP_LE=1`（`examples/trans_data`），`AT_COM=0`；
- 板级：`board/bd19/board_ac632n_demo_cfg.h`（引脚、UART、USB、SPI、按键、BT profile）；
- `USER_SUPPORT_PROFILE_SPP=1`：SPP 已使能；
- 详见 `docs/工程配置与示例对照.md`。

---

## 9. 日志与文档约定

**开发日志（必须维护）**

- 文件：`docs/开发日志.md`
- **倒序，最新在最上面**
- 每条包含：时间节点 / 背景 / 做了什么 / 问题 / 解决 / 结果
- 每完成一项工作就在**顶部**追加，不要只写一行结论

**其它**

- 新增文档后更新 `docs/资料索引.md`；
- 提交信息用中文。

---

## 10. 测试验证

按 `A 连线 → B 板级 bring-up → C usbkey 波形 → D 进 boot → E 切换烧录 → F 异常` 顺序，
每项记录方法与判据（清单见开发日志 12-05 条目）。

上板前先确认：COM7 可用、COM4 接 PA00、官方下载器/目标连接正确。

---

## 11. 当前状态

- ✅ PC 端烧录协议已验证（FC/13、FB/04+CRC、FD/05、FC/0C）
- ✅ 下载器固件框架 + SPI+DMA usbkey + 按键/LED + RTOS 任务，编译通过
- ✅ 文档体系：总纲、资料索引、工程配置对照、开发日志
- ⏳ 未上板验证：usbkey 波形、ACK、mux/电源时序、端到端触发
- ⏳ SPP 命令通道：SPP 已使能，待接命令解析
- ⏳ 测试清单 A–F 尚未执行

**下一步**：上板 bring-up → 波形验证 → 目标进 boot → 端到端烧录。
