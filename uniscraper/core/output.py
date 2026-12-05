# -*- coding: utf-8 -*-
"""结果输出：JSON / JSONL / CSV / Markdown / XLSX / HTML报告（+ 图片/媒体下载）。"""
import csv
import copy
import filecmp
import hashlib
import html
import json
import logging
import re
import shutil
import threading
import tempfile
import zipfile
from concurrent.futures import ThreadPoolExecutor
from collections.abc import Mapping
from datetime import datetime
from pathlib import Path, PureWindowsPath
from urllib.parse import quote, urlsplit

log = logging.getLogger("uniscraper.output")

IMG_EXTS = {".jpg", ".jpeg", ".png", ".gif", ".webp", ".svg", ".bmp", ".ico", ".avif"}


FLATTEN_FIELDS = ("url", "final_url", "status", "title", "description", "author",
                  "publish_time", "text", "link_count", "image_count",
                  "table_count", "media_count")


def flatten_page(page, fields=None):
    row = {
        "url": page.get("url"),
        "final_url": page.get("final_url"),
        "status": page.get("status"),
        "title": page.get("title"),
        "description": page.get("description"),
        "author": page.get("author"),
        "publish_time": page.get("publish_time"),
        "text": page.get("text"),
        "link_count": len(page.get("links") or []),
        "image_count": len(page.get("images") or []),
        "table_count": len(page.get("tables") or []),
        "media_count": len((page.get("media") or {}).get("items") or []),
    }
    if fields:
        row = {k: row.get(k) for k in fields if k in row}
    return row


def _table_md(rows):
    if not rows:
        return ""
    def esc(c):
        return str(c).replace("|", "\\|").replace("\n", " ")
    head = rows[0]
    lines = ["| " + " | ".join(esc(c) for c in head) + " |",
             "| " + " | ".join("---" for _ in head) + " |"]
    for r in rows[1:]:
        lines.append("| " + " | ".join(esc(c) for c in r) + " |")
    return "\n".join(lines)


def page_to_md(page):
    L = [f"# {page.get('title') or page.get('url', '未命名')}", ""]
    L.append(f"> 源地址：{page.get('url', '')}")
    if page.get("final_url") and page.get("final_url") != page.get("url"):
        L.append(f"> 最终地址：{page.get('final_url')}")
    if page.get("author"):
        L.append(f"> 作者：{page['author']}")
    if page.get("publish_time"):
        L.append(f"> 发布时间：{page['publish_time']}")
    L.append("")
    if page.get("description"):
        L += [page["description"], ""]
    body = page.get("markdown") or page.get("text") or ""
    if body:
        L += ["## 正文", "", body, ""]
    if page.get("data"):
        L += ["## 结构化数据（插件）", "", "```json",
              json.dumps(page["data"], ensure_ascii=False, indent=2, default=str), "```", ""]
    media = (page.get("media") or {}).get("items") or []
    if media:
        L += [f"## 媒体（{len(media)}）", ""]
        for it in media:
            saved = f" → 已保存 {it['saved']}" if it.get("saved") else ""
            L.append(f"- [{it.get('fmt')}]({it['url']}){saved}")
        embeds = (page.get("media") or {}).get("embeds") or []
        for u in embeds:
            L.append(f"- [embed]({u})")
        L.append("")
    for i, t in enumerate(page.get("tables") or [], 1):
        L += [f"## 表格 {i}", "", _table_md(t), ""]
    links = page.get("links") or []
    if links:
        L += ["## 链接", ""]
        for l in links[:100]:
            L.append(f"- [{l['text'] or l['href']}]({l['href']})")
        if len(links) > 100:
            L.append(f"- …共 {len(links)} 条")
        L.append("")
    imgs = page.get("images") or []
    if imgs:
        L += ["## 图片", ""]
        for im in imgs[:100]:
            L.append(f"- ![{im.get('alt', '')}]({im['src']})")
        if len(imgs) > 100:
            L.append(f"- …共 {len(imgs)} 张")
        L.append("")
    if page.get("warnings"):
        L += ["## 警告", ""] + [f"- {w}" for w in page["warnings"]] + [""]
    return "\n".join(L)


def _strip(results):
    return [{k: v for k, v in r.items() if k != "html"} for r in results]


def _spreadsheet_value(value):
    """Keep website text as text when a spreadsheet opens the export."""
    if not isinstance(value, str):
        return value
    value = re.sub(r"[\x00-\x08\x0b\x0c\x0e-\x1f]", "", value)
    if value.lstrip().startswith(("=", "+", "-", "@")):
        return "'" + value
    return value


def _export_xlsx(results, path, fields=None, errors=None):
    """Excel 导出：结果 / 媒体清单 / 失败清单 三个工作表。"""
    try:
        from openpyxl import Workbook
        from openpyxl.utils import get_column_letter
    except ImportError:
        log.warning("未安装 openpyxl，跳过 xlsx 输出（pip install openpyxl）")
        return None

    def fill(ws, header, rows):
        ws.append(header)
        for row in rows:
            ws.append([_spreadsheet_value(v) if isinstance(v, str)
                       else (None if v is None else v) for v in row])
        for j, h in enumerate(header, 1):
            ws.column_dimensions[get_column_letter(j)].width = min(60, max(12, len(str(h)) + 4))
        ws.freeze_panes = "A2"

    wb = Workbook()
    ws = wb.active
    ws.title = "结果"
    rows = [flatten_page(r, fields=fields) for r in results]
    header = list(rows[0].keys()) if rows else ["url"]
    fill(ws, header, [list(r.values()) for r in rows])

    ws2 = wb.create_sheet("媒体清单")
    media_header = ["来源页面", "类别", "格式", "地址", "已保存路径"]
    ws2.append(media_header)
    for r in results:
        src = r.get("final_url") or r.get("url") or ""
        for it in (r.get("media") or {}).get("items") or []:
            ws2.append([str(src)[:32000], str(it.get("kind") or ""),
                        str(it.get("fmt") or ""), str(it.get("url") or "")[:32000],
                        str(it.get("saved") or "")[:32000]])
    for j, h in enumerate(media_header, 1):
        ws2.column_dimensions[get_column_letter(j)].width = min(60, max(12, len(h) + 4))
    ws2.freeze_panes = "A2"

    if errors:
        ws3 = wb.create_sheet("失败清单")
        ws3.append(["网址", "原因"])
        for u, reason in errors:
            ws3.append([str(u)[:32000], _spreadsheet_value(str(reason))[:32000]])
        ws3.column_dimensions["A"].width = 60
        ws3.column_dimensions["B"].width = 40

    wb.save(path)
    return path


def download_images(pages, fetcher, out_dir, max_mb=20, workers=4, progress=None):
    """把各页图片并发下载到 out_dir/assets/，成功后在 images[i]["saved"] 记相对路径。

    progress: 回调 progress(fraction)，按完成的图片比例汇报。
    """
    out = Path(out_dir) / "assets"
    jobs, seen = [], {}
    for page in pages:
        for im in page.get("images") or []:
            src = im.get("src") or ""
            if not src or im.get("saved"):
                continue
            suffix = Path(urlsplit(src).path).suffix.lower()
            ext = suffix if suffix in IMG_EXTS else ".jpg"
            name = hashlib.sha1(src.encode("utf-8")).hexdigest()[:16] + ext
            dest = out / name
            if dest.exists():
                im["saved"] = f"assets/{name}"
                continue
            if src in seen:  # All references are marked only after download succeeds.
                seen[src].append(im)
                continue
            seen[src] = [im]
            jobs.append((src, dest))
    if not jobs:
        return 0
    out.mkdir(parents=True, exist_ok=True)
    local = threading.local()

    def work(job):
        src, dest = job
        if not hasattr(local, "fetcher"):
            local.fetcher = fetcher.clone()
            local.fetcher.delay = 0
        try:
            ok = local.fetcher.download_to(src, dest, max_mb=max_mb)
        except Exception as exc:
            log.warning("图片下载失败：%s（%s）", src, exc)
            ok = False
        return src, dest, ok

    done_n = 0
    with ThreadPoolExecutor(max_workers=max(1, workers)) as ex:
        for finished, (src, dest, ok) in enumerate(ex.map(work, jobs), 1):
            if ok:
                for im in seen[src]:
                    im["saved"] = f"assets/{dest.name}"
                done_n += 1
            if progress:
                try:
                    progress(finished / len(jobs))
                except Exception:
                    pass
    if done_n:
        log.info("已下载图片 %d 张 -> %s", done_n, out)
    return done_n


_REPORT_CSS = """:root{--acc:#4775f5;--bg:#f3f7fd;--card:#fff;--tx:#202e49;--mut:#7a89a4;--line:#e1e9f5}
*{box-sizing:border-box}body{font-family:"Segoe UI","Microsoft YaHei UI",sans-serif;
margin:0;background:var(--bg);color:var(--tx);line-height:1.65}a{color:#3968dc;text-decoration:none}
a:hover{text-decoration:underline}button,input,select{font:inherit}button,select{cursor:pointer}
.shell{max-width:1120px;margin:auto;padding:0 28px}.topbar{display:flex;align-items:center;
justify-content:space-between;height:80px;border-bottom:1px solid var(--line);gap:12px}
.brand{font-size:16px;font-weight:750;letter-spacing:.3px}.brand-mark{display:inline-grid;
place-items:center;width:34px;height:34px;background:var(--acc);color:white;border-radius:12px;margin-right:10px}
.eyebrow{font-size:11px;font-weight:700;letter-spacing:3px;color:var(--acc);margin:34px 0 10px}
header h1{font-size:38px;letter-spacing:-1px;margin:0;font-weight:750}header p{margin:8px 0 28px;color:var(--mut);font-size:14px}
.stats{display:grid;grid-template-columns:repeat(4,1fr);gap:16px;margin-bottom:30px}
.stat{background:var(--card);border:1px solid var(--line);border-radius:16px;padding:18px 22px}
.stat strong{display:block;font-size:29px;font-weight:650;line-height:1.4}.stat span{font-size:12px;color:var(--mut)}
.toolbar{display:flex;align-items:center;gap:12px;padding:12px;background:#eaf0fb;border-radius:14px;margin-bottom:12px}
input,select{border:1px solid var(--line);border-radius:9px;background:white;color:var(--tx);padding:10px 13px;min-height:44px}
input{flex:1;min-width:0}input:focus,select:focus{outline:2px solid #9bb8ff;outline-offset:1px}
.result-count{color:var(--mut);font-size:12px;margin:14px 2px 20px}.card{background:var(--card);
border:1px solid var(--line);border-radius:18px;padding:25px 28px;margin-bottom:18px;box-shadow:0 5px 18px #365b9d05}
.card[hidden],#empty[hidden]{display:none}.card-top{display:flex;align-items:flex-start;gap:15px}
.number{background:#edf2ff;color:#4775f5;min-width:38px;height:38px;display:grid;place-items:center;border-radius:12px;font-size:12px}
.card-heading{min-width:0;flex:1}.card h2{margin:0 0 4px;font-size:19px;font-weight:650;overflow-wrap:anywhere}
.meta{color:var(--mut);font-size:12px;overflow-wrap:anywhere}.source{font-size:12px;display:inline-block;margin-top:4px}
.chips{display:flex;gap:7px;flex-wrap:wrap;margin:16px 0}.chip{display:inline-block;background:#f1f4f0;
color:#62805c;border-radius:7px;padding:3px 9px;font-size:11px}.chip.neutral{background:#f0f4fa;color:#7484a0}
.chip.warn{background:#fff2df;color:#a66a1e}.desc{font-size:13px;color:#686d70;margin:12px 0}
.pre{white-space:pre-wrap;overflow-wrap:anywhere;background:#f8faff;border:1px solid #ebf0f8;
border-radius:12px;padding:18px;font-size:13px;line-height:1.95;max-height:260px;overflow:auto}
.thumbs{display:flex;flex-wrap:wrap;gap:8px;margin-top:16px}.thumbs img{width:138px;height:96px;
object-fit:cover;border-radius:10px;background:#edf2fa;border:1px solid var(--line)}
details{margin-top:14px}summary{cursor:pointer;color:#626966;font-size:12px;padding:6px 0}
ul{margin:8px 0;padding-left:20px;font-size:12px}li{margin:6px 0;overflow-wrap:anywhere}
.table-wrap{overflow:auto;margin-top:12px}table{width:100%;border-collapse:collapse;font-size:12px}
td,th{padding:10px;text-align:left;border-bottom:1px solid var(--line)}th{background:#f8faff}
.empty{text-align:center;padding:48px 20px;color:var(--mut);border:1px dashed #ccd9ee;border-radius:16px}
footer{text-align:center;color:var(--mut);font-size:11px;padding:26px 0 35px}
@media(max-width:650px){.shell{padding:0 16px}.topbar{height:64px}header h1{font-size:28px}
.stats{grid-template-columns:repeat(2,1fr);gap:10px}.stat{padding:14px}.toolbar{flex-wrap:wrap}
input{flex-basis:100%}select{flex:1}.card{padding:20px 16px}.thumbs img{width:110px;height:80px}}
@media print{body{background:white}.toolbar,.result-count{display:none}.shell{max-width:none}
.pre{max-height:none;overflow:visible}.card{break-inside:avoid;box-shadow:none}.topbar{height:55px}}
"""


_REPORT_JS = """const search=document.getElementById('search');
const kind=document.getElementById('kind');
const cards=Array.from(document.querySelectorAll('.card'));
const indexed=cards.map(card=>({card,text:card.textContent.toLocaleLowerCase()}));
function filter(){const q=search.value.trim().toLocaleLowerCase();let count=0;
for(const item of indexed){const visible=(!q||item.text.includes(q))&&
(kind.value==='all'||item.card.dataset.kinds.split(' ').includes(kind.value));
item.card.hidden=!visible;if(visible)count++;}
document.getElementById('count').textContent='显示 '+count+' / '+cards.length+' 篇资料';
document.getElementById('empty').hidden=count!==0;}
search.addEventListener('input',filter);kind.addEventListener('change',filter);filter();
document.addEventListener('keydown',e=>{if((e.ctrlKey||e.metaKey)&&e.key==='k'){
e.preventDefault();search.focus();}});"""


def _safe_href(value):
    """Only web links can originate in scraped content."""
    value = str(value or "").strip()
    try:
        parts = urlsplit(value)
        if parts.scheme.lower() in ("http", "https") and parts.netloc:
            return html.escape(value, quote=True)
    except ValueError:
        pass
    return ""


def _local_asset(value, root):
    """Resolve a downloaded file only if it stays inside this export directory."""
    if not value or not isinstance(value, (str, Path)):
        return None
    try:
        path = Path(value)
        candidates = [path] if path.is_absolute() else [root / path, path]
        for candidate in candidates:
            candidate = candidate.resolve()
            if candidate.is_file() and candidate.is_relative_to(root.resolve()):
                return candidate
    except (OSError, ValueError):
        pass
    return None


def _asset_href(item, root, key="url", asset_files=None):
    if asset_files is not None and item.get("saved") in asset_files:
        return quote(str(item["saved"]), safe="/")
    saved = _local_asset(item.get("saved"), root)
    if saved:
        return quote(saved.relative_to(root.resolve()).as_posix(), safe="/")
    return _safe_href(item.get(key))


def export_html_report(results, out_dir, asset_root=None, asset_files=None):
    """生成可全文搜索、按媒体筛选的离线资料库；页面内容始终作为文本。"""
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    asset_root = Path(asset_root) if asset_root is not None else out
    p = out / "results.html"
    cards = []
    for i, r in enumerate(results, 1):
        title = html.escape(r.get("title") or r.get("url") or f"页面 {i}")
        raw_url = r.get("final_url") or r.get("url") or ""
        url = html.escape(str(raw_url))
        href = _safe_href(raw_url)
        chips = [f'<span class="chip">HTTP {html.escape(str(r.get("status", "")))}</span>']
        body = str(r.get("text") or "")
        media = (r.get("media") or {}).get("items") or []
        images = r.get("images") or []
        tables = r.get("tables") or []
        chips.append(f'<span class="chip neutral">{len(body):,} 字</span>')
        kinds = {"text"} if body else set()
        if images:
            kinds.add("image")
            chips.append(f'<span class="chip neutral">{len(images)} 张图片</span>')
        if tables:
            kinds.add("table")
            chips.append(f'<span class="chip neutral">{len(tables)} 个表格</span>')
        if media:
            kinds.add("media")
            chips.append(f'<span class="chip neutral">{len(media)} 个媒体</span>')
        for w in r.get("warnings") or []:
            chips.append(f'<span class="chip warn">{html.escape(str(w))}</span>')
        source = (f'<a class="source" href="{href}" target="_blank" '
                  f'rel="noopener noreferrer">{url} ↗</a>') if href else f'<div class="meta">{url}</div>'
        inner = [f'<div class="card-top"><span class="number">{i:02d}</span>'
                 f'<div class="card-heading"><h2>{title}</h2>{source}</div></div>',
                 f'<div class="chips">{"".join(chips)}</div>']
        if r.get("description"):
            inner.append(f'<p class="desc">{html.escape(str(r["description"]))}</p>')
        if body:
            inner.append(f'<div class="pre">{html.escape(body)}</div>')
        if images:
            thumbs = []
            for im in images[:24]:
                src = _asset_href(im, asset_root, "src", asset_files=asset_files)
                if src:
                    thumbs.append(f'<a href="{src}" target="_blank" rel="noopener noreferrer">'
                                  f'<img loading="lazy" referrerpolicy="no-referrer" src="{src}" '
                                  f'alt="{html.escape(str(im.get("alt") or ""), quote=True)}"></a>')
            thumbs = "".join(thumbs)
            inner.append(f'<div class="thumbs">{thumbs}</div>')
        if media:
            lis = []
            for it in media:
                src = _asset_href(it, asset_root, asset_files=asset_files)
                label = html.escape(str(it.get("url") or "媒体文件")[:160])
                link = f'<a href="{src}" target="_blank" rel="noopener noreferrer">{label}</a>' if src else label
                lis.append(f'<li>[{html.escape(str(it.get("fmt") or "文件"))}] {link}</li>')
            inner.append(f'<details><summary>查看 {len(media)} 个媒体与附件</summary><ul>{"".join(lis)}</ul></details>')
        for n, table in enumerate(tables, 1):
            rows = []
            for ri, row in enumerate(table):
                tag = "th" if ri == 0 else "td"
                rows.append("<tr>" + "".join(f"<{tag}>{html.escape(str(cell))}</{tag}>" for cell in row) + "</tr>")
            inner.append(f'<details><summary>表格 {n}</summary><div class="table-wrap"><table>'
                         f'{"".join(rows)}</table></div></details>')
        cards.append(f'<article class="card" data-kinds="{" ".join(sorted(kinds))}">' + "".join(inner) + "</article>")
    characters = sum(len(str(r.get("text") or "")) for r in results)
    image_count = sum(len(r.get("images") or []) for r in results)
    media_count = sum(len((r.get("media") or {}).get("items") or []) for r in results)
    stats = "".join(f'<div class="stat"><strong>{v:,}</strong><span>{k}</span></div>' for v, k in
                    ((len(results), "已收集页面"), (characters, "正文字符"), (image_count, "图片资源"), (media_count, "媒体与附件")))
    doc = f"""<!doctype html><html lang="zh"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width,initial-scale=1">
<meta name="referrer" content="no-referrer">
<title>UniScraper 抓取报告</title><style>{_REPORT_CSS}</style></head><body><div class="shell">
<div class="topbar"><div class="brand"><span class="brand-mark">U</span>大肥鱼 · UniScraper</div>
<span class="meta">我的资料库 / COLLECTION</span></div>
<header><div class="eyebrow">COLLECT. ORGANIZE. DISCOVER.</div><h1>把发现，变成收藏。</h1>
<p>UniScraper 抓取报告 · 生成于 {datetime.now().strftime('%Y-%m-%d %H:%M')} · 本地可搜索资料库</p></header>
<section class="stats" aria-label="资料统计">{stats}</section>
<main><div class="toolbar"><input id="search" type="search" placeholder="搜索标题、网址或正文…  Ctrl + K" aria-label="搜索资料">
<select id="kind" aria-label="筛选内容类型"><option value="all">全部内容</option><option value="text">含正文</option>
<option value="image">含图片</option><option value="media">含媒体 / 附件</option><option value="table">含表格</option></select></div>
<div class="result-count" id="count" aria-live="polite">共 {len(results)} 篇资料</div>
{''.join(cards)}<div class="empty" id="empty" hidden>没有匹配的资料，请尝试其他关键词或筛选条件。</div>
<noscript><p class="meta">浏览器禁用脚本时仍可阅读全部资料；搜索与筛选需要启用 JavaScript。</p></noscript></main>
<footer>大肥鱼 · UniScraper &nbsp; / &nbsp; 让每一次发现都有迹可循</footer></div>
<script>{_REPORT_JS}</script></body></html>"""
    p.write_text(doc, encoding="utf-8")
    return p


def export_failed(errors, out_dir):
    """失败清单：每行 "url<TAB>原因"，可重新喂给任务队列。返回路径或 None。"""
    if not errors:
        return None
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    p = out / "failed.txt"
    p.write_text("\n".join(f"{u}\t{reason}" for u, reason in errors) + "\n",
                 encoding="utf-8")
    log.warning("失败 %d 项，清单已写入 %s", len(errors), p)
    return p


def _prepare_assets(results, source_dir, default_root, target_root=None):
    """Make portable records from one explicit source root per page.

    A mapping is keyed by the original page URL, with final_url as fallback. A
    missing mapping entry grants no file access, even to another page's root.
    """
    cleaned = copy.deepcopy(results)
    attachments = {}
    by_source = {}
    reserved_names = {}
    default_root = Path(default_root).resolve()
    target_root = Path(target_root).resolve() if target_root is not None else None

    def same_file_or_content(source, candidate):
        try:
            return candidate.resolve() == source or (candidate.is_file() and filecmp.cmp(source, candidate, shallow=False))
        except OSError:
            return False

    def available_name(relative, source):
        # ZIPs must remain safe to extract on a case-insensitive Windows volume.
        reserved = reserved_names.get(relative.casefold())
        if reserved is not None and reserved != source:
            return False
        if target_root is not None:
            candidate = target_root / relative
            if not candidate.resolve().is_relative_to(target_root):
                raise ValueError("导出附件目录指向了保存目录之外，请选择其他输出目录")
            if candidate.exists() and not same_file_or_content(source, candidate):
                return False
        return True

    for page in cleaned:
        if isinstance(source_dir, Mapping):
            source_value = source_dir.get(page.get("url")) or source_dir.get(page.get("final_url"))
            source_root = Path(source_value).resolve() if source_value is not None else None
        else:
            source_root = Path(source_dir).resolve() if source_dir is not None else default_root
        items = list(page.get("images") or []) + list((page.get("media") or {}).get("items") or [])
        for item in items:
            if "saved" not in item:
                continue
            source = _local_asset(item["saved"], source_root) if source_root is not None else None
            if source:
                relative = source.relative_to(source_root).as_posix()
                if relative.split("/", 1)[0] in ("assets", "media"):
                    if source in by_source:
                        item["saved"] = by_source[source]
                        continue
                    original = Path(relative)
                    token = hashlib.sha1(str(source).encode("utf-8")).hexdigest()[:10]
                    attempt = 0
                    while not available_name(relative, source):
                        attempt += 1
                        suffix = f"-{token}" + (f"-{attempt}" if attempt > 1 else "")
                        relative = (original.parent / f"{original.stem}{suffix}{original.suffix}").as_posix()
                    item["saved"] = relative
                    attachments[relative] = source
                    reserved_names[relative.casefold()] = source
                    by_source[source] = relative
                    continue
            item.pop("saved", None)
    return cleaned, attachments


def _export_bundle(results, out_dir, fields=None, errors=None, source_dir=None,
                   save_html=False):
    """Bundle only this result's files; never scan arbitrary directories."""
    root = Path(out_dir).resolve()
    cleaned, attachments = _prepare_assets(results if save_html else _strip(results),
                                           source_dir, root)

    def redact_paths(value):
        if isinstance(value, dict):
            return {k: redact_paths(v) for k, v in value.items()}
        if isinstance(value, list):
            return [redact_paths(v) for v in value]
        if isinstance(value, str) and (PureWindowsPath(value).is_absolute() or value.startswith("/")):
            # File metadata occasionally contains an absolute local path; keep the basename.
            return PureWindowsPath(value).name if "\\" in value else Path(value).name
        return value

    cleaned = redact_paths(cleaned)
    destination = root / "results.zip"
    with tempfile.TemporaryDirectory(prefix=".bundle-", dir=root) as temp:
        stage = Path(temp)
        generated = export(cleaned, stage, fmt="json", save_html=save_html,
                           fields=fields, errors=errors)
        generated += export(cleaned, stage, fmt="md", fields=fields)
        generated.append(export_html_report(cleaned, stage, asset_files=attachments))
        pending = stage / "bundle.zip"
        with zipfile.ZipFile(pending, "w", compression=zipfile.ZIP_DEFLATED) as archive:
            for path in generated:
                archive.write(path, Path(path).relative_to(stage).as_posix())
            for relative, source in attachments.items():
                archive.write(source, relative)
        pending.replace(destination)
    return destination


def export(results, out_dir, fmt="json", save_html=False, fields=None, errors=None,
           source_dir=None):
    """Export results with optional attachment roots.

    source_dir may be a directory or {page_url: directory}. ZIP reads only the
    referenced assets within each page's assigned root. Report/all copy those
    assets into out_dir so the exported report remains usable when moved.
    """
    out = Path(out_dir)
    out.mkdir(parents=True, exist_ok=True)
    if fmt == "zip":
        return [_export_bundle(results, out, fields=fields, errors=errors,
                               source_dir=source_dir, save_html=save_html)]
    fmts = ["json", "jsonl", "csv", "md", "report"] if fmt == "all" else [fmt]
    paths = []

    if "report" in fmts and source_dir is not None:
        results, attachments = _prepare_assets(results, source_dir, out, target_root=out)
        for relative, source in attachments.items():
            target = out / relative
            if target.resolve() == source:
                continue
            if target.is_file() and filecmp.cmp(source, target, shallow=False):
                continue
            target.parent.mkdir(parents=True, exist_ok=True)
            shutil.copy2(source, target)

    if "report" in fmts:
        p = export_html_report(results, out)
        paths.append(p)

    if "xlsx" in fmts:
        p = _export_xlsx(results, out / "results.xlsx", fields=fields, errors=errors)
        if p:
            paths.append(p)

    if "json" in fmts:
        p = out / "results.json"
        p.write_text(json.dumps(_strip(results), ensure_ascii=False, indent=2, default=str),
                     encoding="utf-8")
        paths.append(p)

    if "jsonl" in fmts:
        p = out / "results.jsonl"
        with p.open("w", encoding="utf-8") as f:
            for r in _strip(results):
                f.write(json.dumps(r, ensure_ascii=False, default=str) + "\n")
        paths.append(p)

    if "csv" in fmts:
        p = out / "results.csv"
        rows = [flatten_page(r, fields=fields) for r in results]
        with p.open("w", encoding="utf-8-sig", newline="") as f:  # BOM 让 Excel 正确显示中文
            if rows:
                w = csv.DictWriter(f, fieldnames=list(rows[0].keys()))
                w.writeheader()
                w.writerows({k: _spreadsheet_value(v) for k, v in row.items()} for row in rows)
        paths.append(p)

    if "md" in fmts:
        pd = out / "pages"
        pd.mkdir(exist_ok=True)
        for i, r in enumerate(results, 1):
            title = r.get("title") or "page"
            slug = re.sub(r"[^\w\-]+", "-", title)[:40].strip("-") or "page"
            p = pd / f"page_{i:03d}_{slug}.md"
            p.write_text(page_to_md(r), encoding="utf-8")
            paths.append(p)

    if save_html:
        pd = out / "html"
        pd.mkdir(exist_ok=True)
        for i, r in enumerate(results, 1):
            if r.get("html"):
                p = pd / f"page_{i:03d}.html"
                p.write_text(r["html"], encoding="utf-8")
                paths.append(p)

    p = export_failed(errors or [], out)
    if p:
        paths.append(p)
    return paths
