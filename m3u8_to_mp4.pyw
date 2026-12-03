# -*- coding: utf-8 -*-
"""m3u8 → mp4  小工具（图形界面）

把迅雷/在线播放器下载下来的 HLS 分段包（.m3u8 + 一堆 .ts）
无损封装成一个可以直接拖进播放器的 MP4。

用法：
    双击 启动.bat
    或  pythonw m3u8_to_mp4.pyw "D:\\某个\\片名.m3u8"
    或  python m3u8_to_mp4.pyw --cli "D:\\某个\\片名.m3u8"
"""

from __future__ import annotations

import os
import queue
import sys
import threading
import time
import traceback

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import m3u8core as C  # noqa: E402


# ------------------------------------------------------------------ 视觉 token
P = {
    "bg":            "#171613",
    "surface":       "#211F1B",
    "surface_raised": "#2B2822",
    "sunken":        "#141311",
    "text":          "#EDE1CA",
    "muted":         "#BCAF98",
    "accent":        "#C3A56B",
    "accent_hover":  "#D2B87F",
    "accent_press":  "#A98F58",
    "forest":        "#82967B",
    "burgundy":      "#B67C80",
    "border":        "#4F483C",
    "border_strong": "#80735C",
    "danger":        "#D7918C",
    "disabled":      "#8A7F6C",
    "disabled_bg":   "#262320",
}

APP_TITLE = "M3U8 → MP4"
APP_SUB = "把下载下来的 HLS 分段包，无损合成一个能直接播放的 MP4"


def hx(c: str) -> str:
    """'#RRGGBB' → tk 可用的 hex。"""
    return c


def mix(c1: str, c2: str, t: float) -> str:
    """在两个颜色之间插值，t=0 取 c1。"""
    a = [int(c1[i:i + 2], 16) for i in (1, 3, 5)]
    b = [int(c2[i:i + 2], 16) for i in (1, 3, 5)]
    return "#%02X%02X%02X" % tuple(int(round(x + (y - x) * t)) for x, y in zip(a, b))


# ------------------------------------------------------------------ 缩放
class Metrics:
    scale = 1.0

    @classmethod
    def init(cls, root):
        try:
            dpi = root.winfo_fpixels("1i")
        except Exception:
            dpi = 96.0
        cls.scale = max(1.0, min(2.5, dpi / 96.0))


def px(n) -> int:
    return max(1, int(round(n * Metrics.scale)))


# ------------------------------------------------------------------ 绘图助手
def round_poly_pts(x1, y1, x2, y2, r, steps=8):
    import math
    r = max(0, min(r, (x2 - x1) / 2.0, (y2 - y1) / 2.0))
    if r <= 0:
        return [x1, y1, x2, y1, x2, y2, x1, y2]
    pts = []
    corners = [(x2 - r, y1 + r, -90), (x2 - r, y2 - r, 0),
               (x1 + r, y2 - r, 90), (x1 + r, y1 + r, 180)]
    for cx, cy, a0 in corners:
        for i in range(steps + 1):
            ang = math.radians(a0 + 90.0 * i / steps)
            pts.extend([cx + r * math.cos(ang), cy + r * math.sin(ang)])
    return pts


def draw_round_rect(cv: tk.Canvas, x1, y1, x2, y2, r, fill, outline="", width=1, **kw):
    return cv.create_polygon(round_poly_pts(x1, y1, x2, y2, r),
                             fill=fill, outline=outline, width=width,
                             joinstyle="round", smooth=False, **kw)


# ------------------------------------------------------------------ 按钮
class DAButton(tk.Canvas):
    """canvas 手绘按钮：normal / hover / pressed / focus / disabled 五种状态齐全。"""

    def __init__(self, master, text, command=None, kind="secondary",
                 width=112, height=36, radius=6, font=None, bg=None):
        self._bg = bg or master.cget("bg")
        super().__init__(master, width=px(width), height=px(height),
                         bg=self._bg, highlightthickness=0, bd=0,
                         takefocus=1, cursor="hand2")
        self._text = text
        self._command = command
        self._kind = kind
        self._radius = radius
        self._font = font
        self._enabled = True
        self._hover = False
        self._pressed = False
        self._focus = False

        self.bind("<Enter>", lambda e: self._set(hover=True))
        self.bind("<Leave>", lambda e: self._set(hover=False, pressed=False))
        self.bind("<ButtonPress-1>", lambda e: self._set(pressed=True, focus=True))
        self.bind("<ButtonRelease-1>", self._release)
        self.bind("<FocusIn>", lambda e: self._set(focus=True))
        self.bind("<FocusOut>", lambda e: self._set(focus=False))
        self.bind("<Return>", self._key)
        self.bind("<space>", self._key)
        self._redraw()

    # -- 状态
    def _set(self, hover=None, pressed=None, focus=None):
        if hover is not None:
            self._hover = hover
        if pressed is not None:
            self._pressed = pressed
        if focus is not None:
            self._focus = focus
        self._redraw()

    def _key(self, _e=None):
        if self._enabled and self._command:
            self._command()
        return "break"

    def _release(self, _e=None):
        was = self._pressed
        self._set(pressed=False)
        if was and self._enabled and self._command:
            self._command()

    def configure_text(self, text):
        self._text = text
        self._redraw()

    def set_enabled(self, on: bool):
        self._enabled = bool(on)
        self.configure(cursor="hand2" if on else "arrow")
        self._redraw()

    # -- 配色
    def _colors(self):
        if not self._enabled:
            if self._kind == "primary":
                return P["disabled_bg"], P["border"], P["disabled"]
            return P["surface"], P["border"], P["disabled"]
        if self._kind == "primary":
            fill = P["accent"]
            if self._pressed:
                fill = P["accent_press"]
            elif self._hover:
                fill = P["accent_hover"]
            return fill, fill, P["bg"]
        if self._kind == "ghost":
            return self._bg, "", P["muted"] if self._hover else P["muted"]
        fill = P["surface_raised"]
        outline = P["border"]
        fg = P["text"]
        if self._pressed:
            fill = P["sunken"]
            outline = P["accent"]
        elif self._hover:
            fill = mix(P["surface_raised"], P["accent"], 0.10)
            outline = P["border_strong"]
        return fill, outline, fg

    def _redraw(self):
        self.delete("all")
        w = int(self.cget("width"))
        h = int(self.cget("height"))
        fill, outline, fg = self._colors()
        inset = px(2)
        if self._focus and self._enabled:
            cv_outline = P["accent"]
            draw_round_rect(self, 1, 1, w - 1, h - 1, px(self._radius) + px(1),
                            fill="", outline=cv_outline, width=1)
            x1, y1, x2, y2 = px(3), px(3), w - px(3), h - px(3)
        else:
            x1, y1, x2, y2 = 1, 1, w - 1, h - 1
        r = px(self._radius)
        if outline:
            draw_round_rect(self, x1, y1, x2, y2, r, fill=fill, outline=outline, width=1)
        else:
            draw_round_rect(self, x1, y1, x2, y2, r, fill=fill, outline="", width=0)
        self.create_text((x1 + x2) / 2, (y1 + y2) / 2 + (1 if self._pressed else 0),
                         text=self._text, fill=fg, font=self._font)


# ------------------------------------------------------------------ 开关
class DAToggle(tk.Canvas):
    def __init__(self, master, text, value=False, command=None, bg=None, font=None):
        self._bg = bg or master.cget("bg")
        self._on = bool(value)
        self._command = command
        self._text = text
        self._label_font = font or (Families.body, -px(11))
        self._hover = False
        super().__init__(master, width=px(200), height=px(24), bg=self._bg,
                         highlightthickness=0, bd=0, cursor="hand2", takefocus=1)
        # 按文字实际宽度定宽，避免标签被截断
        try:
            tw = tkfont.Font(root=self, font=self._label_font).measure(self._text)
            self.configure(width=px(34) + px(12) + tw + px(4))
        except Exception:
            pass
        self.bind("<Button-1>", self._click)
        self.bind("<Enter>", lambda e: self._set(True))
        self.bind("<Leave>", lambda e: self._set(False))
        self.bind("<space>", self._click)
        self.bind("<Return>", self._click)
        self._redraw()

    def _set(self, h):
        self._hover = h
        self._redraw()

    def _click(self, _e=None):
        self._on = not self._on
        self._redraw()
        if self._command:
            self._command(self._on)

    def get(self):
        return self._on

    def _redraw(self):
        self.delete("all")
        h = int(self.cget("height"))
        th = px(18)
        tw = px(34)
        y1 = (h - th) // 2
        track = P["accent"] if self._on else P["surface_raised"]
        outline = P["accent"] if self._on else P["border_strong"]
        draw_round_rect(self, 1, y1, tw, y1 + th, th // 2,
                        fill=track, outline=outline, width=1)
        knob_r = th // 2 - px(2)
        kx = (tw - th // 2 - px(1)) if self._on else (th // 2 + px(1))
        self.create_oval(kx - knob_r, h // 2 - knob_r, kx + knob_r, h // 2 + knob_r,
                         fill=P["bg"] if self._on else P["muted"], outline="")
        self.create_text(tw + px(10), h // 2,
                         text=self._text, anchor="w",
                         fill=P["text"] if self._on else P["muted"],
                         font=self._label_font)


# ------------------------------------------------------------------ 进度条
class DAProgress(tk.Canvas):
    def __init__(self, master, height=8, bg=None):
        self._bg = bg or master.cget("bg")
        super().__init__(master, height=px(height), bg=self._bg,
                         highlightthickness=0, bd=0)
        self._h = px(height)
        self._frac = 0.0
        self._ind = False
        self._phase = 0.0
        self._after = None
        self.bind("<Configure>", lambda e: self._redraw())

    def set(self, frac, indeterminate=False):
        self._frac = max(0.0, min(1.0, float(frac)))
        self._ind = indeterminate
        if indeterminate and self._after is None:
            self._tick()
        elif not indeterminate and self._after is not None:
            try:
                self.after_cancel(self._after)
            except Exception:
                pass
            self._after = None
        self._redraw()

    def _tick(self):
        self._phase = (self._phase + 0.03) % 1.0
        self._redraw()
        if self._ind:
            self._after = self.after(33, self._tick)

    def _redraw(self):
        self.delete("all")
        w = self.winfo_width()
        h = self._h
        if w <= 2:
            return
        r = h // 2
        draw_round_rect(self, 0, 0, w - 1, h - 1, r,
                        fill=P["surface_raised"], outline=P["border"], width=1)
        if self._ind:
            seg = max(px(60), w * 0.18)
            pos = -seg + (w + seg) * self._phase
            x1, x2 = max(2, pos), min(w - 2, pos + seg)
            if x2 - x1 > 4:
                draw_round_rect(self, x1, 1, x2, h - 1, max(1, r - 1),
                                fill=mix(P["accent"], P["surface_raised"], 0.35),
                                outline="", width=0)
            return
        fw = (w - 2) * self._frac
        if fw >= 3:
            draw_round_rect(self, 1, 1, 1 + fw, h - 1, max(1, r - 1),
                            fill=P["accent"], outline="", width=0)


# ------------------------------------------------------------------ 输入框
class DAEntry(tk.Frame):
    """带 1px 边框 + 聚焦高亮的输入框。"""

    def __init__(self, master, text="", placeholder="", mono=False, bg=None):
        self._bg = bg or master.cget("bg")
        super().__init__(master, bg=P["border"], padx=1, pady=1)
        self.var = tk.StringVar(value=text)
        self._placeholder = placeholder
        self._mono = mono
        self._ghost = False
        self.entry = tk.Entry(self, textvariable=self.var, relief="flat", bd=0,
                              bg=P["sunken"], fg=P["text"], insertbackground=P["accent"],
                              selectbackground=P["border_strong"], selectforeground=P["text"],
                              disabledbackground=P["surface"],
                              disabledforeground=P["disabled"],
                              font=self._font())
        self.entry.pack(fill="both", expand=True, ipady=px(7), padx=px(9))
        self.entry.bind("<FocusIn>", self._on_focus_in)
        self.entry.bind("<FocusOut>", self._on_focus_out)
        if not text:
            self._show_placeholder()

    def _font(self):
        if self._mono:
            return (Families.mono, -px(12))
        return (Families.body, -px(12))

    def _show_placeholder(self):
        if not self._placeholder or self.var.get():
            return
        self._ghost = True
        self.entry.configure(fg=P["disabled"])
        self.var.set(self._placeholder)

    def _on_focus_in(self, _e=None):
        self.configure(bg=P["accent"])
        if self._ghost:
            self._ghost = False
            self.entry.configure(fg=P["text"])
            self.var.set("")

    def _on_focus_out(self, _e=None):
        self.configure(bg=P["border"])
        if not self.var.get():
            self._show_placeholder()

    def get(self):
        return "" if self._ghost else self.var.get().strip()

    def set(self, v):
        self._ghost = False
        self.entry.configure(fg=P["text"], state="normal")
        self.var.set(v or "")
        if not (v or "") and self.entry.focus_get() is not self.entry:
            self._show_placeholder()

    def set_enabled(self, on):
        self.entry.configure(state="normal" if on else "disabled")


# ------------------------------------------------------------------ 字体
class Families:
    title = "Georgia"
    serif = "Georgia"
    cjk_serif = "Microsoft YaHei UI"
    body = "Segoe UI"
    mono = "Consolas"

    @classmethod
    def init(cls, root):
        fams = {}
        for f in tkfont.families(root):
            key = f.lstrip("@").lower()
            if key not in fams or not f.startswith("@"):
                fams[key] = f

        def pick(prefs, fallback):
            for p in prefs:
                k = p.lstrip("@").lower()
                if k in fams:
                    return fams[k].lstrip("@")
            return fallback

        cls.title = pick(["Cormorant Garamond", "EB Garamond", "Garamond",
                          "Noto Serif SC", "Georgia"], "Georgia")
        cls.serif = pick(["EB Garamond", "Garamond", "Noto Serif SC",
                          "Georgia", "Times New Roman"], "Georgia")
        cls.cjk_serif = pick(["Noto Serif SC", "Source Han Serif SC",
                              "Songti SC", "SimSun", "Microsoft YaHei UI"],
                             "Microsoft YaHei UI")
        cls.body = pick(["Segoe UI", "Source Sans 3", "Noto Sans SC",
                         "Microsoft YaHei UI", "Tahoma"], "Tahoma")
        cls.mono = pick(["JetBrains Mono", "Cascadia Code", "Consolas",
                         "Courier New"], "Courier New")


# ------------------------------------------------------------------ 主程序
class App:
    POLL_MS = 70

    def __init__(self, root: tk.Tk, initial: str | None = None, autostart=False):
        self.root = root
        self.q: queue.Queue = queue.Queue()
        self.analysis: C.Analysis | None = None
        self.ffmpeg = C.find_ffmpeg()
        self.busy = False
        self.cancel_event = threading.Event()
        self.last_out = ""
        self._t0 = 0.0
        self._autostart = autostart

        Families.init(root)
        Metrics.init(root)
        self._build()
        self._poll()

        if initial:
            self.load(initial)
            if autostart:
                self.root.after(400, self.start)

    # ------------------------------------------------------------ 布局
    def _build(self):
        r = self.root
        r.title(APP_TITLE)
        r.configure(bg=P["bg"])
        r.minsize(px(720), px(600))
        self._center(px(880), px(690))

        pad = px(22)
        outer = tk.Frame(r, bg=P["bg"], padx=pad, pady=px(18))
        outer.pack(fill="both", expand=True)

        # ---- 页眉
        head = tk.Frame(outer, bg=P["bg"])
        head.pack(fill="x")
        tk.Label(head, text=APP_TITLE, bg=P["bg"], fg=P["text"],
                 font=(Families.title, -px(30), "normal"),
                 anchor="w").pack(anchor="w")
        tk.Label(head, text=APP_SUB, bg=P["bg"], fg=P["muted"],
                 font=(Families.cjk_serif, -px(12)),
                 anchor="w").pack(anchor="w", pady=(px(2), 0))

        self._rule(outer, top=px(16), bottom=px(16))

        # ---- ① 源文件
        self._section(outer, "Ⅰ", "源文件",
                      "选 .m3u8 文件或同名文件夹；把文件夹拖到「启动.bat」上可直接开跑")
        row = tk.Frame(outer, bg=P["bg"])
        row.pack(fill="x")
        self.ent_src = DAEntry(row, placeholder="点右侧按钮选择，或把路径粘贴到这里")
        self.ent_src.pack(side="left", fill="x", expand=True)
        self.ent_src.entry.bind("<Return>", lambda e: self.load(self.ent_src.get()))
        btn_f = DAButton(row, "选文件", command=self.pick_file, width=78, height=34)
        btn_f.pack(side="left", padx=(px(8), 0))
        btn_d = DAButton(row, "选文件夹", command=self.pick_dir, width=88, height=34)
        btn_d.pack(side="left", padx=(px(6), 0))
        self.btn_load = DAButton(row, "检测", command=lambda: self.load(self.ent_src.get()),
                                 width=64, height=34)
        self.btn_load.pack(side="left", padx=(px(6), 0))

        # ---- ② 检测结果
        self._section(outer, "Ⅱ", "检测结果")
        self.card = tk.Frame(outer, bg=P["border"], padx=1, pady=1)
        self.card.pack(fill="x")
        inner = tk.Frame(self.card, bg=P["surface"], padx=px(16), pady=px(12))
        inner.pack(fill="both", expand=True)

        stats = tk.Frame(inner, bg=P["surface"])
        stats.pack(fill="x")
        self.stat_vars = {}
        for key, label in (("segs", "分片"), ("dur", "时长"), ("size", "原始体积")):
            cell = tk.Frame(stats, bg=P["surface"])
            cell.pack(side="left", padx=(0, px(30)))
            v = tk.Label(cell, text="—", bg=P["surface"], fg=P["text"],
                         font=(Families.serif, -px(21)), anchor="w")
            v.pack(anchor="w")
            tk.Label(cell, text=label, bg=P["surface"], fg=P["muted"],
                     font=(Families.body, -px(10)), anchor="w").pack(anchor="w")
            self.stat_vars[key] = v

        self.lbl_detail = tk.Label(inner, text="尚未检测。", bg=P["surface"],
                                   fg=P["muted"], font=(Families.body, -px(11)),
                                   anchor="w", justify="left")
        self.lbl_detail.pack(fill="x", pady=(px(8), 0))
        self.lbl_warn = tk.Label(inner, text="", bg=P["surface"], fg=P["burgundy"],
                                 font=(Families.body, -px(11)), anchor="w",
                                 justify="left", wraplength=px(820))
        self.lbl_warn.pack(fill="x")

        # ---- Ⅲ 输出
        self._section(outer, "Ⅲ", "输出位置")
        row2 = tk.Frame(outer, bg=P["bg"])
        row2.pack(fill="x")
        self.ent_out = DAEntry(row2, mono=True,
                               placeholder="转换后自动填：与源文件同名，放在源文件夹旁边")
        self.ent_out.pack(side="left", fill="x", expand=True)
        self.btn_out = DAButton(row2, "另存为…", command=self.pick_out, width=84, height=34)
        self.btn_out.pack(side="left", padx=(px(8), 0))
        self.btn_open = DAButton(row2, "打开目录", command=self.open_dir, width=84, height=34)
        self.btn_open.pack(side="left", padx=(px(6), 0))

        # ---- 动作行
        act = tk.Frame(outer, bg=P["bg"])
        act.pack(fill="x", pady=(px(18), px(10)))
        self.btn_go = DAButton(act, "开始转换", command=self.start, kind="primary",
                               width=128, height=40)
        self.btn_go.pack(side="left")
        self.btn_cancel = DAButton(act, "取消", command=self.cancel, width=72, height=40)
        self.btn_cancel.pack(side="left", padx=(px(8), 0))
        self.btn_cancel.set_enabled(False)
        self.tg_reencode = DAToggle(act, "重新编码（有损，仅在封装失败时用）",
                                    value=False, bg=P["bg"],
                                    font=(Families.body, -px(11)))
        self.tg_reencode.pack(side="left", padx=(px(16), 0))

        # ---- 进度
        self.progress = DAProgress(outer, height=10)
        self.progress.pack(fill="x", pady=(px(2), px(7)))
        line = tk.Frame(outer, bg=P["bg"])
        line.pack(fill="x")
        self.lbl_status = tk.Label(line, text="等候中", bg=P["bg"], fg=P["muted"],
                                   font=(Families.body, -px(11)), anchor="w")
        self.lbl_status.pack(side="left")
        self.lbl_eta = tk.Label(line, text="", bg=P["bg"], fg=P["muted"],
                                font=(Families.mono, -px(11)), anchor="e")
        self.lbl_eta.pack(side="right")

        # ---- 日志
        self._section(outer, "·", "日志", small=True)
        logwrap = tk.Frame(outer, bg=P["border"], padx=1, pady=1)
        logwrap.pack(fill="both", expand=True)
        self.log = tk.Text(logwrap, height=6, bg=P["sunken"], fg=P["muted"],
                           insertbackground=P["accent"], relief="flat", bd=0,
                           font=(Families.mono, -px(10)),
                           padx=px(10), pady=px(6), wrap="word",
                           selectbackground=P["border_strong"])
        self.log.pack(side="left", fill="both", expand=True)
        sb = tk.Scrollbar(logwrap, command=self.log.yview, width=px(9),
                          bg=P["surface"], troughcolor=P["sunken"],
                          activebackground=P["border_strong"], relief="flat",
                          bd=0, elementborderwidth=0)
        self.log.configure(yscrollcommand=sb.set)
        sb.pack(side="right", fill="y")
        self.log.configure(state="disabled")

        # ---- 页脚
        foot = tk.Frame(outer, bg=P["bg"])
        foot.pack(fill="x", pady=(px(10), 0))
        if self.ffmpeg:
            txt = f"ffmpeg 就绪   {self._ffmpeg_version()}"
            col = P["forest"]
        else:
            txt = "未找到 ffmpeg，请把 ffmpeg.exe 放进 bin\\ 目录"
            col = P["danger"]
        self.lbl_foot = tk.Label(foot, text=txt, bg=P["bg"], fg=col,
                                 font=(Families.mono, -px(10)), anchor="w")
        self.lbl_foot.pack(side="left")
        tk.Label(foot, text="无损封装 · 不重新编码", bg=P["bg"], fg=P["disabled"],
                 font=(Families.body, -px(10)), anchor="e").pack(side="right")

        if not self.ffmpeg:
            self.btn_go.set_enabled(False)
        # 没有检测出可用源之前，主按钮保持禁用
        self.btn_go.set_enabled(False)

    # ------------------------------------------------------------ 小组件
    def _rule(self, master, top=0, bottom=0):
        f = tk.Frame(master, bg=P["bg"])
        f.pack(fill="x", pady=(top, bottom))
        tk.Frame(f, bg=P["border"], height=1).pack(fill="x")

    def _section(self, master, num, title, desc="", small=False):
        f = tk.Frame(master, bg=P["bg"])
        f.pack(fill="x", pady=(0 if small else px(2), px(7)))
        if num and num != "·":
            cv = tk.Canvas(f, width=px(17), height=px(17), bg=P["bg"], highlightthickness=0)
            cv.pack(side="left", pady=(px(1), 0))
            cv.create_rectangle(0, 0, px(17) - 1, px(17) - 1, outline=P["border_strong"])
            cv.create_text(px(17) / 2, px(17) / 2, text=num, fill=P["accent"],
                           font=(Families.mono, -px(10)))
            tk.Label(f, text="  " + title, bg=P["bg"], fg=P["text"],
                     font=(Families.cjk_serif, -px(13))).pack(side="left", pady=(0, px(1)))
        else:
            tk.Label(f, text=title, bg=P["bg"],
                     fg=P["muted"] if small else P["text"],
                     font=(Families.cjk_serif, -px(11 if small else 13))).pack(side="left")
        if desc:
            tk.Label(f, text="   " + desc, bg=P["bg"], fg=P["disabled"],
                     font=(Families.body, -px(10))).pack(side="left", pady=(px(1), 0))
        return f

    def _center(self, w, h):
        r = self.root
        r.update_idletasks()
        sw, sh = r.winfo_screenwidth(), r.winfo_screenheight()
        x = max(0, (sw - w) // 2)
        y = max(0, (sh - h) // 3)
        r.geometry(f"{w}x{h}+{x}+{y}")

    def _ffmpeg_version(self):
        try:
            import subprocess
            out = subprocess.run([self.ffmpeg, "-version"], capture_output=True,
                                 timeout=10, creationflags=C.CREATE_NO_WINDOW)
            first = out.stdout.decode("utf-8", "replace").splitlines()[0]
            return " ".join(first.split()[:3])
        except Exception:
            return ""

    # ------------------------------------------------------------ 日志
    def sl(self, text: str):
        self.q.put(("log", text))

    def log_append(self, text: str):
        self.log.configure(state="normal")
        self.log.insert("end", text.rstrip() + "\n")
        self.log.see("end")
        self.log.configure(state="disabled")

    def log_clear(self):
        self.log.configure(state="normal")
        self.log.delete("1.0", "end")
        self.log.configure(state="disabled")

    # ------------------------------------------------------------ 选择
    def pick_file(self):
        path = filedialog.askopenfilename(
            title="选择 .m3u8 文件",
            filetypes=[("HLS 播放列表", "*.m3u8"), ("所有文件", "*.*")])
        if path:
            self.load(path)

    def pick_dir(self):
        path = filedialog.askdirectory(title="选择下载文件夹（含 .m3u8 的那一层）")
        if path:
            self.load(path)

    def pick_out(self):
        cur = self.ent_out.get()
        init_dir = os.path.dirname(cur) if cur else ""
        path = filedialog.asksaveasfilename(
            title="保存为", defaultextension=".mp4",
            initialdir=init_dir or None,
            initialfile=os.path.basename(cur) if cur else "",
            filetypes=[("MP4 视频", "*.mp4")])
        if path:
            self.ent_out.set(path)

    def open_dir(self):
        target = self.last_out or self.ent_out.get()
        if not target:
            return
        d = os.path.dirname(target) if os.path.isfile(target) else target
        if os.path.isdir(d):
            os.startfile(d)  # noqa: S606

    # ------------------------------------------------------------ 拖放
    def enable_drop(self, paths):
        """由启动器通过命令行传入的第一个路径。"""
        if paths:
            self.load(paths[0])

    # ------------------------------------------------------------ 载入
    def load(self, path: str):
        path = (path or "").strip().strip('"')
        if not path:
            self._status("请先选择源文件。", P["burgundy"])
            return
        if self.busy:
            return
        self.ent_src.set(path)
        self.log_clear()
        self.sl("→ 检测：" + path)
        self._status("正在检测…", P["accent"])
        self.progress.set(0, indeterminate=True)
        self.btn_load.set_enabled(False)
        self.btn_go.set_enabled(False)
        threading.Thread(target=self._analyze_worker, args=(path,), daemon=True).start()

    def _analyze_worker(self, path):
        try:
            a = C.analyze(path, self.ffmpeg, log=lambda t: self.sl(t))
            self.q.put(("analysis", a))
        except Exception as e:  # noqa: BLE001
            self.q.put(("analysis_err", f"{type(e).__name__}: {e}",
                        traceback.format_exc()))

    def _on_analysis(self, a: C.Analysis):
        self.analysis = a
        self.progress.set(0, indeterminate=False)
        self.stat_vars["segs"].configure(text=f"{len(a.segments)}")
        self.stat_vars["dur"].configure(text=C.human_duration(a.total_duration))
        self.stat_vars["size"].configure(text=C.human_size(a.total_size))

        bits = []
        if a.video:
            bits.append(f"画面 {a.width}×{a.height} {a.video}" +
                        (f" {a.fps:g}fps" if a.fps else ""))
        if a.audio:
            bits.append(f"声音 {a.audio}")
        bits.append("远端流" if a.kind == "remote" else "本地分片")
        self.lbl_detail.configure(text="   ·   ".join(bits) if bits else "")

        warns = list(a.notes)
        hard = bool(a.missing or a.encrypted)
        if a.missing:
            warns.insert(0, f"缺 {len(a.missing)} 个分片（例：{os.path.basename(a.missing[0])}），"
                            f"转换会中断。")
        if a.encrypted:
            warns.insert(0, f"播放列表已加密（{a.encrypted}），需要解密后处理。")
        self.lbl_warn.configure(text="\n".join("⚠ " + w for w in warns),
                                fg=P["danger"] if hard else P["muted"])

        if not self.ent_out.get():
            self.ent_out.set(C.default_output(a.entry))
        self.log_append(f"播放列表：{a.playlist}")
        self.log_append(f"分片 {len(a.segments)} 个，合计 {C.human_duration(a.total_duration)}，"
                        f"{C.human_size(a.total_size)}")

        ok = a.ok and not a.encrypted
        self.btn_load.set_enabled(True)
        self.btn_go.set_enabled(ok)
        if ok:
            self.last_out = self.ent_out.get()
            self._status("检测完成，可以转换。", P["forest"])
        else:
            self._status("检测到问题，暂不能转换。", P["danger"])
        if self._autostart and ok:
            self._autostart = False
            self.root.after(200, self.start)

    # ------------------------------------------------------------ 转换
    def start(self):
        if self.busy:
            return
        a = self.analysis
        if not a:
            self._status("请先检测源文件。", P["burgundy"])
            return
        out = self.ent_out.get()
        if not out:
            out = C.default_output(a.entry)
            self.ent_out.set(out)
        if not out.lower().endswith(".mp4"):
            out += ".mp4"
            self.ent_out.set(out)
        if os.path.exists(out):
            if not messagebox.askyesno(
                    "文件已存在",
                    f"目标文件已存在：\n{out}\n\n要覆盖吗？",
                    parent=self.root):
                self._status("已取消（目标文件存在）。", P["muted"])
                return

        opts = C.Options(reencode=self.tg_reencode.get())
        self.cancel_event.clear()
        self.busy = True
        self._t0 = time.time()
        self.btn_go.configure_text("转换中…")
        self.btn_go.set_enabled(False)
        self.btn_load.set_enabled(False)
        self.btn_out.set_enabled(False)
        self.btn_cancel.set_enabled(True)
        self.progress.set(0)
        self._status("转换中…" if not opts.reencode else "重新编码中（较慢）…", P["accent"])
        self.log_append("")
        self.log_append("——— 开始转换 ———")

        threading.Thread(target=self._convert_worker, args=(a, out, opts),
                         daemon=True).start()

    def _convert_worker(self, a, out, opts):
        res = C.convert(
            self.ffmpeg, a, out, opts,
            on_progress=lambda f, s, t: self.q.put(("prog", f, s, t)),
            on_log=lambda line: self.q.put(("log", line)),
            cancel=self.cancel_event)
        self.q.put(("done", res))

    def _on_done(self, res: C.Result):
        self.busy = False
        self.btn_go.configure_text("开始转换")
        self.btn_load.set_enabled(True)
        self.btn_out.set_enabled(True)
        self.btn_cancel.set_enabled(False)
        if res.ok:
            self.last_out = res.out_path
            self.progress.set(1.0)
            self.lbl_eta.configure(text="")
            dur = C.human_duration(res.duration)
            self._status(f"完成 · {C.human_size(res.size)} · {dur} · 用时 {res.elapsed:.1f}s",
                         P["forest"])
            self.log_append(f"✔ 已生成：{res.out_path}")
            self.log_append(f"  {C.human_size(res.size)} / {dur} / 用时 {res.elapsed:.1f}s")
            self.btn_go.set_enabled(True)
            self.btn_open.configure_text("打开目录")
            self.btn_open.set_enabled(True)
        else:
            self.progress.set(0)
            self.lbl_eta.configure(text="")
            self._status(res.message or "转换失败。", P["danger"])
            self.log_append("✘ " + (res.message or "转换失败。"))
            if res.stderr_tail:
                self.log_append(res.stderr_tail)
            self.btn_go.set_enabled(True)

    def cancel(self):
        if not self.busy:
            return
        self.cancel_event.set()
        self._status("正在取消…", P["burgundy"])

    # ------------------------------------------------------------ 状态
    def _status(self, text, color=None):
        self.lbl_status.configure(text=text, fg=color or P["muted"])

    # ------------------------------------------------------------ 消息泵
    def _poll(self):
        try:
            n = 0
            while n < 400:
                kind, *rest = self.q.get_nowait()
                n += 1
                if kind == "log":
                    self.log_append(rest[0])
                elif kind == "prog":
                    f, s, t = rest
                    self.progress.set(f)
                    el = time.time() - self._t0
                    eta = ""
                    if f > 0.01:
                        total_est = el / f
                        eta = f"{C.human_duration(s)} / {C.human_duration(t)}"
                        left = max(0, total_est - el)
                        eta += f"   剩余约 {C.human_duration(left)}"
                    self.lbl_eta.configure(text=eta)
                elif kind == "analysis":
                    self._on_analysis(rest[0])
                elif kind == "analysis_err":
                    msg, tb = rest[0], rest[1]
                    self.progress.set(0, indeterminate=False)
                    self.btn_load.set_enabled(True)
                    self.btn_go.set_enabled(False)
                    self._status(msg, P["danger"])
                    self.lbl_detail.configure(text="")
                    self.lbl_warn.configure(text="")
                    for k in self.stat_vars:
                        self.stat_vars[k].configure(text="—")
                    self.log_append("✘ " + msg)
                    if os.environ.get("M3U8MP4_DEBUG"):
                        self.log_append(tb)
                elif kind == "done":
                    self._on_done(rest[0])
        except queue.Empty:
            pass
        except Exception:
            pass
        self.root.after(self.POLL_MS, self._poll)


# ------------------------------------------------------------------ 命令行模式
def run_cli(paths, out_dir=None, reencode=False):
    ff = C.find_ffmpeg()
    try:  # 控制台/管道编码不可控时，宁可变问号也不要抛异常
        sys.stdout.reconfigure(errors="replace")
        sys.stderr.reconfigure(errors="replace")
    except Exception:
        pass
    if not ff:
        print("找不到 ffmpeg，请把 ffmpeg.exe 放到 bin/ 目录。")
        return 2
    bad = 0
    for p in paths:
        print(f"\n=== {p}")
        try:
            a = C.analyze(p, ff)
        except Exception as e:  # noqa: BLE001
            print("解析失败:", e)
            bad += 1
            continue
        print(f"分片 {len(a.segments)} / {C.human_duration(a.total_duration)} / "
              f"{C.human_size(a.total_size)} / {a.video} {a.width}x{a.height} / 缺 {len(a.missing)}")
        if not a.ok or a.encrypted:
            print("跳过：分片缺失或已加密。")
            bad += 1
            continue
        out = C.default_output(p)
        if out_dir:
            out = os.path.join(out_dir, os.path.basename(out))
        last = [0.0]

        def prog(f, s, t):
            now = time.time()
            if now - last[0] > 1.0 or f >= 1.0:
                last[0] = now
                print(f"\r  {f * 100:5.1f}%  {C.human_duration(s)} / {C.human_duration(t)}",
                      end="", flush=True)

        res = C.convert(ff, a, out, C.Options(reencode=reencode), on_progress=prog)
        print()
        if res.ok:
            print(f"[OK] {res.out_path}  {C.human_size(res.size)}  {res.elapsed:.1f}s")
        else:
            print(f"[FAIL] {res.message}")
            if res.stderr_tail:
                print(res.stderr_tail)
            bad += 1
    return 0 if bad == 0 else 1


# ------------------------------------------------------------------ 入口
def main(argv):
    args = [a for a in argv[1:] if not a.startswith("-")]
    flags = {a for a in argv[1:] if a.startswith("-")}

    # DPI 感知必须在建窗口之前设置，否则会被 Windows 位图拉伸而发虚
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.shcore.SetProcessDpiAwareness(1)
        except Exception:
            pass

    if "--cli" in flags or "-c" in flags:
        out_dir = None
        for i, a in enumerate(argv):
            if a in ("--out", "-o") and i + 1 < len(argv):
                out_dir = argv[i + 1]
        args = [a for a in args if a != out_dir]
        if not args:
            print("用法: m3u8_to_mp4.py --cli <m3u8 或 文件夹> [...]")
            return 2
        return run_cli(args, out_dir, reencode="--reencode" in flags)

    root = tk.Tk()
    app = App(root, initial=args[0] if args else None,
              autostart=("--now" in flags))
    root.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
