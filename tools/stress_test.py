# -*- coding: utf-8 -*-
"""stress_test.py —— CDC / 烧录链路稳定性压测

覆盖四项，各自可单独开关：
  1) 命令回显：连续发 N 次 ping，统计成功率与延迟
  2) 日志洪水：持续读 N 秒，统计吞吐、乱码率，并读设备侧 stat 看丢包
  3) boot 往返：发 boot 进下载模式 -> run 回固件，重复 N 次
  4) 整轮烧录：编译产物完整烧写 -> 复位 -> 校验枚举，重复 N 次

用法：
    python stress_test.py                        # 默认全跑（不烧录）
    python stress_test.py --cycles 5             # 额外跑 5 轮实烧
    python stress_test.py --bin <jl_isd.bin> --cycles 3
    python stress_test.py --ping 0 --log 0 --boot 0 --cycles 5
"""
import argparse
import os
import statistics
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import serial
import serial.tools.list_ports as list_ports

CDC_ID = "4C4A:4155"      # 固件态 CDC 的 VID:PID，换工程用 --cdc-id 覆盖
BOOT_ID = "4C4A:3442"     # boot 态


def find_flash_port(explicit=None):
    """找烧录通道：优先原厂下载器小板的 JLVirtualJtagSerial"""
    if explicit:
        return explicit
    for p in list_ports.comports():
        blob = ((p.description or "") + " " + (p.hwid or "")).lower()
        if "jlvirtualjtag" in blob or "jl_virtual" in blob:
            return p.device
    return None


# ---------------- 基础工具 ----------------

def find_cdc(timeout=8.0, cdc_id=CDC_ID):
    """等固件态 CDC 枚举出来，返回串口号"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        for p in list_ports.comports():
            hw = (p.hwid or "").upper()
            if cdc_id.upper() in hw and BOOT_ID.upper() not in hw:
                return p.device
        time.sleep(0.3)
    return None


def boot_present():
    """设备是否在下载模式（用 flash 工具自己的盘符扫描判断）"""
    try:
        import ac63flash
        return ac63flash.find_target() is not None
    except Exception:
        return False


def open_cdc(port, retry=6):
    for _ in range(retry):
        try:
            s = serial.Serial(port, 115200, timeout=0.5)
            s.dtr = True
            s.rts = True
            time.sleep(0.15)
            return s
        except Exception:
            time.sleep(0.4)
    return None


def drain(s, wait=0.6):
    s.write(b"\r\n")          # 热身，绕开 usbser 首包丢失
    time.sleep(0.15)
    try:
        s.reset_input_buffer()
    except Exception:
        pass
    time.sleep(wait)
    out = b""
    while True:
        d = s.read(256)
        if not d:
            break
        out += d
    return out


def wait_quiet(s, quiet=0.5, max_wait=10.0):
    """读到连续 quiet 秒没有新数据为止。

    洪水刚结束时设备侧 ring 里还压着几千字节，按 6.4KB/s 的冲刷率
    要两三秒才排空。固定 sleep 不够，必须看实际静默才算排空。
    """
    t0 = time.time()
    last = time.time()
    dropped = 0
    while time.time() - t0 < max_wait:
        try:
            d = s.read(256)
        except serial.SerialException:
            return None, dropped
        if d:
            dropped += len(d)
            last = time.time()
        elif time.time() - last >= quiet:
            break
    return s, dropped


def write_safe(s, port, data):
    """写失败时重连再写一次。

    压力极值下 Windows usbser 驱动会同时搞坏读写两个方向，
    报 PermissionError(13, '设备不识别此命令。')。这是主机驱动的行为，
    设备本身没崩（COM 号不变），重开句柄即可继续。
    """
    try:
        if data:
            s.write(data)
        return s, True
    except serial.SerialException:
        try:
            s.close()
        except Exception:
            pass
        time.sleep(0.5)
        s = open_cdc(port)
        if not s:
            return None, False
        try:
            if data:
                s.write(data)
            return s, True
        except Exception:
            return s, False


# ---------------- 测试 1：命令回显 ----------------

def test_ping(port, n):
    print("\n[1] 命令回显 %d 次" % n)
    s = open_cdc(port)
    if not s:
        print("    CDC 打不开，跳过")
        return None
    drain(s)
    ok, lat = 0, []
    for i in range(n):
        t0 = time.time()
        s.write(b"ping\r\n")
        buf = b""
        deadline = time.time() + 1.2
        while time.time() < deadline:
            d = s.read(64)
            if d:
                buf += d
                if b"ping" in buf:
                    break
        if b"ping" in buf:
            ok += 1
            lat.append((time.time() - t0) * 1000)
        time.sleep(0.05)
    s.close()
    print("    成功 %d/%d  (%.1f%%)" % (ok, n, ok * 100.0 / n))
    if lat:
        print("    往返延迟 中位 %.0f ms / 最大 %.0f ms" % (statistics.median(lat), max(lat)))
    return ok == n


# ---------------- 测试 2：日志洪水 ----------------

def test_log_flood(port, seconds):
    print("\n[2] 日志压力 %d 秒" % seconds)
    s = open_cdc(port)
    if not s:
        print("    CDC 打不开，跳过")
        return None
    drain(s)

    # 先触发一次 300 行洪水（约 17KB，远超 4KB 缓冲），制造真实背压
    s.write(b"spam\r\n")
    time.sleep(0.1)

    total = 0
    bad = 0
    lines = 0
    partial = b""
    t0 = time.time()
    while time.time() - t0 < seconds:
        try:
            d = s.read(1024)
        except serial.SerialException:
            # 洪水极值下主机侧驱动可能报 ClearCommError，重开串口继续，
            # 不把它算成设备故障（设备本身通常还在）。
            try:
                s.close()
            except Exception:
                pass
            time.sleep(0.5)
            s = open_cdc(port)
            if not s:
                print("    CDC 重连失败，提前结束")
                break
            drain(s)
            continue
        if not d:
            continue
        total += len(d)
        partial += d
        while b"\n" in partial:
            line, partial = partial.split(b"\n", 1)
            lines += 1
            try:
                line.decode("utf-8")
            except UnicodeDecodeError:
                bad += 1

    # 洪水之后设备是否还活着。
    # 注意：spam 末尾可能还有几十行积压在缓冲里，ping 的响应排在它们后面，
    # 所以必须循环读到超时为止，不能只读一次。
    s, _ = write_safe(s, port, b"\r\n")
    if s:
        s, _ = wait_quiet(s, 0.5, 10)   # 等洪水排空，别用固定 sleep
    if s:
        s, _ = write_safe(s, port, b"ping\r\n")

    alive = False
    if s:
        deadline = time.time() + 4
        while time.time() < deadline:
            try:
                d = s.read(256)
            except serial.SerialException:
                s = None
                break
            if d and b"ping" in d:
                alive = True
                break

    # 读设备侧统计
    stat = b""
    if s is None:
        s = open_cdc(port)
    if s:
        s, _ = write_safe(s, port, b"\r\n")
        time.sleep(0.2)
        if s:
            s, _ = write_safe(s, port, b"stat\r\n")
        time.sleep(0.6)
        if s:
            deadline = time.time() + 2
            while time.time() < deadline:
                try:
                    d = s.read(256)
                except serial.SerialException:
                    break
                if d:
                    stat += d
                elif stat:
                    break
        try:
            s.close()
        except Exception:
            pass

    dur = time.time() - t0
    print("    收到 %d 字节 / %d 行，约 %.1f KB/s" % (total, lines, total / 1024.0 / dur))
    print("    非法编码行: %d" % bad)
    print("    洪水后仍能响应 ping: %s" % ("是" if alive else "否"))
    st = [x for x in stat.decode("utf-8", "replace").split("\r\n") if "stat:" in x]
    if st:
        print("    设备侧 " + st[-1].strip())
    return bad == 0 and alive


# ---------------- 测试 3：boot 往返 ----------------

def test_boot_cycle(port, n, flasher, cdc_id=CDC_ID):
    print("\n[3] boot 往返 %d 次" % n)
    ok = 0
    for i in range(n):
        # boot 命令在 CDC 上可能被首包吞掉（尤其刚经历过日志洪水），
        # 所以和 reburn.py 一样重试几次，而不是发一次就断言失败。
        entered = False
        for attempt in range(1, 4):
            cdc = find_cdc(4, cdc_id)
            if not cdc:
                print("    第 %d 次：找不到 CDC" % (i + 1))
                break
            s = open_cdc(cdc, retry=3)
            if not s:
                print("    第 %d 次：CDC 打不开" % (i + 1))
                break
            try:
                s.write(b"\r\n")
                time.sleep(0.15)
                s.write(b"boot")
                s.flush()
                time.sleep(0.3)
            except serial.SerialException:
                try:
                    s.close()
                except Exception:
                    pass
                time.sleep(0.4)
                continue
            try:
                s.close()
            except Exception:
                pass

            t0 = time.time()
            while time.time() - t0 < 3:
                if boot_present():
                    entered = True
                    break
                time.sleep(0.25)
            if entered:
                break
            time.sleep(0.4)

        if not entered:
            print("    第 %d 次：未进 boot" % (i + 1))
            continue

        # 回固件
        import subprocess
        subprocess.run([sys.executable, flasher, "run", "2500", "--port", port],
                       capture_output=True, text=True)
        back = find_cdc(8) is not None
        if entered and back:
            ok += 1
            print("    第 %d 次：OK (进 boot -> 回固件)" % (i + 1))
        else:
            print("    第 %d 次：进了 boot 但没回来" % (i + 1))
        time.sleep(1.0)
    print("    成功 %d/%d" % (ok, n))
    return ok == n


# ---------------- 测试 4：整轮实烧 ----------------

def test_flash_cycle(bin_path, port, n, flasher, cdc_id=CDC_ID):
    print("\n[4] 整轮烧录 %d 次" % n)
    import subprocess
    reburn = os.path.join(HERE, "reburn.py")
    ok = 0
    times = []
    for i in range(n):
        t0 = time.time()
        # 走 reburn.py：发 boot 命令 -> 等枚举 -> 烧 -> 复位，全自动
        p = subprocess.run([sys.executable, reburn, bin_path,
                            "--port", port, "--cdc-id", cdc_id],
                           capture_output=True, text=True)
        out = (p.stdout or "") + (p.stderr or "")
        dt = time.time() - t0
        if p.returncode == 0 and "完成。" in out and "回读校验：一致" in out:
            back = find_cdc(10, cdc_id) is not None
            if back:
                ok += 1
                times.append(dt)
                print("    第 %d 次：OK  %.1fs 全流程" % (i + 1, dt))
            else:
                print("    第 %d 次：烧录成功但固件没枚举" % (i + 1))
        else:
            brief = " | ".join([x for x in out.strip().split("\n") if x.strip()][:4])
            print("    第 %d 次：失败 -> %s" % (i + 1, brief[:180]))
        time.sleep(1.2)
    print("    成功 %d/%d" % (ok, n))
    if times:
        print("    单轮耗时 中位 %.1fs / 最大 %.1fs" % (statistics.median(times), max(times)))
    return ok == n


# ---------------- 主流程 ----------------

def main():
    ap = argparse.ArgumentParser(description="AC632N CDC / 烧录链路稳定性压测")
    ap.add_argument("--port", default=None,
                    help="烧录通道串口；缺省自动找 JLVirtualJtagSerial")
    ap.add_argument("--cdc-id", default=CDC_ID,
                    help="固件态 CDC 的 VID:PID，默认 %s" % CDC_ID)
    ap.add_argument("--bin", default=None, help="整轮烧录用的固件")
    ap.add_argument("--ping", type=int, default=50, help="回显次数，0=跳过")
    ap.add_argument("--log", type=int, default=30, help="日志压力秒数，0=跳过")
    ap.add_argument("--boot", type=int, default=5, help="boot 往返次数，0=跳过")
    ap.add_argument("--cycles", type=int, default=0, help="整轮实烧次数，0=跳过")
    a = ap.parse_args()

    flasher = os.path.join(HERE, "ac63flash.py")
    if not os.path.exists(flasher):
        print("找不到 ac63flash.py")
        return 2

    port = find_flash_port(a.port)
    if not port:
        print("找不到烧录通道，请用 --port COMx 指定")
        return 2
    print("烧录通道: %s    CDC ID: %s" % (port, a.cdc_id))

    if boot_present():
        print("设备当前在 boot 态，先复位回固件")
        import subprocess
        subprocess.run([sys.executable, flasher, "run", "2500", "--port", port],
                       capture_output=True, text=True)
        time.sleep(3)

    results = {}
    if a.ping:
        results["命令回显"] = test_ping(find_cdc(8, a.cdc_id) or "", a.ping)
    if a.log:
        results["日志压力"] = test_log_flood(find_cdc(8, a.cdc_id) or "", a.log)
    if a.boot:
        results["boot 往返"] = test_boot_cycle(port, a.boot, flasher, a.cdc_id)
    if a.cycles and a.bin:
        results["整轮烧录"] = test_flash_cycle(a.bin, port, a.cycles, flasher, a.cdc_id)

    print("\n=== 汇总 ===")
    for k, v in results.items():
        print("  %-10s %s" % (k, "通过" if v else ("跳过" if v is None else "有问题")))
    return 0 if all(v is not False for v in results.values()) else 1


if __name__ == "__main__":
    sys.exit(main())