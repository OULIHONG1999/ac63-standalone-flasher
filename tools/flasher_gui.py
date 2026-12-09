# -*- coding: utf-8 -*-
"""flasher_gui.py —— AC632N 烧录工具（桌面窗口）

一个窗口，选固件，点一下，剩下的全自动：
    发 boot 命令 -> 等枚举 -> 上传 loader -> 解锁写保护 -> 逐扇区擦写
    -> 整片回读校验 -> 复位回固件 -> 确认重新枚举

依赖同目录的 ac63flash.py（协议层）和 reburn.py（进 boot 逻辑），不重复实现。

用法：
    python flasher_gui.py
    python flasher_gui.py <固件路径>
"""
import os
import queue
import sys
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

HERE = os.path.dirname(os.path.abspath(__file__))
if HERE not in sys.path:
    sys.path.insert(0, HERE)

import ac63flash as af
import reburn

APP_TITLE = "AC632N 烧录工具"
BG = "#f5f6f8"
CARD = "#ffffff"
OK_COLOR = "#12805c"
WARN_COLOR = "#b25e00"
ERR_COLOR = "#c0392b"
MUTED = "#6b7280"


class _LogStream:
    """把 ac63flash / reburn 里的 print 收进日志区，不污染控制台。"""

    def __init__(self, cb):
        self.cb = cb

    def write(self, s):
        s = s.rstrip("\n")
        if s:
            self.cb(s)
        return len(s)

    def flush(self):
        pass


class FlasherApp:
    def __init__(self, root, initial_bin=None):
        self.root = root
        self.root.title(APP_TITLE)
        self.root.geometry("780x660")
        self.root.minsize(700, 600)
        self.root.configure(bg=BG)

        self.finished = False
        self.last_ok = None
        self.last_msg = ""

        self.bin_path = tk.StringVar(value=initial_bin or "")
        self.status_text = tk.StringVar(value="检测中…")
        self.stage_text = tk.StringVar(value="就绪")
        self.percent_text = tk.StringVar(value="")
        self.port_text = tk.StringVar(value="")

        self.msg_q = queue.Queue()
        self.busy = False
        self.worker = None

        self._build_ui()
        self._poll_queue()
        self.refresh_status()
        self._auto_load_bin()

    # ================================================================ UI

    def _build_ui(self):
        pad = {"padx": 14}

        # ---- 标题 ----
        head = tk.Frame(self.root, bg=BG)
        head.pack(fill="x", pady=(14, 6), **pad)
        tk.Label(head, text=APP_TITLE, font=("Microsoft YaHei UI", 15, "bold"),
                 bg=BG, fg="#1f2328").pack(side="left")
        tk.Label(head, text="CDC 命令进 boot，无需接线", font=("Microsoft YaHei UI", 9),
                 bg=BG, fg=MUTED).pack(side="left", padx=(10, 0), pady=(4, 0))

        # ---- 固件卡片 ----
        fw = tk.Frame(self.root, bg=CARD, highlightbackground="#e3e5e8",
                      highlightthickness=1)
        fw.pack(fill="x", **pad)
        inner = tk.Frame(fw, bg=CARD)
        inner.pack(fill="x", padx=12, pady=10)

        tk.Label(inner, text="固件", font=("Microsoft YaHei UI", 9),
                 bg=CARD, fg=MUTED).grid(row=0, column=0, sticky="w")
        entry = tk.Entry(inner, textvariable=self.bin_path,
                         font=("Consolas", 9), relief="solid", bd=1,
                         bg="#fbfbfc")
        entry.grid(row=1, column=0, sticky="ew", pady=(4, 0), ipady=5)
        tk.Button(inner, text="浏览…", command=self.browse_bin,
                  font=("Microsoft YaHei UI", 9), relief="flat",
                  bg="#eef0f3", activebackground="#e2e5e9",
                  cursor="hand2", padx=14).grid(row=1, column=1, padx=(8, 0), pady=(4, 0), ipady=3)

        self.bin_info = tk.Label(inner, text="未选择固件", font=("Microsoft YaHei UI", 9),
                                 bg=CARD, fg=MUTED)
        self.bin_info.grid(row=2, column=0, columnspan=2, sticky="w", pady=(6, 0))
        inner.columnconfigure(0, weight=1)

        # ---- 设备状态卡片 ----
        dev = tk.Frame(self.root, bg=CARD, highlightbackground="#e3e5e8",
                       highlightthickness=1)
        dev.pack(fill="x", pady=(10, 0), **pad)
        din = tk.Frame(dev, bg=CARD)
        din.pack(fill="x", padx=12, pady=10)

        tk.Label(din, text="设备", font=("Microsoft YaHei UI", 9),
                 bg=CARD, fg=MUTED).pack(side="left")
        self.dot = tk.Label(din, text="●", font=("Microsoft YaHei UI", 12),
                            bg=CARD, fg=MUTED)
        self.dot.pack(side="left", padx=(6, 2))
        tk.Label(din, textvariable=self.status_text, font=("Microsoft YaHei UI", 9),
                 bg=CARD, fg="#1f2328").pack(side="left")
        tk.Label(din, textvariable=self.port_text, font=("Consolas", 9),
                 bg=CARD, fg=MUTED).pack(side="left", padx=(10, 0))
        tk.Button(din, text="刷新", command=self.refresh_status,
                  font=("Microsoft YaHei UI", 9), relief="flat",
                  bg="#eef0f3", activebackground="#e2e5e9",
                  cursor="hand2", padx=12).pack(side="right")

        # ---- 按钮区 ----
        btns = tk.Frame(self.root, bg=BG)
        btns.pack(fill="x", pady=(12, 0), **pad)

        self.btn_flash = tk.Button(
            btns, text="一键下载", command=self.start_flash,
            font=("Microsoft YaHei UI", 11, "bold"), relief="flat",
            bg="#1a73e8", fg="white", activebackground="#1666cc",
            activeforeground="white", cursor="hand2", height=2)
        self.btn_flash.pack(side="left", fill="x", expand=True)

        self.btn_boot = tk.Button(
            btns, text="只进 BOOT", command=self.only_boot,
            font=("Microsoft YaHei UI", 9), relief="flat",
            bg="#eef0f3", activebackground="#e2e5e9",
            cursor="hand2", height=2, width=14)
        self.btn_boot.pack(side="left", padx=(8, 0))

        self.btn_run = tk.Button(
            btns, text="复位运行", command=self.only_run,
            font=("Microsoft YaHei UI", 9), relief="flat",
            bg="#eef0f3", activebackground="#e2e5e9",
            cursor="hand2", height=2, width=14)
        self.btn_run.pack(side="left", padx=(8, 0))

        # ---- 进度 ----
        pf = tk.Frame(self.root, bg=BG)
        pf.pack(fill="x", pady=(12, 0), **pad)

        self.pbar = ttk.Progressbar(pf, mode="determinate", maximum=100)
        self.pbar.pack(fill="x", side="top")

        line = tk.Frame(pf, bg=BG)
        line.pack(fill="x", pady=(6, 0))
        tk.Label(line, textvariable=self.stage_text, font=("Microsoft YaHei UI", 9),
                 bg=BG, fg="#1f2328").pack(side="left")
        tk.Label(line, textvariable=self.percent_text, font=("Consolas", 9),
                 bg=BG, fg=MUTED).pack(side="right")

        # ---- 日志 ----
        lf = tk.Frame(self.root, bg=CARD, highlightbackground="#e3e5e8",
                      highlightthickness=1)
        lf.pack(fill="both", expand=True, pady=(12, 14), **pad)

        lh = tk.Frame(lf, bg=CARD)
        lh.pack(fill="x", padx=12, pady=(8, 0))
        tk.Label(lh, text="日志", font=("Microsoft YaHei UI", 9),
                 bg=CARD, fg=MUTED).pack(side="left")
        tk.Button(lh, text="清空", command=self.clear_log,
                  font=("Microsoft YaHei UI", 8), relief="flat",
                  bg=CARD, fg=MUTED, activebackground="#f0f1f3",
                  cursor="hand2").pack(side="right")

        wrap = tk.Frame(lf, bg=CARD)
        wrap.pack(fill="both", expand=True, padx=12, pady=(4, 10))
        self.logbox = tk.Text(wrap, font=("Consolas", 9), relief="flat",
                              bg="#fbfbfc", fg="#24292f", wrap="none",
                              state="disabled", height=14)
        self.logbox.pack(side="left", fill="both", expand=True)
        sb = ttk.Scrollbar(wrap, command=self.logbox.yview)
        sb.pack(side="right", fill="y")
        self.logbox.configure(yscrollcommand=sb.set)

        self.logbox.tag_configure("ok", foreground=OK_COLOR)
        self.logbox.tag_configure("warn", foreground=WARN_COLOR)
        self.logbox.tag_configure("err", foreground=ERR_COLOR)
        self.logbox.tag_configure("muted", foreground=MUTED)

    # ================================================================ 基础动作

    def _auto_load_bin(self):
        """没指定就猜一下工程默认产物"""
        if self.bin_path.get():
            return
        guess = os.path.join(
            os.path.dirname(os.path.dirname(HERE)),
            "fw-AC63_BT_SDK", "cpu", "bd19", "tools", "download",
            "data_trans", "jl_isd.bin")
        if os.path.exists(guess):
            self.bin_path.set(guess)
            self._update_bin_info()

    def browse_bin(self):
        p = filedialog.askopenfilename(
            title="选择固件",
            filetypes=[("固件镜像", "*.bin"), ("所有文件", "*.*")])
        if p:
            self.bin_path.set(p)
            self._update_bin_info()

    def _update_bin_info(self):
        p = self.bin_path.get().strip()
        if not p or not os.path.exists(p):
            self.bin_info.configure(text="未选择固件", fg=MUTED)
            return
        n = os.path.getsize(p)
        mt = time.strftime("%Y-%m-%d %H:%M", time.localtime(os.path.getmtime(p)))
        if n > af.FLASH_SIZE:
            self.bin_info.configure(
                text="%d B  %s   超出 flash 容量 %d B，不能烧" % (n, mt, af.FLASH_SIZE),
                fg=ERR_COLOR)
        else:
            self.bin_info.configure(
                text="%d B (0x%X)   %s   占 flash %.0f%%"
                     % (n, n, mt, n * 100.0 / af.FLASH_SIZE),
                fg=MUTED)

    def refresh_status(self):
        try:
            cdc = reburn.find_cdc()
        except Exception:
            cdc = None
        in_boot = False
        try:
            in_boot = af.find_disk() is not None
        except Exception:
            pass

        if in_boot:
            self.status_text.set("boot 态（可烧录）")
            self.dot.configure(fg=WARN_COLOR)
            self.port_text.set("")
        elif cdc:
            self.status_text.set("固件态")
            self.dot.configure(fg=OK_COLOR)
            self.port_text.set(cdc)
        else:
            self.status_text.set("未检测到设备")
            self.dot.configure(fg=ERR_COLOR)
            self.port_text.set("")

        if not self.busy:
            self.root.after(2000, self.refresh_status)

    # ================================================================ 日志

    def log(self, msg, tag=None):
        self.msg_q.put(("log", msg, tag))

    def _append_log(self, msg, tag=None):
        self.logbox.configure(state="normal")
        self.logbox.insert("end", msg + "\n", tag or ())
        self.logbox.see("end")
        self.logbox.configure(state="disabled")

    def clear_log(self):
        self.logbox.configure(state="normal")
        self.logbox.delete("1.0", "end")
        self.logbox.configure(state="disabled")

    def _poll_queue(self):
        try:
            while True:
                kind, *rest = self.msg_q.get_nowait()
                if kind == "log":
                    self._append_log(rest[0], rest[1] if len(rest) > 1 else None)
                elif kind == "progress":
                    self.pbar["value"] = rest[0]
                    self.percent_text.set("%.0f%%" % rest[0])
                elif kind == "stage":
                    self.stage_text.set(rest[0])
                elif kind == "done":
                    self._on_done(rest[0], rest[1])
        except queue.Empty:
            pass
        self.root.after(80, self._poll_queue)

    def _on_done(self, ok, msg):
        self.busy = False
        self.last_ok = ok
        self.last_msg = msg
        self.finished = True
        self.btn_flash.configure(state="normal", text="一键下载", bg="#1a73e8")
        self.btn_boot.configure(state="normal")
        self.btn_run.configure(state="normal")
        if ok:
            self.stage_text.set("完成")
            self.pbar["value"] = 100
            self.percent_text.set("100%")
            self._append_log("✔ " + msg, "ok")
        else:
            self.stage_text.set("失败")
            self._append_log("✘ " + msg, "err")
        self.refresh_status()

    # ================================================================ 操作入口

    def _set_busy(self, on, label="处理中…"):
        self.busy = on
        state = "disabled" if on else "normal"
        self.btn_flash.configure(state=state)
        self.btn_boot.configure(state=state)
        self.btn_run.configure(state=state)
        if on:
            self.btn_flash.configure(text=label, bg="#93b8ea")

    def start_flash(self):
        if self.busy:
            return
        p = self.bin_path.get().strip()
        if not p or not os.path.exists(p):
            messagebox.showwarning(APP_TITLE, "先选一个固件文件")
            return
        n = os.path.getsize(p)
        if n == 0:
            messagebox.showwarning(APP_TITLE, "固件是空文件")
            return
        if n > af.FLASH_SIZE:
            messagebox.showwarning(
                APP_TITLE, "固件 %d B 超出 flash 容量 %d B" % (n, af.FLASH_SIZE))
            return

        self._set_busy(True, "烧录中…")
        self.pbar["value"] = 0
        self.percent_text.set("")
        self.log("─" * 46, "muted")
        self.log("开始烧录 %s (%d B)" % (os.path.basename(p), n))
        self.worker = threading.Thread(target=self._run_capture,
                                       args=(self._flash_worker, p), daemon=True)
        self.worker.start()

    def only_boot(self):
        if self.busy:
            return
        self._set_busy(True, "处理中…")
        threading.Thread(target=self._run_capture,
                         args=(self._boot_worker,), daemon=True).start()

    def only_run(self):
        if self.busy:
            return
        self._set_busy(True, "处理中…")
        threading.Thread(target=self._run_capture,
                         args=(self._run_worker,), daemon=True).start()

    # ================================================================ 后台任务

    def _run_capture(self, fn, *args):
        """在线程里执行，顺便把子模块的 print 收进日志。"""
        old = sys.stdout
        sys.stdout = _LogStream(lambda s: self.log("  " + s, "muted"))
        try:
            fn(*args)
        finally:
            sys.stdout = old

    def _stage(self, text, pct=None):
        self.msg_q.put(("stage", text))
        if pct is not None:
            self.msg_q.put(("progress", pct))

    def _ensure_boot(self):
        """不在 boot 就发 CDC 命令进去。返回 True 表示已在 boot。"""
        if af.find_disk() is not None:
            self.log("  已在 boot 态，跳过进 boot", "muted")
            return True

        cdc = reburn.find_cdc()
        if not cdc:
            raise RuntimeError(
                "找不到固件态 CDC 串口，也不在 boot 态。\n"
                "  固件没跑起来 / 没开 CDC / 或者需要手动让它在开机时进 boot")

        for attempt in range(1, 5):
            if attempt > 1:
                self.log("    第 %d 次重试" % attempt, "muted")
            t_send = time.time()
            if reburn.send_boot(cdc) and reburn.wait_boot(2.5):
                self.log("  已进入 boot（总耗时 %.1fs）" % (time.time() - t_send), "muted")
                return True
            time.sleep(0.3)
        raise RuntimeError("四次尝试都没进 boot。检查 CDC 端口是否被串口助手占用")

    def _flash_worker(self, path):
        dev = None
        try:
            data = open(path, "rb").read()

            # 1) 进 boot
            self._stage("步骤 1/6  进入下载模式", 2)
            self._ensure_boot()
            time.sleep(0.5)

            # 2) 打开卷 + 传 loader
            self._stage("步骤 2/6  上传 loader", 8)
            h, disk = af.open_disk(af.find_disk())
            if not h:
                raise RuntimeError("打不开 boot 卷")
            dev = af.Dev()
            dev.h, dev.disk = h, disk
            n = dev.load_loader()
            self.log("  loader 上传完成 %d B" % n)

            # 3) 解写保护
            self._stage("步骤 3/6  解除写保护", 14)
            dev.unlock()
            self.log("  SR 写保护已解除")

            # 4) 逐扇区擦写
            total = (len(data) + af.SECTOR - 1) // af.SECTOR
            self._stage("步骤 4/6  擦除并写入 0/%d 扇区" % total, 15)
            t0 = time.time()
            for i, off in enumerate(range(0, len(data), af.SECTOR)):
                chunk = data[off:off + af.SECTOR]
                if len(chunk) < af.SECTOR:
                    chunk += b"\xFF" * (af.SECTOR - len(chunk))
                ok, st, _ = dev.erase(off)
                if not (ok and st == 0):
                    raise RuntimeError("擦除失败 @0x%05X ok=%s st=%s" % (off, ok, st))
                ok, st, _ = dev.write(off, chunk)
                if not (ok and st == 0):
                    raise RuntimeError("写入失败 @0x%05X ok=%s st=%s" % (off, ok, st))
                if (i + 1) % 4 == 0 or i + 1 == total:
                    pct = 15 + (i + 1) * 65.0 / total
                    self._stage("步骤 4/6  擦除并写入 %d/%d 扇区" % (i + 1, total), pct)
            el = time.time() - t0
            self.log("  擦写 %d 扇区 / %d B  用时 %.1fs  (%.1f KB/s)"
                     % (total, len(data), el, len(data) / el / 1024.0), "ok")

            # 5) 回读校验
            self._stage("步骤 5/6  回读校验", 82)
            bad = []
            step = max(1, len(data) // 20)
            for off in range(0, len(data), af.READ_CHUNK):
                n = min(af.READ_CHUNK, len(data) - off)
                ok, st, back = dev.read(off, n)
                if not ok or not back:
                    raise RuntimeError("回读失败 @0x%05X ok=%s st=%s" % (off, ok, st))
                want = data[off:off + len(back)]
                for i in range(len(back)):
                    if back[i] != want[i]:
                        a = off + i
                        if not (af.ISDU_RANGE[0] <= a < af.ISDU_RANGE[1]):
                            bad.append(a)
                pct = 82 + min(off, len(data)) * 10.0 / max(len(data), 1)
                self._stage("步骤 5/6  回读校验 0x%05X" % off, pct)
            if bad:
                raise RuntimeError("回读不一致，首个不符地址 0x%05X（共 %d 字节）"
                                   % (bad[0], len(bad)))
            self.log("  回读校验：一致（已跳过 0x21FF0 起芯片维护标记块）", "ok")

            # 6) 复位
            self._stage("步骤 6/6  复位运行", 94)
            dev.run(2500)
            dev.close()
            dev = None

            back_cdc = None
            for i in range(20):
                time.sleep(0.5)
                if af.find_disk() is None:
                    back_cdc = reburn.find_cdc()
                    if back_cdc:
                        break
                self._stage("步骤 6/6  等待设备重新枚举 %d/20" % (i + 1), 94 + i * 0.25)
            if back_cdc:
                self.log("  固件已启动，CDC 在 %s" % back_cdc, "ok")
                msg = "烧录完成，固件已运行（%s）" % back_cdc
            else:
                self.log("  已复位，但没看到固件态 CDC —— 查固件是否正常启动", "warn")
                msg = "烧录完成，但固件未枚举（检查固件）"
            self.msg_q.put(("done", True, msg))

        except Exception as e:
            try:
                if dev:
                    dev.close()
            except Exception:
                pass
            self.msg_q.put(("done", False, str(e)))

    def _boot_worker(self):
        try:
            self._stage("进入下载模式", 30)
            self._ensure_boot()
            self._stage("已进入 boot 态", 100)
            self.msg_q.put(("done", True, "已进入 boot 态，可以手动烧录"))
        except Exception as e:
            self.msg_q.put(("done", False, str(e)))

    def _run_worker(self):
        try:
            self._stage("复位运行", 30)
            if af.find_disk() is None:
                raise RuntimeError("设备不在 boot 态，无法发复位命令")
            h, disk = af.open_disk(af.find_disk())
            if not h:
                raise RuntimeError("打不开 boot 卷")
            dev = af.Dev()
            dev.h, dev.disk = h, disk
            dev.load_loader()
            dev.run(2500)
            dev.close()
            for _ in range(20):
                time.sleep(0.5)
                if af.find_disk() is None:
                    break
            self._stage("已复位", 100)
            self.msg_q.put(("done", True, "已复位，固件在跑"))
        except Exception as e:
            self.msg_q.put(("done", False, str(e)))


def main():
    args = [a for a in sys.argv[1:] if not a.startswith("--")]
    auto = "--auto" in sys.argv
    initial = args[0] if args else None
    try:
        from ctypes import windll
        windll.shcore.SetProcessDpiAwareness(1)
    except Exception:
        pass

    root = tk.Tk()
    try:
        root.tk.call("tk", "scaling", 1.25)
    except Exception:
        pass
    app = FlasherApp(root, initial)

    if auto:
        # 自测：自动点一次一键下载，结束后退出，退出码表示结果
        print("[auto] 界面已就绪，1s 后自动开始")
        root.after(1000, app.start_flash)

        def watch():
            if app.finished:
                print("[auto] 结果: %s  %s"
                      % ("成功" if app.last_ok else "失败", app.last_msg))
                # 留几秒给人看结果，$env:JL_GUI_LINGER 可延长
                linger = int(os.environ.get("JL_GUI_LINGER", "1200"))
                root.after(linger, root.destroy)
            else:
                root.after(400, watch)

        root.after(1500, watch)
        root.mainloop()
        return 0 if app.last_ok else 1

    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())