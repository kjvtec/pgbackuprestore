"""Restore tab: pg_restore into the PostgreSQL on this machine only."""
import os
import re
from tkinter import filedialog, messagebox, ttk

from .backups import dump_env, dump_info, known_folders, latest_dump
from .config import ENVS, HOME, IDENT, LOCAL_HOSTS
from .util import Throttle, parse_ver


class RestoreMixin:
    """Restore into the local server."""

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

    def pick_dump(self):
        p = filedialog.askopenfilename(title="เลือกไฟล์ dump",
                                       filetypes=[("pg_dump custom", "*.dump *.backup"), ("All", "*.*")])
        if p:
            self.v["auto_latest"].set(False)     # a file chosen by hand stays chosen
            self.v["dump"].set(p)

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
        self.start_job("กำลัง Restore ..." if do_restore else "กำลังทดสอบ ...", self.restore_worker, c, do_restore)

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
        self.prog(2, "ทดสอบการเชื่อมต่อ ...")
        if not self.check_admin_login(c):
            return
        checked = self.check_dump(c)
        if checked is None:
            return
        lines, n_entries = checked
        if not do_restore:
            self.prog(100, "100%")
            self.done("เชื่อมต่อสำเร็จ\n\n" + "\n".join(lines))
            return
        if self.ensure_role(c) and self.prepare_database(c):
            self.run_restore(c, n_entries)

    def admin_sql(self, c, sql):
        """Run SQL on the local server as the admin user."""
        psql = os.path.join(c["bin"].strip(), "psql.exe")
        return self.run([psql, "-h", c["host"].strip(), "-p", c["port"].strip(), "-U", c["admin"], "-d", "postgres",
                         "-w", "-v", "ON_ERROR_STOP=1", "-tAc", sql], {"PGPASSWORD": c["adminpw"]})

    def check_admin_login(self, c):
        self.say("[1] ทดสอบการเชื่อมต่อ ...")
        rc, out = self.admin_sql(c, "select version()")
        if rc != 0:
            self.fail("เชื่อมต่อไม่ได้ ตรวจรหัสผ่าน / service ทำงานอยู่หรือไม่\n\n" + out[-400:])
            return False
        self.say("    OK: " + out.strip())
        return True

    def check_dump(self, c):
        """Versions of server, pg_restore and the dump file. None = cannot continue."""
        pgr = os.path.join(c["bin"].strip(), "pg_restore.exe")
        # --- version check: dump file vs pg_restore vs local server ---
        rc, o = self.admin_sql(c, "select current_setting('server_version')")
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
                self.fail("อ่านไฟล์ dump ไม่ได้ ต้องเป็นไฟล์ Custom (.dump) ที่สร้างด้วย pg_dump -Fc\n\n"
                                     + lo.strip()[-300:])
                return None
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
            self.fail("\n".join(lines) + "\n\nติดตั้ง PostgreSQL เวอร์ชันที่ใหม่กว่า/เท่ากับต้นทาง (ปุ่มติดตั้งด้านบน)")
            return None
        return lines, n_entries

    def ensure_role(self, c):
        user = c["user"]
        pw_sql = c["userpw"].replace("'", "''")

        self.prog(5, "สร้าง user ...")
        self.say(f"[2] สร้าง/ตั้งค่า user {user} ...")
        rc, out = self.admin_sql(c, f"select 1 from pg_roles where rolname='{user}'")
        verb = "alter" if out.strip() == "1" else "create"
        rc, out = self.admin_sql(c, f"{verb} role {user} with login superuser password '{pw_sql}'")
        if rc != 0:
            self.fail("สร้าง user ไม่สำเร็จ\n\n" + out[-400:])
            return False
        self.say(f"    {verb} role OK")
        return True

    def prepare_database(self, c):
        user, db = c["user"], c["db"]
        self.prog(7, "เตรียม database ...")
        self.say(f"[3] เตรียม database {db} ...")
        rc, out = self.admin_sql(c, f"select 1 from pg_database where datname='{db}'")
        exists = out.strip() == "1"
        if exists and c["drop"]:
            self.admin_sql(c, f"select pg_terminate_backend(pid) from pg_stat_activity where datname='{db}' and pid<>pg_backend_pid()")
            rc, out = self.admin_sql(c, f'drop database "{db}"')
            if rc != 0:
                self.fail("ลบ database เดิมไม่สำเร็จ\n\n" + out[-400:])
                return False
            exists = False
            self.say("    ลบ database เดิมแล้ว")
        if not exists:
            rc, out = self.admin_sql(c, f'create database "{db}" owner {user}')
            if rc != 0:
                self.fail("สร้าง database ไม่สำเร็จ\n\n" + out[-400:])
                return False
            self.say("    สร้าง database แล้ว")
        else:
            self.say("    database มีอยู่แล้ว จะ restore ทับ (อาจมี error ซ้ำ)")
        return True

    def run_restore(self, c, n_entries):
        b = c["bin"].strip()
        psql, pgr = os.path.join(b, "psql.exe"), os.path.join(b, "pg_restore.exe")
        h, port = c["host"].strip(), c["port"].strip()
        user, db = c["user"], c["db"]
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
        self.done(msg)
