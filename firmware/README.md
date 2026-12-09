# 固件镜像与 loader

本目录**不含**任何二进制文件（原因见仓库根目录 `NOTICE.md`）。

`jl_own.py` 运行需要两样东西，都得你自己从合法渠道拿到：

---

## 1. loader：`uboot_area_wire.bin`（约 23 KB）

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

## 2. 固件镜像：`jl_isd.bin`（139264 B = 0x22000）

由厂商 SDK 的打包工具生成，输入是 `app.bin` 加一份 `isd_config.ini`。

典型流程（需要 SDK 环境）：

```
cpu\bd19\tools\ 目录下执行打包脚本
→ 产出 download\data_trans\jl_isd.bin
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

镜像固定 139264 字节，最后 13 字节是打包工具盖的 `ISDU` 标记块（位于 `0x21FF0`）。自研工具回读比对时会自动跳过这一段。

---

## 第一次操作前必做

```powershell
python tools\jl_own.py dump baseline.bin
```

完整读一份 512KB 基线存好。这是变砖后唯一的救命文件 —— 写到保护区内任何位置都可能让 bootloader 失效，而当前实现**没有恢复写保护**的功能。