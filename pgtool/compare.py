"""Compare tab: table list, column counts and exact row counts, AWS vs local (read-only)."""
import csv
import datetime
import threading
import time
import tkinter as tk
from tkinter import filedialog, messagebox, ttk

from .config import COMPARE_SQL, ENVS, LOCAL_HOSTS, SEP


def parse_counts(out):
    d = {}
    for line in out.splitlines():
        p = line.split(SEP)
        if len(p) == 4:
            d[f"{p[0]}.{p[1]}"] = (int(p[2]), int(p[3] or 0))
    return d


def diff_tables(aws, loc):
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
    return rows


def summarize(rows, aws, loc, env):
    n_ok = sum(1 for r in rows if r["st"] == "ตรงกัน")
    n_rows = sum(1 for r in rows if r["st"] == "จำนวนแถวต่าง")
    n_cols = sum(1 for r in rows if r["st"] == "จำนวนคอลัมน์ต่าง")
    n_oa = sum(1 for r in rows if r["st"] == "มีเฉพาะ AWS")
    n_ol = sum(1 for r in rows if r["st"] == "มีเฉพาะเครื่อง")
    tot_a = sum(v[1] for v in aws.values())
    tot_l = sum(v[1] for v in loc.values())
    all_ok = n_ok == len(rows)
    summary = (f"[{env}]  {'✔ ข้อมูลตรงกันทั้งหมด' if all_ok else '⚠ พบความแตกต่าง'}  |  ตาราง AWS {len(aws):,} / "
               f"เครื่อง {len(loc):,}  |  ตรงกัน {n_ok:,}  แถวต่าง {n_rows:,}  คอลัมน์ต่าง {n_cols:,}  "
               f"เฉพาะ AWS {n_oa:,}  เฉพาะเครื่อง {n_ol:,}  |  แถวรวม AWS {tot_a:,} / เครื่อง {tot_l:,}",
               "#0a7a2f" if all_ok else "#b36b00")
    return summary


class CompareMixin:
    """AWS vs this machine."""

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
        self.cmp_name = name
        self.say(f"=== เทียบกับ AWS {name} ===")
        self.start_job(f"กำลังเทียบข้อมูลกับ {name} ...", self.compare_worker, c)

    def compare_worker(self, c):
        ah, ap = c["b_host"].strip(), c["b_port"].strip() or "5432"
        lh, lp = c["host"].strip(), c["port"].strip() or "5432"
        self.prog(2, "ตรวจ VPN ...")
        if not self.check_reachable(c["p"], ah, ap, "    OK"):
            return
        res = self.fetch_both(c, ah, ap, lh, lp)
        if res is None:
            return
        self.prog(92, "เปรียบเทียบ ...")
        aws, loc = parse_counts(res["AWS"][1]), parse_counts(res["เครื่องนี้"][1])
        rows = diff_tables(aws, loc)
        summary = summarize(rows, aws, loc, c["env"])
        self.say("[2] สรุป: " + summary[0])
        self.q.put(("cmp", (rows, summary)))
        self.prog(100, "100%")
        self.done(summary[0].replace("  |  ", "\n"))

    def fetch_both(self, c, ah, ap, lh, lp):
        """Read table/column/row counts from AWS and this machine in parallel. None on failure."""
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
                self.fail(f"ดึงข้อมูลฝั่ง {tag} ไม่สำเร็จ\n\n" + out.strip()[-450:])
                return None
        return res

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
