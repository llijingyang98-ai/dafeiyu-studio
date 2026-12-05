# -*- coding: utf-8 -*-
"""HTTP 抓取层：限速、重试、编码修正、UA、代理、本地回环直连。"""
import codecs
import logging
import random
import re
import threading
import time
from pathlib import Path
from urllib.parse import urlsplit

import requests

log = logging.getLogger("uniscraper.http")

DEFAULT_UA = ("Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
              "(KHTML, like Gecko) Chrome/126.0.0.0 Safari/537.36")

UA_POOL = [
    DEFAULT_UA,
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64; rv:128.0) Gecko/20100101 Firefox/128.0",
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 (KHTML, like Gecko) "
    "Chrome/126.0.0.0 Safari/537.36 Edg/126.0.0.0",
]

RETRY_STATUSES = (429, 500, 502, 503, 504)
LOOPBACK_HOSTS = ("127.0.0.1", "localhost", "::1")
# 空字符串（而非 None）才能在 requests 合并设置时覆盖掉系统代理环境变量
NO_PROXY = {"http": "", "https": ""}


class FetchError(Exception):
    def __init__(self, url, status=None, reason=""):
        self.url = url
        self.status = status
        self.reason = reason
        super().__init__(f"抓取失败 url={url} status={status} reason={reason}")


class FetchCancelled(FetchError):
    """用户主动停止，不计入页面失败列表。"""


class FetchResult:
    def __init__(self, url, final_url, status, headers, content, encoding, elapsed, history=()):
        self.url = url
        self.final_url = final_url
        self.status = status
        self.headers = headers          # requests 的 CaseInsensitiveDict
        self.content = content
        self.encoding = encoding
        self.elapsed = elapsed
        self.history = list(history)

    @property
    def text(self):
        return (self.content or b"").decode(self.encoding or "utf-8", errors="replace")


class Fetcher:
    """带限速/重试/编码修正的抓取器，requests 会话全局复用。"""

    def __init__(self, timeout=15.0, retries=3, delay=1.0, rotate_ua=False,
                 insecure=False, proxy=None, extra_headers=None, trust_env=True,
                 cookies=None, should_stop=None, pause_event=None):
        self.timeout = timeout
        self.retries = max(0, retries)
        self.delay = max(0.0, delay)
        self.rotate_ua = rotate_ua
        self.should_stop = should_stop
        self.pause_event = pause_event
        self.pre_request = None         # 可挂插件钩子：before_request(ctx, req)
        self._proxy = proxy
        self._trust_env = trust_env
        self._extra_headers = dict(extra_headers or {})
        self._insecure = insecure
        self._clock = {"last": 0.0}
        self._lock = threading.Lock()   # 多线程共享时保证全局限速
        self.session = requests.Session()
        # trust_env=False 时忽略环境变量与 Windows 注册表里的系统代理
        self.session.trust_env = trust_env
        self.session.headers.update({
            "User-Agent": random.choice(UA_POOL) if rotate_ua else DEFAULT_UA,
            "Accept": "text/html,application/xhtml+xml,application/xml;q=0.9,*/*;q=0.8",
            "Accept-Language": "zh-CN,zh;q=0.9,en;q=0.8",
        })
        if extra_headers:
            self.session.headers.update(extra_headers)
        if insecure:
            self.session.verify = False
            logging.getLogger("urllib3").setLevel(logging.ERROR)
        if proxy:
            self.session.proxies = {"http": proxy, "https": proxy}
        if cookies:
            self.session.cookies.update(cookies)

    def clone(self):
        """复制出参数相同、会话独立的新 Fetcher（并发 worker 用）。"""
        new = Fetcher(timeout=self.timeout, retries=self.retries, delay=self.delay,
                      rotate_ua=self.rotate_ua, insecure=self._insecure,
                      proxy=self._proxy, extra_headers=self._extra_headers,
                      trust_env=self._trust_env, should_stop=self.should_stop,
                      pause_event=self.pause_event)
        new.pre_request = self.pre_request
        new._lock = self._lock
        new._clock = self._clock
        new.session.headers.update(self.session.headers)
        new.session.cookies.update(self.session.cookies)
        return new

    def _wait_ready(self, url=""):
        while True:
            if self.should_stop and self.should_stop():
                raise FetchCancelled(url, reason="已停止")
            if self.pause_event is None or not self.pause_event.is_set():
                return
            time.sleep(0.05)

    def _sleep(self, seconds, url=""):
        deadline = time.monotonic() + seconds
        while True:
            self._wait_ready(url)
            remaining = deadline - time.monotonic()
            if remaining <= 0:
                return
            time.sleep(min(0.05, remaining))

    def _throttle(self, url=""):
        self._wait_ready(url)
        # 所有 clone 共享时钟和锁，分别保留各自的 HTTP 会话。
        with self._lock:
            wait = self.delay - (time.monotonic() - self._clock["last"])
            if wait > 0:
                self._sleep(wait, url)
            self._wait_ready(url)
            self._clock["last"] = time.monotonic()

    @staticmethod
    def _sniff_meta_charset(content):
        """从 HTML 头部嗅探 <meta charset>（服务器不声明 charset 时优先用它）。"""
        m = re.search(rb"""<meta[^>]+charset\s*=\s*["']?\s*([\w\-]+)""",
                      content[:4096], re.I)
        if m:
            try:
                return codecs.lookup(m.group(1).decode("ascii", "ignore")).name
            except Exception:
                return None
        return None

    @classmethod
    def _fix_encoding(cls, resp):
        enc = resp.encoding
        content = resp.content or b""
        if not enc or enc.lower() in ("iso-8859-1", "ascii"):
            enc = cls._sniff_meta_charset(content) or resp.apparent_encoding or "utf-8"
        try:
            text = content.decode(enc, errors="replace")
        except (LookupError, UnicodeDecodeError):
            enc = resp.apparent_encoding or "utf-8"
            text = content.decode(enc, errors="replace")
        # 乱码兜底：只取前 256KB 做样本比较，避免大文件多次全量解码
        sample = text[:262144]
        if sample and sample.count("\ufffd") / max(1, len(sample)) > 0.05:
            alt = resp.apparent_encoding
            if alt and alt.lower() != str(enc).lower():
                try:
                    alt_text = content[:262144].decode(alt, errors="replace")
                    if (alt_text.count("\ufffd") / max(1, len(alt_text))
                            < sample.count("\ufffd") / max(1, len(sample))):
                        return alt
                except (LookupError, UnicodeDecodeError):
                    pass
        return enc

    def fetch(self, url, method="GET", data=None, referer=None):
        headers = {"Referer": referer} if referer else {}
        req = {"url": url, "method": method, "headers": headers, "data": data}
        if self.pre_request:
            try:
                self.pre_request(req)
            except Exception as e:
                log.warning("before_request 钩子出错：%s", e)
        url = req["url"]
        method = req.get("method") or "GET"
        headers = req.get("headers") or {}
        data = req.get("data")

        last_err = None
        for attempt in range(self.retries + 1):
            self._throttle(url)
            try:
                kwargs = {}
                host = urlsplit(url).hostname or ""
                if host in LOOPBACK_HOSTS:
                    kwargs["proxies"] = NO_PROXY  # 本地测试服务器不走系统代理
                resp = self.session.request(method, url, timeout=self.timeout,
                                            data=data, headers=headers,
                                            allow_redirects=True, **kwargs)
                enc = self._fix_encoding(resp)
                if resp.status_code in RETRY_STATUSES:
                    last_err = FetchError(url, resp.status_code, "服务器繁忙或出错")
                    if attempt < self.retries:
                        backoff = 2 ** attempt + random.random()
                        log.warning("HTTP %s：%s，%.1f 秒后重试(%d/%d)",
                                    resp.status_code, url, backoff, attempt + 1, self.retries)
                        resp.close()
                        self._sleep(backoff, url)
                        continue
                    resp.close()
                    raise last_err
                return FetchResult(url, resp.url, resp.status_code, resp.headers,
                                   resp.content, enc, resp.elapsed.total_seconds(),
                                   [r.url for r in resp.history])
            except requests.RequestException as e:
                last_err = FetchError(url, None, str(e))
                if attempt < self.retries:
                    backoff = 2 ** attempt + random.random()
                    log.warning("网络错误：%s（%s），%.1f 秒后重试(%d/%d)",
                                url, e, backoff, attempt + 1, self.retries)
                    self._sleep(backoff, url)
                    continue
                raise last_err
        raise last_err

    def download_to(self, url, dest, max_mb=20, referer=None, progress=None):
        """流式下载资源（图片/视频等）到本地，成功返回 True。

        progress: 可选回调 progress(done_bytes, total_bytes|0)，用于进度条。
        """
        dest = Path(dest)
        tmp = dest.with_suffix(dest.suffix + ".part")
        try:
            self._wait_ready(url)
            kwargs = {}
            host = urlsplit(url).hostname or ""
            if host in LOOPBACK_HOSTS:
                kwargs["proxies"] = NO_PROXY
            headers = {"Referer": referer} if referer else None
            with self.session.get(url, stream=True, timeout=self.timeout,
                                  headers=headers, **kwargs) as r:
                if r.status_code != 200:
                    return False
                length = r.headers.get("Content-Length")
                if length and int(length) > max_mb * 1024 * 1024:
                    log.debug("文件过大(%s 字节)，跳过：%s", length, url)
                    return False
                total = int(length) if length else 0
                dest.parent.mkdir(parents=True, exist_ok=True)
                done = 0
                with tmp.open("wb") as f:
                    for chunk in r.iter_content(65536):
                        self._wait_ready(url)
                        f.write(chunk)
                        done += len(chunk)
                        if progress:
                            try:
                                progress(done, total)
                            except Exception:
                                pass
                        if f.tell() > max_mb * 1024 * 1024:
                            raise ValueError("下载超过文件大小上限")
                tmp.replace(dest)
                return True
        except (requests.RequestException, FetchCancelled, OSError, ValueError) as e:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
            log.debug("资源下载失败 %s：%s", url, e)
            return False

    def probe(self, url, referer=None):
        """轻量探测资源类型（HEAD，失败退化 GET Range）。

        返回 {"content_type", "disposition", "length"} 或 None。不抛异常。
        """
        try:
            self._wait_ready(url)
            kwargs = {}
            host = urlsplit(url).hostname or ""
            if host in LOOPBACK_HOSTS:
                kwargs["proxies"] = NO_PROXY
            headers = {"Referer": referer} if referer else None
            try:
                r = self.session.head(url, timeout=self.timeout,
                                      allow_redirects=True, headers=headers, **kwargs)
                if r.status_code >= 400:
                    raise requests.RequestException(f"HTTP {r.status_code}")
            except requests.RequestException:
                r = self.session.get(url, timeout=self.timeout, stream=True,
                                     headers={**(headers or {}), "Range": "bytes=0-0"},
                                     allow_redirects=True, **kwargs)
                with r:
                    if r.status_code >= 400:
                        return None
                    return {
                        "content_type": (r.headers.get("Content-Type") or "").split(";")[0].strip().lower(),
                        "disposition": r.headers.get("Content-Disposition", ""),
                        "length": r.headers.get("Content-Range") or r.headers.get("Content-Length"),
                    }
            return {
                "content_type": (r.headers.get("Content-Type") or "").split(";")[0].strip().lower(),
                "disposition": r.headers.get("Content-Disposition", ""),
                "length": r.headers.get("Content-Length"),
            }
        except (requests.RequestException, FetchCancelled) as e:
            log.debug("probe 失败 %s：%s", url, e)
            return None
