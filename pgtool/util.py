"""Small helpers without any GUI."""
import glob
import os
import re
import socket
import subprocess
import time

from .config import NO_WINDOW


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
