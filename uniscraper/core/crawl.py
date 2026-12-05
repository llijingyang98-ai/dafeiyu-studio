# -*- coding: utf-8 -*-
"""多页爬取调度：同域广度优先 + robots.txt + rel=next 翻页 + 并发 + 增量 + sitemap。"""
import logging
import re
import threading
import time
import xml.etree.ElementTree as ET
from collections import deque
from concurrent.futures import ThreadPoolExecutor, as_completed
from urllib import robotparser
from urllib.parse import urldefrag, urlsplit

from .extract import extract_page
from .http import FetchCancelled, FetchError
from .plugins import Context, SkipPage
from .render import maybe_render, browser_cookies

log = logging.getLogger("uniscraper.crawl")

SCHEMES = ("http://", "https://")
# 这些扩展名的链接是资源，不应作为网页抓取（由媒体下载通道处理）
from .extract import FILE_EXTS, MEDIA_EXTS, STREAM_FMT  # noqa: E402
SKIP_CRAWL_EXTS = tuple(FILE_EXTS | MEDIA_EXTS | set(STREAM_FMT)
                        | {".m3u8", ".mpd", ".jpg", ".jpeg", ".png", ".gif",
                           ".webp", ".svg", ".bmp", ".avif", ".ico"})


class _NullPM:
    ctx = None

    def emit(self, *a, **k):
        pass


class Crawler:
    def __init__(self, fetcher, plugin_manager=None, depth=1, max_pages=20,
                 same_domain=True, respect_robots=True, follow_next=False,
                 should_stop=None, include=None, exclude=None, workers=1,
                 state=None, render="never", pause_event=None, include_html=False):
        self.fetcher = fetcher
        self.pm = plugin_manager or _NullPM()
        self.depth = max(0, depth)
        self.max_pages = max(1, max_pages)
        self.same_domain = same_domain
        self.respect_robots = respect_robots
        self.follow_next = follow_next
        self.should_stop = should_stop   # 外部停止信号（GUI 停止按钮用）
        self.pause_event = pause_event   # set 暂停，clear 继续
        self.include = [re.compile(p) for p in (include or [])]
        self.exclude = [re.compile(p) for p in (exclude or [])]
        self.workers = max(1, int(workers))
        self.state = state               # IncrementalState，可空
        self.render = render             # never / auto / always
        self.include_html = include_html
        # 每个批次给 worker 分配独立会话，clone 共享限速时钟。
        self.fetchers = [fetcher] + [fetcher.clone() for _ in range(self.workers - 1)]
        for f in self.fetchers:
            f.should_stop = should_stop
            f.pause_event = pause_event
        self._robots_cache = {}
        self._robots_lock = threading.Lock()
        self.page_sink = None            # 每页成功后的回调（GUI 实时预览用）
        self.errors = []                 # [(url, 原因)]，供失败清单导出
        self._completed = set()
        self._completed_lock = threading.Lock()
        self.pm.ctx = Context(crawler=self, fetcher=fetcher)

    # ---------- 对外入口 ----------
    def crawl(self, url):
        """普通模式：从入口 URL 起跟随站内链接。"""
        seed = urldefrag(url)[0]
        self.seed_host = urlsplit(seed).netloc.lower()
        queue = deque([(seed, 0)])
        seen = {seed}
        self.errors.clear()
        self._completed.clear()
        return self._run(queue, seen, expand=True)

    def crawl_sitemap(self, url):
        """sitemap 模式：解析 sitemap（支持一层索引），抓取其中的页面，不展开链接。"""
        self.seed_host = urlsplit(url).netloc.lower()
        self.errors.clear()
        self._completed.clear()
        urls = self._load_sitemap(url)
        log.info("sitemap 解析出 %d 个地址", len(urls))
        queue = deque((u, 0) for u in urls)
        seen = set(urls)
        return self._run(queue, seen, expand=False)

    # ---------- 主循环 ----------
    def _run(self, queue, seen, expand):
        results = []
        while queue and len(results) < self.max_pages:
            if not self._wait_ready():
                log.info("收到停止信号，提前结束")
                break
            batch = []
            while queue and len(batch) < self.workers \
                    and len(results) + len(batch) < self.max_pages:
                url, d = queue.popleft()
                if self.state and self.state.seen(url):
                    log.info("增量跳过（已抓过）：%s", url)
                    if expand and hasattr(self.state, "discovered"):
                        saved = self.state.discovered(url)
                        self._enqueue_links(saved.get("links", []), saved.get("next"),
                                            d, queue, seen)
                    continue
                batch.append((url, d))
            if not batch:
                continue
            if len(batch) == 1:
                out = [self._fetch_one(*batch[0])]
            else:
                with ThreadPoolExecutor(max_workers=len(batch)) as ex:
                    futs = [ex.submit(self._fetch_one, u, d, self.fetchers[i])
                            for i, (u, d) in enumerate(batch)]
                    out = [f.result() for f in as_completed(futs)]
            for d, page in out:
                if page is None:
                    continue
                results.append(page)
                log.info("[%d/%d] %s %s（%d 链接）", len(results), self.max_pages,
                         page.get("status"), page.get("final_url") or page.get("url"),
                         len(page.get("links") or []))
                if not expand:
                    continue
                self._enqueue_links([p["href"] for p in page.get("links") or []],
                                    page.get("next"), d, queue, seen)
        return results

    def _wait_ready(self):
        while True:
            if self.should_stop and self.should_stop():
                return False
            if self.pause_event is None or not self.pause_event.is_set():
                return True
            time.sleep(0.05)

    def _enqueue_links(self, links, next_url, depth, queue, seen):
        candidates = [(next_url, depth)] if self.follow_next and next_url else []
        if depth < self.depth:
            candidates.extend((u, depth + 1) for u in links)
        for url, next_depth in candidates:
            url = urldefrag(url)[0]
            if url in seen or not self._url_ok(url):
                continue
            if urlsplit(url).path.lower().endswith(SKIP_CRAWL_EXTS):
                # 资源类链接（图片/媒体/文档/压缩包）走媒体下载通道，不当作网页抓取
                continue
            seen.add(url)
            queue.append((url, next_depth))

    # ---------- 过滤 ----------
    def _url_ok(self, url):
        if not url.startswith(SCHEMES):
            return False
        if self.include and not any(r.search(url) for r in self.include):
            return False
        if any(r.search(url) for r in self.exclude):
            return False
        return self._in_scope(url)

    def _in_scope(self, url):
        if not self.same_domain:
            return True
        host = urlsplit(url).netloc.lower()
        return host == self.seed_host or host.endswith("." + self.seed_host)

    # ---------- robots ----------
    def _allowed(self, url, fetcher=None):
        if not self.respect_robots:
            return True
        rp = self._robots_for(url, fetcher)
        try:
            return rp.can_fetch("*", url)
        except Exception:
            return True

    def _robots_for(self, url, fetcher=None):
        parts = urlsplit(url)
        root = f"{parts.scheme}://{parts.netloc}"
        with self._robots_lock:
            if root in self._robots_cache:
                return self._robots_cache[root]
        rp = robotparser.RobotFileParser()
        try:
            fr = (fetcher or self.fetchers[0]).fetch(root + "/robots.txt")
            if fr.status == 200 and fr.text.strip():
                rp.parse(fr.text.splitlines())
            else:
                rp.allow_all = True  # 没有 robots.txt 视为允许
        except FetchCancelled:
            raise
        except Exception as e:
            # robots 拉不到按允许处理，绝不让 robots 故障卡死整个爬取
            log.debug("robots.txt 获取失败（按允许处理）：%s", e)
            rp.allow_all = True
            rp.disallow_all = False
        with self._robots_lock:
            self._robots_cache[root] = rp
        return rp

    # ---------- 单页抓取 ----------
    def _fetch_one(self, url, d=0, fetcher=None):
        """返回 (深度, 页面dict)。失败/跳过返回 (深度, None)。"""
        if not self._wait_ready():
            return d, None
        fetcher = fetcher or self.fetchers[0]
        try:
            if not self._allowed(url, fetcher):
                log.info("robots.txt 不允许，跳过：%s", url)
                self.errors.append((url, "robots.txt 不允许"))
                return d, None
            fr = fetcher.fetch(url)
        except FetchCancelled:
            return d, None
        except FetchError as e:
            self.pm.emit("on_error", url, e)
            log.error("抓取失败：%s", e)
            self.errors.append((url, str(e)[:120]))
            return d, None
        if fr.status >= 400:
            log.warning("HTTP %s，跳过：%s", fr.status, url)
            self.errors.append((url, f"HTTP {fr.status}"))
            return d, None
        try:
            self.pm.emit("after_response", fr.final_url, fr)
        except SkipPage:
            log.info("插件跳过该页：%s", url)
            self.errors.append((url, "插件 SkipPage 跳过"))
            return d, None
        try:
            page = extract_page(fr, include_html=self.include_html)
            page = maybe_render(page, fr.final_url, self.render, cookies=browser_cookies(fetcher))
            self.pm.emit("extract", page["final_url"], page, fr.text)
            self.pm.emit("on_result", page["final_url"], page)
        except Exception as e:
            self.errors.append((url, str(e)[:120]))
            log.warning("页面处理失败，继续下一页：%s（%s）", url, e)
            return d, None
        if self.state is not None:
            links = [link["href"] for link in page.get("links") or []]
            try:
                self.state.record(url, page.get("status"), links=links,
                                  next_url=page.get("next"))
                if page["final_url"] != url:
                    self.state.record(page["final_url"], page.get("status"),
                                      links=links, next_url=page.get("next"))
            except Exception as e:
                log.warning("增量状态保存失败（本次结果仍保留）：%s", e)
        with self._completed_lock:
            final_url = urldefrag(page["final_url"])[0]
            if final_url in self._completed:
                return d, None
            self._completed.add(final_url)
        if self.page_sink:
            try:
                self.page_sink(page)
            except Exception as e:
                log.debug("page_sink 回调出错：%s", e)
        return d, page

    # ---------- sitemap 解析 ----------
    def _load_sitemap(self, url, depth=0):
        if not self._wait_ready():
            return []
        try:
            fr = self.fetchers[0].fetch(url)
        except FetchCancelled:
            return []
        except FetchError as e:
            log.error("sitemap 抓取失败：%s", e)
            return []
        if fr.status != 200:
            log.error("sitemap 返回 HTTP %s：%s", fr.status, url)
            return []
        locs, subs = [], []
        try:
            root = ET.fromstring(fr.text)
            tag = root.tag.rsplit("}", 1)[-1].lower()
            if tag == "sitemapindex":
                for loc in root.findall("{*}sitemap/{*}loc"):
                    if (loc.text or "").strip():
                        subs.append(loc.text.strip())
            else:  # urlset 或其它变体
                for loc in root.findall("{*}url/{*}loc"):
                    if (loc.text or "").strip():
                        locs.append(loc.text.strip())
        except ET.ParseError as e:
            log.error("sitemap 解析失败：%s", e)
            return []
        # sitemap 索引：往下抓一层子 sitemap（最多嵌套 2 层）
        if subs and depth < 2:
            for s in subs[:20]:
                if s.startswith(SCHEMES) and self._in_scope(s):
                    locs.extend(self._load_sitemap(s, depth + 1))
        out, seen = [], set()
        for u in locs:
            u = urldefrag(u.strip())[0]
            if u in seen or not u.startswith(SCHEMES) or not self._url_ok(u):
                continue
            if self.state and self.state.seen(u):
                log.info("增量跳过（已抓过）：%s", u)
                continue
            seen.add(u)
            out.append(u)
        return out
