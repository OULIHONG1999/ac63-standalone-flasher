# AC63 自研下载器 / AC63 Standalone Flasher

不依赖杰理官方 `isd_download.exe`，直接用 **SCSI 透传 + 明文 CDB 协议** 对 AC632N(BD19) 完成「进 boot → 上传 loader → 擦除 → 写入 → 回读校验 → 运行」全链路烧写。

> **一句话结论**：芯片侧收的是**明文协议**。官方工具在**上位机**把命令和载荷加密混淆后再发到 USB 总线上，所以抓包看起来"处处加密"。绕开它不需要破解任何算法。

---

## 它解决什么问题

- 官方下载器必须装厂商工具、必须走它的 GUI/命令行，且只能在 Windows 上跑。
- 想做**自动化产线烧录**、**CI 里烧板子**、**Linux/树莓派离线烧录**，官方工具都不好用。
- 想搞清楚**写保护为什么写不进**——答案不是芯片加密，是 SPI NOR 的 SR 寄存器 BP 位。

本项目给出：协议规格、可运行实现、真机实测数据、以及一整套**已证伪的假设清单**（避免后来者重走弯路）。

---

## 特性

| 能力 | 状态 |
| --- | --- |
| 进 boot 态（DTR 脉冲，无需手按） | ✅ 稳定 |
| **进 boot 态（固件侧 IO 检测 / CDC 命令）** | ✅ 无需接线、无需 DTR |
| 上传 loader 到 RAM | ✅ 46×512B 明文，回读零差异 |
| 全片读取（512 KB） | ✅ 0.8 s |
| 4 KB 扇区擦除 | ✅ |
| 分块写入 + CRC16 校验 | ✅ |
| 整片回读逐字节比对 | ✅ 零差异 |
| 解除 SR 写保护 | ✅ `FC/09`+`FC/0A`+`FC/14` |
| 运行固件（复位） | ✅ |
| **一条命令闭环：发命令 → 烧 → 复位** | ✅ `reburn.py`，单轮约 10 s |
| **固件侧 CDC 日志镜像** | ✅ 业务代码零改动，`printf` 全量镜像 |
| **链路稳定性压测** | ✅ `stress_test.py`，四项可单独开关 |
| 恢复写保护 | ⚠️ 未实现 |

实测吞吐：57 扇区 / 233472 B / 约 1.9 s（**120 KB/s** 上下）。

---

## 快速开始

**环境**：Windows 10/11 + Python 3.8+ + 一块 AC632N 目标板 + 一个能拉 DTR 的 USB 串口（CH9102 等）。

```powershell
pip install pyserial

# 0. 确认进 boot：需要 loader 文件（见 firmware/README.md，需自备）
python tools\jl_own.py boot

# 1. 读整片（512KB），得到基线
python tools\jl_own.py dump baseline.bin

# 2. 写入固件镜像（自动擦+写+回读校验）
python tools\jl_own.py write 0x0 jl_isd.bin

# 3. 跑起来
python tools\jl_own.py run

# 其它
python tools\jl_own.py info              # 读 flash ID
python tools\jl_own.py erase 0x20000 0x1000
```

串口号默认自动探测 CH9102（`1A86:55D4`），也可以显式指定：

```powershell
$env:JL_PORT="COM7"
python tools\jl_own.py --port COM7 boot
```

### 两个版本，选一个用

| 文件 | 说明 |
| --- | --- |
| `tools/jl_own.py` + `tools/jl_lib.py` | **拆分版**。Win32 / 协议 / 操作分层，改起来清楚 |
| `tools/ac63flash.py` | **单文件版**。一个文件，零依赖（除 `pyserial`），拷走就能用 |

命令行**完全一致**，把上面所有命令里的 `jl_own.py` 换成 `ac63flash.py` 即可。两版在真机上读过同一区段、哈希一致；写入由单文件版完成、回读校验由拆分版完成，交叉验证通过。原理与实测数据见 [`docs/06_单文件版原理与测试.md`](docs/06_单文件版原理与测试.md)。

---

## 零接线烧录：一条命令闭环

传统做法要手按按键、或者靠串口 DTR 拉 boot 脚。两种都不适合自动化和产线。

本项目的做法是把「进 boot」搬进固件：

1. 固件跑起来后枚举一个 CDC 虚拟串口（`4C4A:4155`）
2. 往里发 `boot`，芯片软复位进 USB 下载模式（`4C4A:3442`）
3. 工具自动接管，烧完复位回固件

### 图形界面（推荐日常用）

双击 `tools\flasher_gui.bat`，或：

```powershell
python tools\flasher_gui.py
```

窗口里选固件 → 点「一键下载」，六步全自动：进 boot → 传 loader → 解锁写保护 → 逐扇区擦写 → 整片回读校验 → 复位并确认重新枚举。进度条与日志实时显示。

![烧录完成](docs/img/flasher_gui_done.png)

固件路径没指定时会自动猜工程默认产物 `cpu\bd19\tools\download\data_trans\jl_isd.bin`。

窗口底部两个辅助按钮：「只进 BOOT」把板子推进下载模式停住，「复位运行」把停在 boot 的设备拉回固件。

> 烧之前记得关掉串口助手（SerialDebug 等），它开着会占住 CDC 端口，工具会提示「CDC 端口被占用」。

### 命令行

```powershell
python tools\reburn.py jl_isd.bin
```

```
[0/4] 烧录通道 COM4   固件 jl_isd.bin (233472 B)
[1/4] 发 boot 命令到 COM11
[2/4] 等设备进入 USB boot
    已进入 boot (0.4s)
[3/4] 烧录 jl_isd.bin
    回读校验：一致
[4/4] 复位回固件
完成。固件已回到 COM11
```

固件侧源码在 [`firmware/apps_src/`](firmware/apps_src/)，接入步骤见 [`firmware/README.md`](firmware/README.md)。
原理（为什么不能用 `--wrap`、环形缓冲怎么防撕裂）见 [`docs/08_固件侧_CDC日志镜像原理.md`](docs/08_固件侧_CDC日志镜像原理.md)。

两个端口不是一回事：`--cdc` 是固件态虚拟串口（发命令），`--port` 是烧录通道（传 CDB）。都能自动探测，探测不到时手工指定。

---

## 稳定性

`tools/stress_test.py` 四项独立开关，跑完出汇总表：

```powershell
python tools\stress_test.py --ping 50 --log 20 --boot 5 --cycles 2 --bin jl_isd.bin
```

| 项 | 内容 | 实测 |
| --- | --- | --- |
| 命令回显 | 连续 N 次 ping，统计成功率与延迟 | 50/50，中位 508 ms |
| 日志洪水 | 触发 300 行洪水，统计吞吐/乱码/丢包 | 331~396 行，乱码 0，`drop=0` |
| boot 往返 | 进 boot → 回固件，重复 N 次 | 5/5，进 boot 0.3~0.4 s |
| 整轮实烧 | 完整烧写 → 复位 → 校验枚举 | 3/3，单轮 10.2 s |

完整数据与改造前后的 bug 复盘见 [`docs/09_稳定性压测报告.md`](docs/09_稳定性压测报告.md)。

---

16 字节 CDB，走 SCSI `DeviceIoControl` 透传到 `\\.\X:` 卷（**不需要管理员权限**）：

```
[0]    op
[1]    sub
[2:6]  addr   大端
[6:8]  len    大端
[8]    00
[9:11] CRC16-CCITT(载荷) 小端, poly=0x1021, init=0
[11:16] 填充，芯片不校验
```

| 命令 | 作用 |
| --- | --- |
| `FD/05` | 读 flash |
| `FB/04` | 写 flash |
| `FB/01` | 擦 4 KB 扇区 |
| `FB/06` | 写 RAM（上传 loader 用） |
| `FD/07` | 读 RAM |
| `FB/08` | 跳转执行（addr + arg） |
| `FC/0B` | 读 flash ID |
| `FC/0C` | 复位并运行（参数=延时 ms） |
| `FC/09` `FC/0A` `FC/14` | 解除写保护（三条，按序） |
| `FC/13` | 范围 CRC 校验（**不是擦除**） |

完整说明见 [`docs/01_协议规格.md`](docs/01_协议规格.md)。

---

## 目录

```
docs/     01 协议规格        02 逆向时间线       03 复现步骤（完整）
          04 踩坑与证伪清单   05 固件侧 PWM      06 单文件版原理与测试
          07 BOOT 按键进下载  08 CDC 日志镜像原理  09 稳定性压测报告
          10 空闲时CDC掉线排查  11 三条进boot路径与SDK下载模式
tools/    flasher_gui.py（桌面一键烧录）+ flasher_gui.bat（双击启动）
          ac63flash.py（单文件版）、jl_own.py + jl_lib.py（拆分版）
          reburn.py（一条命令闭环）、stress_test.py（压测）、parse_usb.py（抓包解析）
          cdc_keepalive.py（占住 CDC 端口，避免空闲掉线）
data/     自研实测命令表、官方抓包命令分布
firmware/ apps_src/（固件侧源码：CDC 镜像 + 开机 BOOT 检测）、镜像与 loader 获取说明
```

**三条进 boot 路径要一起看**：开机 IO 检测（B）、CDC 发命令（C）、DTR 拉低（A）
最后都收敛到同一处——往 RAM `0x800` 写 boot tag 再软复位。完整串联图、
loader 与镜像的实测关系、SDK 里 `go_mask_usb_updata()` 的原始实现，
见 [`docs/11_三条进boot路径与SDK下载模式.md`](docs/11_三条进boot路径与SDK下载模式.md)。

**从哪开始**：想在别人板子上跑通，直接看 [`docs/03_复现步骤.md`](docs/03_复现步骤.md)，每一步都有预期输出。

`docs/archive/` 保留了逆向过程中的**原始笔记**，包括后来被推翻的"加密"结论。**读之前先看 `docs/archive/README.md` 的作废标记**，别把弯路当结论。

---

## 关于二进制文件

本仓库**不包含**：厂商 SDK 源码、官方下载器、loader 二进制、固件镜像、原始抓包。

原因见 [`NOTICE.md`](NOTICE.md) —— 这些属厂商版权物，公开分发不合适。README 里给了**自己从官方工具/自己抓包提取**的方法，正常使用者手上都有这些文件。

---

## 实测证据

| 项 | 结果 |
| --- | --- |
| loader 明文上传 23552 B | RAM 回读零差异 |
| 全片 512 KB 读取 | 0.8 s，MD5 `0c38a6fc…` |
| 明文写 + 回读 | 零差异 |
| 59 扇区整区擦写 | 擦 0.2 s / 写 1.9 s / 回读全一致 |
| 固件启动 | 正常跑起来，灯亮 |
| 官方 vs 自研写入 | 除 `0x21FF0` 的 13 字节 `ISDU` 标记块外**逐字节相同** |
| 单文件版 vs 拆分版（读） | 同区段 4 KB，MD5/SHA256 一致 |
| 单文件版写 / 拆分版读 | 写 `0x7F000` 花样 → 拆分版独立回读，SHA256 一致 → 恢复原内容 |
| 免管理员设备识别 | 卷级 `IOCTL_STORAGE_QUERY_PROPERTY` 命中 `vendor='BD19'` |

最后一条是关键：那 13 字节是**下载工具自己盖的标记**，芯片从 `0x0` 启动不依赖它。

---

## 免责声明

仅用于**自有设备**的互操作研究与固件烧写自动化。不绕过任何安全机制以外的商业保护，不提供厂商固件的再分发。使用前请确认你拥有相应设备的处置权，并遵守当地法律。详见 [`NOTICE.md`](NOTICE.md)。

## License

代码 MIT；文档 CC BY 4.0。见 [`LICENSE`](LICENSE)。