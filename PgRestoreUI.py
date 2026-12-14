"""PgTool - small GUI for PostgreSQL backup (from AWS/any server), restore (to THIS machine),
managing local databases and comparing AWS vs local data.

Tabs
  1 Backup  : pg_dump from a remote server (e.g. Aurora) to a local file. Read-only on the source.
  2 Restore : pg_restore a custom-format dump into the LOCAL PostgreSQL only.
  3 Local DB: list / delete databases on the LOCAL PostgreSQL only.
  4 Compare : compare table list, column counts and exact row counts: AWS vs local (read-only both sides).
Top bar     : detects PostgreSQL client tools and can download + install them (winget).
All write operations refuse any host other than this machine, so AWS can never be modified.
"""
import csv
import datetime
import glob
import hashlib
import os
import queue
import re
import shutil
import socket
import subprocess
import threading
import time
import tkinter as tk
import webbrowser
from tkinter import filedialog, messagebox, simpledialog, ttk

NO_WINDOW = getattr(subprocess, "CREATE_NO_WINDOW", 0)
LOCAL_HOSTS = ("localhost", "127.0.0.1", "::1")
IDENT = re.compile(r"^[A-Za-z_][A-Za-z0-9_]*$")
HOME = os.path.expanduser("~")
FOLDER_FILE = os.path.join(HOME, ".pgbackuprestore_folders.txt")   # folders that backups were saved to
DEFAULT_AWS_HOST = ""   # e.g. your-cluster.cluster-xxxxxxxx.<region>.rds.amazonaws.com
SIT_HOST = ""   # server of the "Backup SIT" tab
BACKUP_USER = ""
BACKUP_DB = "mydb"
# the two backup sources; the key is the prefix of that tab's variables
ENVS = {"b": {"name": "DEV", "color": "#1565c0"},
        "s": {"name": "SIT", "color": "#c62828"}}
PROTECTED_DBS = {"postgres", "template0", "template1", "rdsadmin"}
SEP = "\x1f"
APP_VERSION = "2.1"

COMPARE_SQL = """
select n.nspname, c.relname,
  (select count(*) from pg_attribute a where a.attrelid = c.oid and a.attnum > 0 and not a.attisdropped),
  (xpath('/row/c/text()', query_to_xml(format('select count(*) as c from %I.%I', n.nspname, c.relname),
                                       false, true, '')))[1]::text
from pg_class c join pg_namespace n on n.oid = c.relnamespace
where c.relkind in ('r', 'p')
  and n.nspname not in ('pg_catalog', 'information_schema')
  and n.nspname !~ '^pg_(toast|temp)'
order by 1, 2
"""


# ---------------------------------------------------------------- helpers
def find_bin():
    hits = glob.glob(r"C:\Program Files\PostgreSQL\*\bin\pg_restore.exe")
    if not hits:
        return ""

    def ver(p):
        m = re.search(r"PostgreSQL\\(\d+)", p)
        return int(m.group(1)) if m else 0

    return os.path.dirname(sorted(hits, key=ver)[-1])


def human(n):
    n = float(n)
    for u in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or u == "TB":
            return f"{n:.1f} {u}" if u != "B" else f"{int(n)} B"
        n /= 1024


def quote_ident(s):
    return '"' + s.replace('"', '""') + '"'


def tcp_check(host, port, timeout=5.0):
    """Return (ok, kind, detail). kind: ok | dns | timeout | refused | other"""
    try:
        with socket.create_connection((host, int(port)), timeout=timeout):
            return True, "ok", ""
    except socket.gaierror as e:
        return False, "dns", str(e)
    except (socket.timeout, TimeoutError):
        return False, "timeout", "connection timed out"
    except ConnectionRefusedError as e:
        return False, "refused", str(e)
    except OSError as e:
        return False, "other", str(e)


def vpn_message(host, port, kind):
    head = {
        "dns": f"หา Host '{host}' ไม่เจอ (DNS)",
        "timeout": f"เข้าถึง {host}:{port} ไม่ได้ (หมดเวลา)",
        "refused": f"{host}:{port} ปฏิเสธการเชื่อมต่อ",
        "other": f"เข้าถึง {host}:{port} ไม่ได้",
    }.get(kind, f"เข้าถึง {host}:{port} ไม่ได้")
    return (f"⚠ ยังไม่ได้ต่อ VPN หรือเข้า server ไม่ได้\n{head}\n\n"
            "วิธีแก้:\n"
            "1. เปิดโปรแกรม OpenVPN แล้วกด Connect\n"
            "2. รอจนสถานะเป็น Connected\n"
            "3. กดปุ่มอีกครั้ง\n\n"
            "ถ้าต่อ VPN แล้วแต่ยังไม่ได้ ให้ตรวจ Host และ Port ว่าถูกต้อง")


def parse_ver(s):
    """'17.12' -> (17, '17.12'); returns (0, '') if none."""
    m = re.search(r"(\d+)(?:\.(\d+))?", s or "")
    if not m:
        return 0, ""
    return int(m.group(1)), m.group(0)


def known_folders():
    try:
        with open(FOLDER_FILE, encoding="utf-8") as fh:
            return [ln.strip() for ln in fh if ln.strip()]
    except OSError:
        return []


def remember_folder(folder):
    items = [folder] + [f for f in known_folders() if f != folder]
    try:
        with open(FOLDER_FILE, "w", encoding="utf-8") as fh:
            fh.write("\n".join(items[:10]) + "\n")
    except OSError:
        pass        # only a convenience


def latest_dump(folders):
    """Newest pg_dump custom-format file (.dump/.backup) in the folders, or ''."""
    found = []
    for folder in set(f for f in folders if f):
        for pattern in ("*.dump", "*.backup"):
            for path in glob.glob(os.path.join(glob.escape(folder), pattern)):
                try:
                    with open(path, "rb") as fh:
                        if fh.read(5) == b"PGDMP":
                            found.append((os.path.getmtime(path), path))
                except OSError:
                    pass
    return os.path.normpath(max(found)[1]) if found else ""


def dump_env(path):
    """Which system a backup came from, judged by its file name."""
    m = re.search(r"_(dev|sit)_", os.path.basename(path), re.IGNORECASE)
    return m.group(1).upper() if m else "ไม่ระบุ DEV/SIT"


def dump_info(path):
    try:
        st = os.stat(path)
    except OSError:
        return ""
    when = datetime.datetime.fromtimestamp(st.st_mtime).strftime("%d/%m/%Y %H:%M")
    return f"[{dump_env(path)}]  สร้างเมื่อ {when}  •  ขนาด {human(st.st_size)}"


class Throttle:
    def __init__(self, fn, interval=0.15):
        self.fn, self.interval, self.t = fn, interval, 0.0

    def __call__(self, *a):
        now = time.time()
        if now - self.t >= self.interval:
            self.t = now
            self.fn(*a)


def fmt_elapsed(seconds):
    m, s = divmod(int(seconds), 60)
    return f"{m:02d}:{s:02d}"


def installer_process():
    """Name of a running PostgreSQL installer (postgresql-*.exe), or '' if none."""
    try:
        out = subprocess.run(["tasklist", "/FO", "CSV", "/NH"], capture_output=True, text=True,
                             errors="replace", creationflags=NO_WINDOW, timeout=20).stdout
    except Exception:
        return ""
    m = re.search(r'"(postgresql-[^"]*\.exe)"', out, re.IGNORECASE)
    return m.group(1) if m else ""


class PercentBar(tk.Canvas):
    """Progress bar that prints the percentage in the middle.
    pulse() shows a moving block for steps that report no percentage."""

    def __init__(self, master, width=320, height=22):
        super().__init__(master, width=width, height=height, highlightthickness=1,
                         highlightbackground="#8a8a8a", bg="#ececec")
        self.pct, self.label = 0.0, "0%"
        self.pulsing, self.offset = False, 0.0
        self.bind("<Configure>", lambda e: self.draw())

    def set(self, pct, label=None):
        self.pulsing = False
        self.pct = max(0.0, min(100.0, float(pct)))
        self.label = label if label is not None else f"{int(self.pct)}%"
        self.draw()

    def pulse(self, label):
        self.label = label
        if not self.pulsing:
            self.pulsing, self.offset = True, 0.0
            self._tick()
        else:
            self.draw()

    def _tick(self):
        if not self.pulsing:
            return
        self.offset = (self.offset + 0.015) % 1.25
        self.draw()
        self.after(40, self._tick)

    def draw(self):
        self.delete("all")
        w, h = self.winfo_width(), self.winfo_height()
        if self.pulsing:
            x = (self.offset - 0.25) * w
            self.create_rectangle(x, 0, x + 0.25 * w, h, fill="#7fcf86", outline="")
        else:
            self.create_rectangle(0, 0, int(w * self.pct / 100.0), h, fill="#7fcf86", outline="")
        self.create_text(w / 2, h / 2, text=self.label, fill="#111", font=("Segoe UI", 9, "bold"))


# ---------------------------------------------------------------- app
class App(tk.Tk):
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
            "user": tk.StringVar(value="appuser"),
            "userpw": tk.StringVar(value=""),
            "db": tk.StringVar(value="mydb"),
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
        self.build()
        self.v["dump"].trace_add("write", lambda *a: self.show_dump_info())
        self.refresh_latest()
        self.detect()
        self.after(100, self.pump)
        self.after(600, self.vpn_loop)

    # ================= UI =================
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
        self.tab_backup = self.scroll_tab(nb, " Backup DEV ")
        self.tab_sit = self.scroll_tab(nb, " Backup SIT ")
        self.tab_restore = self.scroll_tab(nb, " Restore ")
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

    def scroll_tab(self, nb, text):
        """Add a notebook tab that gets a vertical scrollbar when its content does not fit."""
        outer = ttk.Frame(nb)
        bg = ttk.Style().lookup("TFrame", "background") or self.cget("bg")
        canvas = tk.Canvas(outer, highlightthickness=0, bg=bg)
        vsb = ttk.Scrollbar(outer, orient="vertical", command=canvas.yview)
        canvas.configure(yscrollcommand=vsb.set)
        canvas.pack(side="left", fill="both", expand=True)
        inner = ttk.Frame(canvas, padding=10)
        win = canvas.create_window((0, 0), window=inner, anchor="nw")

        def refresh(_event=None):
            canvas.itemconfigure(win, width=canvas.winfo_width())
            need = inner.winfo_reqheight()
            canvas.configure(scrollregion=(0, 0, canvas.winfo_width(), need))
            if need > canvas.winfo_height() > 1:
                if not vsb.winfo_ismapped():
                    vsb.pack(side="right", fill="y", before=canvas)
            elif vsb.winfo_ismapped():
                vsb.pack_forget()
                canvas.yview_moveto(0)

        def wheel(event):
            if vsb.winfo_ismapped():
                canvas.yview_scroll(-1 if event.delta > 0 else 1, "units")

        inner.bind("<Configure>", refresh)
        canvas.bind("<Configure>", refresh)
        outer.bind("<Enter>", lambda e: canvas.bind_all("<MouseWheel>", wheel))
        outer.bind("<Leave>", lambda e: canvas.unbind_all("<MouseWheel>"))
        nb.add(outer, text=text)
        inner.canvas, inner.outer = canvas, outer
        return inner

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

    # ---- tabs 1 and 2: backup (one tab per environment)
    def build_backup(self, f, p):
        env = ENVS[p]
        f.columnconfigure(1, weight=1)
        tk.Label(f, text=f"Backup จาก AWS {env['name']}", bg=env["color"], fg="white",
                 font=("Segoe UI", 13, "bold"), pady=4).grid(row=0, column=0, columnspan=3, sticky="we", padx=6, pady=(0, 4))
        self.row(f, 1, "โฟลเดอร์ PostgreSQL bin", "bin", browse=self.pick_bin)
        vr = ttk.Frame(f)
        vr.grid(row=2, column=0, columnspan=3, sticky="we", padx=6, pady=4)
        ttk.Label(vr, text="สถานะ VPN:", font=("Segoe UI", 9, "bold")).pack(side="left")
        self.lbl_vpn[p] = ttk.Label(vr, text="ยังไม่ได้ตรวจ", wraplength=560, justify="left")
        self.lbl_vpn[p].pack(side="left", padx=6)
        ttk.Button(vr, text="เช็ค VPN", command=lambda: self.vpn_check(p)).pack(side="right")
        self.row(f, 3, f"Host ของ {env['name']}", p + "_host", width=70)
        self.row(f, 4, "Port", p + "_port", width=10)
        self.row(f, 5, "User", p + "_user")
        self.row(f, 6, f"Password ของ {env['name']}", p + "_pw", show="*")
        self.row(f, 7, "Database", p + "_db")
        ttk.Label(f, text="SSL mode").grid(row=8, column=0, sticky="w", padx=6, pady=3)
        ttk.Combobox(f, textvariable=self.v[p + "_ssl"], values=("require", "prefer", "disable"),
                     width=12, state="readonly").grid(row=8, column=1, sticky="w", padx=6, pady=3)
        ttk.Label(f, text="รูปแบบไฟล์").grid(row=9, column=0, sticky="w", padx=6, pady=3)
        fm = ttk.Frame(f)
        fm.grid(row=9, column=1, columnspan=2, sticky="w", padx=6)
        ttk.Radiobutton(fm, text="Custom (.dump) — แนะนำ ใช้ pg_restore", value="custom",
                        variable=self.v[p + "_fmt"], command=lambda: self.fix_ext(p)).pack(anchor="w")
        ttk.Radiobutton(fm, text="Plain SQL (.sql) — เปิด/รันใน Navicat ได้", value="plain",
                        variable=self.v[p + "_fmt"], command=lambda: self.fix_ext(p)).pack(anchor="w")
        ttk.Checkbutton(f, text="เฉพาะโครงสร้าง (ไม่เอาข้อมูล)", variable=self.v[p + "_schema"]).grid(
            row=10, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        ttk.Checkbutton(f, text="ไม่เอา owner / สิทธิ์ (--no-owner --no-acl) เหมาะกับการนำไปกู้ที่อื่น",
                        variable=self.v[p + "_noown"]).grid(row=11, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        self.row(f, 12, "บันทึกไฟล์ไปที่", p + "_out", browse=lambda: self.pick_out(p))
        ttk.Label(f, text="* ต้องต่อ VPN ก่อน  |  ลดภาระ writer ได้ถ้าใช้ reader endpoint (…cluster-ro-…)",
                  foreground="#555").grid(row=13, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        bb = ttk.Frame(f)
        bb.grid(row=14, column=0, columnspan=3, sticky="w", pady=6)
        self.add_btn(bb, f"ทดสอบการเชื่อมต่อ {env['name']}", lambda: self.start_backup(False, p))
        self.add_btn(bb, f"Backup {env['name']}", lambda: self.start_backup(True, p))
        self.lbl_ver[p] = ttk.Label(f, text="Version: ยังไม่ได้ตรวจ (กด 'ทดสอบการเชื่อมต่อ')", wraplength=780,
                                    justify="left", foreground="#555")
        self.lbl_ver[p].grid(row=15, column=0, columnspan=3, sticky="w", padx=6, pady=2)

    # ---- tab 2: restore
    def build_restore(self, f):
        f.columnconfigure(1, weight=1)
        self.row(f, 0, "ไฟล์ Dump (.dump)", "dump", browse=self.pick_dump)
        info = ttk.Frame(f)
        info.grid(row=1, column=0, columnspan=3, sticky="we", padx=6)
        ttk.Checkbutton(info, text="ใช้ไฟล์ Backup ล่าสุดเสมอ", variable=self.v["auto_latest"],
                        command=self.refresh_latest).pack(side="left")
        self.lbl_dump = ttk.Label(info, text="", font=("Segoe UI", 9, "bold"))
        self.lbl_dump.pack(side="left", padx=12)
        ttk.Label(f, text="เซิร์ฟเวอร์ปลายทาง (เครื่องนี้เท่านั้น)", font=("Segoe UI", 9, "bold")).grid(
            row=2, column=0, columnspan=3, sticky="w", padx=6, pady=(8, 2))
        self.row(f, 3, "Host", "host")
        self.row(f, 4, "Port", "port", width=10)
        self.row(f, 5, "Admin user", "admin")
        self.row(f, 6, "Admin password", "adminpw", show="*")
        ttk.Label(f, text="User / Database ที่จะสร้าง", font=("Segoe UI", 9, "bold")).grid(
            row=7, column=0, columnspan=3, sticky="w", padx=6, pady=(8, 2))
        self.row(f, 8, "User ใหม่", "user")
        self.row(f, 9, "Password ใหม่", "userpw", show="*")
        self.row(f, 10, "Database", "db")
        self.row(f, 11, "จำนวน jobs", "jobs", width=10)
        ttk.Checkbutton(f, text="ถ้ามี database นี้อยู่แล้ว ให้ลบแล้วสร้างใหม่ (ข้อมูลเดิมในเครื่องจะหาย)",
                        variable=self.v["drop"]).grid(row=12, column=0, columnspan=3, sticky="w", padx=6, pady=3)
        bb = ttk.Frame(f)
        bb.grid(row=13, column=0, columnspan=3, sticky="w", pady=6)
        self.add_btn(bb, "ทดสอบการเชื่อมต่อ", lambda: self.start_restore(False))
        self.add_btn(bb, "Restore", lambda: self.start_restore(True))
        self.lbl_ver_r = ttk.Label(f, text="Version: ยังไม่ได้ตรวจ (กด 'ทดสอบการเชื่อมต่อ' หรือ Restore)",
                                   wraplength=780, justify="left", foreground="#555")
        self.lbl_ver_r.grid(row=14, column=0, columnspan=3, sticky="w", padx=6, pady=2)

    # ---- tab 3: local databases
    def build_local(self, f):
        f.columnconfigure(1, weight=1)
        f.rowconfigure(5, weight=1)
        ttk.Label(f, text="จัดการ PostgreSQL ในเครื่องนี้ (ไม่เกี่ยวกับ AWS)",
                  font=("Segoe UI", 9, "bold")).grid(row=0, column=0, columnspan=3, sticky="w", padx=6, pady=2)
        self.row(f, 1, "Host", "host")
        self.row(f, 2, "Admin user", "admin")
        self.row(f, 3, "Admin password", "adminpw", show="*")
        bb = ttk.Frame(f)
        bb.grid(row=4, column=0, columnspan=3, sticky="w", pady=6)
        self.add_btn(bb, "โหลดรายการ", lambda: self.start_local("list"))
        self.add_btn(bb, "ลบ Database ที่เลือก", lambda: self.start_local("drop"))
        tf = ttk.Frame(f)
        tf.grid(row=5, column=0, columnspan=3, sticky="nsew")
        cols = ("name", "owner", "size", "conn")
        self.tree_db = ttk.Treeview(tf, columns=cols, show="headings", selectmode="browse", height=8)
        for c, t, w in (("name", "ชื่อ Database", 260), ("owner", "เจ้าของ", 140),
                        ("size", "ขนาด", 120), ("conn", "การเชื่อมต่อค้างอยู่", 140)):
            self.tree_db.heading(c, text=t)
            self.tree_db.column(c, width=w, anchor="w")
        sb = ttk.Scrollbar(tf, command=self.tree_db.yview)
        self.tree_db.configure(yscrollcommand=sb.set)
        self.tree_db.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        ttk.Label(f, text="* ป้องกัน: postgres, template0/1, rdsadmin ลบไม่ได้  |  การลบจะตัดการเชื่อมต่อที่ค้างอยู่ "
                          "(เช่น Navicat) และกู้คืนไม่ได้  |  ใช้ได้เฉพาะเครื่องนี้",
                  foreground="#555", wraplength=780, justify="left").grid(row=6, column=0, columnspan=3,
                                                                          sticky="w", padx=6, pady=4)

    # ---- tab 4: compare
    def build_compare(self, f):
        f.columnconfigure(0, weight=1)
        f.columnconfigure(1, weight=1)
        f.rowconfigure(3, weight=1)
        fa = ttk.LabelFrame(f, text="AWS ต้นทาง (อ่านอย่างเดียว)", padding=6)
        fa.grid(row=0, column=0, sticky="nwe", padx=(0, 4))
        fa.columnconfigure(1, weight=1)
        pick = ttk.Frame(fa)
        pick.grid(row=0, column=0, columnspan=2, sticky="we", pady=(0, 4))
        ttk.Label(pick, text="เทียบกับ:", font=("Segoe UI", 9, "bold")).pack(side="left", padx=4)
        for p, env in ENVS.items():
            rb = ttk.Radiobutton(pick, text=env["name"], value=p, variable=self.v["cmp_env"],
                                 command=self.cmp_env_changed)
            rb.pack(side="left", padx=4)
            self.buttons.append(rb)      # locked while a job is running
        self.lbl_cmp_env = tk.Label(pick, fg="white", font=("Segoe UI", 9, "bold"), padx=8)
        self.lbl_cmp_env.pack(side="left", fill="x", expand=True, padx=4)
        self.cmp_entries = {}
        for i, (lbl, key, show) in enumerate((("Host", "host", None), ("User", "user", None),
                                              ("Password", "pw", "*"), ("Database", "db", None)), start=1):
            ttk.Label(fa, text=lbl).grid(row=i, column=0, sticky="w", padx=4, pady=2)
            self.cmp_entries[key] = ttk.Entry(fa, show=show or "")
            self.cmp_entries[key].grid(row=i, column=1, sticky="we", padx=4, pady=2)
        fl = ttk.LabelFrame(f, text="เครื่องนี้ (localhost)", padding=6)
        fl.grid(row=0, column=1, sticky="nwe", padx=(4, 0))
        fl.columnconfigure(1, weight=1)
        for i, (lbl, key, show) in enumerate((("Host", "host", None), ("User", "user", None),
                                              ("Password", "userpw", "*"), ("Database", "db", None))):
            ttk.Label(fl, text=lbl).grid(row=i, column=0, sticky="w", padx=4, pady=2)
            ttk.Entry(fl, textvariable=self.v[key], show=show or "").grid(row=i, column=1, sticky="we", padx=4, pady=2)
        bb = ttk.Frame(f)
        bb.grid(row=1, column=0, columnspan=2, sticky="we", pady=6)
        self.add_btn(bb, "เทียบข้อมูล", self.start_compare)
        self.add_btn(bb, "บันทึกผลเป็น CSV", self.export_csv)
        ttk.Checkbutton(bb, text="แสดงเฉพาะที่ต่างกัน", variable=self.v["only_diff"],
                        command=self.render_compare).pack(side="left", padx=12)
        self.lbl_cmp = ttk.Label(f, text="ยังไม่ได้เทียบ — เทียบตาราง จำนวนคอลัมน์ และจำนวนแถว (นับจริง)",
                                 foreground="#555", wraplength=820, justify="left")
        self.lbl_cmp.grid(row=2, column=0, columnspan=2, sticky="w", padx=4, pady=2)
        tf = ttk.Frame(f)
        tf.grid(row=3, column=0, columnspan=2, sticky="nsew")
        cols = ("tbl", "aws", "loc", "diff", "ac", "lc", "st")
        self.tree_cmp = ttk.Treeview(tf, columns=cols, show="headings", height=9)
        for c, t, w, a in (("tbl", "ตาราง", 280, "w"), ("aws", "แถว AWS", 90, "e"), ("loc", "แถวเครื่อง", 90, "e"),
                           ("diff", "ผลต่าง", 80, "e"), ("ac", "คอลัมน์ AWS", 85, "e"),
                           ("lc", "คอลัมน์เครื่อง", 95, "e"), ("st", "สถานะ", 150, "w")):
            self.tree_cmp.heading(c, text=t)
            self.tree_cmp.column(c, width=w, anchor=a)
        self.tree_cmp.tag_configure("diff", background="#ffd9d9")
        self.tree_cmp.tag_configure("only", background="#ffedb8")
        self.cmp_env_changed()
        sb = ttk.Scrollbar(tf, command=self.tree_cmp.yview)
        self.tree_cmp.configure(yscrollcommand=sb.set)
        self.tree_cmp.pack(side="left", fill="both", expand=True)
        sb.pack(side="right", fill="y")
        ttk.Label(f, text="* AWS มีการใช้งานจริงอยู่ ตัวเลขอาจต่างจากเครื่องได้ถ้าข้อมูลเปลี่ยนหลัง backup  |  "
                          "การนับแถวจริงอาจใช้เวลานานถ้าตารางใหญ่",
                  foreground="#555", wraplength=820, justify="left").grid(row=4, column=0, columnspan=2,
                                                                          sticky="w", padx=4, pady=2)

    def cmp_env_changed(self):
        """Point the compare fields at the chosen environment and drop the other one's result."""
        p = self.v["cmp_env"].get()
        env = ENVS[p]
        for key, entry in self.cmp_entries.items():
            entry.configure(textvariable=self.v[f"{p}_{key}"])
        self.lbl_cmp_env.configure(text=f"AWS {env['name']}", bg=env["color"])
        if hasattr(self, "tree_cmp"):
            self.tree_cmp.heading("aws", text=f"แถว {env['name']}")
            self.tree_cmp.heading("ac", text=f"คอลัมน์ {env['name']}")
            self.cmp_rows, self.cmp_name = [], env["name"]
            self.render_compare()
            self.lbl_cmp.configure(text=f"ยังไม่ได้เทียบกับ {env['name']} — เทียบตาราง จำนวนคอลัมน์ "
                                        "และจำนวนแถว (นับจริง)", foreground="#555")

    # ---- latest backup
    def refresh_latest(self):
        if self.v["auto_latest"].get():
            folders = [HOME] + known_folders()
            folders += [os.path.dirname(self.v[p + "_out"].get()) for p in ENVS]
            self.v["dump"].set(latest_dump(folders))
        self.show_dump_info()

    def show_dump_info(self):
        path = self.v["dump"].get()
        text = dump_info(path) if path else ""
        if not text:
            text = "ยังไม่พบไฟล์ Backup — Backup ก่อน หรือกด 'เลือก...'"
        self.lbl_dump.configure(text=text, foreground="#c62828" if "[SIT]" in text else
                                "#1565c0" if "[DEV]" in text else "#555")

    # ---- pickers
    def pick_dump(self):
        p = filedialog.askopenfilename(title="เลือกไฟล์ dump",
                                       filetypes=[("pg_dump custom", "*.dump *.backup"), ("All", "*.*")])
        if p:
            self.v["auto_latest"].set(False)     # a file chosen by hand stays chosen
            self.v["dump"].set(p)

    def pick_bin(self):
        p = filedialog.askdirectory(title="เลือกโฟลเดอร์ bin ของ PostgreSQL")
        if p:
            self.v["bin"].set(p)

    def pick_out(self, p):
        plain = self.v[p + "_fmt"].get() == "plain"
        path = filedialog.asksaveasfilename(
            title=f"บันทึกไฟล์ backup {ENVS[p]['name']}", defaultextension=".sql" if plain else ".dump",
            initialfile=os.path.basename(self.v[p + "_out"].get()),
            filetypes=[("SQL", "*.sql")] if plain else [("pg_dump custom", "*.dump")])
        if path:
            self.v[p + "_out"].set(path)

    def fix_ext(self, p):
        root, ext = os.path.splitext(self.v[p + "_out"].get())
        if ext.lower() in (".dump", ".sql"):
            self.v[p + "_out"].set(root + (".sql" if self.v[p + "_fmt"].get() == "plain" else ".dump"))

    # ================= VPN indicator =================
    def vpn_loop(self):
        if not self.busy:
            for p in ENVS:
                self.vpn_check(p)
        self.after(20000, self.vpn_loop)

    def vpn_check(self, p):
        if p in self.vpn_checking:
            return
        host, port = self.v[p + "_host"].get().strip(), self.v[p + "_port"].get().strip() or "5432"
        if not host or not port.isdigit():
            return
        if host.lower() in LOCAL_HOSTS:
            self.lbl_vpn[p].configure(text="Host เป็นเครื่องนี้ ไม่ต้องใช้ VPN", foreground="#555")
            return
        self.vpn_checking.add(p)
        self.lbl_vpn[p].configure(text="กำลังตรวจสอบ VPN ...", foreground="#555")

        def work():
            ok, kind, _ = tcp_check(host, port, timeout=4)
            self.q.put(("vpn", (p, ok, kind, host, port)))

        threading.Thread(target=work, daemon=True).start()

    # ================= PostgreSQL detect / install =================
    def detect(self):
        b = find_bin()
        if b:
            self.v["bin"].set(b)
            try:
                ver = subprocess.run([os.path.join(b, "pg_restore.exe"), "--version"], capture_output=True,
                                     text=True, creationflags=NO_WINDOW, timeout=15).stdout.strip()
            except Exception:
                ver = "pg_restore"
            self.local_ver = parse_ver(ver.split(")")[-1])[1]
            self.lbl_pg.configure(text=f"พบ PostgreSQL ในเครื่องแล้ว: {ver}\n{b}", foreground="#0a7a2f")
            self.btn_install.configure(state="disabled", text="ติดตั้งแล้ว")
        else:
            self.lbl_pg.configure(
                text="ไม่พบ PostgreSQL ในเครื่องนี้ — กดปุ่มทางขวาเพื่อดาวน์โหลดและติดตั้ง",
                foreground="#b00020")
            self.btn_install.configure(state="normal", text="ดาวน์โหลดและติดตั้ง PostgreSQL 17")

    def install(self):
        if self.busy:
            return
        pw = simpledialog.askstring("ตั้งรหัสผ่าน postgres",
                                    "ตั้งรหัสผ่านของ user 'postgres' ที่จะติดตั้งใหม่\n"
                                    "(≥ 6 ตัว ใช้ตัวอักษร ตัวเลข และ _ @ # ! . - เท่านั้น):",
                                    show="*", initialvalue=self.v["adminpw"].get(), parent=self)
        if not pw:
            return
        if not re.fullmatch(r"[A-Za-z0-9_@#!.\-]{6,}", pw):
            messagebox.showwarning("รหัสผ่านไม่ถูกรูปแบบ",
                                   "ใช้ตัวอักษร ตัวเลข และ _ @ # ! . - อย่างน้อย 6 ตัว\nห้ามมีช่องว่างหรือเครื่องหมายคำพูด")
            return
        self.v["adminpw"].set(pw)
        wg = shutil.which("winget")
        if not wg:
            if messagebox.askyesno("ไม่พบ winget",
                                   "เครื่องนี้ไม่มี winget\nเปิดหน้าดาวน์โหลด PostgreSQL ในเบราว์เซอร์แทนหรือไม่?"):
                webbrowser.open("https://www.enterprisedb.com/downloads/postgres-postgresql-downloads")
            return
        if not messagebox.askyesno(
                "ยืนยันการติดตั้ง",
                "จะดาวน์โหลด PostgreSQL 17 (ประมาณ 400 MB) และติดตั้งในเครื่องนี้\n"
                "จะมีหน้าต่างขอสิทธิ์ผู้ดูแล (UAC) ให้กด 'ใช่'\nดำเนินการต่อ?"):
            return
        self.log.delete("1.0", "end")
        self.set_busy(True, "กำลังติดตั้ง PostgreSQL ...")
        threading.Thread(target=self.install_worker, args=(wg, pw), daemon=True).start()

    def install_worker(self, wg, pw):
        units = {"KB": 1 / 1024, "MB": 1, "GB": 1024}
        state = {"installing": False, "has_pct": False}
        stop = threading.Event()
        t0 = time.time()

        def ticker():
            """Every second: show elapsed time, and while installing whether the installer is alive."""
            n, proc = 0, ""
            while not stop.wait(1.0):
                el = fmt_elapsed(time.time() - t0)
                if state["installing"]:
                    if n % 5 == 0:
                        proc = installer_process()
                        if stop.is_set():
                            break
                        self.q.put(("status",
                                    f"✔ ตัวติดตั้งยังทำงานอยู่: {proc}" if proc else
                                    "ยังไม่พบ process ตัวติดตั้ง — ดู taskbar ว่ามีหน้าต่างขอสิทธิ์ (UAC) รอให้กด 'ใช่' หรือไม่"))
                    n += 1
                    self.pulse(f"กำลังติดตั้ง ...  เวลาผ่านไป {el}")
                elif not state["has_pct"]:
                    self.pulse(f"กำลังดาวน์โหลด ...  เวลาผ่านไป {el}")

        try:
            self.say("เริ่มดาวน์โหลดและติดตั้ง PostgreSQL 17 ผ่าน winget ... (อาจใช้เวลาหลายนาที)")
            self.pulse("เริ่มดาวน์โหลด ...")
            threading.Thread(target=ticker, daemon=True).start()
            args = [wg, "install", "--id", "PostgreSQL.PostgreSQL.17", "-e",
                    "--accept-package-agreements", "--accept-source-agreements",
                    "--override", f"--mode unattended --unattendedmodeui none --superpassword {pw} --serverport 5432"]
            p = subprocess.Popen(args, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                 encoding="utf-8", errors="replace", creationflags=NO_WINDOW)
            tail = []
            for line in p.stdout:
                s = line.strip()
                if not s or set(s) <= set("-\\|/ "):
                    continue
                m = re.search(r"([\d.]+)\s*(KB|MB|GB)\s*/\s*([\d.]+)\s*(KB|MB|GB)", s)
                if m:
                    done = float(m.group(1)) * units[m.group(2)]
                    total = float(m.group(3)) * units[m.group(4)] or 1
                    frac = min(done / total, 1.0)
                    state["has_pct"] = True
                    self.prog(100 * frac, f"ดาวน์โหลด {int(100 * frac)}%  "
                                          f"({m.group(1)} {m.group(2)} / {m.group(3)} {m.group(4)})")
                    if frac >= 1:
                        state["installing"] = True
                    continue
                if "█" in s or "▒" in s:
                    continue
                if "Starting package install" in s:
                    state["installing"] = True
                tail.append(s)
                self.say(s)
            p.wait()
            stop.set()
            self.say(f"ใช้เวลาทั้งหมด {fmt_elapsed(time.time() - t0)}")
            self.q.put(("status", ""))
            self.q.put(("detect", None))
            if p.returncode == 0 and find_bin():
                self.prog(100, "100%  ติดตั้งเสร็จ")
                self.q.put(("done", "ติดตั้ง PostgreSQL เสร็จแล้ว\nUser: postgres / รหัสผ่านที่เพิ่งตั้ง\n"
                                    "(ถ้าทดสอบการเชื่อมต่อไม่ผ่าน รอสักครู่ให้ service เริ่มทำงาน)"))
            else:
                self.q.put(("error", f"ติดตั้งไม่สำเร็จ (exit code {p.returncode})\n"
                                     "ถ้ากดปฏิเสธหน้าต่าง UAC ให้ลองใหม่\n\n" + "\n".join(tail[-6:])))
        except Exception as e:  # noqa
            self.q.put(("error", f"เกิดข้อผิดพลาด: {e}"))
        finally:
            stop.set()

    # ================= shared helpers =================
    def say(self, text):
        self.q.put(("log", text))

    def prog(self, pct, label=None):
        self.q.put(("prog", (pct, label)))

    def pulse(self, label):
        self.q.put(("prog", (None, label)))     # None = no percentage, animate instead

    def pump(self):
        logs, prog = [], None
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    logs.append(val)
                elif kind == "prog":
                    prog = val
                elif kind == "status":
                    self.lbl_dl.configure(text=val)
                elif kind == "detect":
                    self.detect()
                elif kind == "vpn":
                    p, ok, kd, hh, pp = val
                    self.vpn_checking.discard(p)
                    if ok:
                        self.lbl_vpn[p].configure(text=f"✔ เข้าถึง {hh}:{pp} ได้ (VPN ต่ออยู่)", foreground="#0a7a2f")
                    else:
                        self.lbl_vpn[p].configure(
                            text=f"✖ ยังไม่ได้ต่อ VPN หรือเข้า {hh}:{pp} ไม่ได้ — เปิด OpenVPN แล้วกด Connect",
                            foreground="#b00020")
                elif kind == "verinfo":
                    which, text, color = val
                    (self.lbl_ver_r if which == "r" else self.lbl_ver[which]).configure(text=text, foreground=color)
                elif kind == "setvar":
                    self.v[val[0]].set(val[1])
                elif kind == "latest":
                    self.refresh_latest()
                elif kind == "dblist":
                    self.tree_db.delete(*self.tree_db.get_children())
                    for r in val:
                        self.tree_db.insert("", "end", values=r)
                elif kind == "cmp":
                    self.cmp_rows, summary = val
                    self.lbl_cmp.configure(text=summary[0], foreground=summary[1])
                    self.render_compare()
                elif kind == "done":
                    self.set_busy(False)
                    self.lbl_dl.configure(text="")
                    self.bar.set(100, "100%  เสร็จแล้ว")
                    self.lbl_run.configure(text="เสร็จแล้ว")
                    if val:
                        messagebox.showinfo("เสร็จแล้ว", val)
                elif kind == "error":
                    self.set_busy(False)
                    self.lbl_dl.configure(text="")
                    self.bar.set(self.bar.pct, f"{int(self.bar.pct)}%  ผิดพลาด")
                    self.lbl_run.configure(text="ผิดพลาด")
                    messagebox.showerror("ผิดพลาด", val)
        except queue.Empty:
            pass
        if logs:
            self.log.insert("end", "\n".join(logs) + "\n")
            lines = int(self.log.index("end-1c").split(".")[0])
            if lines > 4000:
                self.log.delete("1.0", f"{lines - 3000}.0")
            self.log.see("end")
        if prog is not None and self.busy:
            if prog[0] is None and prog[1] is not None:
                self.bar.pulse(prog[1])
            elif prog[0] is not None:
                self.bar.set(prog[0], prog[1])
        self.after(100, self.pump)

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

    # ================= BACKUP =================
    def wrong_env(self, p, host):
        """Error text if the host name clearly belongs to the other environment, else None."""
        name = ENVS[p]["name"]
        other = [e["name"] for k, e in ENVS.items() if k != p]
        if any(re.search(rf"[-.]{o}[-.]", host, re.IGNORECASE) for o in other):
            return (f"เลือก {name} อยู่ แต่ Host เป็นของ {'/'.join(other)}\n\n{host}\n\n"
                    "ตรวจ Host หรือเลือกให้ตรงกัน")
        return None

    def start_backup(self, do_backup, p="b"):
        """p: which backup tab (key of ENVS). The worker always reads the b_* names."""
        if self.busy:
            return
        name = ENVS[p]["name"]
        allv = {k: v.get() for k, v in self.v.items()}
        c = dict(allv)
        for k, v in allv.items():
            if k.startswith(p + "_"):
                c["b_" + k[len(p) + 1:]] = v
        c["env"], c["p"] = name, p
        err = self.check_bin(("psql.exe", "pg_dump.exe"))
        if not err:
            if not c["b_host"].strip():
                err = f"กรอก Host ของ {name}"
            elif self.wrong_env(p, c["b_host"].strip()):
                err = self.wrong_env(p, c["b_host"].strip())
            elif not c["b_port"].strip().isdigit():
                err = "Port ต้องเป็นตัวเลข"
            elif not c["b_user"].strip() or not c["b_db"].strip():
                err = "กรอก User และ Database"
            elif not c["b_pw"]:
                err = f"กรอก Password ของ {name}"
            elif do_backup:
                out_dir = os.path.dirname(os.path.abspath(c["b_out"]))
                if not c["b_out"].strip() or not os.path.isdir(out_dir):
                    err = "โฟลเดอร์ปลายทางของไฟล์ไม่มีอยู่"
        if err:
            messagebox.showwarning(f"ตรวจสอบข้อมูล ({name})", err)
            return
        if do_backup:
            if not self.confirm_backup(c, p):
                return
            if os.path.exists(c["b_out"]) and not messagebox.askyesno(
                    "ไฟล์มีอยู่แล้ว", f"{c['b_out']}\nมีอยู่แล้ว เขียนทับหรือไม่?"):
                return
        self.log.delete("1.0", "end")
        self.set_busy(True, f"กำลัง Backup {name} ..." if do_backup else f"กำลังทดสอบ {name} ...")
        self.say(f"=== {name} ===")
        threading.Thread(target=self.backup_worker, args=(c, do_backup), daemon=True).start()

    def confirm_backup(self, c, p):
        """Modal 'are you sure this is the right server' window. Cancel is the default."""
        env = ENVS[p]
        win = tk.Toplevel(self)
        win.title(f"ยืนยัน Backup {env['name']}")
        win.resizable(False, False)
        win.transient(self)
        answer = tk.BooleanVar(value=False)
        tk.Label(win, text=f"คุณยืนยันที่จะ Backup {env['name']} ใช่หรือไม่?", bg=env["color"], fg="white",
                 font=("Segoe UI", 16, "bold"), padx=24, pady=16).pack(fill="x")
        body = ttk.Frame(win, padding=16)
        body.pack(fill="both")
        for i, (label, value) in enumerate((("ระบบ", env["name"]), ("Host", c["b_host"].strip()),
                                            ("Database", c["b_db"].strip()), ("User", c["b_user"].strip()),
                                            ("บันทึกไปที่", c["b_out"]))):
            ttk.Label(body, text=label, font=("Segoe UI", 9, "bold")).grid(row=i, column=0, sticky="nw", padx=(0, 12), pady=2)
            ttk.Label(body, text=value, wraplength=600, justify="left").grid(row=i, column=1, sticky="w", pady=2)
        ttk.Label(body, text="(อ่านข้อมูลอย่างเดียว ไม่แก้ข้อมูลต้นทาง)", foreground="#555").grid(
            row=5, column=0, columnspan=2, sticky="w", pady=(10, 0))
        bb = ttk.Frame(win, padding=(16, 0, 16, 16))
        bb.pack(fill="x")

        def close(ok):
            answer.set(ok)
            win.destroy()

        cancel = ttk.Button(bb, text="ยกเลิก", command=lambda: close(False))
        cancel.pack(side="right", padx=4)
        yes = ttk.Button(bb, text=f"ใช่, Backup {env['name']}", command=lambda: close(True))
        yes.pack(side="right", padx=4)
        win.bind("<Escape>", lambda e: close(False))
        cancel.bind("<Return>", lambda e: close(False))     # Enter only acts on the focused button
        yes.bind("<Return>", lambda e: close(True))
        win.update_idletasks()
        x = self.winfo_rootx() + (self.winfo_width() - win.winfo_reqwidth()) // 2
        win.geometry(f"+{max(x, 0)}+{max(self.winfo_rooty() + 80, 0)}")
        win.grab_set()
        cancel.focus_set()
        self.wait_window(win)
        return answer.get()

    def backup_worker(self, c, do_backup):
        try:
            b = c["bin"].strip()
            psql, pgd = os.path.join(b, "psql.exe"), os.path.join(b, "pg_dump.exe")
            h, port, user, db = c["b_host"].strip(), c["b_port"].strip(), c["b_user"].strip(), c["b_db"].strip()
            env = {"PGPASSWORD": c["b_pw"], "PGSSLMODE": c["b_ssl"]}
            base = [psql, "-h", h, "-p", port, "-U", user, "-d", db, "-w", "-v", "ON_ERROR_STOP=1", "-tAc"]

            # --- 0) VPN / network reachability (fail fast instead of waiting for a long timeout) ---
            self.prog(1, "ตรวจ VPN ...")
            if h.lower() not in LOCAL_HOSTS:
                self.say(f"[0] ตรวจการเข้าถึง {h}:{port} (VPN) ...")
                ok, kind, detail = tcp_check(h, port, timeout=6)
                self.q.put(("vpn", (c["p"], ok, kind, h, port)))
                if not ok:
                    self.q.put(("error", vpn_message(h, port, kind)))
                    return
                self.say("    OK: เข้าถึง server ได้")
            self.prog(3, "เชื่อมต่อ ...")

            # --- 1) connect + versions ---
            self.say(f"[1] เชื่อมต่อ {h} / {db} ...")
            rc, out = self.run(base + ["select current_setting('server_version') || '|' || "
                                       "current_setting('server_version_num')"], env)
            if rc != 0:
                hint = ""
                if "timeout" in out.lower() or "could not connect" in out.lower():
                    hint = "\n\nตรวจว่าต่อ VPN อยู่ และ Host ถูกต้อง"
                elif "password" in out.lower():
                    hint = "\n\nรหัสผ่านอาจผิดหรือถูกหมุนแล้ว (ดึงใหม่จาก Secrets Manager)"
                elif "no encryption" in out.lower() or "pg_hba" in out.lower():
                    hint = "\n\nลองตั้ง SSL mode เป็น require"
                self.q.put(("error", "เชื่อมต่อไม่ได้\n\n" + out.strip()[-350:] + hint))
                return
            sver_text, _, snum = out.strip().partition("|")
            server_major, server_ver = parse_ver(sver_text)
            rc, vout = self.run([pgd, "--version"], {})
            client_major, client_ver = parse_ver(vout.split(")")[-1])
            rc, size = self.run(base + ["select pg_size_pretty(pg_database_size(current_database()))"], env)
            rc, tot = self.run(base + ["select count(*) from pg_class c join pg_namespace n on n.oid=c.relnamespace "
                                       "where c.relkind='r' and n.nspname not in ('pg_catalog','information_schema')"], env)
            total_tables = int(tot.strip()) if rc == 0 and tot.strip().isdigit() else 0
            self.prog(6, "ตรวจ Version ...")

            local_major, local_ver = parse_ver(self.local_ver)
            ready = ""
            isr = os.path.join(b, "pg_isready.exe")
            if os.path.isfile(isr):
                r2, o2 = self.run([isr, "-h", "localhost", "-p", "5432"], {})
                ready = "ทำงานอยู่" if r2 == 0 else "ยังไม่ทำงาน/ไม่ตอบสนอง"

            lines = [f"• AWS server: PostgreSQL {server_ver}   (ขนาด database {size.strip()}, {total_tables} ตาราง)"]
            level = "ok"
            if client_major < server_major:
                lines.append(f"• pg_dump ในเครื่อง: {client_ver}   ✖ เก่ากว่า server ใช้ backup ไม่ได้ "
                             f"(ต้องติดตั้ง PostgreSQL {server_major} ขึ้นไป)")
                level = "error"
            else:
                lines.append(f"• pg_dump ในเครื่อง: {client_ver}   ✔ ใช้ backup ได้")
            if local_major:
                if local_major < server_major:
                    lines.append(f"• PostgreSQL ในเครื่อง (ปลายทาง restore): {local_ver}   ⚠ เก่ากว่า AWS "
                                 f"restore ลงเครื่องอาจ error")
                    level = level if level == "error" else "warn"
                else:
                    lines.append(f"• PostgreSQL ในเครื่อง (ปลายทาง restore): {local_ver}   ✔ รับไฟล์จาก AWS ได้"
                                 + (f"  [{ready}]" if ready else ""))
                if ready and ready != "ทำงานอยู่" and level == "ok":
                    level = "warn"
            color = {"ok": "#0a7a2f", "warn": "#b36b00", "error": "#b00020"}[level]
            self.q.put(("verinfo", (c["p"], "\n".join(lines), color)))
            for ln in lines:
                self.say("    " + ln)
            if client_major < server_major:
                self.q.put(("error", f"pg_dump ({client_ver}) เก่ากว่า server ({server_ver})\n"
                                     f"ต้องติดตั้ง PostgreSQL {server_major} ขึ้นไป (ปุ่มติดตั้งด้านบน)"))
                return
            if not do_backup:
                extra = "\n\n⚠ " + lines[-1][2:] if level == "warn" else ""
                self.prog(100, "100%")
                self.q.put(("done", f"เชื่อมต่อ {c['env']} สำเร็จ (VPN OK)\nAWS: PostgreSQL {server_ver} / ขนาด {size.strip()}\n"
                                    f"pg_dump: {client_ver} — ใช้ได้" + extra))
                return

            out_file = os.path.abspath(c["b_out"])
            args = [pgd, "-h", h, "-p", port, "-U", user, "-d", db,
                    "-Fc" if c["b_fmt"] == "custom" else "-Fp", "-v", "-f", out_file]
            if c["b_noown"]:
                args += ["--no-owner", "--no-acl"]
            if c["b_schema"]:
                args += ["-s"]

            self.say("[2] pg_dump ... (อาจใช้เวลา อย่าปิดโปรแกรมและให้ VPN ต่ออยู่)")
            self.prog(8, "เริ่ม dump ...")
            state = {"n": 0, "size": 0}
            stop = threading.Event()

            def watch():
                while not stop.wait(1.0):
                    if os.path.exists(out_file):
                        state["size"] = os.path.getsize(out_file)
                        self.q.put(("status", f"ขนาดไฟล์ตอนนี้: {human(state['size'])}"))

            threading.Thread(target=watch, daemon=True).start()

            def upd():
                if c["b_schema"] or not total_tables:
                    pct = min(90, 8 + state["n"] * 0.05)
                    self.prog(pct, f"{int(pct)}%  (อ่านโครงสร้าง ...)")
                else:
                    pct = 8 + 87 * min(state["n"] / total_tables, 1.0)
                    self.prog(pct, f"{int(pct)}%  ({state['n']}/{total_tables} ตาราง  •  {human(state['size'])})")

            upd_t = Throttle(upd)

            def on_line(line):
                if "dumping contents of table" in line:
                    state["n"] += 1
                    upd_t()

            rc, o = self.run(args, env, stream=True, on_line=on_line)
            stop.set()
            if rc != 0:
                try:
                    if os.path.exists(out_file):
                        os.remove(out_file)
                except OSError:
                    pass
                self.q.put(("error", f"pg_dump ล้มเหลว (exit code {rc}) ลบไฟล์ที่ไม่สมบูรณ์แล้ว\n\n" + o.strip()[-400:]))
                return

            remember_folder(os.path.dirname(out_file))
            self.say("[3] คำนวณ SHA-256 ...")
            size_b = os.path.getsize(out_file)
            h256, read = hashlib.sha256(), 0
            with open(out_file, "rb") as fh:
                for chunk in iter(lambda: fh.read(1 << 20), b""):
                    h256.update(chunk)
                    read += len(chunk)
                    self.prog(95 + 5 * read / max(size_b, 1), f"{int(95 + 5 * read / max(size_b, 1))}%  (ตรวจไฟล์ ...)")
            self.say(f"    ไฟล์: {out_file}\n    ขนาด: {size_b:,} ไบต์ ({human(size_b)})\n    SHA-256: {h256.hexdigest().upper()}")
            if c["b_fmt"] == "custom":
                self.q.put(("latest", None))
            self.prog(100, "100%")
            self.q.put(("status", ""))
            self.q.put(("done", f"Backup {c['env']} สำเร็จ\n\n{out_file}\nขนาด {human(size_b)}\n"
                                f"SHA-256 อยู่ใน log ด้านล่าง"
                                + ("\n\n(แท็บ Restore จะดึงไฟล์ล่าสุดนี้ให้)" if c["b_fmt"] == "custom" else "")))
        except Exception as e:  # noqa
            self.q.put(("error", f"เกิดข้อผิดพลาด: {e}"))

    # ================= RESTORE =================
    def start_restore(self, do_restore):
        if self.busy:
            return
        if do_restore:
            self.refresh_latest()
        c = {k: v.get() for k, v in self.v.items()}
        err = self.validate_restore(c, do_restore)
        if err:
            messagebox.showwarning("ตรวจสอบข้อมูล", err)
            return
        if do_restore:
            warn = (f"\n\n⚠ database '{c['db']}' เดิมในเครื่อง (ถ้ามี) จะถูกลบแล้วสร้างใหม่" if c["drop"] else "")
            if not messagebox.askyesno(
                    f"ยืนยัน Restore ({dump_env(c['dump'])})",
                    f"Restore ไฟล์นี้ลงเครื่องนี้ใช่หรือไม่?\n\n{os.path.basename(c['dump'])}\n{dump_info(c['dump'])}\n"
                    f"โฟลเดอร์: {os.path.dirname(c['dump'])}\n\nลง database: {c['db']}{warn}"):
                return
        self.log.delete("1.0", "end")
        self.set_busy(True, "กำลัง Restore ..." if do_restore else "กำลังทดสอบ ...")
        threading.Thread(target=self.restore_worker, args=(c, do_restore), daemon=True).start()

    def validate_restore(self, c, do_restore):
        if c["host"].strip().lower() not in LOCAL_HOSTS:
            return "Restore ใช้ได้กับเครื่องนี้เท่านั้น (localhost / 127.0.0.1)\nเพื่อกันการเขียนทับ server จริง เช่น AWS"
        if not c["port"].strip().isdigit():
            return "Port ต้องเป็นตัวเลข"
        if not c["adminpw"]:
            return "กรอก Admin password (รหัสของ postgres ในเครื่อง)"
        e = self.check_bin(("psql.exe", "pg_restore.exe"))
        if e:
            return e
        if do_restore:
            if not os.path.isfile(c["dump"]):
                return "ไม่พบไฟล์ dump"
            if not IDENT.match(c["user"]) or not IDENT.match(c["db"]):
                return "ชื่อ user/database ใช้ได้เฉพาะ A-Z a-z 0-9 _ และต้องไม่ขึ้นต้นด้วยตัวเลข"
            if not c["userpw"]:
                return "กรอก Password ใหม่"
            if not c["jobs"].isdigit() or int(c["jobs"]) < 1:
                return "จำนวน jobs ต้องเป็นตัวเลขตั้งแต่ 1"
        return None

    def restore_worker(self, c, do_restore):
        try:
            b = c["bin"].strip()
            psql = os.path.join(b, "psql.exe")
            pgr = os.path.join(b, "pg_restore.exe")
            h, port = c["host"].strip(), c["port"].strip()

            def adm(sql):
                return self.run([psql, "-h", h, "-p", port, "-U", c["admin"], "-d", "postgres",
                                 "-w", "-v", "ON_ERROR_STOP=1", "-tAc", sql], {"PGPASSWORD": c["adminpw"]})

            self.prog(2, "ทดสอบการเชื่อมต่อ ...")
            self.say("[1] ทดสอบการเชื่อมต่อ ...")
            rc, out = adm("select version()")
            if rc != 0:
                self.q.put(("error", "เชื่อมต่อไม่ได้ ตรวจรหัสผ่าน / service ทำงานอยู่หรือไม่\n\n" + out[-400:]))
                return
            self.say("    OK: " + out.strip())

            # --- version check: dump file vs pg_restore vs local server ---
            rc, o = adm("select current_setting('server_version')")
            srv_major, srv_ver = parse_ver(o if rc == 0 else "")
            rr, ro = self.run([pgr, "--version"], {})
            cli_major, cli_ver = parse_ver(ro.split(")")[-1])
            lines = [f"• PostgreSQL ในเครื่อง (ปลายทาง): {srv_ver or '?'}   |   pg_restore: {cli_ver or '?'}"]
            level = "ok"
            n_entries = 0
            if os.path.isfile(c["dump"]):
                self.prog(4, "ตรวจไฟล์ dump ...")
                rc, lo = self.run([pgr, "--list", c["dump"]], {})
                if rc != 0:
                    self.q.put(("verinfo", ("r", "✖ ไฟล์นี้ไม่ใช่ custom dump ที่ pg_restore อ่านได้", "#b00020")))
                    self.q.put(("error", "อ่านไฟล์ dump ไม่ได้ ต้องเป็นไฟล์ Custom (.dump) ที่สร้างด้วย pg_dump -Fc\n\n"
                                         + lo.strip()[-300:]))
                    return
                n_entries = sum(1 for l in lo.splitlines() if l.strip() and not l.startswith(";"))
                from_m = re.search(r"Dumped from database version:\s*(\S+)", lo)
                by_m = re.search(r"Dumped by pg_dump version:\s*(\S+)", lo)
                from_major, from_ver = parse_ver(from_m.group(1) if from_m else "")
                by_major, by_ver = parse_ver(by_m.group(1) if by_m else "")
                lines.append(f"• ไฟล์ dump: สร้างจาก server {from_ver or '?'} ด้วย pg_dump {by_ver or '?'}"
                             f"   ({n_entries:,} รายการ)")
                if by_major and cli_major and cli_major < by_major:
                    lines.append(f"• ✖ pg_restore ({cli_ver}) เก่ากว่า pg_dump ที่สร้างไฟล์ ({by_ver}) อ่านไฟล์ไม่ได้")
                    level = "error"
                elif from_major and srv_major and srv_major < from_major:
                    lines.append(f"• ⚠ PostgreSQL ในเครื่อง ({srv_ver}) เก่ากว่า server ต้นทาง ({from_ver}) "
                                 "อาจมี error บางรายการตอน restore")
                    level = "warn"
                else:
                    lines.append("• ✔ Version เข้ากันได้")
            color = {"ok": "#0a7a2f", "warn": "#b36b00", "error": "#b00020"}[level]
            self.q.put(("verinfo", ("r", "\n".join(lines), color)))
            for ln in lines:
                self.say("    " + ln)
            if level == "error":
                self.q.put(("error", "\n".join(lines) + "\n\nติดตั้ง PostgreSQL เวอร์ชันที่ใหม่กว่า/เท่ากับต้นทาง (ปุ่มติดตั้งด้านบน)"))
                return

            if not do_restore:
                self.prog(100, "100%")
                self.q.put(("done", "เชื่อมต่อสำเร็จ\n\n" + "\n".join(lines)))
                return

            user, db = c["user"], c["db"]
            pw_sql = c["userpw"].replace("'", "''")

            self.prog(5, "สร้าง user ...")
            self.say(f"[2] สร้าง/ตั้งค่า user {user} ...")
            rc, out = adm(f"select 1 from pg_roles where rolname='{user}'")
            verb = "alter" if out.strip() == "1" else "create"
            rc, out = adm(f"{verb} role {user} with login superuser password '{pw_sql}'")
            if rc != 0:
                self.q.put(("error", "สร้าง user ไม่สำเร็จ\n\n" + out[-400:]))
                return
            self.say(f"    {verb} role OK")

            self.prog(7, "เตรียม database ...")
            self.say(f"[3] เตรียม database {db} ...")
            rc, out = adm(f"select 1 from pg_database where datname='{db}'")
            exists = out.strip() == "1"
            if exists and c["drop"]:
                adm(f"select pg_terminate_backend(pid) from pg_stat_activity where datname='{db}' and pid<>pg_backend_pid()")
                rc, out = adm(f'drop database "{db}"')
                if rc != 0:
                    self.q.put(("error", "ลบ database เดิมไม่สำเร็จ\n\n" + out[-400:]))
                    return
                exists = False
                self.say("    ลบ database เดิมแล้ว")
            if not exists:
                rc, out = adm(f'create database "{db}" owner {user}')
                if rc != 0:
                    self.q.put(("error", "สร้าง database ไม่สำเร็จ\n\n" + out[-400:]))
                    return
                self.say("    สร้าง database แล้ว")
            else:
                self.say("    database มีอยู่แล้ว จะ restore ทับ (อาจมี error ซ้ำ)")

            self.say("[4] pg_restore (อาจใช้เวลา) ...")
            self.prog(10, "เริ่ม restore ...")
            state = {"n": 0}

            def upd():
                if n_entries:
                    pct = 10 + 87 * min(state["n"] / n_entries, 1.0)
                    self.prog(pct, f"{int(pct)}%  ({min(state['n'], n_entries):,}/{n_entries:,} รายการ)")
                else:
                    self.prog(min(90, 10 + state["n"] * 0.01), None)

            upd_t = Throttle(upd)

            def on_line(line):
                if line.startswith("pg_restore: processing item") or line.startswith("pg_restore: finished item"):
                    state["n"] += 1
                    upd_t()

            rc, out = self.run([pgr, "-h", h, "-p", port, "-U", user, "-d", db, "--no-owner", "--no-acl",
                                "-j", c["jobs"], "-v", c["dump"]], {"PGPASSWORD": c["userpw"]},
                               stream=True, on_line=on_line)
            errs = [l for l in out.splitlines() if "error:" in l.lower()]
            self.say(f"    pg_restore exit code = {rc}, จำนวนบรรทัด error = {len(errs)}")

            self.prog(98, "ตรวจผล ...")
            self.say("[5] ตรวจผล ...")
            rc2, out2 = self.run([psql, "-h", h, "-p", port, "-U", user, "-d", db, "-w", "-tAc",
                                  "select count(*) from information_schema.tables "
                                  "where table_schema not in ('pg_catalog','information_schema')"],
                                 {"PGPASSWORD": c["userpw"]})
            tables = out2.strip() if rc2 == 0 else "?"
            self.say(f"    จำนวนตารางที่ restore ได้: {tables}")
            self.prog(100, "100%")
            if rc == 0:
                msg = f"Restore สำเร็จ\nตาราง: {tables}"
            else:
                msg = (f"Restore เสร็จ แต่มี error {len(errs)} รายการ (exit code {rc})\nตาราง: {tables}\n"
                       "ดูรายละเอียดในหน้าต่าง log")
            self.q.put(("done", msg))
        except Exception as e:  # noqa
            self.q.put(("error", f"เกิดข้อผิดพลาด: {e}"))

    # ================= LOCAL DATABASES (list / delete) =================
    def start_local(self, action):
        if self.busy:
            return
        c = {k: v.get() for k, v in self.v.items()}
        if c["host"].strip().lower() not in LOCAL_HOSTS:
            messagebox.showwarning("ตรวจสอบข้อมูล", "แท็บนี้ใช้ได้กับเครื่องนี้เท่านั้น (localhost / 127.0.0.1)")
            return
        if not c["adminpw"]:
            messagebox.showwarning("ตรวจสอบข้อมูล", "กรอก Admin password (รหัสของ user ที่เป็น superuser ในเครื่อง)")
            return
        e = self.check_bin(("psql.exe",))
        if e:
            messagebox.showwarning("ตรวจสอบข้อมูล", e)
            return
        name = ""
        if action == "drop":
            sel = self.tree_db.selection()
            if not sel:
                messagebox.showwarning("เลือก Database", "เลือก database ที่ต้องการลบจากรายการก่อน\n(กด 'โหลดรายการ' ถ้ายังไม่มี)")
                return
            vals = self.tree_db.item(sel[0], "values")
            name = vals[0]
            if name.lower() in PROTECTED_DBS:
                messagebox.showwarning("ลบไม่ได้", f"'{name}' เป็น database ของระบบ ป้องกันไม่ให้ลบ")
                return
            typed = simpledialog.askstring(
                "ยืนยันการลบ (กู้คืนไม่ได้)",
                f"จะลบ database '{name}' (ขนาด {vals[2]}) ออกจากเครื่องนี้ถาวร\n"
                f"การเชื่อมต่อที่ค้างอยู่จะถูกตัด\n\nพิมพ์ชื่อ database เพื่อยืนยัน:", parent=self)
            if typed is None:
                return
            if typed.strip() != name:
                messagebox.showinfo("ยกเลิก", "ชื่อที่พิมพ์ไม่ตรง จึงไม่ได้ลบ")
                return
        self.log.delete("1.0", "end")
        self.set_busy(True, "กำลังลบ database ..." if action == "drop" else "กำลังโหลดรายการ ...")
        threading.Thread(target=self.local_worker, args=(c, action, name), daemon=True).start()

    def local_worker(self, c, action, name):
        try:
            h, port = c["host"].strip(), c["port"].strip() or "5432"

            def adm(sql, sep=None):
                return self.psql(h, port, c["admin"], c["adminpw"], "postgres", sql, sep=sep)

            def list_dbs():
                rc, out = adm("select d.datname, pg_get_userbyid(d.datdba), "
                              "pg_size_pretty(pg_database_size(d.datname)), "
                              "(select count(*) from pg_stat_activity a where a.datname = d.datname) "
                              "from pg_database d where not d.datistemplate order by 1", sep=SEP)
                if rc != 0:
                    return rc, out, []
                rows = [tuple(l.split(SEP)) for l in out.splitlines() if SEP in l]
                return rc, out, rows

            self.prog(10, "เชื่อมต่อ ...")
            if action == "drop":
                self.say(f"[1] ตัดการเชื่อมต่อที่ค้างอยู่ของ '{name}' ...")
                self.prog(30, "ตัดการเชื่อมต่อ ...")
                adm(f"select pg_terminate_backend(pid) from pg_stat_activity "
                    f"where datname = '{name.replace(chr(39), chr(39) * 2)}' and pid <> pg_backend_pid()")
                self.say(f"[2] DROP DATABASE {name} ...")
                self.prog(60, "กำลังลบ ...")
                rc, out = adm(f"drop database {quote_ident(name)}")
                if rc != 0:
                    self.q.put(("error", "ลบไม่สำเร็จ\n\n" + out.strip()[-400:]))
                    return
                self.say("    ลบแล้ว")
            self.prog(85, "โหลดรายการ ...")
            rc, out, rows = list_dbs()
            if rc != 0:
                self.q.put(("error", "เชื่อมต่อไม่ได้ ตรวจรหัสผ่าน / service ทำงานอยู่หรือไม่\n\n" + out.strip()[-400:]))
                return
            self.q.put(("dblist", rows))
            self.say(f"    พบ {len(rows)} database")
            self.prog(100, "100%")
            self.q.put(("done", f"ลบ database '{name}' แล้ว" if action == "drop" else ""))
        except Exception as e:  # noqa
            self.q.put(("error", f"เกิดข้อผิดพลาด: {e}"))

    # ================= COMPARE =================
    def start_compare(self):
        if self.busy:
            return
        c = {k: v.get() for k, v in self.v.items()}
        p = c["cmp_env"]
        name = ENVS[p]["name"]
        for key in ("host", "port", "user", "pw", "db", "ssl"):
            c["b_" + key] = c[f"{p}_{key}"]
        c["env"], c["p"] = name, p
        err = self.check_bin(("psql.exe",))
        if not err:
            if c["host"].strip().lower() not in LOCAL_HOSTS:
                err = "ฝั่งเครื่องนี้ต้องเป็น localhost / 127.0.0.1"
            elif not c["b_host"].strip() or not c["b_user"].strip() or not c["b_db"].strip():
                err = f"กรอก Host / User / Database ของ {name}"
            elif self.wrong_env(p, c["b_host"].strip()):
                err = self.wrong_env(p, c["b_host"].strip())
            elif not c["b_pw"]:
                err = f"กรอก Password ของ {name}"
            elif not c["userpw"] or not c["user"].strip() or not c["db"].strip():
                err = "กรอก User / Password / Database ฝั่งเครื่องนี้"
        if err:
            messagebox.showwarning("ตรวจสอบข้อมูล", err)
            return
        self.log.delete("1.0", "end")
        self.cmp_name = name
        self.say(f"=== เทียบกับ AWS {name} ===")
        self.set_busy(True, f"กำลังเทียบข้อมูลกับ {name} ...")
        threading.Thread(target=self.compare_worker, args=(c,), daemon=True).start()

    def compare_worker(self, c):
        try:
            ah, ap = c["b_host"].strip(), c["b_port"].strip() or "5432"
            lh, lp = c["host"].strip(), c["port"].strip() or "5432"
            self.prog(2, "ตรวจ VPN ...")
            if ah.lower() not in LOCAL_HOSTS:
                self.say(f"[0] ตรวจการเข้าถึง {ah}:{ap} (VPN) ...")
                ok, kind, _ = tcp_check(ah, ap, timeout=6)
                self.q.put(("vpn", (c["p"], ok, kind, ah, ap)))
                if not ok:
                    self.q.put(("error", vpn_message(ah, ap, kind)))
                    return
                self.say("    OK")

            res = {}
            done = {"n": 0}

            def fetch(tag, host, port, user, pw, db, ssl):
                t0 = time.time()
                rc, out = self.psql(host, port, user, pw, db, COMPARE_SQL, ssl=ssl, sep=SEP)
                res[tag] = (rc, out, time.time() - t0)
                done["n"] += 1
                self.prog(10 + 40 * done["n"], f"{10 + 40 * done['n']}%  (ดึงข้อมูล {done['n']}/2 ฝั่งแล้ว)")
                self.say(f"    {tag}: {'OK' if rc == 0 else 'ล้มเหลว'} ({time.time() - t0:.1f} วินาที)")

            self.say("[1] ดึงรายการตารางและนับแถวจริงทั้ง 2 ฝั่ง (พร้อมกัน) ...")
            self.prog(10, "10%  (กำลังนับแถว ...)")
            ta = threading.Thread(target=fetch, args=("AWS", ah, ap, c["b_user"].strip(), c["b_pw"],
                                                      c["b_db"].strip(), c["b_ssl"]))
            tl = threading.Thread(target=fetch, args=("เครื่องนี้", lh, lp, c["user"].strip(), c["userpw"],
                                                      c["db"].strip(), None))
            ta.start()
            tl.start()
            ta.join()
            tl.join()
            for tag in ("AWS", "เครื่องนี้"):
                rc, out, _ = res[tag]
                if rc != 0:
                    self.q.put(("error", f"ดึงข้อมูลฝั่ง {tag} ไม่สำเร็จ\n\n" + out.strip()[-450:]))
                    return

            def parse(out):
                d = {}
                for line in out.splitlines():
                    p = line.split(SEP)
                    if len(p) == 4:
                        d[f"{p[0]}.{p[1]}"] = (int(p[2]), int(p[3] or 0))
                return d

            self.prog(92, "เปรียบเทียบ ...")
            aws, loc = parse(res["AWS"][1]), parse(res["เครื่องนี้"][1])
            rows = []
            for t in sorted(set(aws) | set(loc)):
                a, l = aws.get(t), loc.get(t)
                if a and not l:
                    st, diff = "มีเฉพาะ AWS", None
                elif l and not a:
                    st, diff = "มีเฉพาะเครื่อง", None
                else:
                    diff = l[1] - a[1]
                    if diff != 0:
                        st = "จำนวนแถวต่าง"
                    elif a[0] != l[0]:
                        st = "จำนวนคอลัมน์ต่าง"
                    else:
                        st = "ตรงกัน"
                rows.append({"table": t, "aws": a[1] if a else None, "loc": l[1] if l else None, "diff": diff,
                             "ac": a[0] if a else None, "lc": l[0] if l else None, "st": st})
            n_ok = sum(1 for r in rows if r["st"] == "ตรงกัน")
            n_rows = sum(1 for r in rows if r["st"] == "จำนวนแถวต่าง")
            n_cols = sum(1 for r in rows if r["st"] == "จำนวนคอลัมน์ต่าง")
            n_oa = sum(1 for r in rows if r["st"] == "มีเฉพาะ AWS")
            n_ol = sum(1 for r in rows if r["st"] == "มีเฉพาะเครื่อง")
            tot_a = sum(v[1] for v in aws.values())
            tot_l = sum(v[1] for v in loc.values())
            all_ok = n_ok == len(rows)
            summary = (f"[{c['env']}]  {'✔ ข้อมูลตรงกันทั้งหมด' if all_ok else '⚠ พบความแตกต่าง'}  |  ตาราง AWS {len(aws):,} / "
                       f"เครื่อง {len(loc):,}  |  ตรงกัน {n_ok:,}  แถวต่าง {n_rows:,}  คอลัมน์ต่าง {n_cols:,}  "
                       f"เฉพาะ AWS {n_oa:,}  เฉพาะเครื่อง {n_ol:,}  |  แถวรวม AWS {tot_a:,} / เครื่อง {tot_l:,}",
                       "#0a7a2f" if all_ok else "#b36b00")
            self.say("[2] สรุป: " + summary[0])
            self.q.put(("cmp", (rows, summary)))
            self.prog(100, "100%")
            self.q.put(("done", summary[0].replace("  |  ", "\n")))
        except Exception as e:  # noqa
            self.q.put(("error", f"เกิดข้อผิดพลาด: {e}"))

    def render_compare(self):
        self.tree_cmp.delete(*self.tree_cmp.get_children())
        order = {"จำนวนแถวต่าง": 0, "มีเฉพาะ AWS": 1, "มีเฉพาะเครื่อง": 2, "จำนวนคอลัมน์ต่าง": 3, "ตรงกัน": 4}
        rows = sorted(self.cmp_rows, key=lambda r: (order.get(r["st"], 9), r["table"]))
        only = self.v["only_diff"].get()

        def f(x):
            return "-" if x is None else f"{x:,}"

        for r in rows:
            if only and r["st"] == "ตรงกัน":
                continue
            tag = "" if r["st"] == "ตรงกัน" else ("only" if r["st"].startswith("มีเฉพาะ") else "diff")
            d = "-" if r["diff"] is None else f"{r['diff']:+,}"
            self.tree_cmp.insert("", "end", tags=(tag,), values=(
                r["table"], f(r["aws"]), f(r["loc"]), d, f(r["ac"]), f(r["lc"]), r["st"]))

    def export_csv(self):
        if not self.cmp_rows:
            messagebox.showinfo("ยังไม่มีผล", "กด 'เทียบข้อมูล' ก่อน")
            return
        p = filedialog.asksaveasfilename(
            title="บันทึกผลเทียบ", defaultextension=".csv",
            initialfile=f"compare_{self.cmp_name.lower()}_{datetime.datetime.now():%Y%m%d_%H%M}.csv", filetypes=[("CSV", "*.csv")])
        if not p:
            return
        with open(p, "w", newline="", encoding="utf-8-sig") as fh:
            w = csv.writer(fh)
            env = self.cmp_name.lower()
            w.writerow(["table", f"{env}_rows", "local_rows", "diff", f"{env}_columns", "local_columns", "status"])
            for r in self.cmp_rows:
                w.writerow([r["table"], r["aws"], r["loc"], r["diff"], r["ac"], r["lc"], r["st"]])
        messagebox.showinfo("บันทึกแล้ว", p)


if __name__ == "__main__":
    App().mainloop()
