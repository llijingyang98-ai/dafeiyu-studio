"""Project the workbench's existing page models into a local WebView2 document."""
import json
import ctypes
import logging
import os
from pathlib import Path
import queue
import subprocess
import sys
import threading
import time
import tkinter as tk
from tkinter import ttk

import customtkinter as ctk

from .gui import APP_VERSION, resource_path
from .studio import StudioApp

ASSETS = Path(__file__).with_name("studio_web")
LOG = logging.getLogger("uniscraper")


def page_model(widget, controls, dark):
    """Read semantic controls only. Ignore CustomTkinter's private drawing canvases."""
    def color(value):
        if isinstance(value, (tuple, list)):
            value = value[int(dark)]
        if not value or value == "transparent":
            return ""
        if str(value).startswith("#"):
            return value
        try:
            return "#%02x%02x%02x" % tuple(v // 257 for v in widget.winfo_rgb(value))
        except tk.TclError:
            return ""

    def opt(key, default=None):
        try:
            value = widget.cget(key)
            return default if value is None else value
        except (ValueError, tk.TclError, AttributeError):
            return default

    key = str(widget)
    node = {"id": key}
    if isinstance(widget, ctk.CTkTabview):
        controls[key] = widget
        node.update(kind="tabs", value=widget.get(), options=list(widget._name_list),
                    children=[page_model(widget.tab(widget.get()), controls, dark)])
    elif isinstance(widget, (ctk.CTkFrame, ctk.CTkScrollableFrame)):
        # CTkScrollableFrame lays out a private outer frame in the user's layout.
        for child in widget.winfo_children():
            if isinstance(child, tk.Canvas):
                for nested in child.winfo_children():
                    if isinstance(nested, ctk.CTkScrollableFrame) and nested._parent_frame is widget:
                        return page_model(nested, controls, dark)
        children = []
        for child in widget.pack_slaves() + widget.grid_slaves()[::-1]:
            if isinstance(child, tk.Canvas) and child is getattr(widget, "_canvas", None):
                continue
            model = page_model(child, controls, dark)
            if model is None:
                continue
            if child.winfo_manager() == "grid":
                info = child.grid_info()
                model["grid"] = [int(info["row"])+1, int(info["column"])+1, int(info["columnspan"])]
            else:
                info = child.pack_info()
                model["side"] = str(info["side"])
                if info["expand"]:
                    model["grow"] = True
            children.append(model)
        node.update(kind="group", children=children)
        bg = color(opt("fg_color"))
        if bg:
            node["bg"] = bg
        if opt("border_width", 0):
            node["card"] = True
    elif isinstance(widget, (ctk.CTkButton, ctk.CTkLabel, ctk.CTkSwitch)):
        kind = ("button" if isinstance(widget, ctk.CTkButton) else
                "switch" if isinstance(widget, ctk.CTkSwitch) else "label")
        var = opt("textvariable")
        node.update(kind=kind, text=str(var.get() if isinstance(var, tk.Variable) else opt("text", "")))
        if kind != "label":
            controls[key] = widget
        if kind == "switch":
            node["value"] = bool(widget.get())
        if opt("image"):
            node["image"] = int(opt("width", 100))
        for prop, target in [("fg_color", "bg"), ("text_color", "ink")]:
            value = color(opt(prop))
            if value:
                node[target] = value
        font = opt("font")
        if isinstance(font, ctk.CTkFont):
            node["size"] = abs(font.cget("size"))
            node["bold"] = font.cget("weight") == "bold"
    elif isinstance(widget, (ctk.CTkEntry, ctk.CTkTextbox)):
        controls[key] = widget
        if isinstance(widget, ctk.CTkEntry):
            node.update(kind="input", value=widget.get(), hint=opt("placeholder_text", ""),
                        secret=bool(opt("show", "")))
        else:
            node.update(kind="textarea", value=widget.get("1.0", "end-1c"), height=int(opt("height", 100)))
    elif isinstance(widget, (ctk.CTkOptionMenu, ctk.CTkSegmentedButton)):
        controls[key] = widget
        node.update(kind="select", options=list(opt("values")), value=str(widget.get()))
    elif isinstance(widget, ctk.CTkProgressBar):
        node.update(kind="progress", value=widget.get())
    elif isinstance(widget, ttk.Treeview):
        controls[key] = widget
        node.update(kind="table", headings=[widget.heading(c, "text") for c in widget["columns"]],
                    rows=[[i, list(widget.item(i, "values"))] for i in widget.get_children()],
                    value=list(widget.selection()), multi=widget["selectmode"]=="extended")
    elif isinstance(widget, tk.Canvas):
        node.update(kind="chart", shapes=[
            [widget.type(i), widget.coords(i), widget.itemcget(i, "fill"),
             widget.itemcget(i, "text") if widget.type(i) == "text" else ""]
            for i in widget.find_all() if widget.type(i) in ("text","line","rectangle")])
    else:
        return None
    if opt("state") == "disabled":
        node["disabled"] = True
    return node


class BrowserController(StudioApp):
    _web_controller = True

    def _own_dialog(self, win):
        # A Windows transient inherits the withdrawn state of its Tk owner.
        # Give the dialog the visible WebView2 owner instead.
        from ctypes import wintypes
        user = ctypes.windll.user32
        user.FindWindowW.argtypes = [wintypes.LPCWSTR, wintypes.LPCWSTR]
        user.FindWindowW.restype = wintypes.HWND
        host = user.FindWindowW(None, f"大肥鱼 · 采集工作台  {APP_VERSION}")
        if host:
            def mapped(event):
                if event.widget is win:
                    parent = user.GetParent(win.winfo_id())
                    setter = user.SetWindowLongPtrW
                    setter.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
                    setter(parent, -8, host)
                    win.lift()
            win.bind("<Map>", mapped, add="+")

    def __init__(self, startup_page):
        super().__init__(startup_page=startup_page)
        self.withdraw()
        self.title("采集控制器")
        self.controls = {}
        self.incoming = queue.SimpleQueue()
        self.last = None
        self.revision = 0
        self.running = True
        self.connected = False

    def snapshot(self):
        controls = {}
        dark = ctk.get_appearance_mode() == "Dark"
        page = self._active_page
        model = page_model(self.pages[page], controls, dark)
        self.controls = controls
        return dict(page=page, model=model, dark=dark, version=APP_VERSION,
                    pet=self.pet_status_var.get(), revision=self.revision)

    def send(self, message):
        self.proc.stdin.write(message + "\n")
        self.proc.stdin.flush()

    def dispatch(self, event):
        op = event.get("op")
        if op == "ready":
            self.connected = True
        elif op == "close":
            self._on_close()
            if self.running:
                self.send("KEEP")
        elif op == "nav":
            if event.get("page") in dict(self.NAV):
                self.show(event["page"])
        elif op in ("pet", "palette", "saveTemplate", "start", "petStatus"):
            {"pet": self._open_pet, "palette": self._command_palette,
             "saveTemplate": self._save_template, "start": self.start_run,
             "petStatus": self._refresh_pet_ui}[op]()
        elif op == "week" and self._active_page == "课程" and event.get("delta") in (-1, 1):
            self._plan_week_shift(event["delta"])
        else:
            w = self.controls.get(event.get("id"))
            if not w or not w.winfo_exists() or event.get("page") != self._active_page:
                return
            if not isinstance(w, (ttk.Treeview, ctk.CTkTabview)) and w.cget("state") == "disabled":
                return
            value = event.get("value", "")
            if op == "invoke" and isinstance(w, ctk.CTkButton):
                w.invoke()
            elif op == "invoke" and isinstance(w, ctk.CTkSwitch):
                w.toggle()
            elif op == "set" and isinstance(w, ctk.CTkEntry):
                var = w.cget("textvariable")
                if isinstance(var, tk.Variable):
                    var.set(value)
                else:
                    w.delete(0, "end")
                    w.insert(0, value)
            elif op == "set" and isinstance(w, ctk.CTkTextbox):
                w.delete("1.0", "end")
                w.insert("1.0", value)
            elif op == "set" and isinstance(w, ctk.CTkOptionMenu) and value in w.cget("values"):
                w._dropdown_callback(value)
            elif op == "set" and isinstance(w, ctk.CTkSegmentedButton) and value in w.cget("values"):
                w.set(value, from_button_callback=True)
            elif op == "tab" and isinstance(w, ctk.CTkTabview) and value in w._name_list:
                w.set(value)
            elif op in ("select", "open", "context") and isinstance(w, ttk.Treeview):
                if not isinstance(value, list) or any(not w.exists(i) for i in value):
                    return
                w.selection_set(value)
                if value:
                    w.focus(value[-1])
                if op == "open":
                    actions = [("res_tree",self._show_result_detail),("todo_tree",self._todo_toggle),
                               ("mat_tree",self._materials_open),("bookmark_tree",self._use_bookmark)]
                    for attr, action in actions:
                        if w is getattr(self,attr,None):
                            action()
                            break
                elif op == "context" and w is self.res_tree and value:
                    self._result_menu(value[-1], *self.winfo_pointerxy())
            elif op == "enter" and isinstance(w, ctk.CTkEntry):
                if w is getattr(self,"home_url",None):
                    self._home_start()
                elif w.cget("textvariable") is getattr(self,"inbox_var",None):
                    self._inbox_add()

    def destroy(self):
        self.running = False
        super().destroy()

    def pump(self):
        changed = False
        try:
            if self.proc.poll() is not None:
                if self.connected:
                    self._save_session()
                self.destroy()
                return
            for _ in range(80):
                if self.incoming.empty():
                    break
                event = self.incoming.get()
                self.revision = max(self.revision, int(event.get("seq", 0)))
                self.dispatch(event)
                if not self.running:
                    return
                changed = True
            now = time.monotonic()
            if self.connected and (changed or now >= self.refresh_at):
                payload = json.dumps(self.snapshot(), ensure_ascii=False, separators=(",",":"))
                if payload != self.last:
                    self.send(payload)
                    self.last = payload
                self.refresh_at = now + (.4 if self._busy() else 1)
        except (BrokenPipeError, OSError):
            if self.proc.poll() is not None:
                self.destroy()
                return
            LOG.exception("窗口通信失败")
        except Exception as exc:
            LOG.exception("工作台页面更新失败")
            self.send(json.dumps({"error":str(exc)}))
        self.after(25, self.pump)


def run(startup_page=None):
    app = BrowserController(startup_page)
    base = Path(sys.executable).parent if getattr(sys,"frozen",False) else Path(__file__).resolve().parent
    profile = base / "runtime" / "studio-webview"
    folder = ASSETS
    icon = resource_path("studio-icon.ico")
    if not getattr(sys, "frozen", False):
        import shutil
        folder = base / "studio-web-development"
        project = ASSETS.parents[1]
        script = project / "tools" / "build_studio_web.ps1"
        exe = folder / "StudioWindow.exe"
        if not exe.exists() or exe.stat().st_mtime < max(script.stat().st_mtime, (ASSETS/"StudioWindow.cs").stat().st_mtime):
            subprocess.run(["powershell", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(script),
                            "-OutputDir", str(folder), "-PythonExe", sys.executable], check=True,
                           creationflags=subprocess.CREATE_NO_WINDOW)
        for name in ("studio.html", "studio.css", "studio.js"):
            shutil.copy2(ASSETS/name, folder/name)
        icon = resource_path("tools/studio-icon.ico")
    args = [str(folder/"StudioWindow.exe"), f"大肥鱼 · 采集工作台  {APP_VERSION}",
            str(icon), str(profile), str(os.getpid())]
    proc = subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                            text=True, encoding="utf-8", creationflags=subprocess.CREATE_NO_WINDOW)
    app.proc = proc
    def read():
        for line in proc.stdout:
            try:
                item = json.loads(line)
                if isinstance(item,dict):
                    app.incoming.put(item)
            except ValueError:
                LOG.warning("忽略无法解析的窗口消息")
    threading.Thread(target=read,daemon=True).start()
    app.refresh_at=0
    app.after(10,app.pump)
    try:
        app.mainloop()
    finally:
        try:
            app.send("CLOSE")
        except OSError:
            pass
        # The GUI subsystem can report EINVAL when the host has already closed
        # its end, including a second flush during TextIOWrapper.close().
        try:
            proc.stdin.close()
        except OSError:
            pass
        try:
            proc.wait(timeout=4)
        except subprocess.TimeoutExpired:
            proc.terminate()
    if proc.returncode == 2:
        raise RuntimeError("采集工作台 WebView2 初始化失败")
    return 0
