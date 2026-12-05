"""Local workspace tools: recipes, bookmarks, result search and content snapshots.

No network requests are made here. Settings contain only reusable crawl options;
browser cookies and account credentials are deliberately outside this store.
"""
from __future__ import annotations

import copy
import difflib
import hashlib
import json
import math
import os
import re
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urlsplit, urlunsplit


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def normalize_url(value):
    """Validate an HTTP(S) URL, add HTTPS when omitted, and remove fragments.

    Local addresses remain available for the existing intranet workflow. Userinfo,
    control characters, ambiguous backslashes and non-web schemes are rejected.
    Query parameters and path case are preserved.
    """
    if not isinstance(value, str):
        raise ValueError("网址必须是文字")
    value = value.strip()
    if not value or re.search(r"[\s\x00-\x1f\x7f\\]", value):
        raise ValueError("请输入完整网址，网址中不能包含空格或控制字符")
    if not re.match(r"^https?://", value, re.I):
        if "://" in value or (re.match(r"^[\w+.-]+:", value)
                               and not re.match(r"^[\w.-]+:\d+(?:[/?#]|$)", value)):
            raise ValueError("只支持 http:// 或 https:// 网址")
        value = "https://" + value
    try:
        parts = urlsplit(value)
        host = parts.hostname
        port = parts.port
        if not host or port == 0 or parts.username is not None or parts.password is not None:
            raise ValueError("网址缺少域名，或包含不支持的账号密码")
        if any(c in host for c in "<>\"'{}|%") or host.startswith(".") or ".." in host:
            raise ValueError("网址域名格式不正确")
        host = host.encode("idna").decode("ascii").lower()
    except (ValueError, UnicodeError) as exc:
        raise ValueError("网址格式不正确，请检查域名和端口") from exc
    scheme = parts.scheme.lower()
    host = f"[{host}]" if ":" in host else host
    if port and (scheme, port) not in (("http", 80), ("https", 443)):
        host += f":{port}"
    return urlunsplit((scheme, host, parts.path or "/", parts.query, ""))


def parse_urls(text):
    """Parse whitespace-separated URLs, preserving first-seen order.

    Reject the entire input if a token is invalid, so a batch cannot silently
    omit mistyped addresses. Empty lines and lines beginning with # are ignored.
    """
    urls, seen, invalid = [], set(), []
    for line in str(text or "").splitlines():
        if line.lstrip().startswith("#"):
            continue
        for item in line.split():
            try:
                url = normalize_url(item.strip('"\''))
            except ValueError:
                invalid.append(item[:80])
                continue
            if url not in seen:
                seen.add(url)
                urls.append(url)
    if invalid:
        raise ValueError("以下网址格式不正确：" + "、".join(invalid[:3]))
    return urls


_DEFAULT_OPTIONS = {
    "mode_var": "单页抓取", "fmt_var": "md", "max_pages": 1,
    "depth": 0, "delay": 1.0, "workers_n": 1, "follow_next": False,
    "any_domain": False, "no_robots": False, "incremental": False,
    "sitemap_var": False, "download_imgs": False, "download_media": False,
    "download_files": False, "download_any": False, "save_html": False,
    "render_var": "never", "track_var": "画面+声音", "quality_var": "最高",
    "include_var": "", "exclude_var": "", "fields_var": "",
}


def _recipe(ident, name, description, **options):
    return {"id": ident, "name": name, "description": description,
            "builtin": True, "options": {**_DEFAULT_OPTIONS, **options}}


BUILTIN_TEMPLATES = [
    _recipe("article", "文章收藏", "提取一篇文章，保存为便于阅读的 Markdown。"),
    _recipe("website", "整站采集", "站内跟随链接与下一页，最多 50 页，生成完整报告。",
            mode_var="多页爬取", fmt_var="report", max_pages=50, depth=2,
            follow_next=True, workers_n=2),
    _recipe("images", "图片收集", "提取页面中的高清图片，并保存图片清单。",
            download_imgs=True, fmt_var="report"),
    _recipe("media", "视频音频", "识别并下载当前页面中的视频和音频。",
            download_media=True, fmt_var="report"),
    _recipe("documents", "资料下载", "沿站内一层链接查找 PDF、Office 和其他附件。",
            mode_var="多页爬取", max_pages=20, depth=1, download_files=True,
            fmt_var="report"),
    _recipe("research", "研究归档", "保存正文、表格和原始网页，方便课程研究与复查。",
            mode_var="多页爬取", max_pages=20, depth=1, save_html=True,
            fmt_var="all"),
]

_ENUM_OPTIONS = {
    "mode_var": {"单页抓取", "多页爬取"},
    "fmt_var": {"all", "md", "json", "jsonl", "csv", "xlsx", "report", "zip"},
    "render_var": {"never", "auto", "always"},
    "track_var": {"画面+声音", "仅画面", "仅声音"},
    "quality_var": {"最高", "1080", "720", "480", "360", "最低"},
}
_RANGES = {"max_pages": (1, 10000), "depth": (0, 20),
           "workers_n": (1, 8), "delay": (0, 300)}


def validate_options(options):
    """Return a detached, complete recipe; reject unknown/sensitive options."""
    if not isinstance(options, dict):
        raise ValueError("模板配置必须是一个对象")
    clean = copy.deepcopy(_DEFAULT_OPTIONS)
    for key, value in options.items():
        if key not in clean:
            raise ValueError(f"模板不支持保存此设置：{key}")
        default = clean[key]
        if key in _ENUM_OPTIONS:
            if not isinstance(value, str) or value not in _ENUM_OPTIONS[key]:
                raise ValueError(f"模板选项无效：{key}")
        elif key in _RANGES:
            if isinstance(value, bool) or not isinstance(value, (int, float)):
                raise ValueError(f"模板数字无效：{key}")
            low, high = _RANGES[key]
            if not math.isfinite(value) or not low <= value <= high:
                raise ValueError(f"{key} 必须在 {low} 到 {high} 之间")
            if key != "delay" and int(value) != value:
                raise ValueError(f"{key} 必须是整数")
            value = float(value) if key == "delay" else int(value)
        elif isinstance(default, bool):
            if not isinstance(value, bool):
                raise ValueError(f"模板开关无效：{key}")
        elif not isinstance(value, str) or len(value) > 2000:
            raise ValueError(f"模板文字过长或格式无效：{key}")
        if key in ("include_var", "exclude_var") and value:
            try:
                for pattern in re.split(r"[\s,]+", value.strip()):
                    if pattern:
                        re.compile(pattern)
            except re.error as exc:
                raise ValueError(f"网址筛选表达式无效：{exc}") from exc
        clean[key] = value
    return clean


class _JSONStore:
    def __init__(self, path, empty):
        self.path = Path(path)
        self.warning = ""
        self._lock = threading.RLock()
        self._broken = False
        self.data = copy.deepcopy(empty)
        if self.path.exists():
            try:
                data = json.loads(self.path.read_text("utf-8"))
                if not isinstance(data, dict) or data.get("version") != 1:
                    raise ValueError("不支持的数据格式")
                for key, initial in empty.items():
                    if key not in data or not isinstance(data[key], type(initial)):
                        raise ValueError("数据结构不完整")
                self.data = data
            except (OSError, ValueError, TypeError) as exc:
                self._broken = True
                self.warning = f"本地数据无法读取：{self.path.name}；保存时会保留原文件备份。{exc}"

    def _save(self):
        self.path.parent.mkdir(parents=True, exist_ok=True)
        if self._broken and self.path.exists():
            backup = self.path.with_name(self.path.name + ".broken-" + uuid.uuid4().hex[:8])
            # Copy exact bytes before touching the original; a failed backup
            # prevents replacement rather than discarding potentially useful data.
            backup.write_bytes(self.path.read_bytes())
            self._broken = False
            self.warning = f"原数据已备份到 {backup.name}"
        temp = self.path.with_name(self.path.name + ".tmp-" + uuid.uuid4().hex[:8])
        try:
            temp.write_text(json.dumps(self.data, ensure_ascii=False, indent=2), "utf-8")
            os.replace(temp, self.path)
        finally:
            if temp.exists():
                temp.unlink()


class WorkspaceStore(_JSONStore):
    """Small local JSON store for recipes and tagged bookmarks."""

    def __init__(self, path):
        super().__init__(path, {"version": 1, "templates": [], "bookmarks": []})
        try:
            for row in self.data["templates"]:
                if not isinstance(row, dict) or not all(isinstance(row.get(k), str)
                                                        for k in ("id", "name", "description")):
                    raise ValueError("模板格式损坏")
                if not row["name"].strip() or not row["id"].startswith("user-"):
                    raise ValueError("模板名称或标识无效")
                row["options"] = validate_options(row.get("options"))
                row["builtin"] = False
            for row in self.data["bookmarks"]:
                if not isinstance(row, dict) or not isinstance(row.get("title"), str):
                    raise ValueError("收藏格式损坏")
                row["url"] = normalize_url(row.get("url"))
                if not isinstance(row.get("tags"), list) or not all(isinstance(t, str) for t in row["tags"]):
                    raise ValueError("收藏标签格式损坏")
        except (ValueError, TypeError):
            self._broken = True
            self.warning = "本地收藏或模板格式损坏；保存时会保留原文件备份。"
            self.data = {"version": 1, "templates": [], "bookmarks": []}

    def list_templates(self):
        with self._lock:
            return copy.deepcopy(BUILTIN_TEMPLATES + self.data["templates"])

    def save_template(self, name, options, description=""):
        name = str(name).strip()
        if not name or len(name) > 60:
            raise ValueError("模板名称需为 1 至 60 个字符")
        if name in {row["name"] for row in BUILTIN_TEMPLATES}:
            raise ValueError("请为自定义模板选择不同于内置模板的名称")
        clean = validate_options(options)
        with self._lock:
            previous = next((r for r in self.data["templates"] if r.get("name") == name), None)
            row = {"id": previous["id"] if previous else "user-" + uuid.uuid4().hex[:12],
                   "name": name, "description": str(description)[:300],
                   "builtin": False, "options": clean, "updated_at": _now()}
            self.data["templates"] = [r for r in self.data["templates"] if r.get("name") != name]
            self.data["templates"].append(row)
            self._save()
            return copy.deepcopy(row)

    def delete_template(self, ident):
        if ident in {r["id"] for r in BUILTIN_TEMPLATES}:
            raise ValueError("内置模板不能删除")
        with self._lock:
            old = self.data["templates"]
            self.data["templates"] = [r for r in old if r.get("id") != ident]
            changed = len(old) != len(self.data["templates"])
            if changed:
                self._save()
            return changed

    def add_bookmark(self, url, title="", tags=()):
        url = normalize_url(url)
        if isinstance(tags, str):
            tags = re.split(r"[,，\s]+", tags)
        clean_tags = list(dict.fromkeys(str(t).strip()[:40] for t in tags if str(t).strip()))[:20]
        with self._lock:
            previous = next((r for r in self.data["bookmarks"] if r.get("url") == url), {})
            row = {"url": url, "title": str(title or url).strip()[:200], "tags": clean_tags,
                   "created_at": previous.get("created_at", _now()), "updated_at": _now()}
            self.data["bookmarks"] = [r for r in self.data["bookmarks"] if r.get("url") != url]
            self.data["bookmarks"].insert(0, row)
            self._save()
            return copy.deepcopy(row)

    def remove_bookmark(self, url):
        url = normalize_url(url)
        with self._lock:
            old = self.data["bookmarks"]
            self.data["bookmarks"] = [r for r in old if r.get("url") != url]
            changed = len(old) != len(self.data["bookmarks"])
            if changed:
                self._save()
            return changed

    def search_bookmarks(self, query=""):
        words = str(query).casefold().split()
        with self._lock:
            return copy.deepcopy([r for r in self.data["bookmarks"]
                                  if all(w in " ".join((str(r.get("title", "")),
                                                       str(r.get("url", "")),
                                                       " ".join(r.get("tags", [])))).casefold()
                                         for w in words)])


def _media_items(page):
    media = page.get("media") or {}
    if isinstance(media, dict):
        media = media.get("items") or []
    return [item for item in media if isinstance(item, dict)]


def _files(page):
    return list(page.get("files") or []) + [i for i in _media_items(page) if i.get("kind") == "file"]


def _page_key(page):
    url = page.get("final_url") or page.get("url") or ""
    try:
        return normalize_url(url)
    except ValueError:
        return str(url)


def deduplicate_results(pages):
    """Keep the first result for each final URL; unaddressed rows stay separate."""
    seen, result = set(), []
    for page in pages:
        key = _page_key(page)
        if key and key in seen:
            continue
        if key:
            seen.add(key)
        result.append(page)
    return result


def validate_pages(pages, max_pages=10000):
    """Validate imported JSON/JSONL pages before replacing the current results.

    Return detached records with safe defaults for optional collection fields.
    Bad nested values raise a readable ``ValueError`` with a 1-based page number;
    validation never partially modifies the source list or caller's results.
    """
    if not isinstance(pages, list):
        raise ValueError("请选择本应用导出的页面结果列表（JSON 数组或 JSONL）。")
    if len(pages) > max_pages:
        raise ValueError(f"一次最多导入 {max_pages:,} 个页面，请拆分文件。")
    clean = []
    text_fields = ("url", "final_url", "title", "text", "markdown", "description", "author",
                   "publish_time", "fetched_at", "content_type", "encoding", "html")
    for index, source in enumerate(pages, 1):
        def fail(field):
            raise ValueError(f"第 {index} 页的 {field} 格式不正确，请使用本应用导出的结果文件。")
        if not isinstance(source, dict):
            fail("页面记录")
        page = copy.deepcopy(source)
        for field in text_fields:
            if page.get(field) is not None and not isinstance(page[field], str):
                fail(field)
        if not (page.get("url") or page.get("final_url")):
            fail("网址")
        for field in ("url", "final_url"):
            if page.get(field):
                try:
                    page[field] = normalize_url(page[field])
                except ValueError:
                    fail(field)
        page["url"] = page.get("url") or page["final_url"]
        page["final_url"] = page.get("final_url") or page["url"]
        status = page.get("status", 200)
        if status is None:
            status = 200
        if isinstance(status, bool) or not isinstance(status, int) or not 0 <= status <= 599:
            fail("status")
        page["status"] = status
        for field in ("title", "text", "markdown", "description", "author"):
            page[field] = page.get(field) or ""
        for field, address in (("images", "src"), ("links", "href"), ("files", "url")):
            items = page.get(field) or []
            if not isinstance(items, list):
                fail(field)
            for item in items:
                if not isinstance(item, dict) or not isinstance(item.get(address), str):
                    fail(field)
                for key in ("src", "href", "url", "text", "alt", "saved"):
                    if item.get(key) is not None and not isinstance(item[key], str):
                        fail(field + "." + key)
                if field == "links":
                    item["text"] = item.get("text") or ""
            page[field] = items
        media = page.get("media") or {}
        if not isinstance(media, dict):
            fail("media")
        items, embeds = media.get("items") or [], media.get("embeds") or []
        if not isinstance(items, list) or not isinstance(embeds, list):
            fail("media")
        if not all(isinstance(embed, str) for embed in embeds):
            fail("media.embeds")
        for item in items:
            if not isinstance(item, dict) or not isinstance(item.get("url"), str):
                fail("media.items")
            for key in ("url", "kind", "fmt", "saved"):
                if item.get(key) is not None and not isinstance(item[key], str):
                    fail("media.items." + key)
        media.update(items=items, embeds=embeds)
        page["media"] = media
        tables = page.get("tables") or []
        if not isinstance(tables, list) or not all(isinstance(table, list)
                                                  and all(isinstance(row, list) for row in table)
                                                  for table in tables):
            fail("tables")
        page["tables"] = tables
        warnings = page.get("warnings") or []
        if not isinstance(warnings, list) or not all(isinstance(w, str) for w in warnings):
            fail("warnings")
        page["warnings"] = warnings
        for field in ("data", "meta"):
            if page.get(field) is not None and not isinstance(page[field], dict):
                fail(field)
        clean.append(page)
    return clean


def filter_results(pages, query="", kind="all"):
    """Case-insensitive AND-word search over title, URLs, text and plugin data."""
    aliases = {"全部": "all", "正文": "text", "图片": "images", "视频音频": "media",
               "视频/音频": "media", "文件": "files", "文档": "files", "表格": "tables"}
    kind = aliases.get(kind, kind)
    if kind not in {"all", "text", "images", "media", "files", "tables"}:
        raise ValueError("未知的结果类型")
    words, found = str(query).casefold().split(), []
    for page in pages:
        if kind == "media" and not any(i.get("kind") != "file" for i in _media_items(page)):
            continue
        if kind == "files" and not _files(page):
            continue
        if kind in {"text", "images", "tables"} and not page.get(kind):
            continue
        if words:
            haystack = " ".join(str(page.get(k) or "") for k in
                                ("title", "url", "final_url", "text", "description", "author", "data")).casefold()
            if not all(w in haystack for w in words):
                continue
        found.append(page)
    return found


def summarize_results(pages):
    pages = list(pages)
    domains = set()
    for page in pages:
        try:
            host = urlsplit(_page_key(page)).hostname
            if host:
                domains.add(host)
        except ValueError:
            pass
    return {"pages": len(pages), "images": sum(len(p.get("images") or []) for p in pages),
            "media": sum(sum(i.get("kind") != "file" for i in _media_items(p)) for p in pages),
            "files": sum(len(_files(p)) for p in pages),
            "tables": sum(len(p.get("tables") or []) for p in pages),
            "characters": sum(len(p.get("text") or "") for p in pages),
            "domains": len(domains), "duplicates": len(pages) - len(deduplicate_results(pages))}


class SnapshotStore(_JSONStore):
    """Compare title/body against the previous successful crawl of each URL.

    Full normalized content is hashed; only a bounded excerpt is saved for a
    readable diff. HTTP failures are excluded and never overwrite the baseline.
    Each update retains the most recent ``max_pages`` records.
    """

    def __init__(self, path, max_chars=20000, max_pages=500):
        super().__init__(path, {"version": 1, "pages": {}})
        self.max_chars = max(100, int(max_chars))
        self.max_pages = max(1, int(max_pages))
        if any(not isinstance(row, dict) or not all(isinstance(row.get(k), str)
                                                    for k in ("digest", "content", "checked_at"))
               for row in self.data["pages"].values()):
            self._broken = True
            self.warning = "本地快照格式损坏；保存时会保留原文件备份。"
            self.data = {"version": 1, "pages": {}}

    @staticmethod
    def _content(page):
        body = str(page.get("text") or page.get("markdown") or "")
        # Ignore layout-only whitespace while keeping line boundaries for diffs.
        lines = [" ".join(line.split()) for line in body.splitlines() if line.strip()]
        return str(page.get("title") or "").strip() + "\n" + "\n".join(lines)

    def compare_pages(self, pages, update=True):
        reports, checked_at = [], _now()
        with self._lock:
            pending = copy.deepcopy(self.data["pages"])
            for page in deduplicate_results(pages):
                if int(page.get("status") or 200) >= 400:
                    continue
                url = normalize_url(page.get("final_url") or page.get("url") or "")
                content = self._content(page)
                digest = hashlib.sha256(content.encode("utf-8")).hexdigest()
                previous = pending.get(url)
                state = "baseline" if previous is None else (
                    "unchanged" if previous["digest"] == digest else "changed")
                diff = ""
                if state == "changed":
                    lines = list(difflib.unified_diff(
                        previous.get("content", "").splitlines(), content[:self.max_chars].splitlines(),
                        fromfile="上次抓取", tofile="本次抓取", lineterm="", n=2))
                    diff = "\n".join(lines[:200])
                    if len(lines) > 200:
                        diff += "\n…差异较多，仅显示前 200 行。"
                    if not lines or len(content) > self.max_chars or previous.get("truncated"):
                        diff += "\n长正文仅保存部分预览；变化判断使用完整正文摘要。"
                reports.append({"url": url, "title": str(page.get("title") or url),
                                "status": state, "previous_at": previous.get("checked_at", "") if previous else "",
                                "checked_at": checked_at, "diff": diff.strip()})
                pending.pop(url, None)
                pending[url] = {"digest": digest, "content": content[:self.max_chars],
                                "checked_at": checked_at, "title": str(page.get("title") or "")[:200],
                                "truncated": len(content) > self.max_chars}
            if update and reports:
                # JSON preserves insertion order: updating a page moves it to the
                # end, avoiding ambiguous second-resolution timestamp ties.
                self.data["pages"] = dict(list(pending.items())[-self.max_pages:])
                self._save()
        return reports

