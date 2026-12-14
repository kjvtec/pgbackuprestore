"""Custom Tk widgets."""
import tkinter as tk
from tkinter import ttk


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


def scroll_tab(nb, text):
    """Add a notebook tab that gets a vertical scrollbar when its content does not fit."""
    outer = ttk.Frame(nb)
    bg = ttk.Style().lookup("TFrame", "background") or nb.winfo_toplevel().cget("bg")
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
