# -*- coding: utf-8 -*-
"""站点级插件：必应搜索 RSS 结果抽取。

用于「小y找课程资料」的默认来源：把关键词拼进
https://cn.bing.com/search?q={关键词}&format=rss （必应官方的 RSS 输出口），
本插件把返回的 XML 解析成结构化结果，供小y读取标题、链接和摘要。

说明：format=rss 是必应提供给订阅器使用的机器可读格式，单次、低频使用。
"""
import xml.etree.ElementTree as ET
from urllib.parse import unquote, urlsplit

MANIFEST = {
    "name": "bing_rss_search",
    "version": "0.1.0",
    "description": "必应搜索 RSS 结果结构化抽取（小y课程资料来源）",
    "author": "uniscraper",
    "match": [r"(?:^|\.)bing\.com/search"],
}


def _keyword(url: str) -> str:
    for part in urlsplit(url).query.split("&"):
        if part.startswith("q="):
            return unquote(part[2:])
    return ""


def extract(ctx, page, html):
    url = page.get("final_url") or page.get("url") or ""
    if "bing.com/search" not in url:
        return
    try:
        root = ET.fromstring(html.strip().lstrip("\ufeff"))
    except ET.ParseError:
        page.setdefault("warnings", []).append("必应 RSS 内容不是合法 XML，可能被拦截或返回了验证页")
        page["data"] = {"type": "bing_rss", "status": "parse_error", "results": []}
        return
    results = []
    for item in root.iter("item"):
        title = (item.findtext("title") or "").strip()
        link = (item.findtext("link") or "").strip()
        snippet = " ".join(((item.findtext("description") or "").strip()).split())
        if not link:
            continue
        results.append({"title": title, "url": link, "snippet": snippet[:300]})
    page["data"] = {
        "type": "bing_rss",
        "status": "ok" if results else "empty",
        "query": _keyword(url),
        "results": results,
    }
    if results:
        page["markdown"] = "\n".join(
            f"{i}. [{r['title']}]({r['url']})\n   {r['snippet']}"
            for i, r in enumerate(results, 1)
        )
    else:
        page.setdefault("warnings", []).append("RSS 里没有结果条目，换一个关键词再试")
