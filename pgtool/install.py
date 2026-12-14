"""Detect the PostgreSQL client tools and install them with winget."""
import os
import re
import shutil
import subprocess
import threading
import time
import webbrowser
from tkinter import messagebox, simpledialog

from .config import NO_WINDOW
from .util import find_bin, fmt_elapsed, installer_process, parse_ver


class InstallMixin:
    """Top bar of the window."""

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
        self.start_job("กำลังติดตั้ง PostgreSQL ...", self.install_worker, wg, pw)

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
