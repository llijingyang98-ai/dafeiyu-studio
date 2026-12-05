"""超星已授权可见的作业/考试详情提取。"""
import re
from urllib.parse import urljoin
from bs4 import BeautifulSoup

MANIFEST = {
    "name": "chaoxing_exam", "version": "0.1.0",
    "description": "提取超星试题、选项、我的答案及已公布的正确答案",
    "author": "uniscraper", "match": [r"https?://[^/]*chaoxing\.com/"],
}


def extract(ctx, page, html):
    soup = BeautifulSoup(html, "lxml")
    base = page.get("final_url") or page.get("url", "")
    if "passport2.chaoxing.com" in base or soup.title and "用户登录" in soup.title.get_text():
        page["data"] = {"type": "chaoxing_exam", "status": "login_required", "questions": []}
        page.setdefault("warnings", []).append("需要登录超星：请使用登录当前网站后重新抓取")
        return
    nodes = soup.select(".questionLi") or soup.select(".TiMu, .question-item")
    nodes = [n for n in nodes if not any(p in nodes for p in n.parents)]
    questions = []
    for node in nodes:
        def content(selector):
            el = node.select_one(selector)
            return el.get_text(" ", strip=True) if el else ""
        text = node.get_text("\n", strip=True)
        answers = {}
        for label, key in [("正确答案", "correct_answer"), ("参考答案", "reference_answer"), ("我的答案", "my_answer"), ("答案解析", "explanation")]:
            match = re.search(label + r"\s*[:：]\s*([^\n]*)", text)
            answers[key] = match.group(1).strip() if match else ""
        for key, selector in [("correct_answer", ".rightAnswerContent"), ("my_answer", ".stuAnswerContent"), ("explanation", ".qtAnalysis")]:
            value = content(selector)
            if value:
                answers[key] = value
        questions.append({
            "number": len(questions) + 1,
            "stem": content(".mark_name, .Zy_TItle, .question-title"),
            "options": [e.get_text(" ", strip=True) for e in node.select(".mark_letter li, .Zy_ulTop li, .answerBg li")],
            **answers,
            "images": [urljoin(base, e.get("data-src") or e.get("src")) for e in node.select("img") if e.get("data-src") or e.get("src")],
            "visible_text": text,
            "html": str(node),
        })
    page["data"] = {"type": "chaoxing_exam", "status": "extracted" if questions else "unrecognized", "questions": questions}
    if questions:
        page["markdown"] = "\n\n".join(f"### 第 {q['number']} 题\n\n{q['visible_text']}" for q in questions)
    else:
        page.setdefault("warnings", []).append("未识别到试题；需要登录、浏览器渲染或适配实际页面结构")
