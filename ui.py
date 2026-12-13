"""Codex Auto Pilot Windows 控制台。只有主线程操作 Tk 控件。"""

import queue
import threading
import tkinter as tk
from pathlib import Path
from tkinter import filedialog, messagebox, ttk

from PIL import Image, ImageDraw, ImageTk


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
        root.title("Codex Auto Pilot")
        root.minsize(760, 540)
        root.geometry(
            f"{min(1060, root.winfo_screenwidth() - 50)}x{min(740, root.winfo_screenheight() - 90)}"
        )
        root.protocol("WM_DELETE_WINDOW", self.hide)

        header = ttk.Frame(root, padding=(24, 14), style="Panel.TFrame")
        header.pack(fill="x")
        ttk.Label(header, image=self.logo, style="Panel.TLabel").pack(
            side="left", padx=(0, 11)
        )
        ttk.Label(header, text="Codex Auto Pilot", style="Title.TLabel").pack(
            side="left"
        )
        ttk.Button(header, text="退出", command=self.exit, width=6).pack(
            side="right", padx=(10, 0)
        )
        ttk.Button(
            header,
            text="立即检查",
            command=self.check,
            width=9,
            style="Primary.TButton",
        ).pack(side="right")
        ttk.Checkbutton(
            header,
            text="全局自动恢复",
            variable=self.enabled,
            command=self.toggle,
            style="Header.TCheckbutton",
        ).pack(side="right", padx=10)
        self.footer = ttk.Label(
            root,
            padding=(24, 10),
            style="Muted.TLabel",
            text="关闭窗口后可在系统托盘中打开管理面板。",
        )
        self.footer.pack(side="bottom", fill="x")
        self.tabs = ttk.Notebook(root)
        self.tabs.pack(fill="both", expand=True, padx=24, pady=(12, 0))
        self.overview = self.page("运行总览")
        self.build_overview()
        self.build_sessions()
        self.build_logs()
        self.build_settings()
        self.update(initial=True)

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
        bar = ttk.Frame(self.overview)
        bar.pack(fill="x")
        self.status = ttk.Label(bar, style="Status.TLabel", wraplength=500)
        self.status.pack(side="left")
        self.version = ttk.Label(bar, style="Muted.TLabel")
        self.version.pack(side="right")
        self.diagnostic = ttk.Label(self.overview, style="Muted.TLabel")
        self.diagnostic.pack(fill="x", pady=(2, 8))
        metrics = ttk.Frame(self.overview)
        metrics.pack(fill="x")
        self.values = []
        for i, name in enumerate(
            ("监控会话", "中断事件", "已验证续跑", "等待中", "待核验")
        ):
            metrics.columnconfigure(i, weight=1, uniform="metric")
            card = ttk.Frame(metrics, style="Panel.TFrame", padding=(16, 8))
            card.grid(row=0, column=i, sticky="ew", padx=(10 if i else 0, 0))
            ttk.Label(card, text=name, style="Caption.TLabel").pack(anchor="w")
            value = ttk.Label(
                card,
                style="Verified.Number.TLabel" if i == 2 else "Number.TLabel",
                text="—",
            )
            value.pack(anchor="w")
            self.values.append(value)
        panel = ttk.Frame(self.overview, style="Panel.TFrame", padding=(18, 11))
        panel.pack(fill="x", pady=12)
        head = ttk.Frame(panel, style="Panel.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="账户额度", style="Section.TLabel").pack(side="left")
        self.plan = ttk.Label(head, style="Badge.TLabel", padding=(8, 2))
        self.plan.pack(side="left", padx=10)
        self.pager = ttk.Frame(head, style="Panel.TFrame")
        for text, delta in (("上一页", -1), ("下一页", 1)):
            ttk.Button(
                self.pager,
                text=text,
                style="Link.TButton",
                command=lambda d=delta: self.page_quota(d),
            ).pack(side="left")
        self.windows = ()
        self.offset = 0
        self.bars = ttk.Frame(panel, style="Panel.TFrame")
        self.bars.pack(fill="x")
        self.bars.columnconfigure(1, weight=1)
        recent = ttk.Frame(
            self.overview, style="Panel.TFrame", padding=(18, 10, 18, 12)
        )
        recent.pack(fill="both", expand=True)
        head = ttk.Frame(recent, style="Panel.TFrame")
        head.pack(fill="x")
        ttk.Label(head, text="最近记录", style="Section.TLabel").pack(side="left")
        ttk.Button(
            head,
            text="查看全部日志  ›",
            style="Link.TButton",
            command=lambda: self.tabs.select(2),
        ).pack(side="right")
        self.recent = self.text_box(recent, 2, True)
        self.recent.configure(padx=0, pady=0, spacing3=8)

    def page_quota(self, delta):
        count = (len(self.windows) + 1) // 2
        self.offset = (self.offset + delta) % max(1, count)
        for row in self.bars.winfo_children():
            row.destroy()
        if count > 1:
            self.pager.pack(side="right")
        else:
            self.pager.pack_forget()
        for i, (name, mins, used, reset) in enumerate(
            self.windows[2 * self.offset : 2 * self.offset + 2]
        ):
            ttk.Label(
                self.bars, text=f"{name}  ·  {window_label(mins)}", style="Panel.TLabel"
            ).grid(row=i, column=0, sticky="w", pady=(12, 3))
            valid = type(used) in (int, float) and 0 <= used <= 100
            ttk.Progressbar(
                self.bars, value=used if valid else 0, maximum=100, length=60
            ).grid(row=i, column=1, sticky="ew", padx=18, pady=(12, 3))
            ttk.Label(
                self.bars,
                text=f"已用 {used:g}%    剩余 {100 - used:g}%" if valid else "额度未知",
                style="Usage.TLabel",
            ).grid(row=i, column=2, sticky="e", pady=(12, 3))
            ttk.Label(self.bars, text=f"重置  {reset}", style="Caption.TLabel").grid(
                row=i, column=3, padx=(22, 0), pady=(12, 3)
            )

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
        self.root.configure(background=bg)
        s = self.style
        font = "Microsoft YaHei UI"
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
        s.configure("Panel.TLabel", background=panel)
        s.configure("Title.TLabel", font=("Segoe UI", 16, "bold"), background=panel)
        s.configure("Section.TLabel", font=(font, 11, "bold"), background=panel)
        s.configure("Status.TLabel", font=(font, 11, "bold"), foreground=accent)
        s.configure("Muted.TLabel", foreground=muted, font=(font, 9))
        s.configure("Caption.TLabel", foreground=muted, background=panel)
        s.configure(
            "Number.TLabel",
            font=("Segoe UI", 21, "bold"),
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
        ):
            s.configure(
                style,
                background=fill,
                foreground=color,
                bordercolor=edge,
                lightcolor=fill,
                darkcolor=fill,
                padding=(6, 3) if style == "Link.TButton" else (10, 6),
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
        ttk.Label(row, text="筛选日志（多个关键词用空格分隔）").pack(
            side="left", padx=(0, 8)
        )
        ttk.Entry(row, textvariable=self.filter_log).pack(
            side="left", expand=True, fill="x"
        )
        ttk.Button(
            row, text="导出筛选结果", command=self.export, style="Primary.TButton"
        ).pack(side="right", padx=(10, 0))
        self.log_box = self.text_box(tab, 10, True)
        self.filter_log.trace_add("write", lambda *_: self.draw_logs())

    def filtered(self):
        words = self.filter_log.get().casefold().split()
        return "\n".join(
            line for line in self.logs if all(w in line.casefold() for w in words)
        )

    def draw_logs(self):
        self.show_text(self.log_box, self.filtered() or "暂无符合条件的记录")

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
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(0, 9))
        for key, title in (
            ("autostart", "登录时启动"),
            ("launch", "恢复时允许启动 Codex"),
            ("goals", "恢复原 Goal"),
            ("dark", "深色模式"),
        ):
            self.toggles[key] = tk.BooleanVar()
            ttk.Checkbutton(row, text=title, variable=self.toggles[key]).pack(
                side="left", padx=(0, 20)
            )
        row = ttk.Frame(tab)
        row.pack(fill="x", pady=(0, 9))
        for key, title, lo, hi in (
            ("interval", "检查间隔（秒）", 10, 86400),
            ("concurrency", "最大并发恢复数", 1, 16),
        ):
            var = tk.StringVar()
            self.numbers[key] = (var, lo, hi, title)
            ttk.Label(row, text=title).pack(side="left")
            ttk.Spinbox(row, from_=lo, to=hi, width=8, textvariable=var).pack(
                side="left", padx=(6, 20)
            )
        for key, title in (
            ("message", "普通会话恢复消息"),
            ("include", "仅监控这些项目（每行一个路径，留空不限）"),
            ("exclude", "排除这些项目（每行一个路径）"),
        ):
            ttk.Label(tab, text=title).pack(anchor="w")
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
        self.status.configure(text=snap["status"])
        self.diagnostic.configure(text=snap.get("diagnostic") or "等待后台完成本轮检查")
        self.version.configure(text=snap["version"])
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
            self.show_text(self.recent, "\n".join(self.logs[:8]) or "暂无恢复记录")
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
