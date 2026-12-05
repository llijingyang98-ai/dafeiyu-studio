"""Connect Tk's completed layout to the Windows resize preview."""
import ctypes
import logging
from functools import wraps
from ctypes import wintypes
from pathlib import Path


def complete_page(method):
    @wraps(method)
    def wrapped(root, *args, **kwargs):
        preview = getattr(root, "_resize_preview", None)
        held = preview and preview.api.hold(preview.hwnd)
        try:
            return method(root, *args, **kwargs)
        finally:
            if held:
                try:
                    root.update_idletasks()
                finally:
                    preview.finish_layout()
    return wrapped


class ResizePreview:
    @classmethod
    def install(cls, root):
        try:
            api = ctypes.WinDLL(str(Path(__file__).with_name("studio_paint.dll")))
        except OSError as exc:
            logging.getLogger("uniscraper").warning("窗口绘制组件加载失败：%s", exc)
            return
        parent = ctypes.windll.user32.GetParent
        parent.argtypes, parent.restype = [wintypes.HWND], wintypes.HWND
        hwnd = parent(root.winfo_id())
        api.install.argtypes = api.hold.argtypes = api.reveal.argtypes = [wintypes.HWND]
        api.reveal.restype = None
        if not api.install(hwnd):
            return
        preview = cls()
        preview.api, preview.hwnd, preview.root = api, hwnd, root
        root._resize_preview = preview
        # The toplevel bind tag also receives every child's Configure. Filter in Tcl.
        command = root.register(preview.finish_layout)
        root.tk.call("bind", root._w, "<Configure>", root.tk.call("bind", root._w, "<Configure>") +
                     '\nif {"%W" eq "' + root._w + '"} {after idle ' + command + '}')

    def finish_layout(self):
        self.api.reveal(self.hwnd)

