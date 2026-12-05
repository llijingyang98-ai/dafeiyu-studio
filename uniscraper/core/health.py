# -*- coding: utf-8 -*-
"""四合一状态体检（阶段一「统一状态表达」+ 工具7 诊断与恢复助手 · 2026-11-12）。

区别于 core.diagnose（环境/网络/组件体检）：本模块只看**数据与同步链路**，
输出人话状态 + 每项对应的最短恢复动作。全部只读（磁盘可写探测用临时文件即删），
不联网、不动生产数据。

action 取值（GUI 据此挂按钮）：
- "sync"      与小y同步（待办+课表拉取推送）
- "backup"    立即备份
- "open_plan" 打开共享计划目录
- "inbox"     前往收集箱
"""
import json
import time
from datetime import date, datetime
from pathlib import Path

_WARN_DAYS_SCHEDULE = 7      # 课表数据时间距今超过 N 天提示可能过期
_WARN_DAYS_SYNC = 1          # 上次同步距今超过 N 天提示
_WARN_DAYS_BACKUP = 14       # 最近备份距今超过 N 天提示


def _read_json(path: Path):
    try:
        return json.loads(path.read_text("utf-8")), None
    except FileNotFoundError:
        return None, "文件不存在"
    except ValueError as exc:
        return None, f"JSON 损坏（{exc}）"
    except OSError as exc:
        return None, f"读取失败（{exc}）"


def _iso_time(value):
    """兼容 25/24 字符截断时间戳（契约服务端历史行为）；返回统一带时区的时刻。"""
    text = str(value or "").strip()
    if not text:
        return None
    dt = None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        try:
            dt = datetime.fromisoformat(text[:19])
        except ValueError:
            return None
    if dt is not None and dt.tzinfo is None:
        dt = dt.astimezone()  # 契约 due/本地时间为本地时区语义
    return dt


def _age_days(dt, now):
    if dt is None:
        return None
    return max(0.0, (now - dt).total_seconds() / 86400.0)


def run_health(root, now=None):
    """返回 [{name, level(ok|warn|error|info), detail, action}]，不抛异常。"""
    root = Path(root)
    now = now or datetime.now().astimezone()
    plan = root / "data" / "plan"
    checks = []

    def add(name, level, detail, action=None):
        checks.append({"name": name, "level": level, "detail": detail, "action": action})

    # 1) 同步配置（不回显令牌）
    cfg, err = _read_json(plan / "sync.json")
    if cfg is None:
        add("小y配对", "warn", "还没有配对小y（缺少 sync.json）——跨端同步未启用", "open_plan")
    elif not str(cfg.get("token") or "").strip() or not str(cfg.get("url") or "").strip():
        add("小y配对", "warn", "配对信息不完整（地址或令牌为空）", "open_plan")
    else:
        add("小y配对", "ok", "已配置（地址与令牌就绪，令牌不回显）")

    # 2) 课表数据
    sched, err = _read_json(plan / "schedule.json")
    if sched is None:
        add("课表数据", "error", f"课表不可用：{err}——各端显示缓存或空", "sync")
    else:
        synced = _iso_time(sched.get("syncedAt"))
        days = len(sched.get("days") or {})
        try:
            end = date.fromisoformat(str(sched.get("coverageEnd") or "")) if sched.get("coverageEnd") else None
        except ValueError:
            end = None
        stale = _age_days(synced, now)
        if end is not None and end < now.date():
            add("课表数据", "warn", f"课表覆盖到 {end}，已过覆盖期——等手机端刷新教务后重新同步", "sync")
        elif stale is not None and stale > _WARN_DAYS_SCHEDULE:
            add("课表数据", "warn", f"课表数据时间是 {synced:%m-%d %H:%M}（{stale:.0f} 天前）——可能不是最新教务数据", "sync")
        else:
            when = f"{synced:%m-%d %H:%M}·" if synced else ""
            add("课表数据", "ok", f"{when}{days} 天课程，覆盖正常")

    # 3) 待办数据
    todos, err = _read_json(plan / "todos.json")
    if todos is None or not isinstance(todos, list):
        add("待办数据", "error", f"待办文件异常：{err}——不影响其他端，本端只读兜底", "open_plan")
    else:
        live = [t for t in todos if isinstance(t, dict) and not t.get("cancelled")]
        overdue = 0
        for t in live:
            due = str(t.get("due") or "").strip()
            if not due:
                continue
            dt = _iso_time(due if "T" in due else due.replace(" ", "T"))
            if dt is not None and dt < now:
                overdue += 1
        add("待办数据", "ok", f"可见 {len(live)} 条" + (f"，其中 {overdue} 条已过截止时间" if overdue else ""))

    # 4) 上次同步
    state, err = _read_json(plan / "sync-state.json")
    if state is None:
        add("上次同步", "info", "还没有同步记录（首次运行或未配对）", "sync")
    else:
        last = _iso_time(str(state.get("lastOk") or "").replace(" ", "T"))
        age = _age_days(last, now)
        if last is None:
            add("上次同步", "info", "没有成功记录——点「与小y同步」试一次", "sync")
        elif age > _WARN_DAYS_SYNC:
            add("上次同步", "warn", f"上次成功同步是 {last:%m-%d %H:%M}（{age:.0f} 天前）", "sync")
        else:
            add("上次同步", "ok", f"上次成功同步 {last:%H:%M}（{state.get('lastResult') or ''}）")

    # 5) 提醒规则
    rules, err = _read_json(plan / "reminders.json")
    if rules is None:
        add("上课提醒规则", "info", "未设置（PC 端不投递上课提醒；手机端在手机 App 里开关）")
    else:
        rule = (rules or {}).get("nextClass") or {}
        if rule.get("enabled"):
            add("上课提醒规则", "ok", f"已开启：课前 {rule.get('leadMinutes')} 分钟，由 PC 课表端投递（手机端在手机 App 里单独开关，两端各自提醒）")
        else:
            add("上课提醒规则", "info", "PC 端提醒未开启；手机端在手机 App 扩展页单独开关，两端互不影响")

    # 6) 资料收藏 / 收集箱
    mats, err = _read_json(plan / "materials.json")
    if mats is None:
        add("课程资料收藏", "info", "还没有资料收藏（手机收藏或收集箱转入后出现）", "inbox")
    else:
        add("课程资料收藏", "ok", f"{len(mats)} 条（收集箱转入/手机收藏回流共用）")
    inbox_items, err = _read_json(root / "data" / "inbox.json")
    if inbox_items is None:
        add("收集箱", "info", "空的——随手粘贴链接或一句话就会出现在这里", "inbox")
    else:
        items = [it for it in inbox_items if isinstance(it, dict)]
        pending = len([it for it in items if it.get("status") == "inbox"])
        add("收集箱", "ok" if pending else "info",
            f"待整理 {pending} 条 · 已整理 {len(items) - pending} 条", "inbox" if pending else None)

    # 7) 备份（兼容两种点格式：restore/自动点的 20261112_013000 与历史连字符格式）
    prevs = sorted(root.glob("data.prev-*"))
    newest_name = prevs[-1].name if prevs else None
    newest_dt = None
    if newest_name:
        stamp = newest_name.replace("data.prev-", "")
        for fmt in ("%Y%m%d_%H%M%S", "%Y%m%d-%H%M%S"):
            try:
                newest_dt = datetime.strptime(stamp[:15], fmt)
                break
            except ValueError:
                continue
    if newest_name is None:
        add("备份", "warn", "还没有本地备份点——建议先做一次", "backup")
    elif newest_dt is None:
        # 有点但时间戳不认识：至少证明有回滚能力，不误报
        add("备份", "ok", f"最近备份点 {newest_name.replace('data.prev-', '')}")
    else:
        age = _age_days(newest_dt, datetime.now())
        if age is not None and age > _WARN_DAYS_BACKUP:
            add("备份", "warn", f"最近备份点 {stamp[:15]}（{age:.0f} 天前）", "backup")
        else:
            add("备份", "ok", f"最近备份点 {stamp[:15]}")

    # 8) 数据目录可写（保存路径健康）
    try:
        plan.mkdir(parents=True, exist_ok=True)
        probe = plan / ".health-probe"
        probe.write_text("ok", "utf-8")
        probe.unlink()
        add("数据目录可写", "ok", "共享计划目录读写正常")
    except OSError as exc:
        add("数据目录可写", "error", f"共享目录无法写入：{exc}——先检查磁盘空间/只读属性", "open_plan")

    return checks


def now_stamp():
    return time.strftime("%Y-%m-%d %H:%M:%S")
