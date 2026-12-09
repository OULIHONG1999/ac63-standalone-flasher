#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
ac63flash.py —— AC632N(BD19) 单文件下载器

把 jl_own.py + jl_lib.py 合并成一个文件，只依赖 pyserial。
命令行与拆分版完全一致，两者可互换。

用法:
  python ac63flash.py boot                      # 只进 boot 态
  python ac63flash.py info                      # 读 flash ID
  python ac63flash.py dump  <file> [addr] [len] # 读 flash，默认整片 512KB
  python ac63flash.py erase <addr> <len>        # 按 4KB 扇区擦
  python ac63flash.py write <addr> <file>       # 擦 + 写 + 回读校验
  python ac63flash.py run [ms]                  # 复位并运行固件

通用参数:
  --port COMx     串口（默认自动探测，或读环境变量 JL_PORT）
  --loader FILE   loader 镜像（默认同目录 uboot_area_wire.bin）

协议要点（AC632N 真机实测）:
  CDB 16 字节: [0]op [1]sub [2:6]addr 大端 [6:8]len 大端
               [9:11]CRC16-XMODEM(载荷) 小端，[11:16] 不校验
  读 flash FD/05   写 flash FB/04   写 RAM FB/06   读 RAM FD/07
  擦 4K   FB/01    跳转 FB/08       读 ID FC/0B    复位 FC/0C
  解锁写保护 FC/09(00 AC 69 00 00) + FC/0A + FC/14
  loader: uboot_area_wire.bin 23552B -> RAM 0x2000，跳 0x2000/arg 0x81
"""
import argparse
import ctypes
import hashlib
import os
import sys
import time
from ctypes import wintypes

# ================================================================ 常量
SECTOR = 0x1000              # 擦除粒度 4 KB
FLASH_SIZE = 0x80000         # 512 KB
READ_CHUNK = 0x8000          # 单次读 32 KB
LOADER_ADDR = 0x2000
LOADER_SIZE = 23552
JUMP_CDB = bytes.fromhex("fb08000020000081000000000000008e")
ISDU_RANGE = (0x21FF0, 0x22000)   # 芯片侧维护的标记块，回读比对跳过
DEFAULT_LOADER = os.path.join(os.path.dirname(os.path.abspath(__file__)),
                              "uboot_area_wire.bin")

IOCTL_SCSI_PASS_THROUGH_DIRECT = 0x0004D014
IOCTL_STORAGE_GET_DEVICE_NUMBER = 0x002D1080
IOCTL_STORAGE_QUERY_PROPERTY = 0x002D1400
SENSE_LEN = 32
TARGET_HINT = "BD19"

# ================================================================ Win32
k32 = ctypes.WinDLL("kernel32", use_last_error=True)
k32.CreateFileW.restype = wintypes.HANDLE
k32.CreateFileW.argtypes = [wintypes.LPCWSTR, wintypes.DWORD, wintypes.DWORD, ctypes.c_void_p,
                            wintypes.DWORD, wintypes.DWORD, wintypes.HANDLE]
k32.DeviceIoControl.restype = wintypes.BOOL
k32.DeviceIoControl.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD,
                                ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD),
                                ctypes.c_void_p]
k32.CloseHandle.argtypes = [wintypes.HANDLE]
INVALID_HANDLE = wintypes.HANDLE(-1).value


class SPT(ctypes.Structure):
    """SCSI_PASS_THROUGH_DIRECT 的字段布局（Windows SDK ntddscsi.h）。
    DataBuffer 只是占位指针，数据放在结构体后面的独立缓冲里。"""
    _fields_ = [
        ("Length", ctypes.c_ushort), ("ScsiStatus", ctypes.c_ubyte), ("PathId", ctypes.c_ubyte),
        ("TargetId", ctypes.c_ubyte), ("Lun", ctypes.c_ubyte), ("CdbLength", ctypes.c_ubyte),
        ("SenseInfoLength", ctypes.c_ubyte), ("DataIn", ctypes.c_ubyte),
        ("DataTransferLength", ctypes.c_uint), ("TimeOutValue", ctypes.c_uint),
        ("DataBuffer", ctypes.c_void_p), ("SenseInfoOffset", ctypes.c_uint),
        ("Cdb", ctypes.c_ubyte * 16),
    ]


SPT_SIZE = ctypes.sizeof(SPT)


def _descriptor(disk):
    """读物理盘 VendorId 字符串，需管理员。本设备把 BD19 放在 Vendor 字段。"""
    h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0, 3, None, 3, 0, None)
    if h == INVALID_HANDLE:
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
    """查某个卷背后的磁盘，返回 (disk_no, vendor, product) 或 None。

    IOCTL_STORAGE_QUERY_PROPERTY 在卷句柄上同样有效，而卷能普通权限打开，
    所以整条探测链不需要管理员。
    """
    h = k32.CreateFileW("\\\\.\\%s:" % letter, 0, 3, None, 3, 0, None)
    if h == INVALID_HANDLE:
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

    return num, _s(int.from_bytes(q.raw[12:16], "little")).strip(), \
        _s(int.from_bytes(q.raw[16:20], "little")).strip()


def find_target():
    """扫所有卷找 BD19，返回 (disk_no, letter, vendor, product) 或 None。"""
    for L in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        info = volume_info(L)
        if not info:
            continue
        num, vendor, product = info
        if TARGET_HINT in vendor.upper() or TARGET_HINT in product.upper():
            return num, L, vendor, product
    return None


def find_disk():
    """找 boot 态设备的物理盘号；不在 boot 态返回 None。"""
    t = find_target()
    return t[0] if t else None


def _volume_of_disk(disk, rw=True):
    """把物理盘号映射到卷句柄。"""
    acc = 0xC0000000 if rw else 0x80000000
    for L in "ABCDEFGHIJKLMNOPQRSTUVWXYZ":
        info = volume_info(L)
        if info and info[0] == disk:
            h = k32.CreateFileW("\\\\.\\%s:" % L, acc, 3, None, 3, 0, None)
            if h != INVALID_HANDLE:
                return h
    return None


def open_disk(disk=None):
    """优先卷（免管理员），失败退回物理盘（需管理员）。"""
    if disk is None:
        t = find_target()
        if t is None:
            return None, None
        disk = t[0]
    h = _volume_of_disk(disk)
    if h:
        return h, disk
    h = k32.CreateFileW(r"\\.\PhysicalDrive%d" % disk, 0xC0000000, 3, None, 3, 0, None)
    return (h, disk) if h != INVALID_HANDLE else (None, disk)


def scsi(h, cdb, data=None, data_in=False, datalen=0, timeout=15):
    """一条 SCSI 直通。返回 (ioctl 成功, SCSI 状态, 读回数据)。"""
    total = SPT_SIZE + SENSE_LEN + (datalen if datalen else 0)
    buf = ctypes.create_string_buffer(total)
    s = SPT.from_buffer(buf)
    s.Length = SPT_SIZE
    s.CdbLength = 16
    s.SenseInfoLength = SENSE_LEN
    s.DataIn = 1 if data_in else 0
    s.DataTransferLength = datalen
    s.TimeOutValue = timeout
    s.SenseInfoOffset = SPT_SIZE
    if datalen:
        s.DataBuffer = ctypes.addressof(buf) + SPT_SIZE + SENSE_LEN
        if not data_in and data:
            ctypes.memmove(s.DataBuffer, data, datalen)
    for i, b in enumerate(cdb):
        s.Cdb[i] = b
    ret = wintypes.DWORD(0)
    ok = k32.DeviceIoControl(h, IOCTL_SCSI_PASS_THROUGH_DIRECT,
                             buf, total, buf, total, ctypes.byref(ret), None)
    out = None
    if ok and data_in and datalen:
        out = bytes(buf[SPT_SIZE + SENSE_LEN:SPT_SIZE + SENSE_LEN + datalen])
    return bool(ok), s.ScsiStatus, out


# ================================================================ 串口
def detect_port():
    """$JL_PORT > 原厂下载器小板 > CH340/CH343/CH9102 > CP210x/FTDI > 报错。

    原厂下载器小板的虚拟串口是 ROOT\\PORTS\\ 开头，不是 USB\\，所以单独认。
    其余只认 hwid 以 USB\\ 开头的真实 USB 串口，排除蓝牙虚拟串口（BTHENUM\\）
    和主板自带串口（ACPI\\），否则没插小板时会误选蓝牙口，报"信号灯超时"。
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
        if p.vid == 0x1A86:
            return p.device
    for p in cands:
        if p.vid in (0x10C4, 0x0403):
            return p.device
    raise RuntimeError(
        "未找到烧录通道（原厂 JLVirtualJtagSerial / CH340 / CH343 / CH9102 / CP210x / FTDI）。"
        "当前可用串口: %s。请插好小板，或用 --port COMx / 环境变量 JL_PORT 指定。"
        % (", ".join("%s=%s" % (p.device, p.description) for p in list_ports.comports()) or "无")
    )


def pulse_dtr(port=None, hold=0.35):
    """DTR 高 hold 秒再拉低 —— 唯一有效的进 boot 手法，RTS 无效。

    坑：pyserial 打开串口时 DTR 和 RTS **默认都是 True**（.NET SerialPort
    默认是 False）。RTS 保持高电平时小板不响应 DTR，表现为"脉冲没反应"。
    所以必须先显式把 RTS 拉低。
    """
    import serial
    ser = serial.Serial(port or detect_port(), 115200, rtscts=False, dsrdtr=False, timeout=0)
    try:
        ser.rts = False          # 必须先拉低，否则小板不理 DTR
        ser.dtr = False
        time.sleep(0.05)         # 制造一个干净的上升沿
        ser.dtr = True
        time.sleep(hold)
        ser.dtr = False
    finally:
        ser.close()


def pulse_rts(port=None, hold=0.50):
    """备选：BOOT 脚接 RTS 的板子用。本板实测无效。"""
    import serial
    ser = serial.Serial(port or detect_port(), 115200, rtscts=False, dsrdtr=False, timeout=0)
    try:
        ser.dtr = False
        ser.rts = True
        time.sleep(hold)
        ser.rts = False
        time.sleep(hold)
        ser.rts = True
    finally:
        ser.close()


def wait_target(timeout=15.0):
    t0 = time.time()
    while time.time() - t0 < timeout:
        if find_disk() is not None:
            return True
        time.sleep(0.2)
    return False


# ================================================================ 协议
def crc16(data):
    """CRC-16/XMODEM：poly 0x1021, init 0, 不反射, 不异或。等价于本协议用的 CRC。"""
    c = 0
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def cdb(op, sub, args=b""):
    """拼 16 字节 CDB，尾部补 0xFF。"""
    c = bytes([op, sub]) + args
    return c + b"\xFF" * (16 - len(c))


def blk_args(addr, data):
    """写/读类命令的 [2:11] 载荷：addr 大端 + 长度大端 + 00 + CRC 小端。"""
    return (addr.to_bytes(4, "big") + len(data).to_bytes(2, "big")
            + b"\x00" + crc16(data).to_bytes(2, "little"))


# ================================================================ 设备
class Dev:
    def __init__(self, port=None, loader=DEFAULT_LOADER):
        self.port = port or detect_port()
        self.loader = loader
        self.h = None
        self.disk = None

    def in_boot(self):
        return find_disk() is not None

    def enter_boot(self, tries=6):
        for _ in range(tries):
            if self.in_boot():
                return True
            pulse_dtr(self.port, 0.35)
            for _ in range(25):
                time.sleep(0.4)
                if self.in_boot():
                    return True
        return self.in_boot()

    def open(self):
        if not self.enter_boot():
            raise RuntimeError("进不了 boot，检查串口 %s 与目标板连接" % self.port)
        time.sleep(0.5)
        self.h, self.disk = open_disk(find_disk())
        if not self.h:
            raise RuntimeError("打不开卷（可能需要管理员权限）")
        return self

    def close(self):
        if self.h:
            k32.CloseHandle(self.h)
            self.h = None

    def load_loader(self):
        if not os.path.exists(self.loader):
            raise RuntimeError("找不到 loader: %s（见 firmware/README.md）" % self.loader)
        img = open(self.loader, "rb").read()
        for off in range(0, len(img), 512):
            ok, st, _ = self.mem_write(LOADER_ADDR + off, img[off:off + 512])
            if not (ok and st == 0):
                raise RuntimeError("loader 上传失败 @0x%05X" % (LOADER_ADDR + off))
        ok, st, _ = scsi(self.h, JUMP_CDB, data_in=True, datalen=16)
        if not (ok and st == 0):
            raise RuntimeError("跳转 loader 失败")
        return len(img)

    def unlock(self):
        """清 SPI NOR 的 BP 位。会打开前 128 KB。"""
        for op, sub, args in ((0xFC, 0x09, bytes.fromhex("00ac690000")),
                              (0xFC, 0x0A, b""),
                              (0xFC, 0x14, b"")):
            scsi(self.h, cdb(op, sub, args), data_in=True, datalen=16)

    def read(self, addr, ln):
        return scsi(self.h, cdb(0xFD, 0x05, addr.to_bytes(4, "big") + ln.to_bytes(2, "big")),
                    data_in=True, datalen=ln)

    def write(self, addr, data):
        return scsi(self.h, cdb(0xFB, 0x04, blk_args(addr, data)),
                    data=data, data_in=False, datalen=len(data))

    def mem_write(self, addr, data):
        return scsi(self.h, cdb(0xFB, 0x06, blk_args(addr, data)),
                    data=data, data_in=False, datalen=len(data))

    def erase(self, addr):
        return scsi(self.h, cdb(0xFB, 0x01, addr.to_bytes(4, "big")), data_in=True, datalen=16)

    def run(self, ms=2500):
        return scsi(self.h, cdb(0xFC, 0x0C, ms.to_bytes(4, "big")), data_in=True, datalen=16)

    def flash_id(self):
        return scsi(self.h, cdb(0xFC, 0x0B), data_in=True, datalen=16)


# ================================================================ 操作
def op_dump(dev, f, addr=0, ln=FLASH_SIZE):
    dev.open()
    dev.load_loader()
    buf = bytearray()
    t0 = time.time()
    done = 0
    for a in range(addr, addr + ln, READ_CHUNK):
        n = min(READ_CHUNK, addr + ln - a)
        ok, st, out = dev.read(a, n)
        if not ok or st != 0 or not out:
            raise RuntimeError("读失败 @0x%05X ok=%s st=%s" % (a, ok, st))
        buf += out
        done += n
        print("  %6.1f%%  0x%05X" % (done * 100.0 / ln, a))
    open(f, "wb").write(buf)
    print("写入 %s  %d 字节  MD5=%s  用时 %.1fs"
          % (f, len(buf), hashlib.md5(buf).hexdigest(), time.time() - t0))
    dev.close()


def op_erase(dev, addr, ln):
    dev.open()
    dev.load_loader()
    dev.unlock()
    n = 0
    for a in range(addr, addr + ln, SECTOR):
        ok, st, _ = dev.erase(a)
        if ok and st == 0:
            n += 1
        else:
            print("  失败 0x%05X st=%s" % (a, st))
    print("已擦 %d/%d 个 4K 扇区" % (n, (ln + SECTOR - 1) // SECTOR))
    dev.close()


def op_write(dev, addr, path):
    """擦 + 写 + 回读校验。NOR 写前必须擦，否则静默位翻转。"""
    data = open(path, "rb").read()
    dev.open()
    dev.load_loader()
    dev.unlock()
    t0 = time.time()
    n = 0
    for off in range(0, len(data), SECTOR):
        chunk = data[off:off + SECTOR]
        if len(chunk) < SECTOR:
            chunk += b"\xFF" * (SECTOR - len(chunk))
        ok, st, _ = dev.erase(addr + off)
        if not (ok and st == 0):
            raise RuntimeError("擦除失败 @0x%05X ok=%s st=%s" % (addr + off, ok, st))
        ok, st, _ = dev.write(addr + off, chunk)
        if not (ok and st == 0):
            raise RuntimeError("写失败 @0x%05X ok=%s st=%s" % (addr + off, ok, st))
        n += 1
    el = time.time() - t0
    print("擦+写 %d 扇区 / %d 字节  用时 %.1fs  (%.1f KB/s)"
          % (n, len(data), el, len(data) / el / 1024.0))

    bad = []
    for off in range(0, len(data), READ_CHUNK):
        ok, st, back = dev.read(addr + off, min(READ_CHUNK, len(data) - off))
        if not ok or not back:
            raise RuntimeError("回读失败 @0x%05X" % (addr + off))
        want = data[off:off + len(back)]
        for i in range(len(back)):
            if back[i] != want[i]:
                a = addr + off + i
                if not (ISDU_RANGE[0] <= a < ISDU_RANGE[1]):
                    bad.append(a)
    if bad:
        print("回读校验失败：%d 字节不符，首个 0x%05X" % (len(bad), bad[0]))
    else:
        print("回读校验：一致（已忽略 0x21FF0 起芯片维护的标记块）")
    dev.close()
    return not bad


def op_run(dev, ms=2500):
    dev.open()
    dev.load_loader()
    ok, st, _ = dev.run(ms)
    dev.close()
    # 复位后芯片立刻掉线，这条 SCSI 事务拿不到正常响应，ok=False 是预期现象，
    # 不能当失败。真正的判据是「有没有离开 boot 态」。
    for _ in range(20):
        time.sleep(0.5)
        if not dev.in_boot():
            print("已复位，固件在跑（SCSI 响应 ok=%s st=%s，复位瞬间掉线属正常）" % (ok, st))
            return True
    print("仍停在 boot 态（ok=%s st=%s）—— 固件可能没跑起来，查入口地址/镜像完整性" % (ok, st))
    return False


def op_info(dev):
    dev.open()
    dev.load_loader()
    ok, st, rid = dev.flash_id()
    print("FLASH_ID st=%s raw=%s" % (st, rid.hex() if rid else None))
    ok, st, d0 = dev.read(0, 32)
    print("0x0 前 32 字节: %s" % (d0.hex() if d0 else None))
    dev.close()


# ================================================================ 入口
def main():
    ap = argparse.ArgumentParser(description="AC632N 自研下载器（单文件，明文协议）")
    sub = ap.add_subparsers(dest="cmd", required=True)

    def common(p):
        p.add_argument("--port", default=None, help="串口，默认自动探测")
        p.add_argument("--loader", default=DEFAULT_LOADER, help="loader 镜像路径")

    common(sub.add_parser("boot", help="只进 boot 态"))
    common(sub.add_parser("info", help="读 flash ID"))

    p = sub.add_parser("dump", help="读 flash")
    common(p)
    p.add_argument("file")
    p.add_argument("addr", nargs="?", default="0")
    p.add_argument("len", nargs="?", default=hex(FLASH_SIZE))

    p = sub.add_parser("erase", help="擦除")
    common(p)
    p.add_argument("addr")
    p.add_argument("len")

    p = sub.add_parser("write", help="擦+写+校验")
    common(p)
    p.add_argument("addr")
    p.add_argument("file")

    p = sub.add_parser("run", help="复位并运行")
    common(p)
    p.add_argument("ms", nargs="?", default="2500")

    a = ap.parse_args()
    dev = Dev(a.port, a.loader)
    try:
        if a.cmd == "boot":
            print("in_boot =", dev.enter_boot())
        elif a.cmd == "info":
            op_info(dev)
        elif a.cmd == "dump":
            op_dump(dev, a.file, int(a.addr, 0), int(a.len, 0))
        elif a.cmd == "erase":
            op_erase(dev, int(a.addr, 0), int(a.len, 0))
        elif a.cmd == "write":
            return 0 if op_write(dev, int(a.addr, 0), a.file) else 2
        elif a.cmd == "run":
            op_run(dev, int(a.ms, 0))
    except RuntimeError as e:
        print("错误:", e)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())