"""按网站保存交互登录会话，使用 Windows 当前用户加密。"""
import ctypes
import json
import os
import time
import hashlib
from urllib.parse import urlsplit
from ctypes import wintypes

from pathlib import Path

import requests


def is_bilibili(host):
    return host == "bilibili.com" or host.endswith(".bilibili.com")


def scoped_cookies(cookies, host="www.bilibili.com"):
    return [c for c in cookies if c.get("domain") and
            (host == c["domain"].lstrip(".") or
             host.endswith("." + c["domain"].lstrip(".")))]


def login_path(root, url):
    host = (urlsplit(url).hostname or "").lower()
    if not host or urlsplit(url).scheme not in ("https", "http"):
        raise ValueError("请先输入有效的网站网址")
    if is_bilibili(host):
        host = "www.bilibili.com"
    return root / "data" / "accounts" / (hashlib.sha256(host.encode()).hexdigest()[:24] + ".bin")


def _crypt(data, decrypt=False):
    if os.name != "nt":
        raise RuntimeError("登录状态加密目前仅支持 Windows")

    class Blob(ctypes.Structure):
        _fields_ = [("size", wintypes.DWORD), ("data", ctypes.POINTER(ctypes.c_ubyte))]

    buf = ctypes.create_string_buffer(data)
    source = Blob(len(data), ctypes.cast(buf, ctypes.POINTER(ctypes.c_ubyte)))
    target = Blob()
    fn = ctypes.windll.crypt32.CryptUnprotectData if decrypt else ctypes.windll.crypt32.CryptProtectData
    if not fn(ctypes.byref(source), None, None, None, None, 1, ctypes.byref(target)):
        raise RuntimeError("无法读取或保存本机加密登录状态，请重新登录")
    try:
        return ctypes.string_at(target.data, target.size)
    finally:
        ctypes.windll.kernel32.LocalFree(target.data)


def save_login(path, cookies, name, host="www.bilibili.com"):
    payload = json.dumps({"cookies": scoped_cookies(cookies, host), "name": name, "host": host}).encode("utf-8")
    encrypted = _crypt(payload)
    path.parent.mkdir(parents=True, exist_ok=True)
    temp = path.with_suffix(".tmp")
    temp.write_bytes(encrypted)
    temp.replace(path)


def load_login(path):
    if not path.exists():
        return {"cookies": [], "name": ""}
    return json.loads(_crypt(path.read_bytes(), decrypt=True))


def apply_cookies(session, cookies):
    for c in cookies:
        expiry = c.get("expires", -1)
        if expiry > 0 and expiry <= time.time():
            continue
        session.cookies.set(c["name"], c["value"], domain=c["domain"],
                            path=c.get("path", "/"), secure=c.get("secure", False),
                            expires=int(expiry) if expiry > 0 else None)


def verify_login(cookies):
    from .http import DEFAULT_UA
    with requests.Session() as session:
        session.trust_env = False
        session.headers.update({"User-Agent": DEFAULT_UA, "Referer": "https://www.bilibili.com/"})
        apply_cookies(session, cookies)
        response = session.get("https://api.bilibili.com/x/web-interface/nav", timeout=12)
        response.raise_for_status()
        data = response.json()
        user = data.get("data") or {}
        if data.get("code") == 0 and user.get("isLogin"):
            return user.get("uname") or "B站用户"
    return None


def browser_login(path, stop, notify, url="https://www.bilibili.com", confirmed=None):
    """运行在工作线程；用户自行在官方页面登录。"""
    from playwright.sync_api import sync_playwright
    from .render import launch_browser

    with sync_playwright() as p:
        browser = launch_browser(p, headless=False)
        try:
            context = browser.new_context()
            try:
                saved = load_login(path)["cookies"]
            except Exception:
                saved = []
            if saved:
                context.add_cookies(saved)
            host = urlsplit(url).hostname or ""
            bili = is_bilibili(host)
            if bili:
                host = "www.bilibili.com"
            page = context.new_page()
            page.goto("https://passport.bilibili.com/login" if bili else url,
                      wait_until="domcontentloaded", timeout=30000)
            notify("请在浏览器登录；B站自动确认，其他网站完成后点“我已完成登录”")
            deadline = time.monotonic() + 300
            while not stop.is_set() and time.monotonic() < deadline and context.pages:
                cookies = scoped_cookies(context.cookies(), host)
                if not bili and confirmed is not None and confirmed.is_set():
                    if not cookies:
                        raise RuntimeError("未找到该网站的会话状态；该站可能不使用 cookies 登录")
                    if stop.is_set():
                        return None
                    save_login(path, cookies, host, host)
                    return host
                if bili and any(c["name"] == "SESSDATA" for c in cookies):
                    try:
                        name = verify_login(cookies)
                    except requests.RequestException:
                        name = None
                    if name:
                        if stop.is_set():
                            return None
                        save_login(path, cookies, name)
                        return name
                page.wait_for_timeout(1500)
            return None
        finally:
            browser.close()


def session_status(path, soon_days=7):
    """读取登录文件，返回 {"name", "host", "state", "expires_in_days"}。

    state：none=无记录；expired=全部 cookie 已过期（或无法解密）；
    soon=7 天内到期；ok=正常。过期时间按最早过期的 cookie 估算。
    """
    try:
        data = load_login(path)
    except Exception:
        return {"name": "", "host": "", "state": "expired", "expires_in_days": 0.0}
    cookies = [c for c in data.get("cookies") or []
               if isinstance(c.get("expires"), (int, float)) and c["expires"] > 0]
    name, host = data.get("name") or "", data.get("host") or ""
    if not cookies:
        return {"name": name, "host": host, "state": "expired", "expires_in_days": 0.0}
    days = (min(c["expires"] for c in cookies) - time.time()) / 86400
    state = "expired" if days <= 0 else ("soon" if days <= soon_days else "ok")
    return {"name": name, "host": host, "state": state,
            "expires_in_days": round(max(days, 0.0), 1)}


def saved_session_state(root, url, soon_days=7):
    """抓取前预检：目标网址已保存登录的状态。state：none=没保存过；其余同 session_status。"""
    try:
        path = login_path(root, url)
    except ValueError:
        return {"state": "none", "name": "", "host": "", "expires_in_days": 0.0}
    if not path.exists():
        return {"state": "none", "name": "", "host": "", "expires_in_days": 0.0}
    info = session_status(path, soon_days=soon_days)
    info.setdefault("state", "none")
    return info


def list_saved_logins(root, soon_days=7):
    """列出全部已保存登录：站点/用户名/状态/剩余天数/文件路径。"""
    accounts = Path(root) / "data" / "accounts"
    rows = []
    if accounts.is_dir():
        for file in sorted(accounts.glob("*.bin")):
            info = session_status(file, soon_days=soon_days)
            rows.append({"file": str(file),
                         "host": info.get("host") or file.stem,
                         "name": info.get("name") or "",
                         "state": info.get("state", "none"),
                         "expires_in_days": info.get("expires_in_days", 0.0)})
    return rows
