# -*- coding: utf-8 -*-
"""考试日期与复习计划（工具4 第一片 · 纯本地规则，无模型，2026-11-12）。

数据：data/exams.json = [{ "id", "name", "date": "yyyy-mm-dd", "courseId": int|null,
"note": "", "createdAt": "ISO" }]。考试日期一律**由用户录入**，工具绝不猜。

复习计划生成（plan_review）：
- 用户选轮数（3/5/7），从"开始提前天数"到"考试前 1 天"均匀排开；
- 每轮生成一条**普通契约待办**，标题带「【复习计划】」前缀 + 轮次，due 当天 21:00；
- 不写任何新 schema 字段——所有端原样可见、可勾选、可删除，用户不要的轮次直接删待办即可；
- 今天的轮次不生成（过去/当天只保留考试日前最后一轮）；考试日期已过则拒绝生成。
"""
import json
import uuid
from datetime import date, datetime, timedelta
from pathlib import Path

MAX_EXAMS = 50


def _path(root):
    return Path(root) / "data" / "exams.json"


def _write_atomic(path: Path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def load_exams(root):
    try:
        items = json.loads(_path(root).read_text("utf-8"))
        return [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []


def add_exam(root, name, exam_date, course_id=None, note="", today=None):
    """录入考试。name ≤40；exam_date "yyyy-mm-dd" 或 date。返回 (ok, item 或 原因)。"""
    name = str(name or "").strip()
    if not name:
        return False, "考试名称不能为空"
    if isinstance(exam_date, date):
        d = exam_date
    else:
        try:
            d = date.fromisoformat(str(exam_date).strip())
        except ValueError:
            return False, "日期格式应为 2026-12-20"
    exams = load_exams(root)
    if len(exams) >= MAX_EXAMS:
        return False, "考试条目已达上限，先删掉已结束的"
    if any(e.get("name") == name[:40] and e.get("date") == d.isoformat() for e in exams):
        return False, "同名同日期的考试已经在列表里"
    item = {"id": uuid.uuid4().hex[:8], "name": name[:40], "date": d.isoformat(),
            "courseId": course_id, "note": str(note or "")[:200],
            "createdAt": datetime.now().astimezone().isoformat(timespec="seconds")}
    exams.append(item)
    try:
        _write_atomic(_path(root), exams)
    except OSError as exc:
        return False, f"保存失败：{exc}"
    return True, item


def remove_exam(root, exam_id):
    exams = load_exams(root)
    remaining = [e for e in exams if e.get("id") != exam_id]
    if len(remaining) == len(exams):
        return False, "考试不存在"
    try:
        _write_atomic(_path(root), remaining)
    except OSError as exc:
        return False, f"保存失败：{exc}"
    return True, "已删除（只删考试记录，不影响已生成的复习待办）"


def days_until(exam, today=None):
    """纯函数：距考试天数（当天=0；已过为负）。"""
    today = today or date.today()
    if isinstance(exam, str):
        exam = date.fromisoformat(exam)
    return (exam - today).days


def plan_review(root, exam_id, rounds=3, start_days=7, today=None):
    """生成复习计划待办。返回 (ok, 说明)。"""
    rounds = int(rounds)
    if rounds not in (2, 3, 4, 5, 7):
        return False, "轮数只支持 2/3/4/5/7"
    start_days = max(1, int(start_days))
    exam = next((e for e in load_exams(root) if e.get("id") == exam_id), None)
    if not exam:
        return False, "考试不存在"
    today = today or date.today()
    try:
        exam_day = date.fromisoformat(exam["date"])
    except ValueError:
        return False, "考试日期字段损坏"
    left = days_until(exam_day, today)
    if left < 0:
        return False, "考试日期已过，不再生成复习计划"
    # 排布：第 i 轮（1..rounds）均匀落在 [exam-start_days, exam-1]，周末无特殊对待，
    # 落在今天之前的轮次跳过（不补昨天），全部落空才算失败。
    from . import plan as plan_store  # 延迟导入避免循环
    created, skipped_past = [], 0
    for i in range(1, rounds + 1):
        if i == rounds:
            offset = 1                       # 最后一轮固定考前 1 天
        elif rounds > 2:
            offset = max(1, round(start_days * (rounds - i) / (rounds - 1)))
        else:
            offset = max(1, start_days)
        due_day = exam_day - timedelta(days=offset)
        if due_day < today:
            skipped_past += 1
            continue
        ok, result = plan_store.add_todo(
            root, f"【复习计划】{exam['name']} 第{i}/{rounds}轮",
            due=due_day.isoformat() + " 21:00", course_id=exam.get("courseId"))
        if not ok:
            return False, f"生成待办失败：{result}"
        created.append(result)
    if not created:
        return False, "没有可安排的轮次（剩余时间不足）——可以减少轮数"
    note = f"已生成 {len(created)} 轮复习待办（到考试还有 {left} 天）"
    if skipped_past:
        note += f"，跳过 {skipped_past} 轮已来不及的"
    return True, note + "；不需要的轮次直接在待办里删除"
