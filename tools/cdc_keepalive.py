#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""cdc_keepalive.py —— 占住 CDC 端口，防止主机侧把 USB 端口挂起

背景
----
这块板子挂在第三方 USB 集线器（WCH 1A86:8091）下面。集线器开了
"允许计算机关闭此设备以节约电源"，于是主机在**没有任何程序打开 CDC 端口**
时会把端口挂起，挂起恢复失败就表现为：

    设备消失 -> 重新枚举 -> 再挂起 -> 循环，周期 4~5 秒

实测证据（2026-12-10）：
  - 不打开端口：30 秒内 12 次掉线，PnP 设备整个消失又出现
  - 打开端口：DTR 置位与否、读不读数据，16 秒全部零掉线
  - 关掉端口静置 30 秒后重开：固件 sent 计数 333 -> 368（+35，一条 stat），
    没有归零 => 芯片从头到尾没重启，纯粹是 USB 层断开重连

所以只要有一个进程持续占用这个串口，掉线就不会发生。本工具干这件事。

用法
----
    python tools\\cdc_keepalive.py                # 前台，Ctrl+C 退出
    python tools\\cdc_keepalive.py --detach       # 后台常驻，PID 写到同目录
    python tools\\cdc_keepalive.py --stop         # 停掉后台实例

注意
----
占用期间 SerialDebug 等串口助手打不开该口（会报占用）。要看日志时先 --stop。
"""

import os
import sys
import time
import argparse
import subprocess

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

PID_FILE = os.path.join(HERE, ".cdc_keepalive.pid")
LOG_FILE = os.path.join(HERE, ".cdc_keepalive.log")


def log(msg):
    line = "%s  %s" % (time.strftime("%H:%M:%S"), msg)
    print(line, flush=True)
    try:
        with open(LOG_FILE, "a", encoding="utf-8") as f:
            f.write(line + "\n")
    except Exception:
        pass


def find_port(prefer=None):
    """优先用传入的端口，否则按 VID:PID 找固件态 CDC。"""
    import serial.tools.list_ports
    if prefer:
        return prefer
    for p in serial.tools.list_ports.comports():
        hwid = (p.hwid or "").upper()
        if "VID_4C4A" in hwid and "PID_4155" in hwid:
            return p.device
    # 兜底：交给 reburn 的逻辑
    try:
        import reburn
        return reburn.find_cdc()
    except Exception:
        return None


def run(port=None, interval=2.0):
    import serial
    reconnects = 0
    t_start = time.time()
    log("start, target port=%s, 每 %.1fs 检查一次" % (port or "自动探测", interval))
    while True:
        dev = find_port(port)
        if not dev:
            log("未找到 CDC 设备，2s 后重试")
            time.sleep(2)
            continue
        try:
            s = serial.Serial(dev, 115200, timeout=0, write_timeout=0.3)
        except Exception as e:
            log("打开 %s 失败: %s，2s 后重试" % (dev, type(e).__name__))
            time.sleep(2)
            continue

        log("已占用 %s" % dev)
        held_from = time.time()
        try:
            while True:
                # 读空缓冲，顺便尽早发现断开
                try:
                    s.read(4096)
                except Exception as e:
                    log("%s 断开 (%s)，%.1fs 后重连" % (dev, type(e).__name__, interval))
                    break
                time.sleep(0.2)
        finally:
            try:
                s.close()
            except Exception:
                pass
        reconnects += 1
        log("累计重连 %d 次，总运行 %.0fs" % (reconnects, time.time() - t_start))
        time.sleep(interval)


def detach():
    exe = sys.executable
    exe_w = os.path.join(os.path.dirname(exe), "pythonw.exe")
    if os.path.exists(exe_w):
        exe = exe_w
    script = os.path.abspath(__file__)
    flags = 0
    if os.name == "nt":
        DETACHED_PROCESS = 0x00000008
        CREATE_NEW_PROCESS_GROUP = 0x00000200
        flags = DETACHED_PROCESS | CREATE_NEW_PROCESS_GROUP
    p = subprocess.Popen([exe, script], creationflags=flags,
                         stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL,
                         stdin=subprocess.DEVNULL)
    with open(PID_FILE, "w") as f:
        f.write(str(p.pid))
    print("已后台启动，PID=%d" % p.pid)
    print("日志: %s" % LOG_FILE)
    print("停止: python tools\\cdc_keepalive.py --stop")


def stop():
    if not os.path.exists(PID_FILE):
        print("没有找到 PID 文件，可能未运行")
        return
    pid = int(open(PID_FILE).read().strip() or 0)
    if not pid:
        print("PID 文件为空")
        return
    try:
        subprocess.run(["taskkill", "/PID", str(pid), "/F"],
                       capture_output=True, check=False)
        print("已停止 PID=%d" % pid)
    except Exception as e:
        print("停止失败: %s" % e)
    try:
        os.remove(PID_FILE)
    except Exception:
        pass


def main():
    ap = argparse.ArgumentParser(description="占住 CDC 端口，避免主机把 USB 端口挂起")
    ap.add_argument("--port", default=None, help="指定串口，默认按 VID 4C4A:PID 4155 自动探测")
    ap.add_argument("--interval", type=float, default=2.0, help="断线重连间隔秒数")
    ap.add_argument("--detach", action="store_true", help="后台常驻")
    ap.add_argument("--stop", action="store_true", help="停止后台实例")
    a = ap.parse_args()

    if a.stop:
        stop()
        return
    if a.detach:
        detach()
        return

    try:
        run(a.port, a.interval)
    except KeyboardInterrupt:
        log("退出")


if __name__ == "__main__":
    main()