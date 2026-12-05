# -*- coding: utf-8 -*-
"""示例插件：演示钩子写法，不修改任何数据。可复制它改成自己的插件。"""
MANIFEST = {
    "name": "hello",
    "version": "0.1.0",
    "description": "示例插件：演示五个钩子，默认不打扰抓取",
    "author": "uniscraper",
}


def before_request(ctx, req):
    # 想加自定义请求头就取消注释：
    # req["headers"]["X-UniScraper"] = "hello"
    pass


def after_response(ctx, res):
    # 拿到原始响应，可以在这里做解密/替换等预处理
    pass


def extract(ctx, page, html):
    # 按站点抽结构化数据（配合 MANIFEST.match 使用）
    pass


def on_result(ctx, page):
    # 每页最终结果，可在此写库/推送到别处
    pass


def on_error(ctx, err):
    pass
