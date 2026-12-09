#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
parse_usb.py —— 从 USB 抓包里抽出芯片的 SCSI 命令表

输入可以是：
  * USBPcap 的 .pcapng / .pcap（自动调 tshark）
  * 已经导出好的扁平文本（每行：frame\\ttime\\tendpoint\\tlen\\thex）

输出：
  <out>.csv        逐条命令：序号,时间,op,sub,addr,len,cdb
  stdout           命令分布统计 + 疑似上位机混淆命令的判定

用法:
  python parse_usb.py official.pcapng cmds.csv
  python parse_usb.py flat.txt cmds.csv --target 4c4a:3442
"""
import argparse
import csv
import os
import shutil
import subprocess
import sys
from collections import Counter

# USB Mass Storage: CBW 固定 31 字节，CBWCB 在 [15:31]
CBW_SIG = b"USBC"
CBW_LEN = 31
DESC_HINT = "BD19"


def find_tshark():
    env = os.environ.get("TSHARK")
    if env and os.path.exists(env):
        return env
    p = shutil.which("tshark")
    if p:
        return p
    for c in (r"C:\Program Files\Wireshark\tshark.exe",
              r"D:\Program Files\Wireshark\tshark.exe",
              "/usr/bin/tshark", "/usr/local/bin/tshark"):
        if os.path.exists(c):
            return c
    return None


def dump_pcap(pcap, outdir):
    """用 tshark 把 pcap 导成 frame/time/dev/ep/len/hex 六列。"""
    ts = find_tshark()
    if not ts:
        sys.exit("找不到 tshark：装 Wireshark 或设 $TSHARK 指向可执行文件")
    fields = ["frame.number", "frame.time_epoch", "usb.device_address",
              "usb.endpoint_address", "usb.data_len", "usb.capdata"]
    # 必须禁用 usbms/scsi 解析器，否则数据阶段不会落到 usb.capdata
    cmd = [ts, "-n", "--disable-protocol", "usbms,scsi", "-r", pcap, "-T", "fields"]
    for f in fields:
        cmd += ["-e", f]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit("tshark 失败: " + r.stderr[:400])
    path = os.path.join(outdir, os.path.splitext(os.path.basename(pcap))[0] + "_flat.txt")
    os.makedirs(outdir, exist_ok=True)
    open(path, "w", encoding="utf-8").write(r.stdout)
    return path


def iter_packets(flat):
    for line in open(flat, encoding="utf-8", errors="replace"):
        p = line.rstrip("\n").split("\t")
        if len(p) < 5:
            continue
        try:
            ep = int(p[2], 16) if p[2] else -1
            n = int(p[3]) if p[3] else 0
        except ValueError:
            continue
        yield p[0], p[1], ep, n, p[4].strip()


def extract(flat):
    """按 CBW 切命令，并把紧随其后的数据阶段挂上去。"""
    cmds = []
    cur = None
    for fn, t, ep, n, h in iter_packets(flat):
        if ep == 0x01 and n == CBW_LEN and h.startswith(CBW_SIG.hex()):
            b = bytes.fromhex(h)
            if b[13] != 0:          # 只取主机->设备
                continue
            cur = {"frame": fn, "t": t, "cdb": b[15:31], "data": 0}
            cmds.append(cur)
        elif ep == 0x01 and cur is not None and n > 0:
            cur["data"] += n
    return cmds


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("src", help=".pcapng/.pcap 或已导出的扁平文本")
    ap.add_argument("out", help="输出 CSV")
    ap.add_argument("--flat", action="store_true", help="src 已经是扁平文本")
    ap.add_argument("--tmp", default=".", help="pcap 转换中间文件目录")
    a = ap.parse_args()

    flat = a.src if a.flat else dump_pcap(a.src, a.tmp)
    cmds = extract(flat)

    with open(a.out, "w", newline="", encoding="utf-8-sig") as f:
        w = csv.writer(f)
        w.writerow(["序号", "帧号", "时间(s)", "op", "sub", "addr", "len", "载荷字节", "cdb_hex"])
        for i, c in enumerate(cmds, 1):
            cd = c["cdb"]
            w.writerow([i, c["frame"], c["t"], f"{cd[0]:02X}", f"{cd[1]:02X}",
                        f"{int.from_bytes(cd[2:6], 'big'):#010x}",
                        int.from_bytes(cd[6:8], "big"), c["data"], cd.hex()])

    print(f"共 {len(cmds)} 条命令 -> {a.out}")
    dist = Counter(f"{c['cdb'][0]:02X}" for c in cmds)
    print("\nCDB[0] 分布:")
    for k, v in dist.most_common():
        print(f"  {k}  {v}")

    pair = Counter(f"{c['cdb'][0]:02X}/{c['cdb'][1]:02X}" for c in cmds)
    known = {"FB/01", "FB/04", "FB/06", "FB/08", "FD/05", "FD/07",
             "FC/09", "FC/0A", "FC/0B", "FC/0C", "FC/13", "FC/14"}
    odd = {k: v for k, v in pair.items() if k not in known and v <= 2}
    print(f"\n已知命令: {sum(v for k, v in pair.items() if k in known)} 条")
    print(f"未解释且只出现 1-2 次的 op/sub 组合: {len(odd)} 种 / {sum(odd.values())} 条")
    print("  → 这些多半是官方上位机的命令混淆，不是芯片要求的格式，")
    print("    详见 docs/04_踩坑与证伪清单.md")
    return 0


if __name__ == "__main__":
    sys.exit(main())