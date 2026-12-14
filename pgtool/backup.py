"""Backup tabs (DEV and SIT): pg_dump from a remote server. Read-only on the source."""
import hashlib
import os
import threading
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .backups import remember_folder
from .config import ENVS
from .util import Throttle, human, parse_ver


class BackupMixin:
    """Backup DEV / Backup SIT."""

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
        self.say(f"=== {name} ===")
        self.start_job(f"กำลัง Backup {name} ..." if do_backup else f"กำลังทดสอบ {name} ...",
                       self.backup_worker, c, do_backup)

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
        b = c["bin"].strip()
        psql, pgd = os.path.join(b, "psql.exe"), os.path.join(b, "pg_dump.exe")
        h, port, user, db = c["b_host"].strip(), c["b_port"].strip(), c["b_user"].strip(), c["b_db"].strip()
        env = {"PGPASSWORD": c["b_pw"], "PGSSLMODE": c["b_ssl"]}
        base = [psql, "-h", h, "-p", port, "-U", user, "-d", db, "-w", "-v", "ON_ERROR_STOP=1", "-tAc"]
        self.prog(1, "ตรวจ VPN ...")
        if not self.check_reachable(c["p"], h, port, "    OK: เข้าถึง server ได้"):
            return
        self.prog(3, "เชื่อมต่อ ...")
        total_tables = self.check_source(c, base, env, psql, pgd, do_backup)
        if total_tables is None:
            return
        out_file = os.path.abspath(c["b_out"])
        if self.run_dump(c, env, pgd, out_file, total_tables):
            self.finish_backup(c, out_file)

    def check_source(self, c, base, env, psql, pgd, do_backup):
        """Connect and compare versions. Returns the table count, or None when the job ends here."""
        h, port, user, db = c["b_host"].strip(), c["b_port"].strip(), c["b_user"].strip(), c["b_db"].strip()
        b = c["bin"].strip()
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
            self.fail("เชื่อมต่อไม่ได้\n\n" + out.strip()[-350:] + hint)
            return None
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
            self.fail(f"pg_dump ({client_ver}) เก่ากว่า server ({server_ver})\n"
                                 f"ต้องติดตั้ง PostgreSQL {server_major} ขึ้นไป (ปุ่มติดตั้งด้านบน)")
            return None
        if not do_backup:
            extra = "\n\n⚠ " + lines[-1][2:] if level == "warn" else ""
            self.prog(100, "100%")
            self.done(f"เชื่อมต่อ {c['env']} สำเร็จ (VPN OK)\nAWS: PostgreSQL {server_ver} / ขนาด {size.strip()}\n"
                                f"pg_dump: {client_ver} — ใช้ได้" + extra)
            return None
        return total_tables

    def run_dump(self, c, env, pgd, out_file, total_tables):
        """pg_dump with progress. Removes the unfinished file on failure."""
        h, port, user, db = c["b_host"].strip(), c["b_port"].strip(), c["b_user"].strip(), c["b_db"].strip()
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
            self.fail(f"pg_dump ล้มเหลว (exit code {rc}) ลบไฟล์ที่ไม่สมบูรณ์แล้ว\n\n" + o.strip()[-400:])
            return False

        remember_folder(os.path.dirname(out_file))
        return True

    def finish_backup(self, c, out_file):
        """Checksum, remember the folder and report."""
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
        self.done(f"Backup {c['env']} สำเร็จ\n\n{out_file}\nขนาด {human(size_b)}\n"
                            f"SHA-256 อยู่ใน log ด้านล่าง"
                            + ("\n\n(แท็บ Restore จะดึงไฟล์ล่าสุดนี้ให้)" if c["b_fmt"] == "custom" else ""))
