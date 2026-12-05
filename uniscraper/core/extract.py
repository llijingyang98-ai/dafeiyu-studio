# -*- coding: utf-8 -*-
"""网页解析：正文抽取（readability 思路）、链接/图片/表格/媒体/元信息、Markdown 渲染。"""
import json
import logging
import re
from datetime import datetime, timezone
from pathlib import Path
from urllib.parse import urldefrag, urljoin, urlsplit

from bs4 import BeautifulSoup

log = logging.getLogger("uniscraper.extract")

try:
    import lxml  # noqa: F401
    PARSER = "lxml"
except ImportError:
    PARSER = "html.parser"

NEGATIVE_RE = re.compile(
    r"(combx|comment|contact|foot|footer|footnote|masthead|meta|outbrain|"
    r"promo|related|scroll|shoutbox|sidebar|sponsor|shopping|tags|tool|widget|"
    r"banner|advert|ad[-_]|popup|overlay|cookie|subscribe|login|signup|share|"
    r"social|menu|nav|breadcrumb)",
    re.I,
)
POSITIVE_RE = re.compile(r"(article|content|main|post|entry|body|text|story|blog)", re.I)

DROP_FOR_TEXT = ["script", "style", "noscript", "template", "svg", "iframe", "form",
                 "button", "select", "input", "textarea", "video", "audio", "canvas",
                 "nav", "footer", "aside", "header", "object", "embed"]

BLOCK_TAGS = ["h1", "h2", "h3", "h4", "h5", "h6", "p", "pre", "blockquote",
              "li", "dd", "dt", "figcaption"]

MAX_LINKS = 500
MAX_IMAGES = 300
MAX_MEDIA = 50
MAX_EMBEDS = 20

AUDIO_EXTS = {".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus"}
MEDIA_EXTS = {".mp4", ".m4v", ".webm", ".flv", ".mov", ".mkv", ".avi", ".ts",
              ".m4s", ".3gp", ".mp3", ".m4a", ".aac", ".wav", ".ogg", ".flac", ".opus"}
STREAM_FMT = {".m3u8": "hls", ".mpd": "dash"}
VIDEO_META_KEYS = {"og:video:secure_url", "og:video:url", "og:video",
                   "twitter:player:stream", "video:url"}
# 文档/压缩包/软件等各类文件（"各种文件都能爬"）
FILE_EXTS = {
    # 文档
    ".pdf", ".doc", ".docx", ".xls", ".xlsx", ".ppt", ".pptx", ".key", ".pages",
    ".odt", ".ods", ".odp", ".rtf", ".csv", ".tsv", ".txt", ".md", ".json",
    ".epub", ".mobi", ".azw3", ".djvu",
    # 压缩包
    ".zip", ".rar", ".7z", ".tar", ".gz", ".bz2", ".xz", ".zst", ".cab",
    # 安装包/软件
    ".apk", ".ipa", ".jar", ".exe", ".msi", ".msu", ".dmg", ".pkg", ".deb",
    ".rpm", ".iso", ".appimage", ".crx", ".xpi", ".vsix", ".whl", ".nupkg",
    # 设计/工程
    ".psd", ".ai", ".dwg", ".sketch", ".fig",
    # 字体/字幕
    ".ttf", ".otf", ".woff", ".woff2", ".eot", ".srt", ".ass", ".ssa", ".vtt",
    # 数据/其它
    ".torrent", ".sqlite", ".sqlite3", ".db", ".bak", ".sql", ".log", ".nfo",
}
MAX_FILES = 100
MEDIA_URL_RE = re.compile(
    r"https?://[^\s\"'<>\\]+?\.(?:m3u8|mpd|mp4|flv)(?:\?[^\s\"'<>]*)?", re.I)
# DASH 音视频分离结构（B站 playinfo 等）：video[0]/audio[0] 的 baseUrl 配对
DASH_VIDEO_RE = re.compile(
    r'"(?:video|Video)"\s*:\s*\[\s*\{[^{}]*?"base_?[Uu]rl"\s*:\s*"([^"]+)"')
DASH_AUDIO_RE = re.compile(
    r'"(?:audio|Audio)"\s*:\s*\[\s*\{[^{}]*?"base_?[Uu]rl"\s*:\s*"([^"]+)"')
PLAYINFO_RE = re.compile(r'window\.__playinfo__\s*=\s*(\{.*?\})\s*</script>', re.S)
QUALITY_LABELS = {112: "1080P+", 116: "1080P60", 80: "1080P", 74: "720P60",
                  64: "720P", 48: "720P", 32: "480P", 16: "360P"}


def _now():
    return datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")


def _absolutize(u, base):
    u = (u or "").strip()
    if not u or u.startswith(("javascript:", "mailto:", "tel:", "data:", "#")):
        return ""
    absu = urldefrag(urljoin(base, u))[0]
    return absu if absu.startswith(("http://", "https://")) else ""


def _get_meta(soup):
    meta = {}
    for m in soup.find_all("meta"):
        key = m.get("name") or m.get("property") or m.get("itemprop")
        if key and m.get("content") is not None:
            meta[key.strip().lower()] = m["content"].strip()
    return meta


def _pick(meta, *keys):
    for k in keys:
        v = meta.get(k)
        if v:
            return v
    return ""


def _title(soup, meta):
    t = _pick(meta, "og:title", "twitter:title")
    if t:
        return t
    if soup.title and soup.title.get_text(strip=True):
        return soup.title.get_text(strip=True)
    h = soup.find("h1")
    return h.get_text(strip=True) if h else ""


def _author(soup, meta):
    a = _pick(meta, "author", "article:author", "twitter:creator")
    if a:
        return a
    el = soup.find(attrs={"rel": "author"}) or soup.select_one(".author, .byline, [itemprop=author]")
    return el.get_text(strip=True) if el else ""


def _publish_time(soup, meta):
    t = _pick(meta, "article:published_time", "og:updated_time", "pubdate",
              "date", "publishdate", "dc.date")
    if t:
        return t
    tm = soup.find("time", attrs={"datetime": True})
    return tm["datetime"] if tm else ""


def _links(soup, base):
    out, seen = [], set()
    for a in soup.find_all("a", href=True)[:MAX_LINKS * 2]:
        absu = _absolutize(a["href"], base)
        if not absu or absu in seen:
            continue
        seen.add(absu)
        out.append({"href": absu, "text": a.get_text(" ", strip=True)[:200]})
        if len(out) >= MAX_LINKS:
            break
    return out


def _best_srcset(srcset):
    """从 srcset 里挑分辨率最大的一张，返回 (url, width)。"""
    best, best_w = "", -1
    for part in (srcset or "").split(","):
        bits = part.strip().split()
        if not bits:
            continue
        w = 0
        if len(bits) > 1 and bits[1].endswith("w"):
            try:
                w = int(bits[1][:-1])
            except ValueError:
                w = 0
        if w >= best_w:
            best, best_w = bits[0], w
    return best, best_w


def _images(soup, base):
    out, seen = [], set()
    for img in soup.find_all("img"):
        # 收集全部候选按分辨率取最大；同分按优先级：img srcset > picture 源 > src > 懒加载
        cands = []  # (width, priority, url)
        ss = img.get("srcset") or img.get("data-srcset")
        if ss:
            u, w = _best_srcset(ss)
            if u:
                cands.append((w, 0, u))
        pic = img.find_parent("picture")
        if pic:
            for s in pic.find_all("source"):
                u, w = _best_srcset(s.get("srcset") or s.get("data-srcset"))
                if u:
                    cands.append((w, 1, u))
        if img.get("src"):
            cands.append((0, 2, img.get("src")))
        for attr in ("data-src", "data-original", "lazy-src"):
            if img.get(attr):
                cands.append((0, 3, img.get(attr)))
        if not cands:
            continue
        w, prio, src = max(cands, key=lambda c: (c[0], -c[1]))
        if not src or src.startswith("data:"):
            continue
        absu = urljoin(base, src.strip())
        if absu in seen:
            continue
        seen.add(absu)
        out.append({"src": absu, "alt": img.get("alt", "")})
        if len(out) >= MAX_IMAGES:
            break
    return out


def _tables(soup):
    tables = []
    for t in soup.find_all("table"):
        rows = []
        for tr in t.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in tr.find_all(["td", "th"])]
            if any(cells):
                rows.append(cells)
        if len(rows) >= 2:
            tables.append(rows)
    return tables


def _next_link(soup, base):
    for el in soup.find_all(["link", "a"]):
        rel = el.get("rel") or []
        if isinstance(rel, str):
            rel = rel.split()
        if "next" in rel and el.get("href"):
            return _absolutize(el["href"], base)
    return ""


def _url_ext(u):
    return Path(urlsplit(u).path).suffix.lower()


def _playinfo_data(text):
    for pattern in (r'(?:const|let|var)\s+playurlSSRData\s*=\s*',
                    r'window\.__playinfo__\s*=\s*'):
        match = re.search(pattern, text)
        if not match:
            continue
        try:
            data, _ = json.JSONDecoder().raw_decode(text[match.end():].lstrip())
            data = data.get("data") or data
            data = data.get("result") or data
            return data.get("video_info") or data
        except (ValueError, AttributeError):
            continue
    return {}


def _playinfo_dash(text):
    """解析 window.__playinfo__ JSON，返回 (qualities, audio_url) 或 None。

    qualities 已按清晰度从高到低：[{"id", "label", "url"}]
    """
    try:
        data = _playinfo_data(text)
        dash = data.get("dash") or {}
        videos = dash.get("video") or []
        audios = dash.get("audio") or []
        qualities = []
        for v in videos:
            u = v.get("baseUrl") or v.get("base_url")
            if not u:
                continue
            qid = v.get("id")
            qualities.append({"id": qid,
                              "label": QUALITY_LABELS.get(qid, str(qid or "?")),
                              "url": u})
        audio_url = None
        if audios:
            audio_url = audios[0].get("baseUrl") or audios[0].get("base_url")
        if qualities:
            return qualities, audio_url
    except Exception:
        pass
    return None


def _media(soup, base):
    """提取页面里的视频/音频/流媒体地址与 iframe 嵌入。"""
    items, embeds, seen = [], [], set()

    def add(u, source, kind=None):
        u = _absolutize(u, base)
        if not u or u in seen:
            return
        ext = _url_ext(u)
        fmt = STREAM_FMT.get(ext) or (ext[1:] if ext in MEDIA_EXTS or ext in FILE_EXTS
                                      else None)
        if kind is None:
            kind = "audio" if ext in AUDIO_EXTS else "video"
        if fmt is None:
            fmt = kind
        seen.add(u)
        items.append({"url": u, "fmt": fmt, "kind": kind, "source": source})

    for tag in soup.find_all(["video", "audio"]):
        kind = "video" if tag.name == "video" else "audio"
        if tag.get("src"):
            add(tag["src"], f"<{tag.name}>", kind)
        for s in tag.find_all("source"):
            stype = (s.get("type") or "").lower()
            skind = "audio" if stype.startswith("audio") else kind
            if s.get("src"):
                add(s["src"], "<source>", skind)
    for m in soup.find_all("meta"):
        key = (m.get("property") or m.get("name") or m.get("itemprop") or "").lower()
        if key in VIDEO_META_KEYS and m.get("content"):
            add(m["content"], "<meta>", "video")
    for a in soup.find_all("a", href=True):
        ext = _url_ext(a["href"])
        if ext in MEDIA_EXTS or ext in STREAM_FMT:
            add(a["href"], "<a>", "audio" if ext in AUDIO_EXTS else "video")
        elif ext in FILE_EXTS:
            add(a["href"], "<a>", "file")
    for sc in soup.find_all("script"):
        text = sc.string or sc.get_text() or ""
        info = _playinfo_data(text)
        if info:
            pi = _playinfo_dash(text)
            playback = {"is_preview": bool(info.get("is_preview")),
                        "full_duration": (info.get("timelength") or 0) / 1000}
            if pi:
                qualities, audio_url = pi
                vu = _absolutize(qualities[0]["url"], base)
                if vu and vu not in seen:
                    seen.add(vu)
                    items.append({"url": vu, "fmt": "dash-av", "kind": "video",
                                  "source": "<script:playinfo>", "qualities": qualities,
                                  "audio_url": audio_url, **playback})
                continue
            segments = info.get("durl") or []
            if segments:
                for segment in segments:
                    u = _absolutize(segment.get("url") or "", base)
                    if u and u not in seen:
                        seen.add(u)
                        items.append({"url": u, "fmt": "video", "kind": "video",
                                      "source": "<script:playinfo>",
                                      "duration": (segment.get("length") or 0) / 1000,
                                      **playback})
                continue
        for mm in MEDIA_URL_RE.finditer(text):
            add(mm.group(0), "<script>")
        # DASH 音视频分离（playinfo 类 JSON）：视频轨+音频轨配对成一项
        if '"dash"' in text.lower() or "__playinfo__" in text:
            pi = _playinfo_dash(text)
            if pi:
                qualities, audio_url = pi
                vu = _absolutize(qualities[0]["url"], base)
                if vu and vu not in seen:
                    seen.add(vu)
                    item = {"url": vu, "fmt": "dash-av", "kind": "video",
                            "source": "<script:playinfo>",
                            "qualities": [
                                {**q, "url": _absolutize(q["url"], base)}
                                for q in qualities],
                            "quality_id": qualities[0].get("id")}
                    if audio_url:
                        item["audio_url"] = _absolutize(audio_url, base)
                    items.append(item)
            else:
                vm, am = DASH_VIDEO_RE.search(text), DASH_AUDIO_RE.search(text)
                if vm:
                    vu = _absolutize(vm.group(1).replace("\\/", "/"), base)
                    if vu and vu not in seen:
                        seen.add(vu)
                        item = {"url": vu, "fmt": "dash-av", "kind": "video",
                                "source": "<script:dash>"}
                        if am:
                            item["audio_url"] = am.group(1).replace("\\/", "/")
                        items.append(item)
    for ifr in soup.find_all(["iframe", "embed"], src=True):
        u = _absolutize(ifr["src"], base)
        if u and u not in embeds:
            embeds.append(u)
        if len(embeds) >= MAX_EMBEDS:
            break
    return {"items": items[:MAX_MEDIA + MAX_FILES], "embeds": embeds}


# 只有这些容器类标签才值得做"类名疑似广告/导航"检查（跳过 span/a 等叶子，避免大页面 O(n²)）
NOISE_CHECK_TAGS = {"div", "section", "aside", "nav", "footer", "header", "ul",
                    "table", "article", "main", "figure", "form", "center",
                    "tbody", "tr", "td", "li"}


def _drop_noise(soup):
    for tag in soup.find_all(DROP_FOR_TEXT):
        tag.decompose()
    for tag in list(soup.find_all(True)):
        if getattr(tag, "decomposed", False):
            continue
        if tag.name not in NOISE_CHECK_TAGS:
            continue
        ident = " ".join(tag.get("class") or []) + " " + (tag.get("id") or "")
        if ident.strip() and NEGATIVE_RE.search(ident) and len(tag.get_text(strip=True)) < 3000:
            tag.decompose()


def _find_container(soup):
    for sel in ("article", "main", '[role="main"]', "#content", ".post-content",
                ".article-content", ".entry-content", "#main"):
        try:
            el = soup.select_one(sel)
        except Exception:
            continue
        if el and len(el.get_text(strip=True)) > 120:
            return el
    # 打分兜底：段落文字多的祖先节点大概率是正文容器
    scores = {}
    for p in soup.find_all(["p", "pre", "blockquote"]):
        text = p.get_text(" ", strip=True)
        if len(text) < 25:
            continue
        sc = min(len(text), 400)
        node = p
        for depth in range(4):
            node = node.parent
            if node is None or node.name in ("html", "body", "[document]"):
                break
            ident = " ".join(node.get("class") or []) + " " + (node.get("id") or "")
            bonus = 1.0
            if POSITIVE_RE.search(ident):
                bonus = 1.6
            elif NEGATIVE_RE.search(ident):
                bonus = 0.35
            scores[node] = scores.get(node, 0.0) + sc * (0.7 ** depth) * bonus
    if scores:
        best = max(scores, key=lambda k: scores[k])
        if scores[best] >= 150:
            return best
    return soup.body or soup


def _render(container):
    """返回 (纯文本行列表, Markdown 文本)。嵌套块只由最外层块输出一次。"""
    lines, plain = [], []
    for el in container.find_all(BLOCK_TAGS):
        if el.find_parent(BLOCK_TAGS):
            continue
        text = el.get_text(" ", strip=True)
        if not text:
            continue
        name = el.name
        if name[0] == "h" and name[1:].isdigit():
            lines.append("#" * int(name[1]) + " " + text)
            plain.append(text)
        elif name == "li":
            lines.append("- " + text)
            plain.append("• " + text)
        elif name == "pre":
            code = el.get_text().rstrip()
            lines.append("```\n" + code + "\n```")
            plain.append(code)
        elif name == "blockquote":
            lines.append("> " + text)
            plain.append(text)
        else:
            lines.append(text)
            plain.append(text)
    return plain, "\n\n".join(lines)


def _trafilatura_fallback(html):
    try:
        import trafilatura
    except ImportError:
        return ""
    try:
        return trafilatura.extract(html, include_comments=False, include_tables=True) or ""
    except Exception:
        return ""


def _minimal_page(fr, note=""):
    ctype = (fr.headers or {}).get("Content-Type", "") or ""
    text = fr.text if any(x in ctype.lower() for x in ("text/plain", "json")) else ""
    return {
        "url": fr.url, "final_url": fr.final_url, "status": fr.status,
        "content_type": ctype, "encoding": fr.encoding, "fetched_at": _now(),
        "title": "", "description": "", "author": "", "publish_time": "",
        "text": text, "markdown": "", "links": [], "images": [], "tables": [],
        "media": {"items": [], "embeds": []},
        "next": "", "meta": {}, "data": {},
        "warnings": [note] if note else [],
    }


def _extract_html(fr):
    html = fr.text
    soup = BeautifulSoup(html, PARSER)
    meta = _get_meta(soup)
    title = _title(soup, meta)
    author = _author(soup, meta)
    publish_time = _publish_time(soup, meta)
    links = _links(soup, fr.final_url)
    images = _images(soup, fr.final_url)
    tables = _tables(soup)
    media = _media(soup, fr.final_url)
    nxt = _next_link(soup, fr.final_url)

    # 性能：单次解析——链接/媒体/表格都提取完后，在同一棵树上清理再渲染正文
    for t in soup.find_all(["script", "style", "noscript", "template"]):
        t.decompose()
    _drop_noise(soup)
    container = _find_container(soup)
    plain_lines, markdown = _render(container)
    text = "\n\n".join(plain_lines)

    description = _pick(meta, "description", "og:description", "twitter:description")
    if not description:
        description = next((l for l in plain_lines if len(l) >= 40), "")

    warnings = []
    if len(text) < 80:
        t2 = _trafilatura_fallback(html)
        if t2 and len(t2) > len(text):
            text, markdown = t2, t2
        if len(text) < 80:
            warnings.append("正文很短：页面可能是 JS 渲染、需要登录或内容为空")

    return {
        "url": fr.url, "final_url": fr.final_url, "status": fr.status,
        "content_type": (fr.headers or {}).get("Content-Type", ""),
        "encoding": fr.encoding, "fetched_at": _now(),
        "title": title, "description": description,
        "author": author, "publish_time": publish_time,
        "text": text, "markdown": markdown,
        "links": links, "images": images, "tables": tables,
        "media": media,
        "next": nxt, "meta": meta, "data": {},
        "warnings": warnings,
    }


def extract_page(fr, include_html=False):
    """FetchResult -> 页面结果 dict。非网页内容返回精简结果。"""
    ctype = ((fr.headers or {}).get("Content-Type", "") or "").lower()
    if ctype and not any(x in ctype for x in ("html", "xml", "text/plain", "json")):
        page = _minimal_page(fr, f"非网页内容类型：{ctype}")
    elif "html" in ctype or "xml" in ctype or not ctype:
        page = _extract_html(fr)
    else:
        page = _minimal_page(fr)
    if include_html:
        page["html"] = fr.text
    return page
