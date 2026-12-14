"""Main window: layout, shared variables and the worker thread plumbing."""
import datetime
import os
import queue
import re
import subprocess
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from . import APP_VERSION
from .backup import BackupMixin
from .compare import CompareMixin
from .config import (BACKUP_DB, BACKUP_USER, DEFAULT_AWS_HOST, ENVS, HOME, LOCAL_DB, LOCAL_DB_PASSWORD,
                     LOCAL_DB_USER, NO_WINDOW, SIT_HOST)
from .install import InstallMixin
from .localdb import LocalDbMixin
from .restore import RestoreMixin
from .util import find_bin
from .vpn import VpnMixin
from .widgets import PercentBar, scroll_tab


class App(InstallMixin, VpnMixin, BackupMixin, RestoreMixin, LocalDbMixin, CompareMixin, tk.Tk):
    """The main window. Each tab / feature lives in its own mixin module."""

    def __init__(self):
        super().__init__()
        self.title(f"PostgreSQL Backup / Restore / Compare  v{APP_VERSION}")
        # fit the window inside the screen (small laptops / scaled or remote desktops)
        sw, sh = self.winfo_screenwidth(), self.winfo_screenheight()
        w, h = min(900, sw - 40), min(900, sh - 90)
        self.geometry(f"{w}x{h}+{max((sw - w) // 2, 0)}+0")
        self.minsize(min(700, w), min(520, h))
        self.q = queue.Queue()
        self.busy = False
        self.buttons = []
        self.local_ver = ""
        self.bin_path = ""
        self.vpn_checking = set()      # tabs with a check in flight
        self.lbl_vpn, self.lbl_ver = {}, {}
        self.cmp_rows = []     # last compare result: list of dict rows
        self.cmp_name = "DEV"  # environment that result came from
        self.make_vars()
        self.build()
        self.v["dump"].trace_add("write", lambda *a: self.show_dump_info())
        self.refresh_latest()
        self.detect()
        self.after(100, self.pump)
        self.after(600, self.vpn_loop)

    def make_vars(self):
        stamp = datetime.datetime.now().strftime("%Y%m%d_%H%M")
        self.v = {
            "bin": tk.StringVar(value=find_bin()),
            # restore / local
            "dump": tk.StringVar(),
            "auto_latest": tk.BooleanVar(value=True),
            "host": tk.StringVar(value="localhost"),
            "port": tk.StringVar(value="5432"),
            "admin": tk.StringVar(value="postgres"),
            "adminpw": tk.StringVar(),
            "user": tk.StringVar(value=LOCAL_DB_USER),
            "userpw": tk.StringVar(value=LOCAL_DB_PASSWORD),
            "db": tk.StringVar(value=LOCAL_DB),
            "jobs": tk.StringVar(value="4"),
            "drop": tk.BooleanVar(value=True),
            # compare
            "only_diff": tk.BooleanVar(value=False),
            "cmp_env": tk.StringVar(value="b"),     # which AWS to compare with: key of ENVS
        }
        # backup: one independent set of fields per environment (b_* = DEV, s_* = SIT)
        for p, host in (("b", DEFAULT_AWS_HOST), ("s", SIT_HOST)):
            tag = ENVS[p]["name"].lower()
            self.v.update({
                p + "_host": tk.StringVar(value=host),
                p + "_port": tk.StringVar(value="5432"),
                p + "_user": tk.StringVar(value=BACKUP_USER),
                p + "_pw": tk.StringVar(),
                p + "_db": tk.StringVar(value=BACKUP_DB),
                p + "_ssl": tk.StringVar(value="require"),
                p + "_fmt": tk.StringVar(value="custom"),
                p + "_schema": tk.BooleanVar(value=False),
                p + "_noown": tk.BooleanVar(value=True),
                p + "_out": tk.StringVar(value=os.path.join(HOME, f"{BACKUP_DB}_{tag}_{stamp}.dump")),
            })

    # ================= layout =================

    def build(self):
        top = ttk.Frame(self, padding=(12, 10, 12, 0))
        top.pack(side="top", fill="x")
        self.lbl_pg = ttk.Label(top, text="", wraplength=620, justify="left")
        self.lbl_pg.pack(side="left", fill="x", expand=True)
        self.btn_install = ttk.Button(top, text="ดาวน์โหลดและติดตั้ง PostgreSQL 17", command=self.install)
        self.btn_install.pack(side="right", padx=4)
        self.lbl_dl = ttk.Label(self, text="", padding=(12, 0, 12, 0), foreground="#555")
        self.lbl_dl.pack(side="top", fill="x")

        # bottom area (log + progress) is packed first so the notebook gets the remaining space
        lf = ttk.Frame(self, padding=(12, 2, 12, 12))
        lf.pack(side="bottom", fill="x")
        log_lines = 9 if self.winfo_screenheight() >= 900 else 5     # smaller log on short screens
        self.log = tk.Text(lf, height=log_lines, wrap="none", font=("Consolas", 9), bg="#111", fg="#ddd")
        self.log.pack(side="left", fill="x", expand=True)
        sb = ttk.Scrollbar(lf, command=self.log.yview)
        sb.pack(side="right", fill="y")
        self.log.configure(yscrollcommand=sb.set)

        bar = ttk.Frame(self, padding=(12, 4, 12, 2))
        bar.pack(side="bottom", fill="x")
        # status text on top, bar below it and starting at the left edge, so it stays visible
        self.lbl_run = ttk.Label(bar, text="พร้อมทำงาน")
        self.lbl_run.pack(side="top", anchor="w")
        self.bar = PercentBar(bar, width=360)
        self.bar.pack(side="top", fill="x", pady=(2, 0))

        nb = ttk.Notebook(self)
        nb.pack(side="top", fill="both", expand=True, padx=12, pady=6)
        self.tab_backup = scroll_tab(nb, " Backup DEV ")
        self.tab_sit = scroll_tab(nb, " Backup SIT ")
        self.tab_restore = scroll_tab(nb, " Restore ")
        self.tab_local = ttk.Frame(nb, padding=10)
        self.tab_cmp = ttk.Frame(nb, padding=10)
        nb.add(self.tab_local, text=" DB ในเครื่อง / ลบ ")
        nb.add(self.tab_cmp, text=" เทียบข้อมูล ")
        self.build_backup(self.tab_backup, "b")
        self.build_backup(self.tab_sit, "s")
        self.build_restore(self.tab_restore)
        self.build_local(self.tab_local)
        self.build_compare(self.tab_cmp)

        def tab_changed(_event):
            if not self.busy and nb.select() == str(self.tab_restore.outer):
                self.refresh_latest()

        nb.bind("<<NotebookTabChanged>>", tab_changed)

    def row(self, parent, r, label, key, show=None, browse=None, width=46):
        pad = {"padx": 6, "pady": 3}
        ttk.Label(parent, text=label).grid(row=r, column=0, sticky="w", **pad)
        e = ttk.Entry(parent, textvariable=self.v[key], show=show or "", width=width)
        e.grid(row=r, column=1, sticky="we", **pad)
        if browse:
            ttk.Button(parent, text="เลือก...", command=browse).grid(row=r, column=2, **pad)
        return e

    def add_btn(self, parent, text, cmd):
        b = ttk.Button(parent, text=text, command=cmd)
        b.pack(side="left", padx=4)
        self.buttons.append(b)
        return b

    def pick_bin(self):
        p = filedialog.askdirectory(title="เลือกโฟลเดอร์ bin ของ PostgreSQL")
        if p:
            self.v["bin"].set(p)

    # ================= messages from worker threads =================

    def say(self, text):
        self.q.put(("log", text))

    def prog(self, pct, label=None):
        self.q.put(("prog", (pct, label)))

    def pulse(self, label):
        self.q.put(("prog", (None, label)))     # None = no percentage, animate instead

    def done(self, message=""):
        self.q.put(("done", message))

    def fail(self, message):
        self.q.put(("error", message))

    def pump(self):
        """Apply what the worker threads queued. Only this (main) thread touches widgets."""
        logs, progress = [], None
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    logs.append(val)
                elif kind == "prog":
                    progress = val               # only the newest one matters
                else:
                    getattr(self, "on_" + kind)(val)
        except queue.Empty:
            pass
        if logs:
            self.append_log(logs)
        if progress is not None and self.busy:
            self.show_progress(*progress)
        self.after(100, self.pump)

    def append_log(self, logs):
        self.log.insert("end", "\n".join(logs) + "\n")
        lines = int(self.log.index("end-1c").split(".")[0])
        if lines > 4000:
            self.log.delete("1.0", f"{lines - 3000}.0")
        self.log.see("end")

    def show_progress(self, pct, label):
        if pct is None:
            if label is not None:
                self.bar.pulse(label)        # step without a percentage
        else:
            self.bar.set(pct, label)

    def on_status(self, val):
        self.lbl_dl.configure(text=val)

    def on_detect(self, val):
        self.detect()

    def on_vpn(self, val):
        p, ok, kd, hh, pp = val
        self.vpn_checking.discard(p)
        if ok:
            self.lbl_vpn[p].configure(text=f"✔ เข้าถึง {hh}:{pp} ได้ (VPN ต่ออยู่)", foreground="#0a7a2f")
        else:
            self.lbl_vpn[p].configure(
                text=f"✖ ยังไม่ได้ต่อ VPN หรือเข้า {hh}:{pp} ไม่ได้ — เปิด OpenVPN แล้วกด Connect",
                foreground="#b00020")

    def on_verinfo(self, val):
        which, text, color = val
        (self.lbl_ver_r if which == "r" else self.lbl_ver[which]).configure(text=text, foreground=color)

    def on_setvar(self, val):
        self.v[val[0]].set(val[1])

    def on_latest(self, val):
        self.refresh_latest()

    def on_dblist(self, val):
        self.tree_db.delete(*self.tree_db.get_children())
        for r in val:
            self.tree_db.insert("", "end", values=r)

    def on_cmp(self, val):
        self.cmp_rows, summary = val
        self.lbl_cmp.configure(text=summary[0], foreground=summary[1])
        self.render_compare()

    def on_done(self, val):
        self.set_busy(False)
        self.lbl_dl.configure(text="")
        self.bar.set(100, "100%  เสร็จแล้ว")
        self.lbl_run.configure(text="เสร็จแล้ว")
        if val:
            messagebox.showinfo("เสร็จแล้ว", val)

    def on_error(self, val):
        self.set_busy(False)
        self.lbl_dl.configure(text="")
        self.bar.set(self.bar.pct, f"{int(self.bar.pct)}%  ผิดพลาด")
        self.lbl_run.configure(text="ผิดพลาด")
        messagebox.showerror("ผิดพลาด", val)

    # ================= jobs and processes =================

    def start_job(self, status, worker, *args):
        """Clear the log, lock the buttons and run worker(*args) in the background."""
        self.log.delete("1.0", "end")
        self.set_busy(True, status)

        def guarded():
            try:
                worker(*args)
            except Exception as e:  # noqa - anything unexpected must still unlock the window
                self.fail(f"เกิดข้อผิดพลาด: {e}")

        threading.Thread(target=guarded, daemon=True).start()

    def set_busy(self, on, text=""):
        self.busy = on
        self.bin_path = self.v["bin"].get().strip()   # read Tk var on the main thread only
        for b in self.buttons:
            b.configure(state="disabled" if on else "normal")
        if on:
            self.lbl_run.configure(text=text)
            self.bar.set(0, "0%")

    def run(self, args, env_extra, stream=False, on_line=None):
        env = os.environ.copy()
        env.pop("PGSSLMODE", None)
        env.update(env_extra)
        p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, env=env,
                             text=True, encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
        out = []
        for line in p.stdout:
            line = line.rstrip("\r\n")
            out.append(line)
            if stream:
                self.say(line)
            if on_line:
                on_line(line)
        p.wait()
        return p.returncode, "\n".join(out)

    def psql(self, host, port, user, pw, db, sql, ssl=None, sep=None):
        b = self.bin_path
        args = [os.path.join(b, "psql.exe"), "-h", host, "-p", str(port), "-U", user, "-d", db,
                "-w", "-q", "-v", "ON_ERROR_STOP=1", "-At"]
        if sep:
            args += ["-F", sep]
        args += ["-c", sql]
        env = {"PGPASSWORD": pw}
        if ssl:
            env["PGSSLMODE"] = ssl
        return self.run(args, env)

    def check_bin(self, exes):
        bindir = self.v["bin"].get().strip()
        for exe in exes:
            if not os.path.isfile(os.path.join(bindir, exe)):
                return f"ไม่พบ {exe} ในโฟลเดอร์ bin\nถ้ายังไม่ได้ติดตั้ง PostgreSQL กดปุ่ม 'ดาวน์โหลดและติดตั้ง' ด้านบน"
        return None

    def wrong_env(self, p, host):
        """Error text if the host name clearly belongs to the other environment, else None."""
        name = ENVS[p]["name"]
        other = [e["name"] for k, e in ENVS.items() if k != p]
        if any(re.search(rf"[-.]{o}[-.]", host, re.IGNORECASE) for o in other):
            return (f"เลือก {name} อยู่ แต่ Host เป็นของ {'/'.join(other)}\n\n{host}\n\n"
                    "ตรวจ Host หรือเลือกให้ตรงกัน")
        return None
