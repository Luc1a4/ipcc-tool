# -*- coding: utf-8 -*-
"""IPCC 一键提取 & 多运营商刷入工具 (tkinter GUI)."""
from __future__ import annotations

import concurrent.futures
import ctypes
import math
import os
import queue
import re
import sys
import threading
import time
import traceback
from pathlib import Path

import tkinter as tk
import tkinter.font as tkfont
from tkinter import filedialog, messagebox, ttk

sys.path.insert(0, str(Path(__file__).resolve().parent))
from ipcc_tool import __version__, core  # noqa: E402

APP_DIR = Path(__file__).resolve().parent
OUT_ROOT = APP_DIR / "output"
CACHE_FILE = APP_DIR / "cache" / "fw_ipcc.json"
SHOW_BETA_DEFAULT = True
FW_LIST_REFRESH_MS = 30 * 60 * 1000  # cheap online list refresh while the app stays open
CHECK, UNCHECK = "☑", "☐"
FW_IPCC_MAX_NAMES = 4
DEFAULT_CN_CARRIERS = (
    "CMCC_cn.bundle",
    "Unicom_cn.bundle",
    "ChinaTelecom_USIM_cn.bundle",
    "CBN_cn.bundle",
)
RESTORE_NOTE = ("“安装完成”只代表手机收下了文件。请点“重启设备”，再到 设置>通用>关于本机>运营商 核对版本；"
                "若版本仍未回到原版，请在手机上 设置 > 通用 > 传输或还原 iPhone > 还原 > 还原网络设置"
                "（不会删除资料，这是苹果官方的可靠还原方式）。")

# Design tokens — Operate-mode restrained Apple-utility light palette (all text ≥ 4.5:1)
PALETTE = {
    "bg": "#F4F6F9",
    "surface": "#FFFFFF",
    "surface_alt": "#F8FAFC",
    "border": "#E2E7EE",
    "border_strong": "#C8D1DC",
    "divider": "#EDF1F6",
    "text": "#161B22",
    "text_sub": "#475569",
    "text_muted": "#64748B",
    "accent": "#0066D6",
    "accent_hover": "#0052B4",
    "accent_active": "#004294",
    "accent_soft": "#EAF3FF",
    "accent_text": "#0052B4",
    "btn_bg": "#FFFFFF",
    "btn_hover": "#F1F5F9",
    "btn_active": "#E2E8F0",
    "disabled_bg": "#F1F5F9",
    "disabled_fg": "#94A3B8",
    "success": "#137333",
    "success_bg": "#E8F6EE",
    "warn": "#9A5200",
    "warn_bg": "#FFF4E5",
    "danger": "#C62828",
    "danger_bg": "#FDECEC",
    "row_hover": "#EFF6FF",
    "heading_bg": "#F8FAFC",
    "picker_border": "#B8C4D4",
}


def _enable_windows_dpi_awareness() -> None:
    if os.name != "nt":
        return
    try:
        ctypes.windll.shcore.SetProcessDpiAwareness(1)
    except Exception:  # noqa: BLE001
        try:
            ctypes.windll.user32.SetProcessDPIAware()
        except Exception:  # noqa: BLE001
            pass


def _pick_font_family(candidates: tuple[str, ...], fallback: str) -> str:
    try:
        available = set(tkfont.families())
    except tk.TclError:
        return fallback
    for name in candidates:
        if name in available:
            return name
    return fallback


class _Tooltip:
    """Clean, screen-clamped floating tooltip bound to one or more widgets."""

    def __init__(self, root: tk.Misc, widgets: tuple[tk.Widget, ...], font: tkfont.Font, delay_ms: int = 160):
        self._root = root
        self._widgets = widgets
        self._font = font
        self._delay_ms = delay_ms
        self._text = ""
        self._after = None
        self._win: tk.Toplevel | None = None
        self._anchor: tk.Widget | None = None
        for w in widgets:
            w.bind("<Enter>", lambda e, widget=w: self._schedule(widget), add="+")
            w.bind("<Leave>", lambda e: self.hide(), add="+")
            w.bind("<Button-1>", lambda e: self.hide(), add="+")
            w.bind("<FocusIn>", lambda e, widget=w: self._schedule(widget), add="+")
            w.bind("<FocusOut>", lambda e: self.hide(), add="+")

    @property
    def text(self) -> str:
        return self._text

    def set_text(self, text: str):
        self._text = (text or "").strip()
        if not self._text:
            self.hide()
        elif self._win is not None:
            self._show(self._anchor or self._widgets[0])

    def _schedule(self, widget: tk.Widget):
        self._cancel()
        if not self._text:
            return
        self._anchor = widget
        try:
            self._after = self._root.after(self._delay_ms, lambda: self._show(widget))
        except tk.TclError:
            pass

    def _cancel(self):
        if self._after is not None:
            try:
                self._root.after_cancel(self._after)
            except tk.TclError:
                pass
            self._after = None

    def show_now(self, widget: tk.Widget | None = None):
        """Show immediately (useful for testing or keyboard triggers)."""
        self._cancel()
        if self._text:
            self._show(widget or self._widgets[0])

    def _show(self, widget: tk.Widget):
        self._cancel()
        if not self._text:
            return
        self.hide()
        try:
            win = tk.Toplevel(self._root)
            win.withdraw()
            win.overrideredirect(True)
            outer = tk.Frame(win, bg="#334155", bd=0, padx=1, pady=1)
            outer.pack(fill="both", expand=True)
            lbl = tk.Label(
                outer,
                text=self._text,
                bg="#1E293B",
                fg="#F8FAFC",
                font=self._font,
                justify="left",
                wraplength=460,
                padx=10,
                pady=7,
            )
            lbl.pack()
            win.update_idletasks()
            w = win.winfo_reqwidth()
            h = win.winfo_reqheight()
            screen_w = self._root.winfo_screenwidth()
            screen_h = self._root.winfo_screenheight()
            vroot_x = self._root.winfo_vrootx()
            vroot_y = self._root.winfo_vrooty()
            x = widget.winfo_rootx()
            y = widget.winfo_rooty() + widget.winfo_height() + 6
            if x + w > vroot_x + screen_w - 12:
                x = max(vroot_x + 8, vroot_x + screen_w - w - 12)
            if y + h > vroot_y + screen_h - 16:
                y = max(vroot_y + 8, widget.winfo_rooty() - h - 6)
            win.geometry(f"{w}x{h}{x:+d}{y:+d}")
            win.transient(self._root)
            win.deiconify()
            win.lift(self._root)
            self._win = win
        except tk.TclError:
            self.hide()

    def hide(self):
        self._cancel()
        win, self._win = self._win, None
        if win is not None:
            try:
                win.destroy()
            except tk.TclError:
                pass


class App(tk.Tk):
    def __init__(self):
        super().__init__()
        self.title(f"IPCC 提取 & 刷入工具 v{__version__}")
        self.geometry("1160x860")
        self.minsize(960, 680)
        self.configure(bg=PALETTE["bg"])

        self.q: queue.Queue = queue.Queue()
        self.bundles: list[core.Bundle] = []
        self.checked: set[str] = set()
        self.fw_info: dict = {}
        self.bundle_dir: Path | None = None
        self.devices: list[dict] = []
        self.sel_udid = ""
        self.dev_info: dict = {}
        self.dev_ipcc: dict[str, str] = {}
        self._force_reread = False
        self.firmwares: list[dict] = []
        self.iphones: list[dict] = []
        self._fw_request = 0
        self._fw_list_loading = False
        self._fw_list_request = -1
        self.fw_ipcc = core.FirmwareIpccCache(CACHE_FILE)
        self.fw_online = core.OnlineIpccIndex()
        self._fw_picker = None
        self._fw_picker_tree = None
        self._fw_picker_hover = ""
        self._fw_picker_opened_at = 0.0
        self._fw_picker_root_pos = (0, 0)
        self._fw_picker_fg_after = None
        self._fw_picker_fg_owned = False
        self._fw_ipcc_offer_slow = False
        self._fw_ipcc_missing: list[str] = []
        self._fw_ipcc_mode = "online"
        self._fw_ipcc_t0 = 0.0
        self._fw_ipcc_pool: concurrent.futures.ThreadPoolExecutor | None = concurrent.futures.ThreadPoolExecutor(
            max_workers=3, thread_name_prefix="fw-ipcc")
        self._fw_ipcc_names: tuple = ()
        self._fw_ipcc_relabel = False
        self._fw_ipcc_active = False
        self._fw_ipcc_run = 0
        self._fw_ipcc_request = -1
        self._fw_ipcc_ident = ""
        self._fw_ipcc_total = 0
        self._fw_ipcc_done = 0
        self._fw_ipcc_jobs = 0
        self._fw_ipcc_finished = 0
        self._fw_ipcc_failed = 0
        self._fw_ipcc_deadline = 0.0
        self._fw_ipcc_current = ""
        self._fw_ipcc_watchdog = None
        self._device_request = None
        self.busy = False
        self._actions_enabled = True
        self._watch_busy = False
        self._refresh_reason = ""
        self._trust_hinted: set[str] = set()
        self._sort_col = ""
        self._sort_rev = False
        self._log_expanded = True

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._init_styles()
        self._build()
        self.bind("<FocusOut>", self._fw_picker_focus_out, add="+")
        self.bind("<Unmap>", self._on_root_unmap, add="+")
        self.bind("<Configure>", self._on_root_configure, add="+")
        self._poll_after = self.after(100, self._poll)
        self._load_last()
        self._start_device_watch()
        self._fw_tick_after = self.after(700, self._fw_ipcc_tick)
        self._fw_list_refresh_after = self.after(FW_LIST_REFRESH_MS, self._fw_list_refresh_tick)

    # ------------------------------------------------------------------ theme & helpers
    def _init_styles(self):
        p = PALETTE
        default_fam = tkfont.nametofont("TkDefaultFont").actual("family")
        fixed_fam = tkfont.nametofont("TkFixedFont").actual("family")
        ui_fam = _pick_font_family(("Microsoft YaHei UI", "Segoe UI", "PingFang SC"), default_fam)
        mono_fam = _pick_font_family(("Cascadia Mono", "Consolas", "SF Mono"), fixed_fam)

        self._font_title = tkfont.Font(self, family=ui_fam, size=13, weight="bold")
        self._font_section = tkfont.Font(self, family=ui_fam, size=10, weight="bold")
        self._font_body = tkfont.Font(self, family=ui_fam, size=9)
        self._font_bold = tkfont.Font(self, family=ui_fam, size=9, weight="bold")
        self._font_small = tkfont.Font(self, family=ui_fam, size=9)
        self._font_small_bold = tkfont.Font(self, family=ui_fam, size=9, weight="bold")
        self._font_mono = tkfont.Font(self, family=mono_fam, size=9)

        style = ttk.Style(self)
        if "clam" in style.theme_names():
            try:
                if style.theme_use() != "clam":
                    style.theme_use("clam")
            except tk.TclError:
                pass

        self.option_add("*TCombobox*Listbox.font", self._font_body)
        self.option_add("*TCombobox*Listbox.background", p["surface"])
        self.option_add("*TCombobox*Listbox.foreground", p["text"])
        self.option_add("*TCombobox*Listbox.selectBackground", p["accent"])
        self.option_add("*TCombobox*Listbox.selectForeground", "#ffffff")

        style.configure(".", background=p["bg"], foreground=p["text"], font=self._font_body)
        style.configure("App.TFrame", background=p["bg"])
        style.configure("CardBorder.TFrame", background=p["border"])
        style.configure("Card.TFrame", background=p["surface"])
        style.configure("InsetBorder.TFrame", background=p["border"])
        style.configure("Inset.TFrame", background=p["surface_alt"])
        style.configure("Divider.TFrame", background=p["divider"])
        style.configure("FwPicker.TFrame", background=p["picker_border"])

        style.configure("Card.TLabel", background=p["surface"], foreground=p["text"], font=self._font_body)
        style.configure("CardMuted.TLabel", background=p["surface"], foreground=p["text_muted"], font=self._font_small)
        style.configure("CardSub.TLabel", background=p["surface"], foreground=p["text_sub"], font=self._font_small)
        style.configure("Section.TLabel", background=p["surface"], foreground=p["text"], font=self._font_section)
        style.configure("AppTitle.TLabel", background=p["bg"], foreground=p["text"], font=self._font_title)
        style.configure("Inset.TLabel", background=p["surface_alt"], foreground=p["text"], font=self._font_small)

        style.configure(
            "Card.TRadiobutton",
            background=p["surface"],
            foreground=p["text"],
            font=self._font_body,
            indicatorcolor=p["surface"],
            indicatorrelief="flat",
            padding=(4, 2),
        )
        style.map(
            "Card.TRadiobutton",
            background=[("active", p["surface"])],
            indicatorcolor=[("selected", p["accent"]), ("active", p["accent_soft"])],
            foreground=[("disabled", p["disabled_fg"])],
        )

        style.configure(
            "Card.TCheckbutton",
            background=p["surface"],
            foreground=p["text"],
            font=self._font_body,
            indicatorcolor=p["surface"],
            indicatorrelief="flat",
            padding=(4, 2),
        )
        style.map(
            "Card.TCheckbutton",
            background=[("active", p["surface"])],
            indicatorcolor=[("selected", p["accent"]), ("active", p["accent_soft"])],
            foreground=[("disabled", p["disabled_fg"])],
        )

        style.configure(
            "TButton",
            background=p["btn_bg"],
            foreground=p["text"],
            bordercolor=p["border_strong"],
            lightcolor=p["btn_bg"],
            darkcolor=p["btn_bg"],
            focuscolor=p["accent"],
            borderwidth=1,
            relief="solid",
            padding=(12, 5),
            font=self._font_body,
        )
        style.map(
            "TButton",
            background=[
                ("disabled", p["disabled_bg"]),
                ("pressed", p["btn_active"]),
                ("active", p["btn_hover"]),
            ],
            foreground=[("disabled", p["disabled_fg"])],
            bordercolor=[
                ("disabled", p["border"]),
                ("focus", p["accent"]),
                ("active", "#AEB9C7"),
            ],
        )

        style.configure(
            "Subtle.TButton",
            background=p["surface_alt"],
            foreground=p["text_sub"],
            bordercolor=p["border"],
            lightcolor=p["surface_alt"],
            darkcolor=p["surface_alt"],
            focuscolor=p["accent"],
            borderwidth=1,
            relief="solid",
            padding=(9, 4),
            font=self._font_small,
        )
        style.map(
            "Subtle.TButton",
            background=[
                ("disabled", p["disabled_bg"]),
                ("pressed", p["btn_active"]),
                ("active", p["btn_hover"]),
            ],
            foreground=[
                ("disabled", p["disabled_fg"]),
                ("active", p["text"]),
            ],
            bordercolor=[
                ("disabled", p["border"]),
                ("active", p["border_strong"]),
            ],
        )

        style.configure(
            "Primary.TButton",
            background=p["accent"],
            foreground="#FFFFFF",
            bordercolor=p["accent"],
            lightcolor=p["accent"],
            darkcolor=p["accent"],
            focuscolor="#FFFFFF",
            borderwidth=1,
            relief="solid",
            padding=(14, 5),
            font=self._font_bold,
        )
        style.map(
            "Primary.TButton",
            background=[
                ("disabled", p["disabled_bg"]),
                ("pressed", p["accent_active"]),
                ("active", p["accent_hover"]),
            ],
            foreground=[("disabled", p["disabled_fg"]), ("!disabled", "#FFFFFF")],
            bordercolor=[
                ("disabled", p["border"]),
                ("pressed", p["accent_active"]),
                ("active", p["accent_hover"]),
            ],
        )

        style.configure(
            "TEntry",
            fieldbackground=p["surface"],
            foreground=p["text"],
            insertcolor=p["text"],
            bordercolor=p["border_strong"],
            lightcolor=p["surface"],
            darkcolor=p["surface"],
            padding=(8, 5),
            font=self._font_body,
        )
        style.map(
            "TEntry",
            bordercolor=[("focus", p["accent"]), ("disabled", p["border"])],
            fieldbackground=[("disabled", p["disabled_bg"])],
        )

        style.configure(
            "TCombobox",
            fieldbackground=p["surface"],
            background=p["surface"],
            foreground=p["text"],
            bordercolor=p["border_strong"],
            lightcolor=p["surface"],
            darkcolor=p["surface"],
            arrowcolor=p["text_sub"],
            arrowsize=13,
            padding=(8, 5),
            font=self._font_body,
        )
        style.map(
            "TCombobox",
            fieldbackground=[("readonly", p["surface"]), ("disabled", p["disabled_bg"])],
            foreground=[("readonly", p["text"]), ("disabled", p["disabled_fg"])],
            selectbackground=[("readonly", p["surface"])],
            selectforeground=[("readonly", p["text"])],
            bordercolor=[("focus", p["accent"]), ("active", "#9AA7B8")],
            arrowcolor=[("disabled", p["disabled_fg"]), ("active", p["text"])],
        )

        row_h = max(28, self._font_body.metrics("linespace") + 10)
        style.configure(
            "Carrier.Treeview",
            background=p["surface"],
            fieldbackground=p["surface"],
            foreground=p["text"],
            rowheight=row_h,
            borderwidth=0,
            relief="flat",
            font=self._font_body,
        )
        style.configure(
            "Carrier.Treeview.Heading",
            background=p["heading_bg"],
            foreground=p["text_sub"],
            bordercolor=p["border"],
            lightcolor=p["heading_bg"],
            darkcolor=p["heading_bg"],
            relief="flat",
            font=self._font_small_bold,
            padding=(8, 6),
        )
        style.map(
            "Carrier.Treeview",
            background=[("selected", p["accent_soft"])],
            foreground=[("selected", p["text"])],
        )
        style.map(
            "Carrier.Treeview.Heading",
            background=[("active", p["btn_hover"])],
            foreground=[("active", p["text"])],
        )

        style.configure(
            "FwPicker.Treeview",
            background=p["surface"],
            fieldbackground=p["surface"],
            foreground=p["text"],
            rowheight=row_h,
            borderwidth=0,
            relief="flat",
            font=self._font_body,
        )
        style.configure(
            "FwPicker.Treeview.Heading",
            background=p["heading_bg"],
            foreground=p["text_sub"],
            bordercolor=p["border"],
            lightcolor=p["heading_bg"],
            darkcolor=p["heading_bg"],
            relief="flat",
            font=self._font_small_bold,
            padding=(10, 6),
        )
        style.map(
            "FwPicker.Treeview",
            background=[("selected", p["accent"])],
            foreground=[("selected", "#FFFFFF")],
        )

        style.configure(
            "Accent.Horizontal.TProgressbar",
            troughcolor="#E9EEF5",
            background=p["accent"],
            bordercolor="#E9EEF5",
            lightcolor=p["accent"],
            darkcolor=p["accent"],
            thickness=6,
        )

        style.configure(
            "TScrollbar",
            troughcolor=p["surface_alt"],
            background="#CBD5E1",
            bordercolor=p["surface_alt"],
            lightcolor="#CBD5E1",
            darkcolor="#CBD5E1",
            arrowcolor=p["text_sub"],
            gripcount=0,
            width=12,
        )
        style.map(
            "TScrollbar",
            background=[("pressed", "#94A3B8"), ("active", "#94A3B8")],
        )

    def _make_card(self, parent, padding=(14, 11)) -> tuple[ttk.Frame, ttk.Frame]:
        outer = ttk.Frame(parent, style="CardBorder.TFrame", padding=1)
        inner = ttk.Frame(outer, style="Card.TFrame", padding=padding)
        inner.pack(fill="both", expand=True)
        return outer, inner

    def _make_badge(self, parent, text: str, bg: str, fg: str) -> tk.Label:
        return tk.Label(
            parent,
            text=text,
            bg=bg,
            fg=fg,
            font=self._font_small_bold,
            padx=8,
            pady=2,
            bd=0,
            highlightthickness=0,
        )

    # ------------------------------------------------------------------ layout
    def _build(self):
        p = PALETTE
        self.action_buttons: list = []

        root = ttk.Frame(self, style="App.TFrame", padding=(14, 10, 14, 12))
        root.pack(fill="both", expand=True)
        root.columnconfigure(0, weight=1)
        root.rowconfigure(2, weight=1)

        # ---- Top Header Bar ----
        header = ttk.Frame(root, style="App.TFrame")
        header.grid(row=0, column=0, sticky="ew", pady=(0, 8))
        ttk.Label(header, text="IPCC 运营商配置工具", style="AppTitle.TLabel").pack(side="left")
        self._make_badge(header, f"v{__version__}", p["accent_soft"], p["accent_text"]).pack(side="left", padx=(8, 0))
        self.header_dev_badge = self._make_badge(header, "● 未连接 USB 设备", "#E8EDF3", p["text_sub"])
        self.header_dev_badge.pack(side="right")

        # ---- Card 1: Firmware Source ----
        src_outer, src = self._make_card(root, padding=(14, 9))
        src_outer.grid(row=1, column=0, sticky="ew", pady=(0, 8))

        self.src_mode = tk.StringVar(value="online")
        r1 = ttk.Frame(src, style="Card.TFrame")
        r1.pack(fill="x")
        ttk.Label(r1, text="1. 选择固件来源", style="Section.TLabel").pack(side="left")
        ttk.Radiobutton(
            r1,
            text="在线获取（仅下载约 80 MB）",
            variable=self.src_mode,
            value="online",
            style="Card.TRadiobutton",
            command=self._sync_src_mode,
        ).pack(side="left", padx=(16, 4))
        ttk.Radiobutton(
            r1,
            text="本地 IPSW 文件",
            variable=self.src_mode,
            value="local",
            style="Card.TRadiobutton",
            command=self._sync_src_mode,
        ).pack(side="left", padx=(8, 0))

        self.proxy = tk.StringVar(value=os.environ.get("HTTPS_PROXY", ""))
        proxy_entry = ttk.Entry(r1, textvariable=self.proxy, width=22)
        proxy_entry.pack(side="right")
        ttk.Label(r1, text="代理 (可选)", style="CardSub.TLabel").pack(side="right", padx=(0, 6))

        ttk.Frame(src, style="Divider.TFrame", height=1).pack(fill="x", pady=(7, 7))

        # Mode-specific container
        self._src_fields = ttk.Frame(src, style="Card.TFrame")
        self._src_fields.pack(fill="x")

        # Online sub-panel (independent rows so 版本 combobox uses full available width)
        self._online_frame = ttk.Frame(self._src_fields, style="Card.TFrame")

        r_dev = ttk.Frame(self._online_frame, style="Card.TFrame")
        r_dev.pack(fill="x", pady=(0, 6))
        ttk.Label(r_dev, text="机型", style="CardSub.TLabel", width=5).pack(side="left")
        self.dev_combo = ttk.Combobox(r_dev, width=36, state="readonly")
        self.dev_combo.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self.dev_combo.bind("<<ComboboxSelected>>", lambda e: self._load_firmwares())
        self.load_iphones_btn = ttk.Button(r_dev, text="加载机型列表", command=self._load_iphones)
        self.load_iphones_btn.pack(side="left")
        self.auto_firmware_btn = ttk.Button(r_dev, text="按已连接设备自动选择", command=self._auto_firmware)
        self.auto_firmware_btn.pack(side="left", padx=(6, 0))
        self.show_beta = tk.BooleanVar(value=SHOW_BETA_DEFAULT)
        self.show_beta_cb = ttk.Checkbutton(
            r_dev,
            text="显示 Beta/RC",
            variable=self.show_beta,
            style="Card.TCheckbutton",
            command=self._load_firmwares,
        )
        self.show_beta_cb.pack(side="left", padx=(10, 0))

        r_fw = ttk.Frame(self._online_frame, style="Card.TFrame")
        r_fw.pack(fill="x")
        ttk.Label(r_fw, text="版本", style="CardSub.TLabel", width=5).pack(side="left")
        self.fw_combo = ttk.Combobox(r_fw, state="readonly", width=60)
        self.fw_combo.pack(side="left", fill="x", expand=True, padx=(4, 8))
        self.fw_combo.bind("<<ComboboxSelected>>", lambda e: self._schedule_fw_ipcc())
        self.fw_combo.bind("<Button-1>", self._open_fw_picker)
        self.fw_combo.bind("<Double-Button-1>", lambda e: "break")
        self.fw_combo.bind("<Down>", self._open_fw_picker)
        self.fw_combo.bind("<Alt-Down>", self._open_fw_picker)
        self.fw_combo.bind("<space>", self._open_fw_picker)
        self.fw_combo.bind("<Return>", self._open_fw_picker)
        self.reread_ipcc_btn = ttk.Button(r_fw, text="重新读取 IPCC 版本", command=self._reread_fw_ipcc)
        self.reread_ipcc_btn.pack(side="right")

        # Local IPSW sub-panel
        self._local_frame = ttk.Frame(self._src_fields, style="Card.TFrame")
        ttk.Label(self._local_frame, text="本地", style="CardSub.TLabel", width=5).pack(side="left")
        self.local_path = tk.StringVar()
        ttk.Entry(self._local_frame, textvariable=self.local_path).pack(side="left", fill="x", expand=True, padx=(4, 8))
        self.browse_btn = ttk.Button(self._local_frame, text="浏览本地 IPSW…", command=self._browse)
        self.browse_btn.pack(side="right")

        # Card 1 Footer: compact IPCC status (full details in hover tooltip) + non-shrinking action buttons
        src_foot = ttk.Frame(src, style="Card.TFrame")
        src_foot.pack(fill="x", pady=(8, 0))
        src_foot.columnconfigure(0, weight=1)
        src_foot.columnconfigure(1, weight=0)

        self._fw_ipcc_slot = ttk.Frame(src_foot, style="Card.TFrame")
        self._fw_ipcc_slot.grid(row=0, column=0, sticky="ew", padx=(0, 12))
        self.fw_ipcc_bar = ttk.Frame(self._fw_ipcc_slot, style="Card.TFrame")
        self.fw_ipcc_prog = ttk.Progressbar(
            self.fw_ipcc_bar, mode="determinate", length=130, style="Accent.Horizontal.TProgressbar")
        self.fw_ipcc_prog.pack(side="left", padx=(0, 8))
        self.fw_ipcc_lbl = ttk.Label(
            self.fw_ipcc_bar, text="固件 IPCC 版本已就绪", style="CardMuted.TLabel", cursor="question_arrow")
        self.fw_ipcc_lbl.pack(side="left")
        self._fw_ipcc_tooltip = _Tooltip(self, (self.fw_ipcc_prog, self.fw_ipcc_lbl), self._font_small)
        self.fw_ipcc_bar.pack(side="left", fill="x", expand=True)
        self.fw_ipcc_bar.pack_forget()

        foot_btns = ttk.Frame(src_foot, style="Card.TFrame")
        foot_btns.grid(row=0, column=1, sticky="e")
        self.open_existing_btn = ttk.Button(foot_btns, text="打开已提取目录…", command=self._open_existing)
        self.open_existing_btn.pack(side="left", padx=(0, 8))
        self.extract_btn = ttk.Button(foot_btns, text="一键提取运营商", style="Primary.TButton", command=self._extract)
        self.extract_btn.pack(side="left")

        self._sync_src_mode()

        # ---- Card 2: Carrier Bundle Picker (Main workspace) ----
        mid_outer, mid = self._make_card(root, padding=(14, 9))
        mid_outer.grid(row=2, column=0, sticky="nsew", pady=(0, 8))

        mid_hdr = ttk.Frame(mid, style="Card.TFrame")
        mid_hdr.pack(fill="x")
        ttk.Label(mid_hdr, text="2. 选择运营商配置", style="Section.TLabel").pack(side="left")
        self.source_badge = self._make_badge(mid_hdr, "未载入固件", "#EEF2F6", p["text_muted"])
        self.source_badge.pack(side="left", padx=(10, 0))
        self.count_lbl = ttk.Label(mid_hdr, text="未载入固件运营商配置", style="CardMuted.TLabel")
        self.count_lbl.pack(side="right")

        bar = ttk.Frame(mid, style="Card.TFrame")
        bar.pack(fill="x", pady=(7, 7))
        ttk.Label(bar, text="搜索", style="CardSub.TLabel").pack(side="left", padx=(0, 6))
        self.search = tk.StringVar()
        self.search.trace_add("write", lambda *a: self._refresh_tree())
        self.search_entry = ttk.Entry(bar, textvariable=self.search, width=28)
        self.search_entry.pack(side="left")
        self.clear_search_btn = ttk.Button(
            bar, text="✕", width=3, style="Subtle.TButton", command=lambda: self.search.set(""))
        self.clear_search_btn.pack(side="left", padx=(4, 12))

        self.check_cn_btn = ttk.Button(bar, text="中国四大运营商", style="Subtle.TButton", command=self._check_cn)
        self.check_cn_btn.pack(side="left", padx=(0, 6))
        self.check_by_sim_btn = ttk.Button(
            bar, text="按设备 SIM 自动勾选", style="Subtle.TButton", command=self._check_by_sim)
        self.check_by_sim_btn.pack(side="left", padx=(0, 6))
        self.check_visible_btn = ttk.Button(
            bar, text="勾选全部可见", style="Subtle.TButton", command=self._check_visible)
        self.check_visible_btn.pack(side="left", padx=(0, 6))
        self.uncheck_all_btn = ttk.Button(bar, text="取消全部", style="Subtle.TButton", command=self._uncheck_all)
        self.uncheck_all_btn.pack(side="left")

        self.only_checked = tk.BooleanVar(value=False)
        self.only_checked_cb = ttk.Checkbutton(
            bar,
            text="只看已勾选",
            variable=self.only_checked,
            style="Card.TCheckbutton",
            command=self._refresh_tree,
        )
        self.only_checked_cb.pack(side="right")

        # Table with hairline border & clean empty-state overlay
        tf_border = ttk.Frame(mid, style="CardBorder.TFrame", padding=1)
        tf_border.pack(fill="both", expand=True)
        tf = ttk.Frame(tf_border, style="Card.TFrame")
        tf.pack(fill="both", expand=True)

        cols = ("chk", "name", "carrier", "version", "sims")
        self.tree = ttk.Treeview(
            tf, columns=cols, show="headings", selectmode="extended", style="Carrier.Treeview", height=6)
        col_defs = (
            ("chk", "选", 44, "center", False),
            ("name", "Bundle", 220, "w", False),
            ("carrier", "运营商", 180, "w", False),
            ("version", "版本", 86, "center", False),
            ("sims", "MCC/MNC (SupportedSIMs)", 460, "w", True),
        )
        for c, t, w, anchor, stretch in col_defs:
            if c in ("name", "carrier", "version"):
                self.tree.heading(c, text=t, anchor=anchor, command=lambda col=c: self._sort_by(col))
            else:
                self.tree.heading(c, text=t, anchor=anchor)
            self.tree.column(c, width=w, minwidth=min(w, 44), anchor=anchor, stretch=stretch)
        self.tree.tag_configure("odd", background=p["surface_alt"])
        self.tree.tag_configure("checked", background="#F0F7FF")
        self.tree.tag_configure("special", foreground=p["text_muted"])

        vs = ttk.Scrollbar(tf, orient="vertical", command=self.tree.yview)
        self.tree.configure(yscrollcommand=vs.set)
        self.tree.pack(side="left", fill="both", expand=True)
        vs.pack(side="right", fill="y")
        self.tree.bind("<Button-1>", self._on_click)
        self.tree.bind("<Double-Button-1>", self._on_double_click)
        self.tree.bind("<space>", lambda e: self._toggle_selection())

        # Empty-state overlay inside table viewport (shown when no firmware is loaded or filter yields 0)
        self.empty_frame = tk.Frame(tf, bg=p["surface"], bd=0, highlightthickness=0)
        self.empty_title_lbl = tk.Label(
            self.empty_frame,
            text="尚未选择固件或载入运营商配置",
            bg=p["surface"],
            fg=p["text"],
            font=self._font_section,
        )
        self.empty_title_lbl.pack(pady=(0, 6))
        self.empty_desc_lbl = tk.Label(
            self.empty_frame,
            text="请先在上方「1. 选择固件来源」选好机型与版本后点击「一键提取运营商」，\n"
                 "或点击「打开已提取目录…」载入已有的运营商配置。",
            bg=p["surface"],
            fg=p["text_muted"],
            font=self._font_small,
            justify="center",
        )
        self.empty_desc_lbl.pack()

        # ---- Card 3: USB Device & Actions ----
        dev_outer, dev = self._make_card(root, padding=(14, 9))
        dev_outer.grid(row=3, column=0, sticky="ew", pady=(0, 8))

        d1 = ttk.Frame(dev, style="Card.TFrame")
        d1.pack(fill="x")
        ttk.Label(d1, text="3. USB 设备", style="Section.TLabel").pack(side="left", padx=(0, 10))
        self.phone_combo = ttk.Combobox(d1, width=60, state="readonly")
        self.phone_combo.pack(side="left", fill="x", expand=True, padx=(0, 8))
        self.phone_combo.bind("<<ComboboxSelected>>", lambda e: self._on_phone_selected())
        self.refresh_devices_btn = ttk.Button(d1, text="刷新设备", command=self._refresh_devices)
        self.refresh_devices_btn.pack(side="right")

        sim_border = ttk.Frame(dev, style="InsetBorder.TFrame", padding=1)
        sim_border.pack(fill="x", pady=(7, 8))
        sim_box = ttk.Frame(sim_border, style="Inset.TFrame", padding=(10, 6))
        sim_box.pack(fill="x")
        self.sim_lbl = ttk.Label(
            sim_box,
            text="未读取设备（USB 连接并信任后将自动同步设备与卡槽信息）",
            style="Inset.TLabel",
            justify="left",
            anchor="w",
        )
        self.sim_lbl.pack(fill="x")

        act = ttk.Frame(dev, style="Card.TFrame")
        act.pack(fill="x")
        self.install_btn = ttk.Button(
            act, text="刷入所选到设备（所有卡槽）", style="Primary.TButton", command=self._install)
        self.install_btn.pack(side="left")
        self.export_btn = ttk.Button(act, text="导出为 .ipcc", command=self._export)
        self.export_btn.pack(side="left", padx=(8, 0))
        self.restore_btn = ttk.Button(act, text="还原设备原 IPCC", command=self._restore_original)
        self.restore_btn.pack(side="left", padx=(8, 0))
        self.restart_btn = ttk.Button(act, text="重启设备", command=self._restart_device)
        self.restart_btn.pack(side="left", padx=(8, 0))
        self.open_out_btn = ttk.Button(act, text="打开输出文件夹", command=self._open_out)
        self.open_out_btn.pack(side="left", padx=(8, 0))

        self.prog = ttk.Progressbar(
            act, mode="determinate", length=190, style="Accent.Horizontal.TProgressbar")
        self.prog.pack(side="right")

        # ---- Card 4: Activity Log ----
        log_outer, lf = self._make_card(root, padding=(14, 7))
        log_outer.grid(row=4, column=0, sticky="ew")

        log_hdr = ttk.Frame(lf, style="Card.TFrame")
        log_hdr.pack(fill="x")
        ttk.Label(log_hdr, text="运行日志", style="CardSub.TLabel", font=self._font_small_bold).pack(side="left")
        self._log_toggle_btn = ttk.Button(
            log_hdr, text="收起", style="Subtle.TButton", command=self._toggle_log)
        self._log_toggle_btn.pack(side="right")
        ttk.Button(log_hdr, text="清空日志", style="Subtle.TButton", command=self._clear_log).pack(
            side="right", padx=(0, 6))

        self._log_body = ttk.Frame(lf, style="InsetBorder.TFrame", padding=1)
        self._log_body.pack(fill="x", pady=(6, 0))
        log_inner = ttk.Frame(self._log_body, style="Inset.TFrame")
        log_inner.pack(fill="x")
        self.logbox = tk.Text(
            log_inner,
            height=5,
            wrap="word",
            bg=p["surface_alt"],
            fg=p["text"],
            font=self._font_mono,
            relief="flat",
            borderwidth=0,
            padx=8,
            pady=5,
            insertbackground=p["text"],
            selectbackground=p["accent_soft"],
            selectforeground=p["text"],
        )
        self.logbox.tag_configure("ts", foreground=p["text_muted"])
        self.logbox.tag_configure("err", foreground=p["danger"])
        self.logbox.tag_configure("ok", foreground=p["success"])
        self.logbox.tag_configure("warn", foreground=p["warn"])
        log_vs = ttk.Scrollbar(log_inner, orient="vertical", command=self.logbox.yview)
        self.logbox.configure(yscrollcommand=log_vs.set)
        self.logbox.pack(side="left", fill="both", expand=True)
        log_vs.pack(side="right", fill="y")

        self.action_buttons.extend((
            self.load_iphones_btn, self.show_beta_cb, self.auto_firmware_btn,
            self.browse_btn, self.reread_ipcc_btn, self.open_existing_btn, self.extract_btn,
            self.check_visible_btn, self.uncheck_all_btn, self.check_cn_btn,
            self.check_by_sim_btn, self.only_checked_cb, self.refresh_devices_btn,
            self.export_btn, self.install_btn, self.restore_btn, self.restart_btn,
            self.open_out_btn,
        ))
        self._sync_buttons()
        self._update_empty_state()

    def _sync_src_mode(self):
        if self.src_mode.get() == "local":
            self._online_frame.pack_forget()
            self._local_frame.pack(fill="x")
        else:
            self._local_frame.pack_forget()
            self._online_frame.pack(fill="x")

    def _toggle_log(self):
        self._log_expanded = not self._log_expanded
        if self._log_expanded:
            self._log_body.pack(fill="x", pady=(6, 0))
            self._log_toggle_btn.configure(text="收起")
        else:
            self._log_body.pack_forget()
            self._log_toggle_btn.configure(text="展开")

    def _clear_log(self):
        self.logbox.delete("1.0", "end")

    def _update_header_device_badge(self):
        p = PALETTE
        if self.dev_info:
            name = self.dev_info.get("DeviceName") or self.dev_info.get("ProductType") or "已连接"
            pv = self.dev_info.get("ProductVersion", "")
            os_name = core.device_os_name(self.dev_info.get("ProductType", ""))
            ipcc = self.dev_ipcc.get(self.sel_udid, "")
            parts = [f"● {name}", f"{os_name} {pv}".strip()]
            if ipcc:
                parts.append(ipcc)
            self.header_dev_badge.configure(text=" · ".join(x for x in parts if x), bg=p["success_bg"], fg=p["success"])
        elif self.devices:
            self.header_dev_badge.configure(text="● 已检测到设备，同步中…", bg=p["accent_soft"], fg=p["accent_text"])
        else:
            self.header_dev_badge.configure(text="● 未连接 USB 设备", bg="#E8EDF3", fg=p["text_sub"])

    def _update_source_badge(self):
        p = PALETTE
        if not self.bundles:
            self.source_badge.configure(text="未载入固件", bg="#EEF2F6", fg=p["text_muted"])
            return
        fi = self.fw_info or {}
        if fi.get("product_version") or fi.get("build_version"):
            os_name = core.device_os_name(fi.get("devices"))
            pv = fi.get("product_version", "")
            bv = fi.get("build_version", "")
            beta = bool(bv) and core.is_beta_firmware(pv, bv)
            label = f"已载入：{os_name} {pv} ({bv})".strip()
            self.source_badge.configure(
                text=label,
                bg=p["warn_bg"] if beta else p["accent_soft"],
                fg=p["warn"] if beta else p["accent_text"],
            )
        elif self.bundle_dir is not None:
            parent_name = self.bundle_dir.parent.name if self.bundle_dir.name == "bundles" else self.bundle_dir.name
            self.source_badge.configure(text=f"已载入：{parent_name}", bg=p["accent_soft"], fg=p["accent_text"])

    def _update_empty_state(self):
        if not self.bundles:
            self.empty_title_lbl.configure(text="尚未选择固件或载入运营商配置")
            self.empty_desc_lbl.configure(
                text="请先在上方「1. 选择固件来源」选好机型与版本后点击「一键提取运营商」，\n"
                     "或点击「打开已提取目录…」载入已有的运营商配置。"
            )
            self.empty_frame.place(relx=0.5, rely=0.5, y=16, anchor="center")
        elif not self.tree.get_children():
            self.empty_title_lbl.configure(text="没有匹配的运营商")
            self.empty_desc_lbl.configure(text="请调整搜索关键词，或取消勾选右侧的「只看已勾选」。")
            self.empty_frame.place(relx=0.5, rely=0.5, y=16, anchor="center")
        else:
            self.empty_frame.place_forget()

    # ------------------------------------------------------------------ infra
    def log(self, msg: str):
        self.q.put(("log", msg))

    def ui(self, fn, *a, **kw):
        self.q.put(("call", (fn, a, kw)))

    def _append_log(self, msg: str):
        ts = time.strftime("[%H:%M:%S] ")
        self.logbox.insert("end", ts, "ts")
        tag = ()
        if any(k in msg for k in ("错误", "失败", "✘", "超时")):
            tag = ("err",)
        elif any(k in msg for k in ("✔", "已载入", "已生成", "已就绪")):
            tag = ("ok",)
        elif any(k in msg for k in ("跳过", "注意", "提示", "Beta")):
            tag = ("warn",)
        self.logbox.insert("end", msg + "\n", tag)
        self.logbox.see("end")

    def _poll(self):
        try:
            while True:
                kind, val = self.q.get_nowait()
                if kind == "log":
                    self._append_log(val)
                elif kind == "call":
                    fn, a, kw = val
                    try:
                        fn(*a, **kw)
                    except Exception as e:  # noqa: BLE001
                        self._append_log(f"界面错误: {e}")
        except queue.Empty:
            pass
        self._poll_after = self.after(100, self._poll)

    def run_bg(self, fn, *a, busy=True):
        if busy and (self.busy or self._fw_ipcc_active):
            messagebox.showinfo("请稍候", "有任务正在进行中")
            return

        def wrap():
            try:
                fn(*a)
            except Exception as e:  # noqa: BLE001
                self.log("错误: " + str(e))
                self.log(traceback.format_exc().splitlines()[-1])
                self.ui(messagebox.showerror, "出错了", str(e))
            finally:
                if busy:
                    self.ui(self._finish_task)
        if busy:
            self.busy = True
            self._set_actions_enabled(False)
        threading.Thread(target=wrap, daemon=True).start()

    def _finish_task(self):
        self.busy = False
        self._set_actions_enabled(True)
        self.prog.configure(value=0)

    def _set_actions_enabled(self, enabled: bool):
        self._actions_enabled = bool(enabled)
        self._sync_buttons()

    def _sync_buttons(self):
        enabled = (not self.busy and not self._fw_ipcc_active
                   and not getattr(self, "_fw_list_loading", False)
                   and getattr(self, "_actions_enabled", True))
        state = "normal" if enabled else "disabled"
        for b in getattr(self, "action_buttons", []):
            try:
                b.configure(state=state)
            except tk.TclError:
                pass

    def _cancel_after(self, name: str):
        aid = getattr(self, name, None)
        if aid is not None:
            try:
                self.after_cancel(aid)
            except tk.TclError:
                pass
            setattr(self, name, None)

    def _on_close(self):
        self._close_fw_picker()
        if hasattr(self, "_fw_ipcc_tooltip"):
            self._fw_ipcc_tooltip.hide()
        self._fw_ipcc_run += 1
        self._cancel_fw_ipcc_watchdog()
        self._cancel_after("_poll_after")
        self._cancel_after("_fw_tick_after")
        self._cancel_after("_watch_after")
        self._cancel_after("_fw_relabel_after")
        self._cancel_after("_fw_list_refresh_after")
        pool, self._fw_ipcc_pool = self._fw_ipcc_pool, None
        if pool is not None:
            pool.shutdown(wait=False, cancel_futures=True)
        self.destroy()

    # ------------------------------------------------------------------ firmware
    def _load_iphones(self, select_for: str = ""):
        proxy = self.proxy.get().strip()

        def job():
            self.log("获取机型列表（iPhone / iPad / Apple Watch 蜂窝版）...")
            try:
                phones = core.list_iphones(proxy=proxy)
            except RuntimeError as e:
                if not select_for:
                    raise
                self.log(f"获取机型列表失败: {e}")
                return
            self.ui(self._set_iphones, phones, select_for)
        self.run_bg(job, busy=False)

    def _set_iphones(self, phones, select_for):
        self.iphones = phones
        self.dev_combo.configure(values=[f"{d['name']}  [{d['identifier']}]" for d in phones])
        self.log(f"共 {len(phones)} 个机型")
        if select_for and select_for == self.sel_udid:
            self._auto_firmware_for_connected(load=False)

    def _load_firmwares(self, select_build: str = ""):
        i = self.dev_combo.current()
        if not 0 <= i < len(self.iphones):
            return
        self._close_fw_picker()
        ident = self.iphones[i]["identifier"]
        want_beta = self.show_beta.get()
        proxy = self.proxy.get().strip()
        self._fw_request += 1
        request = self._fw_request
        self.firmwares = []
        self.fw_combo.set("")
        self.fw_combo.configure(values=())
        self._fw_list_loading = True
        self._fw_list_request = request
        self._show_fw_ipcc_bar()
        self._set_fw_ipcc_status(
            "正在获取固件列表…",
            "正在获取固件列表（含 Beta/RC）…" if want_beta else "正在获取固件列表…",
        )
        self._sync_buttons()

        def job():
            try:
                self.log(f"获取 {ident} 的固件列表...")
                fws = core.list_firmwares(ident, proxy=proxy)
                if want_beta:
                    self.log("获取 Beta/RC 固件列表（来源 appledb.dev）...")
                    try:
                        betas = core.list_beta_firmwares(ident, log=self.log, proxy=proxy)
                        releases = len(fws)
                        fws = core.merge_firmwares(fws, betas)
                        self.log(f"找到 {len(fws) - releases} 个 Beta/RC 固件")
                    except Exception as e:  # noqa: BLE001
                        self.log(f"获取 Beta 列表失败: {e}")
                self.ui(self._set_firmwares, request, fws, select_build)
            except Exception as e:  # noqa: BLE001
                self.log(f"获取固件列表失败: {e}")
                self.ui(self._fw_list_failed, request)
        self.run_bg(job, busy=False)

    def _set_firmwares(self, request, fws, select_build):
        if request != self._fw_request:
            return
        self._fw_list_loading = False
        self._sync_buttons()
        prev_builds = {str(f.get("build") or "") for f in self.firmwares if f.get("build")}
        self.firmwares = fws
        if prev_builds:
            added = {str(f.get("build") or "") for f in fws if f.get("build")} - prev_builds
            if added:
                self.log(f"发现 {len(added)} 个新固件，将自动读取缺失的 IPCC 版本")
        n_beta = sum(1 for f in fws if f.get("beta"))
        if n_beta:
            self.log(f"列表中有 {n_beta} 个 Beta/RC 固件（build 带小写字母后缀，如 22A5297f）")

        vals = [self._fw_label(f) for f in fws]
        self.fw_combo.configure(values=vals)
        if vals:
            idx = next((k for k, f in enumerate(fws) if f["build"] == select_build), 0)
            self.fw_combo.current(idx)
            self.log(f"共 {len(vals)} 个固件，默认选择最新版（越新的固件运营商版本越新）")
        else:
            self.log("未找到该机型的在线 IPSW 固件（部分旧款 Apple Watch 等机型无公开 IPSW；"
                     "“显示 Beta/RC”已默认开启，可取消勾选以隐藏，或改用本地 IPSW）")
        self._schedule_fw_ipcc()

    def _fw_list_failed(self, request):
        if request != self._fw_request:
            return
        self._fw_list_loading = False
        self._set_fw_ipcc_status("固件列表获取失败")
        self._sync_buttons()

    # ------------------------------------------------------- firmware IPCC versions
    def _fw_ident(self) -> str:
        idx = self.dev_combo.current()
        return self.iphones[idx]["identifier"] if 0 <= idx < len(self.iphones) else ""

    def _fw_ipcc_suffix(self, f: dict) -> str:
        names = self._fw_ipcc_names
        if not names:
            return ""
        ident = self._fw_ident()
        build = str(f.get("build") or "")
        versions = {n: self.fw_ipcc.get(ident, build, n) for n in names}
        loading = {n for n in names if self.fw_ipcc.is_loading(ident, build, n)}
        return core.fw_ipcc_text(list(names), versions, loading, max_names=FW_IPCC_MAX_NAMES)

    def _fw_label(self, f: dict) -> str:
        beta = bool(f.get("beta")) or core.is_beta_firmware(f.get("version", ""), f.get("build", ""))
        tag = f"[{f.get('kind') or 'Beta'}] " if beta else ""
        os_name = core.device_os_name(self._fw_ident())
        ver = f["version"] if beta else f"{os_name} {f['version']}"
        base = f"{tag}{ver} ({f['build']}){'  ✔仍在签名' if f.get('signed') else ''}"
        text = self._fw_ipcc_suffix(f)
        return base + ("  |  " + text if text else "")

    def _relabel_firmwares(self):
        """Refresh the combobox labels (IPCC suffix) without touching anything else."""
        if not self.firmwares:
            return
        idx = self.fw_combo.current()
        self.fw_combo.configure(values=[self._fw_label(f) for f in self.firmwares])
        if 0 <= idx < len(self.firmwares):
            self.fw_combo.current(idx)
        tree = self._fw_picker_tree
        if tree is None:
            return
        try:
            font = self._font_body
            need = font.measure("IPCC 版本")
            width = int(tree.column("ipcc", "width"))
            for i, f in enumerate(self.firmwares):
                iid = str(i)
                if not tree.exists(iid):
                    continue
                text = self._fw_picker_row(f)[3]
                tree.set(iid, "ipcc", text)
                need = max(need, font.measure(text))
            need += 32
            if need > width:
                tree.column("ipcc", width=need, minwidth=need)
        except tk.TclError:
            pass

    def _fw_picker_row(self, f: dict) -> tuple:
        """One picker row: 版本 / Build / 签名 / IPCC 版本 (full text, never truncated)."""
        beta = bool(f.get("beta")) or core.is_beta_firmware(f.get("version", ""), f.get("build", ""))
        if beta:
            ver = f"[{f.get('kind') or 'Beta'}] {f.get('version', '')}"
        else:
            ver = f"{core.device_os_name(self._fw_ident())} {f.get('version', '')}"
        build = str(f.get("build") or "")
        signed = "✔ 仍在签名" if f.get("signed") else ""
        names = list(self._fw_ipcc_names)
        ident = self._fw_ident()
        versions = {n: self.fw_ipcc.get(ident, build, n) for n in names}
        loading = {n for n in names if self.fw_ipcc.is_loading(ident, build, n)}
        # The picker has room, so always name every carrier (no "74.0" shorthand).
        parts, states = [], set()
        for n in names:
            short = n[:-7] if n.endswith(".bundle") else n
            v = versions.get(n)
            if v:
                parts.append(f"{short} {v}"); states.add("ok")
            elif v is None and n in loading:
                parts.append(f"{short} 读取中…"); states.add("loading")
            else:
                parts.append(f"{short} 未知"); states.add("unknown")
        if not parts:
            ipcc = ""
        elif states == {"loading"}:
            ipcc = "读取中…"
        elif states == {"unknown"}:
            ipcc = "未知"
        else:
            ipcc = " / ".join(parts)
        return (ver, build, signed, ipcc)

    def _open_fw_picker(self, event=None):
        if self._fw_picker is not None:
            self._close_fw_picker()
            return "break"
        if not self.firmwares:
            self._show_fw_ipcc_bar()
            if self._fw_list_loading:
                self._set_fw_ipcc_status("正在获取固件列表…", "正在获取固件列表，请稍候…")
            else:
                self._set_fw_ipcc_status(
                    "请先选择机型 ⓘ",
                    "请先加载并选择机型（或点击「按已连接设备自动选择」）",
                )
            return "break"
        if "disabled" in str(self.fw_combo.cget("state")):
            return "break"
        try:
            p = PALETTE
            font = self._font_body
            rows = [self._fw_picker_row(f) for f in self.firmwares]
            cols = ("ver", "build", "signed", "ipcc")
            heads = {"ver": "版本", "build": "Build", "signed": "签名", "ipcc": "IPCC 版本"}
            widths = {}
            for idx, c in enumerate(cols):
                w = self._font_small_bold.measure(heads[c])
                for r in rows:
                    w = max(w, font.measure(str(r[idx])))
                widths[c] = w + 32
            linespace = font.metrics("linespace")
            rowheight = max(28, linespace + 10)

            top = tk.Toplevel(self)
            top.withdraw()
            top.overrideredirect(True)
            border = ttk.Frame(top, style="FwPicker.TFrame", padding=1)
            border.pack(fill="both", expand=True)
            tree = ttk.Treeview(border, columns=cols, show="headings", selectmode="browse",
                                style="FwPicker.Treeview")
            for c in cols:
                tree.heading(c, text=heads[c], anchor="w")
                tree.column(c, width=widths[c], minwidth=widths[c],
                            stretch=(c == "ipcc"), anchor="w")
            vs = ttk.Scrollbar(border, orient="vertical", command=tree.yview)
            hs = ttk.Scrollbar(border, orient="horizontal", command=tree.xview)
            tree.configure(yscrollcommand=vs.set, xscrollcommand=hs.set)
            tree.grid(row=0, column=0, sticky="nsew")
            vs.grid(row=0, column=1, sticky="ns")
            hs.grid(row=1, column=0, sticky="ew")
            border.rowconfigure(0, weight=1)
            border.columnconfigure(0, weight=1)
            tree.tag_configure("odd", background=p["surface_alt"])
            tree.tag_configure("hover", background=p["row_hover"])
            tree.tag_configure("beta", foreground=p["warn"])
            tree.tag_configure("signed", foreground=p["success"])
            for i, r in enumerate(rows):
                fw = self.firmwares[i]
                tags = []
                if i % 2:
                    tags.append("odd")
                beta = bool(fw.get("beta")) or core.is_beta_firmware(
                    fw.get("version", ""), fw.get("build", ""))
                if beta:
                    tags.append("beta")
                elif fw.get("signed"):
                    tags.append("signed")
                tree.insert("", "end", iid=str(i), values=r, tags=tuple(tags))

            top.update_idletasks()
            screen_w = self.winfo_screenwidth()
            screen_h = self.winfo_screenheight()
            vroot_x = self.winfo_vrootx()
            vroot_y = self.winfo_vrooty()
            combo_w = max(self.fw_combo.winfo_width(), 360)
            width = min(max(sum(widths.values()) + 26, combo_w), max(360, screen_w - 32))
            heading_h = max(34, linespace + 18)
            hscroll_h = 16
            height = rowheight * min(max(len(rows), 1), 14) + heading_h + hscroll_h + 6
            x = self.fw_combo.winfo_rootx()
            max_x = vroot_x + screen_w - width - 12
            if x > max_x:
                x = max(vroot_x + 8, max_x)
            y = self.fw_combo.winfo_rooty() + self.fw_combo.winfo_height() + 2
            if y + height > vroot_y + screen_h - 36:
                y = max(vroot_y + 8, self.fw_combo.winfo_rooty() - height - 2)
            top.geometry(f"{width}x{height}{x:+d}{y:+d}")

            cur = self.fw_combo.current()
            if 0 <= cur < len(rows):
                iid = str(cur)
                tree.selection_set(iid)
                tree.focus(iid)
                tree.see(iid)

            self._fw_picker = top
            self._fw_picker_tree = tree
            self._fw_picker_hover = ""
            self._fw_picker_opened_at = time.monotonic()
            self._fw_picker_root_pos = (self.winfo_rootx(), self.winfo_rooty())

            tree.bind("<ButtonRelease-1>", self._fw_picker_click)
            tree.bind("<Motion>", self._fw_picker_motion)
            tree.bind("<Leave>", self._fw_picker_leave)
            tree.bind("<Return>", self._fw_picker_enter)
            tree.bind("<Escape>", lambda e: self._close_fw_picker())
            tree.bind("<MouseWheel>", self._fw_picker_wheel)
            tree.bind("<Shift-MouseWheel>", self._fw_picker_wheel_x)
            top.bind("<Button-1>", self._fw_picker_outside)
            top.bind("<Escape>", lambda e: self._close_fw_picker())
            top.bind("<FocusOut>", self._fw_picker_focus_out)

            # Owned non-topmost popup: always above this app window, never above other apps.
            top.transient(self)
            top.deiconify()
            top.lift(self)
            top.update_idletasks()
            try:
                top.grab_set()
            except tk.TclError:
                pass
            try:
                tree.focus_force()
            except tk.TclError:
                tree.focus_set()
            self._fw_picker_start_fg_watch()
        except tk.TclError:
            self._close_fw_picker()
        return "break"

    def _fw_picker_motion(self, event):
        tree = self._fw_picker_tree
        if tree is None:
            return
        row = tree.identify_row(event.y) if tree.identify_region(event.x, event.y) == "cell" else ""
        if row == self._fw_picker_hover:
            return
        if self._fw_picker_hover and tree.exists(self._fw_picker_hover):
            tags = [t for t in tree.item(self._fw_picker_hover, "tags") if t != "hover"]
            tree.item(self._fw_picker_hover, tags=tuple(tags))
        self._fw_picker_hover = row
        if row and tree.exists(row):
            tags = list(tree.item(row, "tags"))
            if "hover" not in tags:
                tags.append("hover")
                tree.item(row, tags=tuple(tags))

    def _fw_picker_leave(self, event=None):
        tree = self._fw_picker_tree
        if tree is not None and self._fw_picker_hover and tree.exists(self._fw_picker_hover):
            tags = [t for t in tree.item(self._fw_picker_hover, "tags") if t != "hover"]
            tree.item(self._fw_picker_hover, tags=tuple(tags))
        self._fw_picker_hover = ""

    def _fw_picker_click(self, event):
        tree = self._fw_picker_tree
        if tree is not None and tree.identify_region(event.x, event.y) == "cell":
            row = tree.identify_row(event.y)
            if row:
                try:
                    self._choose_fw(int(row))
                except ValueError:
                    pass
        return "break"

    def _fw_picker_enter(self, event=None):
        tree = self._fw_picker_tree
        if tree is not None:
            sel = tree.selection()
            if sel:
                try:
                    self._choose_fw(int(sel[0]))
                except ValueError:
                    pass
        return "break"

    def _fw_picker_wheel(self, event):
        tree = self._fw_picker_tree
        if tree is not None:
            tree.yview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _fw_picker_wheel_x(self, event):
        tree = self._fw_picker_tree
        if tree is not None:
            tree.xview_scroll(-int(event.delta / 120), "units")
        return "break"

    def _fw_picker_outside(self, event):
        top = self._fw_picker
        if top is None:
            return
        try:
            x, y = top.winfo_rootx(), top.winfo_rooty()
            w, h = top.winfo_width(), top.winfo_height()
            if x <= event.x_root < x + w and y <= event.y_root < y + h:
                return
        except tk.TclError:
            pass
        self._close_fw_picker()

    def _fw_picker_focus_out(self, event=None):
        if self._fw_picker is None:
            return
        if time.monotonic() - self._fw_picker_opened_at < 0.25:
            return
        try:
            self.after(120, self._fw_picker_check_focus)
        except tk.TclError:
            pass

    def _fw_picker_check_focus(self):
        top = self._fw_picker
        if top is None:
            return
        if time.monotonic() - self._fw_picker_opened_at < 0.25:
            return
        try:
            focus = self.focus_get()
        except (tk.TclError, KeyError):
            focus = None
        if focus is None:
            try:
                if self.focus_displayof() is None:
                    self._close_fw_picker()
            except tk.TclError:
                pass
            return
        try:
            if focus is top or str(focus).startswith(str(top)):
                return
            if focus is self or focus.winfo_toplevel() is self:
                self._close_fw_picker()
        except tk.TclError:
            self._close_fw_picker()

    def _on_root_unmap(self, event=None):
        if event is None or event.widget is self:
            self._close_fw_picker()
            if hasattr(self, "_fw_ipcc_tooltip"):
                self._fw_ipcc_tooltip.hide()

    def _on_root_configure(self, event=None):
        if self._fw_picker is None or (event is not None and event.widget is not self):
            return
        try:
            pos = (self.winfo_rootx(), self.winfo_rooty())
        except tk.TclError:
            return
        if pos != self._fw_picker_root_pos:
            self._close_fw_picker()

    def _choose_fw(self, idx: int):
        if not 0 <= int(idx) < len(self.firmwares):
            self._close_fw_picker()
            return
        self.fw_combo.current(int(idx))
        self._close_fw_picker()
        self.fw_combo.event_generate("<<ComboboxSelected>>")

    def _fw_picker_win_hwnds(self) -> tuple[int, int]:
        if os.name != "nt" or self._fw_picker is None:
            return 0, 0
        try:
            user32 = ctypes.windll.user32
            root_h = int(user32.GetAncestor(self.winfo_id(), 2))
            top_h = int(user32.GetAncestor(self._fw_picker.winfo_id(), 2))
            return root_h, top_h
        except Exception:  # noqa: BLE001
            return 0, 0

    def _fw_picker_start_fg_watch(self):
        self._cancel_after("_fw_picker_fg_after")
        self._fw_picker_fg_owned = False
        if os.name != "nt" or self._fw_picker is None:
            return
        try:
            fg = int(ctypes.windll.user32.GetForegroundWindow())
            root_h, top_h = self._fw_picker_win_hwnds()
            self._fw_picker_fg_owned = fg in (root_h, top_h) and fg != 0
            self._fw_picker_fg_after = self.after(120, self._fw_picker_watch_fg)
        except Exception:  # noqa: BLE001
            pass

    def _fw_picker_watch_fg(self):
        self._fw_picker_fg_after = None
        if self._fw_picker is None:
            return
        try:
            fg = int(ctypes.windll.user32.GetForegroundWindow())
            root_h, top_h = self._fw_picker_win_hwnds()
            if fg in (root_h, top_h) and fg != 0:
                self._fw_picker_fg_owned = True
            elif self._fw_picker_fg_owned and fg != 0:
                self._close_fw_picker()
                return
            self._fw_picker_fg_after = self.after(120, self._fw_picker_watch_fg)
        except (tk.TclError, Exception):  # noqa: BLE001
            self._close_fw_picker()

    def _close_fw_picker(self):
        self._cancel_after("_fw_picker_fg_after")
        self._fw_picker_fg_owned = False
        top, self._fw_picker = self._fw_picker, None
        self._fw_picker_tree = None
        self._fw_picker_hover = ""
        if top is None:
            return
        try:
            top.grab_release()
        except tk.TclError:
            pass
        try:
            top.destroy()
        except tk.TclError:
            pass

    def _fw_ipcc_carriers(self) -> list[str]:
        names = [b.name for b in self.bundles if b.name in self.checked]
        out: list[str] = []
        for n in names:
            if n and n not in out:
                out.append(n)
        # Only override the Chinese Big-4 default when the user explicitly selects a small set (1..4).
        # Batch selections such as "勾选全部可见" before flashing keep the Chinese Big-4 default.
        if 1 <= len(out) <= FW_IPCC_MAX_NAMES:
            if set(out) == set(DEFAULT_CN_CARRIERS):
                return list(DEFAULT_CN_CARRIERS)
            return out
        return list(DEFAULT_CN_CARRIERS)

    def _schedule_fw_ipcc(self, force_all: bool = False):
        names = tuple(self._fw_ipcc_carriers())
        if names != self._fw_ipcc_names:
            self._fw_ipcc_names = names
            self._relabel_firmwares()
        if not names or not self.firmwares:
            if self._fw_ipcc_active:
                self._cancel_fw_ipcc_run()
            if self.firmwares and not names:
                self._show_fw_ipcc_bar()
                self._set_fw_ipcc_status(
                    "等待选择运营商或设备 ⓘ",
                    "请先勾选运营商或连接手机后再读取 IPCC 版本",
                )
                self._sync_buttons()
            return
        ident = self._fw_ident()
        pool = self._fw_ipcc_pool
        request = self._fw_request
        if not ident or pool is None:
            if self._fw_ipcc_active:
                self._cancel_fw_ipcc_run()
            return
        if (self._fw_ipcc_active and not force_all and ident == self._fw_ipcc_ident
                and names == self._fw_ipcc_names and request == self._fw_ipcc_request):
            return

        order: list[dict] = []
        sel = self.fw_combo.current()
        if 0 <= sel < len(self.firmwares):
            order.append(self.firmwares[sel])
        order.extend(self.firmwares)
        jobs: list[tuple[str, str]] = []
        seen: set[str] = set()
        for f in order:
            build = str(f.get("build") or "")
            if not build or build in seen:
                continue
            seen.add(build)
            if self.fw_ipcc.missing(ident, build, names):
                jobs.append((build, str(f.get("url") or "")))
        total = len(self.firmwares)
        if not jobs:
            self._finish_fw_ipcc_cached(total)
            return

        self._start_fw_ipcc_online_run(ident, list(names), jobs, request)

    def _show_fw_ipcc_bar(self):
        if not self.fw_ipcc_bar.winfo_ismapped():
            self.fw_ipcc_bar.pack(side="left", fill="x", expand=True)

    def _set_fw_ipcc_status(self, short: str, detail: str = ""):
        self.fw_ipcc_lbl.configure(text=short)
        tip = detail.strip() if detail else short.strip()
        if hasattr(self, "_fw_ipcc_tooltip"):
            self._fw_ipcc_tooltip.set_text(tip)

    def _cancel_fw_ipcc_watchdog(self):
        after = getattr(self, "_fw_ipcc_watchdog", None)
        if after is not None:
            try:
                self.after_cancel(after)
            except tk.TclError:
                pass
            self._fw_ipcc_watchdog = None

    def _cancel_fw_ipcc_run(self):
        self._cancel_fw_ipcc_watchdog()
        self._fw_ipcc_run += 1
        self._fw_ipcc_active = False
        self._fw_ipcc_finished = 0
        self._fw_ipcc_failed = 0
        self._sync_buttons()

    def _finish_fw_ipcc_cached(self, total: int):
        already = (not self._fw_ipcc_active and self._fw_ipcc_jobs == 0
                   and self._fw_ipcc_done == total == self._fw_ipcc_total)
        if self._fw_ipcc_active:
            self._cancel_fw_ipcc_watchdog()
            self._fw_ipcc_run += 1
        self._fw_ipcc_active = False
        self._fw_ipcc_total = total
        self._fw_ipcc_done = total
        self._fw_ipcc_jobs = 0
        self._fw_ipcc_finished = 0
        self._fw_ipcc_failed = 0
        self._show_fw_ipcc_bar()
        self.fw_ipcc_prog.configure(maximum=max(total, 1), value=total)
        self._set_fw_ipcc_status(
            f"IPCC 已就绪 {total}/{total} ⓘ",
            f"固件 IPCC 版本已就绪（{total}/{total}），已全部从本地缓存加载，无需下载。",
        )
        if not already:
            self.log(f"固件 IPCC 版本已全部从缓存加载（{total} 个），无需下载")
        self._fw_ipcc_offer_slow = False
        self._sync_buttons()
        self._fw_ipcc_relabel_later()

    def _start_fw_ipcc_online_run(self, ident: str, names: list, jobs: list, request: int,
                                  refresh: bool = False):
        pool = self._fw_ipcc_pool
        if pool is None or not jobs:
            return
        self._cancel_fw_ipcc_watchdog()
        self._fw_ipcc_run += 1
        run_id = self._fw_ipcc_run
        self._fw_ipcc_active = True
        self._fw_ipcc_mode = "online"
        self._fw_ipcc_t0 = time.monotonic()
        self._fw_ipcc_request = request
        self._fw_ipcc_ident = ident
        self._fw_ipcc_total = len(self.firmwares)
        self._fw_ipcc_done = max(0, self._fw_ipcc_total - len(jobs))
        self._fw_ipcc_jobs = len(jobs)
        self._fw_ipcc_finished = 0
        self._fw_ipcc_failed = 0
        self._fw_ipcc_current = jobs[0][0] if jobs else ""
        self._fw_ipcc_deadline = time.monotonic() + 180
        self._show_fw_ipcc_bar()
        self.fw_ipcc_prog.configure(maximum=1, value=0)
        self._sync_buttons()
        self._fw_ipcc_relabel_later()
        shown = ", ".join(n[:-7] if n.endswith(".bundle") else n for n in names)
        self._set_fw_ipcc_status(
            "正在获取 IPCC 版本… ⓘ",
            f"正在从网上获取 IPCC 版本（{core.ONLINE_IPCC_SITE}）：{shown}，共 {len(jobs)} 个固件未缓存",
        )
        self.log(f"正在从网上获取 {ident} 的 IPCC 版本（{shown}，{len(jobs)} 个固件未缓存，"
                 f"来源 {core.ONLINE_IPCC_SITE}）")
        proxy = self.proxy.get().strip()
        try:
            pool.submit(self._fw_ipcc_online_job, run_id, request, ident,
                        [b for b, _ in jobs], list(names), proxy, refresh)
        except RuntimeError:  # pool already shut down: the window is closing
            self._cancel_fw_ipcc_run()
            return
        self._fw_ipcc_watchdog = self.after(1000, self._fw_ipcc_watchdog_tick, run_id)

    def _start_fw_ipcc_extract_run(self, ident: str, names: list, jobs: list):
        pool = self._fw_ipcc_pool
        if pool is None or not jobs:
            return
        request = self._fw_request
        self._cancel_fw_ipcc_watchdog()
        self._fw_ipcc_run += 1
        run_id = self._fw_ipcc_run
        self._fw_ipcc_active = True
        self._fw_ipcc_mode = "extract"
        self._fw_ipcc_request = request
        self._fw_ipcc_ident = ident
        self._fw_ipcc_total = len(self.firmwares)
        self._fw_ipcc_done = max(0, self._fw_ipcc_total - len(jobs))
        self._fw_ipcc_jobs = len(jobs)
        self._fw_ipcc_finished = 0
        self._fw_ipcc_failed = 0
        self._fw_ipcc_current = jobs[0][0]
        seconds = min(1800, max(120, ((len(jobs) + 2) // 3) * 45))
        self._fw_ipcc_deadline = time.monotonic() + seconds
        self._show_fw_ipcc_bar()
        self._fw_ipcc_update_view()
        self._sync_buttons()
        self.log(f"正在从固件读取 {len(jobs)} 个网上没有的 IPCC 版本（约 5–7 秒/个）")
        proxy = self.proxy.get().strip()
        for build, url in jobs:
            try:
                pool.submit(self._fw_ipcc_job, run_id, request, ident, build, url, list(names), proxy)
            except RuntimeError:  # pool already shut down: the window is closing
                self._cancel_fw_ipcc_run()
                return
        self._fw_ipcc_watchdog = self.after(1000, self._fw_ipcc_watchdog_tick, run_id)

    def _fw_ipcc_online_job(self, run_id, request, ident: str, builds: list,
                            names: list, proxy: str, refresh: bool = False):
        found: list = []
        missing: list = []
        if run_id != self._fw_ipcc_run or request != self._fw_request:
            return
        try:
            found, missing = core.fill_fw_ipcc_from_online(
                self.fw_ipcc, self.fw_online, ident, builds, names, proxy=proxy, log=self.log,
                progress=lambda n, d, t: self.ui(self._fw_ipcc_online_progress, run_id, n, d, t),
                refresh=refresh)
        except Exception as e:  # noqa: BLE001 - the worker must always report back
            self.log(f"从 {core.ONLINE_IPCC_SITE} 获取 IPCC 版本失败：{e}")
        finally:
            if run_id == self._fw_ipcc_run and request == self._fw_request:
                self.ui(self._fw_ipcc_online_done, run_id, found, missing)

    def _fw_ipcc_online_progress(self, run_id, name, done, total):
        if run_id != self._fw_ipcc_run or not self._fw_ipcc_active:
            return
        self.fw_ipcc_prog.configure(maximum=max(total, 1), value=done)
        short = name[:-7] if isinstance(name, str) and name.endswith(".bundle") else name
        self._set_fw_ipcc_status(
            f"获取 IPCC 中 {done}/{total} ⓘ",
            f"正在从网上获取 IPCC 版本（{core.ONLINE_IPCC_SITE}）：{short} {done}/{total}",
        )

    def _fw_ipcc_online_done(self, run_id, found, missing):
        if run_id != self._fw_ipcc_run or not self._fw_ipcc_active:
            return
        self._cancel_fw_ipcc_watchdog()
        self._fw_ipcc_active = False
        self._fw_ipcc_done = self._fw_ipcc_total
        self._fw_ipcc_missing = list(missing)
        self._fw_ipcc_failed = len(missing)
        seconds = max(0.0, time.monotonic() - self._fw_ipcc_t0)
        ident, names = self._fw_ipcc_ident, list(self._fw_ipcc_names)
        have = sum(1 for f in self.firmwares
                   if any(self.fw_ipcc.get(ident, str(f.get("build") or ""), n) for n in names))
        msg = (f"固件 IPCC 版本已就绪：{have}/{self._fw_ipcc_total} 个有版本"
               f"（本次网上获取 {len(found)} 个，用时 {seconds:.1f} 秒）")
        if missing:
            msg += f"；{len(missing)} 个网上无数据或获取失败，可点“重新读取 IPCC 版本”"
            short = f"IPCC 已就绪 {have}/{self._fw_ipcc_total}（{len(missing)} 项无数据）ⓘ"
        else:
            short = f"IPCC 已就绪 {have}/{self._fw_ipcc_total} ⓘ"
        self._set_fw_ipcc_status(short, msg)
        self.log(msg)
        if missing:
            self.log("网上无 IPCC 数据的固件：" + ", ".join(missing[:10]))
        self.fw_ipcc_prog.configure(maximum=max(self._fw_ipcc_total, 1), value=self._fw_ipcc_total)
        self._sync_buttons()
        self._fw_ipcc_relabel_later()
        offer, self._fw_ipcc_offer_slow = self._fw_ipcc_offer_slow, False
        if offer and missing:
            ident, names = self._fw_ipcc_ident, list(self._fw_ipcc_names)
            self.after(50, self._offer_slow_fw_ipcc, ident, names, list(missing))

    def _offer_slow_fw_ipcc(self, ident: str, names: list, missing: list):
        if not missing:
            return
        if ident != self._fw_ident() or tuple(names) != tuple(self._fw_ipcc_names):
            return
        n = len(missing)
        msg = (f"还有 {n} 个固件网上没有 IPCC 数据（多为 iOS 17 及更早或部分 Beta）。\n\n"
               f"要从固件逐个读取吗？每个约下载 17 MB、5–7 秒，共约 {math.ceil(n * 6 / 3 / 60)} 分钟。")
        if not messagebox.askyesno("从固件读取", msg, default=messagebox.NO):
            return
        if ident != self._fw_ident() or tuple(names) != tuple(self._fw_ipcc_names):
            return
        want = set(str(b) for b in missing)
        jobs = [(str(f.get("build") or ""), str(f.get("url") or ""))
                for f in self.firmwares if str(f.get("build") or "") in want]
        if not jobs:
            self.log("当前固件列表里没有这些版本，无法从固件读取")
            return
        self.fw_ipcc.forget(ident, [b for b, _ in jobs], list(names))
        self._start_fw_ipcc_extract_run(ident, list(names), jobs)

    def _fw_ipcc_job(self, run_id, request, ident: str, build: str, url: str,
                     names: list[str], proxy: str):
        if run_id != self._fw_ipcc_run or request != self._fw_request:
            return
        if time.monotonic() >= self._fw_ipcc_deadline:
            return
        try:
            core.read_firmware_ipcc(self.fw_ipcc, ident, build, url, names, proxy=proxy, log=self.log)
        finally:
            if run_id == self._fw_ipcc_run and request == self._fw_request:
                failed = not any(self.fw_ipcc.get(ident, build, n) for n in names)
                self.ui(self._fw_ipcc_progress, run_id, build, failed)

    def _fw_ipcc_progress(self, run_id, build: str, failed: bool):
        if run_id != self._fw_ipcc_run or not self._fw_ipcc_active:
            return
        self._fw_ipcc_finished += 1
        self._fw_ipcc_done = min(self._fw_ipcc_total, self._fw_ipcc_done + 1)
        if failed:
            self._fw_ipcc_failed += 1
        self._fw_ipcc_current = build
        self._fw_ipcc_update_view()
        if self._fw_ipcc_finished >= self._fw_ipcc_jobs:
            self._fw_ipcc_finish_run()

    def _fw_ipcc_update_view(self):
        self.fw_ipcc_prog.configure(maximum=max(self._fw_ipcc_total, 1), value=self._fw_ipcc_done)
        detail = self._fw_ipcc_status_text()
        if not self._fw_ipcc_active:
            if self._fw_ipcc_failed:
                short = f"IPCC 已就绪 {self._fw_ipcc_done}/{self._fw_ipcc_total}（失败 {self._fw_ipcc_failed}）ⓘ"
            else:
                short = f"IPCC 已就绪 {self._fw_ipcc_done}/{self._fw_ipcc_total} ⓘ"
        elif self._fw_ipcc_mode == "extract":
            short = f"读取固件 IPCC {self._fw_ipcc_done}/{self._fw_ipcc_total} ⓘ"
        else:
            short = f"获取 IPCC 中 {self._fw_ipcc_done}/{self._fw_ipcc_total} ⓘ"
        self._set_fw_ipcc_status(short, detail)
        self._fw_ipcc_relabel_later()

    def _fw_ipcc_status_text(self) -> str:
        if not self._fw_ipcc_active:
            if self._fw_ipcc_failed:
                return (f"完成 {self._fw_ipcc_done}/{self._fw_ipcc_total}，失败 {self._fw_ipcc_failed} 个"
                        "（失败项下次会重试）")
            return f"固件 IPCC 版本已就绪（{self._fw_ipcc_done}/{self._fw_ipcc_total}）"
        build = self._fw_ipcc_current
        f = next((f for f in self.firmwares if str(f.get("build") or "") == build), None)
        if f is not None:
            beta = bool(f.get("beta")) or core.is_beta_firmware(f.get("version", ""), f.get("build", ""))
            os_name = core.device_os_name(self._fw_ident())
            ver = str(f.get("version") or "")
            desc = (ver if beta else f"{os_name} {ver}") + f" ({build})"
        else:
            desc = build or "固件"
        if self._fw_ipcc_mode == "extract":
            return f"正在从固件读取 IPCC 版本：{self._fw_ipcc_done}/{self._fw_ipcc_total}  {desc}"
        return (f"正在从网上获取 IPCC 版本（{core.ONLINE_IPCC_SITE}）："
                f"{self._fw_ipcc_done}/{self._fw_ipcc_total}")

    def _fw_ipcc_finish_run(self):
        if not self._fw_ipcc_active:
            return
        self._cancel_fw_ipcc_watchdog()
        self._fw_ipcc_active = False
        self._fw_ipcc_done = self._fw_ipcc_total
        self._fw_ipcc_update_view()
        if self._fw_ipcc_failed:
            msg = (f"完成 {self._fw_ipcc_done}/{self._fw_ipcc_total}，失败 {self._fw_ipcc_failed} 个"
                   "（失败项下次会重试）")
            short = f"IPCC 已就绪 {self._fw_ipcc_done}/{self._fw_ipcc_total}（失败 {self._fw_ipcc_failed}）ⓘ"
        else:
            msg = f"固件 IPCC 版本已就绪（{self._fw_ipcc_done}/{self._fw_ipcc_total}）"
            short = f"IPCC 已就绪 {self._fw_ipcc_done}/{self._fw_ipcc_total} ⓘ"
        self._set_fw_ipcc_status(short, msg)
        self.log(msg)
        self._sync_buttons()

    def _fw_ipcc_watchdog_tick(self, run_id, interval_ms: int = 1000):
        if run_id != self._fw_ipcc_run or not self._fw_ipcc_active:
            return
        if time.monotonic() < self._fw_ipcc_deadline:
            self._fw_ipcc_watchdog = self.after(interval_ms, self._fw_ipcc_watchdog_tick, run_id, interval_ms)
            return
        self._fw_ipcc_watchdog = None
        self._fw_ipcc_active = False
        self._fw_ipcc_run += 1
        msg = f"读取超时，已解锁（完成 {self._fw_ipcc_done}/{self._fw_ipcc_total}，其余下次重试）"
        self._set_fw_ipcc_status(f"读取超时 {self._fw_ipcc_done}/{self._fw_ipcc_total} ⓘ", msg)
        self.log(msg)
        self._sync_buttons()
        self._fw_ipcc_relabel_later()

    def _fw_ipcc_relabel_later(self):
        if self._fw_ipcc_relabel:
            return
        self._fw_ipcc_relabel = True
        self._fw_relabel_after = self.after(150, self._fw_ipcc_relabel_now)

    def _fw_ipcc_relabel_now(self):
        self._fw_ipcc_relabel = False
        self._relabel_firmwares()

    def _fw_ipcc_tick(self, interval_ms: int = 700):
        names = tuple(self._fw_ipcc_carriers())
        if names != self._fw_ipcc_names:
            self._fw_ipcc_names = names
            self._relabel_firmwares()
            self._schedule_fw_ipcc()
        self._fw_tick_after = self.after(interval_ms, self._fw_ipcc_tick, interval_ms)

    def _fw_list_refresh_tick(self):
        """Periodically refresh the current model's firmware list and read only new builds."""
        self._fw_list_refresh_after = self.after(FW_LIST_REFRESH_MS, self._fw_list_refresh_tick)
        if self.busy or self._fw_ipcc_active or self._fw_list_loading:
            return
        if not (0 <= self.dev_combo.current() < len(self.iphones)):
            return
        build = ""
        idx = self.fw_combo.current()
        if 0 <= idx < len(self.firmwares):
            build = str(self.firmwares[idx].get("build") or "")
        self.log("定时刷新当前机型的固件列表（仅下载尚未缓存的新固件）")
        self._load_firmwares(select_build=build)

    def _reread_fw_ipcc(self):
        ident = self._fw_ident()
        names = self._fw_ipcc_carriers()
        if not ident or not self.firmwares:
            self.log("请先加载机型和固件列表，再重新读取 IPCC 版本")
            return
        if not names:
            self.log("请先连接手机（按 SIM 卡）或在 ② 里勾选运营商，才知道要读取哪个运营商的 IPCC 版本")
            return
        shown = ", ".join(n[:-7] if n.endswith(".bundle") else n for n in names)
        msg = (f"从网上重新获取当前机型（{ident}）和运营商（{shown}）的 IPCC 版本？\n\n"
               "通常几秒完成；已保存的版本会保留（网上有新数据时更新）。"
               "网上没有的固件会再询问是否从固件读取（较慢）。")
        if not messagebox.askyesno("重新读取 IPCC 版本", msg, default=messagebox.NO):
            return
        self.log(f"从网上重新获取 IPCC 版本：{shown}")
        builds = [str(f.get("build") or "") for f in self.firmwares if f.get("build")]
        self.fw_ipcc.forget(ident, builds, names)
        self.fw_online.invalidate(names)
        self._fw_ipcc_names = tuple(names)
        self._fw_ipcc_offer_slow = True
        self._relabel_firmwares()
        jobs = [(str(f.get("build") or ""), str(f.get("url") or "")) for f in self.firmwares if f.get("build")]
        self._start_fw_ipcc_online_run(ident, list(names), jobs, self._fw_request, refresh=True)

    def _auto_firmware(self):
        if self.dev_info:
            self._auto_firmware_for_connected()
        elif self.sel_udid:
            self._read_device(select_firmware=True)
        else:
            self._refresh_devices(select_firmware=True)

    def _browse(self):
        p = filedialog.askopenfilename(title="选择 IPSW 固件", filetypes=[("iOS 固件", "*.ipsw"), ("所有文件", "*.*")])
        if p:
            self.local_path.set(p)
            self.src_mode.set("local")
            self._sync_src_mode()

    def _source(self) -> tuple[str, str, str]:
        if self.src_mode.get() == "local":
            p = self.local_path.get().strip().strip('"')
            if not p or not Path(p).is_file():
                raise RuntimeError("请选择存在的本地 IPSW 文件")
            return p, Path(p).stem, ""
        i = self.fw_combo.current()
        model = self.dev_combo.current()
        if not 0 <= i < len(self.firmwares) or not 0 <= model < len(self.iphones):
            raise RuntimeError("请先选择机型和固件版本（或切换到本地 IPSW）")
        f = self.firmwares[i]
        d = self.iphones[model]["identifier"]
        beta = bool(f.get("beta")) or core.is_beta_firmware(f.get("version", ""), f.get("build", ""))
        ver = re.sub(r"[^0-9A-Za-z.]+", "", f["version"].replace(" ", "-")) if beta else f["version"]
        return f["url"], f"{d}_{ver}_{f['build']}", d

    def _extract(self):
        try:
            src, tag, device = self._source()
            out = OUT_ROOT / core.checked_filename(tag.replace(",", "_")) / "bundles"
        except Exception as e:  # noqa: BLE001
            messagebox.showwarning("提示", str(e))
            return
        proxy = self.proxy.get().strip()

        def job():
            self.log(f"开始提取: {src}")
            res = core.extract_bundles(src, out, log=self.log, proxy=proxy, device=device,
                                       progress=lambda i, n: self.ui(self.prog.configure, maximum=max(n, 1), value=i))
            self.ui(self._set_bundle_dir, out)
            if res.errors:
                self.log(f"有 {len(res.errors)} 个文件提取失败（见上方警告），其余正常")
        self.run_bg(job)

    def _open_existing(self):
        p = filedialog.askdirectory(title="选择包含 *.bundle 的目录", initialdir=str(OUT_ROOT if OUT_ROOT.exists() else APP_DIR))
        if p:
            self._set_bundle_dir(Path(p))

    def _set_bundle_dir(self, d: Path):
        d = Path(d)
        try:
            bundles = core.scan_bundles(d, log=self.log)
            info = core.read_firmware_info(d, log=self.log)
        except OSError as e:
            self.log(f"载入目录 {d} 失败: {e}")
            return
        self.bundle_dir, self.bundles, self.fw_info = d, bundles, info
        self.checked &= {b.name for b in self.bundles}
        # never keep non-carrier system packages checked
        self.checked -= {b.name for b in self.bundles if core.skip_reason(b)}
        self._update_source_badge()
        self._refresh_tree()
        fi = self.fw_info
        beta_note = ""
        if fi.get("build_version") and core.is_beta_firmware(fi.get("product_version", ""), fi["build_version"]):
            beta_note = "  [Beta/RC 固件]"
        os_name = core.device_os_name(fi.get("devices"))
        self.log(f"已载入 {len(self.bundles)} 个运营商 bundle  ({self.bundle_dir})"
                 + (f"  固件 {os_name} {fi.get('product_version')} {fi.get('build_version')}{beta_note}"
                    f" 适用 {','.join(fi.get('devices') or [])}" if fi else ""))
        skipped = [b.short for b in self.bundles if core.skip_reason(b)]
        if skipped:
            self.log(f"已排除 {len(skipped)} 个非运营商系统包（刷入无效）: {', '.join(skipped)}")

    def _load_last(self):
        """Start clean with no pre-loaded carrier bundles until a firmware is extracted or opened."""
        self._update_source_badge()
        self._refresh_tree()
        self.log("提示: 选择“在线获取”→ 加载机型列表 → 选机型/版本 → 一键提取运营商；"
                 "或点击“打开已提取目录…”；连接已信任设备后会自动同步机型和卡槽信息。")

    # ------------------------------------------------------------------ list
    def _sort_by(self, col: str):
        if self._sort_col == col:
            self._sort_rev = not self._sort_rev
        else:
            self._sort_col = col
            self._sort_rev = False
        self._refresh_tree()

    def _visible(self):
        s = self.search.get().strip().lower()
        terms = s.split()
        only_checked = self.only_checked.get()
        items = []
        for b in self.bundles:
            if only_checked and b.name not in self.checked:
                continue
            t = b.search_text()
            if all(x in t for x in terms):
                items.append(b)
        if self._sort_col == "name":
            items.sort(key=lambda b: b.short.lower(), reverse=self._sort_rev)
        elif self._sort_col == "carrier":
            items.sort(key=lambda b: (b.carrier or "").lower(), reverse=self._sort_rev)
        elif self._sort_col == "version":
            items.sort(key=lambda b: core.version_tuple(b.version or ""), reverse=self._sort_rev)
        return items

    def _refresh_tree(self):
        self.tree.delete(*self.tree.get_children())
        n = 0
        for idx, b in enumerate(self._visible()):
            sims = ", ".join(b.sims[:12]) + (" ..." if len(b.sims) > 12 else "")
            is_special = bool(core.skip_reason(b))
            short = b.short if not is_special else "⚠ " + b.short
            is_checked = b.name in self.checked
            tags = []
            if is_checked:
                tags.append("checked")
            elif idx % 2:
                tags.append("odd")
            if is_special:
                tags.append("special")
            self.tree.insert(
                "",
                "end",
                iid=b.name,
                values=(CHECK if is_checked else UNCHECK, short, b.carrier, b.version, sims),
                tags=tuple(tags),
            )
            n += 1
        if not self.bundles:
            self.count_lbl.configure(text="未载入固件运营商配置")
        else:
            self.count_lbl.configure(text=f"显示 {n} / 共 {len(self.bundles)} · 已勾选 {len(self.checked)}")
        self._update_empty_state()

    def _set_checked(self, name: str, on: bool):
        (self.checked.add if on else self.checked.discard)(name)
        if self.tree.exists(name):
            if not on and self.only_checked.get():
                self.tree.delete(name)
            else:
                self.tree.set(name, "chk", CHECK if on else UNCHECK)
                cur_tags = [t for t in self.tree.item(name, "tags") if t not in ("checked", "odd")]
                if on:
                    cur_tags.insert(0, "checked")
                elif self.tree.index(name) % 2:
                    cur_tags.insert(0, "odd")
                self.tree.item(name, tags=tuple(cur_tags))
        if not self.bundles:
            self.count_lbl.configure(text="未载入固件运营商配置")
        else:
            self.count_lbl.configure(
                text=f"显示 {len(self.tree.get_children())} / 共 {len(self.bundles)} · 已勾选 {len(self.checked)}")
        self._update_empty_state()

    def _on_click(self, ev):
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return
        row = self.tree.identify_row(ev.y)
        if row and self.tree.identify_column(ev.x) == "#1":
            self._set_checked(row, row not in self.checked)
            return "break"

    def _on_double_click(self, ev):
        if self.tree.identify_region(ev.x, ev.y) != "cell":
            return
        row = self.tree.identify_row(ev.y)
        if row:
            self._set_checked(row, row not in self.checked)
            return "break"

    def _toggle_selection(self):
        sel = self.tree.selection()
        on = any(s not in self.checked for s in sel)
        for s in sel:
            self._set_checked(s, on)

    def _check_visible(self):
        skipped = []
        for b in self._visible():
            if b.is_special:
                skipped.append(b.short)
                continue
            self._set_checked(b.name, True)
        if skipped:
            self.log("已跳过非运营商的系统包（需要可手动勾选）: " + ", ".join(skipped))

    def _uncheck_all(self):
        self.checked.clear()
        self._refresh_tree()

    def _check_cn(self):
        cn = {"46000", "46002", "46004", "46007", "46008", "46001", "46006", "46009", "46003", "46005", "46011", "46012", "46015"}
        hit = 0
        for b in self.bundles:
            if b.name.endswith("_cn.bundle") and any(s.split("_")[0] in cn for s in b.sims):
                self._set_checked(b.name, True)
                hit += 1
        if self.only_checked.get():
            self._refresh_tree()
        self.log(f"已勾选 {hit} 个中国大陆运营商 bundle（移动/联通/电信/广电）")

    # ------------------------------------------------------------------ device
    def _refresh_devices(self, select_firmware=False):
        if not core.pmd3_available():
            messagebox.showerror("出错了", "未安装 pymobiledevice3，请先运行 Install First.bat")
            return
        self.log("查找 USB 设备...")
        self._refresh_reason = "firmware" if select_firmware else "manual"
        self._poll_devices()

    def _on_phone_selected(self):
        i = self.phone_combo.current()
        if 0 <= i < len(self.devices):
            self.sel_udid = self.devices[i]["udid"]
            self.dev_info = {}
            self.sim_lbl.configure(text="正在读取设备信息…")
            self._update_header_device_badge()
            self._read_device()

    def _udid(self) -> str:
        if not self.sel_udid:
            raise RuntimeError("请先连接手机并点击“刷新设备”")
        return self.sel_udid

    def _read_device(self, automatic=False, select_firmware=False):
        udid = self.sel_udid
        request = object()
        self._device_request = request

        def job():
            try:
                info = core.device_info(udid, use_cache=automatic)
            except Exception as e:  # report the worker result on the UI thread
                self.ui(finish, None, e)
            else:
                self.ui(finish, info, None)

        def finish(info, error):
            if udid != self.sel_udid or request is not self._device_request:
                return
            self._device_request = None
            if error is not None:
                if automatic and isinstance(error, core.DeviceNotPaired):
                    if udid not in self._trust_hinted:
                        self._trust_hinted.add(udid)
                        self.log(str(error))
                else:
                    self.log(f"同步设备信息失败: {error}")
                    if not automatic:
                        messagebox.showerror("出错了", str(error))
                return
            self._show_device_info(udid, info)
            if automatic and self.bundles:
                self._check_by_sim()
            if automatic or select_firmware:
                self._auto_firmware_for_connected()

        self.run_bg(job, busy=False)

    def _phone_label(self, d: dict) -> str:
        ipcc = self.dev_ipcc.get(d["udid"], "")
        return (f"{d['name']}  {d['product']}  {core.device_os_name(str(d['product']))} {d['ios']}"
                + (f"  |  {ipcc}" if ipcc else "")
                + f"  ({d['udid']})")

    def _refresh_phone_values(self):
        self.phone_combo.configure(values=[self._phone_label(d) for d in self.devices])
        i = next((k for k, d in enumerate(self.devices) if d["udid"] == self.sel_udid), -1)
        if i >= 0:
            self.phone_combo.current(i)

    def _show_device_info(self, udid, info):
        ipcc = core.ipcc_version_text(info)
        self.dev_ipcc[udid] = ipcc
        self._refresh_phone_values()
        if udid != self.sel_udid:
            return
        self.dev_info = info
        self._update_header_device_badge()
        slots = core.sim_slots(info)
        pv = info.get("ProductVersion", "")
        bv = info.get("BuildVersion", "")
        pt = info.get("ProductType", "")
        os_name = core.device_os_name(pt)
        fw_tag = "  " if core.is_beta_firmware(pv, bv) else ""
        lines = [f"{info.get('DeviceName', '')}  {pt}  "
                 f"{os_name} {pv}{fw_tag} ({bv})  |  {ipcc}"]
        if fw_tag:
            self.log(f"当前设备运行的是 Beta/RC 固件：{os_name} {pv} ({bv})")
        if slots:
            for s in slots:
                lines.append(f"  卡槽{s['slot']}: {s['bundle_id']}  当前运营商版本 {s['version']}  "
                             f"MCC/MNC {s['mcc']}/{s['mnc']}" + (f"  GID1 {s['gid1']}" if s['gid1'] else ""))
        else:
            lines.append("  未读到 SIM 信息（无卡 / iPad Wi-Fi 版 / iOS 未提供）。仍可手动勾选运营商刷入。")
        self.sim_lbl.configure(text="\n".join(lines))
        self.log("设备: " + " | ".join(lines))

    def _check_by_sim(self):
        if not self.dev_info:
            messagebox.showinfo("提示", "请先在 ③ 中连接并刷新设备")
            return
        slots = core.sim_slots(self.dev_info)
        hit = []
        for s in slots:
            if not s["mcc"]:
                continue
            for b in self.bundles:
                if core.skip_reason(b):
                    continue
                if b.matches(s["mcc"], s["mnc"]):
                    self._set_checked(b.name, True)
                    hit.append(b.short)
        if self.only_checked.get():
            self._refresh_tree()
        self.log("按 SIM 卡勾选: " + (", ".join(sorted(set(hit))) if hit else "没有匹配的 bundle"))

    # ------------------------------------------------------- device auto-sync
    def _start_device_watch(self, interval_ms: int = 2500):
        """Watch USB devices: trusted ones sync silently, untrusted get a single hint."""
        self._watch_tick(interval_ms)

    def _watch_tick(self, interval_ms: int = 2500):
        if not self.busy and core.pmd3_available():
            self._poll_devices()
        self._watch_after = self.after(interval_ms, self._watch_tick, interval_ms)

    def _poll_devices(self):
        if not self._watch_busy:
            self._watch_busy = True
            threading.Thread(target=self._watch_job, daemon=True).start()

    def _watch_job(self):
        try:
            devices = core.list_devices()
        except Exception as e:  # noqa: BLE001
            self.ui(self._devices_loaded, [], str(e))
        else:
            self.ui(self._devices_loaded, devices, None)

    def _devices_loaded(self, devices, error):
        self._watch_busy = False
        reason, self._refresh_reason = self._refresh_reason, ""
        if error is not None:
            self.log(f"设备轮询: {error}")
            if reason:
                messagebox.showerror("出错了", error)
            return
        previous = {d["udid"] for d in self.devices}
        current = {d["udid"] for d in devices}
        force, self._force_reread = self._force_reread, False
        if not reason and not force and current == previous:
            return
        self.dev_ipcc = {u: t for u, t in self.dev_ipcc.items() if u in current}
        self.devices = devices
        self.phone_combo.configure(values=[self._phone_label(d) for d in devices])
        if not devices:
            self._device_request = None
            self.sel_udid = ""
            self.dev_info = {}
            self.phone_combo.set("")
            self.sim_lbl.configure(text="未读取设备（USB 连接并信任后将自动同步设备与卡槽信息）")
            self._update_header_device_badge()
            if reason:
                self.log("没有找到设备：请用数据线连接、解锁手机，并确认已安装 iTunes / Apple Devices（提供 Apple Mobile Device 驱动）")
            return
        idx = 0
        if not reason:
            new = current - previous
            target = new or {self.sel_udid}
            idx = next((i for i, d in enumerate(devices) if d["udid"] in target), 0)
        udid = devices[idx]["udid"]
        self.phone_combo.current(idx)
        if not reason and not force and udid == self.sel_udid:
            return
        self.sel_udid = udid
        self.dev_info = {}
        self.sim_lbl.configure(text="正在读取设备信息…")
        self._update_header_device_badge()
        self._read_device(automatic=not reason, select_firmware=reason == "firmware")

    def _auto_firmware_for_connected(self, load=True):
        pt = self.dev_info.get("ProductType", "")
        if not pt:
            self.log("未读取到手机型号，请先连接手机并点击“刷新设备”")
            return
        if not self.iphones and load:
            self._load_iphones(select_for=self.sel_udid)
            return
        for k, d in enumerate(self.iphones):
            if d["identifier"] == pt:
                self.dev_combo.current(k)
                self._load_firmwares()
                self.log(f"已按手机自动选择机型 {d['name']} [{pt}]")
                return
        self.log(f"ipsw.me 中找不到 {pt}，请手动选择机型")

    # ------------------------------------------------------------------ actions
    def _selected(self) -> list[core.Bundle]:
        sel = [b for b in self.bundles if b.name in self.checked]
        if not sel:
            raise RuntimeError("请先勾选至少一个运营商")
        return sel

    def _ipcc_dir(self) -> Path:
        base = self.bundle_dir.parent if self.bundle_dir and self.bundle_dir.name == "bundles" else (self.bundle_dir or OUT_ROOT)
        return base / "ipcc"

    def _build_ipccs(self, sel, directory: Path, fw_info: dict) -> tuple[list[tuple[core.Bundle, Path]], list[str]]:
        """Package every real carrier bundle; bad / non-carrier ones are skipped, never abort the batch."""
        out, failed = [], []
        todo = []
        for b in sel:
            why = core.skip_reason(b)
            if why:
                self.log(f"  ⏭ 跳过 {b.short}：{why}（刷入也不会生效）")
                failed.append(f"{b.short}: 已跳过 - {why}")
                continue
            todo.append(b)
        if not todo:
            return out, failed
        for k, b in enumerate(todo, 1):
            try:
                p = core.make_ipcc(b.path, directory / core.ipcc_name(b, fw_info))
                ok, msg = core.validate_ipcc(p)
                if not ok:
                    raise RuntimeError(msg)
                for w in core.ipcc_warnings(p):
                    self.log(f"  提示 {b.short}: {w}")
                out.append((b, p))
            except Exception as e:  # noqa: BLE001
                failed.append(f"{b.short}: 打包失败 - {e}")
                self.log(f"  ✘ {b.short} 打包失败，已跳过: {e}")
            self.ui(self.prog.configure, maximum=len(todo), value=k)
        return out, failed

    def _export(self):
        try:
            sel = self._selected()
        except Exception as e:  # noqa: BLE001
            messagebox.showwarning("提示", str(e)); return

        directory, fw_info = self._ipcc_dir(), self.fw_info

        def job():
            res, failed = self._build_ipccs(sel, directory, fw_info)
            if not res and all(core.skip_reason(b) for b in sel):
                self.log("没有可导出的运营商配置：选中的都是系统数据库/兜底包"
                         "（OtherKnown / Default / Unknown），刷入无效。请改选 CMCC_cn、Unicom_cn 之类的真实运营商包。")
                self.ui(messagebox.showwarning, "没有可导出的包",
                        "选中的都是系统包（OtherKnown / Default / Unknown），不是运营商配置，刷入无效。\n"
                        "请勾选真实的运营商 bundle（例如 CMCC_cn、Unicom_cn）。")
                return
            for _, p in res:
                self.log(f"已生成 {p.name}  ({p.stat().st_size // 1024} KB)")
            self.log(f"共导出 {len(res)} 个 IPCC -> {directory}" + (f"，{len(failed)} 个跳过/失败" if failed else ""))
            if failed:
                self.ui(messagebox.showwarning, "部分跳过/失败",
                        f"成功 {len(res)} 个，跳过/失败 {len(failed)} 个：\n" + "\n".join(failed[:15]))
        self.run_bg(job)

    def _install(self):
        if self.busy or self._device_request is not None or self._refresh_reason:
            messagebox.showinfo("请稍候", "有任务正在进行中")
            return
        try:
            sel = self._selected()
            udid = self._udid()
        except Exception as e:  # noqa: BLE001
            messagebox.showwarning("提示", str(e)); return
        real = [b for b in sel if not core.skip_reason(b)]
        if not real:
            messagebox.showwarning("没有可刷入的运营商",
                                   "选中的都是系统包（OtherKnown / Default / Unknown），不是运营商配置，刷入无效。\n"
                                   "请勾选真实的运营商 bundle（如 CMCC_cn、Unicom_cn）。")
            return
        warn = []
        pt = self.dev_info.get("ProductType", "")
        devs = self.fw_info.get("devices") or []
        if pt and devs and pt not in devs:
            warn.append(f"• 固件适用机型 {', '.join(devs)}，与手机 {pt} 不同。bundle 里的机型专用配置可能不含你的机型，"
                        f"建议提取本机型的固件。")
        slots = core.sim_slots(self.dev_info)
        for s in slots:
            if not s["mcc"] or not s["version"]:
                continue
            for b in real:
                if b.matches(s["mcc"], s["mnc"]) and core.version_tuple(b.version) <= core.version_tuple(s["version"]):
                    warn.append(f"• {b.short} 版本 {b.version} 不高于卡槽{s['slot']}当前版本 {s['version']}，"
                                f"刷入后 iOS 很可能继续使用现有版本。")
        special = [b.short for b in sel if core.skip_reason(b)]
        if special:
            warn.append(f"• {', '.join(special)} 是系统数据库/兜底包，不是运营商配置，本次已跳过。")
        names = "\n".join(f"  {b.short} ({b.carrier} v{b.version})" for b in real[:20]) + ("\n  ..." if len(real) > 20 else "")
        msg = (f"将依次把 {len(real)} 个运营商配置安装到手机：\n{names}\n\n"
               "iOS 会按每张 SIM / eSIM 的 MCC/MNC 自动为各卡槽选用对应的 bundle，所以装多个即可覆盖所有卡槽。\n"
               "只接受苹果签名的原版 bundle（本工具从官方固件提取，未修改）。\n")
        if warn:
            msg += "\n注意：\n" + "\n".join(warn) + "\n"
        msg += "\n继续？"
        directory, fw_info = self._ipcc_dir(), self.fw_info
        if not messagebox.askyesno("确认刷入", msg):
            return

        def job():
            res, failed = self._build_ipccs(sel, directory, fw_info)
            if not res:
                self.log("没有可安装的运营商配置，已取消。")
                self.ui(messagebox.showwarning, "没有可安装的运营商", "\n".join(failed[:15]))
                return
            done = []
            for k, (b, p) in enumerate(res, 1):
                self.log(f"[{k}/{len(res)}] 安装 {p.name} ...")
                try:
                    ok = core.install_ipcc(udid, p, log=self.log)
                    err = "" if ok else "手机拒绝或安装出错（详见日志）"
                except Exception as e:  # noqa: BLE001
                    ok, err = False, str(e)
                self.log(("  ✔ 设备返回安装完成" if ok else f"  ✘ 安装失败（继续下一个）: {err}") + f": {b.short}")
                if ok:
                    done.append(b.short)
                else:
                    failed.append(f"{b.short}: {err}")
                self.ui(self.prog.configure, maximum=len(res), value=k)
            ok_n = len(done)
            self.log(f"完成：{ok_n}/{len(res)} 个被设备接受，{len(failed)} 个失败。"
                     f"请重启手机（有时需重启两次），然后到 设置 > 通用 > 关于本机 > 运营商 查看版本号确认是否生效。")
            try:
                self.ui(self._show_device_info, udid, core.device_info(udid))
            except Exception as e:  # keep the install summary if the follow-up read fails
                self.log(f"刷入后刷新设备信息失败: {e}")
            summary = f"成功 {ok_n} 个：{', '.join(done) or '无'}"
            if failed:
                summary += f"\n失败 {len(failed)} 个：\n" + "\n".join("  " + x for x in failed[:15])
            self.ui(messagebox.showinfo if not failed else messagebox.showwarning, "刷入结果",
                    f"{summary}\n\n请重启手机后在 设置>通用>关于本机>运营商 核对版本号。\n"
                    f"（“安装完成”只代表手机收下了文件，是否生效以版本号为准）")
        self.run_bg(job)

    def _restore_original(self):
        if self.busy or self._device_request is not None or self._refresh_reason:
            messagebox.showinfo("请稍候", "有任务正在进行中")
            return
        try:
            udid = self._udid()
        except Exception as e:  # noqa: BLE001
            messagebox.showwarning("提示", str(e)); return
        names: list[str] = []
        for s in core.sim_slots(self.dev_info):
            n = core.bundle_dir_name(s.get("bundle_id", ""))
            if n and n not in names:
                names.append(n)
        listed = "\n".join("  " + (n[:-7] if n.endswith(".bundle") else n) for n in names[:20]) \
            or "  （未读到卡槽运营商信息）"
        msg = (f"将把以下运营商配置还原为手机当前 iOS 版本系统自带的原版：\n{listed}\n\n"
               "• 这些 IPCC 会被安装到手机（不会删除手机上的任何东西）。\n"
               "• 安装过程中手机网络可能短暂中断。\n"
               "• 建议安装完成后重启手机。\n\n继续？")
        if not messagebox.askyesno("确认还原设备原 IPCC", msg, default=messagebox.NO):
            return
        proxy = self.proxy.get().strip()

        def job():
            self.log("正在读取设备信息并查找与当前系统版本完全一致的固件...")
            info = core.device_info(udid, use_cache=False)
            res = core.restore_original_ipcc(
                udid, info, proxy=proxy, log=self.log,
                progress=lambda k, n: self.ui(self.prog.configure, maximum=max(n, 1), value=k))
            restored, skipped, failed = res["restored"], res["skipped"], res["failed"]
            fw = res.get("firmware") or {}
            self.log(f"还原结束：已还原 {len(restored)} 个，已是系统原版 {len(skipped)} 个，失败 {len(failed)} 个。"
                     + (f"  系统原版固件 {fw.get('version', '')} ({fw.get('build', '')})" if fw else ""))
            try:
                self.ui(self._show_device_info, udid, core.device_info(udid))
            except Exception as e:  # keep the restore summary if the follow-up read fails
                self.log(f"还原后刷新设备信息失败: {e}")
            lines = [f"已还原 {len(restored)} 个：{', '.join(restored) or '无'}"]
            if skipped:
                lines.append(f"已是系统原版，无需还原 {len(skipped)} 个：{', '.join(skipped)}")
            if failed:
                lines.append(f"失败 {len(failed)} 个：\n" + "\n".join(f"  {n}: {why}" for n, why in failed[:15]))
            lines.append("")
            lines.append(RESTORE_NOTE)
            self.ui(messagebox.showinfo if not failed else messagebox.showwarning, "还原结果", "\n".join(lines))
        self.run_bg(job)

    def _restart_device(self):
        if self.busy or self._device_request is not None or self._refresh_reason:
            messagebox.showinfo("请稍候", "有任务正在进行中")
            return
        try:
            udid = self._udid()
        except Exception as e:  # noqa: BLE001
            messagebox.showwarning("提示", str(e)); return
        if not messagebox.askyesno("确认重启设备",
                                   "将重启手机，手机大约离线 1 分钟后重新连接。\n"
                                   "请先保存手机上未保存的内容，并结束正在进行的通话。\n\n继续？",
                                   default=messagebox.NO):
            return

        def job():
            self.log("正在重启设备...")
            core.restart_device(udid)
            self.log("已发送重启指令，手机大约离线 1 分钟后会自动重新连接并同步信息。")
            self.ui(self._after_restart)
        self.run_bg(job)

    def _after_restart(self):
        self._device_request = None
        self.devices = []
        self.sel_udid = ""
        self.dev_info = {}
        self.phone_combo.set("")
        self.phone_combo.configure(values=())
        self.sim_lbl.configure(text="未读取设备（设备正在重启，约 1 分钟后自动重连）")
        self._update_header_device_badge()
        # 手机重启期间会从 USB 消失再出现；即使没有消失，也强制让轮询重新读一次
        self._force_reread = True
        for delay in (15000, 30000, 60000):
            self.after(delay, self._request_device_reread)

    def _request_device_reread(self):
        self._force_reread = True

    def _open_out(self):
        d = self._ipcc_dir() if self.bundle_dir else OUT_ROOT
        d.mkdir(parents=True, exist_ok=True)
        if os.name == "nt":
            os.startfile(str(d))  # type: ignore[attr-defined]
        else:
            messagebox.showinfo("输出目录", str(d))


if __name__ == "__main__":
    _enable_windows_dpi_awareness()
    App().mainloop()
