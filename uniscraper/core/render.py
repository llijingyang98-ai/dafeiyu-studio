# -*- coding: utf-8 -*-
"""JS 渲染抓取（可选增强，需要 playwright + chromium）。

安装方法：
    pip install playwright
    set PLAYWRIGHT_BROWSERS_PATH=D:\你的浏览器目录   （可选，默认装到用户目录）
    python -m playwright install chromium

未安装时 available() 返回 False，爬虫自动回退静态抓取，不影响其它功能。
"""
import logging
import os
from pathlib import Path

from .extract import extract_page
from .http import DEFAULT_UA, FetchResult

log = logging.getLogger("uniscraper.render")


def browser_cookies(fetcher):
    cookies = []
    for c in fetcher.session.cookies:
        if c.is_expired():
            continue
        item = {"name": c.name, "value": c.value, "domain": c.domain,
                "path": c.path or "/", "secure": c.secure}
        if c.expires:
            item["expires"] = c.expires
        if c.domain:
            cookies.append(item)
    return cookies


def browsers_dir():
    """找一个存在的 playwright 浏览器目录。"""
    candidates = []
    env = os.environ.get("PLAYWRIGHT_BROWSERS_PATH")
    if env:
        candidates.append(Path(env))
    local = os.environ.get("LOCALAPPDATA")
    if local:
        candidates.append(Path(local) / "ms-playwright")
    candidates.append(Path("pw-browsers"))
    for c in candidates:
        try:
            if c.is_dir() and any(c.iterdir()):
                return c
        except OSError:
            continue
    return None


def available():
    try:
        import playwright  # noqa: F401
    except ImportError:
        return False
    return browsers_dir() is not None or any(p.exists() for p in system_browsers())


def system_browsers():
    return [Path(os.environ.get("PROGRAMFILES(X86)", "C:/Program Files (x86)")) /
            "Microsoft/Edge/Application/msedge.exe",
            Path(os.environ.get("PROGRAMFILES", "C:/Program Files")) /
            "Google/Chrome/Application/chrome.exe"]


def launch_browser(playwright, headless=True):
    for executable in system_browsers():
        if executable.exists():
            return playwright.chromium.launch(executable_path=str(executable), headless=headless)
    return playwright.chromium.launch(headless=headless)


def render_fetch(url, timeout_ms=20000, settle_ms=1200, cookies=None):
    """用无头 Chromium 拿 JS 渲染后的 HTML，包装成 FetchResult。"""
    from playwright.sync_api import sync_playwright

    found = browsers_dir()
    if found and not os.environ.get("PLAYWRIGHT_BROWSERS_PATH"):
        os.environ["PLAYWRIGHT_BROWSERS_PATH"] = str(found)
    with sync_playwright() as p:
        browser = launch_browser(p)
        try:
            context = browser.new_context(user_agent=DEFAULT_UA)
            if cookies:
                context.add_cookies(cookies)
            page = context.new_page()
            resp = page.goto(url, timeout=timeout_ms, wait_until="domcontentloaded")
            page.wait_for_timeout(settle_ms)  # 等 XHR/懒加载稳定
            html = page.content()
            status = resp.status if resp else 200
            final = page.url
        finally:
            browser.close()
    return FetchResult(url, final, status,
                       {"Content-Type": "text/html; charset=utf-8"},
                       html.encode("utf-8"), "utf-8", 0.0)


def maybe_render(page, url, mode, cookies=None):
    """按模式决定是否用 JS 渲染重抓。

    mode: never=不用；auto=静态正文太短时自动补一次；always=总是渲染。
    失败一律回退静态结果，不影响主流程。
    """
    if mode in (None, "never"):
        return page
    if mode == "auto" and len(page.get("text") or "") >= 80:
        return page
    if not available():
        if mode == "always":
            log.warning("未安装 playwright，无法 JS 渲染（pip install playwright "
                        "&& python -m playwright install chromium）")
        return page
    try:
        fr = render_fetch(url, cookies=cookies) if cookies else render_fetch(url)
        page2 = extract_page(fr)
        if len(page2.get("text") or "") > len(page.get("text") or ""):
            page2["rendered"] = True
            page2["url"] = page.get("url", fr.url)
            log.info("JS 渲染抓取成功（正文 %d 字）：%s",
                     len(page2.get("text") or ""), url)
            return page2
        log.info("JS 渲染后正文没有变多，沿用静态结果：%s", url)
    except Exception as e:
        log.warning("JS 渲染失败（回退静态结果）：%s", e)
    return page
