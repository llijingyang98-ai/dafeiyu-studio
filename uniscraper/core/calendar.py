# -*- coding: utf-8 -*-
"""课表 → ICS 日历导出（工具8 个人日程互通 · 第一片，2026-11-12）。

只做**导出**（只读共享课表 → 生成标准 .ics 文件），不写系统日历、不联网。
采用"逐天展开"的独立 VEVENT（不用 RRULE），兼容性最好；时间用**浮动本地时间**
（无 TZID），手机/电脑日历 App 导入后按本机时区解释——课表本来就是本地时区语义。

同一课表重复导入会得到两份事件（导入端行为），由用户控制导入频率；
文件里带 X-WR-CALNAME 与导出时间，方便识别来源。
"""
import hashlib
import time
from datetime import datetime
from pathlib import Path


def _esc(text):
    """RFC 5545 文本转义。"""
    return (str(text or "").replace("\\", "\\\\").replace(";", "\\;")
            .replace(",", "\\,").replace("\n", "\\n"))


def _fold(line, limit=73):
    """RFC 5545 行折叠：单行 ≤75 字节，超长在 UTF-8 字符边界断开，续行前导空格。"""
    encoded = line.encode("utf-8")
    if len(encoded) <= limit:
        return [line]
    out, current, width = [], [], 0
    for ch in line:
        w = len(ch.encode("utf-8"))
        if width + w > limit:
            out.append("".join(current))
            current, width = [" ", ch], 1 + w   # 续行以 1 个前导空格开头
        else:
            current.append(ch)
            width += w
    if current:
        out.append("".join(current))
    return out


def _dt(date_key, hm):
    return date_key.replace("-", "") + "T" + hm.replace(":", "") + "00"


def schedule_to_ics(schedule, now=None):
    """契约 v1 课表 → ICS 文本。返回 (ics 文本, 事件数)。schedule 为 None/坏结构返回 ("", 0)。"""
    if not isinstance(schedule, dict):
        return "", 0
    days = schedule.get("days")
    if not isinstance(days, dict):
        return "", 0
    now = now or datetime.now()
    stamp = now.strftime("%Y%m%dT%H%M%SZ")
    synced = str(schedule.get("syncedAt") or "")
    lines = [
        "BEGIN:VCALENDAR",
        "VERSION:2.0",
        "PRODID:-//dafeiyu//timetable-export//CN",
        "CALSCALE:GREGORIAN",
        "METHOD:PUBLISH",
        "X-WR-CALNAME:大肥鱼课表",
        f"DESCRIPTION:导出自大肥鱼工作台（课表数据时间 {_esc(synced)}）",
    ]
    count = 0
    for date_key in sorted(days):
        courses = days.get(date_key) or []
        if not isinstance(courses, list):
            continue
        for c in courses:
            if not isinstance(c, dict):
                continue
            name = str(c.get("name") or "").strip()
            start = str(c.get("start") or "").strip()
            end = str(c.get("end") or "").strip()
            if not name or not start or not end:
                continue
            classroom = str(c.get("classroom") or "").strip()
            teacher = str(c.get("teacher") or "").strip()
            period = str(c.get("periodLabel") or "").strip()
            uid_src = f"{date_key}|{c.get('courseId')}|{name}|{start}"
            uid = hashlib.md5(uid_src.encode("utf-8")).hexdigest() + "@dafeiyu-timetable"
            summary = name + (f" @{classroom}" if classroom else "")
            desc_lines = []
            if teacher:
                desc_lines.append(f"教师：{teacher}")
            if period:
                desc_lines.append(f"节次：{period}")
            desc_lines.append(f"数据时间：{synced}")
            lines += [
                "BEGIN:VEVENT",
                f"UID:{uid}",
                f"DTSTAMP:{stamp}",
                f"DTSTART:{_dt(date_key, start)}",
                f"DTEND:{_dt(date_key, end)}",
                f"SUMMARY:{_esc(summary)}",
                f"LOCATION:{_esc(classroom)}",
                f"DESCRIPTION:{_esc(chr(10).join(desc_lines))}",
                "END:VEVENT",
            ]
            count += 1
    lines.append("END:VCALENDAR")
    folded = []
    for line in lines:
        folded.extend(_fold(line))
    return "\r\n".join(folded) + "\r\n", count


def export_ics(root, out_path=None, now=None):
    """导出共享课表为 ICS。默认写到 <root>/output/课表-<日期>.ics。返回 (ok, 说明)。"""
    from . import plan as plan_store
    schedule = plan_store.load_schedule(root)
    text, count = schedule_to_ics(schedule, now=now)
    if count == 0:
        return False, "课表为空或不可读——先同步课表再导出"
    out = Path(out_path) if out_path else (
        Path(root) / "output" / f"课表-{time.strftime('%Y%m%d-%H%M')}.ics")
    try:
        out.parent.mkdir(parents=True, exist_ok=True)
        out.write_text(text, "utf-8", newline="")
    except OSError as exc:
        return False, f"写入失败：{exc}"
    return True, f"已导出 {count} 节课 → {out}（导入手机/电脑日历即可，重复导入会产生重复事件）"
