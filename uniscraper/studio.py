"""大肥鱼采集工作台：桌面界面和任务、资料库交互。"""
import csv
import io
import json
import os
import re
import subprocess
import sys
import threading
import time
import tkinter as tk
import webbrowser
from datetime import datetime
from pathlib import Path
from tkinter import filedialog, messagebox, simpledialog, ttk
from urllib.parse import urlsplit

import customtkinter as ctk
from .window_preview import complete_page
from PIL import Image

from .gui import App, app_root, resource_path, APP_VERSION, AUTH, PAGE
from .core import plan as plan_store
from .core.output import export, page_to_md
from .core import pet_status
from .core.stats import from_history
from .core.login import list_saved_logins, saved_session_state, session_status
from .core.workspace import (WorkspaceStore, SnapshotStore, normalize_url, parse_urls,
                             filter_results, deduplicate_results, summarize_results, validate_pages)

BG = ("#F5F7FC", "#121827")
CARD = ("#FFFFFF", "#192332")
TEXT = ("#19283D", "#E9EEF5")
MUTED = ("#778399", "#94A3B8")
LINE = ("#E7EBF0", "#2B394C")
ACCENT = "#607BCC"
SOFT = ("#EBEFFF", "#293453")
NAVY = "#17243E"
FILTERS = {"全部内容": "all", "含正文": "text", "含图片": "images",
           "含影音": "media", "含文件": "files", "含表格": "tables"}
PAGE_SIZE = 500  # 结果资料库每页最多显示的页面数（大列表分页浏览）
FORMATS = {"全部格式": "all", "阅读报告 HTML": "report", "Markdown 笔记": "md",
           "Excel 表格": "xlsx", "CSV 表格": "csv", "JSON 数据": "json",
           "JSONL 数据流": "jsonl", "ZIP 资料包": "zip"}


class StudioApp(App):
    NAV = [("课程", "◉"), ("收集箱", "✎"), ("工作台", "◈"), ("抓取", "＋"), ("结果", "▦"), ("收藏", "☆"),
           ("任务", "≡"), ("定时", "◷"), ("变化", "⇄"), ("历史", "↶"),
           ("统计", "▥"), ("插件", "◇"), ("市场", "⊞"),
           ("教程", "?"), ("设置", "⚙")]
    PET_TICK_MS = 2000  # 设置页前台时刷新桌宠卡片的间隔

    def __init__(self, startup_page=None):
        self.workspace = WorkspaceStore(app_root() / "data" / "workspace.json")
        self.changes = []
        self._started_at = None
        self._active_page = None
        self._pet_tick_job = None
        self._last_count = -1
        self._result_roots = {}
        super().__init__(startup_page=startup_page)
        self.title(f"大肥鱼 · 采集工作台  {APP_VERSION}")
        width = min(1360, self.winfo_screenwidth() - 60)
        height = min(900, self.winfo_screenheight() - 90)
        self.geometry(f"{width}x{height}+35+25")
        self.minsize(min(1040, width), min(700, height))
        icon = resource_path("studio-icon.png")
        if not icon.exists():
            icon = resource_path("tools/studio-icon.png")
        if icon.exists():
            self.iconphoto(True, tk.PhotoImage(file=str(icon)))
        icon_ico = resource_path("studio-icon.ico")
        if not icon_ico.exists():
            icon_ico = resource_path("tools/studio-icon.ico")
        if icon_ico.exists():
            self.after(450, lambda: self.iconbitmap(str(icon_ico)))
        self.bind_all("<Control-k>", lambda _: self._command_palette())
        self.bind_all("<Control-f>", lambda _: self._focus_search())
        self.bind_all("<Control-l>", lambda _: (self.show("抓取"), self.url_entry.focus_set()))
        self.bind_all("<Control-s>", lambda _: self._save_template())
        # 键盘适配（2026-11-08，切片 1 验收发现 CTk 体系默认 Tab 焦点导航失效后补齐）：
        # 课程页 Tab 在课表控件间循环焦点（带可见描边）；Return/Space 激活焦点按钮；
        # ←/→ 切周。绑在根窗口 widget 标签（先于类绑定执行；bind_all 的 all 标签
        # 会被 Tk 类绑定对 Tab 的 break 跳过，实测）。仅课程页接管，其他页面保持原样。
        self.bind("<Tab>", self._kb_tab_cycle)
        self.bind("<Return>", self._kb_activate_focused)
        self.bind("<KP_Enter>", self._kb_activate_focused)
        self.bind("<space>", self._kb_activate_focused)
        self.bind("<Left>", lambda _event: self._kb_week_shift_event(-1))
        self.bind("<Right>", lambda _event: self._kb_week_shift_event(1))
        self.after(500, self._heartbeat)
        if startup_page is None:
            self.show("课程")
        if self.workspace.warning:
            self.log_q.put(self.workspace.warning)
        if sys.platform == "win32" and not getattr(self, "_web_controller", False):
            from .window_preview import ResizePreview
            self.after_idle(lambda: ResizePreview.install(self))

    def _load_settings(self):
        settings = super()._load_settings()
        settings.setdefault("appearance", "light")
        settings.setdefault("notify", False)
        # 大文件默认留在数据盘；旧采集结果仍可从历史记录打开。
        if not settings.get("output_root"):
            base = app_root()
            settings["output_root"] = str(base / "UniScraper" / "output")
        return settings

    def _mascot_image(self, size):
        path = resource_path("deepseek-mascot.png")
        if not path.exists():
            path = resource_path("tools/deepseek-mascot.png")
        picture = Image.open(path).convert("RGBA")
        return ctk.CTkImage(light_image=picture, dark_image=picture, size=size)

    def _build_shell(self):
        self.configure(fg_color=BG)
        theme = ctk.ThemeManager.theme
        for key in ("CTkButton", "CTkProgressBar", "CTkSwitch", "CTkCheckBox", "CTkSlider"):
            if key in theme:
                if key == "CTkButton":
                    theme[key].update(fg_color=[ACCENT, ACCENT], hover_color=["#4D66B5", "#4D66B5"],
                                      text_color=["#FFFFFF", "#FFFFFF"], corner_radius=9)
                elif key == "CTkProgressBar":
                    theme[key]["progress_color"] = [ACCENT, ACCENT]
                elif key in ("CTkSwitch", "CTkSlider"):
                    theme[key]["progress_color"] = [ACCENT, ACCENT]
                else:
                    theme[key]["fg_color"] = [ACCENT, ACCENT]
        theme["CTkFrame"].update(fg_color=list(CARD), top_fg_color=list(BG), border_color=list(LINE))
        theme["CTkLabel"]["text_color"] = list(TEXT)
        theme["CTkEntry"].update(fg_color=list(CARD), border_color=list(LINE), corner_radius=8)
        theme["CTkOptionMenu"].update(fg_color=["#33465E", "#33465E"], button_color=["#26384E", "#26384E"])
        theme["CTkSegmentedButton"].update(selected_color=[ACCENT, ACCENT], selected_hover_color=["#4D66B5", "#4D66B5"],
                                          unselected_color=["#33465E", "#293B53"], unselected_hover_color=["#26384E", "#354B66"],
                                          fg_color=["#33465E", "#293B53"])
        self.font_h.configure(size=24)
        self.grid_columnconfigure(1, weight=1)
        self.grid_rowconfigure(0, weight=1)
        side = ctk.CTkFrame(self, width=208, corner_radius=0, fg_color=NAVY)
        side.grid(row=0, column=0, sticky="nsew")
        side.grid_propagate(False)
        side.grid_columnconfigure(0, weight=1)
        side.grid_rowconfigure(1, weight=1)
        brand = ctk.CTkFrame(side, fg_color="transparent")
        brand.grid(row=0, column=0, sticky="ew", padx=21, pady=(23, 16))
        logo = ctk.CTkLabel(brand, text="", image=self._mascot_image((47, 47)), width=47, height=47)
        logo.pack(side="left", padx=(0, 7))
        title = ctk.CTkFrame(brand, fg_color="transparent")
        title.pack(side="left")
        ctk.CTkLabel(title, text="大肥鱼", font=ctk.CTkFont("Microsoft YaHei UI", 21, "bold"), text_color="white", height=26).pack(anchor="w")
        ctk.CTkLabel(title, text="COLLECT  /  CONNECT", font=ctk.CTkFont("Segoe UI", 9), text_color="#8FA3BD", height=16).pack(anchor="w")
        nav = ctk.CTkScrollableFrame(side, fg_color="transparent", scrollbar_button_color=NAVY,
                                    scrollbar_button_hover_color="#3A4B63")
        nav.grid(row=1, column=0, sticky="nsew", padx=(10, 3))
        self.nav_btns = {}
        labels = {"工作台": "我的空间", "任务": "任务管理", "插件": "扩展与帮助"}
        captions = {"抓取": "新建采集", "结果": "结果资料库", "收藏": "网址收藏", "变化": "内容变化",
                    "任务": "批量队列", "定时": "定时采集", "历史": "采集历史", "统计": "数据统计",
                    "插件": "插件管理", "市场": "插件市场", "教程": "使用指南", "设置": "偏好设置"}
        for name, icon in self.NAV:
            if name in labels:
                ctk.CTkLabel(nav, text=labels[name], anchor="w", text_color="#6F849F", font=self.font_s, height=22).pack(fill="x", padx=14, pady=(11, 3))
            button = ctk.CTkButton(nav, text=f"{icon}    {captions.get(name, name)}", anchor="w", height=35,
                                  font=self.font, fg_color="transparent", hover_color="#223650",
                                  text_color="#ACBCD0", command=lambda n=name: self.show(n))
            button.pack(fill="x", pady=2, padx=(0, 5))
            self.nav_btns[name] = button
        foot = ctk.CTkFrame(side, fg_color="#1C2E47", corner_radius=10)
        foot.grid(row=2, column=0, sticky="ew", padx=16, pady=17)
        ctk.CTkLabel(foot, text="●  本地工作空间", text_color="#8ED8BC", font=self.font_s).pack(anchor="w", padx=12, pady=(6, 0))
        ctk.CTkLabel(foot, text=f"UniScraper  {APP_VERSION}", text_color="#8097B4", font=self.font_s).pack(anchor="w", padx=12, pady=(0, 7))
        outer = ctk.CTkFrame(self, fg_color="transparent", corner_radius=0)
        outer.grid(row=0, column=1, sticky="nsew")
        top = ctk.CTkFrame(outer, height=60, corner_radius=0, fg_color=CARD)
        top.pack(fill="x")
        self.breadcrumb = ctk.CTkLabel(top, text="我的空间  /  工作台", font=self.font_s, text_color=MUTED)
        self.breadcrumb.pack(side="left", padx=28, pady=15)
        ctk.CTkButton(top, text="⌕  快速操作    Ctrl K", width=172, height=31, fg_color=BG,
                      text_color=MUTED, hover_color=LINE, command=self._command_palette).pack(side="right", padx=25, pady=14)
        self.pet_button = ctk.CTkButton(top, text="打开桌宠", width=108, height=32,
                                       command=self._open_pet)
        self.pet_button.pack(side="right", padx=(8, 0), pady=14)
        self.pet_status_var = tk.StringVar(value="● 未运行")
        self.pet_status_label = ctk.CTkLabel(top, textvariable=self.pet_status_var,
                                             font=self.font_s, text_color=MUTED)
        self.pet_status_label.pack(side="right", padx=(0, 2), pady=14)
        self.pet_status_label.bind("<Button-1>", lambda _event: self._refresh_pet_ui())
        self.content = ctk.CTkFrame(outer, fg_color="transparent", corner_radius=0)
        self.content.pack(fill="both", expand=True, padx=28, pady=(22, 18))

    def _open_pet(self):
        from .core.desktop_entry import activate
        if activate('pet'):
            self._refresh_pet_ui()
            return
        if getattr(self, '_pet_process', None) and self._pet_process.poll() is None:
            return
        candidates = []
        if getattr(sys, 'frozen', False):
            candidates.append(
                Path(sys.executable).resolve().parent.parent / 'DaFeiYuPet.exe')
        candidates.append(app_root() / "DaFeiYuPet.exe")
        candidate = next((path for path in candidates if path.is_file()), None)
        try:
            if candidate is not None:
                command = [str(candidate), '--data-root', str(app_root())]
            elif not getattr(sys, 'frozen', False):
                command = [str(Path(sys.executable).with_name('pythonw.exe')),
                           str(app_root() / 'pet_launcher.py'), '--data-root', str(app_root())]
            else:
                raise FileNotFoundError('未找到桌宠程序，请恢复桌宠安装目录。')
            self._pet_process = subprocess.Popen(command, cwd=str(app_root()))
            self.pet_button.configure(text='正在打开…', state='disabled')
            self.after(500, self._check_pet_open)
        except OSError as error:
            messagebox.showerror('桌宠未打开', str(error), parent=self)

    def _check_pet_open(self):
        # 启动期间不阻塞工作台，也不重复启动进程。
        self.pet_button.configure(text='打开桌宠', state='normal')
        self._refresh_pet_ui()

    # ---------- 桌宠联动（只读写共享状态，不启动/结束进程） ----------
    def _pet_data_dir(self):
        return app_root() / 'data'

    def _pet_snapshot(self):
        try:
            running = pet_status.pet_running()
        except Exception:
            running = False
        return running, pet_status.read_pet_state(self._pet_data_dir())

    def _refresh_pet_ui(self):
        if not hasattr(self, 'pet_status_var'):
            return
        running, state = self._pet_snapshot()
        self.pet_status_var.set('● 运行中' if running else '● 未运行')
        self.pet_status_label.configure(
            text_color=('#1E8E5A', '#63D6A0') if running else MUTED)
        if not hasattr(self, 'pet_detail_var'):
            return
        settings = state['settings']
        def onoff(value):
            return '开' if value else '关'
        self.pet_detail_var.set(
            f"运行状态：{'运行中' if running else '未运行'}    当前大小：{settings['size']} px\n"
            f"免打扰：{onoff(settings['dnd'])}    动画：{'暂停' if settings['pauseAnim'] else '播放'}    "
            f"贴边：{onoff(settings['snap'])}    音效：{onoff(settings['sound'])}")
        focus_text = pet_status.format_focus_status(state)
        if state['focus']['active'] or state['focus']['request']:
            focus_text += f"    今日累计：{state['focus']['todayMinutes']} 分钟"
        self.pet_focus_var.set(focus_text)
        self.pet_anim_button.configure(
            text='继续动画' if settings['pauseAnim'] else '暂停动画')
        self.pet_dnd_button.configure(
            text='关闭免打扰' if settings['dnd'] else '开启免打扰')
        if hasattr(self, 'pet_snap_button'):
            self.pet_snap_button.configure(text=f"贴边：{onoff(settings['snap'])}")
        if hasattr(self, 'pet_sound_button'):
            self.pet_sound_button.configure(text=f"音效：{onoff(settings['sound'])}")
        if hasattr(self, 'pet_size_var'):
            self.pet_size_var.set(f"{settings['size']} px")
        if hasattr(self, 'pet_focus_stop_button'):
            busy = state['focus']['active'] or state['focus']['request'] == 'start'
            self.pet_focus_stop_button.configure(state='normal' if busy else 'disabled')

    def _pet_set_flag(self, key):
        _running, state = self._pet_snapshot()
        value = not state['settings'][key]
        if not pet_status.write_pet_settings(self._pet_data_dir(), {key: value}):
            messagebox.showerror('桌宠设置未写入',
                                 '无法写入 data/pet/pet-settings.json，请检查目录权限。',
                                 parent=self)
            return
        self.pet_action_var.set('已写入桌宠设置，桌宠会在 5 秒内读取。')
        self._refresh_pet_ui()

    def _pet_focus_25(self):
        running, _state = self._pet_snapshot()
        if not running:
            messagebox.showinfo('先打开桌宠',
                                '专注计时由桌宠执行。请先点“打开桌宠”，再发送 25 分钟请求。',
                                parent=self)
            return
        if not pet_status.write_focus_request(self._pet_data_dir(), 25):
            messagebox.showerror('专注请求未写入',
                                 '无法写入 data/pet/focus.json，请检查目录权限。',
                                 parent=self)
            return
        self.pet_action_var.set('已发送专注请求：25 分钟，桌宠会在 5 秒内开始。')
        self._refresh_pet_ui()

    def _pet_focus_stop(self):
        running, state = self._pet_snapshot()
        if not running:
            messagebox.showinfo('先打开桌宠',
                                '停止专注也由桌宠执行。请先点“打开桌宠”，再发送停止请求。',
                                parent=self)
            return
        if not state['focus']['active'] and state['focus']['request'] != 'start':
            self.pet_action_var.set('当前没有进行中的专注，无需停止。')
            self._refresh_pet_ui()
            return
        if not pet_status.write_focus_stop(self._pet_data_dir()):
            messagebox.showerror('停止请求未写入',
                                 '无法写入 data/pet/focus.json，请检查目录权限。',
                                 parent=self)
            return
        self.pet_action_var.set('已发送停止请求，桌宠会在 5 秒内处理。')
        self._refresh_pet_ui()

    def _pet_set_size(self, value):
        try:
            size = int(str(value).split()[0])
        except (TypeError, ValueError, IndexError):
            size = None
        if size not in pet_status.SIZES:
            self._refresh_pet_ui()
            return
        if not pet_status.write_pet_settings(self._pet_data_dir(), {'size': size}):
            messagebox.showerror('桌宠大小未写入',
                                 '无法写入 data/pet/pet-settings.json，请检查目录权限。',
                                 parent=self)
            self._refresh_pet_ui()  # 失败时把下拉框恢复为磁盘上的实际值
            return
        self.pet_action_var.set(f'已把桌宠大小设为 {size} px，桌宠会在 5 秒内读取。')
        self._refresh_pet_ui()

    # ---------- 设置页前台时的轻量刷新 ----------
    def _schedule_pet_tick(self):
        if getattr(self, '_pet_tick_job', None) is not None:
            return
        try:
            self._pet_tick_job = self.after(self.PET_TICK_MS, self._pet_tick)
        except tk.TclError:
            self._pet_tick_job = None

    def _cancel_pet_tick(self):
        job = getattr(self, '_pet_tick_job', None)
        self._pet_tick_job = None
        if job is None:
            return
        try:
            self.after_cancel(job)
        except (tk.TclError, ValueError):
            pass

    def _sync_pet_timer(self):
        """只在设置页前台时刷新；离开设置页立即取消，避免常驻。"""
        if getattr(self, '_active_page', '') == '设置':
            self._schedule_pet_tick()
        else:
            self._cancel_pet_tick()

    def _pet_tick(self):
        self._pet_tick_job = None
        try:
            if not self.winfo_exists() or getattr(self, '_active_page', '') != '设置':
                return
            self._refresh_pet_ui()
        except tk.TclError:
            return
        self._schedule_pet_tick()

    def _pet_card(self, parent):
        card = self._card(parent, '桌宠')
        ctk.CTkLabel(card, text='只做展示与快捷开关；提醒仍由课表 App / 工作台 / 小y 各自投递。',
                     text_color=MUTED, font=self.font_s, anchor='w').pack(fill='x', padx=18)
        self.pet_detail_var = tk.StringVar(value='正在读取桌宠状态…')
        self.pet_focus_var = tk.StringVar(value='')
        ctk.CTkLabel(card, textvariable=self.pet_detail_var, text_color=TEXT, font=self.font,
                     anchor='w', justify='left').pack(fill='x', padx=18, pady=(8, 2))
        ctk.CTkLabel(card, textvariable=self.pet_focus_var, text_color=MUTED,
                     font=self.font_s, anchor='w').pack(fill='x', padx=18, pady=(0, 8))
        row = ctk.CTkFrame(card, fg_color='transparent')
        row.pack(fill='x', padx=18, pady=(0, 6))
        ctk.CTkButton(row, text='打开桌宠', width=100,
                      command=self._open_pet).pack(side='left')
        self.pet_anim_button = self._secondary(
            row, '暂停动画', lambda: self._pet_set_flag('pauseAnim'), width=100)
        self.pet_anim_button.pack(side='left', padx=8)
        self.pet_dnd_button = self._secondary(
            row, '开启免打扰', lambda: self._pet_set_flag('dnd'), width=112)
        self.pet_dnd_button.pack(side='left')
        ctk.CTkButton(row, text='专注 25 分钟', width=112,
                      command=self._pet_focus_25).pack(side='left', padx=8)
        self.pet_focus_stop_button = self._secondary(
            row, '停止专注', self._pet_focus_stop, width=100)
        self.pet_focus_stop_button.pack(side='left', padx=(0, 8))
        self._secondary(row, '刷新', self._refresh_pet_ui, width=72).pack(side='left')
        opts = ctk.CTkFrame(card, fg_color='transparent')
        opts.pack(fill='x', padx=18, pady=(0, 6))
        ctk.CTkLabel(opts, text='桌宠大小', text_color=MUTED,
                     font=self.font_s).pack(side='left')
        self.pet_size_var = tk.StringVar(value='160 px')
        self.pet_size_menu = ctk.CTkOptionMenu(
            opts, variable=self.pet_size_var,
            values=[f'{size} px' for size in pet_status.SIZES],
            width=104, command=self._pet_set_size, dynamic_resizing=False)
        self.pet_size_menu.pack(side='left', padx=8)
        self.pet_snap_button = self._secondary(
            opts, '贴边：关', lambda: self._pet_set_flag('snap'), width=96)
        self.pet_snap_button.pack(side='left')
        self.pet_sound_button = self._secondary(
            opts, '音效：关', lambda: self._pet_set_flag('sound'), width=96)
        self.pet_sound_button.pack(side='left', padx=8)
        self.pet_action_var = tk.StringVar(value='')
        ctk.CTkLabel(card, textvariable=self.pet_action_var, text_color=MUTED,
                     font=self.font_s, anchor='w', wraplength=820,
                     justify='left').pack(fill='x', padx=18, pady=(0, 12))
        self._refresh_pet_ui()
        return card

    def _page(self, name, title, subtitle=""):
        frame = ctk.CTkFrame(self.content, fg_color="transparent")
        self.pages[name] = frame
        clean = title.lstrip("🏠📊📋⏰🧩🛒🕘📈📖⚙️ ")
        ctk.CTkLabel(frame, text=clean, font=self.font_h, anchor="w", text_color=TEXT).pack(fill="x")
        if subtitle:
            ctk.CTkLabel(frame, text=subtitle, font=self.font_s, anchor="w", text_color=MUTED,
                          wraplength=850, justify="left").pack(fill="x", pady=(3, 17))
        return frame

    def _card(self, parent, title=None):
        card = ctk.CTkFrame(parent, corner_radius=13, fg_color=CARD, border_color=LINE, border_width=1)
        card.pack(fill="x", pady=6)
        if title:
            ctk.CTkLabel(card, text=title, font=self.font_b, anchor="w").pack(fill="x", padx=18, pady=(14, 4))
        return card

    def _secondary(self, parent, text, command, **kwargs):
        return ctk.CTkButton(parent, text=text, command=command, fg_color=CARD, text_color=TEXT,
                             hover_color=LINE, border_width=1, border_color=LINE, height=34, **kwargs)

    def _build_pages(self):
        super()._build_pages()
        self._page_home()
        self._page_bookmarks()
        self._page_changes()

    @complete_page
    def show(self, name):
        if not hasattr(self, "pages"):
            return
        if name not in self.pages:
            if name == "课程":
                self._page_plan()
            elif name == "统计":
                self._page_stats()
            elif name == "市场":
                self._page_market()
            else:
                return
        if name == "统计" and self.startup_page == "抓取":
            self._refresh_stats()
        previous = self._active_page
        if previous != name:
            if previous is not None:
                self.pages[previous].pack_forget()
                self.nav_btns[previous].configure(fg_color="transparent", text_color="#ACBCD0")
            self.pages[name].pack(fill="both", expand=True)
            self.nav_btns[name].configure(fg_color="#2B3E56", text_color="#BAD1FF")
            self._active_page = name
        self._kb_highlight(None)  # 切页后键盘焦点描边不再指向当前页的控件
        if hasattr(self, "breadcrumb"):
            self.breadcrumb.configure(text=f"我的空间  /  {name}")  # 切片1验收发现：切页后面包屑未跟随
        if name == "设置":
            self._refresh_pet_ui()
        elif name == "收集箱":
            self._render_inbox()
        self._sync_pet_timer()

    # ---------- 键盘适配（2026-11-08，切片 1 验收补齐） ----------

    @staticmethod
    def _kb_owning_button(widget):
        """焦点 widget 向上归属到 CTkButton（CTk 内部焦点常落在 canvas/frame 上）。"""
        w = widget
        while w is not None:
            if isinstance(w, ctk.CTkButton):
                return w
            w = getattr(w, "master", None)
        return None

    def _kb_week_ring(self):
        """课程页键盘焦点环：周切换三按钮 + 本周网格里的课程卡（按布局顺序）。"""
        plan = self.pages.get("课程")
        grid = getattr(self, "week_grid", None)
        if plan is None or grid is None:
            return []

        def ancestors_of(w):
            chain, cur = set(), w
            while True:
                cur = cur.winfo_parent()
                if not cur:
                    break
                chain.add(str(cur))
                cur = self.nametowidget(cur)
            return chain

        ring, stack = [], list(plan.winfo_children())
        grid_path = str(grid)
        while stack:
            w = stack.pop()
            if isinstance(w, ctk.CTkButton):
                text = str(w.cget("text"))
                if text in ("←", "→", "回今天") or grid_path in ancestors_of(w):
                    ring.append(w)
            stack.extend(w.winfo_children())
        return ring

    def _kb_highlight(self, button):
        """键盘焦点的可见描边；离开时按记录还原原样式。"""
        prev = getattr(self, "_kb_focus_state", None)
        if prev is not None and prev[0].winfo_exists():
            try:
                prev[0].configure(border_width=prev[1], border_color=prev[2])
            except tk.TclError:
                pass
        self._kb_focus_state = None
        if button is None:
            return
        try:
            self._kb_focus_state = (button, button.cget("border_width"), button.cget("border_color"))
            button.configure(border_width=2, border_color="#1F6FEB")
        except tk.TclError:
            self._kb_focus_state = None

    def _kb_tab_cycle(self, event):
        try:
            if event.widget.winfo_toplevel() is not self:
                return None  # 弹窗（课程详情等）内部走默认焦点行为
        except Exception:
            return None
        if getattr(self, "_active_page", "") != "课程":
            return None
        ring = self._kb_week_ring()
        if not ring:
            return None
        owner = self._kb_owning_button(self.focus_get())
        nxt = ring[(ring.index(owner) + 1) % len(ring)] if owner in ring else ring[0]
        nxt.focus_set()
        self._kb_highlight(nxt)
        return "break"

    def _kb_activate_focused(self, event):
        button = self._kb_owning_button(event.widget)
        if button is None or str(button.cget("state")) == "disabled":
            return None  # 焦点不在按钮上：不拦截（Entry 回车等默认行为不变）
        button.invoke()
        return "break"

    def _kb_week_shift_event(self, event_or_delta):
        """←/→ 切周。焦点在输入控件内时不接管（保留光标移动语义）。"""
        if getattr(self, "_active_page", "") != "课程":
            return None
        w = None
        try:
            w = self.focus_get()
        except Exception:
            w = None
        while w is not None:
            if isinstance(w, (ctk.CTkEntry, ctk.CTkTextbox, ctk.CTkOptionMenu, tk.Entry, tk.Text)):
                return None
            if w == w.winfo_toplevel():
                break
            w = w.master
        if not hasattr(self, "week_grid"):
            return None
        delta = event_or_delta if isinstance(event_or_delta, int) else 0
        self._plan_week_shift(delta)
        return "break"
        self.breadcrumb.configure(text=f"我的空间   /   {name}")
        if name == "统计":
            self._refresh_stats()
        elif name == "工作台":
            self._refresh_home()
        elif name == "课程":
            self._refresh_plan()
        elif name == "收藏":
            self._refresh_bookmarks()
        elif name == "结果":
            self._render_results()

    def _page_home(self):
        frame = self._page("工作台", "采集工作台", "从一个链接开始，把散落的信息整理成自己的资料。")
        scroll = ctk.CTkScrollableFrame(frame, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        hero = ctk.CTkFrame(scroll, corner_radius=16, fg_color=("#EAF0FF", "#22314D"))
        hero.pack(fill="x", pady=(0, 17))
        ctk.CTkLabel(hero, text="", image=self._mascot_image((200, 200)), width=200, height=200).pack(side="right", anchor="s", padx=(0, 16))
        left = ctk.CTkFrame(hero, fg_color="transparent")
        left.pack(side="left", fill="both", expand=True, padx=26, pady=23)
        ctk.CTkLabel(left, text="YOUR LITTLE COLLECTION ASSISTANT", font=ctk.CTkFont("Segoe UI", 10, "bold"), text_color=("#657C95", "#99AEC5")).pack(anchor="w")
        ctk.CTkLabel(left, text="今天，想捞点什么？", font=ctk.CTkFont("Microsoft YaHei UI", 28, "bold"), text_color=TEXT).pack(anchor="w", pady=(5, 6))
        ctk.CTkLabel(left, text="文章、图片、影音和文件，一起收进资料库。", text_color=MUTED, font=self.font).pack(anchor="w")
        row = ctk.CTkFrame(left, fg_color="transparent")
        row.pack(fill="x", pady=(19, 0))
        self.home_url = ctk.CTkEntry(row, textvariable=self.url_var, height=42, placeholder_text="粘贴网页链接，开始收集…")
        self.home_url.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.home_url.bind("<Return>", lambda _: self._home_start())
        ctk.CTkButton(row, text="开始采集  →", height=42, width=124, font=self.font_b, command=self._home_start).pack(side="left")
        metrics = ctk.CTkFrame(scroll, fg_color="transparent")
        metrics.pack(fill="x", pady=(0, 17))
        self.home_metrics = []
        for index, (label, note, color) in enumerate((("累计采集", "已整理的网页", ACCENT), ("成功任务", "来自真实历史记录", "#47967F"), ("网址收藏", "随时再次采集", "#6487B3"), ("等待处理", "批量队列中的任务", "#A48A62"))):
            metrics.grid_columnconfigure(index, weight=1)
            box = ctk.CTkFrame(metrics, fg_color=CARD, border_color=LINE, border_width=1, corner_radius=12)
            box.grid(row=0, column=index, sticky="ew", padx=(0, 12 if index < 3 else 0))
            ctk.CTkLabel(box, text=label, font=self.font_s, text_color=MUTED).pack(anchor="w", padx=18, pady=(12, 0))
            value = ctk.CTkLabel(box, text="0", font=ctk.CTkFont("Segoe UI", 30, "bold"), text_color=color)
            value.pack(anchor="w", padx=18)
            self.home_metrics.append(value)
            ctk.CTkLabel(box, text=note, font=ctk.CTkFont("Microsoft YaHei UI", 10), text_color=MUTED).pack(anchor="w", padx=18, pady=(0, 12))
        self.notice_slot = ctk.CTkFrame(scroll, fg_color="transparent", height=1)
        self.notice_slot.pack_propagate(False)
        self.notice_slot.pack(fill="x", pady=(0, 14))
        self._home_health_card(scroll)

        header = ctk.CTkFrame(scroll, fg_color="transparent")
        header.pack(fill="x", pady=(2, 10))
        ctk.CTkLabel(header, text="按场景开始", font=ctk.CTkFont("Microsoft YaHei UI", 17, "bold")).pack(side="left")
        ctk.CTkLabel(header, text="选好模板，再填入你的网址", font=self.font_s, text_color=MUTED).pack(side="right")
        tiles = ctk.CTkFrame(scroll, fg_color="transparent")
        tiles.pack(fill="x")
        symbols = ["Aa", "◎", "▧", "▷", "▤", "⌘"]
        for i, template in enumerate(self.workspace.list_templates()[:6]):
            tiles.grid_columnconfigure(i % 3, weight=1, uniform="template")
            tile = ctk.CTkFrame(tiles, fg_color=CARD, corner_radius=12, border_width=1, border_color=LINE)
            tile.grid(row=i // 3, column=i % 3, sticky="nsew", padx=(0, 10 if i % 3 < 2 else 0), pady=(0, 10))
            ctk.CTkLabel(tile, text=symbols[i], text_color=ACCENT, fg_color=SOFT, corner_radius=9, width=37, height=34,
                          font=ctk.CTkFont("Segoe UI", 19, "bold")).pack(anchor="w", padx=16, pady=(14, 5))
            ctk.CTkButton(tile, text=template["name"] + "  ↗", font=self.font_b, anchor="w",
                          fg_color="transparent", text_color=TEXT, hover_color=BG,
                          command=lambda t=template: self._use_template(t)).pack(fill="x", padx=8)
            short = {"article": "提取正文，保存为便于阅读的笔记。", "website": "跟随站内链接，整理栏目与整站内容。",
                     "images": "识别高清图片与懒加载资源。", "media": "保存影音，选择轨道与清晰度。",
                     "documents": "收集 PDF、Office 和网页附件。", "research": "保留正文、表格和原始网页。"}
            ctk.CTkLabel(tile, text=short.get(template["id"], template["description"]), font=self.font_s, text_color=MUTED,
                          anchor="w", wraplength=200, justify="left").pack(fill="x", padx=16, pady=(0, 13))
        recent = self._card(scroll, "最近的采集")
        self.recent_box = ctk.CTkFrame(recent, fg_color="transparent")
        self.recent_box.pack(fill="x", padx=18, pady=(4, 12))

    def _refresh_home(self):
        if not hasattr(self, "home_metrics"):
            return
        rows = self.history.list(2000)
        stats = from_history(rows)
        values = [stats["total_pages"], stats["ok_runs"], len(self.workspace.search_bookmarks()),
                  sum(t.get("status") in ("等待", "已停止") for t in self.queue_tasks)]
        for label, value in zip(self.home_metrics, values):
            label.configure(text=f"{value:,}")
        self._refresh_login_notice()
        self._refresh_home_health()
        for child in self.recent_box.winfo_children():
            child.destroy()
        if not rows:
            ctk.CTkLabel(self.recent_box, text="还没有采集记录。试着收集第一篇喜欢的文章吧。", text_color=MUTED, font=self.font).pack(anchor="w", pady=10)
        for row in rows[:4]:
            line = ctk.CTkFrame(self.recent_box, fg_color="transparent")
            line.pack(fill="x", pady=3)
            ctk.CTkLabel(line, text="●", text_color="#47967F" if row[4] else ACCENT, width=22).pack(side="left")
            title = urlsplit(row[2]).netloc or row[2]
            ctk.CTkButton(line, text=title[:50], anchor="w", fg_color="transparent", hover_color=BG,
                          text_color=TEXT, command=lambda u=row[2]: self._load_url(u)).pack(side="left", fill="x", expand=True)
            ctk.CTkLabel(line, text=f"{row[3]} 页    {row[0]}", text_color=MUTED, font=self.font_s).pack(side="right")

    def _refresh_login_notice(self):
        """首页提醒：已保存的网站登录即将过期或已过期时给出提示。"""
        slot = getattr(self, "notice_slot", None)
        if slot is None:
            return
        for child in slot.winfo_children():
            child.destroy()
        accounts = app_root() / "data" / "accounts"
        rows, sites = [], []
        for file in sorted(accounts.glob("*.bin")) if accounts.is_dir() else []:
            info = session_status(file)
            if info["state"] == "ok":
                continue
            site = info.get("host") or file.stem
            sites.append(site)
            if info["state"] == "expired":
                rows.append(f"⚠  {site} 的登录已过期，重新登录后才能采集需要账号的内容。")
            else:
                rows.append(f"⏳  {site} 的登录约 {info['expires_in_days']} 天后到期，记得续期。")
        self._login_notice_sites = sites
        if not rows:
            slot.configure(height=1)
            slot.pack_propagate(False)
            return
        slot.configure(height=0)
        slot.pack_propagate(True)
        box = ctk.CTkFrame(slot, fg_color=("#FFF4E5", "#3A2F1E"), corner_radius=12)
        box.pack(fill="x")
        ctk.CTkLabel(box, text=chr(10).join(rows), font=self.font,
                     justify="left", anchor="w").pack(fill="x", padx=16, pady=10)
        ctk.CTkButton(box, text="立即重新登录", width=120,
                      command=self._relogin_notice_site).pack(anchor="e", padx=16, pady=(0, 10))

    def _relogin_notice_site(self):
        """从首页提醒条一键重新登录第一个待处理的网站。"""
        sites = getattr(self, "_login_notice_sites", [])
        if not sites:
            return
        if getattr(self, "login_worker", None) and self.login_worker.is_alive():
            messagebox.showinfo("登录进行中", "已有一个登录窗口在运行，请先完成或取消。", parent=self)
            return
        site = sites[0]
        self.url_var.set("https://" + site if "://" not in site else site)
        self.show("抓取")
        self._login_site()

    def _home_start(self):
        self.show("抓取")
        self.start_run()

    def _load_url(self, url):
        self.url_var.set(url)
        self.show("抓取")

    def _page_crawl(self):
        f = self._page("抓取", "新建采集", "选一个场景，贴上网址；其余交给大肥鱼。Ctrl + Enter 可快速开始。")
        self._init_vars()
        card = self._card(f)
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(17, 10))
        self.url_entry = ctk.CTkEntry(row, textvariable=self.url_var, placeholder_text="https://… 或直接输入域名", height=43)
        self.url_entry.pack(side="left", fill="x", expand=True, padx=(0, 10))
        self.btn_start = ctk.CTkButton(row, text="开始采集  →", width=118, height=43, command=self.start_run, font=self.font_b)
        self.btn_start.pack(side="left")
        self.btn_pause = self._secondary(row, "暂停", self._toggle_pause, width=64, state="disabled")
        self.btn_pause.pack(side="left", padx=(7, 0))
        self.btn_stop = self._secondary(row, "停止", self.stop_run, width=64, state="disabled")
        self.btn_stop.pack(side="left", padx=(7, 0))
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(0, 15))
        self.btn_urlhist = self._secondary(row, "最近网址", self._url_history_menu, width=90)
        self.btn_urlhist.pack(side="left")
        self._secondary(row, "☆ 收藏网址", self._bookmark_current, width=106).pack(side="left", padx=8)
        self._secondary(row, "从剪贴板粘贴", self._paste_url, width=120).pack(side="left")
        self.template_var = tk.StringVar(value="选择场景模板")
        self.template_menu = ctk.CTkOptionMenu(row, variable=self.template_var, width=165,
                                              values=[t["name"] for t in self.workspace.list_templates()], command=self._select_template)
        self.template_menu.pack(side="right")
        self._secondary(row, "保存为模板", self._save_template, width=105).pack(side="right", padx=8)
        tabs = ctk.CTkTabview(f, fg_color=CARD, border_width=1, border_color=LINE, corner_radius=13, height=285)
        tabs.pack(fill="both", expand=True, pady=(1, 7))
        for name in ("采集范围", "图片与文件", "登录与动态网页", "高级选项"):
            tabs.add(name)
        basic = self._tab_body(tabs.tab("采集范围"))
        row = self._form_row(basic, "采集模式", "单页适合文章；多页自动跟随链接。")
        ctk.CTkSegmentedButton(row, values=["单页抓取", "多页爬取"], variable=self.mode_var, font=self.font).pack(side="right")
        self._option_row(basic, "最多页数", self.max_pages, ["1", "5", "10", "20", "50", "100", "200", "500"], "达到上限后自动结束")
        self._option_row(basic, "链接层数", self.depth, ["0", "1", "2", "3", "4", "5"], "0 为入口页；1–2 层适合多数栏目")
        self._option_row(basic, "请求间隔 / 秒", self.delay, ["0", "0.5", "1", "2", "3", "5"], "建议保留 1 秒，避免给网站造成压力")
        row = self._form_row(basic, "保存格式", "可在结果页再次按其他格式导出")
        self.format_label = tk.StringVar(value="全部格式")
        ctk.CTkOptionMenu(row, variable=self.format_label, values=list(FORMATS), width=175,
                          command=lambda value: self.fmt_var.set(FORMATS[value])).pack(side="right")
        self.fmt_var.trace_add("write", lambda *_: self.format_label.set(next((k for k, v in FORMATS.items() if v == self.fmt_var.get()), "全部格式")))
        files = self._tab_body(tabs.tab("图片与文件"))
        for text, var, desc in (("下载图片", self.download_imgs, "提取原图、懒加载图片和高清 srcset"),
                                 ("下载视频 / 音频", self.download_media, "支持直链、HLS 与分离音视频"),
                                 ("下载文档 / 附件", self.download_files, "PDF、Word、Excel、压缩包等"),
                                 ("探测所有文件链接", self.download_any, "适合没有文件扩展名的下载链接；耗时更长")):
            self._switch_row(files, text, var, desc)
        self._option_row(files, "音视频轨道", self.track_var, ["画面+声音", "仅画面", "仅声音"])
        self._option_row(files, "视频清晰度", self.quality_var, ["最高", "1080", "720", "480", "360", "最低"])
        login = self._tab_body(tabs.tab("登录与动态网页"))
        self._option_row(login, "动态网页渲染", self.render_var, ["never", "auto", "always"], "never 关闭 / auto 自动 / always 始终使用浏览器")
        self.login_status = tk.StringVar(value="未登录")
        ctk.CTkLabel(login, textvariable=self.login_status, text_color=MUTED, font=self.font).pack(anchor="w", pady=10)
        row = ctk.CTkFrame(login, fg_color="transparent")
        row.pack(fill="x", pady=(0, 13))
        self.login_button = ctk.CTkButton(row, text="登录当前网站", command=self._login_site, width=130)
        self.login_button.pack(side="left")
        self.login_finish = self._secondary(row, "我已完成登录", self.login_confirmed.set, width=125, state="disabled")
        self.login_finish.pack(side="left", padx=8)
        self._secondary(row, "退出 / 取消", self._logout_site, width=110).pack(side="left")
        self.url_var.trace_add("write", lambda *_: self._refresh_login_status())
        row = self._form_row(login, "已有 Cookie 文件", "可选；通常直接点击登录即可")
        ctk.CTkEntry(row, textvariable=self.cookies_var, width=250).pack(side="right", padx=7)
        self._secondary(row, "选择文件", self._pick_cookies, width=90).pack(side="right")
        advanced = self._tab_body(tabs.tab("高级选项"))
        self._option_row(advanced, "并发请求数", self.workers_n, [str(i) for i in range(1, 9)], "按网站承载能力选择，建议 1–4")
        for text, var, desc in (("自动翻页", self.follow_next, "跟随页面 rel=next 链接"),
                                 ("增量采集", self.incremental, "跳过已完成页面，继续发现链接"),
                                 ("Sitemap 模式", self.sitemap_var, "在网址框填写 sitemap.xml"),
                                 ("允许跨域", self.any_domain, "默认只采集当前网站"),
                                 ("保存网页源码", self.save_html, "同时保留原始 HTML"),
                                 ("忽略环境代理", self.no_env_proxy, "仅控制本程序请求，不修改系统设置"),
                                 ("忽略 HTTPS 证书", self.insecure, "只在你信任的内网站点使用"),
                                 ("忽略 robots 规则", self.no_robots, "默认关闭，遵循站点采集规则")):
            self._switch_row(advanced, text, var, desc)
        for text, var, desc in (("只抓包含", self.include_var, "网址正则；多个以逗号分隔"),
                                 ("排除包含", self.exclude_var, "跳过符合表达式的网址"),
                                 ("导出字段", self.fields_var, "如 url,title,text；留空保留全部字段")):
            row = self._form_row(advanced, text, desc)
            ctk.CTkEntry(row, textvariable=var, width=270).pack(side="right")
        live = self._card(f)
        row = ctk.CTkFrame(live, fg_color="transparent")
        row.pack(fill="x", padx=16, pady=(10, 3))
        self.status_var = tk.StringVar(value="我准备好啦，贴个链接就能开始。")
        ctk.CTkLabel(row, textvariable=self.status_var, font=self.font_s).pack(side="left")
        self.runtime_label = ctk.CTkLabel(row, text="0 页   ·   00:00", text_color=MUTED, font=self.font_s)
        self.runtime_label.pack(side="right")
        self.progress = ctk.CTkProgressBar(live, height=5)
        self.progress.pack(fill="x", padx=16, pady=(3, 7))
        self.progress.set(0)
        self.log_box = ctk.CTkTextbox(live, height=74, font=ctk.CTkFont("Microsoft YaHei UI", 11), fg_color=BG)
        self.log_box.pack(fill="x", padx=13, pady=(0, 10))
        self.log_box.configure(state="disabled")
        tabs.pack_forget()
        live.pack_forget()
        live.pack(side="bottom", fill="x", pady=(4, 0))
        tabs.pack(fill="both", expand=True, pady=(1, 7))

    def _init_vars(self):
        strings = {"url_var": "https://books.toscrape.com/", "mode_var": "单页抓取", "fmt_var": "all",
                   "track_var": "画面+声音", "quality_var": "最高", "render_var": "never", "include_var": "",
                   "exclude_var": "", "fields_var": "", "cookies_var": ""}
        for name, value in strings.items():
            setattr(self, name, tk.StringVar(value=value))
        for name, value in {"max_pages": 20, "depth": 1, "workers_n": 2}.items():
            setattr(self, name, tk.IntVar(value=value))
        self.delay = tk.DoubleVar(value=1.0)
        for name in ("save_html", "insecure", "follow_next", "any_domain", "no_robots", "incremental", "sitemap_var",
                     "download_imgs", "download_media", "download_files", "download_any", "no_env_proxy"):
            setattr(self, name, tk.BooleanVar(value=name == "no_env_proxy"))

    def _tab_body(self, parent):
        body = ctk.CTkScrollableFrame(parent, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=9, pady=(5, 6))
        return body

    def _form_row(self, parent, title, description=""):
        row = ctk.CTkFrame(parent, fg_color="transparent")
        row.pack(fill="x", pady=8, padx=6)
        labels = ctk.CTkFrame(row, fg_color="transparent")
        labels.pack(side="left", fill="x", expand=True)
        ctk.CTkLabel(labels, text=title, font=self.font, height=23, anchor="w").pack(fill="x")
        if description:
            ctk.CTkLabel(labels, text=description, font=self.font_s, text_color=MUTED, anchor="w", height=18).pack(fill="x")
        return row

    def _option_row(self, parent, title, var, values, description=""):
        row = self._form_row(parent, title, description)
        ctk.CTkOptionMenu(row, variable=var, values=values, width=175, font=self.font).pack(side="right")

    def _switch_row(self, parent, title, var, description=""):
        row = self._form_row(parent, title, description)
        ctk.CTkSwitch(row, text="", variable=var, width=54, onvalue=True, offvalue=False).pack(side="right")

    def _select_template(self, name):
        template = next((t for t in self.workspace.list_templates() if t["name"] == name), None)
        if template:
            self._use_template(template)

    def _use_template(self, template):
        for key, value in template["options"].items():
            if hasattr(self, key) and isinstance(getattr(self, key), tk.Variable):
                getattr(self, key).set(value)
        self.template_var.set(template["name"])
        self.show("抓取")
        self.status_var.set(f"已应用「{template['name']}」模板，可以调整选项后开始")

    def _save_template(self):
        name = simpledialog.askstring("保存采集模板", "给当前选项起个名字：", parent=self)
        if not name:
            return
        frozen = self._run_options
        try:
            self._capture_options()
            options = {k: v for k, v in self._run_options.items() if k not in ("cookies_var", "output_root", "insecure", "no_env_proxy")}
            self.workspace.save_template(name, options, "我的自定义采集选项")
            self.template_menu.configure(values=[t["name"] for t in self.workspace.list_templates()])
            self.status_var.set(f"模板「{name}」已保存")
        except (ValueError, OSError) as exc:
            messagebox.showerror("保存失败", str(exc), parent=self)
        finally:
            self._run_options = frozen

    def _paste_url(self):
        try:
            self.url_var.set(normalize_url(self.clipboard_get().strip()))
        except (tk.TclError, ValueError) as exc:
            messagebox.showinfo("没有可用的网址", str(exc), parent=self)

    def _toggle_pause(self):
        if self.pause_event.is_set():
            self.pause_event.clear()
            self.btn_pause.configure(text="暂停")
            self.status_var.set("继续采集中…")
        else:
            self.pause_event.set()
            self.btn_pause.configure(text="继续")
            self.status_var.set("已请求暂停；当前请求结束后等待继续")

    def start_run(self, url=None, ask_login=True):
        if ask_login and url and not self._busy():
            info = saved_session_state(app_root(), url)
            if info.get("state") == "expired":
                site = info.get("host") or urlsplit(url).hostname or url
                if messagebox.askyesno(
                        "登录已过期",
                        f"{site} 的登录已过期，先重新登录再采集吗？",
                        parent=self):
                    self._auto_start_after_login = url
                    self.url_var.set(url)
                    self._login_site()
                    return
        was_busy = self._busy()
        super().start_run(url)
        if not was_busy and self._busy():
            self._started_at = time.monotonic()
            self.btn_pause.configure(state="normal", text="暂停")
            self.last_out = None
            self._result_roots = {}
            self._refresh_result_summary()

    def _busy(self):
        return self._job_active()

    def _capture_options(self):
        super()._capture_options()
        self._run_options["output_root"] = self.settings["output_root"]

    def _default_out(self, url):
        import re
        host = re.sub(r"[^\w.-]+", "_", urlsplit(url).netloc) or "site"
        root = (self._run_options or {}).get("output_root") or self.settings["output_root"]
        return Path(root) / f"{host}_{datetime.now():%Y%m%d_%H%M%S_%f}"

    def _execute(self, url):
        done = super()._execute(url)
        if done.get("ok") and done.get("results"):
            try:
                changes = SnapshotStore(app_root() / "data" / "snapshots.json").compare_pages(done["results"])
                self.log_q.put(("__CHANGES__", changes))
            except (ValueError, OSError) as exc:
                self.log_q.put(f"内容比较未完成：{exc}")
        return done

    def _heartbeat(self):
        busy = self._busy()
        if hasattr(self, "runtime_label"):
            elapsed = int(time.monotonic() - self._started_at) if self._started_at else 0
            self.runtime_label.configure(text=f"{len(self.current_results)} 页   ·   {elapsed // 60:02d}:{elapsed % 60:02d}")
            if not busy:
                self._started_at = None
            if len(self.current_results) != self._last_count:
                self._last_count = len(self.current_results)
                self._refresh_result_summary()
            self.btn_pause.configure(state="normal" if busy else "disabled")
            self.btn_stop.configure(state="normal" if busy else "disabled")
            self.btn_start.configure(state="disabled" if busy else "normal")
        self.after(500, self._heartbeat)

    def _handle_event(self, tag, payload):
        if tag == "__CHANGES__":
            self.changes = payload
            self._refresh_changes()
        elif tag == "__EXPORT_DONE__":
            path, error = payload
            self.export_button.configure(state="normal")
            if error:
                messagebox.showerror("导出失败", error, parent=self)
            else:
                self.status_var.set(f"导出完成：{path}")
                messagebox.showinfo("导出完成", f"资料已保存到：\n{path}", parent=self)
        else:
            if tag == AUTH and isinstance(payload, tuple) and payload[0]:
                self._refresh_login_notice()
                pending = getattr(self, "_auto_start_after_login", None)
                if pending and "已保存" in str(payload[1]):
                    self._auto_start_after_login = None
                    self.start_run(pending, ask_login=False)
            if tag == PAGE:
                self._page_append(payload)
            else:
                super()._handle_event(tag, payload)
            if tag == "__QRESULT__" and payload.get("out"):
                for page in payload.get("results", []):
                    self._result_roots[page.get("url") or page.get("final_url")] = payload["out"]

    def _on_done(self, done):
        super()._on_done(done)
        if done.get("out"):
            for page in done.get("results", []):
                self._result_roots[page.get("url") or page.get("final_url")] = done["out"]
        if done.get("ok") and not done.get("stopped"):
            self.progress.set(1)
        self.btn_pause.configure(state="disabled", text="暂停")
        self.pause_event.clear()
        self._render_results()
        self._refresh_home()

    def _page_results(self):
        f = self._page("结果", "结果资料库", "全文检索、筛选和导出，让采集到的信息真正用起来。")
        self.result_summary = ctk.CTkLabel(f, text="0 个页面    0 张图片    0 项影音    0 个文件", text_color=MUTED, font=self.font)
        self.result_summary.pack(anchor="w", pady=(0, 10))
        bar = ctk.CTkFrame(f, fg_color="transparent")
        bar.pack(fill="x", pady=(0, 10))
        self.res_search_var = tk.StringVar()
        self.result_search = ctk.CTkEntry(bar, textvariable=self.res_search_var, placeholder_text="搜索标题、网址或正文…", height=37)
        self.result_search.pack(side="left", fill="x", expand=True, padx=(0, 9))
        self.res_search_var.trace_add("write", lambda *_: self._render_results())
        self.result_kind = tk.StringVar(value="全部内容")
        ctk.CTkOptionMenu(bar, variable=self.result_kind, values=list(FILTERS), width=120,
                          command=lambda _: self._render_results()).pack(side="left", padx=(0, 9))
        self.result_sort = tk.StringVar(value="采集顺序")
        ctk.CTkOptionMenu(bar, variable=self.result_sort, values=["采集顺序", "标题排序", "字数最多"], width=120,
                          command=lambda _: self._render_results()).pack(side="left")
        cols = ("idx", "title", "status", "words", "links", "url")
        self.res_tree = self._tree(f, cols, ("#", "页面标题", "状态", "字数", "链接", "来源网址"), (40, 255, 55, 70, 55, 310), 14)
        self.res_tree.pack(fill="both", expand=True, pady=(0, 6))
        pager = ctk.CTkFrame(f, fg_color="transparent")
        pager.pack(fill="x", pady=(0, 2))
        self.btn_prev_page = self._secondary(pager, "◀ 上一页", self._prev_page, width=88)
        self.btn_prev_page.pack(side="left")
        self.page_label = ctk.CTkLabel(pager, text="", font=self.font_s, text_color=MUTED)
        self.page_label.pack(side="left", padx=10)
        self.btn_next_page = self._secondary(pager, "下一页 ▶", self._next_page, width=88)
        self.btn_next_page.pack(side="left")
        self.result_page = 0
        self.res_tree.bind("<Double-1>", self._show_result_detail)
        self.res_tree.bind("<Return>", self._show_result_detail)
        self.res_tree.bind("<Button-3>", self._result_context)
        self.res_status = ctk.CTkLabel(f, text="还没有结果。完成采集后，页面会出现在这里。", font=self.font_s, text_color=MUTED, anchor="w")
        self.res_status.pack(fill="x", pady=(3, 9))
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x")
        self.btn_open_out = self._secondary(row, "打开文件夹", self.open_output, width=105, state="disabled")
        self.btn_open_out.pack(side="left")
        self._secondary(row, "复制链接", self._copy_links, width=88).pack(side="left", padx=6)
        self._secondary(row, "网址去重", self._deduplicate, width=88).pack(side="left")
        self._secondary(row, "导入结果", self._import_results, width=88).pack(side="left", padx=6)
        self._secondary(row, "清空", self._clear_results, width=60).pack(side="left")
        self.export_button = ctk.CTkButton(row, text="导出筛选结果  ↓", width=140, height=35, command=self._export_filtered)
        self.export_button.pack(side="right")

    def _filtered_results(self):
        pages = filter_results(list(self.current_results), self.res_search_var.get(), FILTERS[self.result_kind.get()])
        if self.result_sort.get() == "标题排序":
            pages.sort(key=lambda p: (p.get("title") or "").casefold())
        elif self.result_sort.get() == "字数最多":
            pages.sort(key=lambda p: len(p.get("text") or ""), reverse=True)
        return pages

    def _render_results(self, keep_page=False):
        if not hasattr(self, "res_tree"):
            return
        pages = self._filtered_results()
        if not keep_page:
            self.result_page = 0
        last_page = max(0, (len(pages) - 1) // PAGE_SIZE)
        self.result_page = min(self.result_page, last_page)
        start = self.result_page * PAGE_SIZE
        chunk = pages[start:start + PAGE_SIZE]
        self.res_tree.delete(*self.res_tree.get_children())
        self._filtered_count = len(pages)
        ids = {id(p): index for index, p in enumerate(self.current_results, 1)}
        for page in chunk:
            index = ids[id(page)]
            self.res_tree.insert("", "end", iid=str(index), values=(index, page.get("title") or "无标题", page.get("status", ""),
                                  len(page.get("text") or ""), len(page.get("links") or []), page.get("final_url") or page.get("url")),
                                  tags=("even" if index % 2 == 0 else "odd",))
        self._refresh_result_summary(shown=len(pages))

    def _prev_page(self):
        if self.result_page > 0:
            self.result_page -= 1
            self._render_results(keep_page=True)

    def _next_page(self):
        if (self.result_page + 1) * PAGE_SIZE < len(self._filtered_results()):
            self.result_page += 1
            self._render_results(keep_page=True)

    def _page_append(self, payload):
        """采集进行中：新页面落在当前页窗口内就直接追加，避免整表重绘。"""
        if not hasattr(self, "res_tree"):
            return
        if (self.res_search_var.get() or "").strip() or self.result_kind.get() != "全部内容"                 or self.result_sort.get() != "采集顺序":
            return
        index = payload[0]
        if not self.result_page * PAGE_SIZE < index <= (self.result_page + 1) * PAGE_SIZE:
            return
        try:
            self.res_tree.insert("", "end", iid=str(index), values=payload)
            self._filtered_count = getattr(self, "_filtered_count", 0) + 1
        except tk.TclError:
            pass

    def _refresh_result_summary(self, shown=None):
        if not hasattr(self, "result_summary"):
            return
        stats = summarize_results(self.current_results)
        self.result_summary.configure(text=f"{stats['pages']} 个页面     {stats['images']} 张图片     {stats['media']} 项影音     {stats['files']} 个文件     {stats['characters']:,} 字")
        if shown is None:
            shown = getattr(self, "_filtered_count", None)
        if shown is None or shown > len(self.current_results):
            shown = len(self._filtered_results())
        if hasattr(self, "page_label"):
            last_page = max(0, (shown - 1) // PAGE_SIZE)
            self.page_label.configure(text=f"第 {min(self.result_page, last_page) + 1} / {last_page + 1} 页 · 共 {shown:,} 条" if shown else "")
            for btn, enabled in ((self.btn_prev_page, self.result_page > 0),
                                 (self.btn_next_page, (self.result_page + 1) * PAGE_SIZE < shown)):
                btn.configure(state="normal" if enabled else "disabled")
        self.res_status.configure(text=f"显示 {shown} / {len(self.current_results)} 页  ·  双击阅读正文，右键查看更多操作" if self.current_results else "还没有结果。完成采集或导入 JSON / JSONL 后，页面会出现在这里。")

    def _focus_search(self):
        self.show("结果")
        self.result_search.focus_set()

    def _selected_page(self):
        selected = self.res_tree.selection()
        if not selected:
            return None
        index = int(selected[0]) - 1
        return self.current_results[index] if 0 <= index < len(self.current_results) else None

    def _result_context(self, event):
        item = self.res_tree.identify_row(event.y)
        self._result_menu(item, event.x_root, event.y_root)

    def _result_menu(self, item, x, y):
        if not item:
            return
        self.res_tree.selection_set(item)
        page = self._selected_page()
        url = page.get("final_url") or page.get("url")
        menu = tk.Menu(self, tearoff=0, font=("Microsoft YaHei UI", 10))
        menu.add_command(label="阅读正文", command=self._show_result_detail)
        menu.add_command(label="浏览器打开原网页", command=lambda: self._open_web(url))
        menu.add_command(label="收藏网址", command=lambda: self._bookmark_url(url, page.get("title") or ""))
        menu.add_command(label="复制正文", command=lambda: self._copy_text(page.get("text") or ""))
        menu.add_command(label="导出本页为 Markdown",
                         command=lambda: self._export_page_md(page))
        menu.tk_popup(x, y)

    def _export_page_md(self, page):
        out_root = self._result_roots.get(page.get("final_url") or page.get("url"))
        title = page.get("title") or "page"
        slug = "".join(c if c.isalnum() else "-" for c in title)
        slug = re.sub("-{2,}", "-", slug)[:40].strip("-") or "page"
        target = None
        if out_root and Path(out_root).is_dir():
            pages_dir = Path(out_root) / "pages"
            pages_dir.mkdir(exist_ok=True)
            target = pages_dir / f"单页_{slug}.md"
            target.write_text(page_to_md(page), encoding="utf-8")
        else:
            path = filedialog.asksaveasfilename(
                defaultextension=".md", initialfile=f"{slug}.md",
                filetypes=[("Markdown", "*.md")], parent=self)
            if not path:
                return
            target = Path(path)
            target.write_text(page_to_md(page), encoding="utf-8")
        self.status_var.set(f"已导出：{target}")

    def _copy_text(self, text):
        self.clipboard_clear()
        self.clipboard_append(text)
        self.status_var.set("已复制到剪贴板")

    def _open_web(self, url):
        try:
            webbrowser.open(normalize_url(url))
        except ValueError as exc:
            messagebox.showwarning("网址不可用", str(exc), parent=self)

    def _show_result_detail(self, _event=None):
        page = self._selected_page()
        if not page:
            return
        win = ctk.CTkToplevel(self)
        win.title(page.get("title") or "页面详情")
        win.geometry("850x650")
        win.after(100, win.lift)
        ctk.CTkLabel(win, text=(page.get("title") or "无标题")[:65], font=self.font_h, wraplength=780, justify="left").pack(anchor="w", padx=24, pady=(20, 8))
        url = page.get("final_url") or page.get("url") or ""
        ctk.CTkLabel(win, text=url[:115], text_color=MUTED, font=self.font_s).pack(anchor="w", padx=24)
        tabs = ctk.CTkTabview(win, fg_color=CARD)
        tabs.pack(fill="both", expand=True, padx=20, pady=12)
        media = (page.get("media") or {}).get("items") or []
        resources = [f"[{item.get('kind', '资源')}] {item.get('url', '')}" for item in media]
        resources += [f"[图片] {item.get('src', '') if isinstance(item, dict) else item}" for item in page.get("images") or []]
        for title, text in (("阅读正文", page.get("text") or "没有提取到正文"),
                             ("Markdown", page.get("markdown") or page.get("text") or ""),
                             ("媒体与文件", "\n\n".join(resources) or "没有发现媒体或文件"),
                             ("页面数据", json.dumps({k: v for k, v in page.items() if k != "html"}, ensure_ascii=False, indent=2))):
            tab = tabs.add(title)
            box = ctk.CTkTextbox(tab, font=ctk.CTkFont("Microsoft YaHei UI", 13), wrap="word")
            box.pack(fill="both", expand=True)
            box.insert("1.0", text)
            box.configure(state="disabled")
        row = ctk.CTkFrame(win, fg_color="transparent")
        row.pack(fill="x", padx=24, pady=(0, 20))
        ctk.CTkButton(row, text="打开原网页", command=lambda: self._open_web(url)).pack(side="left")
        self._secondary(row, "复制正文", lambda: self._copy_text(page.get("text") or ""), width=100).pack(side="left", padx=8)
        self._secondary(row, "收藏", lambda: self._bookmark_url(url, page.get("title") or ""), width=75).pack(side="left")

    def _deduplicate(self):
        if self._busy():
            messagebox.showinfo("采集中", "请等当前任务结束后再整理结果。", parent=self)
            return
        old = len(self.current_results)
        self.current_results = deduplicate_results(self.current_results)
        self._render_results()
        self.status_var.set(f"去重完成，移除 {old - len(self.current_results)} 个重复网址")

    def _import_results(self):
        if self._busy():
            messagebox.showinfo("采集中", "请先完成或停止当前任务。", parent=self)
            return
        path = filedialog.askopenfilename(title="导入之前导出的结果", filetypes=[("JSON / JSONL", "*.json *.jsonl")], parent=self)
        if not path:
            return
        try:
            text = Path(path).read_text("utf-8-sig")
            pages = [json.loads(line) for line in text.splitlines() if line.strip()] if Path(path).suffix.lower() == ".jsonl" else json.loads(text)
            self.current_results = validate_pages(pages)
            self.last_out = str(Path(path).parent)
            self._result_roots = {p.get("url") or p.get("final_url"): self.last_out for p in self.current_results}
            self.btn_open_out.configure(state="normal")
            self._render_results()
        except (OSError, ValueError, TypeError) as exc:
            messagebox.showerror("导入失败", str(exc), parent=self)

    def _clear_results(self):
        if self._busy():
            messagebox.showinfo("采集中", "请先完成或停止当前任务。", parent=self)
            return
        super()._clear_results()
        self._refresh_result_summary()

    def _export_filtered(self):
        if self._busy():
            messagebox.showinfo("采集中", "请等当前任务结束后再导出完整结果。", parent=self)
            return
        pages = self._filtered_results()
        if not pages:
            messagebox.showinfo("没有结果", "先采集网页或导入结果文件。", parent=self)
            return
        win = ctk.CTkToplevel(self)
        win.title("导出资料")
        win.geometry("440x275")
        self._own_dialog(win)
        win.grab_set()
        ctk.CTkLabel(win, text=f"导出当前筛选的 {len(pages)} 个页面", font=self.font_b).pack(pady=(28, 10))
        choice = tk.StringVar(value="ZIP 资料包")
        ctk.CTkOptionMenu(win, variable=choice, values=list(FORMATS), width=260).pack(pady=8)
        ctk.CTkLabel(win, text="ZIP 包含阅读报告、页面笔记与已下载的资源。\n其他格式保存在所选文件夹的独立子目录中。", text_color=MUTED, font=self.font_s).pack(pady=10)
        def run():
            directory = filedialog.askdirectory(title="选择保存位置", initialdir=self.settings["output_root"] if Path(self.settings["output_root"]).exists() else str(Path(self.settings["output_root"]).anchor), parent=win)
            if not directory:
                return
            fmt = FORMATS[choice.get()]
            source_dir = dict(self._result_roots) if self._result_roots else self.last_out
            win.destroy()
            out = Path(directory) / f"资料导出_{datetime.now():%Y%m%d_%H%M%S_%f}"
            self.export_button.configure(state="disabled")
            def work():
                try:
                    export(pages, out, fmt, source_dir=source_dir)
                    self.log_q.put(("__EXPORT_DONE__", (str(out), None)))
                except Exception as exc:
                    self.log_q.put(("__EXPORT_DONE__", (None, str(exc))))
            threading.Thread(target=work, daemon=True).start()
        ctk.CTkButton(win, text="选择位置并导出", command=run, width=260, height=37).pack(pady=8)

    def _page_bookmarks(self):
        f = self._page("收藏", "网址收藏", "常用站点和喜欢的内容，随时回到这里继续采集。")
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", pady=(0, 14))
        self.bookmark_query = tk.StringVar()
        ctk.CTkEntry(row, textvariable=self.bookmark_query, placeholder_text="搜索标题、网址或标签…", height=36).pack(side="left", fill="x", expand=True)
        self.bookmark_query.trace_add("write", lambda *_: self._refresh_bookmarks())
        ctk.CTkButton(row, text="＋ 添加收藏", width=116, command=self._add_bookmark_dialog).pack(side="left", padx=(10, 0))
        self.bookmark_tree = self._tree(f, ("title", "tags", "url"), ("名称", "标签", "网址"), (230, 170, 450), 16)
        self.bookmark_tree.pack(fill="both", expand=True)
        self.bookmark_tree.bind("<Double-1>", lambda _: self._use_bookmark())
        row = ctk.CTkFrame(f, fg_color="transparent")
        row.pack(fill="x", pady=12)
        ctk.CTkButton(row, text="采集选中网址", command=self._use_bookmark, width=130).pack(side="left")
        self._secondary(row, "加入批量队列", self._bookmark_to_queue, width=130).pack(side="left", padx=8)
        self._secondary(row, "删除收藏", self._remove_bookmark, width=100).pack(side="right")

    def _bookmark_current(self):
        self._bookmark_url(self.url_var.get())

    def _bookmark_url(self, url, title=""):
        try:
            normalized = normalize_url(url)
            existing = next((row for row in self.workspace.search_bookmarks() if row["url"] == normalized), None)
            if existing:
                self.status_var.set("这个网址已经收藏，原有名称和标签已保留")
            else:
                self.workspace.add_bookmark(normalized, title)
                self.status_var.set("已加入网址收藏")
            self._refresh_bookmarks()
        except (ValueError, OSError) as exc:
            messagebox.showerror("无法收藏", str(exc), parent=self)

    def _add_bookmark_dialog(self):
        win = ctk.CTkToplevel(self)
        win.title("添加收藏")
        win.geometry("500x330")
        self._own_dialog(win)
        win.grab_set()
        entries = []
        for label, hint in (("网址", "https://…"), ("名称", "可留空，自动使用域名"), ("标签", "用逗号分隔，如：物理, 文献")):
            ctk.CTkLabel(win, text=label, font=self.font_s).pack(anchor="w", padx=24, pady=(12, 1))
            entry = ctk.CTkEntry(win, placeholder_text=hint, height=34)
            entry.pack(fill="x", padx=24)
            entries.append(entry)
        def save():
            try:
                self.workspace.add_bookmark(entries[0].get(), entries[1].get(), entries[2].get().replace("，", ",").split(","))
                self._refresh_bookmarks()
                win.destroy()
            except (ValueError, OSError) as exc:
                messagebox.showerror("无法保存", str(exc), parent=win)
        ctk.CTkButton(win, text="保存收藏", command=save).pack(pady=20)

    def _refresh_bookmarks(self):
        if not hasattr(self, "bookmark_tree"):
            return
        self.bookmark_tree.delete(*self.bookmark_tree.get_children())
        self._bookmark_rows = self.workspace.search_bookmarks(self.bookmark_query.get())
        for i, row in enumerate(self._bookmark_rows):
            self.bookmark_tree.insert("", "end", iid=str(i), values=(row.get("title") or urlsplit(row["url"]).netloc, " · ".join(row.get("tags") or []), row["url"]))

    def _selected_bookmark(self):
        selected = self.bookmark_tree.selection()
        return self._bookmark_rows[int(selected[0])] if selected else None

    def _use_bookmark(self):
        row = self._selected_bookmark()
        if row:
            self._load_url(row["url"])

    def _bookmark_to_queue(self):
        row = self._selected_bookmark()
        if row and not self._busy():
            if not any(t["url"] == row["url"] for t in self.queue_tasks):
                self.queue_tasks.append({"url": row["url"], "status": "等待", "out": ""})
            self._queue_redraw()
            self.show("任务")

    def _remove_bookmark(self):
        row = self._selected_bookmark()
        if row:
            self.workspace.remove_bookmark(row["url"])
            self._refresh_bookmarks()

    def _page_changes(self):
        f = self._page("变化", "内容变化", "重复采集同一个网址，自动比较标题与正文。首次采集建立基线，之后显示实际差异。")
        ctk.CTkLabel(f, text="提示：对比已有页面时，请关闭「增量采集」；增量模式会跳过已完成的网址。", text_color=MUTED, font=self.font_s).pack(anchor="w", pady=(0, 12))
        self.change_tree = self._tree(f, ("status", "title", "url"), ("比较结果", "标题", "网址"), (110, 300, 450), 8)
        self.change_tree.pack(fill="both", expand=True)
        self.change_tree.bind("<<TreeviewSelect>>", self._show_change)
        self.diff_box = ctk.CTkTextbox(f, height=200, font=ctk.CTkFont("Microsoft YaHei UI", 12), wrap="word")
        self.diff_box.pack(fill="both", expand=True, pady=(10, 0))
        self.diff_box.insert("1.0", "这里会显示最近一次采集的变化。选中页面可阅读差异；- 表示旧内容，+ 表示新内容。")
        self.diff_box.configure(state="disabled")

    def _refresh_changes(self):
        if not hasattr(self, "change_tree"):
            return
        self.change_tree.delete(*self.change_tree.get_children())
        names = {"baseline": "首次记录", "changed": "内容有变化", "unchanged": "没有变化"}
        for i, item in enumerate(self.changes):
            self.change_tree.insert("", "end", iid=str(i), values=(names.get(item["status"], item["status"]), item["title"], item["url"]))

    def _show_change(self, _event=None):
        selection = self.change_tree.selection()
        if selection:
            item = self.changes[int(selection[0])]
            self.diff_box.configure(state="normal")
            self.diff_box.delete("1.0", "end")
            self.diff_box.insert("1.0", item.get("diff") or ("已建立比较基线，下次采集同一网址即可看到变化。" if item["status"] == "baseline" else "标题和正文没有变化。"))
            self.diff_box.configure(state="disabled")

    def _queue_add(self):
        if self._busy():
            messagebox.showinfo("任务运行中", "请先完成或停止当前任务，再调整队列。", parent=self)
            return
        try:
            urls = parse_urls(self.queue_text.get("1.0", "end"))
        except ValueError as exc:
            messagebox.showwarning("检查网址列表", str(exc), parent=self)
            return
        for url in urls:
            if not any(t["url"] == url for t in self.queue_tasks):
                self.queue_tasks.append({"url": url, "status": "等待", "out": ""})
        self._queue_redraw()
        self.status_var.set(f"队列共 {len(self.queue_tasks)} 个网址，重复项已忽略")

    def _queue_import(self):
        if self._busy():
            messagebox.showinfo("任务运行中", "请先停止队列再导入。", parent=self)
            return
        path = filedialog.askopenfilename(title="导入网址", filetypes=[("网址列表", "*.txt *.csv *.tsv")], parent=self)
        if not path:
            return
        try:
            content = Path(path).read_text("utf-8-sig")
            if Path(path).suffix.lower() in (".csv", ".tsv"):
                rows = csv.reader(io.StringIO(content), delimiter="\t" if path.endswith(".tsv") else ",")
                urls = [cell.strip() for row in rows for cell in row if cell.strip().startswith(("http://", "https://"))]
                content = "\n".join(urls)
            self.queue_text.delete("1.0", "end")
            self.queue_text.insert("1.0", content)
            self._queue_add()
        except (OSError, ValueError) as exc:
            messagebox.showerror("导入失败", str(exc), parent=self)

    def _queue_start(self):
        was_busy = self._busy()
        super()._queue_start()
        if not was_busy and self._busy():
            self._started_at = time.monotonic()
            self.status_var.set("批量队列运行中…")

    def _tree(self, parent, cols, heads, widths, height=10):
        self._style_tables()
        tree = ttk.Treeview(parent, columns=cols, show="headings", height=height, style="Studio.Treeview")
        total = sum(widths)
        available = max(720, self.winfo_width() - 295)
        for column, heading, width in zip(cols, heads, widths):
            tree.heading(column, text=heading)
            tree.column(column, width=max(38, int(width * min(1, available / total))), minwidth=35, anchor="w", stretch=True)
        tree.tag_configure("even", background="#F8FAFC" if ctk.get_appearance_mode() == "Light" else "#1D293A")
        tree.bind("<MouseWheel>", lambda e: tree.yview_scroll(-int(e.delta / 120), "units"))
        return tree

    def _style_tables(self):
        style = ttk.Style(self)
        style.theme_use("clam")
        dark = ctk.get_appearance_mode() == "Dark"
        style.configure("Studio.Treeview", background="#192332" if dark else "#FFFFFF", foreground="#E9EEF5" if dark else "#28384D",
                        fieldbackground="#192332" if dark else "#FFFFFF", rowheight=38, borderwidth=0,
                        font=("Microsoft YaHei UI", 10), relief="flat")
        style.configure("Studio.Treeview.Heading", background="#26354A" if dark else "#ECF0F5", foreground="#AABBD0" if dark else "#6C7F95",
                        font=("Microsoft YaHei UI", 10), padding=(8, 10), relief="flat", borderwidth=0)
        style.map("Studio.Treeview", background=[("selected", "#3D526C" if dark else "#E7EDFF")], foreground=[("selected", "#FFFFFF" if dark else "#354F9C")])

    def _refresh_saved_logins(self):
        if not hasattr(self, "login_tree"):
            return
        for i in self.login_tree.get_children():
            self.login_tree.delete(i)
        state_text = {"ok": "正常", "soon": "即将过期", "expired": "已过期", "none": "未知"}
        for row in list_saved_logins(app_root()):
            days = row["expires_in_days"]
            days_text = f"{days:g} 天" if row["state"] != "expired" else "已过期"
            self.login_tree.insert("", "end", values=(
                row["host"], row["name"] or "—", state_text.get(row["state"], row["state"]), days_text))

    def _delete_saved_login(self):
        sel = self.login_tree.selection()
        if not sel:
            messagebox.showinfo("未选择", "请先选中一个登录会话。", parent=self)
            return
        values = self.login_tree.item(sel[0], "values")
        host = values[0]
        row = next((r for r in list_saved_logins(app_root()) if r["host"] == host), None)
        if not row:
            return
        if not messagebox.askyesno("删除登录", f"删除 {host} 的本地登录状态吗？"
                                   "（只影响本机，不会退出网站上的账号）", parent=self):
            return
        try:
            Path(row["file"]).unlink(missing_ok=True)
        except OSError as exc:
            messagebox.showerror("删除失败", str(exc), parent=self)
        self._refresh_saved_logins()

    def _page_settings(self):
        f = self._page("设置", "偏好设置", "按你的习惯，打造一个顺手的采集空间。")
        scroll = ctk.CTkScrollableFrame(f, fg_color="transparent")
        scroll.pack(fill="both", expand=True)
        appearance = self._card(scroll, "外观与通知")
        self.appearance_var = tk.StringVar(value={"light": "浅色", "dark": "深色", "system": "跟随系统"}.get(self.settings.get("appearance"), "浅色"))
        row = self._form_row(appearance, "界面主题", "温暖浅色，或适合夜晚的深色")
        ctk.CTkSegmentedButton(row, values=["浅色", "深色", "跟随系统"], variable=self.appearance_var, command=self._set_appearance).pack(side="right")
        self.notify_var = tk.BooleanVar(value=self.settings.get("notify", False))
        row = self._form_row(appearance, "桌面通知", "采集结束时提醒我")
        ctk.CTkSwitch(row, text="", variable=self.notify_var, command=self._set_notify, width=54).pack(side="right")
        storage = self._card(scroll, "文件保存位置")
        self.output_label = ctk.CTkLabel(storage, text=self.settings["output_root"], anchor="w", text_color=MUTED, wraplength=800)
        self.output_label.pack(fill="x", padx=18, pady=10)
        row = ctk.CTkFrame(storage, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(0, 15))
        ctk.CTkButton(row, text="更改保存位置", width=135, command=self._pick_output_root).pack(side="left")
        self._secondary(row, "打开文件夹", self._open_output_root, width=110).pack(side="left", padx=8)
        self._secondary(row, "导出运行日志", self._save_logs, width=125).pack(side="left")
        sessions = self._card(scroll, "登录会话管理")
        row = ctk.CTkFrame(sessions, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=8)
        ctk.CTkLabel(row, text="按网站保存的登录状态（Windows 加密存储）。", text_color=MUTED, font=self.font_s).pack(side="left")
        ctk.CTkButton(row, text="刷新", width=80, command=self._refresh_saved_logins).pack(side="right")
        self._secondary(row, "删除选中", self._delete_saved_login, width=100).pack(side="right", padx=8)
        cols = ("host", "name", "state", "days")
        self.login_tree = self._tree(sessions, cols,
                                     ("站点", "保存用户名", "状态", "剩余天数"),
                                     (240, 180, 110, 110), 7)
        self.login_tree.pack(fill="x", padx=15, pady=(0, 15))
        self._refresh_saved_logins()
        self._pet_card(scroll)
        self._backup_card(scroll)
        self._sync_card(scroll)
        diag = self._card(scroll, "环境体检")
        row = ctk.CTkFrame(diag, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=8)
        ctk.CTkLabel(row, text="检查网络、浏览器和影音组件是否就绪。", text_color=MUTED, font=self.font_s).pack(side="left")
        ctk.CTkButton(row, text="开始体检", width=110, command=self._run_diagnose).pack(side="right")
        self.diag_box = ctk.CTkTextbox(diag, height=150, fg_color=BG, font=self.font_s)
        self.diag_box.pack(fill="x", padx=15, pady=(0, 15))
        self.diag_box.configure(state="disabled")
        templates = self._card(scroll, "我的采集模板")
        row = ctk.CTkFrame(templates, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(5, 15))
        self.custom_template_var = tk.StringVar(value="选择自定义模板")
        self.custom_template_menu = ctk.CTkOptionMenu(row, variable=self.custom_template_var, values=["选择自定义模板"], dynamic_resizing=False, width=230,
                                                     command=lambda _: None)
        self.custom_template_menu.pack(side="left")
        self._secondary(row, "刷新列表", self._refresh_custom_templates, width=100).pack(side="left", padx=8)
        self._secondary(row, "删除选中", self._delete_custom_template, width=100).pack(side="left")
        ctk.CTkLabel(scroll, text="快捷键   Ctrl K 快速操作 · Ctrl L 输入网址 · Ctrl F 搜索结果 · Ctrl S 保存模板 · F1 使用指南\n定时采集仅在应用打开时运行。关闭应用后不会留下后台任务。", text_color=MUTED, font=self.font_s, justify="left").pack(anchor="w", pady=15)

        self._health_card(scroll)

    def _health_card(self, parent):
        """四合一状态与恢复（工具7 · 阶段一状态表达，2026-11-12）。"""
        card = self._card(parent, "四合一状态与恢复")
        row = ctk.CTkFrame(card, fg_color="transparent")
        row.pack(fill="x", padx=18, pady=(10, 6))
        ctk.CTkButton(row, text="开始检查", width=100,
                      command=self._run_health).pack(side="left")
        ctk.CTkLabel(row, text="检查课表/待办/同步/备份/收集箱的数据健康，每项给出恢复动作。",
                     text_color=MUTED, font=self.font_s).pack(side="left", padx=10)
        self.health_box = ctk.CTkTextbox(card, height=210,
                                         font=ctk.CTkFont("Microsoft YaHei UI", size=12))
        self.health_box.pack(fill="x", padx=14, pady=(2, 8))
        self.health_box.configure(state="disabled")
        row2 = ctk.CTkFrame(card, fg_color="transparent")
        row2.pack(fill="x", padx=18, pady=(0, 14))
        ctk.CTkButton(row2, text="与小y同步", width=104,
                      command=self._todos_sync).pack(side="left")
        self._secondary(row2, "备份到…", self._backup_run, width=96).pack(side="left", padx=(8, 0))
        self._secondary(row2, "打开计划目录",
                        lambda: os.startfile(str(plan_store.plan_dir(app_root()))),  # noqa: S606
                        width=110).pack(side="left", padx=(8, 0))
        self._secondary(row2, "前往收集箱", lambda: self.show("收集箱"), width=100).pack(side="left")
    def _set_appearance(self, mode):
        super()._set_appearance(mode)
        self._style_tables()
        self._render_results()

    def _draw_chart(self, data):
        dark = ctk.get_appearance_mode() == "Dark"
        canvas = self.chart
        canvas.delete("all")
        canvas.configure(bg=CARD[1 if dark else 0])
        width = max(canvas.winfo_width(), 640)
        height = 170
        maximum = max([value for _, value in data] + [1])
        span = (width - 60) / max(1, len(data))
        color = MUTED[1 if dark else 0]
        canvas.create_line(26, height - 32, width - 24, height - 32, fill=LINE[1 if dark else 0])
        for i, (label, value) in enumerate(data):
            center = 30 + span * (i + .5)
            top = height - 33 - (height - 65) * value / maximum
            canvas.create_rectangle(center - 20, top, center + 20, height - 33, fill=ACCENT, outline="")
            canvas.create_text(center, height - 16, text=label, fill=color, font=("Microsoft YaHei UI", 9))
            canvas.create_text(center, top - 12, text=str(value), fill=color, font=("Segoe UI", 10))

    def _pick_output_root(self):
        path = filedialog.askdirectory(title="选择采集结果保存位置", parent=self)
        if path:
            self.settings["output_root"] = path
            self._save_settings()
            self.output_label.configure(text=path)

    def _open_output_root(self):
        root = Path(self.settings["output_root"])
        root.mkdir(parents=True, exist_ok=True)
        os.startfile(str(root))

    def _save_logs(self):
        path = filedialog.asksaveasfilename(title="保存日志", defaultextension=".txt", initialfile="采集日志.txt", parent=self)
        if path:
            Path(path).write_text(self.log_box.get("1.0", "end"), encoding="utf-8")

    def _refresh_custom_templates(self):
        values = [t["name"] for t in self.workspace.list_templates() if not t.get("builtin")]
        self.custom_template_menu.configure(values=values or ["暂无自定义模板"])
        self.custom_template_var.set(values[0] if values else "暂无自定义模板")

    def _delete_custom_template(self):
        template = next((t for t in self.workspace.list_templates() if not t.get("builtin") and t["name"] == self.custom_template_var.get()), None)
        if template:
            self.workspace.delete_template(template["id"])
            self._refresh_custom_templates()
            self.template_menu.configure(values=[t["name"] for t in self.workspace.list_templates()])

    def _command_palette(self):
        win = ctk.CTkToplevel(self)
        win.title("快速操作")
        win.geometry("510x480")
        self._own_dialog(win)
        win.grab_set()
        search = tk.StringVar()
        entry = ctk.CTkEntry(win, textvariable=search, placeholder_text="输入页面名或操作，如：结果、收藏、导出", height=42)
        entry.pack(fill="x", padx=20, pady=20)
        body = ctk.CTkScrollableFrame(win, fg_color="transparent")
        body.pack(fill="both", expand=True, padx=12, pady=(0, 12))
        actions = [(f"前往 {name}", lambda n=name: self.show(n)) for name, _ in self.NAV]
        actions += [("保存当前采集模板", self._save_template), ("收藏当前网址", self._bookmark_current), ("导出筛选结果", self._export_filtered)]
        def choose(action):
            win.destroy()
            action()
        def redraw(*_):
            for child in body.winfo_children():
                child.destroy()
            for title, action in actions:
                if search.get().strip() in title:
                    self._secondary(body, title + "  →", lambda fn=action: choose(fn), anchor="w").pack(fill="x", pady=3)
        search.trace_add("write", redraw)
        redraw()
        win.bind("<Escape>", lambda _: win.destroy())
        win.after(100, entry.focus_set)

    def _save_session(self):
        super()._save_session()
        frozen = self._run_options
        try:
            self._capture_options()
            p = app_root() / "data" / "session.json"
            data = json.loads(p.read_text("utf-8"))
            data["options"] = {k: v for k, v in self._run_options.items() if k not in ("cookies_var", "output_root", "insecure", "no_env_proxy")}
            p.write_text(json.dumps(data, ensure_ascii=False, indent=2), encoding="utf-8")
        except (OSError, ValueError, tk.TclError):
            pass
        finally:
            self._run_options = frozen

    def _restore_session(self):
        super()._restore_session()
        try:
            data = json.loads((app_root() / "data" / "session.json").read_text("utf-8"))
            from .core.workspace import validate_options
            for key, value in validate_options(data.get("options", {})).items():
                if hasattr(self, key) and isinstance(getattr(self, key), tk.Variable):
                    getattr(self, key).set(value)
        except (OSError, ValueError, ImportError):
            pass

    def _show_onboarding(self):
        win = ctk.CTkToplevel(self)
        win.title("欢迎来到大肥鱼")
        win.geometry("650x470")
        self._own_dialog(win)
        win.after(100, win.lift)
        ctk.CTkLabel(win, text="欢迎来到你的采集工作台", font=ctk.CTkFont("Microsoft YaHei UI", 24, "bold")).pack(anchor="w", padx=30, pady=(28, 8))
        ctk.CTkLabel(win, text="把喜欢的内容留下来，只需要三步。", font=self.font, text_color=MUTED).pack(anchor="w", padx=30, pady=(0, 15))
        for title, description in (("01  选择场景，粘贴网址", "文章、整站、图片、影音、附件和研究归档，选一个模板开始。"),
                                   ("02  开始采集，随时掌握进度", "日志显示执行过程；可以暂停、继续或停止，已采集内容会保留。"),
                                   ("03  阅读、搜索与导出", "在结果资料库双击阅读，筛选后导出报告、Excel 或 ZIP 资料包。")):
            card = self._card(win, title)
            ctk.CTkLabel(card, text=description, font=self.font_s, text_color=MUTED, wraplength=580, justify="left").pack(anchor="w", padx=18, pady=(0, 12))
        def close():
            self._mark_onboarded()
            win.destroy()
        ctk.CTkButton(win, text="开始使用  →", command=close, height=38).pack(anchor="e", padx=30, pady=15)
        win.protocol("WM_DELETE_WINDOW", close)

    def _on_close(self):
        if self._busy() and not messagebox.askyesno("退出工作台", "采集正在运行。停止任务并退出吗？", parent=self):
            return
        self._save_session()
        self.login_stop.set()
        self.stop_event.set()
        self.pause_event.clear()
        # 等待当前请求结束并保留已抓页面，再退出；不留下后台下载。
        self.status_var.set("正在停止并保存已采集内容…")
        self.btn_start.configure(state="disabled")
        from .core.media import stop_active_ffmpeg
        stop_active_ffmpeg()
        self._wait_for_close()

    def _wait_for_close(self):
        login_running = self.login_worker and self.login_worker.is_alive()
        if self._busy() or login_running:
            self.after(150, self._wait_for_close)
            return
        self.history.close()
        self.destroy()
