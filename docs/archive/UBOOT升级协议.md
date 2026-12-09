> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# uboot 升级协议（开源版）——比 ROM 的 SCSI 隧道简单得多

> 来源：<https://gitee.com/axushilong/fw-bootloader_from-jl>
> 该工程是 JL 系列（AC63/…）的 user boot，带 **UART 升级**和 **USB HID 升级**两套协议，
> 附 PC 上位机源码（`update_tools/win-uart`、`win-usb_hid`、`android-usb_hid`）。
> 本 SDK 的 `uboot.boot` 里能搜到 `UARTUPDATE`、`app_dir_`、`_CUSTOM`，很可能就是这套代码。

---

## 1. 数据包格式

多字节小端，CRC16 = **CRC-CCITT (XMODEM)**，回复用相同指令。

```
AA 55 | cmd_len(u16) | cmd(u8) | rsp_status(u8) | param[] | crc16(u16)
```

- `cmd_len` = cmd + rsp_status + param 的长度
- **cmd 起的 body 会用 4 字节密钥做 XOR 加密**（默认密钥 12345678 十进制，即 `0x00BC614E`）
- CRC16 覆盖 `sync..param`（不含 CRC 自身）

## 2. 指令

| 指令 | 值 | 参数 | 说明 |
|---|---|---|---|
| DEVICE_INIT | 0xC0 | file_name[16] + mode | 获取区域地址/长度/对齐 |
| DEVICE_CHECK | 0xC1 | sdk_id(u32) | 读 PID/VID/sdkID，校验是否匹配 |
| ERASE | 0xC2 | address(u32) + type(u32) | 擦除（1=page, 2=sector, 3=block） |
| WRITE | 0xC3 | address(u32) + len(u32) + data[] | 写 Flash |
| FLASH_CRC | 0xC4 | address + len + block_size | 读回 CRC 列表 |
| EX_KEY | 0xC5 | secret_key(u32) | 交换密钥（可选） |
| REBOOT | 0xCA | 无 | 升级完成复位 |

回复状态：`0` 成功、`1` CRC 错、`2` SDK ID 错、`3` 其他错。

## 3. 两种物理通道

| 模式 | 配置 | 说明 |
|---|---|---|
| **UART** | `USB_MODE=0` | `ut_device_mode(tx, rx, baud)`；本 SDK 的 `isd_config.ini` 里 `UTTX=PA05`、`UTBD=1000000`；包长默认 4K，写块 `JL_MAX_WRITE_SIZE=1024` |
| **USB HID** | `USB_MODE=1` | 枚举 **VID 0x4C4A / PID 0x4155**；HID 包 64B，实际数据 = 64 - 命令头 |

## 4. 升级流程

```
DEVICE_INIT("app_dir", 0)      → 拿到 upgrade_addr / upgrade_len / eoffset / align
DEVICE_CHECK(sdk_id)           → 校验 PID/VID/sdk_id
FLASH_CRC(addr, len, block)    → 先比对，相同则直接 REBOOT
ERASE(addr, type)
WRITE(addr, 1024, data) ...    → 循环写
FLASH_CRC(...)                 → 校验
REBOOT
```

升级文件就是 `jl_isd.bin`（本工程 `cpu/bd19/tools/download/data_trans/jl_isd.bin`，136 KB）。

## 5. 进入升级模式

- **I/O 触发**：uboot main 里检测某个 IO 电平，决定是否进升级流程；
- **软件复位触发**：SDK 里把 magic `{'u','b','o','o','t',0x5a,'s','t'}` 写到 `nvram_list`
  （BD19 = `0x800`），然后 `cpu_reset()`；uboot 看到 magic 就进升级模式。

## 6. 对无线烧录中间件的意义

这条路比 ROM 的 SCSI 隧道（0xFB/0xFD + 会话加密）简单得多：

```
BLE/WiFi 上位机 → 中间件 MCU → UART(PA05/PP00,1Mbps) 或 USB HID(4C4A:4155) → uboot
```

- 不需要官方下载器、不需要 usbkey、不需要断电复位（软件 magic / IO 触发即可）；
- 协议是公开的，帧格式/指令/CRC/密钥都明确；
- 升级文件就是 `jl_isd.bin`；
- UART 方案对中间件最友好：一颗带 BLE/WiFi 的 MCU + 一路 UART 就能做，甚至不需要 USB Host。

## 7. 待确认

1. **本 SDK 的 uboot 是 UART 模式还是 USB HID 模式**（`USB_MODE` 编译宏）？
2. UART 的 TX/RX 实际引到哪两个脚（PA05/PP00 还是 PB05）？板上有没有测试点？
3. 升级触发是 IO 还是软件 magic？对应哪个 IO / 是否需要改 SDK？
