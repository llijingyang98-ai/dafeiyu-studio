# -*- coding: utf-8 -*-
"""站点级插件示例：books.toscrape.com（一个专供爬虫练习的网站）。

演示 MANIFEST.match 的用法：只在匹配域名时生效，
把商品页/列表页抽成结构化数据放进 page["data"]。
"""
from bs4 import BeautifulSoup
from urllib.parse import urljoin

MANIFEST = {
    "name": "books_toscrape",
    "version": "0.1.1",
    "description": "books.toscrape.com 图书结构化抽取（演示站点级插件）",
    "author": "uniscraper",
    "match": [r"books\.toscrape\.com"],
}

RATING = {"one": 1, "two": 2, "three": 3, "four": 4, "five": 5}


def extract(ctx, page, html):
    soup = BeautifulSoup(html, "lxml")
    base = page.get("final_url") or page.get("url") or ""
    pm = soup.select_one(".product_main")
    if pm:  # 图书详情页
        data = {"type": "detail"}
        h1 = pm.select_one("h1")
        data["name"] = h1.get_text(strip=True) if h1 else ""
        price = pm.select_one(".price_color")
        data["price"] = price.get_text(strip=True) if price else ""
        av = pm.select_one(".availability")
        data["availability"] = av.get_text(strip=True) if av else ""
        stars = soup.select_one("p.star-rating")
        if stars:
            cls = " ".join(stars.get("class") or []).lower()
            data["rating"] = next((v for k, v in RATING.items() if k in cls), None)
        page["data"] = data
        return
    items = []  # 列表页
    for art in soup.select("article.product_pod"):
        a = art.select_one("h3 a")
        price = art.select_one(".price_color")
        stock = art.select_one(".instock.availability")
        href = urljoin(base, a["href"]) if a and a.has_attr("href") else ""
        items.append({
            "name": (a.get("title") or "") if a else "",
            "url": href,
            "price": price.get_text(strip=True) if price else "",
            "in_stock": "In stock" in (stock.get_text() if stock else ""),
        })
    if items:
        page["data"] = {"type": "listing", "products": items}
