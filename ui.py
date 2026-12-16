"""Codex Auto Pilot Windows 控制台。只有主线程操作 Tk 控件。"""

import queue
import threading
import tkinter as tk
from itertools import groupby
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageTk

from artwork import banner, gauge, metric_icon

VERSION = "0.4.0-preview.1"


def compact_activity(rows):
    grouped = []
    for _, events in groupby(rows, key=lambda event: event[1:]):
        stamp, tid, state, reason = next(events)
        extra = sum(1 for _ in events)
        if extra:
            reason = f"连续 {extra + 1} 次  ·  {reason}"
        grouped.append((stamp, tid, state, reason))
        if len(grouped) == 8:
            break
    return grouped


def pilot_icon():
    image = Image.new("RGBA", (128, 128))
    draw = ImageDraw.Draw(image)
    draw.rounded_rectangle((0, 0, 127, 127), 32, fill="#2563eb")
    draw.polygon([(27, 96), (64, 22), (101, 96), (64, 78)], fill="white")
    draw.polygon([(64, 22), (101, 96), (64, 78)], fill="#bfdbfe")
    return image


def check_image(size, selected, dark):
    image = Image.new("RGBA", (64, 64))
    pen = ImageDraw.Draw(image)
    if selected:
        pen.rounded_rectangle((0, 0, 63, 63), 14, fill="#3478f6" if dark else "#2563eb")
        pen.line([(14, 32), (27, 45), (51, 18)], fill="white", width=8, joint="curve")
    else:
        pen.rounded_rectangle(
            (1, 1, 62, 62),
            14,
            outline="#8296ba" if dark else "#94a8c7",
            fill="#192a47" if dark else "white",
            width=5,
        )
    return ImageTk.PhotoImage(image.resize((size, size), Image.Resampling.LANCZOS))


def window_label(minutes):
    if not isinstance(minutes, (int, float)) or minutes <= 0:
        return "当前周期"
    for unit, label in ((1440, "天"), (60, "小时"), (1, "分钟")):
        if minutes % unit == 0:
            return f"{minutes // unit:g} {label}"
    return f"{minutes:g} 分钟"


class Dashboard:
    def __init__(self, root, service):
        self.root = root
        self.service = service
        self.events = queue.SimpleQueue()
        self.icon = None
        self.sessions = {}
        self.logs = []
        self.enabled = tk.BooleanVar()
        self.filter_session = tk.StringVar()
        self.filter_log = tk.StringVar()
        self.texts = []
        self.toggles = {}
        self.numbers = {}
        self.editors = {}
        self.style = ttk.Style(root)
        self.style.theme_use("clam")
        self.logo = ImageTk.PhotoImage(
            pilot_icon().resize((36, 36), Image.Resampling.LANCZOS)
        )
        root.iconphoto(True, self.logo)
        size = max(16, round(root.winfo_fpixels("12p")))
        self.checks = [
            check_image(size, checked, dark)
            for dark in (False, True)
            for checked in (False, True)
        ]
        for name, (empty, tick) in (
            ("Pilot", self.checks[:2]),
            ("Night", self.checks[2:]),
        ):
            self.style.element_create(
                name + ".indicator",
                "image",
                empty,
                ("selected", tick),
                width=size + 7,
                sticky="w",
            )
        root.title("Codex Auto Pilot  ·  " + VERSION)
        root.minsize(760, 540)
        root.geometry(
            f"{min(1100, root.winfo_screenwidth() - 50)}x{min(780, root.winfo_screenheight() - 90)}"
        )
        root.protocol("WM_DELETE_WINDOW", self.hide)

        header = ttk.Frame(root, padding=(22, 15), style="Panel.TFrame")
        header.pack(fill="x")
        ttk.Label(header, image=self.logo, style="Panel.TLabel").pack(
            side="left", padx=(0, 10)
        )
        self.brand = ttk.Label(header, text="Codex Auto Pilot", style="Title.TLabel")
        self.brand.pack(side="left", padx=(0, 18))
        self.nav = []
        for index, title in enumerate(("运行总览", "会话管理", "运行日志", "设置")):
            button = ttk.Button(
                header,
                text=title,
                style="Nav.TButton",
                width=7,
                command=lambda i=index: self.tabs.select(i),
            )
            button.pack(side="left", padx=2)
            self.nav.append(button)
        ttk.Button(
            header, text="退出", command=self.exit, width=4, style="Nav.TButton"
        ).pack(side="right", padx=(7, 0))
        ttk.Button(
            header,
            text="立即检查",
            command=self.check,
            width=8,
            style="Primary.TButton",
        ).pack(side="right")
        ttk.Checkbutton(
            header,
            text="自动恢复",
            variable=self.enabled,
            command=self.toggle,
            style="Header.TCheckbutton",
        ).pack(side="right", padx=12)
        foot = ttk.Frame(root, padding=(23, 9))
        foot.pack(side="bottom", fill="x")
        self.version = ttk.Label(foot, style="Muted.TLabel")
        self.version.pack(side="right")
        self.footer = ttk.Label(
            foot, style="Muted.TLabel", text="关闭窗口后仍可从系统托盘打开。"
        )
        self.footer.pack(side="left")
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=22)
        self.style.layout("TNotebook.Tab", [])
        self.tabs.bind("<<NotebookTabChanged>>", self.select_page)
        root.bind("<Configure>", self.resize, add="+")
        self.compact = None
        self.overview = self.page("运行总览")
        self.build_overview()
        self.build_sessions()
        self.build_logs()
        self.build_settings()
        self.update(initial=True)

    def select_page(self, event=None):
        selected = self.tabs.index("current")
        for i, button in enumerate(self.nav):
            button.configure(
                style="Active.Nav.TButton" if i == selected else "Nav.TButton"
            )

    def resize(self, event):
        if event.widget != self.root or event.width < 100:
            return
        compact = event.height < 675
        if event.width < 970:
            self.brand.pack_forget()
        elif not self.brand.winfo_manager():
            self.brand.pack(side="left", padx=(0, 18), before=self.nav[0])
        if self.compact != compact:
            self.compact = compact
            self.hero.configure(height=78 if compact else 116)
            self.metrics.pack_configure(pady=8 if compact else 14)
            for card in self.cards:
                card.configure(padding=(9, 4) if compact else (13, 12))
            self.page_quota(0)
            self.recent_panel.pack_configure(pady=(8 if compact else 14, 0))

    def page(self, title):
        frame = ttk.Frame(self.tabs, padding=(0, 16, 0, 0))
        self.tabs.add(frame, text=title)
        return frame

    def text_box(self, parent, height, readonly=False):
        frame = ttk.Frame(parent, style="Panel.TFrame")
        frame.pack(fill="both" if readonly else "x", expand=readonly, pady=(3, 7))
        box = tk.Text(
            frame,
            height=height,
            wrap="char",
            width=1,
            relief="flat",
            padx=10,
            pady=6,
            borderwidth=0,
            font=("Microsoft YaHei UI", 10),
            spacing3=3,
            state="disabled" if readonly else "normal",
        )
        scroll = ttk.Scrollbar(frame, command=box.yview)

        def scroll_range(start, end):
            scroll.set(start, end)
            if float(start) <= 0 and float(end) >= 1:
                scroll.pack_forget()
            elif not scroll.winfo_manager():
                scroll.pack(side="right", fill="y", before=box)

        box.configure(yscrollcommand=scroll_range)
        box.pack(fill="both", expand=True)
        self.texts.append(box)
        return box

    def build_overview(self):
        self.hero = tk.Canvas(self.overview, height=116, highlightthickness=0, bd=0)
        self.hero.pack(fill="x")
        self.hero.bind("<Configure>", self.draw_banner)
        self.banner_key = None
        self.status = self.diagnostic = ""
        self.metrics = ttk.Frame(self.overview)
        self.metrics.pack(fill="x", pady=14)
        self.cards, self.values, self.symbols = [], [], []
        for i, name in enumerate(
            ("桌面会话", "历史中断", "已验证续跑", "等待恢复", "待核验")
        ):
            self.metrics.columnconfigure(i, weight=1, uniform="metric")
            card = ttk.Frame(self.metrics, style="Card.TFrame", padding=(13, 12))
            card.grid(row=0, column=i, sticky="ew", padx=(10 if i else 0, 0))
            self.cards.append(card)
            symbol = ttk.Label(card, style="Panel.TLabel")
            symbol.pack(side="left", padx=(0, 10))
            self.symbols.append(symbol)
            ttk.Label(card, text=name, style="Caption.TLabel").pack(anchor="w")
            value = ttk.Label(
                card,
                text="—",
                style="Verified.Number.TLabel" if i == 2 else "Number.TLabel",
            )
            value.pack(anchor="w")
            self.values.append(value)

        head = ttk.Frame(self.overview)
        head.pack(fill="x", pady=(0, 7))
        ttk.Label(head, text="账户额度", style="Page.TLabel").pack(side="left")
        self.plan = ttk.Label(head, style="Badge.TLabel", padding=(9, 2))
        self.plan.pack(side="left", padx=10)
        self.pager = ttk.Frame(head)
        for title, delta in (("上一页", -1), ("下一页", 1)):
            ttk.Button(
                self.pager,
                text=title,
                width=6,
                style="Page.TButton",
                command=lambda step=delta: self.page_quota(step),
            ).pack(side="left")
        self.windows = ()
        self.offset = 0
        self.bars = ttk.Frame(self.overview)
        self.bars.pack(fill="x")
        self.recent_panel = ttk.Frame(
            self.overview, style="Card.TFrame", padding=(17, 9)
        )
        self.recent_panel.pack(fill="both", expand=True, pady=(14, 0))
        head = ttk.Frame(self.recent_panel, style="Panel.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="最近动态", style="Section.TLabel").pack(side="left")
        ttk.Button(
            head,
            text="全部日志  ›",
            style="Link.TButton",
            command=lambda: self.tabs.select(2),
        ).pack(side="right")
        ttk.Button(
            head, text="清空日志", style="Link.TButton", command=self.clear_logs
        ).pack(side="right", padx=4)
        self.recent = self.text_box(self.recent_panel, 1, True)
        self.recent.configure(
            padx=0, pady=3, spacing3=10, wrap="none", tabs=(146, 284, 400)
        )
        self.recent.bind("<Configure>", self.fit_activity)

    def fit_activity(self, event):
        self.recent.configure(
            tabs=(125, 234, 342) if event.width < 870 else (148, 292, 425)
        )

    def draw_banner(self, event=None):
        c = self.hero
        w, h = c.winfo_width(), c.winfo_height()
        if w < 100 or h < 30 or not hasattr(self, "dark"):
            return
        key = (w, h, self.dark)
        if self.banner_key != key:
            self.banner_key = key
            self.illustration = ImageTk.PhotoImage(banner(w, h, self.dark))
            c.delete("all")
            c.create_image(0, 0, image=self.illustration, anchor="nw")
        c.delete("copy")
        status, _, stamp = self.status.partition(" · ")
        compact = h < 100
        x = 20 if compact else 26
        y = round(h * 0.35)
        live = status.strip() == "监控中"
        color = "#6bf5dc" if live else "#ffdc91"
        c.create_oval(x, y - 5, x + 10, y + 5, fill=color, outline="", tags="copy")
        title = "正在监控" if live else status.strip()
        size = 13 if compact or len(title) > 15 else 18
        item = c.create_text(
            x + 21,
            y,
            text=title,
            anchor="w",
            fill="white",
            font=("Microsoft YaHei UI", size, "bold"),
            tags="copy",
        )
        if stamp.strip():
            c.create_text(
                c.bbox(item)[2] + 16,
                y + 2,
                text="上次检查  " + stamp.strip(),
                font=("Microsoft YaHei UI", 10),
                fill="#dbeaff",
                anchor="w",
                tags="copy",
            )
        c.create_text(
            x,
            round(h * 0.71),
            text=self.diagnostic or "正在检查服务连接和账户额度…",
            fill="#e5efff",
            font=("Microsoft YaHei UI", 10),
            anchor="w",
            tags="copy",
        )

    def page_quota(self, delta):
        count = (len(self.windows) + 1) // 2
        self.offset = (self.offset + delta) % max(1, count)
        for row in self.bars.winfo_children():
            row.destroy()
        if count > 1:
            self.pager.pack(side="right")
        else:
            self.pager.pack_forget()
        if not self.windows:
            box = ttk.Frame(self.bars, style="Card.TFrame", padding=(20, 18))
            box.pack(fill="x")
            ttk.Label(
                box,
                text="暂时没有额度数据。程序会自动重查，也可以点击「立即检查」。",
                style="Caption.TLabel",
            ).pack(anchor="w")
            return
        for i, (name, mins, used, reset) in enumerate(
            self.windows[2 * self.offset : 2 * self.offset + 2]
        ):
            card = ttk.Frame(
                self.bars, style="Card.TFrame", padding=(14, 7 if self.compact else 14)
            )
            card.pack(side="left", fill="both", expand=True, padx=(10 if i else 0, 0))
            valid = type(used) in (int, float) and 0 <= used <= 100
            size = 66 if self.compact else 88
            ring = tk.Canvas(
                card, width=size, height=size, bg=self.panel, highlightthickness=0, bd=0
            )
            ring.pack(side="left", padx=(0, 15))
            ring.image = ImageTk.PhotoImage(
                gauge(size, used if valid else None, self.dark)
            )
            ring.create_image(0, 0, anchor="nw", image=ring.image)
            ring.create_text(
                size / 2,
                size / 2,
                text=f"{used:g}%" if valid else "—",
                fill=self.ink,
                font=("Segoe UI", 11 if self.compact else 15, "bold"),
            )
            box = ttk.Frame(card, style="Panel.TFrame", width=1)
            box.pack(side="left", fill="both", expand=True)
            label = window_label(mins)
            if label != "当前周期":
                label += "额度"
            ttk.Label(
                box, text=f"{label}   ·   {name}", width=1, style="Section.TLabel"
            ).pack(fill="x", expand=True)
            ttk.Label(
                box,
                text=f"已用 {used:g}%    剩余 {100 - used:g}%" if valid else "用量未知",
                style="Usage.TLabel",
                width=1,
            ).pack(fill="x", expand=True)
            ttk.Label(
                box,
                text=f"重置时间    {reset}" if reset != "—" else "重置时间待确认",
                style="Caption.TLabel",
                width=1,
            ).pack(fill="x", expand=True)

    def show_activity(self, rows):
        box = self.recent
        box.configure(state="normal")
        box.delete("1.0", "end")
        for i, (stamp, tid, state, reason) in enumerate(compact_activity(rows)):
            if i:
                box.insert("end", "\n")
            box.insert("end", stamp + "\t" + (tid or "系统") + "\t", "muted")
            box.insert(
                "end",
                state + "\t",
                "warning"
                if state in ("等待客户端", "需处理", "提交结果未知")
                else "highlight",
            )
            box.insert("end", reason)
        if not rows:
            box.insert(
                "end", "暂无日志。会话中断、自动恢复和连接异常都会记录在这里。", "muted"
            )
        box.configure(state="disabled")

    @staticmethod
    def show_text(box, content):
        if box.get("1.0", "end-1c") == content:
            return
        top = box.yview()[0]
        box.configure(state="normal")
        box.delete("1.0", "end")
        box.insert("end", content)
        box.yview_moveto(top)
        box.configure(state="disabled")

    def theme(self, dark):
        bg, panel, fg, muted, line, accent, selected = (
            (
                "#0e192d",
                "#182841",
                "#f2f6ff",
                "#a8bcda",
                "#304462",
                "#88b7ff",
                "#223f69",
            )
            if dark
            else (
                "#f1f5fc",
                "#ffffff",
                "#132848",
                "#526989",
                "#d8e2f1",
                "#1d58ce",
                "#e3eeff",
            )
        )
        primary = "#2866dd" if dark else "#2563eb"
        font = "Microsoft YaHei UI"
        self.dark, self.panel, self.ink = dark, panel, fg
        self.hero.configure(bg=bg)
        for i, label in enumerate(self.symbols):
            label.image = ImageTk.PhotoImage(metric_icon(i, dark))
            label.configure(image=label.image)
        self.recent.tag_configure("muted", foreground=muted)
        self.recent.tag_configure(
            "highlight", foreground=accent, font=("Microsoft YaHei UI", 10, "bold")
        )
        self.recent.tag_configure(
            "warning",
            foreground="#f6b967" if dark else "#99500d",
            font=(font, 10, "bold"),
        )
        self.root.configure(background=bg)
        s = self.style
        s.configure(
            ".",
            background=bg,
            foreground=fg,
            font=(font, 10),
            fieldbackground=panel,
            bordercolor=line,
            lightcolor=line,
            darkcolor=line,
            arrowcolor=fg,
            insertcolor=fg,
            selectbackground=selected,
            selectforeground=fg,
        )
        s.configure("Panel.TFrame", background=panel)
        name = "NightCard" if dark else "DayCard"
        if name not in s.element_names():
            tile = Image.new("RGB", (108, 108), bg)
            ImageDraw.Draw(tile).rounded_rectangle(
                (0, 0, 107, 107), 34, fill=panel, outline=line, width=2
            )
            texture = ImageTk.PhotoImage(
                tile.resize((36, 36), Image.Resampling.LANCZOS)
            )
            setattr(self, name, texture)
            s.element_create(name, "image", texture, border=14, sticky="nsew")
        s.layout("Card.TFrame", [(name, {"sticky": "nsew"})])
        s.configure("Card.TFrame", background=panel)
        s.configure("Panel.TLabel", background=panel)
        s.configure("Title.TLabel", font=("Segoe UI", 14, "bold"), background=panel)
        s.configure("Page.TLabel", font=(font, 12, "bold"))
        s.configure("Section.TLabel", font=(font, 11, "bold"), background=panel)
        s.configure("Status.TLabel", font=(font, 11, "bold"), foreground=accent)
        s.configure("Muted.TLabel", foreground=muted, font=(font, 9))
        s.configure(
            "Caption.TLabel", foreground=muted, background=panel, font=(font, 9)
        )
        s.configure(
            "Number.TLabel",
            font=("Segoe UI", 18, "bold"),
            foreground=fg,
            background=panel,
        )
        s.configure("Verified.Number.TLabel", foreground=accent)
        s.configure(
            "Usage.TLabel", font=(font, 10, "bold"), foreground=accent, background=panel
        )
        s.configure(
            "Badge.TLabel",
            font=(font, 9, "bold"),
            foreground=accent,
            background=selected,
        )
        s.configure(
            "TNotebook",
            borderwidth=0,
            tabmargins=0,
            bordercolor=bg,
            lightcolor=bg,
            darkcolor=bg,
        )
        s.configure("TNotebook.Tab", padding=(20, 8), font=(font, 10, "bold"), expand=0)
        s.map(
            "TNotebook.Tab",
            expand=[("selected", 0)],
            padding=[("selected", (20, 8))],
            **{
                name: [("selected", primary), ("active", selected), ("!selected", bg)]
                for name in ("background", "bordercolor", "lightcolor", "darkcolor")
            },
            foreground=[
                ("selected", "white"),
                ("active", accent),
                ("!selected", muted),
            ],
        )
        for style, fill, color, edge, hover in (
            ("TButton", panel, fg, line, selected),
            ("Primary.TButton", primary, "white", primary, "#194fca"),
            ("Link.TButton", panel, accent, panel, selected),
            ("Nav.TButton", panel, muted, panel, selected),
            ("Active.Nav.TButton", selected, accent, selected, selected),
            ("Page.TButton", bg, accent, bg, selected),
        ):
            s.configure(
                style,
                background=fill,
                foreground=color,
                bordercolor=edge,
                lightcolor=fill,
                darkcolor=fill,
                padding=(6, 3) if style in ("Link.TButton", "Page.TButton") else (7, 6),
                relief="flat",
            )
            s.map(
                style,
                background=[("active", hover)],
                bordercolor=[("active", hover)],
                lightcolor=[("active", hover)],
                darkcolor=[("active", hover)],
            )
        indicator = "Night.indicator" if dark else "Pilot.indicator"
        s.layout(
            "TCheckbutton",
            [
                (
                    "Checkbutton.padding",
                    {
                        "sticky": "nswe",
                        "children": [
                            (indicator, {"side": "left", "sticky": "w"}),
                            (
                                "Checkbutton.focus",
                                {
                                    "side": "left",
                                    "children": [
                                        ("Checkbutton.label", {"sticky": "nswe"})
                                    ],
                                },
                            ),
                        ],
                    },
                )
            ],
        )
        for name, fill in (("TCheckbutton", bg), ("Header.TCheckbutton", panel)):
            s.configure(name, background=fill, padding=(2, 4))
            s.map(name, background=[("active", fill)], foreground=[("active", accent)])
        for name in ("TEntry", "TSpinbox"):
            s.configure(
                name, padding=6, bordercolor=line, lightcolor=panel, darkcolor=panel
            )
            s.map(name, bordercolor=[("focus", accent)])
        s.configure(
            "Horizontal.TProgressbar",
            background=primary,
            troughcolor=selected,
            bordercolor=selected,
            lightcolor=primary,
            darkcolor=primary,
            thickness=7,
        )
        s.configure(
            "Vertical.TScrollbar",
            background=line,
            troughcolor=panel,
            arrowcolor=muted,
            bordercolor=panel,
            lightcolor=line,
            darkcolor=line,
            arrowsize=12,
        )
        s.configure(
            "Treeview",
            background=panel,
            rowheight=max(36, int(self.root.winfo_fpixels("24p"))),
        )
        s.configure(
            "Treeview.Heading",
            padding=7,
            background=selected,
            foreground=fg,
            bordercolor=selected,
            lightcolor=selected,
            darkcolor=selected,
            font=(font, 10, "bold"),
        )
        s.map("Treeview.Heading", background=[("active", selected)])
        s.map(
            "Treeview",
            background=[("selected", selected)],
            foreground=[("selected", fg)],
        )
        self.tree.tag_configure("stripe", background="#1c2e49" if dark else "#f8faff")
        for box in self.texts:
            box.configure(
                bg=panel,
                fg=fg,
                insertbackground=fg,
                selectbackground=selected,
                selectforeground=fg,
            )
        self.draw_banner()
        self.page_quota(0)

    def build_sessions(self):
        tab = self.page("会话管理")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(0, 8))
        ttk.Label(row, text="搜索会话、目录或状态").pack(side="left", padx=(0, 8))
        ttk.Entry(row, textvariable=self.filter_session).pack(
            side="left", expand=True, fill="x"
        )
        self.filter_session.trace_add("write", lambda *_: self.draw_sessions())
        actions = ttk.Frame(tab)
        actions.pack(side="bottom", fill="x", pady=(6, 0))
        self.use = tk.BooleanVar()
        self.priority = tk.StringVar(value="0")
        ttk.Checkbutton(actions, text="允许自动恢复", variable=self.use).pack(
            side="left"
        )
        ttk.Label(actions, text="优先级").pack(side="left", padx=(15, 5))
        ttk.Spinbox(actions, from_=0, to=100, width=6, textvariable=self.priority).pack(
            side="left"
        )
        ttk.Button(
            actions,
            text="保存所选会话",
            command=self.save_session,
            style="Primary.TButton",
        ).pack(side="right")
        self.detail = self.text_box(tab, 3)
        self.detail.master.pack_configure(side="bottom")
        self.show_text(self.detail, "选择会话查看完整路径、会话 ID 和诊断信息。")
        columns = {
            "name": ("会话", 210),
            "state": ("状态", 118),
            "enabled": ("自动恢复", 85),
            "due": ("预计检查时间", 158),
            "priority": ("优先级", 72),
            "cwd": ("项目目录", 200),
        }
        self.tree = ttk.Treeview(
            tab, columns=list(columns), show="headings", selectmode="browse", height=6
        )
        for key, (title, width) in columns.items():
            self.tree.heading(key, text=title)
            self.tree.column(
                key,
                width=width,
                minwidth=60,
                anchor="w" if key in ("name", "cwd") else "center",
            )
        scroll = ttk.Scrollbar(tab, command=self.tree.yview)
        self.tree.configure(yscrollcommand=scroll.set)
        scroll.pack(side="right", fill="y")
        self.tree.pack(fill="both", expand=True)
        self.tree.bind("<<TreeviewSelect>>", self.select)

    def draw_sessions(self):
        query = self.filter_session.get().strip().casefold()
        visible = {
            key: item
            for key, item in self.sessions.items()
            if query in " ".join(map(str, item.values())).casefold()
        }
        for key in self.tree.get_children():
            if key not in visible:
                self.tree.delete(key)
        for i, (key, item) in enumerate(visible.items()):
            values = [item[k] for k in self.tree["columns"]]
            values[2] = "✓ 已开启" if item["enabled"] else "已关闭"
            tags = ("stripe",) if i % 2 else ()
            if self.tree.exists(key):
                self.tree.item(key, values=values, tags=tags)
                self.tree.move(key, "", i)
            else:
                self.tree.insert("", "end", iid=key, values=values, tags=tags)
        self.select(reset=False)

    def select(self, event=None, reset=True):
        selected = self.tree.selection()
        item = self.sessions.get(selected[0]) if selected else None
        if item:
            if reset:
                self.use.set(item["enabled"])
                self.priority.set(item["priority"])
            self.show_text(
                self.detail,
                f"{item['name']}  ·  {item['id']}\n{item['cwd']}\n{item['reason']}",
            )
        else:
            self.show_text(self.detail, "选择会话查看完整路径、会话 ID 和诊断信息。")

    def save_session(self):
        selected = self.tree.selection()
        if not selected:
            return messagebox.showinfo("会话管理", "请先选择会话。")
        try:
            value = self.number(self.priority, 0, 100, "优先级")
            self.service.session(selected[0], self.use.get(), value)
            self.update()
            self.footer.configure(text="已保存所选会话的恢复设置")
        except Exception as exc:
            self.error(exc)

    def build_logs(self):
        tab = self.page("运行日志")
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(0, 8))
        ttk.Label(row, text="搜索日志（用空格分隔关键词）").pack(
            side="left", padx=(0, 8)
        )
        ttk.Entry(row, textvariable=self.filter_log).pack(
            side="left", expand=True, fill="x"
        )
        ttk.Button(
            row, text="导出筛选结果", command=self.export, style="Primary.TButton"
        ).pack(side="right", padx=(10, 0))
        ttk.Button(row, text="清空日志", command=self.clear_logs).pack(
            side="right", padx=(10, 0)
        )
        panel = ttk.Frame(tab, style="Card.TFrame", padding=(14, 9))
        panel.pack(fill="both", expand=True)
        self.log_summary = ttk.Label(panel, style="Section.TLabel")
        self.log_summary.pack(anchor="w", padx=9, pady=(5, 6))
        self.log_box = self.text_box(panel, 10, True)
        self.log_box.configure(spacing3=8)
        self.filter_log.trace_add("write", lambda *_: self.draw_logs())

    def filtered(self):
        words = self.filter_log.get().casefold().split()
        return "\n".join(
            line for line in self.logs if all(w in line.casefold() for w in words)
        )

    def draw_logs(self):
        empty = "没有匹配的日志" if self.logs else "暂无日志"
        content = self.filtered()
        self.log_summary.configure(
            text=f"运行记录   ·   {len(content.splitlines())} 条"
        )
        self.show_text(self.log_box, content or empty)

    def clear_logs(self):
        if not self.logs:
            self.footer.configure(text="日志已经是空的。")
            return
        if not messagebox.askyesno(
            "清空日志",
            "要清空全部运行日志吗？\n\n包括筛选条件以外的记录。清空后无法撤销。\n等待中的任务、恢复记录和设置会保留。",
            parent=self.root,
            default="no",
        ):
            return
        try:
            self.service.clear_logs()
            self.filter_log.set("")
            self.update()
            self.footer.configure(text="已清空运行日志，恢复任务和设置已保留。")
        except Exception as exc:
            self.error(exc)

    def export(self):
        content = self.filtered()
        if not content:
            return messagebox.showinfo("运行日志", "没有可导出的记录。")
        target = filedialog.asksaveasfilename(
            defaultextension=".txt",
            initialfile="AutoPilot-日志.txt",
            filetypes=[("文本文件", "*.txt")],
        )
        if target:
            try:
                Path(target).write_text(content + "\n", encoding="utf-8-sig")
                self.footer.configure(text="已导出当前筛选结果")
            except OSError as exc:
                self.error(exc)

    def build_settings(self):
        tab = self.page("设置")
        ttk.Button(
            tab, text="保存设置", command=self.save_settings, style="Primary.TButton"
        ).pack(side="bottom", anchor="e")
        options = ttk.Frame(tab, style="Card.TFrame", padding=(16, 10))
        options.pack(fill="x", pady=(0, 12))
        row = ttk.Frame(options, style="Panel.TFrame")
        row.pack(fill="x", pady=(0, 6))
        for key, title in (
            ("autostart", "登录时启动"),
            ("launch", "恢复时允许启动 Codex"),
            ("goals", "恢复原 Goal"),
            ("dark", "深色模式"),
        ):
            self.toggles[key] = tk.BooleanVar()
            ttk.Checkbutton(
                row, text=title, variable=self.toggles[key], style="Header.TCheckbutton"
            ).pack(side="left", padx=(0, 20))
        row = ttk.Frame(options, style="Panel.TFrame")
        row.pack(fill="x")
        for key, title, lo, hi in (
            ("interval", "检查间隔（秒）", 10, 86400),
            ("concurrency", "最大并发恢复数", 1, 16),
        ):
            var = tk.StringVar()
            self.numbers[key] = (var, lo, hi, title)
            ttk.Label(row, text=title, style="Panel.TLabel").pack(side="left")
            ttk.Spinbox(row, from_=lo, to=hi, width=8, textvariable=var).pack(
                side="left", padx=(6, 20)
            )
        for key, title in (
            ("message", "普通会话恢复消息"),
            ("include", "仅监控这些项目（每行一个路径，留空不限）"),
            ("exclude", "排除这些项目（每行一个路径）"),
        ):
            ttk.Label(tab, text=title, style="Page.TLabel").pack(anchor="w")
            self.editors[key] = self.text_box(tab, 1)
            self.editors[key].master.pack_configure(fill="both", expand=True)

    @staticmethod
    def number(var, lo, hi, title):
        try:
            value = int(var.get())
            if lo <= value <= hi:
                return value
        except ValueError:
            pass
        raise ValueError(f"{title} 请输入 {lo} 到 {hi} 之间的整数")

    def save_settings(self):
        try:
            options = {key: var.get() for key, var in self.toggles.items()}
            options.update(
                {key: self.number(*spec) for key, spec in self.numbers.items()}
            )
            options.update(
                {
                    key: box.get("1.0", "end-1c").strip()
                    for key, box in self.editors.items()
                }
            )
            if not options["message"]:
                raise ValueError("普通会话恢复消息不能为空")
            self.service.configure(**options)
            self.theme(options["dark"])
            self.footer.configure(text="设置已保存")
        except Exception as exc:
            self.error(exc)

    def toggle(self):
        try:
            self.service.configure(enabled=self.enabled.get())
            self.update()
        except Exception as exc:
            self.enabled.set(not self.enabled.get())
            self.error(exc)

    def check(self):
        try:
            self.service.refresh()
            self.footer.configure(text="已请求后台检查额度与会话")
        except Exception as exc:
            self.error(exc)

    def error(self, exc):
        messagebox.showerror("操作失败", str(exc), parent=self.root)

    def update(self, initial=False):
        snap = self.service.snapshot()
        settings = snap["settings"]
        self.enabled.set(settings["enabled"])
        if initial:
            self.theme(settings["dark"])
            for key, var in self.toggles.items():
                var.set(settings[key])
            for key, spec in self.numbers.items():
                spec[0].set(settings[key])
            for key, box in self.editors.items():
                box.insert("1.0", settings[key])
        info = snap.get("diagnostic", "")
        if self.status != snap["status"] or self.diagnostic != info:
            self.status, self.diagnostic = snap["status"], info
            self.draw_banner()
        self.version.configure(
            text="   ·   ".join(t for t in ("v" + VERSION, snap["version"]) if t)
        )
        for label, value in zip(self.values, snap["stats"]):
            label.configure(text=value)
        self.plan.configure(text=snap["plan"])
        if self.windows != snap["windows"]:
            self.windows = snap["windows"]
            self.page_quota(0)
        sessions = {item["id"]: dict(item) for item in snap["sessions"]}
        if self.sessions != sessions or list(self.sessions) != list(sessions):
            self.sessions = sessions
            self.draw_sessions()
        if initial or snap["logs"] != self.logs:
            self.logs = list(snap["logs"])
            self.show_activity(snap.get("activity", []))
            self.draw_logs()

    def poll(self):
        try:
            self.update()
        except Exception as exc:
            self.footer.configure(text=f"读取运行状态失败 · {exc}")
        self.root.after(2000, self.poll)

    def hide(self):
        if self.icon:
            self.root.withdraw()
        else:
            self.root.iconify()

    def show(self):
        self.root.deiconify()
        self.root.lift()
        self.root.focus_force()

    def exit(self):
        try:
            self.service.stop()
        finally:
            if self.icon:
                self.icon.stop()
            self.root.destroy()

    def tray(self):
        try:
            import pystray

            image = pilot_icon()
            menu = pystray.Menu(
                pystray.MenuItem(
                    "打开管理面板", lambda: self.events.put(self.show), default=True
                ),
                pystray.MenuItem("立即检查", lambda: self.events.put(self.check)),
                pystray.MenuItem("退出", lambda: self.events.put(self.exit)),
            )
            icon = pystray.Icon("CodexAutoPilot", image, "Codex Auto Pilot", menu)

            def ready(active):
                active.visible = True
                self.events.put(lambda: self.tray_ready(active))

            icon.run(setup=ready)
        except (ImportError, OSError):
            # 托盘不可用时回到正常窗口，用户仍能退出。
            pass
        finally:
            self.events.put(self.tray_failed)

    def tray_ready(self, icon):
        self.icon = icon
        self.footer.configure(
            text="关闭窗口后继续在系统托盘运行。点击「退出」停止服务。"
        )

    def tray_failed(self):
        self.icon = None
        self.show()
        self.footer.configure(
            text="系统托盘不可用，关闭窗口将最小化。点击「退出」停止服务。"
        )

    def dispatch(self):
        quit_event = getattr(self.service, "quit_event", None)
        if quit_event is not None and quit_event.is_set():
            self.exit()
            return
        try:
            while True:
                action = self.events.get_nowait()
                action()
                if action == self.exit:
                    return
        except queue.Empty:
            self.root.after(200, self.dispatch)


def run(service, hidden=False, smoke=False):
    root = tk.Tk()
    if hidden or smoke:
        root.withdraw()
    dashboard = Dashboard(root, service)
    if smoke:
        root.after(1000, dashboard.exit)
    else:
        threading.Thread(target=dashboard.tray, daemon=True).start()
        root.after(
            5000, lambda: dashboard.tray_failed() if not dashboard.icon else None
        )
        root.after(200, dashboard.dispatch)
        root.after(2000, dashboard.poll)
    root.mainloop()
