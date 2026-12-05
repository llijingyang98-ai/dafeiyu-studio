# -*- coding: utf-8 -*-
"""课程首页展示层纯函数：倒计时、今日时间轴、逾期待办。

只做文案与状态计算，不读写文件、不依赖 Tk，便于单元测试。
"""
from datetime import datetime, timedelta

from . import plan as plan_store


def _parse_hhmm(value):
    try:
        hour, minute = str(value).strip().split(":")[:2]
        hour, minute = int(hour), int(minute)
    except (TypeError, ValueError):
        return None
    if 0 <= hour <= 23 and 0 <= minute <= 59:
        return hour, minute
    return None


def parse_due(value):
    """契约 due 为 'yyyy-mm-dd HH:MM' 或 null；解析失败返回 None。"""
    if not value:
        return None
    try:
        return datetime.strptime(str(value).strip(), "%Y-%m-%d %H:%M")
    except ValueError:
        return None


def format_span(seconds):
    """把秒数格式化为「X天X小时X分钟」（2026-11-11 用户要求，替换纯分钟/纯小时显示）。

    满 1 天显示天小时分钟；不足 1 天只显示小时分钟；不足 1 小时只显示分钟；
    按项目文案习惯，不足 1 分钟显示「不到 1 分钟」。
    """
    seconds = max(0, int(seconds))
    days, rem = divmod(seconds // 60, 1440)
    hours, minutes = divmod(rem, 60)
    if days:
        return f"{days}天{hours}小时{minutes}分钟"
    if hours:
        return f"{hours}小时{minutes}分钟"
    if minutes:
        return f"{minutes}分钟"
    return "不到 1 分钟"


def class_timing(course, now=None):
    """一节课相对 now 的状态：before / during / after / unknown。

    分钟数向上取整，避免“还有 0 分钟”的尴尬文案。
    """
    now = now or datetime.now()
    start, end = _parse_hhmm(course.get("start")), _parse_hhmm(course.get("end"))
    if start is None:
        return {"state": "unknown", "minutes": None, "progress": 0.0}
    day = now.replace(hour=0, minute=0, second=0, microsecond=0)
    start_at = day.replace(hour=start[0], minute=start[1])
    if end is None:
        end_at = start_at + timedelta(minutes=45)
    else:
        end_at = day.replace(hour=end[0], minute=end[1])
        if end_at < start_at:
            end_at += timedelta(days=1)
    if now < start_at:
        minutes = int((start_at - now).total_seconds() // 60)
        if (start_at - now).total_seconds() % 60:
            minutes += 1
        return {"state": "before", "minutes": max(0, minutes), "progress": 0.0,
                "start_at": start_at, "end_at": end_at}
    if now <= end_at:
        total = max(1.0, (end_at - start_at).total_seconds())
        progress = min(1.0, max(0.0, (now - start_at).total_seconds() / total))
        minutes = int((end_at - now).total_seconds() // 60)
        if (end_at - now).total_seconds() % 60:
            minutes += 1
        return {"state": "during", "minutes": max(0, minutes), "progress": progress,
                "start_at": start_at, "end_at": end_at}
    return {"state": "after", "minutes": None, "progress": 1.0,
            "start_at": start_at, "end_at": end_at}


def hero_status(schedule, now=None):
    """首页“此刻”卡：正在上的课优先，否则最近一节，最后才是没课。

    返回 {mode, title, time_text, room, teacher, detail, progress}。
    mode: current / next / done / empty
    """
    now = now or datetime.now()
    courses = plan_store.courses_on(schedule, now.strftime("%Y-%m-%d"))
    if not courses:
        mode = "done" if schedule else "empty"
        title = "今天没有更多课了" if schedule else "还没有课表"
        detail = "可以安心做点自己的事" if schedule else "导入课表后，这里会显示下一节课"
        return {"mode": mode, "title": title, "time_text": "", "room": "",
                "teacher": "", "detail": detail, "progress": 0.0, "course": None}

    current = None
    upcoming = None
    for course in courses:
        timing = class_timing(course, now)
        if timing["state"] == "during":
            current = (course, timing)
            break
        if timing["state"] == "before" and upcoming is None:
            upcoming = (course, timing)
    picked = current or upcoming
    if picked is None:
        return {"mode": "done", "title": "今天没有更多课了", "time_text": "",
                "room": "", "teacher": "", "detail": "今天已下课，注意休息",
                "progress": 0.0, "course": None}
    course, timing = picked
    if timing["state"] == "during":
        mode, detail = "current", f"还剩 {format_span(timing['minutes'] * 60)}"
    else:
        mode = "next"
        detail = "马上开始" if timing["minutes"] == 0 else f"还有 {format_span(timing['minutes'] * 60)}"
    return {"mode": mode, "title": course.get("name") or "未命名课程",
            "time_text": f"{course.get('start', '')} - {course.get('end', '')}".strip(" -"),
            "room": course.get("classroom") or "", "teacher": course.get("teacher") or "",
            "detail": detail, "progress": timing["progress"], "course": course}


def timeline_rows(schedule, date_key, now=None):
    """今日课程行 + 状态（past/during/next），供表格着色。"""
    now = now or datetime.now()
    rows = []
    next_marked = False
    for course in plan_store.courses_on(schedule, date_key):
        timing = class_timing(course, now)
        state = timing["state"]
        if state == "after":
            state = "past"
        if state == "before" and not next_marked:
            state, next_marked = "next", True
        elif state == "before":
            state = "future"
        rows.append({"course": course, "state": state, "timing": timing})
    return rows


def upcoming_courses(schedule, now=None, limit=3):
    """今天接下来（含正在上）的课程，最多 limit 节。"""
    now = now or datetime.now()
    out = []
    for course in plan_store.courses_on(schedule, now.strftime("%Y-%m-%d")):
        timing = class_timing(course, now)
        if timing["state"] in ("before", "during"):
            out.append(course)
        if len(out) >= limit:
            break
    return out


def overdue_todos(todos, now=None):
    """未完成且已过期的待办（解析失败不计）。"""
    now = now or datetime.now()
    out = []
    for todo in todos or []:
        if not isinstance(todo, dict) or todo.get("cancelled") is True or todo.get("done"):
            continue
        due = parse_due(todo.get("due"))
        if due is not None and due < now:
            out.append(todo)
    return out


def due_text(value, now=None):
    """待办截止文案：逾期 / 剩余倒计时；无法解析原样返回。

    2026-11-11 用户要求：剩余时间统一「X天X小时X分钟」格式（例：1天3小时25分钟；
    不足 1 天只显示小时分钟，不足 1 小时只显示分钟「还有 X 分钟」），
    逾期显示「已逾期 X天X小时X分钟」，替换原先的纯分钟/纯小时/纯天数与今天/明天时刻文案。
    """
    now = now or datetime.now()
    due = parse_due(value)
    if due is None:
        return str(value or "")
    delta = due - now
    seconds = delta.total_seconds()
    if seconds < 0:
        minutes = max(1, int(abs(seconds) // 60))
        return f"已逾期 {format_span(minutes * 60)}"
    if seconds < 3600:
        return f"还有 {max(1, int(seconds // 60))} 分钟"
    return f"{format_span(seconds)}后"
