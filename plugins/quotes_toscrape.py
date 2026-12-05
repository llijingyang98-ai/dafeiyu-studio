# -*- coding: utf-8 -*-
"""站点级插件示例：quotes.toscrape.com（专供爬虫练习的名言网站）。"""
from bs4 import BeautifulSoup

MANIFEST = {
    "name": "quotes_toscrape",
    "version": "0.1.0",
    "description": "quotes.toscrape.com 名言结构化抽取（演示站点级插件）",
    "author": "uniscraper",
    "match": [r"quotes\.toscrape\.com"],
}


def extract(ctx, page, html):
    soup = BeautifulSoup(html, "lxml")
    quotes = []
    for q in soup.select("div.quote"):
        text = q.select_one("span.text")
        author = q.select_one("small.author")
        quotes.append({
            "text": text.get_text(strip=True) if text else "",
            "author": author.get_text(strip=True) if author else "",
            "tags": [t.get_text(strip=True) for t in q.select("a.tag")],
        })
    if quotes:
        page["data"] = {"quotes": quotes}
