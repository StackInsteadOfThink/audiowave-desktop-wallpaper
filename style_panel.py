# -*- coding: utf-8 -*-
"""
桌面音频波形壁纸 —— 屏幕顶部样式选择条
共 60 种样式 = 15 形态 × 4 套配色，用 4 个页签折叠切换。
鼠标移到屏幕最顶端就会弹出，点一下就换样式；不点就自动藏起来。
"""
import os
import time
import socket
import tkinter as tk

try:
    import ctypes
    ctypes.windll.shcore.SetProcessDpiAwareness(2)      # Win8.1 以上
except Exception:
    try:
        ctypes.windll.user32.SetProcessDPIAware()        # Vista / Win7
    except Exception:
        pass

BASE = os.environ.get("AWW_STATE_DIR") or os.path.dirname(os.path.abspath(__file__))
STATE = os.path.join(BASE, "current_style.txt")
PORT = int(os.environ.get("AWW_CMD_PORT") or 56566)

PER_PAGE = 15
THEME_NAMES = ["青蓝", "熔金", "翠绿", "绯红"]
NAMES = ["示波", "声带", "频谱柱", "峰值柱", "曲线", "圆环", "环形", "XY",
         "瀑布", "点阵", "螺旋", "对称", "音块", "极简", "双波"]

BG = "#05070a"
CARD = "#12171e"
CARD_HOVER = "#1c2632"
CARD_ON = "#0d3b46"
FG = "#93a8b8"
FG_ON = "#7df5ff"
LINE = "#1f3a44"
TITLE = "#5d7686"
TAB_OFF = "#101820"
TAB_ON = "#0a2f38"


def send(cmd):
    try:
        s = socket.create_connection(("127.0.0.1", PORT), timeout=1.0)
        s.sendall(cmd.encode("utf-8"))
        s.close()
        return True
    except Exception:
        return False


class Panel:
    def __init__(self):
        self.root = tk.Tk()
        self.root.overrideredirect(True)
        self.root.attributes("-topmost", True)
        self.root.configure(bg=LINE)
        self.shown = False
        self.last_in = 0.0
        self.started = time.time()
        self.page = 0
        self.pos = -1
        self.auto_on = False
        self.idle_on = True
        self.boot_on = True
        self.build()
        self.update_boot_label()
        self.place()
        self.show()
        self.root.after(200, self.tick)
        self.root.after(400, self.sync)

    # ---------- 界面 ----------
    def build(self):
        pad = tk.Frame(self.root, bg=BG)
        pad.pack(fill="both", expand=True, padx=1, pady=1)

        head = tk.Frame(pad, bg=BG)
        head.pack(fill="x", padx=10, pady=(6, 2))

        tk.Label(head, text="音频波形壁纸  ·  60 样式", bg=BG, fg=TITLE,
                 font=("Microsoft YaHei", 9)).pack(side="left")

        quit_btn = tk.Label(head, text="退出壁纸", bg=BG, fg="#c07a7a",
                            font=("Microsoft YaHei", 9), cursor="hand2", padx=6)
        quit_btn.pack(side="right")
        quit_btn.bind("<Button-1>", self.on_quit)
        quit_btn.bind("<Enter>", lambda e: quit_btn.config(fg="#ff6b6b"))
        quit_btn.bind("<Leave>", lambda e: quit_btn.config(fg="#c07a7a"))

        self.auto_btn = tk.Label(head, text="轮播 关", bg=BG, fg=TITLE,
                                 font=("Microsoft YaHei", 9), cursor="hand2", padx=6)
        self.auto_btn.pack(side="right")
        self.auto_btn.bind("<Button-1>", self.on_auto)
        self.auto_btn.bind("<Enter>", lambda e: self.auto_btn.config(fg=FG_ON))
        self.auto_btn.bind("<Leave>", lambda e: self.auto_btn.config(fg=TITLE))

        self.idle_btn = tk.Label(head, text="待机呼吸 开", bg=BG, fg=TITLE,
                                 font=("Microsoft YaHei", 9), cursor="hand2", padx=6)
        self.idle_btn.pack(side="right")
        self.idle_btn.bind("<Button-1>", self.on_idle)
        self.idle_btn.bind("<Enter>", lambda e: self.idle_btn.config(fg=FG_ON))
        self.idle_btn.bind("<Leave>", lambda e: self.idle_btn.config(fg=TITLE))

        self.boot_btn = tk.Label(head, text="开机自启 开", bg=BG, fg=TITLE,
                                 font=("Microsoft YaHei", 9), cursor="hand2", padx=6)
        self.boot_btn.pack(side="right")
        self.boot_btn.bind("<Button-1>", self.on_boot)
        self.boot_btn.bind("<Enter>", lambda e: self.boot_btn.config(fg=FG_ON))
        self.boot_btn.bind("<Leave>", lambda e: self.boot_btn.config(fg=TITLE))

        # 4 个配色页签
        tabs = tk.Frame(pad, bg=BG)
        tabs.pack(fill="x", padx=8, pady=(1, 3))
        self.tabs = []
        for i, nm in enumerate(THEME_NAMES):
            tb = tk.Label(tabs, text="%d 配色·%s" % (i + 1, nm), bg=TAB_OFF, fg=FG,
                          font=("Microsoft YaHei", 9), padx=10, pady=3, cursor="hand2")
            tb.pack(side="left", padx=2)
            tb.bind("<Button-1>", lambda e, k=i: self.choose_page(k))
            self.tabs.append(tb)

        body = tk.Frame(pad, bg=BG)
        body.pack(padx=8, pady=(0, 5))

        self.labels = []
        for i, nm in enumerate(NAMES):
            r, c = divmod(i, 8)
            lb = tk.Label(body, text="%02d %s" % (i + 1, nm), bg=CARD, fg=FG,
                          font=("Microsoft YaHei", 9), width=7, height=1,
                          padx=4, pady=4, cursor="hand2")
            lb.grid(row=r, column=c, padx=2, pady=2, sticky="nsew")
            lb.bind("<Button-1>", lambda e, k=i: self.choose(k))
            lb.bind("<Enter>", lambda e, k=i, w=lb: self.hover(k, w, True))
            lb.bind("<Leave>", lambda e, k=i, w=lb: self.hover(k, w, False))
            self.labels.append(lb)

        tk.Label(pad, text="鼠标离开顶部自动收起  ·  上下键换配色  ·  Ctrl+Alt+Q 退出",
                 bg=BG, fg="#33424f", font=("Microsoft YaHei", 8)).pack(pady=(0, 4))

    def place(self):
        self.root.update_idletasks()
        w = self.root.winfo_reqwidth()
        h = self.root.winfo_reqheight()
        sw = self.root.winfo_screenwidth()
        self.w, self.h = w, h
        self.x = max(0, (sw - w) // 2)
        self.y = 0
        self.root.geometry("%dx%d+%d+%d" % (w, h, self.x, self.y))

    # ---------- 交互 ----------
    def hover(self, i, w, entering):
        if i == self.pos:
            return
        w.config(bg=CARD_HOVER if entering else CARD)

    def choose(self, i):
        idx = self.page * PER_PAGE + i
        self.set_active(idx)
        send("STYLE %d" % (idx + 1))
        self.last_in = time.time()

    def choose_page(self, page):
        idx = page * PER_PAGE + (self.pos if self.pos >= 0 else 0)
        self.set_active(idx)
        send("STYLE %d" % (idx + 1))
        self.last_in = time.time()

    def set_active(self, idx):
        self.page = idx // PER_PAGE
        self.pos = idx % PER_PAGE
        for j, lb in enumerate(self.labels):
            if j == self.pos:
                lb.config(bg=CARD_ON, fg=FG_ON)
            else:
                lb.config(bg=CARD, fg=FG)
        for j, tb in enumerate(self.tabs):
            if j == self.page:
                tb.config(bg=TAB_ON, fg=FG_ON)
            else:
                tb.config(bg=TAB_OFF, fg=FG)

    def on_auto(self, ev=None):
        self.auto_on = not self.auto_on
        send("AUTO")
        self.update_auto_label()
        self.last_in = time.time()

    def update_auto_label(self):
        if self.auto_on:
            self.auto_btn.config(text="轮播 开", fg=FG_ON)
        else:
            self.auto_btn.config(text="轮播 关", fg=TITLE)

    def on_idle(self, ev=None):
        self.idle_on = not self.idle_on
        send("IDLE")
        self.update_idle_label()
        self.last_in = time.time()

    def update_idle_label(self):
        if self.idle_on:
            self.idle_btn.config(text="待机呼吸 开", fg=FG_ON)
        else:
            self.idle_btn.config(text="待机呼吸 关", fg="#8a7a5a")

    def on_boot(self, ev=None):
        send("AUTOSTART")
        self.boot_on = not self.boot_on
        self.update_boot_label()
        self.last_in = time.time()

    def update_boot_label(self):
        if self.boot_on:
            self.boot_btn.config(text="开机自启 开", fg=FG_ON)
        else:
            self.boot_btn.config(text="开机自启 关", fg="#8a7a5a")

    def on_quit(self, ev=None):
        send("QUIT")
        self.root.destroy()

    # ---------- 显隐 ----------
    def show(self):
        if not self.shown:
            self.root.deiconify()
            self.root.attributes("-topmost", True)
            self.root.lift()
            self.shown = True
        self.last_in = time.time()

    def hide(self):
        if self.shown:
            self.root.withdraw()
            self.shown = False

    def tick(self):
        now = time.time()
        try:
            px, py = self.root.winfo_pointerxy()
        except Exception:
            px, py = -100, -100
        inside = (self.x - 6 <= px <= self.x + self.w + 6) and (-6 <= py <= self.h + 6)
        if now - self.started < 7.0:
            self.show()
        elif py <= 8 or (self.shown and inside):
            self.show()
        elif self.shown and now - self.last_in > 1.3:
            self.hide()
        self.root.after(90, self.tick)

    def sync(self):
        try:
            with open(STATE, "r", encoding="utf-8") as f:
                parts = f.read().split()
            if parts:
                cur = int(parts[0]) - 1
                if 0 <= cur < PER_PAGE * len(THEME_NAMES):
                    if cur != self.page * PER_PAGE + self.pos:
                        self.set_active(cur)
            if len(parts) > 1:
                on = parts[1] == "1"
                if on != self.auto_on:
                    self.auto_on = on
                    self.update_auto_label()
            if len(parts) > 2:
                on = parts[2] == "1"
                if on != self.idle_on:
                    self.idle_on = on
                    self.update_idle_label()
            if len(parts) > 3:
                on = parts[3] == "1"
                if on != self.boot_on:
                    self.boot_on = on
                    self.update_boot_label()
        except Exception:
            pass
        self.root.after(800, self.sync)

    def run(self):
        self.root.mainloop()


if __name__ == "__main__":
    Panel().run()
