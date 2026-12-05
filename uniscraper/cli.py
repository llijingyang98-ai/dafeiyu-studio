# -*- coding: utf-8 -*-
"""UniScraper 命令行入口。"""
import argparse
import json
import logging
import os
import re
import sys
from datetime import datetime
from pathlib import Path
from urllib.parse import urlsplit

from . import __version__
from .core.crawl import Crawler
from .core.logs import setup_file_logging
from .core.extract import extract_page
from .core.http import FetchError, Fetcher
from .core.media import download_pages_media
from .core.output import download_images, export
from .core.plugins import Context, PluginError, PluginManager, SkipPage
from .core.render import maybe_render
from .core.state import IncrementalState

log = logging.getLogger("uniscraper.cli")


def _fix_console():
    # 重定向到文件时避免 GBK 编码报错
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _plugin_dir(args) -> str:
    if getattr(args, "plugins", None):
        return args.plugins
    env = os.environ.get("UNISCRAPE_PLUGINS")
    if env:
        return env
    if Path("plugins").is_dir():
        return str(Path("plugins").resolve())
    return str(Path(__file__).resolve().parent.parent / "plugins")


def _make_fetcher(args) -> Fetcher:
    cookies = None
    cpath = getattr(args, "cookies", None)
    if cpath:
        try:
            cookies = json.loads(Path(cpath).read_text(encoding="utf-8"))
            if not isinstance(cookies, dict):
                raise ValueError("内容不是 JSON 对象")
        except Exception as e:
            raise SystemExit(f"cookies 文件读取失败（应为 {{\"名\": \"值\"}} 格式）：{e}")
    return Fetcher(
        timeout=args.timeout,
        retries=args.retries,
        delay=args.delay,
        insecure=getattr(args, "insecure", False),
        proxy=getattr(args, "proxy", None),
        extra_headers={"User-Agent": args.ua} if getattr(args, "ua", None) else None,
        trust_env=not getattr(args, "no_env_proxy", False),
        cookies=cookies,
    )


def _make_pm(args) -> PluginManager:
    pm = PluginManager(_plugin_dir(args))
    pm.discover()
    return pm


def _default_out(url: str) -> str:
    host = re.sub(r"[^\w.-]+", "_", urlsplit(url).netloc) or "site"
    ts = datetime.now().strftime("%Y%m%d_%H%M%S")
    return str(Path("output") / f"{host}_{ts}")


def _download_kinds(args):
    """下载类别开关统一解析，返回 (kinds, any_file)。"""
    if getattr(args, "download_any_file", False):
        return None, True
    kinds = [k for k, on in (("video", getattr(args, "download_media", False)),
                             ("audio", getattr(args, "download_media", False)),
                             ("file", getattr(args, "download_files", False))) if on]
    return (kinds or None), False


def _fields(args):
    raw = getattr(args, "fields", None)
    if not raw:
        return None
    return [f.strip() for f in raw.split(",") if f.strip()] or None


def _print_page(page):
    print(f"标题：{page.get('title') or '(无)'}")
    print(f"地址：{page.get('final_url') or page.get('url')}  状态：{page.get('status')}")
    print(f"正文：{len(page.get('text') or '')} 字 | 链接 {len(page.get('links') or [])} 条 | "
          f"图片 {len(page.get('images') or [])} 张 | 表格 {len(page.get('tables') or [])} 个")
    for w in page.get("warnings") or []:
        print(f"警告：{w}")
    if page.get("data"):
        print("插件抽取的结构化数据：")
        print(json.dumps(page["data"], ensure_ascii=False, indent=2, default=str))


def _print_saved(paths, out):
    print(f"\n已输出到 {out}")
    for p in paths[:12]:
        print(f"  {p}")
    if len(paths) > 12:
        print(f"  …共 {len(paths)} 个文件")


def cmd_grab(args) -> int:
    fetcher = _make_fetcher(args)
    pm = _make_pm(args)
    pm.ctx = Context(opts=vars(args))
    fetcher.pre_request = lambda req: pm.emit("before_request", req["url"], req)
    try:
        fr = fetcher.fetch(args.url)
    except FetchError as e:
        pm.emit("on_error", e.url, e)
        log.error("抓取失败：%s", e)
        out_err = args.out or _default_out(args.url)
        export([], out_err, "json", errors=[(e.url, str(e)[:120])])
        return 1
    try:
        pm.emit("after_response", fr.final_url, fr)
    except SkipPage:
        log.info("插件跳过了该页面")
        return 1
    page = extract_page(fr, include_html=args.save_html)
    page = maybe_render(page, page["final_url"], getattr(args, "render", "never"))
    pm.emit("extract", page["final_url"], page, fr.text)
    pm.emit("on_result", page["final_url"], page)
    out = args.out or _default_out(args.url)
    if getattr(args, "download_assets", False):
        download_images([page], fetcher, out)
    if getattr(args, "download_media", False) or getattr(args, "download_files", False) \
            or getattr(args, "download_any_file", False):
        kinds, any_file = _download_kinds(args)
        download_pages_media([page], fetcher, out, limit=args.media_limit,
                             track=args.media_track, kinds=kinds,
                             any_file=any_file, max_mb=args.media_max_mb)
    paths = export([page], out, args.format, args.save_html,
                   fields=_fields(args))
    _print_page(page)
    _print_saved(paths, out)
    return 0


def cmd_crawl(args) -> int:
    fetcher = _make_fetcher(args)
    pm = _make_pm(args)
    state = None
    if getattr(args, "incremental", False):
        state = IncrementalState(args.state or "data/state.db")
        log.info("增量模式：状态库已有 %d 条记录", state.count())
    crawler = Crawler(
        fetcher, pm,
        depth=args.depth, max_pages=args.max_pages,
        same_domain=not args.any_domain, respect_robots=not args.no_robots,
        follow_next=args.follow_next,
        include=args.include or None, exclude=args.exclude or None,
        workers=args.workers, state=state, render=args.render,
        include_html=args.save_html,
    )
    fetcher.pre_request = lambda req: pm.emit("before_request", req["url"], req)
    try:
        if args.sitemap:
            results = crawler.crawl_sitemap(args.url)
        else:
            results = crawler.crawl(args.url)
    finally:
        if state:
            state.close()
    errors = list(getattr(crawler, "errors", []))
    if not results:
        if errors:  # 全部失败也要留失败清单，便于重试
            from .core.output import export_failed
            export_failed(errors, args.out or _default_out(args.url))
        log.error("一页都没抓到。检查 URL/网络；若被 robots 拦截或目标站需要 JS，"
                  "加 -v 看详细日志；增量模式下可能全部页面都抓过了")
        return 1
    out = args.out or _default_out(args.url)
    if args.download_assets:
        download_images(results, fetcher, out)
    if getattr(args, "download_media", False) or getattr(args, "download_files", False) \
            or getattr(args, "download_any_file", False):
        kinds, any_file = _download_kinds(args)
        download_pages_media(results, fetcher, out, limit=args.media_limit,
                             track=args.media_track, kinds=kinds,
                             any_file=any_file, max_mb=args.media_max_mb)
    paths = export(results, out, args.format, args.save_html, fields=_fields(args),
                   errors=errors)
    print(f"\n共抓取 {len(results)} 页")
    if errors:
        print(f"失败 {len(errors)} 项，清单：{Path(out) / 'failed.txt'}")
    if state:
        print(f"增量状态库累计 {IncrementalState(args.state or 'data/state.db').count()} 条")
    _print_saved(paths, out)
    return 0


def cmd_plugin(args) -> int:
    pm = PluginManager(_plugin_dir(args))
    act, target = args.action, args.target
    if act == "market":
        from .core.market import load_index
        src = target or str(Path(__file__).resolve().parent.parent / "marketplace")
        try:
            label, entries = load_index(src)
        except Exception as e:
            print(f"市场读取失败：{e}")
            return 1
        print(f"市场：{label}（{len(entries)} 个插件）")
        for it in entries:
            print(f"  {it['name']} v{it['version']}  {it['description']}")
        print("安装：plugin install <条目url> 或在 GUI\"市场\"页一键安装")
        return 0
    if act == "list":
        pm.discover()
        if not pm.plugins:
            print(f"插件目录 {pm.dir} 里还没有插件。用 `plugin new <名字>` 创建一个试试。")
            return 0
        for pl in pm.plugins.values():
            state = "启用" if pl.enabled else "停用"
            print(f"[{state}] {pl.name} v{pl.version}  钩子:{','.join(pm.hooks_of(pl)) or '无'}  "
                  f"{pl.description}")
        return 0
    if act in ("install", "new") and not target:
        print(f"用法：plugin {act} <{'来源(URL/路径/zip)' if act == 'install' else '插件名'}>")
        return 2
    if act == "new":
        try:
            p = pm.new(target)
        except PluginError as e:
            print(f"创建失败：{e}")
            return 1
        print(f"已创建插件模板：{p}")
        print("编辑 MANIFEST 和钩子函数，然后 `plugin list` 确认加载。")
        return 0
    if act == "install":
        try:
            found = pm.install(target)
        except (PluginError, Exception) as e:
            print(f"安装失败：{e}")
            return 1
        for pl in found:
            print(f"已安装并启用：{pl.name} v{pl.version}（{pl.path}）")
        return 0
    # 以下操作都需要已存在的插件名
    pm.discover()
    if not target:
        print("用法：plugin <action> <插件名>")
        return 2
    if act == "info":
        pl = pm.plugins.get(target)
        if not pl:
            print(f"没有找到插件：{target}")
            return 1
        print(f"名称：{pl.name}\n版本：{pl.version}\n作者：{pl.author or '(未填)'}\n"
              f"说明：{pl.description or '(未填)'}")
        print(f"生效范围：{pl.match or '所有网站'}")
        print(f"文件：{pl.path}")
        print(f"钩子：{', '.join(pm.hooks_of(pl)) or '无'}")
        print(f"状态：{'启用' if pl.enabled else '停用'}")
        return 0
    if act == "remove":
        try:
            pm.remove(target)
        except PluginError as e:
            print(f"删除失败：{e}")
            return 1
        print(f"已删除插件：{target}")
        return 0
    if act in ("enable", "disable"):
        try:
            pm.set_enabled(target, act == "enable")
        except PluginError as e:
            print(f"操作失败：{e}")
            return 1
        print(f"已{'启用' if act == 'enable' else '停用'}：{target}")
        return 0
    return 2


def cmd_selftest(args) -> int:
    root = Path(__file__).resolve().parent.parent
    tests = root / "tests"
    if not tests.is_dir():
        print("找不到 tests 目录（自检需要项目完整文件）")
        return 1
    import unittest
    print("== 内置自检：本地测试服务器，不访问外网 ==")
    suite = unittest.defaultTestLoader.discover(str(tests), pattern="test_*.py")
    result = unittest.TextTestRunner(verbosity=2).run(suite)
    ok = result.wasSuccessful()
    if args.online:
        print("\n== 联网冒烟测试（example.com） ==")
        try:
            f = Fetcher(timeout=15, retries=1)
            fr = f.fetch("https://example.com/")
            good = fr.status == 200 and "Example" in fr.text
            print("通过" if good else "未通过：页面内容不符合预期")
            ok = ok and good
        except Exception as e:
            print(f"未通过：{e}")
            ok = False
    print("\n自检结果：" + ("全部通过" if ok else "存在失败"))
    return 0 if ok else 1


def build_parser():
    p = argparse.ArgumentParser(
        prog="uniscraper",
        description="UniScraper —— 通用网页爬虫（自动正文抽取 + 插件系统）",
        epilog="示例：python main.py grab https://example.com --format md\n"
               "      python main.py crawl https://books.toscrape.com/ --max-pages 5 --format all\n"
               "      python main.py plugin list",
        formatter_class=argparse.RawDescriptionHelpFormatter,
    )
    p.add_argument("-v", "--verbose", action="store_true", help="显示调试日志")
    p.add_argument("--version", action="version", version=f"UniScraper {__version__}")
    p.add_argument("--plugins", help="插件目录（默认 ./plugins）")
    sub = p.add_subparsers(dest="cmd")

    def add_fetch_args(sp, delay_default):
        sp.add_argument("--timeout", type=float, default=15, help="请求超时秒数")
        sp.add_argument("--retries", type=int, default=3, help="失败重试次数")
        sp.add_argument("--delay", type=float, default=delay_default, help="请求间隔秒数")
        sp.add_argument("--proxy", help="HTTP(S) 代理，如 http://127.0.0.1:7890")
        sp.add_argument("--no-env-proxy", action="store_true",
                        help="忽略环境变量/系统代理（系统代理残留会导致 SSL 报错时用）")
        sp.add_argument("--insecure", action="store_true", help="不校验 HTTPS 证书")
        sp.add_argument("--ua", help="自定义 User-Agent")
        sp.add_argument("--cookies", help="cookies JSON 文件（{\"名\": \"值\"}）")
        sp.add_argument("--render", default="never", choices=["never", "auto", "always"],
                        help="JS 渲染模式：auto=静态正文太短时自动用无头浏览器重抓（需 playwright）")

    def add_asset_args(sp):
        sp.add_argument("--download-assets", action="store_true",
                        help="把页面图片下载到输出目录 assets/ 下")
        sp.add_argument("--download-media", action="store_true",
                        help="下载页面里的视频/音频（mp4 直链 + m3u8/mpd 流，自动用 ffmpeg）")
        sp.add_argument("--download-files", action="store_true",
                        help="下载页面里的各类文件（PDF/Office/压缩包/APK 等）")
        sp.add_argument("--download-any-file", action="store_true",
                        help="任意文件模式：不限扩展名，自动探测链接，是文件就下")
        sp.add_argument("--media-track", default="both", choices=["both", "video", "audio"],
                        help="视频轨道：both=完整 / video=只要画面 / audio=只要声音（分轨需 ffmpeg）")
        sp.add_argument("--media-limit", type=int, default=50,
                        help="单次最多下载媒体文件数（默认 50）")
        sp.add_argument("--media-max-mb", type=int, default=2048,
                        help="单个媒体/文件大小上限 MB（默认 2048）")

    g = sub.add_parser("grab", help="抓取单个页面并解析输出")
    g.add_argument("url")
    g.add_argument("--format", default="md",
                   choices=["json", "jsonl", "csv", "md", "xlsx", "report", "zip", "all"],
                   help="输出格式（默认 md）")
    g.add_argument("--out", help="输出目录（默认 output/<站点>_<时间>）")
    g.add_argument("--save-html", action="store_true", help="同时保存原始 HTML")
    g.add_argument("--fields", help="表格导出字段（逗号分隔，如 url,title,text；仅 csv/xlsx 生效）")
    add_asset_args(g)
    add_fetch_args(g, delay_default=0)
    g.set_defaults(func=cmd_grab)

    c = sub.add_parser("crawl", help="从入口 URL 开始爬取同站多页")
    c.add_argument("url")
    c.add_argument("--depth", type=int, default=1, help="跟随站内链接层数（默认 1）")
    c.add_argument("--max-pages", type=int, default=20, help="最多抓取页数（默认 20）")
    c.add_argument("--any-domain", action="store_true", help="允许爬到其他域名（默认仅同站）")
    c.add_argument("--no-robots", action="store_true", help="忽略 robots.txt（请遵守目标站规则）")
    c.add_argument("--follow-next", action="store_true", help="跟随 rel=next 翻页链接")
    c.add_argument("--include", action="append", metavar="REGEX",
                   help="只抓 URL 匹配该正则的页面（可多次）")
    c.add_argument("--exclude", action="append", metavar="REGEX",
                   help="跳过 URL 匹配该正则的页面（可多次）")
    c.add_argument("--workers", type=int, default=1, help="并发抓取线程数（默认 1，全局仍按 --delay 限速）")
    c.add_argument("--sitemap", action="store_true",
                   help="sitemap 模式：把入口 URL 当作 sitemap.xml 解析并抓取其中页面")
    c.add_argument("--incremental", action="store_true",
                   help="增量模式：跳过状态库里已抓过的 URL")
    c.add_argument("--state", default="data/state.db", help="增量状态库路径（默认 data/state.db）")
    c.add_argument("--format", default="json",
                   choices=["json", "jsonl", "csv", "md", "xlsx", "report", "zip", "all"],
                   help="输出格式（默认 json）")
    c.add_argument("--out", help="输出目录（默认 output/<站点>_<时间>）")
    c.add_argument("--save-html", action="store_true", help="同时保存原始 HTML")
    c.add_argument("--fields", help="表格导出字段（逗号分隔，如 url,title,text；仅 csv/xlsx 生效）")
    add_asset_args(c)
    add_fetch_args(c, delay_default=1.0)
    c.set_defaults(func=cmd_crawl)

    pl = sub.add_parser("plugin", help="插件管理：list/install/new/remove/enable/disable/info/market")
    pl.add_argument("action",
                    choices=["list", "install", "new", "remove", "enable", "disable",
                             "info", "market"])
    pl.add_argument("target", nargs="?",
                    help="install: 来源(URL/.py/目录/zip)；market: 市场来源(目录/index.json/URL，默认内置市场)；其他: 插件名")
    pl.set_defaults(func=cmd_plugin)

    st = sub.add_parser("selftest", help="运行内置自检（本地测试服务器）")
    st.add_argument("--online", action="store_true", help="附加联网冒烟测试")
    st.set_defaults(func=cmd_selftest)
    return p


def main(argv=None) -> int:
    _fix_console()
    logging.basicConfig(level=logging.INFO, format="%(levelname).1s %(message)s")
    try:
        setup_file_logging(Path("data") / "logs")
    except Exception:
        pass
    args = build_parser().parse_args(argv)
    if args.verbose:
        logging.getLogger().setLevel(logging.DEBUG)
    if not hasattr(args, "func"):
        build_parser().print_help()
        return 2
    try:
        return args.func(args)
    except KeyboardInterrupt:
        print("\n已中断")
        return 130


if __name__ == "__main__":
    sys.exit(main())
