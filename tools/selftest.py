# -*- coding: utf-8 -*-
"""ac63flash.py（单文件版）与拆分版（jl_lib + jl_own）的等价性自检。

不碰硬件，纯本地计算 + 设备探测。用法：

    python tools/selftest.py

全部通过退出码 0，有失败项退出码 1。
"""
import os
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import jl_lib
import jl_own
import ac63flash

ok = True


def check(name, cond, detail=""):
    global ok
    print(("  [OK]   " if cond else "  [FAIL] ") + name + (("  " + detail) if detail else ""))
    ok = ok and cond


print("== 1. CRC16 已知向量（CRC-16/XMODEM）==")
check("crc16(b'') == 0（空载荷）", ac63flash.crc16(b"") == 0, hex(ac63flash.crc16(b"")))
v = ac63flash.crc16(b"123456789")
check("crc16('123456789') == 0x31C3（标准检验值）", v == 0x31C3, hex(v))
check("两版 CRC 一致", ac63flash.crc16(b"\x00\x01\xfe\xff") == jl_own.crc16(b"\x00\x01\xfe\xff"))

print("== 2. CDB 拼装一致 ==")
print("   基准是实际烧录用到的 jl_own.cdb（尾部补 0xFF），不是 jl_lib.mk（补 0x00）")
cases = [
    ("读 flash", lambda: ac63flash.cdb(0xFD, 0x05, (0x1F000).to_bytes(4, "big") + (512).to_bytes(2, "big")),
     lambda: jl_own.cdb(0xFD, 0x05, (0x1F000).to_bytes(4, "big") + (512).to_bytes(2, "big"))),
    ("擦扇区", lambda: ac63flash.cdb(0xFB, 0x01, (0x2000).to_bytes(4, "big")),
     lambda: jl_own.cdb(0xFB, 0x01, (0x2000).to_bytes(4, "big"))),
    ("复位运行", lambda: ac63flash.cdb(0xFC, 0x0C, (2500).to_bytes(4, "big")),
     lambda: jl_own.cdb(0xFC, 0x0C, (2500).to_bytes(4, "big"))),
    ("解锁-1", lambda: ac63flash.cdb(0xFC, 0x09, bytes.fromhex("00ac690000")),
     lambda: jl_own.cdb(0xFC, 0x09, bytes.fromhex("00ac690000"))),
    ("读 ID", lambda: ac63flash.cdb(0xFC, 0x0B), lambda: jl_own.cdb(0xFC, 0x0B)),
]
for name, a, b in cases:
    check(name, a() == b(), a().hex())

print("== 3. 写命令载荷布局一致（addr 大端 + len 大端 + 00 + CRC 小端）==")
payload = bytes(range(256)) * 16     # 4096 B
x = ac63flash.blk_args(0x30000, payload)
y = (0x30000).to_bytes(4, "big") + len(payload).to_bytes(2, "big") + b"\x00" + jl_own.crc16(payload).to_bytes(2, "little")
check("FB/04 写 flash", x == y, ac63flash.cdb(0xFB, 0x04, x)[:11].hex())
x2 = ac63flash.blk_args(0x2000, payload[:512])
y2 = (0x2000).to_bytes(4, "big") + (512).to_bytes(2, "big") + b"\x00" + jl_own.crc16(payload[:512]).to_bytes(2, "little")
check("FB/06 写 RAM", x2 == y2)

print("== 4. 常量一致 ==")
check("跳转 CDB", ac63flash.JUMP_CDB == jl_own.JUMP_CDB, ac63flash.JUMP_CDB.hex())
check("跳转 CDB 尾字节 0x8E（官方常量填充，非校验）", ac63flash.JUMP_CDB[15] == 0x8E, hex(ac63flash.JUMP_CDB[15]))
check("loader 地址 0x2000", ac63flash.LOADER_ADDR == jl_own.LOADER_ADDR)
check("扇区 0x1000 / 容量 0x80000", ac63flash.SECTOR == 0x1000 and ac63flash.FLASH_SIZE == 0x80000)
check("ISDU 跳过区间一致", ac63flash.ISDU_RANGE == jl_own.ISDU_RANGE)

print("== 5. 设备探测（需要硬件，不在 boot 态也属正常）==")
print("  detect_port()  ->", ac63flash.detect_port())
print("  find_target()  ->", ac63flash.find_target())

print("\n结果:", "全部通过" if ok else "存在失败项")
sys.exit(0 if ok else 1)