#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
jl_own.py —— AC632N(BD19) 自研下载器

不依赖官方 isd_download.exe，不依赖抓包回放。全程明文协议。

用法:
  python jl_own.py boot                      # 只进 boot 态
  python jl_own.py info                      # 读 flash ID / 头部字节
  python jl_own.py dump  <file> [addr] [len] # 读 flash，默认整片 512KB
  python jl_own.py erase <addr> <len>        # 按 4KB 扇区擦
  python jl_own.py write <addr> <file>       # 擦 + 写 + 回读校验
  python jl_own.py run [ms]                  # 复位并运行固件

通用参数:
  --port COMx     串口（默认自动探测，或读环境变量 JL_PORT）
  --loader FILE   loader 镜像（默认同目录 uboot_area_wire.bin）

取 loader 的方法见 firmware/README.md。
"""
import argparse
import hashlib
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import jl_lib

DEFAULT_LOADER = os.path.join(HERE, "uboot_area_wire.bin")
LOADER_ADDR = 0x2000
JUMP_CDB = bytes.fromhex("fb08000020000081000000000000008e")
SECTOR = 0x1000
FLASH_SIZE = 0x80000
ISDU_RANGE = (0x21FF0, 0x22000)   # 芯片侧维护的标记块，回读比对时跳过


# ---------------------------------------------------------------- 基础
def crc16(data):
    """CRC16-CCITT, poly=0x1021, init=0，(0,0,0,0,0,0) 也返回 0 —— 与官方一致。"""
    c = 0
    for b in data:
        c ^= b << 8
        for _ in range(8):
            c = ((c << 1) ^ 0x1021) & 0xFFFF if c & 0x8000 else (c << 1) & 0xFFFF
    return c


def cdb(op, sub, args=b""):
    """定长 16 字节，尾部补 0xFF（芯片不校验 [11:16]）。"""
    c = bytes([op, sub]) + args
    return c + b"\xFF" * (16 - len(c))


# ---------------------------------------------------------------- 设备
class Dev:
    def __init__(self, port=None, loader=DEFAULT_LOADER):
        self.port = port or jl_lib.detect_port()
        self.loader = loader
        self.h = None
        self.disk = None
        self.ready = False

    # -- 进 boot
    def in_boot(self):
        return jl_lib.find_disk() is not None

    def enter_boot(self, tries=6):
        for _ in range(tries):
            if self.in_boot():
                return True
            jl_lib.pulse_dtr(self.port, 0.35)
            for _ in range(25):
                time.sleep(0.4)
                if self.in_boot():
                    return True
        return self.in_boot()

    def open(self):
        if not self.enter_boot():
            raise RuntimeError("进不了 boot，检查串口 %s 与目标板连接" % self.port)
        time.sleep(0.5)
        self.h, self.disk = jl_lib.open_disk(jl_lib.find_disk())
        if not self.h:
            raise RuntimeError("打不开卷（可能需要管理员权限）")
        return self

    def close(self):
        if self.h:
            jl_lib.k32.CloseHandle(self.h)
            self.h = None

    # -- loader
    def load_loader(self):
        if not os.path.exists(self.loader):
            raise RuntimeError("找不到 loader: %s（见 firmware/README.md）" % self.loader)
        img = open(self.loader, "rb").read()
        for off in range(0, len(img), 512):
            ok, st, _ = self.mem_write(LOADER_ADDR + off, img[off:off + 512])
            if not (ok and st == 0):
                raise RuntimeError("loader 上传失败 @0x%05X" % (LOADER_ADDR + off))
        ok, st, _ = jl_lib.scsi(self.h, JUMP_CDB, data_in=True, datalen=16)
        if not (ok and st == 0):
            raise RuntimeError("跳转 loader 失败")
        self.ready = True
        return len(img)

    # -- 写保护
    def unlock(self):
        """清 SPI NOR 的 BP 位。会打开前 128KB，慎用。"""
        for op, sub, args in ((0xFC, 0x09, bytes.fromhex("00ac690000")),
                              (0xFC, 0x0A, b""),
                              (0xFC, 0x14, b"")):
            jl_lib.scsi(self.h, cdb(op, sub, args), data_in=True, datalen=16)

    # -- 命令
    def read(self, addr, ln):
        return jl_lib.scsi(self.h,
                           cdb(0xFD, 0x05, addr.to_bytes(4, "big") + ln.to_bytes(2, "big")),
                           data_in=True, datalen=ln)

    def write(self, addr, data):
        args = (addr.to_bytes(4, "big") + len(data).to_bytes(2, "big")
                + b"\x00" + crc16(data).to_bytes(2, "little"))
        return jl_lib.scsi(self.h, cdb(0xFB, 0x04, args), data=data, data_in=False, datalen=len(data))

    def mem_write(self, addr, data):
        args = (addr.to_bytes(4, "big") + len(data).to_bytes(2, "big")
                + b"\x00" + crc16(data).to_bytes(2, "little"))
        return jl_lib.scsi(self.h, cdb(0xFB, 0x06, args), data=data, data_in=False, datalen=len(data))

    def erase(self, addr):
        return jl_lib.scsi(self.h, cdb(0xFB, 0x01, addr.to_bytes(4, "big")),
                           data_in=True, datalen=16)

    def run(self, ms=2500):
        return jl_lib.scsi(self.h, cdb(0xFC, 0x0C, ms.to_bytes(4, "big")),
                           data_in=True, datalen=16)

    def flash_id(self):
        return jl_lib.scsi(self.h, cdb(0xFC, 0x0B), data_in=True, datalen=16)


# ---------------------------------------------------------------- 操作
def op_dump(dev, f, addr=0, ln=FLASH_SIZE):
    dev.open()
    dev.load_loader()
    buf = bytearray()
    t0 = time.time()
    done = 0
    for a in range(addr, addr + ln, 0x8000):
        n = min(0x8000, addr + ln - a)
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
    for off in range(0, len(data), 0x8000):
        ok, st, back = dev.read(addr + off, min(0x8000, len(data) - off))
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
    print("RUN -> ok=%s st=%s" % (ok, st))
    dev.close()
    for _ in range(20):
        time.sleep(0.5)
        if not dev.in_boot():
            print("已离开 boot 态，固件在跑")
            return True
    print("仍在 boot 态")
    return False


def op_info(dev):
    dev.open()
    dev.load_loader()
    ok, st, rid = dev.flash_id()
    print("FLASH_ID st=%s raw=%s" % (st, rid.hex() if rid else None))
    ok, st, d0 = dev.read(0, 32)
    print("0x0 前 32 字节: %s" % (d0.hex() if d0 else None))
    dev.close()


# ---------------------------------------------------------------- 入口
def main():
    ap = argparse.ArgumentParser(description="AC632N 自研下载器（明文协议）")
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