#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
gen_bus_readable.py —— 把 USBPcap 抓包转成可直接阅读的文本

输出（写入 <outdir>）:
  设备清单.txt      每个设备地址的 VID:PID、包数、首末时间
  总线包明细.txt    每个有数据的包一行：帧号 时间 设备 端点 方向 长度 十六进制
  命令时间线.txt    每条 SCSI 命令：方向 op/sub 地址 长度 状态

用法:
  python gen_bus_readable.py official.pcapng out/
  python gen_bus_readable.py official.pcapng out/ --press 12.345   # 记下按键时刻
"""
import argparse
import collections
import os
import shutil
import subprocess
import sys

FIELDS = ["frame.number", "frame.time_epoch", "usb.device_address", "usb.endpoint_address",
          "usb.transfer_type", "usb.data_len", "usb.capdata", "usb.idVendor", "usb.idProduct",
          "_ws.col.Info"]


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
    sys.exit("找不到 tshark")


def read_rows(pcap):
    ts = find_tshark()
    cmd = [ts, "-n", "--disable-protocol", "usbms,scsi", "-r", pcap, "-T", "fields"]
    for f in FIELDS:
        cmd += ["-e", f]
    r = subprocess.run(cmd, capture_output=True, text=True, encoding="utf-8", errors="replace")
    if r.returncode != 0:
        sys.exit("tshark 失败: " + r.stderr[:300])
    rows = []
    for line in r.stdout.splitlines():
        p = (line.split("\t") + [""] * len(FIELDS))[:len(FIELDS)]
        try:
            rows.append({
                "f": int(p[0]), "t": float(p[1]), "dev": p[2],
                "ep": int(p[3], 16) if p[3] else None, "tt": p[4],
                "n": int(p[5]) if p[5] else 0, "cap": p[6],
                "vid": p[7], "pid": p[8], "info": p[9],
            })
        except ValueError:
            continue
    return rows


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("pcap")
    ap.add_argument("outdir")
    ap.add_argument("--press", type=float, default=None, help="按下复位键的绝对时刻(s)")
    a = ap.parse_args()

    rows = read_rows(a.pcap)
    os.makedirs(a.outdir, exist_ok=True)
    t0 = rows[0]["t"] if rows else 0.0

    # 设备清单
    dev = collections.OrderedDict()
    for x in rows:
        d = dev.setdefault(x["dev"], {"vid": "", "pid": "", "n": 0,
                                      "first": x["t"], "last": x["t"]})
        d["n"] += 1
        d["last"] = x["t"]
        if x["vid"]:
            d["vid"], d["pid"] = x["vid"], x["pid"]
    with open(os.path.join(a.outdir, "设备清单.txt"), "w", encoding="utf-8") as f:
        f.write(f"设备地址\tVID\tPID\t包数\t首次(s)\t末次(s)\n")
        for k, d in dev.items():
            f.write(f"{k}\t{d['vid']}\t{d['pid']}\t{d['n']}\t"
                    f"{d['first']-t0:.3f}\t{d['last']-t0:.3f}\n")

    # 包明细
    with open(os.path.join(a.outdir, "总线包明细.txt"), "w", encoding="utf-8") as f:
        f.write("帧号\t时间(s)\t设备\t端点\t方向\t长度\t十六进制\n")
        for x in rows:
            if x["ep"] is None or x["n"] == 0:
                continue
            dirn = "IN" if x["ep"] & 0x80 else "OUT"
            f.write(f"{x['f']}\t{x['t']-t0:.6f}\t{x['dev']}\t0x{x['ep']:02x}\t{dirn}\t"
                    f"{x['n']}\t{x['cap']}\n")

    # 命令时间线
    with open(os.path.join(a.outdir, "命令时间线.txt"), "w", encoding="utf-8") as f:
        f.write("帧号\t时间(s)\top\tsub\t地址\t长度\t声明长度\t实际载荷\n")
        for x in rows:
            if x["ep"] != 0x01 or x["n"] != 31 or not x["cap"].startswith("55534243"):
                continue
            b = bytes.fromhex(x["cap"])
            c = b[15:31]
            f.write(f"{x['f']}\t{x['t']-t0:.6f}\t{c[0]:02X}\t{c[1]:02X}\t"
                    f"{int.from_bytes(c[2:6], 'big'):#08x}\t{int.from_bytes(c[6:8], 'big')}\t"
                    f"{int.from_bytes(b[8:12], 'little')}\t-\n")

    print(f"已写入 {a.outdir}")
    print(f"包数 {len(rows)}，设备 {len(dev)} 个")

    if a.press is not None:
        before = sum(1 for x in rows if x["t"] < a.press)
        print(f"按键时刻前后：{before} 个包 / {len(rows)-before} 个包")
    return 0


if __name__ == "__main__":
    sys.exit(main())