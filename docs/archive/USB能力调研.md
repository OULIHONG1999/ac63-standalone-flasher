> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# AC632N USB 能力调研（下载器 SDK）

> 目标：确认板载 MCU（AC6321/AC632N）能否作为 USB Host 去烧录杰理目标芯片。
> 结论：**可以。SDK 自带完整 USB Host 协议栈 + MSC 主机驱动 + PHY 手动驱动位。**

---

## 1. 现有能力

### 1.1 USB Host 协议栈（源码齐全）

目录：`apps/common/device/usb/host/`

| 文件 | 作用 |
|---|---|
| `usb_host.c` | 主机核心：挂载/卸载/复位/端点中断/信号量 |
| `usb_storage.c` | **MSC 主机驱动**：CBW/CSW、INQUIRY、READ CAPACITY、READ/WRITE(10) |
| `usb_bulk_transfer.c` | 批量传输（同步/异步） |
| `usb_ctrl_transfer.c` | 控制传输 |
| `adb.c` / `aoa.c` / `hid.c` / `audio.c` | 其他主机类 |

关键 API（`include_lib/driver/device/usb/host/usb_host.h`）：

```c
u32 usb_host_mount(usb_dev id, u32 retry, u32 reset_delay, u32 mount_timeout);
u32 usb_host_unmount(usb_dev id);
u32 usb_host_remount(usb_dev id, u32 retry, u32 delay, u32 ot, u8 notify);
```

MSC 主机（`apps/common/device/usb/host/usb_storage.h`）：

```c
int usb_msd_parser(struct usb_host_device *host_dev, u8 interface_num, const u8 *pBuf);
struct mass_storage { struct usb_scsi_cbw cbw; struct usb_scsi_csw csw; ... };
```

`usb_storage.c` 内部已实现：`usb_stor_inquiry / test_unit_ready / mode_sense6 /
request_sense / read_capacity / read / write`，均为标准 SCSI。

### 1.2 构建状态

- 主机源码**已经在** `apps/spp_and_le/board/bd19/Makefile` 的 `c_SRC_FILES` 里；
- 开关：`TCFG_UDISK_ENABLE`（当前 **DISABLE**），位于 `board_ac632n_demo_cfg.h`；
- `usb_host_config.c` 由 `TCFG_UDISK_ENABLE || TCFG_ADB_ENABLE || ...` 控制。

### 1.3 OTG

`include_lib/driver/device/usb/otg.h` 提供 `HOST_MODE / SLAVE_MODE / CHARGE_MODE` 状态机与
`OTG_HOST_MODE` 标志，可做主从切换。

### 1.4 usbkey 的硬件基础（关键）

`include_lib/driver/cpu/bd19/asm/usb.h` 中有 USB PHY 手动控制位：

```
DPOUT / DMOUT      —— 直接驱动 DP/DM 输出值
DP_SE / DM_SE      —— 输出使能
DPPD / DMPD        —— 下拉
DPPU / DMPU        —— 上拉
DPCHKDP / CHKDPO   —— 检测
```

**这意味着软件可以绕过 USB 控制器，直接 bit-bang DP/DM**，
也就是可以在目标上电瞬间发送 `0x16EF` 的 usbkey 时序。

### 1.5 设备侧（可用于自测）

`apps/common/device/usb/device/` 下有 `msd.c`、`msd_upgrade.c`、`hid.c`、`cdc.c`、`uac1.c`，
可以模拟一个 MSC 设备做回环测试。

---

## 2. 对下载器设计的结论

| 需求 | 结论 |
|---|---|
| MCU 做 USB Host 枚举目标 | ✅ 有完整协议栈 |
| 枚举目标 boot MSC（4C4A:3442） | ✅ MSC 主机驱动现成 |
| 发送私有 SCSI（FB/06、FD/07、FB/08、FC/13、FB/04、FD/05、FC/0C） | ⚠️ 需自行组 CBW（用 `usb_bulk_only_send/receive` + `scsi.h` 的 CBW/CSW 结构），或扩展 `usb_storage.c` |
| 目标断电/上电 | ✅ GPIO + MOSFET（U7/U8） |
| usbkey 0x16EF | ✅ PHY 手动位可 bit-bang（需自己实现时序） |
| PC/MCU 切换 | ✅ 原理图的 SGM7227 + IO_SEL |

## 3. 需要做的工作

1. 打开 `TCFG_UDISK_ENABLE`，验证 `usb_host_mount` 能枚举目标 MSC；
2. 在 `apps/src` 下实现自定义 BOT 层：
   - 用 `usb_bulk_only_send/receive` 发 CBW / 收 CSW；
   - CDB 就是我们的 16 字节私有命令；
   - 数据阶段用 bulk 传输；
3. 实现 usbkey：上电前用 `DPOUT/DMOUT + DP_SE/DM_SE` 按 0x16EF 时序翻转；
4. 电源与 SEL 控制：GPIO 驱动 MOSFET 和模拟开关；
5. 与 PC 端已验证的协议对齐（见主仓库 `docs/烧录调试完整记录.md`）。

## 4. 参考

- PC 端烧录协议实现：`fw-AC63_BT_SDK/tools/jl_lib.py`、`portable/jl_downloader.c`
- 协议总表：`fw-AC63_BT_SDK/docs/MCU烧录协议总表.md`
- 实测记录：`fw-AC63_BT_SDK/docs/烧录调试完整记录.md`
