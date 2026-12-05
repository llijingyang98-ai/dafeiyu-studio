# -*- coding: utf-8 -*-
"""课程资料正文存档（工具2 课程资料中心 · 第一块硬功能，2026-11-12）。

资料收藏（materials.json，跨端契约）里的条目一键采集正文，存成 Markdown 到
`output/资料存档/`；存档索引 `data/material_archives.json` 是**本机文件**，
不进共享契约——materials.json 零改动，其他端不受影响。

- 复用工作台现成采集管线（core.http.Fetcher + core.extract.extract_page），
  不新增依赖；本地回环地址自动绕系统代理（http.py 既有行为，测试友好）；
- 重复存档 = 覆盖为最新快照（索引里留历史时间戳由本次写入覆盖）；
- 失败路径全部人话：网络不通/网站报错/需要登录的页面，不给英文堆栈。
"""
import json
import logging
import re
import uuid
from datetime import datetime
from pathlib import Path

log = logging.getLogger("uniscraper.archive")

_INDEX = "data/material_archives.json"
_DIR_NAME = "资料存档"


def _index_path(root):
    return Path(root) / "data" / "material_archives.json"


def _write_atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def load_archive_index(root):
    """存档索引：{material_id: {path, savedAt, title, url, chars}}。损坏/缺失按空。"""
    try:
        data = json.loads(_index_path(root).read_text("utf-8"))
        return data if isinstance(data, dict) else {}
    except (OSError, ValueError):
        return {}


def _safe_name(text):
    text = re.sub(r'[\\/:*?"<>|\r\n]+', "_", str(text or "")).strip("._ ")
    return (text or "未命名")[:60]


def archive_material(root, material, fetch_timeout=15.0):
    """把一条资料收藏的网页正文存成 Markdown。material 至少含 id/url/title。

    返回 (ok, 说明)。成功说明里带存档文件路径。
    """
    from .http import FetchError, Fetcher
    from .extract import extract_page

    url = str((material or {}).get("url") or "").strip()
    mid = str((material or {}).get("id") or "").strip()
    title = str((material or {}).get("title") or "").strip() or "未命名资料"
    if not re.match(r"^https?://", url):
        return False, "只有 http(s) 链接才能存档正文"
    if not mid:
        return False, "资料条目缺少 id（旧数据？）——先从小y拉取一次收藏"
    fetcher = Fetcher(timeout=fetch_timeout, retries=1)
    try:
        fr = fetcher.fetch(url)
    except FetchError as exc:
        reason = exc.reason or str(exc)
        return False, (f"抓取失败：{reason}——检查网络后可再点一次；"
                       f"需要登录的网站先在「抓取」页登录")
    except Exception as exc:  # 未预期异常也归到人话
        log.warning("存档采集异常 %s: %s", url, exc)
        return False, f"抓取失败：{exc}"
    if getattr(fr, "status", 0) != 200:
        return False, f"网站返回 HTTP {fr.status}——网页可能已失效或被防盗链拦截"
    try:
        page = extract_page(fr)
    except Exception as exc:
        return False, f"正文解析失败：{exc}"
    text = str(page.get("text") or "").strip()
    if not text:
        return False, "没抓到正文（可能是需要登录、或纯图片/动态渲染的页面）"
    real_title = str(page.get("title") or "").strip() or title
    course = str((material or {}).get("courseName") or "").strip() or "未关联课程"
    now = datetime.now().astimezone()
    out_dir = Path(root) / "output" / _DIR_NAME
    fname = f"{_safe_name(real_title)}-{mid}.md"
    out = out_dir / fname
    body = ("---\n"
            f"来源: {url}\n"
            f"课程: {course}\n"
            f"存档时间: {now:%Y-%m-%d %H:%M}\n"
            f"网页标题: {_safe_name(real_title)}\n"
            "---\n\n"
            f"# {real_title}\n\n{text}\n")
    try:
        out_dir.mkdir(parents=True, exist_ok=True)
        out.write_text(body, "utf-8", newline="")
    except OSError as exc:
        return False, f"存档写入失败：{exc}"
    index = load_archive_index(root)
    index[mid] = {"path": str(out), "savedAt": now.isoformat(timespec="seconds"),
                  "title": real_title[:120], "url": url, "chars": len(text)}
    try:
        _write_atomic(_index_path(root), index)
    except OSError as exc:
        return False, f"存档已写入，但索引更新失败：{exc}"
    return True, f"已存档：{out}"


def open_archive(root, material_id):
    """返回存档文件路径（没有则 None）。"""
    info = load_archive_index(root).get(str(material_id))
    if not info:
        return None
    path = Path(info.get("path") or "")
    return path if path.is_file() else None
