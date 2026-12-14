"""VPN / network reachability: the status line on the backup tabs and the check before a job."""
import threading

from .config import ENVS, LOCAL_HOSTS
from .util import tcp_check, vpn_message


class VpnMixin:
    """Is the server reachable?"""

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

    def check_reachable(self, key, h, port, ok_text):
        """Fail fast when the server cannot be reached (usually the VPN is off)."""
        if h.lower() not in LOCAL_HOSTS:
            self.say(f"[0] ตรวจการเข้าถึง {h}:{port} (VPN) ...")
            ok, kind, detail = tcp_check(h, port, timeout=6)
            self.q.put(("vpn", (key, ok, kind, h, port)))
            if not ok:
                self.fail(vpn_message(h, port, kind))
                return False
            self.say(ok_text)
        return True
