"""Local DB tab: list and delete databases on this machine."""
from tkinter import messagebox, simpledialog, ttk

from .config import LOCAL_HOSTS, PROTECTED_DBS, SEP
from .util import quote_ident


class LocalDbMixin:
    """List / delete local databases."""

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
        self.start_job("กำลังลบ database ..." if action == "drop" else "กำลังโหลดรายการ ...",
                       self.local_worker, c, action, name)

    def local_worker(self, c, action, name):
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
                self.fail("ลบไม่สำเร็จ\n\n" + out.strip()[-400:])
                return
            self.say("    ลบแล้ว")
        self.prog(85, "โหลดรายการ ...")
        rc, out, rows = list_dbs()
        if rc != 0:
            self.fail("เชื่อมต่อไม่ได้ ตรวจรหัสผ่าน / service ทำงานอยู่หรือไม่\n\n" + out.strip()[-400:])
            return
        self.q.put(("dblist", rows))
        self.say(f"    พบ {len(rows)} database")
        self.prog(100, "100%")
        self.done(f"ลบ database '{name}' แล้ว" if action == "drop" else "")
