# -*- coding: utf-8 -*-
"""统计汇总（GUI"统计"页）：基于抓取历史算总量与近 7 天趋势。"""
from datetime import datetime, timedelta


def from_history(rows, today=None):
    """rows: History.list() 的 (ts, mode, url, pages, ok, out_dir)。

    返回 {"total_runs", "ok_runs", "fail_runs", "total_pages", "media_hint",
          "last7": [(标签, 页数), ...]}
    """
    today = today or datetime.now()
    total = len(rows)
    ok = sum(1 for r in rows if r[4])
    pages = sum(int(r[3] or 0) for r in rows)
    per_day = {}
    for r in rows:
        ts = r[0] or ""
        try:
            day = datetime.strptime(ts[:10], "%Y-%m-%d").date()
        except ValueError:
            continue
        per_day[day] = per_day.get(day, 0) + int(r[3] or 0)
    last7 = []
    for i in range(6, -1, -1):
        day = (today - timedelta(days=i)).date()
        last7.append((f"{day.month}/{day.day}", per_day.get(day, 0)))
    return {
        "total_runs": total,
        "ok_runs": ok,
        "fail_runs": total - ok,
        "total_pages": pages,
        "last7": last7,
    }
