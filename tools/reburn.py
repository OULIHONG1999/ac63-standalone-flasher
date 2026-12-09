# -*- coding: utf-8 -*-
"""reburn.py —— 零接线烧录：经 CDC 发 boot 命令，再用烧录通道写 flash。

前提：固件里已集成 port_cdc.c 的命令通道（收到 "boot" 软复位进 USB boot）。

用法：
    python reburn.py <firmware.bin>
    python reburn.py <firmware.bin> --port COM4 --cdc COM11
    python reburn.py <firmware.bin> --no-run          # 烧完停在 boot

流程：
    1. 找到固件态 CDC 串口（默认按 VID:PID 4C4A:4155 自动探测），发 "boot"
    2. 等设备切换成 boot 态（SCSI 卷可见）
    3. ac63flash.py write 0x0 <bin>
    4. ac63flash.py run 2.5s 回固件态

两个端口不是同一个东西，别搞混：
    --cdc   固件态虚拟串口，用来发 "boot" 命令（4C4A:4155）
    --port  烧录通道，能把 16 字节 CDB 透传到 boot 态卷上
            （原厂下载器小板 = JLVirtualJtagSerial；芯片 USB 直连时是它自己）
"""
import argparse
import os
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
FLASHER = os.path.join(HERE, "ac63flash.py")

if HERE not in sys.path:
    sys.path.insert(0, HERE)

# 固件态 CDC 的 VID:PID。换工程/换 PID 时用 --cdc-id 覆盖。
DEFAULT_CDC_ID = "4C4A:4155"

# 如果这个 VID:PID 也在，说明当前是 boot 态，不是可用的 CDC
BOOT_ID = "4C4A:3442"


def list_ports():
    from serial.tools import list_ports
    return list(list_ports.comports())


def find_cdc(explicit=None, cdc_id=DEFAULT_CDC_ID):
    """找固件态的 CDC 虚拟串口"""
    if explicit:
        return explicit
    for p in list_ports():
        hw = (p.hwid or "").upper()
        if cdc_id.upper() in hw and BOOT_ID.upper() not in hw:
            return p.device
    return None


def find_flash_port(explicit=None):
    """找烧录通道。

    优先认原厂下载器小板的虚拟串口（JLVirtualJtagSerial）。
    芯片 USB 直连时这块不是必需的，此时显式传 --port 即可。
    """
    if explicit:
        return explicit
    for p in list_ports():
        blob = ((p.description or "") + " " + (p.hwid or "")).lower()
        if "jlvirtualjtag" in blob or "jl_virtual" in blob:
            return p.device
    return None


def boot_visible():
    """是否已在 boot 态：直接复用 ac63flash 的卷扫描。

    不调 powershell —— 有些环境里只有 pwsh，`powershell` 这个名字解析不到。
    """
    try:
        import ac63flash
        return ac63flash.find_target() is not None
    except Exception:
        return False


def send_boot(cdc_port):
    import serial
    print("[1/4] 发 boot 命令到 %s" % cdc_port)
    try:
        s = serial.Serial(cdc_port, 115200, timeout=0.5)
        # CDC 虚拟串口不看 DTR/RTS，但部分实现要求这俩置位才认为主机就绪。
        s.dtr = True
        s.rts = True
        # 刚打开时 bulk OUT 端点不一定 ready，多等一会儿再热身。
        # Windows usbser 打开串口后的第一包常被吞掉，所以先发空行探路。
        time.sleep(0.4)
        s.write(b"\r\n")
        time.sleep(0.15)
        s.write(b"\r\n")
        time.sleep(0.2)
        try:
            s.reset_input_buffer()
        except Exception:
            pass
        s.write(b"boot")
        s.flush()
        time.sleep(0.3)
        try:
            s.read(64)
        except Exception:
            pass          # 设备复位会立刻断开，读会抛异常，正常
        s.close()
    except Exception as e:
        msg = str(e)
        if "PermissionError" in msg or "拒绝访问" in msg or "Access is denied" in msg:
            print("    CDC 端口被占用 —— 多半是串口助手（SerialDebug 等）正开着这个口")
            print("    请先关闭该工具，或换成 --cdc COMx 指定别的口")
        else:
            print("    发送失败: %s" % e)
        return False
    return True


def wait_boot(timeout=2.5):
    print("[2/4] 等设备进入 USB boot")
    t0 = time.time()
    while time.time() - t0 < timeout:
        if boot_visible():
            print("    已进入 boot (%.1fs)" % (time.time() - t0))
            return True
        time.sleep(0.25)
    print("    超时未进入 boot")
    return False


def run_flasher(args):
    cmd = [sys.executable, FLASHER] + args
    p = subprocess.run(cmd, capture_output=True, text=True)
    out = (p.stdout or "") + (p.stderr or "")
    print("    " + out.strip().replace("\n", "\n    "))
    return p.returncode


def main():
    ap = argparse.ArgumentParser(description="经 CDC 命令进 boot 并完成一次烧录")
    ap.add_argument("bin", help="固件镜像，例如 jl_isd.bin")
    ap.add_argument("--port", default=None,
                    help="烧录通道串口；缺省自动找 JLVirtualJtagSerial")
    ap.add_argument("--cdc", default=None, help="固件态 CDC 串口，缺省按 VID:PID 自动找")
    ap.add_argument("--cdc-id", default=DEFAULT_CDC_ID,
                    help="固件态 CDC 的 VID:PID，默认 %s" % DEFAULT_CDC_ID)
    ap.add_argument("--no-run", action="store_true", help="烧完不复位")
    a = ap.parse_args()

    if not os.path.exists(a.bin):
        print("固件不存在: %s" % a.bin)
        return 2

    port = find_flash_port(a.port)
    if not port:
        print("找不到烧录通道。请用 --port COMx 指定：")
        print("  原厂下载器小板 -> JLVirtualJtagSerial 对应的串口")
        print("  芯片 USB 直连   -> 芯片自己枚举出来的串口")
        return 2
    print("[0/4] 烧录通道 %s   固件 %s (%d B)" %
          (port, os.path.basename(a.bin), os.path.getsize(a.bin)))

    if boot_visible():
        print("[1/4] 已在 boot 态，跳过 boot 命令")
    else:
        cdc = find_cdc(a.cdc, a.cdc_id)
        if not cdc:
            print("找不到 CDC 串口(%s)，且当前不在 boot 态。" % a.cdc_id)
            print("  要么固件没开 CDC / 没跑起来，要么用 --cdc COMx 指定")
            return 2
        ok = False
        # 正常情况下 0.4s 就进 boot；只有首包被吞才会失败。
        # 所以超时窗口压到 2.5s，失败立刻重发，不给它干等的时间。
        for attempt in range(1, 5):
            if attempt > 1:
                print("    第 %d 次尝试" % attempt)
            if send_boot(cdc) and wait_boot(2.5):
                ok = True
                break
            time.sleep(0.4)
        if not ok:
            print("    四次尝试都没进 boot。可用 --cdc 指定串口，或物理按键进 boot")
            return 2

    print("[3/4] 烧录 %s" % os.path.basename(a.bin))
    rc = run_flasher(["write", "0x0", a.bin, "--port", port])
    if rc != 0:
        print("    烧录失败")
        return rc

    if a.no_run:
        print("[4/4] 跳过复位")
        return 0

    print("[4/4] 复位回固件")
    run_flasher(["run", "2500", "--port", port])
    time.sleep(4)

    back = find_cdc(None, a.cdc_id)
    if back:
        print("完成。固件已回到 %s" % back)
    else:
        print("完成。但没看到固件态 CDC 重新枚举 —— 检查固件是否正常启动")
    return 0


if __name__ == "__main__":
    sys.exit(main())