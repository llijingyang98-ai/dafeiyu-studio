# -*- coding: utf-8 -*-
"""环境体检：一键诊断网络、代理、关键组件，输出 (名称, 是否正常, 详情) 列表。"""
import logging
from pathlib import Path

import requests

log = logging.getLogger("uniscraper.diagnose")


def _has_module(name):
    try:
        __import__(name)
        return True
    except ImportError:
        return False


def run_checks(output_dir=None, data_dir=None, fetch_timeout=8):
    """返回 [(名称, ok, 详情)]；不抛异常，任何一项失败都只是标记。"""
    checks = []

    # 1. 系统代理（环境变量 + Windows 注册表）
    try:
        proxies = requests.utils.get_environ_proxies("https://example.com")
    except Exception:
        proxies = {}
    sys_proxy = proxies.get("https") or proxies.get("http")
    checks.append(("系统代理", bool(sys_proxy), str(sys_proxy) if sys_proxy else "未设置（直连）"))

    # 2. 直连测试（强制绕过代理）
    from .http import Fetcher
    for name, url in (("外网直连 example.com", "https://example.com/"),
                      ("国内直连 baidu.com", "https://www.baidu.com/")):
        try:
            f = Fetcher(timeout=fetch_timeout, retries=0, trust_env=False)
            r = f.fetch(url)
            checks.append((name, r.status == 200, f"HTTP {r.status}"))
        except Exception as e:
            checks.append((name, False, str(e)[:90]))

    # 3. 经系统代理连通（设置了代理才测）
    if sys_proxy:
        try:
            f = Fetcher(timeout=fetch_timeout, retries=0, trust_env=True)
            r = f.fetch("https://www.baidu.com/")
            checks.append(("经系统代理连通", r.status == 200, f"HTTP {r.status}"))
        except Exception:
            checks.append(("经系统代理连通", False,
                           "代理不通：抓取页请保持\"绕过系统代理\"开启"))

    # 4. 关键组件
    from .media import ffmpeg_path
    from .render import available as render_available
    ff = ffmpeg_path()
    checks.append(("ffmpeg（视频合成/分轨）", bool(ff), str(ff) if ff else "未安装：mp4直链仍可下"))
    checks.append(("playwright+chromium（JS渲染）", render_available(),
                   "已就绪" if render_available() else "未安装（可选）"))
    has_xlsx = _has_module("openpyxl")
    checks.append(("openpyxl（Excel导出）", has_xlsx,
                   "已就绪" if has_xlsx else "未安装"))
    has_br = _has_module("brotli")
    checks.append(("brotli（压缩加速）", has_br,
                   "已就绪" if has_br else "未安装"))
    has_np = _has_module("numpy")
    checks.append(("numpy（数据统计）", has_np,
                   "已就绪" if has_np else "未安装"))
    has_pil = _has_module("PIL")
    checks.append(("Pillow（图像处理）", has_pil,
                   "已就绪" if has_pil else "未安装"))
    has_lxml = _has_module("lxml") and _has_module("bs4")
    checks.append(("bs4+lxml（网页解析）", has_lxml,
                   "已就绪" if has_lxml else "未安装：插件解析会失效"))
    has_winotify = _has_module("winotify")
    checks.append(("winotify（桌面通知）", has_winotify,
                   "已就绪" if has_winotify else "未安装（可选）"))

    # 5. 数据目录体量（None 跳过；不存在视为"尚未生成"而非故障）
    for label, d in (("输出目录 output", output_dir), ("数据目录 data", data_dir)):
        if d is None:
            continue
        try:
            p = Path(d)
            if p.is_dir():
                size = sum(f.stat().st_size for f in p.rglob("*") if f.is_file())
                checks.append((label, True, f"{size / 1048576:.1f} MB"))
            else:
                checks.append((label, True, "尚未生成"))
        except Exception as e:
            checks.append((label, False, str(e)[:60]))
    return checks
