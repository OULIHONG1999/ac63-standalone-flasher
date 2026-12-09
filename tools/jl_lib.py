# -*- coding: utf-8 -*-
"""
jl_lib.py —— AC63/BD19 底层封装

两件事：
  1) 把 16 字节 CDB 透传给目标设备（走 SCSI DeviceIoControl）
  2) 用串口 DTR 脉冲把芯片踢进 ROM boot

不需要管理员权限：走 \\\\.\\X: 卷而不是 \\\\.\\PhysicalDriveN。
只依赖标准库 + pyserial。
"""
import ctypes
import os
import time
from ctypes import wintypes

k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.DeviceIoControl.restype = wintypes.BOOL
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                ctypes.c_void_p]
k32.CloseHandle.argtypes = [wintypes.HANDLE]


class SPT(ctypes.Structure):
    """SCSI_PASS_THROUGH_DIRECT 的精简对应体。"""
    _fields_ = [
        ("Length", ctypes.c_ushort), ("ScsiStatus", ctypes.c_ubyte), ("PathId", ctypes.c_ubyte),
        ("TargetId", ctypes.c_ubyte), ("Lun", ctypes.c_ubyte), ("CdbLength", ctypes.c_ubyte),
        ("SenseInfoLength", ctypes.c_ubyte), ("DataIn", ctypes.c_ubyte),
        ("DataTransferLength", ctypes.c_uint), ("TimeOutValue", ctypes.c_uint),
        ("DataBuffer", ctypes.c_void_p), ("SenseInfoOffset", ctypes.c_uint),
        ("Cdb", ctypes.c_ubyte * 16),
    ]


IOCTL = 0x0004D014
IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
SENSE = 32
SPT_SIZE = ctypes.sizeof(SPT)

# 目标设备在 boot 态的产品名特征（官方枚举成 U 盘，描述里带 BD19）
TARGET_HINT = "BD19"


# ---------------------------------------------------------------- 串口
def detect_port():
    """串口号：优先 $JL_PORT，其次原厂下载器小板，再次 CH9102 类 USB 串口。

    原厂下载器小板的虚拟串口是 ROOT\\PORTS\\ 开头，不是 USB\\，所以单独认。
    其余只认 hwid 以 USB\\ 开头的真实 USB 串口桥（CH340/CH343/CH9102、CP210x、FTDI）。
    蓝牙虚拟串口（BTHENUM\\）和主板串口（ACPI\\）不能拉 DTR，选了会报"信号灯超时"；
    杰理自己的 CDC（如 1237:444D）更危险，误选会把别的板子烧掉 —— 所以宁可报错。
    """
    env = os.environ.get("JL_PORT")
    if env:
        return env
    try:
        from serial.tools import list_ports
    except Exception:
        return "COM7"
    ports = list(list_ports.comports())
    for p in ports:
        blob = ((p.description or "") + " " + (p.hwid or "")).lower()
        if "jlvirtualjtag" in blob or "jl_virtual" in blob:
            return p.device
    cands = [p for p in ports
             if (p.hwid or "").upper().startswith("USB")]
    for p in cands:
        if p.vid == 0x1A86:            # WCH CH340/CH343/CH9102
            return p.device
    for p in cands:
        if p.vid in (0x10C4, 0x0403):  # CP210x / FTDI
            return p.device
    raise RuntimeError(
        "未找到烧录通道（原厂 JLVirtualJtagSerial / CH340 / CH343 / CH9102 / CP210x / FTDI）。"
        "当前可用串口: %s。请插好小板，或用 --port COMx / 环境变量 JL_PORT 指定。"
        % (", ".join("%s=%s" % (p.device, p.description) for p in list_ports.comports()) or "无")
    )


def pulse_dtr(port=None, hold=0.35):
    """DTR 拉高 hold 秒再拉低 —— 本板实测唯一有效的进 boot 手法。

    坑：pyserial 打开串口时 DTR/RTS **默认都是 True**（.NET 默认 False）。
    RTS 高时小板不响应 DTR，必须先显式拉低 RTS。
    hold<0.1s 会停在正常固件（1544:464B）。
    """
    import serial
    port = port or detect_port()
    ser = serial.Serial(port, 115200, rtscts=False, dsrdtr=False, timeout=0)
    try:
        ser.rts = False          # 关键：不拉低 RTS，脉冲无效
        ser.dtr = False
        time.sleep(0.05)
        ser.dtr = True
        time.sleep(hold)
        ser.dtr = False
    finally:
        ser.close()


def pulse_rts(port=None, hold=0.50):
    """备选手法：部分板子把 BOOT 脚接到 RTS。实测本板无效，保留给其它硬件。"""
    import serial
    port = port or detect_port()
    ser = serial.Serial(port, 115200, rtscts=False, dsrdtr=False, timeout=0)
    try:
        ser.dtr = False
        ser.rts = True
        time.sleep(hold)
        ser.rts = False
        time.sleep(hold)
        ser.rts = True
    finally:
        ser.close()


# ---------------------------------------------------------------- 设备发现
def descriptor(disk):
    """读物理盘描述符，失败返回 None（**需要管理员**）。

    注意：返回的是 VendorId 字段。这台设备把 "BD19" 放在 Vendor 里
    （Vendor='BD19    ', Product='UBOOT1.00'），不是放在 Product 里。
    """
    h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0, 3, None, 3, 0, None)
    if h == wintypes.HANDLE(-1).value:
        return None
    q = ctypes.create_string_buffer(1024)
    ret = wintypes.DWORD(0)
    inb = ctypes.create_string_buffer(b"\x00" * 12)
    ok = k32.DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, inb, 12, q, 1024,
                             ctypes.byref(ret), None)
    k32.CloseHandle(h)
    if not ok:
        return None
    vo = int.from_bytes(q.raw[12:16], "little")
    return q.raw[vo:q.raw.find(b"\x00", vo)].decode("ascii", "ignore")


def volume_info(letter):
    """查某个卷背后的磁盘。返回 (disk_no, vendor, product)，失败返回 None。

    关键：IOCTL_STORAGE_QUERY_PROPERTY 在**卷句柄**上也能用，
    而卷可以普通权限打开 —— 这就是免管理员的根据。
    """
    h = k32.CreateFileW("\\\\.\\%s:" % letter, 0, 3, None, 3, 0, None)
    if h == wintypes.HANDLE(-1).value:
        return None
    q = ctypes.create_string_buffer(1024)
    ret = wintypes.DWORD(0)
    inb = ctypes.create_string_buffer(b"\x00" * 12)
    ok = k32.DeviceIoControl(h, IOCTL_STORAGE_QUERY_PROPERTY, inb, 12, q, 1024,
                             ctypes.byref(ret), None)
    num = None
    buf = ctypes.create_string_buffer(16)
    r2 = wintypes.DWORD(0)
    if k32.DeviceIoControl(h, IOCTL_STORAGE_GET_DEVICE_NUMBER, None, 0, buf, 16,
                           ctypes.byref(r2), None):
        num = int.from_bytes(buf.raw[4:8], "little")
    k32.CloseHandle(h)
    if not ok:
        return None

    def _s(off):
        if not off or off >= 1024:
            return ""
        e = q.raw.find(b"\x00", off)
        return q.raw[off:e].decode("ascii", "ignore")

    voff = int.from_bytes(q.raw[12:16], "little")   # VendorIdOffset
    poff = int.from_bytes(q.raw[16:20], "little")   # ProductIdOffset
    return num, _s(voff).strip(), _s(poff).strip()


def find_target():
    """找 boot 态设备：扫所有卷，匹配 vendor/product 里的 BD19。
    返回 (disk_no, letter, vendor, product) 或 None。免管理员。"""
    for L in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        info = volume_info(L)
        if not info:
            continue
        num, vendor, product = info
        if TARGET_HINT in vendor.upper() or TARGET_HINT in product.upper():
            return num, L, vendor, product
    return None


def find_disk():
    """兼容旧接口：只关心物理盘号。"""
    t = find_target()
    return t[0] if t else None


def open_volume_for_disk(disk, rw=True):
    """把物理盘号映射到卷句柄。"""
    acc = 0xC0000000 if rw else 0x80000000
    for L in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        info = volume_info(L)
        if info and info[0] == disk:
            h = k32.CreateFileW("\\\\.\\%s:" % L, acc, 3, None, 3, 0, None)
            if h != wintypes.HANDLE(-1).value:
                return h, L
    return None, None


def open_disk(disk=None):
    """优先用卷（免管理员），失败再退回物理盘（需管理员）。"""
    if disk is None:
        t = find_target()
        if t is None:
            return None, None
        disk = t[0]
    h, _ = open_volume_for_disk(disk)
    if h:
        return h, disk
    h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0xC0000000, 3, None, 3, 0, None)
    if h == wintypes.HANDLE(-1).value:
        return None, disk
    return h, disk


def wait_target(timeout=15.0):
    """轮询等 boot 设备出现。"""
    t0 = time.time()
    while time.time() - t0 < timeout:
        if find_disk() is not None:
            return True
        time.sleep(0.2)
    return False


# ---------------------------------------------------------------- 传输
def scsi(h, cdb, data=None, data_in=False, datalen=0):
    """返回 (ok, scsi_status, 读回数据 or None)。"""
    total = SPT_SIZE + SENSE + (datalen if datalen else 0)
    buf = ctypes.create_string_buffer(total)
    s = SPT.from_buffer(buf)
    s.Length = SPT_SIZE
    s.CdbLength = 16
    s.SenseInfoLength = SENSE
    s.DataIn = 1 if data_in else 0
    s.DataTransferLength = datalen
    s.TimeOutValue = 15
    s.SenseInfoOffset = SPT_SIZE
    if datalen:
        s.DataBuffer = ctypes.addressof(buf) + SPT_SIZE + SENSE
        if not data_in and data:
            ctypes.memmove(s.DataBuffer, data, datalen)
    for i, b in enumerate(cdb):
        s.Cdb[i] = b
    ret = wintypes.DWORD(0)
    ok = k32.DeviceIoControl(h, IOCTL, buf, total, buf, total, ctypes.byref(ret), None)
    out = None
    if ok and data_in and datalen:
        out = bytes(buf[SPT_SIZE + SENSE:SPT_SIZE + SENSE + datalen])
    return bool(ok), s.ScsiStatus, out


def mk(op, sub, addr=0, length=0, tail=b""):
    """拼 16 字节 CDB。addr/len 大端；tail 从 [8] 开始覆盖。"""
    c = bytearray(16)
    c[0] = op
    c[1] = sub
    c[2:6] = addr.to_bytes(4, "big")
    c[6:8] = length.to_bytes(2, "big")
    for i, b in enumerate(tail[:8]):
        c[8 + i] = b
    return bytes(c)