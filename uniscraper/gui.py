# -*- coding: utf-8 -*-
"""UniScraper 桌面应用（customtkinter 现代界面）。

侧边栏导航 + 卡片式布局 + 深浅色主题 + 主题色，含新手引导、教程、统计、进度条。
"""
import json
import logging
import os
import queue
import re
import sys
import threading
import time
import webbrowser
from datetime import datetime, timedelta
from pathlib import Path
from urllib.parse import urlsplit

# 工作台小课表统一蓝色；手机配色保持独立。
COURSE_PALETTE = ("#4F86E6",)


def course_color(name: str) -> str:
    return COURSE_PALETTE[sum(ord(c) for c in (name or "?")) % len(COURSE_PALETTE)]

import tkinter as tk
from tkinter import filedialog, messagebox, simpledialog, ttk

import customtkinter as ctk

from . import __version__
from .window_preview import complete_page
from .core.crawl import Crawler
from .core.diagnose import run_checks
from .core.extract import extract_page
from .core.history import History
from .core.http import FetchCancelled, FetchError, Fetcher
from .core.logs import setup_file_logging
from .core.market import load_index
from .core.media import download_pages_media
from .core import plan as plan_store
from .core import plan_ui
from .core import archive as archive_store
from .core import backup as backup_store
from .core import inbox as inbox_store
from .core import calendar as calendar_store
from .core import exams as exams_store
from .core import health as health_store
from .core import sync as sync_store
from .core.login import browser_login, login_path, load_login, apply_cookies
from .core.output import download_images, export, export_failed
from .core.plugins import Context, PluginError, PluginManager, SkipPage
from .core.render import available as render_available
from .core.render import maybe_render
from .core.render import browser_cookies as _browser_cookies
from .core.schedule import ScheduleStore
from .core.state import IncrementalState
from .tutorial_text import TUTORIAL_SECTIONS
from .core.stats import from_history

APP_VERSION = __version__

DONE = "__DONE__"
REFRESH = "__REFRESH__"
PAGE = "__PAGE__"
SYNC = "__SYNC__"
QROW = "__QROW__"
QDONE = "__QDONE__"
QRESULT = "__QRESULT__"
QPROG = "__QPROG__"
QHISTORY = "__QHISTORY__"
PROG = "__PROG__"
AUTH = "__AUTH__"

ACCENTS = ["blue", "dark-blue", "green"]
MUTED = ("#778399", "#94A3B8")  # 课程页说明文字用，与 studio 配色一致

TRACK_MAP = {"画面+声音": "both", "仅画面": "video", "仅声音": "audio"}
QUALITY_MAP = {"最高": "best", "1080": "1080", "720": "720", "480": "480",
               "360": "360", "最低": "lowest"}


def _existing_data_root(value, source, base=None):
    """验证显式数据根；相对路径按配置所在目录解析。"""
    try:
        candidate = Path(value).expanduser()
        if base is not None and not candidate.is_absolute():
            candidate = Path(base) / candidate
        candidate = candidate.resolve()
        if candidate.is_dir():
            return candidate
        reason = "不是已存在的目录"
    except (OSError, RuntimeError, ValueError) as error:
        reason = str(error)
    logging.getLogger(__name__).warning(
        "%s 无效（%s）：%s；继续查找下一个数据根", source, value, reason)
    return None


def _configured_data_root(executable_root):
    """读取 exe 同目录的便携数据根配置；文件缺失保持静默回退。"""
    config = executable_root / "data-root.json"
    if not config.is_file():
        return None
    try:
        payload = json.loads(config.read_text("utf-8-sig"))
    except (OSError, ValueError) as error:
        logging.getLogger(__name__).warning(
            "%s 损坏或无法读取：%s；回退到 %s", config, error, executable_root)
        return None
    value = payload.get("path") if isinstance(payload, dict) else None
    if not isinstance(value, str) or not value.strip():
        logging.getLogger(__name__).warning(
            "%s 未提供有效的 path 字符串；回退到 %s", config, executable_root)
        return None
    return _existing_data_root(value.strip(), str(config), base=executable_root)


def app_root() -> Path:
    """工作台根目录：优先使用本进程显式设置的共享数据根。

    ``UNISCRAPER_DATA_ROOT`` 只影响当前进程，不写入配置，也不会创建目录。
    设置值必须是已存在的目录；无效值记录警告并继续查找
    ``data-root.json``。打包模式还会读取 exe 同目录的该配置，最后才回退
    到安装根目录。
    """
    if getattr(sys, "frozen", False):
        fallback = Path(sys.executable).resolve().parent
    else:
        fallback = Path(__file__).resolve().parent.parent
    override = os.environ.get("UNISCRAPER_DATA_ROOT", "").strip()
    if override:
        candidate = _existing_data_root(override, "UNISCRAPER_DATA_ROOT")
        if candidate is not None:
            return candidate
    if getattr(sys, "frozen", False):
        candidate = _configured_data_root(fallback)
        if candidate is not None:
            return candidate
    return fallback


def resource_path(name: str) -> Path:
    if getattr(sys, "frozen", False):
        base = Path(getattr(sys, "_MEIPASS", Path(sys.executable).resolve().parent))
    else:
        base = Path(__file__).resolve().parent.parent
    return base / name


class _QueueLogHandler(logging.Handler):
    def __init__(self, q):
        super().__init__()
        self.q = q
        self.setFormatter(logging.Formatter("%(levelname).1s %(message)s"))

    def emit(self, record):
        try:
            self.q.put(self.format(record))
        except Exception:
            pass


class Tooltip:
    """悬停提示（新手引导的一部分：每个选项都有说明）。"""

    def __init__(self, widget, text, delay=500):
        self.widget, self.text, self.delay = widget, text, delay
        self._tip = None
        self._after = None
        for seq, fn in (("<Enter>", self._enter), ("<Leave>", self._leave),
                        ("<ButtonPress>", self._leave)):
            try:
                widget.bind(seq, fn, add="+")
            except (NotImplementedError, tk.TclError):
                pass  # 部分 CTk 复合控件不支持 bind，跳过即可

    def _enter(self, _=None):
        self._after = self.widget.after(self.delay, self._show)

    def _leave(self, _=None):
        if self._after:
            self.widget.after_cancel(self._after)
            self._after = None
        if self._tip:
            self._tip.destroy()
            self._tip = None

    def _show(self):
        if self._tip or not self.text:
            return
        x = self.widget.winfo_rootx() + 12
        y = self.widget.winfo_rooty() + self.widget.winfo_height() + 6
        self._tip = tw = ctk.CTkToplevel(self.widget)
        tw.wm_overrideredirect(True)
        tw.wm_geometry(f"+{x}+{y}")
        dark = ctk.get_appearance_mode().lower() == "dark"
        fg = "#DCE4EE" if dark else "#0F1420"
        bg = "#1a1a1e" if dark else "#fdfdfd"
        lbl = ctk.CTkLabel(tw, text=self.text, justify="left", wraplength=320,
                           fg_color=bg, text_color=fg,
                           corner_radius=8,
                           font=ctk.CTkFont("Microsoft YaHei UI", size=12))
        lbl.pack(padx=1, pady=1)


class App(ctk.CTk):
    NAV = [("课程", "📅"), ("收集箱", "✍"), ("抓取", "🏠"), ("结果", "📊"), ("任务", "📋"), ("定时", "⏰"),
           ("插件", "🧩"), ("市场", "🛒"), ("历史", "🕘"), ("统计", "📈"),
           ("教程", "📖"), ("设置", "⚙️")]

    def __init__(self, startup_page=None):
        super().__init__()
        if getattr(self, "_web_controller", False):
            self.withdraw()
        self.startup_page = startup_page
        try:
            setup_file_logging(app_root() / "data" / "logs")
        except Exception:
            pass
        self.title(f"UniScraper 万能爬虫 v{APP_VERSION}")
        self.geometry("1180x820")
        self.minsize(960, 640)
        try:
            icon = resource_path("icon.png")
            if icon.exists():
                self.iconphoto(True, tk.PhotoImage(file=str(icon)))
        except Exception:
            pass

        self.settings = self._load_settings()
        ctk.set_appearance_mode(self.settings.get("appearance", "dark"))
        ctk.set_default_color_theme(self.settings.get("accent", "blue"))
        self.configure(fg_color=("#F2F5FA", "#101722"))
        self.font = ctk.CTkFont(family="Microsoft YaHei UI", size=13)
        self.font_b = ctk.CTkFont(family="Microsoft YaHei UI", size=13, weight="bold")
        self.font_h = ctk.CTkFont(family="Microsoft YaHei UI", size=17, weight="bold")
        self.font_s = ctk.CTkFont(family="Microsoft YaHei UI", size=11)

        self.log_q = queue.Queue()
        self.stop_event = threading.Event()
        self.pause_event = threading.Event()
        self._run_options = {}
        self.login_stop = threading.Event()
        self.login_confirmed = threading.Event()
        self.login_worker = None
        self.worker = None
        self.qworker = None
        self.queue_tasks = []
        self._q_active = None
        self._page_lock = threading.Lock()
        self._run_pending = False
        self._queue_pending = False
        self.failed_urls = []
        self.last_out = None
        self.current_results = []
        self.pm = PluginManager(app_root() / "plugins")
        self.pm.discover()
        self.history = History(app_root() / "data" / "history.db")
        self.sched = ScheduleStore(app_root() / "data" / "schedule.json")
        for store, what in ((self.history, "历史记录"), (self.sched, "定时任务")):
            if getattr(store, "degraded", ""):
                logging.getLogger("uniscraper").warning(f"{what}：{store.degraded}")
        self._market_entries = []
        self._render_ok = render_available()
        logging.getLogger("uniscraper").addHandler(_QueueLogHandler(self.log_q))

        self.protocol("WM_DELETE_WINDOW", self._on_close)
        self._build_shell()
        self._build_pages()
        self._restore_session()
        self.show("抓取")
        self._refresh_plugins()
        self._refresh_history()
        self._refresh_schedule()
        self._refresh_stats()
        self.after(120, self._drain)
        self.after(30000, self._sched_tick)
        # 2026-11-11 待办自动同步：启动后同步一次，之后每 5 分钟一次（手动按钮保留兜底）
        if self.startup_page != "抓取":
            self.after(self.TODO_SYNC_STARTUP_DELAY_MS, self._todo_auto_tick)
        # 2026-11-12 自动数据备份点：每天首次启动静默留一份 data.prev-*（阶段五，失败只记日志）
        self.after(45_000, self._auto_backup_tick)
        self._bind_hotkeys()
        if not self.settings.get("onboarded"):
            self.after(700, self._show_onboarding)

    def _own_dialog(self, win):
        win.transient(self)

    def _bind_hotkeys(self):
        """现代快捷键：Ctrl+回车开抓，F1 教程，Ctrl+1~9 切页，Ctrl+F 搜索结果。"""
        self.bind_all("<Control-Return>", lambda e: self.start_run())
        self.bind_all("<F1>", lambda e: self.show("教程"))
        self.bind_all("<Control-f>", lambda e: (self.show("结果"),
                                                self.focus_set()))
        for i, (name, _ic) in enumerate(self.NAV[:9], 1):
            self.bind_all(f"<Control-Key-{i}>", lambda e, n=name: self.show(n))

    # ================= 设置 =================
    def _load_settings(self):
        try:
            d = json.loads((app_root() / "data" / "settings.json").read_text("utf-8"))
            if isinstance(d, dict):
                if "appearance" not in d and "dark" in d:
                    d["appearance"] = "dark" if d["dark"] else "light"
                return d
        except Exception:
            pass
        return {}

    def _save_settings(self):
        p = app_root() / "data" / "settings.json"
        try:
            p.parent.mkdir(parents=True, exist_ok=True)
            self.settings.setdefault("onboarded", False)
            p.write_text(json.dumps(self.settings, ensure_ascii=False, indent=2), "utf-8")
        except OSError as exc:
            logging.getLogger("uniscraper").warning("设置保存失败（本次改动未落盘）：%s", exc)

    # ================= 外壳（侧边栏 + 内容区） =================
    def _build_shell(self):
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self, width=188, corner_radius=0, fg_color=("#E7EDF5", "#172131"))
        side.grid(row=0, column=0, sticky="nsw")
        logo = ctk.CTkLabel(side, text="大肥鱼 · UniScraper", font=self.font_h)
        logo.pack(pady=(20, 2), padx=16, anchor="w")
        ctk.CTkLabel(side, text=f"万能爬虫 v{APP_VERSION}", font=self.font_s,
                     text_color="gray").pack(padx=18, anchor="w")
        self.nav_btns = {}
        for name, icon in self.NAV:
            b = ctk.CTkButton(side, text=f"{icon}  {name}", anchor="w", height=38,
                              corner_radius=10, font=self.font,
                              fg_color="transparent", text_color=("gray10", "gray90"),
                              hover_color=("gray80", "gray28"),
                              command=lambda n=name: self.show(n))
            b.pack(fill="x", padx=10, pady=3)
            self.nav_btns[name] = b
        self.content = ctk.CTkFrame(self, corner_radius=0, fg_color="transparent")
        self.content.grid(row=0, column=1, sticky="nsew", padx=(6, 10), pady=10)

    def show(self, name):
        for n, page in self.pages.items():
            page.pack_forget()
        self.pages[name].pack(fill="both", expand=True)
        for n, b in self.nav_btns.items():
            active = n == name
            b.configure(fg_color=("#CCDFFA", "#254567") if active else "transparent")
        if name == "统计":
            self._refresh_stats()
        elif name == "课程":
            self._refresh_plan()
        elif name == "收集箱":
            self._render_inbox()

    # ================= 页面构建 =================
    def _page(self, name, title, subtitle=""):
        frame = ctk.CTkFrame(self.content, fg_color="transparent")
        self.pages[name] = frame
        ctk.CTkLabel(frame, text=title, font=self.font_h, anchor="w").pack(
            fill="x", pady=(0, 2))
        if subtitle:
            ctk.CTkLabel(frame, text=subtitle, font=self.font_s, anchor="w",
                         text_color="gray").pack(fill="x", pady=(0, 8))
        return frame

    def _card(self, parent, title=None):
        card = ctk.CTkFrame(parent, corner_radius=14, fg_color=("#FFFFFF", "#1A2535"),
                            border_width=1, border_color=("#DFE6F0", "#2A394E"))
        card.pack(fill="x", pady=6)
        if title:
            ctk.CTkLabel(card, text=title, font=self.font_b, anchor="w").pack(
                fill="x", padx=14, pady=(10, 0))
        return card

    def _build_pages(self):
        self.pages = {}
        self._page_crawl()
        self._page_results()
        self._page_queue()
        self._page_sched()
        self._page_plugins()
        if self.startup_page != "抓取":
            self._page_market()
        self._page_history()
        if self.startup_page != "抓取":
            self._page_stats()
            self._page_plan()
        self._page_inbox()
        self._page_tutorial()
        self._page_settings()

    # ---------- 抓取页 ----------
    def _page_crawl(self):
        f = self._page("抓取", "🏠 开始抓取", "输入网址 → 选模式 → 开始；每一步都有提示，鼠标停在选项上看说明。")
        top = self._card(f)
        row = ctk.CTkFrame(top, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=12)
        ctk.CTkLabel(row, text="网址").pack(side="left", padx=(0, 6))
        self.url_var = tk.StringVar(value="https://books.toscrape.com/")
        e = ctk.CTkEntry(row, textvariable=self.url_var, placeholder_text="https://…",
                         height=36)
        e.pack(side="left", fill="x", expand=True, padx=(0, 8))
        Tooltip(e, "要抓取的网页地址。图片/视频会自动从页面里找出来。")
        self.btn_start = ctk.CTkButton(row, text="开始抓取 ▶", width=110, height=36,
                                       font=self.font_b, command=self.start_run)
        self.btn_start.pack(side="left")
        self.btn_stop = ctk.CTkButton(row, text="停止", width=64, height=36,
                                      fg_color=("gray70", "gray35"),
                                      command=self.stop_run, state="disabled")
        self.btn_stop.pack(side="left", padx=(6, 0))
        self.btn_urlhist = ctk.CTkButton(row, text="🕘", width=40, height=36,
                                         fg_color=("gray70", "gray35"),
                                         command=self._url_history_menu)
        self.btn_urlhist.pack(side="left", padx=(6, 0))
        Tooltip(self.btn_urlhist, "从抓取历史里快速选一个最近用过的网址（快捷键 Ctrl+回车 开始抓取）")

        options_scroll = ctk.CTkScrollableFrame(f, height=290, fg_color="transparent")
        options_scroll.pack(fill="both", expand=True, pady=4)
        opt = self._card(options_scroll, "抓取选项")
        r1 = ctk.CTkFrame(opt, fg_color="transparent")
        r1.pack(fill="x", padx=14, pady=(10, 4))
        self.mode_var = tk.StringVar(value="多页爬取")
        sb = ctk.CTkSegmentedButton(r1, values=["多页爬取", "单页抓取"],
                                    variable=self.mode_var, command=self._mode_changed,
                                    font=self.font)
        sb.pack(side="left")
        Tooltip(sb, "多页=跟着站内链接爬很多页；单页=只抓这一个网页。")
        ctk.CTkLabel(r1, text="输出格式").pack(side="left", padx=(18, 4))
        self.fmt_var = tk.StringVar(value="all")
        om = ctk.CTkOptionMenu(r1, values=["all", "md", "json", "jsonl", "csv", "xlsx", "report"],
                               variable=self.fmt_var, width=92, font=self.font)
        om.pack(side="left")
        Tooltip(om, "all=全部格式；report=HTML 报告；xlsx=Excel。")
        ctk.CTkLabel(r1, text="并发").pack(side="left", padx=(18, 4))
        self.workers_n = tk.IntVar(value=1)
        sp = ctk.CTkOptionMenu(r1, values=[str(i) for i in range(1, 9)],
                               variable=self.workers_n, width=64, font=self.font)
        sp.pack(side="left")
        Tooltip(sp, "同时抓几个页面。对目标站友好，别开太大。")

        r2 = ctk.CTkFrame(opt, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=4)
        self.max_pages = tk.IntVar(value=20)
        self.depth = tk.IntVar(value=1)
        self.delay = tk.DoubleVar(value=1.0)
        for label, var, vals, tip in (
                ("最多页数", self.max_pages, [str(i) for i in (1, 5, 10, 20, 50, 100, 200, 500)], "最多抓多少页就停。"),
                ("链接层数", self.depth, [str(i) for i in range(0, 6)], "从首页往里走几层链接，0=只抓入口页。"),
                ("间隔秒", self.delay, ["0", "0.5", "1", "2", "3", "5"], "每次请求的间隔，1 秒比较礼貌。")):
            ctk.CTkLabel(r2, text=label).pack(side="left", padx=(0, 4))
            om = ctk.CTkOptionMenu(r2, values=vals, variable=var, width=74, font=self.font)
            om.pack(side="left", padx=(0, 14))
            Tooltip(om, tip)

        r3 = ctk.CTkFrame(opt, fg_color="transparent")
        r3.pack(fill="x", padx=14, pady=4)
        self.no_env_proxy = tk.BooleanVar(value=True)
        self.save_html = tk.BooleanVar(value=False)
        self.insecure = tk.BooleanVar(value=False)
        sw = ctk.CTkSwitch(r3, text="绕过系统代理", variable=self.no_env_proxy, font=self.font)
        sw.pack(side="left")
        Tooltip(sw, "系统代理残留会让所有请求报 SSL 错误，保持开启最稳。")
        sw2 = ctk.CTkSwitch(r3, text="保存原始HTML", variable=self.save_html, font=self.font)
        sw2.pack(side="left", padx=(14, 0))
        Tooltip(sw2, "额外把网页源码存下来，方便自己再加工。")
        sw3 = ctk.CTkSwitch(r3, text="忽略HTTPS证书", variable=self.insecure, font=self.font)
        sw3.pack(side="left", padx=(14, 0))
        Tooltip(sw3, "证书过期的内网站点才需要开。")

        r4 = ctk.CTkFrame(opt, fg_color="transparent")
        r4.pack(fill="x", padx=14, pady=4)
        self.follow_next = tk.BooleanVar(value=False)
        self.any_domain = tk.BooleanVar(value=False)
        self.no_robots = tk.BooleanVar(value=False)
        self.incremental = tk.BooleanVar(value=False)
        self.sitemap_var = tk.BooleanVar(value=False)
        self.download_imgs = tk.BooleanVar(value=False)
        self.download_media = tk.BooleanVar(value=False)
        self.download_files = tk.BooleanVar(value=False)
        self.download_any = tk.BooleanVar(value=False)
        for index, (text, var, tip) in enumerate((
                ("rel=next翻页", self.follow_next, "列表页常见的\"下一页\"，勾上自动翻。"),
                ("跨域名", self.any_domain, "允许爬到别的网站（默认只爬同站）。"),
                ("忽略robots", self.no_robots, "不推荐开，请遵守目标站规则。"),
                ("增量模式", self.incremental, "抓过的网址自动跳过，适合每天重抓。"),
                ("sitemap模式", self.sitemap_var, "网址填 sitemap.xml，按列表抓全站。"),
                ("下载图片", self.download_imgs, "页面图片批量下载到 assets/。"),
                ("下载视频/音频", self.download_media, "自动识别 mp4/m3u8/DASH 并下载。"),
                ("下载文档/文件", self.download_files, "PDF/Word/Excel/压缩包/APK 等各类文件批量下载。"),
                ("下载所有文件", self.download_any, "不限扩展名：自动探测每个链接，是文件就下（最全但最慢）。"))):
            sw = ctk.CTkSwitch(r4, text=text, variable=var, font=self.font)
            sw.grid(row=index // 3, column=index % 3, sticky="w", padx=(0, 16), pady=7)
            Tooltip(sw, tip)

        r5 = ctk.CTkFrame(opt, fg_color="transparent")
        r5.pack(fill="x", padx=14, pady=4)
        ttk_label_pair(r5, "轨道", 6)
        self.track_var = tk.StringVar(value="画面+声音")
        om = ctk.CTkOptionMenu(r5, values=list(TRACK_MAP), variable=self.track_var,
                               width=96, font=self.font)
        om.pack(side="left")
        Tooltip(om, "视频下载哪个轨道：完整 / 只要画面(无声) / 只要声音。")
        ttk_label_pair(r5, "清晰度", 14)
        self.quality_var = tk.StringVar(value="最高")
        om = ctk.CTkOptionMenu(r5, values=list(QUALITY_MAP), variable=self.quality_var,
                               width=84, font=self.font)
        om.pack(side="left")
        Tooltip(om, "视频清晰度，最高=能拿到的最好画质。")
        ttk_label_pair(r5, "JS渲染", 14)
        self.render_var = tk.StringVar(value="never")
        self.cb_render = ctk.CTkOptionMenu(r5, values=["never", "auto", "always"],
                                           variable=self.render_var, width=84,
                                           font=self.font)
        self.cb_render.pack(side="left")
        if not self._render_ok:
            self.cb_render.configure(state="disabled")
            ctk.CTkLabel(r5, text="(未安装playwright)", font=self.font_s,
                         text_color="gray").pack(side="left", padx=4)
        Tooltip(self.cb_render, "auto=静态抓不到正文时自动用无头浏览器补抓。")

        r6 = ctk.CTkFrame(opt, fg_color="transparent")
        r6.pack(fill="x", padx=14, pady=4)
        self.include_var = tk.StringVar()
        self.exclude_var = tk.StringVar()
        for label, var, tip, width in (("只抓包含", self.include_var,
                                        "正则，多个用空格/逗号隔开。页面 URL 命中才抓。", 1),
                                       ("排除包含", self.exclude_var,
                                        "正则，命中的页面直接跳过。", 1)):
            ctk.CTkLabel(r6, text=label).pack(side="left", padx=(0, 4))
            e = ctk.CTkEntry(r6, textvariable=var, width=140, placeholder_text="正则")
            e.pack(side="left", padx=(0, 12))
            Tooltip(e, tip)
        ctk.CTkLabel(r6, text="导出字段").pack(side="left", padx=(0, 4))
        self.fields_var = tk.StringVar()
        e = ctk.CTkEntry(r6, textvariable=self.fields_var, width=170,
                         placeholder_text="url,title,text")
        e.pack(side="left")
        Tooltip(e, "表格导出只要这些列（csv/xlsx），留空=全部。")

        r7 = ctk.CTkFrame(opt, fg_color="transparent")
        r7.pack(fill="x", padx=14, pady=(4, 12))
        ctk.CTkLabel(r7, text="网站账号", font=self.font_b).pack(side="left", padx=(0, 8))
        self.login_status = tk.StringVar(value="未登录")
        ctk.CTkLabel(r7, textvariable=self.login_status, font=self.font_s).pack(side="left")
        self.login_button = ctk.CTkButton(r7, text="登录当前网站", width=110,
                                        command=self._login_site)
        self.login_button.pack(side="left", padx=8)
        self.login_finish = ctk.CTkButton(r7, text="我已完成登录", width=110,
                                        command=self.login_confirmed.set, state="disabled")
        self.login_finish.pack(side="left")
        ctk.CTkButton(r7, text="退出 / 取消", width=90, command=self._logout_site).pack(side="left", padx=8)
        self.url_var.trace_add("write", lambda *_: self._refresh_login_status())
        self._refresh_login_status()
        r7 = ctk.CTkFrame(opt, fg_color="transparent")
        r7.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkLabel(r7, text="高级：导入会话", font=self.font_s).pack(side="left", padx=(0, 6))
        self.cookies_var = tk.StringVar()
        e = ctk.CTkEntry(r7, textvariable=self.cookies_var, placeholder_text="可选：已有 cookies JSON 文件；通常直接点击上方登录")
        e.pack(side="left", fill="x", expand=True)
        Tooltip(e, "浏览器导出的 cookies JSON，{\"名\":\"值\"}。")
        ctk.CTkButton(r7, text="选择", width=56, command=self._pick_cookies).pack(side="left", padx=(6, 0))
        ctk.CTkButton(r7, text="清除", width=56, fg_color=("gray70", "gray35"),
                      command=lambda: self.cookies_var.set("")).pack(side="left", padx=(6, 0))

        logc = self._card(f, "运行日志")
        self.log_box = ctk.CTkTextbox(logc, height=110, font=ctk.CTkFont("Consolas", size=12))
        self.log_box.pack(fill="both", expand=True, padx=10, pady=(4, 10))
        self.log_box.configure(state="disabled")

        bottom = ctk.CTkFrame(f, fg_color="transparent")
        bottom.pack(fill="x", pady=(2, 0))
        self.progress = ctk.CTkProgressBar(bottom, height=10)
        self.progress.set(0)
        self.progress.pack(side="left", fill="x", expand=True, padx=(0, 12))
        Tooltip(self.progress, "下载进度：媒体下载时实时走动。")
        self.status_var = tk.StringVar(value="就绪")
        ctk.CTkLabel(bottom, textvariable=self.status_var, font=self.font).pack(side="right")

    # ---------- 结果页 ----------
    def _page_results(self):
        f = self._page("结果", "📊 抓取结果", "每一页一行，双击看正文；下载视频/图片后这里也能看到媒体清单。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        self.btn_open_out = ctk.CTkButton(bar, text="📂 打开输出目录", command=self.open_output,
                                          state="disabled")
        self.btn_open_out.pack(side="left")
        ctk.CTkButton(bar, text="🧾 生成HTML报告", command=self._make_report).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="清空预览", width=90, fg_color=("gray70", "gray35"),
                      command=self._clear_results).pack(side="left")
        ctk.CTkButton(bar, text="🔗 复制全部链接", width=120,
                      command=self._copy_links).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="📤 导出预览CSV", width=120,
                      command=self._export_preview).pack(side="left")
        self.res_status = ctk.CTkLabel(bar, text="还没有抓取结果", text_color="gray")
        self.res_status.pack(side="right")
        srow = ctk.CTkFrame(f, fg_color="transparent")
        srow.pack(fill="x", pady=(0, 4))
        ctk.CTkLabel(srow, text="🔍 搜索").pack(side="left")
        self.res_search_var = tk.StringVar()
        e = ctk.CTkEntry(srow, textvariable=self.res_search_var, width=280,
                         placeholder_text="按标题/网址过滤结果")
        e.pack(side="left", padx=6)
        e.bind("<KeyRelease>", lambda _e: self._render_results())
        Tooltip(e, "实时过滤结果列表（Ctrl+F 聚焦）")
        ctk.CTkButton(srow, text="✕", width=40, fg_color=("gray70", "gray35"),
                      command=lambda: (self.res_search_var.set(""), self._render_results())
                      ).pack(side="left")
        cols = ("idx", "title", "status", "words", "links", "url")
        heads = ("#", "标题", "状态", "正文字数", "链接数", "地址")
        widths = (40, 260, 50, 80, 60, 380)
        self.res_tree = self._tree(f, cols, heads, widths, height=16)
        self.res_tree.pack(fill="both", expand=True, pady=4)
        self.res_tree.bind("<Double-1>", self._show_result_detail)
        ctk.CTkLabel(f, text="提示：双击任意一行查看该页正文与媒体地址。", font=self.font_s,
                     text_color="gray").pack(fill="x")

    # ---------- 任务队列页 ----------
    def _page_queue(self):
        f = self._page("任务", "📋 任务队列", "粘贴多个网址（每行一个），按抓取页当前选项排队依次抓取。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="➕ 加入队列", command=self._queue_add).pack(side="left")
        ctk.CTkButton(bar, text="▶ 开始队列", command=self._queue_start,
                      fg_color="green", hover_color="dark green").pack(side="left", padx=8)
        ctk.CTkButton(bar, text="⏹ 停止", width=90, fg_color=("gray70", "gray35"),
                      command=self._queue_stop).pack(side="left")
        ctk.CTkButton(bar, text="🗑 清空", width=90, fg_color=("gray70", "gray35"),
                      command=self._queue_clear).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="📥 导入文件", width=100, command=self._queue_import).pack(side="left", padx=(16, 0))
        ctk.CTkButton(bar, text="🔁 重试失败项", width=110, command=self._queue_retry_failed).pack(side="left", padx=8)
        self.queue_text = ctk.CTkTextbox(f, height=90, font=ctk.CTkFont("Consolas", size=12))
        self.queue_text.pack(fill="x", pady=(0, 6))
        # 每任务独立进度条（任务开始/结束时随 QROW 重建刷新）
        self.q_prog_frame = ctk.CTkScrollableFrame(f, height=118, fg_color=("gray92", "gray17"))
        self.q_prog_frame.pack(fill="x", pady=(0, 4))
        self._q_rows = {}
        cols = ("idx", "url", "status", "pages", "out")
        heads = ("#", "网址", "状态", "页数", "输出目录")
        self.q_tree = self._tree(f, cols, heads, (40, 340, 110, 60, 340), height=14)
        self.q_tree.pack(fill="both", expand=True, pady=4)

    # ---------- 定时页 ----------
    def _page_sched(self):
        f = self._page("定时", "⏰ 定时任务", "到点自动重抓（比如每小时盯一次页面变化）。只在本应用打开时生效。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="➕ 添加", command=self._sched_add).pack(side="left")
        ctk.CTkButton(bar, text="删除", width=80, fg_color=("gray70", "gray35"),
                      command=self._sched_remove).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="启用", width=80, command=lambda: self._sched_toggle(True)).pack(side="left")
        ctk.CTkButton(bar, text="停用", width=80, fg_color=("gray70", "gray35"),
                      command=lambda: self._sched_toggle(False)).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="⚡ 立即抓一次", width=110, command=self._sched_run_now).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="刷新", width=70, fg_color=("gray70", "gray35"),
                      command=self._refresh_schedule).pack(side="left")
        cols = ("url", "interval", "next", "enabled")
        heads = ("网址", "间隔(分钟)", "下次运行", "状态")
        self.s_tree = self._tree(f, cols, heads, (430, 100, 150, 80), height=16)
        self.s_tree.pack(fill="both", expand=True, pady=4)
        ctk.CTkLabel(f, text="说明：到点时若正在抓取会顺延到下一轮检查；关闭应用即暂停，不会常驻后台。",
                     font=self.font_s, text_color="gray").pack(fill="x")

    # ---------- 插件页 ----------
    def _page_plugins(self):
        f = self._page("插件", "🧩 插件", "启用/停用/删除/新建；站点定制抽取用 MANIFEST.match 按域名生效。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="刷新", width=70, command=self._refresh_plugins).pack(side="left")
        ctk.CTkButton(bar, text="启用", width=70, command=lambda: self._plugin_set_enabled(True)).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="停用", width=70, fg_color=("gray70", "gray35"),
                      command=lambda: self._plugin_set_enabled(False)).pack(side="left")
        ctk.CTkButton(bar, text="删除", width=70, fg_color=("gray70", "gray35"),
                      command=self._plugin_delete).pack(side="left", padx=6)
        ctk.CTkButton(bar, text="新建模板", width=90, command=self._plugin_new).pack(side="left", padx=(16, 0))
        ctk.CTkButton(bar, text="从文件安装", width=100, command=self._plugin_install_file).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="从URL安装", width=100, command=self._plugin_install_url).pack(side="left")
        cols = ("name", "version", "enabled", "hooks", "desc")
        heads = ("插件名", "版本", "状态", "钩子", "说明")
        self.tree = self._tree(f, cols, heads, (150, 60, 50, 240, 330), height=16)
        self.tree.pack(fill="both", expand=True, pady=4)
        ctk.CTkLabel(f, text="插件目录：" + str(app_root() / "plugins"),
                     font=self.font_s, text_color="gray").pack(fill="x")

    # ---------- 市场页 ----------
    def _page_market(self):
        f = self._page("市场", "🛒 插件市场", "本地目录 / index.json / 远程 URL 都行，选中点安装。")
        top = ctk.CTkFrame(f, fg_color="transparent")
        top.pack(fill="x", pady=(0, 6))
        ctk.CTkLabel(top, text="来源").pack(side="left")
        local_market = app_root() / "marketplace"
        market = local_market if (local_market / "index.json").is_file() else resource_path("marketplace")
        self.market_var = tk.StringVar(value=str(market))
        ctk.CTkEntry(top, textvariable=self.market_var).pack(side="left", fill="x", expand=True, padx=6)
        ctk.CTkButton(top, text="刷新", width=70, command=self._market_refresh).pack(side="left")
        ctk.CTkButton(top, text="⬇ 安装选中", width=110, command=self._market_install).pack(side="left", padx=(6, 0))
        cols = ("name", "version", "desc", "url")
        heads = ("插件名", "版本", "说明", "来源")
        self.m_tree = self._tree(f, cols, heads, (140, 60, 320, 380), height=16)
        self.m_tree.pack(fill="both", expand=True, pady=4)
        self._market_refresh()

    # ---------- 历史页 ----------
    def _page_history(self):
        f = self._page("历史", "🕘 抓取历史", "每次任务自动留档，选中可一键重抓或打开当时的输出目录。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="刷新", width=70, command=self._refresh_history).pack(side="left")
        ctk.CTkButton(bar, text="🔁 再次抓取", width=110, command=self._history_rerun).pack(side="left", padx=8)
        ctk.CTkButton(bar, text="📂 打开输出目录", width=130, command=self._history_open).pack(side="left")
        ctk.CTkButton(bar, text="清空历史", width=90, fg_color=("gray70", "gray35"),
                      command=self._history_clear).pack(side="left", padx=8)
        cols = ("ts", "mode", "url", "pages", "ok", "dur", "out")
        heads = ("时间", "模式", "网址", "页数", "结果", "耗时", "输出目录")
        self.hist_tree = self._tree(f, cols, heads, (140, 55, 300, 50, 55, 70, 260), height=16)
        self.hist_tree.pack(fill="both", expand=True, pady=4)

    # ---------- 统计页 ----------
    def _page_stats(self):
        f = self._page("统计", "📈 统计", "基于抓取历史自动汇总。")
        self.stats_cards = ctk.CTkFrame(f, fg_color="transparent")
        self.stats_cards.pack(fill="x", pady=(0, 8))
        chart_card = self._card(f, "近 7 天抓取页数")
        self.chart = tk.Canvas(chart_card, height=170, highlightthickness=0,
                               bg="#242424")
        self.chart.pack(fill="x", padx=12, pady=(2, 12))
        ctk.CTkLabel(f, text="打开\"历史\"页可看明细；删除历史会同时影响统计。",
                     font=self.font_s, text_color="gray").pack(fill="x")

    def _refresh_stats(self):
        if "统计" not in self.pages:
            return
        st = from_history(self.history.list(2000))
        for w in self.stats_cards.winfo_children():
            w.destroy()
        cards = [("总任务", st["total_runs"]), ("成功", st["ok_runs"]),
                 ("失败", st["fail_runs"]), ("累计页数", st["total_pages"])]
        for title, val in cards:
            card = ctk.CTkFrame(self.stats_cards, corner_radius=14)
            card.pack(side="left", expand=True, fill="x", padx=4, pady=2)
            ctk.CTkLabel(card, text=str(val), font=ctk.CTkFont("Microsoft YaHei UI", size=30, weight="bold")).pack(pady=(12, 0))
            ctk.CTkLabel(card, text=title, font=self.font_s, text_color="gray").pack(pady=(0, 12))
        self._draw_chart(st["last7"])

    def _draw_chart(self, data):
        cv = self.chart
        cv.delete("all")
        dark = ctk.get_appearance_mode().lower() == "dark"
        fg = "#9aa4b2" if dark else "#6b7280"
        bar = "#2563eb" if not dark else "#5b8cff"
        w = max(cv.winfo_width(), 640)
        h = 170
        cv.configure(width=w)
        pad, bw = 36, 46
        mx = max([v for _, v in data] + [1])
        for i, (label, val) in enumerate(data):
            x = pad + i * ((w - pad * 2) // len(data)) + 12
            bh = int((h - 60) * val / mx)
            cv.create_rectangle(x, h - 34 - bh, x + bw, h - 34, fill=bar, width=0)
            cv.create_text(x + bw // 2, h - 20, text=label, fill=fg, font=("Microsoft YaHei UI", 9))
            if val:
                cv.create_text(x + bw // 2, h - 38 - bh, text=str(val), fill=fg,
                               font=("Microsoft YaHei UI", 9))

    # ---------- 课表首页：周网格（2026-11-07 方向调整，与手机同一套设计规则） ----------
    def _plan_week_card(self, parent):
        card = self._card(parent, "本周课表")
        head = ctk.CTkFrame(card, fg_color="transparent")
        head.pack(fill="x", padx=15, pady=(10, 6))
        self._secondary(head, "←", lambda: self._plan_week_shift(-1), width=40).pack(side="left")
        self.week_label = ctk.CTkLabel(head, text="", font=self.font_b)
        self.week_label.pack(side="left", padx=(12, 6))
        self._secondary(head, "→", lambda: self._plan_week_shift(1), width=40).pack(side="left")
        self._secondary(head, "回今天", lambda: self._plan_week_shift(0), width=70).pack(side="left", padx=(14, 0))
        ctk.CTkLabel(head, textvariable=self.plan_status, text_color=MUTED,
                     font=self.font_s).pack(side="right")
        self.week_grid = ctk.CTkFrame(card, fg_color="transparent")
        self.week_grid.pack(fill="x", padx=12, pady=(0, 12))

    @complete_page
    def _plan_week_shift(self, delta):
        self.week_offset = 0 if delta == 0 else self.week_offset + delta
        self._plan_week_render()

    def _plan_week_render(self):
        schedule = plan_store.load_schedule(app_root())
        today = datetime.now()
        monday = (today - timedelta(days=today.weekday())).date() + timedelta(days=self.week_offset * 7)
        weekday_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        week_days = [monday + timedelta(days=col) for col in range(7)]
        courses = [plan_store.courses_on(schedule, day.isoformat()) for day in week_days] if schedule else []
        state = (today.date(), monday, bool(schedule), (schedule or {}).get("termStart"), courses)
        if getattr(self, "_drawn_week", None) == state:
            return
        self._drawn_week = state
        for child in self.week_grid.winfo_children():
            child.destroy()
        if not schedule:
            self.week_label.configure(text="")
            for col in range(7):
                self.week_grid.grid_columnconfigure(col, weight=1)
                ctk.CTkLabel(self.week_grid, text=f"{weekday_names[col]}\n—", text_color=MUTED,
                             font=self.font_s, justify="center").grid(row=0, column=col, padx=3, sticky="nsew")
            ctk.CTkLabel(self.week_grid,
                         text="还没有课表：手机 App 同步后这里会自动出现（也可在下方导入 JSON 或生成示例）",
                         text_color=MUTED, font=self.font_s).grid(row=1, column=0, columnspan=7, pady=12)
            return
        term = schedule.get("termStart") or "2026-08-31"
        try:
            term_start = datetime.strptime(str(term), "%Y-%m-%d").date()
        except ValueError:
            term_start = datetime(2026, 8, 31).date()
        week_no = (monday - term_start).days // 7 + 1
        week_text = f"第{week_no}周" if week_no >= 1 else "假期"
        self.week_label.configure(
            text=f"{week_text} · {monday.strftime('%m/%d')} - {(monday + timedelta(days=6)).strftime('%m/%d')}")
        for col in range(7):
            day = monday + timedelta(days=col)
            is_today = self.week_offset == 0 and day == today.date()
            self.week_grid.grid_columnconfigure(col, weight=1)
            colf = ctk.CTkFrame(self.week_grid, fg_color="transparent")
            colf.grid(row=0, column=col, padx=3, sticky="nsew")
            ctk.CTkLabel(colf, text=f"{weekday_names[col]}\n{day.strftime('%m/%d')}",
                         font=self.font_s, justify="center", corner_radius=6,
                         fg_color=("#DCE9FB", "#254567") if is_today else "transparent").pack(fill="x")
            day_courses = courses[col]
            if not day_courses:
                ctk.CTkLabel(colf, text="—", text_color=MUTED, font=self.font_s).pack(pady=8)
            for course in day_courses:
                color = course_color(course.get("name", ""))
                label = "\n".join(x for x in (course.get("start", ""), course.get("name", ""),
                                              course.get("classroom", "")) if x)
                ctk.CTkButton(colf, text=label, fg_color=color, hover_color=color,
                              text_color="#FFFFFF", font=self.font_s, corner_radius=8,
                              anchor="w", height=54,
                              command=lambda cc=course, dd=day: self._plan_course_detail(cc, dd)
                              ).pack(fill="x", pady=2)

    def _plan_course_detail(self, course, day):
        weekday_names = ["周一", "周二", "周三", "周四", "周五", "周六", "周日"]
        start_period = course.get("startPeriod", "?")
        end_period = course.get("startPeriod", 0) + course.get("periodCount", 0) - 1
        rows = [
            ("课程", course.get("name", "")),
            ("教师", course.get("teacher", "") or "—"),
            ("教室", course.get("classroom", "") or "—"),
            ("时间", f"{course.get('start', '')} - {course.get('end', '')}"),
            ("节次", f"第 {start_period} - {end_period} 节"
                     + (f"（{course.get('periodLabel', '')}）" if course.get('periodLabel') else "")),
            ("日期", f"{day.strftime('%Y-%m-%d')} {weekday_names[day.weekday()]}"),
        ]
        win = ctk.CTkToplevel(self)
        win.title("课程详情")
        win.geometry("380x330")
        self._own_dialog(win)
        win.grab_set()
        win.bind("<Escape>", lambda _event: win.destroy())  # 键盘适配（2026-11-08）：Esc 关闭详情
        close_btn = ctk.CTkButton(win, text="关闭", width=90, command=win.destroy)
        close_btn.pack(pady=14)
        for seq in ("<Return>", "<KP_Enter>", "<space>"):
            win.bind(seq, lambda _e, b=close_btn: (b.focus_set(), b.invoke()))
        color = course_color(course.get("name", ""))
        ctk.CTkFrame(win, fg_color=color, height=6, corner_radius=0).pack(fill="x")
        ctk.CTkLabel(win, text=course.get("name", ""), font=self.font_h, anchor="w").pack(
            fill="x", padx=20, pady=(14, 6))
        for key, value in rows:
            line = ctk.CTkFrame(win, fg_color="transparent")
            line.pack(fill="x", padx=20, pady=3)
            ctk.CTkLabel(line, text=key, width=56, text_color=MUTED, font=self.font_s, anchor="w").pack(side="left")
            ctk.CTkLabel(line, text=value, font=self.font_s, anchor="w", justify="left").pack(side="left")

    # ---------- 课程页（四合一契约 v1 镜像总览；2026-11-07 起为工作台首页） ----------
    def _page_plan(self):
        f = self._page("课程", "📅 课表", "课表来自手机 App 同步（数据契约 v1，与小y共用一份格式）；这里是首页总览，采集功能在「抓取」页。")
        # 2026-11-11 实机验收修复：2560x1600 最大化下待办/数据/资料区被窗口底缘裁切且页面不可滚动，
        # Tk 默认 maxsize 限制窗口高度不能超出屏幕，故把课程页内容装入可滚动容器。
        scroll = ctk.CTkScrollableFrame(f, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        f = scroll
        self.week_offset = 0
        self.plan_status = tk.StringVar(value="正在读取课表…")
        self._plan_week_card(f)
        hero = self._card(f, "此刻")
        hero_top = ctk.CTkFrame(hero, fg_color="transparent")
        hero_top.pack(fill="x", padx=16, pady=(6, 0))
        self.hero_title = tk.StringVar(value="正在读取…")
        self.hero_detail = tk.StringVar(value="")
        ctk.CTkLabel(hero_top, textvariable=self.hero_title, font=self.font_h,
                     anchor="w").pack(side="left")
        ctk.CTkLabel(hero_top, textvariable=self.hero_detail, font=self.font_b,
                     text_color="#4F86E6", anchor="e").pack(side="right")
        self.hero_progress = ctk.CTkProgressBar(hero, height=8)
        self.hero_progress.pack(fill="x", padx=16, pady=(8, 0))
        self.hero_progress.set(0)
        self.hero_meta = tk.StringVar(value="")
        ctk.CTkLabel(hero, textvariable=self.hero_meta, text_color=MUTED, font=self.font_s,
                     anchor="w").pack(fill="x", padx=16, pady=(6, 0))
        self.hero_alert = tk.StringVar(value="")
        ctk.CTkLabel(hero, textvariable=self.hero_alert, text_color="#C25E5E",
                     font=self.font_s, anchor="w").pack(fill="x", padx=16, pady=(2, 0))
        self.hero_preview = tk.StringVar(value="")
        ctk.CTkLabel(hero, textvariable=self.hero_preview, text_color=MUTED, font=self.font_s,
                     anchor="w", wraplength=860).pack(fill="x", padx=16, pady=(2, 10))
        today = self._card(f, "今天")
        rule = plan_store.load_reminders(app_root())["nextClass"]
        row = ctk.CTkFrame(today, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(8, 0))
        self.remind_enabled = tk.BooleanVar(value=rule["enabled"])
        self.remind_lead = tk.IntVar(value=rule["leadMinutes"])
        ctk.CTkSwitch(row, text="下节课前提醒", variable=self.remind_enabled,
                      command=self._save_reminders, font=self.font_s).pack(side="left")
        self.remind_menu = ctk.CTkOptionMenu(
            row, values=["5", "10", "15", "30"], variable=tk.StringVar(value=str(rule["leadMinutes"])),
            width=88, command=self._save_reminders, font=self.font_s)
        self.remind_menu.pack(side="left", padx=(14, 6))
        ctk.CTkLabel(row, text="分钟前（PC 端投递；手机在手机 App 扩展页单独开关，两端各自提醒）", text_color=MUTED,
                     font=self.font_s).pack(side="left")
        ctk.CTkLabel(today, textvariable=self.plan_status, text_color=MUTED,
                     font=self.font_s, anchor="w").pack(fill="x", padx=16, pady=(8, 0))
        self.plan_next = tk.StringVar(value="")
        ctk.CTkLabel(today, textvariable=self.plan_next, font=self.font_b,
                     anchor="w", wraplength=860).pack(fill="x", padx=16, pady=(2, 4))
        self.plan_tree = self._tree(today, ("time", "course", "room", "teacher"),
                                    ("时间", "课程", "教室", "教师"),
                                    (150, 300, 220, 160), 8)
        self.plan_tree.pack(fill="x", padx=15, pady=(0, 15))
        self.plan_tree.tag_configure("past", foreground="#9AA4B2")
        self.plan_tree.tag_configure("current", background="#DCE9FB")
        self.plan_tree.tag_configure("next", background="#EAF2FF")
        todos = self._card(f, "待办")
        row = ctk.CTkFrame(todos, fg_color="transparent")
        row.pack(fill="x", padx=15, pady=(10, 4))
        self.todo_var = tk.StringVar()
        ctk.CTkEntry(row, textvariable=self.todo_var, width=300,
                     placeholder_text="记一件事，回车添加…").pack(side="left")
        ctk.CTkButton(row, text="添加", width=64, command=self._todo_add).pack(side="left", padx=(8, 0))
        self.btn_todo_sync = ctk.CTkButton(row, text="与小y同步", width=104,
                                           command=self._todos_sync).pack(side="left", padx=(12, 0))
        self._secondary(row, "完成 / 取消", self._todo_toggle, width=96).pack(side="left", padx=(10, 8))
        self._secondary(row, "编辑选中", self._todo_edit_dialog, width=92).pack(side="left", padx=(8, 0))
        self._secondary(row, "删除选中", self._todo_delete, width=88).pack(side="left")
        self.todo_tree = self._tree(todos, ("done", "title", "due"),
                                    ("状态", "内容", "截止"),
                                    (70, 430, 160), 7)
        self.todo_tree.pack(fill="x", padx=15, pady=(0, 6))
        self.todo_tree.bind("<Double-1>", lambda _e: self._todo_toggle())
        self.todo_tree.tag_configure("overdue", foreground="#C25E5E")
        data = self._card(f, "数据")
        row = ctk.CTkFrame(data, fg_color="transparent")
        row.pack(fill="x", padx=15, pady=(10, 6))
        ctk.CTkButton(row, text="导入课表 JSON…", width=140, command=self._plan_import).pack(side="left")
        self._secondary(row, "生成示例课表", self._plan_sample, width=118).pack(side="left", padx=8)
        self._secondary(row, "导出日历(ICS)", self._plan_export_ics, width=118).pack(side="left", padx=8)
        self._secondary(row, "打开计划目录", self._plan_open_dir, width=118).pack(side="left")
        self._secondary(row, "刷新", self._refresh_plan, width=76).pack(side="right")
        ctk.CTkLabel(data, text=f"计划目录：{plan_store.plan_dir(app_root())}（schedule.json 与手机/小y 同一份 schema；ICS 导入系统日历后，重复导入会产生重复事件）",
                     text_color=MUTED, font=self.font_s, anchor="w",
                     wraplength=860).pack(fill="x", padx=16, pady=(0, 12))
        self._exams_card(f)
        self._materials_card(f)
        self._refresh_plan()

    def _save_reminders(self, *_args):
        try:
            lead = int(self.remind_menu.get())
        except (tk.TclError, ValueError):
            lead = 10
        ok, err = plan_store.save_reminders(app_root(), self.remind_enabled.get(), lead)
        if not ok:
            messagebox.showerror("提醒设置", err, parent=self)

    def _refresh_plan(self):
        if "课程" not in self.pages:
            return
        schedule = plan_store.load_schedule(app_root())
        if schedule:
            synced = str(schedule.get("syncedAt", ""))[:16].replace("T", " ")
            self.plan_status.set(f"已同步 · 数据时间 {synced} · 覆盖 "
                                 f"{schedule.get('coverageStart')} ~ {schedule.get('coverageEnd')}"
                                 + (" · 示例数据" if schedule.get("sample") else ""))
        else:
            self.plan_status.set("尚未同步课表——可导入手机端导出的 JSON，或先生成示例看看样子")
        nxt = plan_store.next_course(schedule)
        if nxt:
            self.plan_next.set(f"下一节：{nxt.get('start')} {nxt.get('name')}"
                               f"{'  @' + nxt['classroom'] if nxt.get('classroom') else ''}"
                               f"{'  ' + nxt['teacher'] if nxt.get('teacher') else ''}")
        else:
            self.plan_next.set("今天没有更多课了" if schedule else "")
        hero = plan_ui.hero_status(schedule)
        self.hero_title.set(hero["title"])
        self.hero_detail.set(hero["detail"])
        self.hero_progress.set(hero["progress"])
        self.hero_meta.set(" · ".join(x for x in (hero["time_text"], hero["room"],
                                                  hero["teacher"]) if x))
        upcoming = plan_ui.upcoming_courses(schedule, limit=3)
        if upcoming:
            self.hero_preview.set("接下来：" + "    ".join(
                f"{c.get('start', '')} {c.get('name', '')}" for c in upcoming))
        else:
            self.hero_preview.set("今天已没有后续课程" if schedule else "导入课表后，这里会显示下一节课")
        overdue = plan_ui.overdue_todos(plan_store.load_visible_todos(app_root()))
        self.hero_alert.set(f"⚠ {len(overdue)} 项待办已逾期" if overdue else "")
        self._render_plan_day(schedule)
        self._plan_week_render()
        self._render_todos()

    def _render_plan_day(self, schedule):
        for i in self.plan_tree.get_children():
            self.plan_tree.delete(i)
        for row in plan_ui.timeline_rows(schedule, datetime.now().strftime("%Y-%m-%d")):
            c = row["course"]
            self.plan_tree.insert("", "end", values=(
                f"{c.get('start', '')} - {c.get('end', '')}", c.get("name", ""),
                c.get("classroom", ""), c.get("teacher", "")), tags=(row["state"],))

    def _render_todos(self):
        for i in self.todo_tree.get_children():
            self.todo_tree.delete(i)
        for t in plan_store.load_visible_todos(app_root()):
            due = plan_ui.parse_due(t.get("due"))
            overdue = due is not None and not t.get("done") and due < datetime.now()
            self.todo_tree.insert("", "end", iid=t.get("id", ""),
                                  values=("✓" if t.get("done") else "…",
                                          t.get("title", ""),
                                          plan_ui.due_text(t.get("due"))),
                                  tags=("overdue",) if overdue else ())

    def _todo_add(self):
        ok, err = plan_store.add_todo(app_root(), self.todo_var.get())
        if not ok:
            messagebox.showwarning("待办", err, parent=self)
            return
        self.todo_var.set("")
        self._render_todos()
        self._todo_changed()

    def _todo_toggle(self):
        for todo_id in self.todo_tree.selection():
            row = self.todo_tree.item(todo_id, "values")
            plan_store.set_todo_done(app_root(), todo_id, row and row[0] != "✓")
        self._render_todos()
        self._todo_changed()

    def _todo_delete(self):
        for todo_id in self.todo_tree.selection():
            plan_store.remove_todo(app_root(), todo_id)
        self._render_todos()
        self._todo_changed()

    def _todo_edit_dialog(self):
        """编辑待办（2026-11-12 操作闭环补齐：标题 + 截止时间，与 PC 课表 0.2.2 同能力）。"""
        sel = self.todo_tree.selection()
        if not sel:
            messagebox.showinfo("编辑待办", "先在列表里选中一条待办。", parent=self)
            return
        todo_id = sel[0]
        current = next((t for t in plan_store.load_todos(app_root())
                        if t.get("id") == todo_id and not t.get("cancelled")), None)
        if not current:
            messagebox.showwarning("编辑待办", "这条待办不存在或已删除。", parent=self)
            return
        win = ctk.CTkToplevel(self)
        win.title("编辑待办")
        win.geometry("440x240")
        self._own_dialog(win)
        ctk.CTkLabel(win, text="编辑待办", font=self.font_h, anchor="w").pack(
            fill="x", padx=18, pady=(16, 4))
        title_var = tk.StringVar(value=current.get("title", ""))
        ctk.CTkEntry(win, textvariable=title_var, width=360).pack(anchor="w", padx=18, pady=(4, 0))
        due_var = tk.StringVar(value=str(current.get("due") or ""))
        ctk.CTkEntry(win, textvariable=due_var, width=360,
                     placeholder_text="截止时间，格式 2026-11-20 21:00（留空=清除截止）").pack(
            anchor="w", padx=18, pady=(8, 0))

        def _confirm():
            title = title_var.get().strip()
            if not title:
                messagebox.showwarning("编辑待办", "待办内容不能为空", parent=win)
                return
            due_raw = due_var.get().strip()
            if due_raw:
                try:
                    datetime.strptime(due_raw, "%Y-%m-%d %H:%M")
                except ValueError:
                    messagebox.showwarning("编辑待办", "截止时间格式应为 2026-11-20 21:00", parent=win)
                    return
                due_val = due_raw
            else:
                due_val = ""    # 留空 = 显式清除截止时间
            ok, err = plan_store.update_todo(app_root(), todo_id, title, due=due_val)
            if not ok:
                messagebox.showwarning("编辑待办", err, parent=win)
                return
            win.destroy()
            self._render_todos()
            self._todo_changed()
            self._append_log(f"待办已编辑：{title[:40]}")
        ctk.CTkButton(win, text="保存", command=_confirm).pack(anchor="e", padx=18, pady=(14, 16))

    def _todos_sync(self, quiet=False):
        """待办双向同步（防抖：一次只允许一个同步在跑）。

        quiet=True 用于自动同步（2026-11-11）：忙碌时静默返回，不弹窗打扰。
        同步本体仍是 sync_store.sync_todos 的 GET→合并→POST→回写 契约链路。
        """
        if getattr(self, "_todo_syncing", False):
            if not quiet:
                messagebox.showinfo("同步中", "上一次待办同步还没结束，稍等一下。", parent=self)
            return
        self._sync_save_cfg()
        self._todo_syncing = True
        self.sync_status.set("小y 同步 · 正在双向同步待办…")

        def task():
            try:
                ok, text = sync_store.sync_todos(app_root())
            finally:
                self._todo_syncing = False
            self.log_q.put((SYNC, ("todos", ok, text)))
        threading.Thread(target=task, daemon=True).start()

    # ---------- 待办自动同步（2026-11-11 用户授权改动） ----------
    # 启动后自动同步一次 + 应用打开期间每 5 分钟一次 + 本地待办增/改/删后防抖触发；
    # 手动「与小y同步」按钮保留作为兜底。只复用 sync_todos 现有契约链路，无新写入路径。
    TODO_SYNC_STARTUP_DELAY_MS = 5000   # 启动后稍等界面就绪再同步一次
    TODO_SYNC_INTERVAL_MS = 5 * 60 * 1000
    TODO_SYNC_DEBOUNCE_MS = 2000        # 连续增/改/删合并成一次同步
    TODO_SYNC_RETRY_MS = 3000           # 上一次同步未结束时稍后重试

    def _todos_sync_auto(self):
        """一次静默自动同步：未配置配对令牌则跳过；忙碌则稍后重试，保证本轮改动最终推送。"""
        if getattr(self, "_todo_syncing", False):
            self.after(self.TODO_SYNC_RETRY_MS, self._todos_sync_auto)
            return
        if not sync_store.load_config(app_root()).get("token"):
            return
        self._todos_sync(quiet=True)

    def _todo_auto_tick(self):
        """启动及每五分钟拉课表、合并待办；二者分别记录实际结果。"""
        if self.sync_auto_var.get():
            self._sync_now()
        self._todos_sync_auto()
        self.after(self.TODO_SYNC_INTERVAL_MS, self._todo_auto_tick)

    def _todo_changed(self):
        """本地待办增/改/删后尽快触发自动同步（防抖合并连续操作）。"""
        if getattr(self, "_todo_sync_job", None):
            try:
                self.after_cancel(self._todo_sync_job)
            except Exception:
                pass
        self._todo_sync_job = self.after(self.TODO_SYNC_DEBOUNCE_MS, self._todos_sync_auto)

    def _plan_import(self):
        path = filedialog.askopenfilename(title="导入课表 JSON（契约 v1）",
                                          filetypes=[("JSON", "*.json"), ("所有文件", "*.*")],
                                          parent=self)
        if not path:
            return
        ok, err = plan_store.import_schedule_file(app_root(), path)
        if ok:
            self._append_log(f"课表已导入：{path}")
            self._refresh_plan()
        else:
            messagebox.showerror("导入失败", err, parent=self)

    def _plan_sample(self):
        if self.plan_tree.get_children() and plan_store.load_schedule(app_root()):
            if not messagebox.askyesno("生成示例", "已有课表数据，示例会覆盖它。继续吗？", parent=self):
                return
        ok, err = plan_store.save_schedule(app_root(), plan_store.make_sample_schedule(app_root()))
        if ok:
            self._refresh_plan()
        else:
            messagebox.showerror("生成失败", err, parent=self)

    def _plan_open_dir(self):
        plan_store.plan_dir(app_root()).mkdir(parents=True, exist_ok=True)
        os.startfile(plan_store.plan_dir(app_root()))  # noqa: S606

    # ---------- 备份与恢复 ----------
    def _backup_card(self, parent):
        card = self._card(parent, "备份与恢复")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(8, 4))
        ctk.CTkLabel(row, text="把 data/（历史、课表、待办、状态）和 plugins/ 打包成一个 zip；\n恢复前会自动把当前数据留作回滚点。",
                     text_color=MUTED, font=self.font_s, justify="left").pack(side="left")
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkButton(btns, text="备份到…", width=110, command=self._backup_run).pack(side="left")
        self._secondary(btns, "从备份恢复…", self._restore_run, width=118).pack(side="left", padx=8)
        return card

    def _backup_run(self):
        path = filedialog.asksaveasfilename(
            title="备份到哪里", defaultextension=".zip",
            initialfile=f"uniscraper-backup-{datetime.now():%Y%m%d-%H%M%S}.zip",
            filetypes=[("备份包", "*.zip")], parent=self)
        if not path:
            return
        out, n = backup_store.backup(app_root(), path)
        if out:
            self._append_log(f"备份完成：{out}（{n} 个文件）")
            messagebox.showinfo("备份完成", f"已保存 {n} 个文件到：\n{out}", parent=self)
        else:
            messagebox.showerror("备份失败", n, parent=self)

    def _restore_run(self):
        path = filedialog.askopenfilename(title="选择备份 zip", filetypes=[("备份包", "*.zip")],
                                          parent=self)
        if not path:
            return
        if not messagebox.askyesno(
                "确认恢复",
                "恢复会用备份里的 data/ 覆盖当前数据（当前数据自动留作回滚点 data.prev-*）。\n"
                "建议先停止正在运行的任务并关闭其他实例。继续吗？", parent=self):
            return
        n, err = backup_store.restore(app_root(), path)
        if err:
            messagebox.showerror("恢复失败", err, parent=self)
            return
        self._append_log(f"备份恢复完成：{n} 个文件；回滚点见 data.prev-*")
        # 恢复可能带回不同的插件目录，让插件列表与磁盘重新对齐
        self.pm.discover()
        self._refresh_plugins()
        messagebox.showinfo(
            "恢复完成",
            f"已恢复 {n} 个文件。\n历史、课表等页面重新打开后生效；如遇异常请重启应用。\n"
            f"恢复前的数据在 data.prev-* 目录，确认无误后可删除。", parent=self)

    # ---------- 首页健康卡（四合一同步可观测） ----------
    def _home_health_card(self, parent):
        card = self._card(parent, "同步与数据健康")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(8, 4))
        self.health_label = tk.StringVar(value=self._health_text())
        ctk.CTkLabel(row, textvariable=self.health_label, text_color=MUTED,
                     font=self.font_s, anchor="w", justify="left",
                     wraplength=780).pack(side="left", fill="x", expand=True)
        ctk.CTkButton(row, text="去课程页  →", width=110,
                      command=lambda: self.show("课程")).pack(side="right", padx=(10, 0))
        ctk.CTkLabel(card, text="课表与待办由手机 App 经小y同步（契约 v1）；备份回滚点确认无误后可删。",
                     text_color=MUTED, font=self.font_s,
                     anchor="w").pack(fill="x", padx=18, pady=(0, 12))
        return card

    def _health_text(self):
        schedule = plan_store.load_schedule(app_root())
        days = len((schedule or {}).get("days") or {})
        todos = plan_store.pending_count(app_root())
        materials = len(sync_store.load_materials(app_root()))
        state = sync_store.load_state(app_root())
        if state.get("lastOk"):
            sync_line = f"上次同步 {state['lastOk']}（{state.get('lastResult', '')}）"
        elif state.get("lastError"):
            sync_line = f"上次同步失败：{state['lastError']}"
        else:
            sync_line = "还没有通过小y同步过"
        rollbacks = len(list(Path(app_root()).glob("data.prev-*")))
        return (f"课表 {days} 天 · 待办 {todos} 项未完成 · 资料收藏 {materials} 条 · "
                f"备份回滚点 {rollbacks} 份\n{sync_line}")

    def _refresh_home_health(self):
        if getattr(self, "health_label", None):
            self.health_label.set(self._health_text())

    # ---------- 小y 同步（四合一 M1/M2） ----------
    def _sync_card(self, parent):
        card = self._card(parent, "小y 同步（QQ 课表/资料）")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(8, 2))
        ctk.CTkLabel(row, text="服务地址", text_color=MUTED,
                     font=self.font_s).pack(side="left")
        cfg = sync_store.load_config(app_root())
        self.sync_url_var = tk.StringVar(value=cfg["url"])
        ctk.CTkEntry(row, textvariable=self.sync_url_var, width=230).pack(side="left", padx=(8, 16))
        ctk.CTkLabel(row, text="配对令牌", text_color=MUTED, font=self.font_s).pack(side="left")
        self.sync_token_var = tk.StringVar(value=cfg["token"])
        ctk.CTkEntry(row, textvariable=self.sync_token_var, width=180,
                     show="*", placeholder_text="小y配对页查看").pack(side="left", padx=8)
        btns = ctk.CTkFrame(card, fg_color="transparent")
        btns.pack(fill="x", padx=18, pady=(2, 2))
        ctk.CTkButton(btns, text="测试连接", width=100, command=self._sync_test).pack(side="left")
        ctk.CTkButton(btns, text="立即同步", width=100, command=self._sync_now).pack(side="left", padx=8)
        ctk.CTkButton(btns, text="已配对设备", width=104, command=self._sync_devices).pack(side="left")
        self.sync_auto_var = tk.BooleanVar(value=bool(self.settings.get("syncAuto", True)))
        ctk.CTkSwitch(btns, text="每 5 分钟自动拉取课表", variable=self.sync_auto_var,
                      command=self._sync_toggle_auto, font=self.font_s).pack(side="left", padx=(16, 0))
        self.sync_status = tk.StringVar(value=self._sync_status_text())
        cfg = sync_store.load_config(app_root())
        ctk.CTkLabel(card, text=f"本机设备：{cfg['deviceName']}（{cfg['deviceId']}）",
                     text_color=MUTED, font=self.font_s,
                     anchor="w").pack(fill="x", padx=18, pady=(0, 2))
        ctk.CTkLabel(card, textvariable=self.sync_status, text_color=MUTED,
                     font=self.font_s, anchor="w", justify="left",
                     wraplength=820).pack(fill="x", padx=18, pady=(2, 12))
        return card

    def _sync_status_text(self):
        state = sync_store.load_state(app_root())
        if state.get("lastOk"):
            tail = f"上次成功：{state['lastOk']}（{state.get('lastResult', '')}）"
        elif state.get("lastError"):
            tail = f"上次失败：{state['lastError']}"
        else:
            tail = "还没有同步过"
        return "小y 同步 · " + tail

    def _sync_save_cfg(self):
        sync_store.save_config(app_root(), self.sync_url_var.get(),
                               self.sync_token_var.get())

    def _sync_test(self):
        self._sync_save_cfg()
        self.sync_status.set("小y 同步 · 正在测试连接…")

        def task():
            ok, text = sync_store.test_connection(app_root())
            self.log_q.put((SYNC, ("test", ok, text)))
        threading.Thread(target=task, daemon=True).start()

    def _sync_now(self):
        if getattr(self, "_schedule_syncing", False):
            return
        self._sync_save_cfg()
        self._schedule_syncing = True
        self.sync_status.set("小y 同步 · 正在同步…")

        def task():
            try:
                ok, text = sync_store.sync_schedule(app_root())
            except Exception as error:
                ok, text = False, f"课表同步异常：{type(error).__name__}"
            finally:
                self._schedule_syncing = False
            self.log_q.put((SYNC, ("sync", ok, text)))
        threading.Thread(target=task, daemon=True).start()

    def _sync_devices(self):
        """查看小y侧已登记的设备（M1 配对可观测收尾）。"""
        self._sync_save_cfg()
        self.sync_status.set("小y 同步 · 正在读取设备列表…")

        def task():
            ok, result = sync_store.fetch_devices(app_root())
            self.log_q.put((SYNC, ("devices", ok, result)))
        threading.Thread(target=task, daemon=True).start()

    def _sync_toggle_auto(self):
        self.settings["syncAuto"] = bool(self.sync_auto_var.get())
        self._save_settings()
        if self.sync_auto_var.get():
            self._sync_now()
        else:
            self.sync_status.set("小y 同步 · 课表自动拉取已关闭（待办仍自动同步）")

    # ---------- 考试与复习计划（课程页，工具4 第一片：纯本地规则，无模型） ----------
    def _exams_card(self, parent):
        card = self._card(parent, "考试与复习计划")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=15, pady=(10, 4))
        ctk.CTkButton(row, text="添加考试", width=92, command=self._exam_add_dialog).pack(side="left")
        self._secondary(row, "生成复习待办", self._exam_plan_selected, width=110).pack(side="left", padx=(8, 0))
        self._secondary(row, "删除选中", self._exam_delete, width=88).pack(side="left")
        ctk.CTkLabel(card, text="考试日期由你录入；「生成复习待办」按剩余时间均匀排几轮普通待办（标题带【复习计划】），不要的直接删待办。",
                     text_color=MUTED, font=self.font_s, anchor="w", wraplength=860,
                     justify="left").pack(fill="x", padx=16, pady=(2, 0))
        self.exam_tree = self._tree(card, ("name", "date", "left"),
                                    ("考试", "日期", "倒计时"), (300, 170, 150), 4)
        self.exam_tree.pack(fill="x", padx=15, pady=(0, 10))
        self._render_exams()

    def _render_exams(self):
        if not hasattr(self, "exam_tree"):
            return
        self.exam_tree.delete(*self.exam_tree.get_children())
        today = datetime.now().date()
        for e in exams_store.load_exams(app_root()):
            try:
                left = exams_store.days_until(e["date"], today)
            except ValueError:
                left = None
            if left is None:
                label = "日期无效"
            elif left == 0:
                label = "今天！"
            elif left > 0:
                label = f"{left} 天后"
            else:
                label = f"已结束 {-left} 天"
            self.exam_tree.insert("", "end", iid=e["id"], values=(e["name"], e["date"], label))

    def _exam_course_names(self):
        names, courses, seen = ["不关联课程"], [], set()
        schedule = plan_store.load_schedule(app_root()) or {}
        for day in schedule.get("days", {}).values():
            for c in day:
                key = (c.get("courseId"), c.get("name"))
                if key not in seen:
                    seen.add(key)
                    courses.append(key)
        names += [name or f"课程{cid}" for cid, name in courses]
        return names, courses

    def _exam_add_dialog(self):
        win = ctk.CTkToplevel(self)
        win.title("添加考试")
        win.geometry("430x330")
        self._own_dialog(win)
        ctk.CTkLabel(win, text="录入考试（日期由你填写，工具不会猜）", font=self.font_h,
                     anchor="w").pack(fill="x", padx=18, pady=(16, 6))
        name_var = tk.StringVar()
        ctk.CTkEntry(win, textvariable=name_var, width=300,
                     placeholder_text="考试名称，如：理论力学期末").pack(anchor="w", padx=18, pady=(4, 0))
        date_var = tk.StringVar()
        ctk.CTkEntry(win, textvariable=date_var, width=300,
                     placeholder_text="考试日期，格式 2026-12-20").pack(anchor="w", padx=18, pady=(8, 0))
        names, courses = self._exam_course_names()
        course_var = tk.StringVar(value=names[0])
        ctk.CTkLabel(win, text="关联课程（可选）", font=self.font_s, text_color=MUTED,
                     anchor="w").pack(fill="x", padx=18, pady=(10, 0))
        ctk.CTkOptionMenu(win, values=names, variable=course_var, width=300).pack(
            anchor="w", padx=18, pady=(2, 0))

        def _confirm():
            if course_var.get() == "不关联课程":
                cid = None
            else:
                cid = courses[names.index(course_var.get()) - 1][0]
            ok, result = exams_store.add_exam(app_root(), name_var.get(), date_var.get(),
                                              course_id=cid)
            if ok:
                self._render_exams()
                win.destroy()
            else:
                messagebox.showwarning("添加考试", result, parent=win)
        ctk.CTkButton(win, text="保存", command=_confirm).pack(anchor="e", padx=18, pady=(14, 16))

    def _exam_plan_selected(self):
        sel = self.exam_tree.selection()
        if not sel:
            messagebox.showinfo("生成复习待办", "先在列表里选中一场考试。", parent=self)
            return
        exam_id = sel[0]
        win = ctk.CTkToplevel(self)
        win.title("生成复习待办")
        win.geometry("430x220")
        self._own_dialog(win)
        rounds_var = tk.StringVar(value="3")
        ctk.CTkLabel(win, text="把复习排成几轮？（均匀分布在考前一周到考前一天）",
                     font=self.font_b, anchor="w", wraplength=380,
                     justify="left").pack(fill="x", padx=18, pady=(16, 4))
        ctk.CTkOptionMenu(win, values=["2", "3", "4", "5", "7"],
                          variable=rounds_var, width=120).pack(anchor="w", padx=18, pady=(4, 0))

        def _confirm():
            ok, result = exams_store.plan_review(app_root(), exam_id, rounds=int(rounds_var.get()))
            win.destroy()
            if ok:
                self._render_todos()
                self._todo_changed()
                messagebox.showinfo("复习计划", result, parent=self)
            else:
                messagebox.showwarning("复习计划", result, parent=self)
        ctk.CTkButton(win, text="生成", command=_confirm).pack(anchor="e", padx=18, pady=(14, 16))

    def _exam_delete(self):
        for exam_id in self.exam_tree.selection():
            exams_store.remove_exam(app_root(), exam_id)
        self._render_exams()

    def _plan_export_ics(self):
        ok, result = calendar_store.export_ics(app_root())
        if ok:
            if messagebox.askyesno("导出日历", result + "\n\n现在打开所在文件夹吗？", parent=self):
                os.startfile(str(Path(result.split("→ ")[-1]).parent))  # noqa: S606
        else:
            messagebox.showwarning("导出日历", result, parent=self)

    # ---------- 资料收藏（课程页，来自小y收藏回流） ----------
    def _materials_card(self, parent):
        card = self._card(parent, "课程资料收藏")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=15, pady=(10, 4))
        ctk.CTkButton(row, text="从小y拉取收藏", width=130,
                      command=self._materials_fetch).pack(side="left")
        self.mat_search = tk.StringVar()
        self.mat_search.trace_add("write", lambda *_: self._render_materials())
        ctk.CTkEntry(row, textvariable=self.mat_search, width=200,
                     placeholder_text="搜索课程 / 标题 / 链接…").pack(side="left", padx=(14, 0))
        self.mat_course_var = tk.StringVar(value="全部课程")
        ctk.CTkOptionMenu(row, values=["全部课程"], variable=self.mat_course_var, width=140,
                          command=lambda _v: self._render_materials()).pack(side="left", padx=(8, 0))
        row2 = ctk.CTkFrame(card, fg_color="transparent")
        row2.pack(fill="x", padx=15, pady=(4, 0))
        self._secondary(row2, "存档正文", self._materials_archive, width=92).pack(side="left")
        self._secondary(row2, "打开存档夹", self._materials_open_archive_dir, width=100).pack(
            side="left", padx=(8, 0))
        ctk.CTkLabel(row2, text="把选中资料的网页正文存成本地 Markdown（📄 标记已有存档；双击优先打开存档）。",
                     text_color=MUTED, font=self.font_s).pack(side="left", padx=(10, 0))
        self.mat_tree = self._tree(card, ("course", "title", "when"),
                                   ("课程", "资料标题", "收藏时间"),
                                   (160, 420, 170), 7)
        self.mat_tree.pack(fill="x", padx=15, pady=(0, 6))
        self.mat_tree.bind("<Double-1>", self._materials_open)
        self._render_materials()
        return card

    def _materials_fetch(self):
        self._sync_save_cfg()
        self.sync_status.set("小y 同步 · 正在拉取资料收藏…")

        def task():
            ok, result = sync_store.fetch_materials(app_root())
            self.log_q.put((SYNC, ("materials", ok, result)))
        threading.Thread(target=task, daemon=True).start()

    def _render_materials(self):
        for i in self.mat_tree.get_children():
            self.mat_tree.delete(i)
        query = getattr(self, "mat_search", None) and self.mat_search.get()
        items = sync_store.load_materials(app_root(), query=query)
        # 课程筛选（2026-11-12）：下拉值来自当前列表里的课程名，避免下拉越攒越长
        courses = ["全部课程"] + sorted({str(it.get("courseName") or "").strip()
                                        for it in items} - {""})
        pick = self.mat_course_var.get()
        try:
            self.mat_course_var.configure(values=courses)
        except (tk.TclError, AttributeError):
            pass
        if pick != "全部课程" and pick in courses:
            items = [it for it in items if str(it.get("courseName") or "").strip() == pick]
        elif pick not in courses:
            self.mat_course_var.set("全部课程")
        archived = archive_store.load_archive_index(app_root())
        for item in items:
            mid = str(item.get("id") or len(self.mat_tree.get_children()))
            title = item.get("title") or item.get("url", "")
            if mid in archived:
                title = f"📄 {title}"    # 已有本地正文存档
            self.mat_tree.insert("", "end", iid=mid,
                                 values=(item.get("courseName") or item.get("courseId", ""),
                                         title,
                                         str(item.get("addedAt") or "")[:16].replace("T", " ")))

    def _materials_open(self, _event=None):
        sel = self.mat_tree.selection()
        if not sel:
            return
        mid = sel[0]
        # 已有本地存档：优先打开存档（离线可用），否则开原链接
        local = archive_store.open_archive(app_root(), mid)
        if local:
            os.startfile(str(local))  # noqa: S606
            return
        values = self.mat_tree.item(sel[0], "values")
        for item in sync_store.load_materials(app_root()):
            if (item.get("courseName") or str(item.get("courseId", ""))) == values[0] \
                    and (item.get("title") or item.get("url", "")) == values[1].replace("📄 ", ""):
                url = item.get("url")
                if url and re.match(r"^https?://", str(url)):
                    webbrowser.open(str(url))
                return

    def _materials_archive(self):
        """选中资料采集正文存档（后台线程，网络失败给人话说明——工具2 第一块硬功能）。"""
        sel = self.mat_tree.selection()
        if not sel:
            messagebox.showinfo("存档正文", "先在列表里选中一条资料。", parent=self)
            return
        mid = sel[0]
        item = next((it for it in sync_store.load_materials(app_root())
                     if str(it.get("id")) == str(mid)), None)
        if not item:
            messagebox.showwarning("存档正文", "找不到这条资料的原始数据——先「从小y拉取收藏」刷新。",
                                   parent=self)
            return
        self._append_log("正在采集正文…")

        def task():
            ok, msg = archive_store.archive_material(app_root(), item)
            self.log_q.put(("__ARCHIVE__", (ok, msg)))
        threading.Thread(target=task, daemon=True).start()

    def _materials_open_archive_dir(self):
        d = Path(app_root()) / "output" / "资料存档"
        d.mkdir(parents=True, exist_ok=True)
        os.startfile(str(d))  # noqa: S606

    # ---------- 收集箱（阶段三 工具1 第一片，2026-11-12） ----------
    def _page_inbox(self):
        f = self._page("收集箱", "✍️ 快速收集箱",
                       "随手存：粘贴链接或记一句话，先放在待整理区，再决定转成待办还是课程资料；收集箱只保存在本机。")
        top = self._card(f, "收集一条")
        row = ctk.CTkFrame(top, fg_color="transparent")
        row.pack(fill="x", padx=14, pady=(8, 6))
        self.inbox_var = tk.StringVar()
        entry = ctk.CTkEntry(row, textvariable=self.inbox_var, width=470,
                             placeholder_text="粘贴链接，或记一句话、一件事…")
        entry.pack(side="left")
        entry.bind("<Return>", lambda _e: self._inbox_add())
        ctk.CTkButton(row, text="收集", width=72, command=self._inbox_add).pack(side="left", padx=(8, 0))
        self._secondary(row, "添加文件…", self._inbox_add_file, width=96).pack(side="left", padx=(8, 0))
        self.inbox_status = tk.StringVar(value="")
        ctk.CTkLabel(top, textvariable=self.inbox_status, text_color=MUTED, font=self.font_s,
                     anchor="w", wraplength=860, justify="left").pack(fill="x", padx=16, pady=(0, 10))
        list_card = self._card(f, "待整理")
        self.inbox_list = ctk.CTkScrollableFrame(list_card, fg_color="transparent", height=360)
        self.inbox_list.pack(fill="both", expand=True, padx=6, pady=(2, 10))
        self._render_inbox()

    def _render_inbox(self):
        if not hasattr(self, "inbox_list"):
            return
        items = inbox_store.load_inbox(app_root())
        if getattr(self, "_drawn_inbox", None) == items:
            return
        self._drawn_inbox = items
        for w in self.inbox_list.winfo_children():
            w.destroy()
        pending = [it for it in items if it.get("status") == "inbox"]
        done = [it for it in items if it.get("status") != "inbox"]
        if not pending:
            ctk.CTkLabel(self.inbox_list,
                         text="收集箱是空的。粘贴一个链接或记一句话，先放在这里，不用马上决定它是什么。",
                         text_color=MUTED, font=self.font_s, anchor="w",
                         wraplength=820, justify="left").pack(fill="x", padx=12, pady=14)
        for it in pending:
            self._inbox_row(it)
        if done:
            ctk.CTkLabel(self.inbox_list, text=f"已整理 {len(done)} 条（可撤销）",
                         text_color=MUTED, font=self.font_s, anchor="w").pack(
                fill="x", padx=12, pady=(14, 2))
            for it in done:
                self._inbox_row(it, done=True)

    def _inbox_row(self, it, done=False):
        row = ctk.CTkFrame(self.inbox_list, fg_color=("gray92", "#223146"), corner_radius=10)
        row.pack(fill="x", padx=6, pady=3)
        head = ctk.CTkFrame(row, fg_color="transparent")
        head.pack(fill="x", padx=12, pady=(8, 0))
        kind = {"link": "🔗 链接", "file": "📎 文件"}.get(it.get("kind"), "📝 文字")
        when = str(it.get("addedAt", ""))[:16].replace("T", " ")
        ctk.CTkLabel(head, text=f"{kind} · {when} · 来源 {it.get('source', '')}",
                     text_color=MUTED, font=self.font_s, anchor="w").pack(side="left")
        ctk.CTkLabel(row, text=it.get("text", ""), font=self.font_b, anchor="w",
                     wraplength=780, justify="left").pack(fill="x", padx=14, pady=(2, 0))
        btns = ctk.CTkFrame(row, fg_color="transparent")
        btns.pack(fill="x", padx=12, pady=(6, 10))
        if not done:
            if it.get("kind") == "file" and it.get("filePath"):
                self._secondary(btns, "打开", lambda p=it["filePath"]: os.startfile(p),  # noqa: S606
                                width=60).pack(side="left")
            ctk.CTkButton(btns, text="转待办", width=76,
                          command=lambda i=it["id"]: self._inbox_to_todo(i)).pack(side="left", padx=(6, 0))
            if it.get("url"):
                ctk.CTkButton(btns, text="转资料收藏", width=96,
                              command=lambda i=it["id"]: self._inbox_material_dialog(i)).pack(
                    side="left", padx=(8, 0))
            self._secondary(btns, "移除", lambda i=it["id"]: self._inbox_del(i), width=64).pack(
                side="left", padx=(8, 0))
        else:
            conv = it.get("converted") or {}
            what = {"todo": "待办", "material": "资料收藏"}.get(conv.get("type"), "已整理")
            ctk.CTkLabel(btns, text=f"已转{what}（{conv.get('id', '')}）",
                         text_color=MUTED, font=self.font_s).pack(side="left")
            self._secondary(btns, "撤销", lambda i=it["id"]: self._inbox_undo(i), width=64).pack(
                side="left", padx=(10, 0))

    def _inbox_add(self):
        ok, result = inbox_store.add_item(app_root(), self.inbox_var.get())
        if ok:
            self.inbox_var.set("")
            self.inbox_status.set("已收集，放在待整理区。")
        else:
            self.inbox_status.set(result)
        self._render_inbox()

    def _inbox_add_file(self):
        path = filedialog.askopenfilename(title="选择要收集的文件", parent=self)
        if not path:
            return
        ok, result = inbox_store.add_item(app_root(), "", file_path=path)
        if ok:
            self.inbox_status.set(f"已收集文件：{result.get('fileName', '')}（复制了一份，原文件不动）")
        else:
            self.inbox_status.set(result)
        self._render_inbox()

    def _inbox_to_todo(self, item_id):
        ok, result = inbox_store.convert_to_todo(app_root(), item_id)
        self.inbox_status.set(result if ok else f"转待办失败：{result}")
        if ok:
            self._render_inbox()
            self._render_todos()
            self._todo_changed()

    def _inbox_undo(self, item_id):
        ok, result = inbox_store.undo_convert(app_root(), item_id)
        self.inbox_status.set(result if ok else f"撤销失败：{result}")
        if ok:
            self._render_inbox()
            self._render_todos()
            self._todo_changed()

    def _inbox_del(self, item_id):
        ok, result = inbox_store.remove_item(app_root(), item_id)
        self.inbox_status.set(result)
        self._render_inbox()

    def _inbox_material_dialog(self, item_id):
        items = inbox_store.load_inbox(app_root())
        item = next((x for x in items if x.get("id") == item_id), None)
        if not item:
            return
        win = ctk.CTkToplevel(self)
        win.title("转资料收藏")
        win.geometry("480x300")
        self._own_dialog(win)
        ctk.CTkLabel(win, text="收藏到课程资料", font=self.font_h, anchor="w").pack(
            fill="x", padx=18, pady=(16, 2))
        ctk.CTkLabel(win, text=item.get("text", "")[:100], text_color=MUTED, font=self.font_s,
                     anchor="w", wraplength=420, justify="left").pack(fill="x", padx=18)
        courses, seen = [], set()
        schedule = plan_store.load_schedule(app_root()) or {}
        for day in schedule.get("days", {}).values():
            for c in day:
                key = (c.get("courseId"), c.get("name"))
                if key not in seen:
                    seen.add(key)
                    courses.append(key)
        names = ["不关联课程"] + [name or f"课程{cid}" for cid, name in courses]
        course_var = tk.StringVar(value=names[0])
        ctk.CTkOptionMenu(win, values=names, variable=course_var, width=260).pack(
            anchor="w", padx=18, pady=(10, 0))
        title_var = tk.StringVar(value=item.get("text", "")[:120])
        ctk.CTkEntry(win, textvariable=title_var, width=320,
                     placeholder_text="资料标题").pack(anchor="w", padx=18, pady=(10, 0))

        def _confirm():
            pick = course_var.get()
            if pick == "不关联课程":
                cid, cname = None, ""
            else:
                cid, cname = courses[names.index(pick) - 1]
            ok, result = inbox_store.convert_to_material(
                app_root(), item_id, course_id=cid, course_name=cname, title=title_var.get())
            if ok:
                self.inbox_status.set(result)
                self._render_inbox()
                self._render_materials()
                win.destroy()
            else:
                messagebox.showwarning("转资料收藏", result, parent=win)
        ctk.CTkButton(win, text="收藏", command=_confirm).pack(anchor="e", padx=18, pady=(14, 16))

    # ---------- 教程页 ----------
    def _page_tutorial(self):
        f = self._page("教程", "📖 使用教程",
                       "完整手册：目录可点击跳转；每个选项、每个场景、每种报错都有说明。")
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 6))
        ctk.CTkButton(bar, text="🎬 重看新手引导", command=self._show_onboarding).pack(side="left")
        try:
            rp = resource_path("README.md")
            if rp.exists():
                ctk.CTkButton(bar, text="📖 打开README",
                              command=lambda: os.startfile(str(rp))).pack(side="left", padx=8)  # noqa: S606
        except Exception:
            pass
        tb = app_root() / "docs" / "开发教材.md"
        if not tb.exists():
            tb = resource_path("docs") / "开发教材.md"
        if tb.exists():
            ctk.CTkButton(bar, text="📘 开发教材", fg_color="green",
                          hover_color="dark green",
                          command=lambda: os.startfile(str(tb))).pack(side="left", padx=8)  # noqa: S606
            Tooltip(bar, "13 章开发入门教材：以本项目真实代码为例，从环境准备讲到打包发布")
        ctk.CTkButton(bar, text="⬆ 回到目录", width=90, fg_color=("gray70", "gray35"),
                      command=lambda: self.tut.see("1.0")).pack(side="left")
        self.tut = ctk.CTkTextbox(f, font=ctk.CTkFont("Microsoft YaHei UI", size=13),
                                  wrap="word")
        self.tut.pack(fill="both", expand=True, pady=4)
        self._fill_tutorial()

    def _fill_tutorial(self):
        t = self.tut
        tb = getattr(t, "_textbox", t)  # 底层 Text：标签/标记操作直接走它最稳
        t.configure(state="normal")
        t.delete("1.0", "end")
        t.insert("end", "📖 目录（点击标题跳转到对应章节）\n\n", ("h1",))
        for i, (title, _blocks) in enumerate(TUTORIAL_SECTIONS, 1):
            t.insert("end", f"    {i}. {title}\n", ("toc", f"toc{i}"))
        t.insert("end", "\n" + "─" * 56 + "\n", ("sep",))
        for i, (title, blocks) in enumerate(TUTORIAL_SECTIONS, 1):
            tb.mark_set(f"s{i}", "insert")
            t.insert("end", f"\n{i}. {title}\n", ("h1",))
            for kind, text in blocks:
                tag = {"h2": "h2", "li": "li", "code": "code",
                       "warn": "warn", "step": "step"}.get(kind)
                if tag:
                    t.insert("end", text + "\n", (tag,))
                else:
                    t.insert("end", text + "\n")
        dark = ctk.get_appearance_mode().lower() == "dark"
        acc = "#5b8cff" if dark else "#0a60ff"
        warn = "#ff8080" if dark else "#b91c1c"
        tag_defs = {
            "h1": dict(font=self.font_h, spacing3=10),
            "h2": dict(font=self.font_b, spacing1=12),
            "code": dict(font=ctk.CTkFont("Consolas", size=12), lmargin1=14,
                         lmargin2=14, spacing1=2),
            "li": dict(lmargin1=12, lmargin2=26, spacing1=3),
            "step": dict(lmargin1=12, lmargin2=26, spacing1=5),
            "warn": dict(lmargin1=12, lmargin2=26, spacing1=4, foreground=warn),
            "toc": dict(foreground=acc, underline=True, spacing1=3),
            "sep": dict(foreground="gray"),
        }
        for name, kw in tag_defs.items():
            try:
                tb.tag_config(name, **kw)
            except Exception:
                pass
        for i in range(1, len(TUTORIAL_SECTIONS) + 1):
            try:
                tb.tag_bind(f"toc{i}", "<Button-1>",
                            lambda _e, i=i: t.see(f"s{i} -1l"))
                tb.tag_bind(f"toc{i}", "<Enter>",
                            lambda _e: t.configure(cursor="hand2"))
                tb.tag_bind(f"toc{i}", "<Leave>",
                            lambda _e: t.configure(cursor="arrow"))
            except Exception:
                pass
        t.configure(state="disabled")

    # ---------- 设置页 ----------
    def _page_settings(self):
        f = self._page("设置", "⚙️ 设置", "外观、通知、引导、体检都在这。")
        c1 = self._card(f, "外观与通知")
        r = ctk.CTkFrame(c1, fg_color="transparent")
        r.pack(fill="x", padx=14, pady=(6, 6))
        ctk.CTkLabel(r, text="深浅色").pack(side="left", padx=(0, 6))
        self.appearance_var = tk.StringVar(
            value={"dark": "深色", "light": "浅色", "system": "跟随系统"}.get(
                self.settings.get("appearance", "dark"), "深色"))
        ctk.CTkSegmentedButton(r, values=["浅色", "深色", "跟随系统"],
                               variable=self.appearance_var,
                               command=self._set_appearance, font=self.font).pack(side="left")
        Tooltip(r, "跟随系统：Windows 换深色时应用自动跟着换。")
        ctk.CTkLabel(r, text="主题色").pack(side="left", padx=(20, 6))
        self.accent_var = tk.StringVar(value=self.settings.get("accent", "blue"))
        ctk.CTkOptionMenu(r, values=ACCENTS, variable=self.accent_var, width=110,
                          command=self._set_accent, font=self.font).pack(side="left")
        Tooltip(r, "主题色切换需要重启应用完全生效。")
        self.notify_var = tk.BooleanVar(value=self.settings.get("notify", True))
        sw = ctk.CTkSwitch(c1, text="任务完成后弹 Windows 系统通知",
                           variable=self.notify_var, command=self._set_notify,
                           font=self.font)
        sw.pack(anchor="w", padx=14, pady=(0, 12))

        c2 = self._card(f, "🩺 环境体检")
        r2 = ctk.CTkFrame(c2, fg_color="transparent")
        r2.pack(fill="x", padx=14, pady=(6, 6))
        ctk.CTkButton(r2, text="开始体检", width=110, command=self._run_diagnose).pack(side="left")
        ctk.CTkLabel(r2, text="一键检查：网络连通、系统代理残留、ffmpeg/playwright 等组件、数据体量。",
                     font=self.font_s, text_color="gray").pack(side="left", padx=10)
        self._backup_card(f)
        self.diag_box = ctk.CTkTextbox(c2, height=170,
                                       font=ctk.CTkFont("Microsoft YaHei UI", size=12))
        self.diag_box.pack(fill="x", padx=10, pady=(4, 12))
        self.diag_box.configure(state="disabled")

        c_h = self._card(f, "四合一状态与恢复")
        r_h = ctk.CTkFrame(c_h, fg_color="transparent")
        r_h.pack(fill="x", padx=14, pady=(6, 6))
        ctk.CTkButton(r_h, text="开始检查", width=110, command=self._run_health).pack(side="left")
        ctk.CTkLabel(r_h, text="检查课表/待办/同步/备份/收集箱的数据健康，每项给出对应恢复动作。",
                     font=self.font_s, text_color="gray").pack(side="left", padx=10)
        self.health_box = ctk.CTkTextbox(c_h, height=200,
                                         font=ctk.CTkFont("Microsoft YaHei UI", size=12))
        self.health_box.pack(fill="x", padx=10, pady=(4, 6))
        self.health_box.configure(state="disabled")
        r_h2 = ctk.CTkFrame(c_h, fg_color="transparent")
        r_h2.pack(fill="x", padx=14, pady=(0, 12))
        ctk.CTkButton(r_h2, text="与小y同步", width=104,
                      command=self._todos_sync).pack(side="left")
        self._secondary(r_h2, "备份到…", self._backup_run, width=96).pack(side="left", padx=(8, 0))
        self._secondary(r_h2, "打开计划目录",
                        lambda: os.startfile(str(plan_store.plan_dir(app_root()))),  # noqa: S606
                        width=110).pack(side="left", padx=(8, 0))
        self._secondary(r_h2, "前往收集箱", lambda: self.show("收集箱"), width=100).pack(side="left")

        c3 = self._card(f, "新手引导与数据")
        r3 = ctk.CTkFrame(c3, fg_color="transparent")
        r3.pack(fill="x", padx=14, pady=(6, 12))
        ctk.CTkButton(r3, text="🎬 重看新手引导", command=self._show_onboarding).pack(side="left")
        ctk.CTkButton(r3, text="📂 打开数据目录", command=lambda: os.startfile(str(app_root() / "data"))  # noqa: S606
                      if (app_root() / "data").exists() else messagebox.showinfo("提示", "还没有数据目录", parent=self)).pack(side="left", padx=8)
        ctk.CTkButton(r3, text="📂 打开输出目录", command=lambda: os.startfile(str(app_root() / "output"))  # noqa: S606
                      if (app_root() / "output").exists() else messagebox.showinfo("提示", "还没有输出目录，先去抓一次吧", parent=self)).pack(side="left")
        ctk.CTkButton(r3, text="🧹 清空输出目录", fg_color=("gray70", "gray35"),
                      command=self._clear_output_dir).pack(side="left", padx=8)
        ctk.CTkLabel(f, text=("快捷键：Ctrl+回车 开始抓取 · Ctrl+1~9 切页 · F1 教程。\n"
                              "卸载：开始菜单 → UniScraper → 卸载（输出与自装插件会保留）。"),
                     font=self.font_s, text_color="gray", justify="left").pack(fill="x", pady=6)

    def _set_appearance(self, mode):
        cn = {"浅色": "light", "深色": "dark", "跟随系统": "system"}
        ctk.set_appearance_mode(cn.get(mode, "dark"))
        self.settings["appearance"] = cn.get(mode, "dark")
        self.settings["dark"] = self.settings["appearance"] == "dark"
        self._save_settings()
        self.after(200, self._refresh_stats)  # 画布配色跟随

    def _set_notify(self):
        self.settings["notify"] = bool(self.notify_var.get())
        self._save_settings()

    def _clear_output_dir(self):
        out = app_root() / "output"
        if not out.is_dir() or not any(out.iterdir()):
            messagebox.showinfo("空的", "输出目录还没有内容。", parent=self)
            return
        if not messagebox.askyesno("清空输出目录",
                                   "确定删除输出目录里的全部抓取结果吗？\n此操作不可恢复！",
                                   parent=self, icon="warning"):
            return
        import shutil
        n = 0
        for child in out.iterdir():
            if child.is_dir():
                shutil.rmtree(child, ignore_errors=True)
            else:
                child.unlink(missing_ok=True)
            n += 1
        self.log_q.put(f"已清空输出目录（{n} 项）")

    def _run_diagnose(self):
        self.diag_box.configure(state="normal")
        self.diag_box.delete("1.0", "end")
        self.diag_box.insert("end", "体检中…（约几秒，包含网络连通测试）\n")
        self.diag_box.configure(state="disabled")

        def task():
            checks = run_checks(output_dir=app_root() / "output",
                                data_dir=app_root() / "data")
            lines = [f"{'✅' if ok else '❌'} {name}：{detail}" for name, ok, detail in checks]
            self.log_q.put(("__DIAG__", lines))
        threading.Thread(target=task, daemon=True).start()

    def _auto_backup_tick(self):
        """每天首个启动自动留数据回滚点（backup.auto_backup_point，幂等且失败静默）。"""
        try:
            ok, msg = backup_store.auto_backup_point(app_root())
            if ok and "跳过" not in msg:
                self._append_log(f"自动备份点：{msg}")
        except Exception as exc:  # 任何异常都不影响启动与使用
            logging.getLogger("uniscraper").warning("自动备份点异常：%s", exc)

    def _run_health(self):
        """四合一数据健康检查（纯本地只读，瞬间完成；工具7 + 阶段一状态表达）。"""
        checks = health_store.run_health(app_root())
        icon = {"ok": "✅", "info": "·", "warn": "⚠️", "error": "❌"}
        actions = {"sync": "点下方「与小y同步」", "backup": "点下方「备份到…」",
                   "open_plan": "点下方「打开计划目录」", "inbox": "点下方「前往收集箱」"}
        lines = []
        for c in checks:
            line = f"{icon.get(c['level'], '·')} {c['name']}：{c['detail']}"
            if c.get("action"):
                line += f"　→ {actions.get(c['action'], '')}"
            lines.append(line)
        self.health_box.configure(state="normal")
        self.health_box.delete("1.0", "end")
        self.health_box.insert("1.0", f"检查时间 {health_store.now_stamp()}\n" + "\n".join(lines))
        self.health_box.configure(state="disabled")

    def _set_accent(self, theme):
        self.settings["accent"] = theme
        self._save_settings()
        messagebox.showinfo("已保存", "主题色将在下次启动时完全生效。", parent=self)

    def _tree(self, parent, cols, heads, widths, height=10):
        style = ttk.Style()
        dark = ctk.get_appearance_mode().lower() == "dark"
        style.configure("Uni.Treeview",
                        background="#242424" if dark else "#ffffff",
                        foreground="#DCE4EE" if dark else "#1f2937",
                        fieldbackground="#242424" if dark else "#ffffff",
                        rowheight=26, borderwidth=0)
        style.configure("Uni.Treeview.Heading",
                        background="#333338" if dark else "#e5e7eb",
                        foreground="#DCE4EE" if dark else "#1f2937")
        style.map("Uni.Treeview", background=[("selected", "#2563eb")],
                  foreground=[("selected", "#ffffff")])
        tree = ttk.Treeview(parent, columns=cols, show="headings", height=height,
                            style="Uni.Treeview")
        for c, h, w in zip(cols, heads, widths):
            tree.heading(c, text=h)
            tree.column(c, width=w, anchor="w")
        return tree

    # ================= 抓取逻辑 =================
    def _mode_changed(self, _=None):
        pass  # 选项保持常显，模式只影响执行逻辑

    def _num(self, var, default):
        try:
            return type(default)(var.get())
        except Exception:
            return default

    def _regexes(self, text):
        parts = [p.strip() for p in re.split(r"[,;\s]+", text or "") if p.strip()]
        return parts or None

    def _pick_cookies(self):
        path = filedialog.askopenfilename(title="选择 cookies JSON 文件",
                                          filetypes=[("JSON", "*.json"), ("所有文件", "*.*")],
                                          parent=self)
        if path:
            self.cookies_var.set(path)

    def _refresh_login_status(self):
        try:
            saved = load_login(login_path(app_root(), self.url_var.get()))
            name = saved.get("name")
            self.login_status.set(f"已保存：{name}" if name else "未登录")
        except Exception:
            self.login_status.set("未登录 / 请重新登录")

    def _login_site(self):
        if self.login_worker and self.login_worker.is_alive():
            return
        url = self.url_var.get().strip()
        try:
            path = login_path(app_root(), url)
        except ValueError as e:
            messagebox.showwarning("登录网站", str(e), parent=self)
            return
        self.login_stop.clear()
        self.login_confirmed.clear()
        self.login_button.configure(state="disabled")
        self.login_finish.configure(state="normal")
        self.login_status.set("正在打开登录窗口…")

        def work():
            try:
                name = browser_login(path, self.login_stop,
                                     lambda text: self.log_q.put((AUTH, (False, text))),
                                     url=url, confirmed=self.login_confirmed)
                text = f"登录状态已保存：{name}" if name else "登录已取消或超时"
            except Exception:
                text = "登录未完成，请重试；请确认 Edge/Chrome 和 playwright 可用"
            self.log_q.put((AUTH, (True, text)))

        self.login_worker = threading.Thread(target=work, daemon=True)
        self.login_worker.start()

    def _logout_site(self):
        if self.login_worker and self.login_worker.is_alive():
            self.login_stop.set()
            self.login_status.set("正在取消登录…")
            return
        try:
            path = login_path(app_root(), self.url_var.get())
            path.unlink(missing_ok=True)
            self._refresh_login_status()
            self.log_q.put("已清除当前网站的本地登录状态；网站其他设备不受影响")
        except Exception:
            messagebox.showwarning("退出登录", "无法清除登录状态，请确认网址有效", parent=self)

    def start_run(self, url=None):
        if self._job_active():
            if url is None:
                messagebox.showwarning("正在抓取", "已有任务在运行，请先点\"停止\"。")
            return False
        from .core.workspace import normalize_url
        try:
            url = normalize_url(url or self.url_var.get())
            self._capture_options()
        except ValueError as exc:
            messagebox.showwarning("请检查输入", str(exc), parent=self)
            return False
        self.stop_event.clear()
        self.pause_event.clear()
        self.current_results = []
        self.failed_urls = []
        self.last_out = None
        for i in self.res_tree.get_children():
            self.res_tree.delete(i)
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_open_out.configure(state="disabled")
        self.res_status.configure(text="抓取中…")
        self.status_var.set("抓取中…")
        self.progress.set(0)
        self._run_pending = True
        self.worker = threading.Thread(target=self._work, args=(url,), daemon=True)
        self.worker.start()
        return True

    def _job_active(self):
        return bool(getattr(self, "_run_pending", False) or getattr(self, "_queue_pending", False)
                    or (self.worker and self.worker.is_alive())
                    or (self.qworker and self.qworker.is_alive()))

    def stop_run(self):
        self.stop_event.set()
        self.pause_event.clear()
        self.status_var.set("停止中…（等当前页面结束）")

    def _capture_options(self):
        """在界面线程冻结选项，后台工作不再读取 Tk 变量。"""
        names = ("mode_var", "fmt_var", "cookies_var", "delay", "insecure", "no_env_proxy",
                 "incremental", "depth", "max_pages", "any_domain", "no_robots",
                 "follow_next", "include_var", "exclude_var", "workers_n", "render_var",
                 "sitemap_var", "save_html", "download_imgs", "download_media",
                 "download_files", "download_any", "track_var", "quality_var", "fields_var")
        try:
            opts = {name: getattr(self, name).get() for name in names}
        except (tk.TclError, ValueError) as exc:
            raise ValueError("页数、层数、并发数和请求间隔需要填写有效数字") from exc
        from .core.workspace import validate_options
        validated = validate_options({k: v for k, v in opts.items()
                                      if k not in ("cookies_var", "insecure", "no_env_proxy")})
        opts.update(validated)
        for name in ("include_var", "exclude_var"):
            for expression in self._regexes(opts[name]) or []:
                try:
                    re.compile(expression)
                except re.error as exc:
                    raise ValueError(f"网址过滤表达式不正确：{expression}（{exc}）") from exc
        self._run_options = opts

    def _push_page(self, page):
        # 后台只发送数据，资料库和所有 Tk 控件都由主线程更新。
        with self._page_lock:
            if self._q_active is not None:
                t = self.queue_tasks[self._q_active]
                t["pages"] = t.get("pages", 0) + 1
                self.log_q.put((QROW, (self._q_active, dict(t))))
            self.log_q.put((PAGE, page))

    def _prog_cb(self, frac):
        # 媒体下载进度映射到整体进度的后半段：多页爬取占 70% 起，单页占 50% 起。
        base = 0.7 if (self._run_options or {}).get("mode_var") == "多页爬取" else 0.5
        self._emit_prog(base + (1.0 - base) * frac)

    def _emit_prog(self, frac):
        """进度统一出口：队列运行中路由到对应任务的独立进度条，否则走抓取页总条。"""
        frac = max(0.0, min(1.0, float(frac)))
        active = getattr(self, "_q_active", None)
        if active is not None:
            self.log_q.put((QPROG, (active, frac)))
        else:
            self.log_q.put((PROG, frac))

    def _work(self, url):
        done = self._execute(url)
        self.log_q.put((DONE, done))

    def _execute(self, url):
        t0 = time.monotonic()
        opts = dict(self._run_options)
        done = {"ok": False, "out": None, "err": None, "count": 0,
                "url": url, "mode": "crawl" if opts["mode_var"] == "多页爬取" else "grab",
                "errors": [], "results": []}
        results, received, crawl_errors = [], [], []
        fetcher, crawler, out = None, None, None
        # 页面阶段占整体进度的份额：多页爬取留 30% 给媒体下载（无媒体则独占），
        # 单页有媒体时页面占 50%，没有媒体下载就不发中间进度（完成时由 DONE 收尾）。
        media_on = bool(opts["download_imgs"] or opts["download_media"]
                        or opts["download_files"] or opts["download_any"])
        page_span = (0.7 if media_on else 1.0) if done["mode"] == "crawl" \
            else (0.5 if media_on else 0.0)

        def receive(page):
            received.append(page)
            self._push_page(page)
            if page_span > 0:
                if done["mode"] == "crawl":
                    self._emit_prog(page_span * min(len(received) / max(1, opts["max_pages"]), 1.0))
                else:
                    self._emit_prog(page_span)

        try:
            crawl_mode = done["mode"] == "crawl"
            cookies = None
            if opts["cookies_var"].strip():
                try:
                    cookies = json.loads(
                        Path(opts["cookies_var"].strip()).read_text("utf-8"))
                except Exception as e:
                    self.log_q.put(f"cookies 读取失败（忽略）:{e}")
            fetcher = Fetcher(timeout=15, retries=3, delay=opts["delay"],
                              insecure=opts["insecure"],
                              trust_env=not opts["no_env_proxy"],
                              cookies=cookies, should_stop=self.stop_event.is_set,
                              pause_event=self.pause_event)
            try:
                saved = load_login(login_path(app_root(), url))
                if saved.get("cookies") and not cookies:
                    apply_cookies(fetcher.session, saved["cookies"])
                    self.log_q.put(f"已使用保存的网站登录状态：{saved['name']}")
            except Exception:
                self.log_q.put("保存的登录状态无法读取，请重新登录当前网站")
            pm = self.pm
            pm.ctx = Context(opts={})
            fetcher.pre_request = lambda req: pm.emit("before_request", req["url"], req)
            if crawl_mode:
                state = None
                if opts["incremental"]:
                    state = IncrementalState(app_root() / "data" / "state.db")
                crawler = Crawler(fetcher, pm, depth=opts["depth"],
                                  max_pages=opts["max_pages"],
                                  same_domain=not opts["any_domain"],
                                  respect_robots=not opts["no_robots"],
                                  follow_next=opts["follow_next"],
                                  include=self._regexes(opts["include_var"]),
                                  exclude=self._regexes(opts["exclude_var"]),
                                  workers=opts["workers_n"],
                                  state=state, render=opts["render_var"],
                                  should_stop=self.stop_event.is_set, pause_event=self.pause_event,
                                  include_html=opts["save_html"])
                crawler.page_sink = receive
                try:
                    if opts["sitemap_var"]:
                        results = crawler.crawl_sitemap(url)
                    else:
                        results = crawler.crawl(url)
                finally:
                    crawl_errors = list(getattr(crawler, "errors", []))
                    if state:
                        state.close()
            else:
                fr = fetcher.fetch(url)
                if fr.status >= 400:
                    raise FetchError(url, fr.status, f"HTTP {fr.status}")
                try:
                    pm.emit("after_response", fr.final_url, fr)
                except SkipPage:
                    results = []
                else:
                    page = extract_page(fr, include_html=opts["save_html"])
                    page = maybe_render(page, page["final_url"], opts["render_var"],
                                        cookies=_browser_cookies(fetcher))
                    pm.emit("extract", page["final_url"], page, fr.text)
                    pm.emit("on_result", page["final_url"], page)
                    receive(page)
                    results = [page]
            if results:
                out = self._default_out(url)
                if opts["download_imgs"] and not self.stop_event.is_set():
                    download_images(results, fetcher, out)
                if not self.stop_event.is_set() and (opts["download_media"] or opts["download_files"]
                                                     or opts["download_any"]):
                    if opts["download_any"]:
                        kinds, any_file = None, True
                    else:
                        kinds = [k for k, on in
                                 (("video", opts["download_media"]),
                                  ("audio", opts["download_media"]),
                                  ("file", opts["download_files"])) if on]
                        any_file = False
                    done["media"] = download_pages_media(
                        results, fetcher, out, limit=50,
                        track=TRACK_MAP.get(opts["track_var"], "both"),
                        quality=QUALITY_MAP.get(opts["quality_var"], "best"),
                        progress=self._prog_cb, kinds=kinds or None,
                        any_file=any_file)
        except FetchCancelled:
            pass
        except FetchError as e:
            done["err"] = f"抓取失败：{e}"
            crawl_errors.append((url, str(e)))
        except Exception as e:
            done["err"] = f"出错：{type(e).__name__}: {e}"
            crawl_errors.append((url, done["err"]))
        finally:
            # 抓取结束后释放本次 HTTP 会话；后台不访问任何 Tk 对象。
            sessions = getattr(crawler, "fetchers", []) if crawler else ([fetcher] if fetcher else [])
            for client in sessions:
                try:
                    client.session.close()
                except Exception:
                    pass
        results = results or received
        done["stopped"] = self.stop_event.is_set()
        done.update(results=results, count=len(results), errors=crawl_errors)
        # 即使停止、全部失败或附件下载出错，也保留已采集页面和失败清单。
        if results or crawl_errors:
            try:
                out = out or self._default_out(url)
                if results:
                    export(results, out, opts["fmt_var"], opts["save_html"],
                           fields=self._regexes(opts["fields_var"]), errors=crawl_errors)
                else:
                    export_failed(crawl_errors, out)
                done["out"] = str(out)
                done["ok"] = bool(results) and not done["err"]
            except Exception as e:
                done["err"] = f"保存结果失败：{type(e).__name__}: {e}"
        done["partial"] = bool(results) and bool(crawl_errors or done["stopped"] or done["err"])
        done["duration"] = round(time.monotonic() - t0, 1)
        return done

    def _default_out(self, url):
        host = re.sub(r"[^\w.-]+", "_", urlsplit(url).netloc) or "site"
        ts = datetime.now().strftime("%Y%m%d_%H%M%S")
        return app_root() / "output" / f"{host}_{ts}"

    def open_output(self):
        if self.last_out and Path(self.last_out).exists():
            os.startfile(self.last_out)  # noqa: S606

    def _make_report(self):
        if not self.current_results:
            messagebox.showinfo("没有结果", "先去抓一次再来生成报告。", parent=self)
            return
        out = self.last_out or self._default_out(self.current_results[0].get("url", "report"))
        p = export(self.current_results, out, "report")
        self.last_out = str(Path(p).parent)
        self.btn_open_out.configure(state="normal")
        os.startfile(str(p))  # noqa: S606

    # ================= 结果页逻辑 =================
    def _render_results(self):
        """按搜索词过滤后重绘结果表。"""
        q = (self.res_search_var.get() or "").strip().lower()
        for i in self.res_tree.get_children():
            self.res_tree.delete(i)
        for i, p in enumerate(self.current_results, 1):
            title = p.get("title") or ""
            url = p.get("final_url") or p.get("url") or ""
            if q and q not in title.lower() and q not in url.lower():
                continue
            self.res_tree.insert("", "end", iid=str(i), values=(
                i, title[:40], p.get("status"), len(p.get("text") or ""),
                len(p.get("links") or []), url))

    def _filtered_results(self):
        q = (self.res_search_var.get() or "").strip().lower()
        if not q:
            return list(self.current_results)
        return [p for p in self.current_results
                if q in (p.get("title") or "").lower()
                or q in (p.get("final_url") or p.get("url") or "").lower()]

    def _copy_links(self):
        rows = self._filtered_results()
        if not rows:
            messagebox.showinfo("没有结果", "先抓一次再来复制。", parent=self)
            return
        urls = "\n".join((p.get("final_url") or p.get("url") or "") for p in rows)
        self.clipboard_clear()
        self.clipboard_append(urls)
        self.status_var.set(f"已复制 {len(rows)} 条链接到剪贴板")

    def _export_preview(self):
        rows = self._filtered_results()
        if not rows:
            messagebox.showinfo("没有结果", "先抓一次再来导出。", parent=self)
            return
        out = Path(self.last_out) if self.last_out else self._default_out(
            rows[0].get("url", "preview"))
        export(rows, out / "preview", "csv")
        self.last_out = str(out)
        self.btn_open_out.configure(state="normal")
        self.status_var.set(f"已导出预览 CSV（{len(rows)} 行）到 {out / 'preview'}")

    def _clear_results(self):
        self.current_results = []
        self.res_search_var.set("")
        self._render_results()
        self.res_status.configure(text="已清空预览")

    def _show_result_detail(self, _event=None):
        sel = self.res_tree.selection()
        if not sel:
            return
        idx = int(sel[0]) - 1
        if not (0 <= idx < len(self.current_results)):
            return
        page = self.current_results[idx]
        win = ctk.CTkToplevel(self)
        win.title(f"页面预览：{(page.get('title') or '')[:60]}")
        win.geometry("860x580")
        txt = ctk.CTkTextbox(win, font=ctk.CTkFont("Microsoft YaHei UI", size=13),
                             wrap="word")
        txt.pack(fill="both", expand=True, padx=8, pady=8)
        body = page.get("markdown") or page.get("text") or "(无正文)"
        media = (page.get("media") or {}).get("items") or []
        media_txt = ""
        if media:
            lines = [f"\n{'-'*60}\n媒体（{len(media)}，下载后保存在输出目录 media/）："]
            lines += [f"  [{it.get('fmt')}] {it['url']}" for it in media]
            media_txt = "\n".join(lines)
        txt.insert("1.0", f"标题：{page.get('title')}\n地址：{page.get('final_url')}\n"
                          f"发布时间：{page.get('publish_time') or '(未识别)'}\n"
                          f"{'-'*60}\n{body[:8000]}{media_txt}")
        txt.configure(state="disabled")

    # ================= 任务队列逻辑 =================
    def _queue_add(self):
        urls = [u.strip() for u in self.queue_text.get("1.0", "end").splitlines()
                if re.match(r"^https?://", u.strip())]
        if not urls:
            messagebox.showinfo("没有可用网址", "先在文本框里粘贴网址（每行一个）。", parent=self)
            return
        for u in urls:
            if not any(t["url"] == u for t in self.queue_tasks):
                self.queue_tasks.append({"url": u, "status": "等待", "out": ""})
        self._queue_redraw()

    def _queue_redraw(self):
        for i in self.q_tree.get_children():
            self.q_tree.delete(i)
        for i, t in enumerate(self.queue_tasks, 1):
            self.q_tree.insert("", "end", iid=str(i),
                               values=(i, t["url"], t["status"],
                                       t.get("pages", ""), t["out"]))
        self._rebuild_task_bars()

    def _rebuild_task_bars(self):
        """任务页每条任务一行独立进度条；历史状态直接映射成进度。"""
        if not getattr(self, "q_prog_frame", None):
            return
        for child in self.q_prog_frame.winfo_children():
            child.destroy()
        self._q_rows = {}
        for i, t in enumerate(self.queue_tasks):
            row = ctk.CTkFrame(self.q_prog_frame, fg_color="transparent")
            row.pack(fill="x", padx=6, pady=2)
            status = t.get("status", "等待")
            ctk.CTkLabel(row, text=f"{i + 1}. {t['url'][:58]}", anchor="w",
                         font=ctk.CTkFont("Microsoft YaHei UI", 11), width=400).pack(side="left")
            color = {"完成": "#2e8b57", "部分完成": "#c47f17", "失败": "#c0392b",
                     "已停止": "gray"}.get(status)
            pct = ctk.CTkLabel(row, text=status, width=104,
                               font=ctk.CTkFont("Microsoft YaHei UI", 11),
                               text_color=color or "gray")
            pct.pack(side="left", padx=8)
            bar = ctk.CTkProgressBar(row, height=9)
            bar.pack(side="left", fill="x", expand=True)
            bar.set(1.0 if status == "完成" else 0.0)
            self._q_rows[i] = {"bar": bar, "pct": pct}

    def _queue_start(self):
        if self._job_active():
            messagebox.showwarning("正在运行", "已有任务正在执行，请先停止。", parent=self)
            return
        if not self.queue_tasks:
            messagebox.showinfo("队列为空", "先加入网址再开始。", parent=self)
            return
        if all(t.get("status") in ("完成", "部分完成") for t in self.queue_tasks):
            messagebox.showinfo("队列已完成", "现有任务已经完成，可添加新网址或重试失败项。", parent=self)
            return
        try:
            self._capture_options()
        except ValueError as exc:
            messagebox.showwarning("请检查输入", str(exc), parent=self)
            return
        self.stop_event.clear()
        self.pause_event.clear()
        self.current_results = []
        self.failed_urls = []
        self.last_out = None
        self._render_results()
        self.btn_start.configure(state="disabled")
        self.btn_stop.configure(state="normal")
        self.btn_open_out.configure(state="disabled")
        self.progress.set(0)
        self._queue_pending = True
        self.qworker = threading.Thread(target=self._queue_work, daemon=True)
        self.qworker.start()

    def _queue_stop(self):
        self.stop_event.set()
        self.pause_event.clear()
        self.status_var.set("队列停止中…（当前页抓完即停）")

    def _queue_clear(self):
        if getattr(self, "_queue_pending", False) or (self.qworker and self.qworker.is_alive()):
            messagebox.showwarning("队列运行中", "请先停止队列再清空。", parent=self)
            return
        self.queue_tasks = []
        self._queue_redraw()

    def _queue_work(self):
        try:
            for i, t in enumerate(self.queue_tasks):
                if t.get("status") in ("完成", "部分完成"):
                    continue
                if self.stop_event.is_set():
                    break  # 尚未执行的任务保持等待，下次继续队列即可。
                t.update(status="抓取中", pages=0)
                self.log_q.put((QROW, (i, dict(t))))
                self._q_active = i
                done = self._execute(t["url"])
                if not done["ok"] and not done["count"] and not self.stop_event.is_set():
                    t["status"] = "失败，自动重试…"
                    self.log_q.put((QROW, (i, dict(t))))
                    done = self._execute(t["url"])
                self._q_active = None
                t["status"] = ("已停止" if done.get("stopped") else
                               "部分完成" if done.get("partial") else
                               "完成" if done["ok"] else "失败")
                t["pages"] = done["count"]
                t["out"] = done.get("out") or ""
                self.log_q.put((QRESULT, done))
                self.log_q.put((QROW, (i, dict(t))))
        except Exception as exc:
            self.log_q.put(f"队列执行出错：{type(exc).__name__}: {exc}")
        finally:
            self._q_active = None
            self.log_q.put((QDONE, {"stopped": self.stop_event.is_set()}))

    def _queue_import(self):
        path = filedialog.askopenfilename(title="导入网址列表（每行一个）",
                                          filetypes=[("文本", "*.txt *.csv"),
                                                     ("所有文件", "*.*")], parent=self)
        if not path:
            return
        added = 0
        try:
            for line in Path(path).read_text("utf-8", errors="replace").splitlines():
                u = line.split("\t")[0].strip()
                if re.match(r"^https?://", u) and not any(t["url"] == u for t in self.queue_tasks):
                    self.queue_tasks.append({"url": u, "status": "等待", "out": ""})
                    added += 1
        except Exception as e:
            messagebox.showerror("导入失败", str(e), parent=self)
            return
        self._queue_redraw()
        self.log_q.put(f"已从文件导入 {added} 个网址")

    def _queue_retry_failed(self):
        if self._job_active():
            messagebox.showwarning("任务运行中", "请等当前任务结束后再重试失败项。", parent=self)
            return
        if not self.failed_urls:
            messagebox.showinfo("没有失败项", "最近一次队列没有失败任务。", parent=self)
            return
        for u in self.failed_urls:
            for task in self.queue_tasks:
                if task["url"] == u:
                    task["status"] = "等待"
            if not any(t["url"] == u for t in self.queue_tasks):
                self.queue_tasks.append({"url": u, "status": "等待", "out": ""})
        n = len(self.failed_urls)
        self.failed_urls = []
        self._queue_redraw()
        self.log_q.put(f"已把 {n} 个失败任务重新加入队列")

    # ================= 定时逻辑 =================
    def _refresh_schedule(self):
        if "定时" not in self.pages:
            return
        for i in self.s_tree.get_children():
            self.s_tree.delete(i)
        for t in self.sched.tasks:
            nxt = time.strftime("%m-%d %H:%M", time.localtime(t.get("next_ts", 0)))
            self.s_tree.insert("", "end", iid=t.get("url"),
                               values=(t.get("url"), t.get("interval_min"),
                                       nxt, "启用" if t.get("enabled") else "停用"))

    def _sched_add(self):
        url = simpledialog.askstring("添加定时任务", "网址：", parent=self)
        if not url or not re.match(r"^https?://", url.strip()):
            return
        interval = simpledialog.askstring("添加定时任务", "间隔多少分钟抓一次？", parent=self)
        try:
            interval = max(1, int(interval or "0"))
        except ValueError:
            return
        self.sched.add(url.strip(), interval)
        self._refresh_schedule()

    def _sched_selected(self):
        sel = self.s_tree.selection()
        if not sel:
            messagebox.showinfo("未选择", "请先选中一条定时任务。", parent=self)
            return None
        return sel[0]

    def _sched_remove(self):
        url = self._sched_selected()
        if url:
            self.sched.remove(url)
            self._refresh_schedule()

    def _sched_toggle(self, enabled):
        url = self._sched_selected()
        if url:
            self.sched.set_enabled(url, enabled)
            self._refresh_schedule()

    def _sched_run_now(self):
        url = self._sched_selected()
        if url and not self._job_active():
            started = self.start_run(url)
            if started is not False:
                self.sched.mark_run(url)
                self._refresh_schedule()

    def _sched_tick(self):
        try:
            if not self._job_active():
                for t in self.sched.due():
                    started = self.start_run(t["url"])
                    if started is not False and self._job_active():
                        self.sched.mark_run(t["url"])
                        self.log_q.put(f"[定时] 到点自动抓取：{t['url']}")
                    break
            self._refresh_schedule()
        except Exception as e:
            logging.getLogger("uniscraper").warning(f"定时任务检查出错：{e}")
        finally:
            self.after(30000, self._sched_tick)

    # ================= 插件逻辑 =================
    def _refresh_plugins(self):
        self.pm.discover()
        for i in self.tree.get_children():
            self.tree.delete(i)
        for pl in self.pm.plugins.values():
            self.tree.insert("", "end", iid=pl.name, values=(
                pl.name, pl.version, "启用" if pl.enabled else "停用",
                ",".join(self.pm.hooks_of(pl)) or "无", pl.description or ""))

    def _selected_plugin(self):
        sel = self.tree.selection()
        if not sel:
            messagebox.showinfo("未选择", "请先在列表里选中一个插件。", parent=self)
            return None
        return sel[0]

    def _plugin_set_enabled(self, enabled):
        name = self._selected_plugin()
        if not name:
            return
        try:
            self.pm.set_enabled(name, enabled)
        except PluginError as e:
            messagebox.showerror("操作失败", str(e), parent=self)
        self._refresh_plugins()

    def _plugin_delete(self):
        name = self._selected_plugin()
        if not name:
            return
        if not messagebox.askyesno("删除插件", f"确定删除插件 {name} 吗？", parent=self):
            return
        try:
            self.pm.remove(name)
        except PluginError as e:
            messagebox.showerror("删除失败", str(e), parent=self)
        self._refresh_plugins()

    def _plugin_new(self):
        name = simpledialog.askstring("新建插件", "插件名（字母/数字/下划线/中划线）：", parent=self)
        if not name:
            return
        try:
            p = self.pm.new(name)
        except PluginError as e:
            messagebox.showerror("创建失败", str(e), parent=self)
            return
        self._refresh_plugins()
        os.startfile(str(self.pm.dir))  # noqa: S606
        self.log_q.put(f"已创建插件模板：{p}")

    def _plugin_install_file(self):
        path = filedialog.askopenfilename(
            title="选择插件文件（.py / .zip）",
            filetypes=[("插件文件", "*.py *.zip"), ("所有文件", "*.*")], parent=self)
        if not path:
            return
        self._install_async(path)

    def _plugin_install_url(self):
        src = simpledialog.askstring(
            "安装插件", "插件来源 URL（.py / .zip / git 仓库链接）：", parent=self)
        if not src:
            return
        self._install_async(src.strip())

    def _install_async(self, src):
        self.status_var.set("安装插件中…")

        def task():
            try:
                found = self.pm.install(src)
                self.log_q.put(f"已安装插件：{', '.join(pl.name for pl in found)}")
                self.log_q.put((REFRESH, None))
            except Exception as e:
                self.log_q.put(f"安装失败：{e}")
            finally:
                self.log_q.put((REFRESH, "status"))
        threading.Thread(target=task, daemon=True).start()

    # ================= 市场逻辑 =================
    def _market_refresh(self):
        if "市场" not in self.pages:
            return
        src = self.market_var.get().strip()
        try:
            label, entries = load_index(src)
        except Exception as e:
            messagebox.showerror("市场读取失败", str(e), parent=self)
            return
        self._market_entries = entries
        for i in self.m_tree.get_children():
            self.m_tree.delete(i)
        for i, it in enumerate(entries, 1):
            self.m_tree.insert("", "end", iid=str(i),
                               values=(it["name"], it["version"], it["description"], it["url"]))

    def _market_install(self):
        sel = self.m_tree.selection()
        if not sel:
            messagebox.showinfo("未选择", "请先选中一个插件。", parent=self)
            return
        entry = self._market_entries[int(sel[0]) - 1]
        self.status_var.set(f"安装 {entry['name']} 中…")

        def task():
            try:
                found = self.pm.install(entry["url"])
                self.log_q.put(f"市场安装成功：{', '.join(pl.name for pl in found)}")
            except Exception as e:
                self.log_q.put(f"市场安装失败：{e}")
            finally:
                self.log_q.put((REFRESH, "status"))
        threading.Thread(target=task, daemon=True).start()

    # ================= 历史逻辑 =================
    def _fmt_dur(self, d):
        try:
            d = float(d or 0)
        except (TypeError, ValueError):
            return ""
        if d <= 0:
            return ""
        return f"{d:.0f}秒" if d < 90 else f"{d / 60:.1f}分"

    def _refresh_history(self):
        if "历史" not in self.pages:
            return
        for i in self.hist_tree.get_children():
            self.hist_tree.delete(i)
        for row in self.history.list():
            ts, mode, url, pages, ok, out, dur = (list(row) + [""])[:7]
            self.hist_tree.insert("", "end", values=(
                ts, mode, url, pages, "成功" if ok else "失败",
                self._fmt_dur(dur), out))

    def _history_selected(self):
        sel = self.hist_tree.selection()
        if not sel:
            messagebox.showinfo("未选择", "请先在列表里选中一条历史。", parent=self)
            return None
        return self.hist_tree.item(sel[0], "values")

    def _history_rerun(self):
        row = self._history_selected()
        if not row:
            return
        self.url_var.set(row[2])
        self.show("抓取")

    def _history_open(self):
        row = self._history_selected()
        if not row:
            return
        out = row[6]
        if out and Path(out).exists():
            os.startfile(out)  # noqa: S606
        else:
            messagebox.showinfo("目录不存在", f"输出目录已不存在：\n{out}", parent=self)

    def _history_clear(self):
        if messagebox.askyesno("清空历史", "确定清空全部抓取历史吗？", parent=self):
            self.history.clear()
            self._refresh_history()
            self._refresh_stats()

    # ================= 日志/事件循环 =================
    def _append_log(self, line):
        self.log_box.configure(state="normal")
        self.log_box.insert("end", str(line) + "\n")
        if int(self.log_box.index("end-1c").split(".")[0]) > 4000:
            self.log_box.delete("1.0", "800.0")
        self.log_box.see("end")
        self.log_box.configure(state="disabled")

    def _drain(self):
        try:
            for _ in range(250):
                item = self.log_q.get_nowait()
                try:
                    if isinstance(item, tuple) and len(item) == 2:
                        self._handle_event(*item)
                    else:
                        self._append_log(item)
                except Exception as exc:
                    self._append_log(f"界面更新未完成：{type(exc).__name__}: {exc}")
        except queue.Empty:
            pass
        self.after(120, self._drain)

    def _handle_event(self, tag, payload):
        """子类扩展事件时在这里分派，始终保留队列原始顺序。"""
        if tag == DONE:
            self._on_done(payload)
        elif tag == SYNC:
            kind, ok, result = payload
            if kind == "sync":
                self._schedule_sync_error = "" if ok else str(result)
                logging.getLogger(__name__).info("课表自动/手动拉取%s：%s", "成功" if ok else "失败", result)
                self.sync_status.set("小y 同步 · " + ("✓ " if ok else "✗ ") + str(result))
                self._append_log(f"小y同步：{result}")
                if ok:
                    self._refresh_plan()
            elif kind == "test":
                self.sync_status.set("小y 同步 · " + ("✓ " if ok else "✗ ") + str(result))
            elif kind == "materials":
                if ok:
                    self._render_materials()
                    self.sync_status.set(f"小y 同步 · 资料收藏已拉取（{len(result)} 条）")
                else:
                    self.sync_status.set("小y 同步 · 拉取资料失败：" + str(result))
            elif kind == "devices":
                if ok:
                    items = result
                    if items:
                        lines = "；".join(
                            f"{d.get('deviceName', '?')}({d.get('deviceId', '?')}) "
                            f"{str(d.get('lastSeen', ''))[:16].replace('T', ' ')}" for d in items)
                        self.sync_status.set(f"小y 同步 · 已登记 {len(items)} 台设备：{lines}")
                    else:
                        self.sync_status.set("小y 同步 · 小y还没有记录任何设备（各端完成一次同步后出现）")
                else:
                    self.sync_status.set("小y 同步 · 读取设备失败：" + str(result))
            elif kind == "todos":
                schedule_error = getattr(self, "_schedule_sync_error", "")
                prefix = f"课表失败：{schedule_error}；" if schedule_error else ""
                self.sync_status.set("小y 同步 · " + prefix + ("✓ " if ok else "✗ ") + str(result))
                if ok:
                    self._render_todos()
                self._append_log(f"小y待办同步：{result}")
        elif tag == QHISTORY:
            self.history.add(*payload[0], duration=payload[1])
        elif tag == QRESULT:
            self._record_completion(payload)
            existing = {id(page) for page in self.current_results}
            self.current_results.extend(page for page in payload.get("results", [])
                                        if id(page) not in existing)
            self._render_results()
            if payload.get("err"):
                self._append_log(payload["err"])
        elif tag == AUTH:
            finished, text = payload
            self.login_status.set(text)
            self._append_log(text)
            if finished:
                self.login_button.configure(state="normal")
                self.login_finish.configure(state="disabled")
                self._refresh_login_status()
        elif tag == REFRESH:
            self._refresh_plugins()
            if payload == "status" and not self._job_active():
                self.status_var.set("就绪")
        elif tag == PAGE:
            self.current_results.append(payload)
            self._render_results()
        elif tag == QROW:
            i, task = payload
            try:
                self.q_tree.item(str(i + 1), values=(i + 1, task["url"], task["status"],
                                                    task.get("pages", ""), task["out"]))
            except tk.TclError:
                pass
            row = getattr(self, "_q_rows", {}).get(i)
            if row:
                status = task.get("status", "等待")
                pages = task.get("pages", "")
                text = f"抓取中 · {pages} 页" if status == "抓取中" and isinstance(pages, int) else status
                color = {"完成": "#2e8b57", "部分完成": "#c47f17", "失败": "#c0392b",
                         "已停止": "gray"}.get(status)
                row["pct"].configure(text=text, text_color=color or "gray")
                row["bar"].set(1.0 if status == "完成" else 0.0)
        elif tag == QPROG:
            i, frac = payload
            row = getattr(self, "_q_rows", {}).get(i)
            if row:
                frac = max(0.0, min(1.0, float(frac)))
                row["bar"].set(frac)
                row["pct"].configure(text=f"抓取中 {int(frac * 100)}%")
        elif tag == QDONE:
            self._queue_pending = False
            stopped = bool((payload or {}).get("stopped"))
            label = "队列已停止" if stopped else "队列执行完毕"
            remaining = sum(t.get("status") == "等待" for t in self.queue_tasks)
            summary = f"{label} · 共 {len(self.current_results)} 页 · 失败网址 {len(self.failed_urls)} 个"
            if remaining:
                summary += f" · 待执行 {remaining} 个"
            self.status_var.set(summary)
            self.res_status.configure(text=summary)
            self.btn_start.configure(state="normal")
            self.btn_stop.configure(state="disabled")
            self.progress.stop()
            self.progress.configure(mode="determinate")
            self.progress.set(0 if stopped else 1)
            self.pause_event.clear()
            self._refresh_history()
            self._refresh_stats()
            self._notify(label, summary)
        elif tag == "__DIAG__":
            self.diag_box.configure(state="normal")
            self.diag_box.delete("1.0", "end")
            self.diag_box.insert("end", "\n".join(payload) + "\n")
            self.diag_box.configure(state="disabled")
        elif tag == "__ARCHIVE__":
            ok, msg = payload
            self._render_materials()
            self._append_log(("✅ " if ok else "⚠️ ") + msg)
        elif tag == PROG:
            if payload is None:
                self.progress.configure(mode="indeterminate")
                self.progress.start()
            else:
                self.progress.stop()
                self.progress.configure(mode="determinate")
                self.progress.set(max(0.0, min(1.0, float(payload))))
        else:
            self._append_log(f"未识别的后台消息：{tag}")

    def _record_completion(self, done):
        self.history.add(done["mode"], done["url"], done["count"],
                         done["ok"] and not done.get("stopped") and not done.get("errors"),
                         done.get("out") or "", duration=done.get("duration", 0))
        if done.get("out"):
            self.last_out = done["out"]
            self.btn_open_out.configure(state="normal")
        failed = [url for url, _reason in done.get("errors", [])]
        if not done["ok"] and not done.get("stopped") and not failed:
            failed.append(done["url"])
        self.failed_urls = list(dict.fromkeys(self.failed_urls + failed))

    def _notify(self, title, msg):
        """Windows 系统通知（可在设置页关闭；通知失败静默）。"""
        if not self.settings.get("notify", True):
            return
        try:
            from winotify import Notification
            Notification(app_id="UniScraper", title=title, msg=msg).show()
        except Exception:
            pass

    def _url_history_menu(self):
        urls = []
        for row in self.history.list(200):
            u = row[2]
            if u not in urls:
                urls.append(u)
            if len(urls) >= 8:
                break
        if not urls:
            messagebox.showinfo("还没有历史", "先抓几次，最近用过的网址会出现在这里。", parent=self)
            return
        menu = tk.Menu(self, tearoff=0, font=("Microsoft YaHei UI", 10))
        for u in urls:
            menu.add_command(label=u[:70], command=lambda uu=u: self.url_var.set(uu))
        if getattr(self, "_web_controller", False):
            menu.tk_popup(*self.winfo_pointerxy())
        else:
            menu.tk_popup(self.btn_urlhist.winfo_rootx(),
                          self.btn_urlhist.winfo_rooty() + self.btn_urlhist.winfo_height())

    def _on_done(self, done):
        self._run_pending = False
        self.pause_event.clear()
        self.btn_start.configure(state="normal")
        self.btn_stop.configure(state="disabled")
        try:
            self.progress.stop()
            self.progress.set(0)
        except Exception:
            pass
        self._record_completion(done)
        self.current_results = list(done.get("results", self.current_results))
        self._render_results()
        self._refresh_history()
        self._refresh_stats()
        if done.get("stopped"):
            text = f"已停止，保留 {done['count']} 页已采集内容"
            self.status_var.set(text)
            self.res_status.configure(text=text)
            self._append_log(text)
            if done.get("err"):
                self._append_log(done["err"])
        elif done["err"]:
            self.status_var.set("失败")
            self.res_status.configure(text="失败")
            self._append_log(done["err"])
            self._notify("抓取失败", done["err"][:140])
            messagebox.showerror("抓取出错", done["err"], parent=self)
        elif done["ok"]:
            self.last_out = done["out"]
            self.btn_open_out.configure(state="normal")
            media_note = f"，媒体 {done.get('media', 0)} 个" if done.get("media") else ""
            label = "部分完成" if done.get("errors") else "完成"
            self.status_var.set(f"{label}：抓取 {done['count']} 页{media_note}")
            self.res_status.configure(text=f"共 {done['count']} 页{media_note}，输出：{done['out']}")
            self._append_log(f"完成：共 {done['count']} 页{media_note}，输出目录：{done['out']}")
            if done.get("errors"):
                self._append_log(f"⚠ 失败 {len(done['errors'])} 项，清单：{Path(done['out']) / 'failed.txt'}（任务页可一键重试）")
            self._notify(f"抓取{label}", f"共 {done['count']} 页{media_note}")
        else:
            self.status_var.set("完成：没有抓到页面")
            self.res_status.configure(text="没有抓到页面")
            self._append_log("没有抓到任何页面（检查网址/网络/过滤条件，或看看\"绕过系统代理\"选项）")
            if done.get("errors"):
                self._append_log(f"失败 {len(done['errors'])} 项；可在任务页重试失败网址。清单：{done.get('out')}")

    def _save_session(self):
        """退出前保存会话：当前网址 + 队列，下次启动恢复。"""
        try:
            data = {"url": self.url_var.get(),
                    "queue": [t["url"] for t in self.queue_tasks]}
            p = app_root() / "data" / "session.json"
            p.parent.mkdir(parents=True, exist_ok=True)
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), "utf-8")
        except Exception:
            pass

    def _restore_session(self):
        try:
            p = app_root() / "data" / "session.json"
            data = json.loads(p.read_text("utf-8"))
            if data.get("url"):
                self.url_var.set(str(data["url"]))
            for u in data.get("queue") or []:
                u = str(u)
                if re.match(r"^https?://", u) and not any(
                        t["url"] == u for t in self.queue_tasks):
                    self.queue_tasks.append({"url": u, "status": "等待", "out": ""})
            if self.queue_tasks:
                self._queue_redraw()
                self.log_q.put(f"已恢复上次会话：队列 {len(self.queue_tasks)} 个任务待执行")
        except Exception:
            pass

    def _on_close(self):
        self.login_stop.set()
        self._save_session()
        if (self.worker and self.worker.is_alive()) or (self.qworker and self.qworker.is_alive()):
            if not messagebox.askyesno("退出", "任务还在运行，确定退出吗？（任务将被中断）", parent=self):
                return
            self.stop_event.set()
        self.destroy()

    # ================= 新手引导 =================
    def _show_onboarding(self):
        win = ctk.CTkToplevel(self)
        win.title("新手引导")
        win.geometry("680x500")
        win.attributes("-topmost", True)
        steps = [
            ("🕷 欢迎使用 UniScraper",
             "这是一个\"开箱即用\"的万能爬虫：\n\n"
             "• 网页正文/标题/图片/表格 —— 自动识别提取\n"
             "• 视频、音频 —— 自动从页面里找出来，还能分开下画面和声音\n"
             "• 整站多页、翻页、定时、批量 —— 都是小开关，不用写代码\n\n"
             "下面用 3 步带你抓下第一个网页。"),
            ("① 输入网址，点\"开始抓取\"",
             "默认已经填好一个练习网站（books.toscrape.com，专门给爬虫练手的）。\n\n"
             "点右下角的大按钮\"开始抓取\"，日志会实时滚动，\n"
             "抓完自动跳到\"结果\"页：每页一行，双击能看正文。\n\n"
             "输出都是普通文件：Markdown / Excel / JSON / HTML 报告，\n"
             "在\"结果\"页点\"打开输出目录\"就能看到。"),
            ("② 想下视频、图片？",
             "抓取页勾上\"下载图片\"和\"下载视频/音频\"再点开始即可。\n\n"
             "• 轨道：完整 / 只要画面 / 只要声音 —— 想要背景音乐就选\"仅声音\"\n"
             "• 清晰度：默认最高画质\n"
             "• mp4、m3u8 直至 B 站式音画分离流都能自动处理（需要电脑上有 ffmpeg）\n\n"
             "下载进度会显示在抓取页底部的进度条上。"),
            ("③ 进阶一点点",
             "• \"任务\"页：一次贴多个网址排队抓\n"
             "• \"定时\"页：每小时自动盯一次目标页面\n"
             "• \"市场\"页：一键装插件，扩展字段抽取\n"
             "• 鼠标停在任意选项上都有说明；\"教程\"页有完整文档\n\n"
             "准备好了吗？点\"完成\"开始吧！"),
        ]
        holder = ctk.CTkFrame(win, fg_color="transparent")
        holder.pack(fill="both", expand=True, padx=24, pady=20)
        cur = {"i": 0}
        frames = []
        for i, (title, body) in enumerate(steps):
            fr = ctk.CTkFrame(holder, fg_color="transparent")
            ctk.CTkLabel(fr, text=f"第 {i+1}/{len(steps)} 步", font=self.font_s,
                         text_color="gray").pack(anchor="w")
            ctk.CTkLabel(fr, text=title, font=self.font_h, anchor="w",
                         justify="left").pack(fill="x", pady=(4, 14))
            ctk.CTkLabel(fr, text=body, font=self.font, justify="left",
                         wraplength=600).pack(fill="x")
            if i == 1:
                ctk.CTkButton(fr, text="🎯 帮我填入示例网址并开始",
                              command=lambda: (self.url_var.set("https://books.toscrape.com/"),
                                               self.show("抓取"), win.destroy(),
                                               self._mark_onboarded())).pack(pady=16)
            frames.append(fr)
        step_var = tk.StringVar(value=f"第 1/{len(steps)} 步")

        def render():
            for fr in frames:
                fr.pack_forget()
            frames[cur["i"]].pack(fill="both", expand=True)
            step_var.set(f"第 {cur['i']+1}/{len(steps)} 步")
            btn_prev.configure(state="normal" if cur["i"] else "disabled")
            btn_next.configure(text="下一步 →" if cur["i"] < len(steps) - 1 else "完成 ✓")
        btn_bar = ctk.CTkFrame(win, fg_color="transparent")
        btn_bar.pack(fill="x", padx=24, pady=(0, 18))
        btn_prev = ctk.CTkButton(btn_bar, text="← 上一步", width=100,
                                 fg_color=("gray70", "gray35"),
                                 command=lambda: (cur.__setitem__("i", max(0, cur["i"] - 1)), render()))
        btn_prev.pack(side="left")
        btn_skip = ctk.CTkButton(btn_bar, text="跳过引导", width=90,
                                 fg_color="transparent", border_width=1,
                                 command=lambda: (win.destroy(), self._mark_onboarded()))
        btn_skip.pack(side="right")

        def nxt():
            if cur["i"] < len(steps) - 1:
                cur["i"] += 1
                render()
            else:
                win.destroy()
                self._mark_onboarded()
                self.show("抓取")
        btn_next = ctk.CTkButton(btn_bar, text="下一步 →", width=110,
                                 font=self.font_b, command=nxt)
        btn_next.pack(side="right")
        ctk.CTkLabel(btn_bar, textvariable=step_var, font=self.font_s,
                     text_color="gray").pack(side="right", padx=12)
        render()

    def _mark_onboarded(self):
        self.settings["onboarded"] = True
        self._save_settings()


def ttk_label_pair(parent, text, padx):
    ctk.CTkLabel(parent, text=text).pack(side="left", padx=(padx, 4))




def main(startup_page=None):
    if sys.platform == "win32":
        from .web_studio import run
        return run(startup_page)
    from .studio import StudioApp
    app = StudioApp(startup_page=startup_page)
    app.mainloop()
    return 0


if __name__ == "__main__":
    sys.exit(main())
