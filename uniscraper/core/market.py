# -*- coding: utf-8 -*-
"""插件市场：从 本地目录 / index.json 文件 / 远程 URL 列出可安装插件。"""
import json
import logging
import re
from pathlib import Path

import requests

log = logging.getLogger("uniscraper.market")


def load_index(source):
    """返回 (市场名, 插件条目列表)。

    source 支持：
    - 本地目录：有 index.json 就按它列；没有就直接扫描目录里的 .py 插件
    - index.json 文件路径或 http(s) URL（JSON 里 plugins[].url 支持相对路径）
    条目：{"name", "version", "description", "url"(可安装来源)}
    """
    source = (source or "").strip()
    if re.match(r"^https?://", source, re.I):
        r = requests.get(source, timeout=20,
                         headers={"User-Agent": "uniscraper-market"})
        r.raise_for_status()
        data = r.json()
        base = source.rsplit("/", 1)[0] + "/"
        entries = _normalize(data, base)
        return data.get("name") or source, entries

    p = Path(source)
    if p.is_file() and p.suffix.lower() == ".json":
        data = json.loads(p.read_text("utf-8"))
        base = str(p.parent) + "/"
        return data.get("name") or str(p), _normalize(data, base)

    if p.is_dir():
        idx = p / "index.json"
        if idx.exists():
            data = json.loads(idx.read_text("utf-8"))
            return data.get("name") or str(p), _normalize(data, str(p) + "/")
        entries = []
        for f in sorted(p.glob("*.py")):
            if f.name.startswith("_"):
                continue
            entries.append({"name": f.stem, "version": "-", "description": "",
                            "url": str(f)})
        return f"本地目录：{p}", entries

    raise ValueError(f"市场来源不存在或无法识别：{source}")


def _normalize(data, base):
    entries = []
    for it in data.get("plugins") or []:
        url = str(it.get("url") or it.get("file") or "")
        if url and not re.match(r"^https?://", url) and not Path(url).is_absolute():
            url = base + url
        if url:
            entries.append({
                "name": str(it.get("name") or Path(url).stem),
                "version": str(it.get("version") or "-"),
                "description": str(it.get("description") or ""),
                "url": url,
            })
    return entries
