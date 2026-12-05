"""Small Windows entry helpers; no GUI imports before single-instance check."""
import ctypes
from ctypes import wintypes


def matches_window(title, kind):
    if kind == 'pet':
        return title == '大肥鱼桌宠'
    return title.startswith(('大肥鱼 · 采集工作台', '大肥鱼工作台', 'UniScraper 万能爬虫'))


def activate(kind):
    user = ctypes.windll.user32
    user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
    user.IsWindowVisible.argtypes = [wintypes.HWND]
    found = []
    callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    def visit(hwnd, _):
        title = ctypes.create_unicode_buffer(256)
        user.GetWindowTextW(hwnd, title, 256)
        if user.IsWindowVisible(hwnd) and matches_window(title.value, kind):
            found.append(hwnd)
        return True
    user.EnumWindows(callback(visit), 0)
    if not found:
        return False
    user.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user.SetForegroundWindow.argtypes = [wintypes.HWND]
    user.ShowWindow(found[0], 9)
    user.SetForegroundWindow(found[0])
    return True


def instance_lock(kind):
    kernel = ctypes.WinDLL('kernel32', use_last_error=True)
    kernel.CreateMutexW.argtypes = [ctypes.c_void_p, wintypes.BOOL, wintypes.LPCWSTR]
    kernel.CreateMutexW.restype = wintypes.HANDLE
    handle = kernel.CreateMutexW(None, False, 'Local\\DaFeiYu.' + kind)
    if not handle:
        raise ctypes.WinError(ctypes.get_last_error())
    return handle, ctypes.get_last_error() != 183


def release_lock(handle):
    kernel = ctypes.windll.kernel32
    kernel.CloseHandle.argtypes = [wintypes.HANDLE]
    kernel.CloseHandle(handle)
