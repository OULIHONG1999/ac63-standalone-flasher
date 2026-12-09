> 📎 **历史存档。** 记录于逆向过程中，部分结论可能已被后续实测修正。
> 当前有效结论见 `../01_协议规格.md` 与 `../02_逆向时间线.md`。

# RTOS 影响分析（下载器固件）

> SDK：AC63 BT SDK（FreeRTOS + `os_api`）
> 结论：**SPI 生成的 usbkey 波形不受调度影响，但状态机、日志、ACK 采样窗口需要按 RTOS 调整。**

---

## 1. SDK 的 RTOS 情况

- 内核：FreeRTOS（`include_lib/system/os/FreeRTOS/`）
- 统一封装：`os_task_create` / `os_sem_*` / `os_time_dly` 等（`os_api.h`）
- `sys_timer_add` 的回调运行在**定时器任务上下文**，不是中断；
  回调里做长阻塞会拖慢整个定时器任务。

---

## 2. 当前实现的位置

| 项 | 现状 | 风险 |
|---|---|---|
| 状态机 | `sys_timer_add(..., 10ms)` 回调 | 低（每 tick 只做少量工作） |
| usbkey 发送 | `spi_dma_send` 2 字节 @50kHz ≈ **320µs** | 阻塞定时器任务 320µs/10ms，可接受但偏高 |
| ACK 检测 | 释放 SPI → 读 DP/DM → 恢复 SPI | 窗口内若被抢占，其他任务不能碰这些引脚（当前无冲突） |
| 日志 | `printf` 在状态切换时 | UART 阻塞，可能引入 ms 级抖动 |
| 掉电等待 | 状态计数，无阻塞 | ✅ 正确 |
| WDT | 未处理 | 需在任务循环里清看门狗 |

---

## 3. 关键结论

1. **波形本身不受 RTOS 影响**：SPI 时钟由硬件产生，一旦启动，
   50kHz/16bit 的时序与任务调度无关。
2. **受影响的只是“重复发送的间隔”**：两次 key 之间可能被其他任务拉长。
   芯片是软件接收 + 定时器捕上升沿，间隔抖动通常可接受，但应尽量连续发送。
3. **ACK 采样窗口要短且原子**：释放 SPI → 读电平 → 恢复 SPI 这段
   建议用临界区（关中断几十 µs）保护，避免恰好被抢占后误判。
4. **printf 要移出热路径**：只在状态变化时打印，或用异步日志。

---

## 4. 建议架构

```
os_task_create(dl_task, NULL, prio=中等, stk=2K, ...)
        │
        ▼
dl_task():
  while(1) {
      wdt_clear();
      switch(state) { ... }        // 非阻塞
      os_time_dly(1);              // 10ms 或更短
  }
```

要点：

| 项 | 做法 |
|---|---|
| 状态机 | 专用任务，替代 sys_timer 回调 |
| 等待 | `os_time_dly` / `msleep`，不用忙等 |
| 按键触发 | key driver 消息 → 信号量唤醒任务 |
| 关键窗口 | `local_irq_disable()` / `local_irq_enable()` 包住 ACK 采样 |
| 日志 | 状态切换时打印；必要时用环形缓冲 + 日志任务 |
| WDT | 任务循环内 `wdt_clear()` |
| 引脚独占 | 确认无其他任务使用 DP1/DM1（当前 `TCFG_PC_ENABLE=DISABLE`，无 CDC 占用） |

---

## 5. 与 USB 设备的冲突检查

`board_ac632n_demo_cfg.h`：

```
TCFG_PC_ENABLE     = DISABLE   // CDC 未使能
TCFG_UDISK_ENABLE  = DISABLE   // 不做 U 盘
```

因此 USB1 引脚不会被 USB 设备栈占用，`usb1_iomode(1)` + SPI1 重定向安全。

> 注意：若以后打开 CDC（`TCFG_PC_ENABLE=ENABLE`），会与 usbkey 抢 USB1 引脚，
> 必须在下载器模式下关闭 CDC。

---

## 6. 验证方法

1. **COM4 日志**：状态切换时间戳，确认 10ms tick 是否稳定；
2. **逻辑分析仪**：抓 DP/DM，检查
   - key 波形：16bit、MSB first、约 50kHz；
   - ACK：DP/DM 同时拉低 1~2ms；
3. **长时间运行**：反复触发 50 次，确认不丢握手、不死机。

---

## 7. 改动清单

| 文件 | 改动 |
|---|---|
| `apps/src/app/app_main.c` | 改为 `os_task_create` 建下载器任务，替代 `sys_timer_add` |
| `apps/src/app/app_downloader.c` | 循环内 `os_time_dly(1)`，去掉 tick 依赖 |
| `apps/src/driver/usbkey.c` | ACK 采样加临界区保护 |
| `apps/src/app/app_main.c` | 任务循环加 `wdt_clear()` |
| 日志 | 仅在状态变化时 `printf` |
