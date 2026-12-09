> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# boot 触发验证（COM7 DTR）与状态机实测

> 状态：**已验证闭环**（A/B 对照），2026-12-05 15:26。
> 结论：项目文档写的"DTR=1 保持 0.35s 进 boot"是对的，且能稳定复现；RTS 无效。

---

## 一、项目内的方法出处（原文口径）

| 文档 | 位置 | 内容 |
|---|---|---|
| `backup\jl_tools_20261205_1040\dl_docs\开发日志.md` | 305–315 行 | COM7 / 115200 / DTR 拉高 0.35s |
| `docs\命令速查.md` | 44、162 行 | 同上，附 boot 后等待 `4C4A:3442` |
| `AGENTS_downloader.md` | 66、92、102、220 行 | 进 boot 判定、JLDebug `1544:464B` 不可烧、进 boot 后需直插复位 |
| `tools\jl_job.py boot` | — | 投递 JSON 作业给 `jl_worker.py`（特权 worker）执行 |

硬件侧：`COM7 = USB-Enhanced-SERIAL CH9102`，实例 `USB\VID_1A86&PID_55D4\<序列号>`。

---

## 二、实测结果（A/B 对照）

判定依据不能用"设备在不在"，因为设备一直在（复位后 1 秒内就回来了）。正确指标是 PnP 的**到达时间** `DEVPKEY_Device_LastArrivalDate`。

| 时刻 | 动作 | LastArrivalDate | 磁盘 |
|---|---|---|---|
| 15:26:06.288 | 基线（上一次 DTR 之后） | 15:26:06.288 | `\\.\PHYSICALDRIVE2` |
| +8s | **空转，不打脉冲** | 15:26:06.288（未变） | 同上 |
| — | **DTR=1 → 0.35s → 0** | **15:26:31.494（更新）** | 同上（重枚举后仍为 BD19） |
| +8s | 空转 | 15:26:31.494（未变） | 同上 |
| — | **RTS=1 → 0.35s → 0** | 15:26:31.494（未变） | 同上 |

结论：
- **DTR 脉冲 = 芯片复位 + 重新枚举**，实测生效，且是可重复的（连打两次，两次都更新到达时间）。
- **RTS 完全无效**，与文档一致。
- 复位后重新枚举的设备还是 boot 模式：`BD19 UBOOT1.00 USB Device` → `\\.\PHYSICALDRIVE2`。

---

## 三、三个踩过的坑（下次别重复）

1. **别用 `Win32_DiskDrive.PNPDeviceID` 匹配 VID**：USB 大容量存储挂在 `USBSTOR\DISK&VEN_BD19&PROD_UBOOT1.00...` 上，根本没有 `VID_4C4A` 字样，会误判成"没有设备"。正确做法是按 `Model -like '*BD19*'` 匹配，或查 `Get-PnpDevice` 的 USB 节点。
2. **1 秒级轮询会漏掉重枚举**：设备消失到回来的间隔远小于 1 秒，`Get-PnpDevice`/`Get-CimInstance` 的轮询周期比这个间隔长，所以第一次测"打 DTR 没反应"是假阴性。改用 `LastArrivalDate` 前后对比，判据立刻清楚。
3. **`SetupDiGetClassDevsW(None,"USB",...)` 在本机返回空集**，别在这上面浪费时间。

---

## 四、附带发现：DTR 复位会清掉会话态（重要）

复位后在同一台设备上重试明文命令，全部被拒：

| 命令 | 结果 |
|---|---|
| `FD/05` 读 512B @0 | SCSI status = **2**（CHECK CONDITION），数据全 0 |
| `FD/05` 读 64B @0 | status = 2，全 0 |
| `FC/0C` 复位（addr=2000） | status = 2，全 0 |

对照：14:37 那批 worker 读取返回的是**真实数据**（`data_96d709b5.bin` 256B 全部非零）。

**由此修正 `逆向收尾交接.md` 第六节的表述**：`FD/05` / `FC/0C` 明文"✅"是有前提的——那一刻芯片停在**官方工具留下的会话态**里。DTR 一复位，会话态清零，明文通道立刻关闭，必须重新握手（`F5/01` 那一步）才能再发命令。所以"明文命令可用"不是上电属性，是会话属性。

这一条对 jltool 很关键：**自研客户端从 DTR 进 boot 之后，第一个动作必须是握手，不能直接发 `FD/05`。**

---

## 五、复现命令

```powershell
# 1) 当前是否在 boot + 拿到物理盘号（按 Model 匹配，别按 VID）
Get-CimInstance Win32_DiskDrive | Where-Object { $_.Model -like '*BD19*' } | Select DeviceID,Model

# 2) 打 DTR（走特权 worker，普通权限开不了 PhysicalDrive）
$j='<抓包目录>\jobs'; $id='t1'
@{id=$id;op='dtr';port='COM7';hold=0.35} | ConvertTo-Json -Compress | Set-Content -Encoding utf8 "$j\req_$id.json"

# 3) 判定是否重枚举：脉冲前后各取一次到达时间
(Get-PnpDeviceProperty -InstanceId 'USB\VID_4C4A&PID_3442\6&18AAB064&3&2' `
  -KeyName 'DEVPKEY_Device_LastArrivalDate').Data
```

一次性闭环脚本（本次用的就是它）：`dtr_proof.ps1`（工作区）。

---

## 六、仍未做的一件事

**会话种子的业务取值没标定**。算法已定死（`jl_crypto.py --selftest` PASS），但种子是"会话序号"还是"固定值"需要一条真实加密抓包：官方工具跑一次、USBPcap 抓 `4C4A:3442` 的流量，拿"已知 material + 一条密文 CDB"跑 `--seed-sweep` 扫 0~0x100000。

没做的原因：跑官方工具会真写 flash（当前 `<抓包目录>\jl_isd.bin` 上一次 `flashall` 是失败状态），属于会改板子状态的操作，留给明确指令后再做。命令已经现成：worker 的 `noenc_capture` 把 `-noenc` 去掉即可，或 `runtool` + 手动 USBPcap。