# -*- coding: utf-8 -*-
"""课程与待办总览（四合一契约 v1 镜像）：读写 data/plan/ 下的课表与待办。

课表 schema 与小y侧 xiaoy-lan 协议完全一致：days 按日期分组。
读取失败一律降级为安全默认值并自愈备份，绝不抛异常打断界面；
写入先整体校验再原子落盘（tmp + os.replace），失败保留上次数据。
"""
import json
import os
import re
import time
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

DATE_KEY_RE = re.compile(r"^\d{4}-\d{2}-\d{2}$")
TIME_RE = re.compile(r"^\d{2}:\d{2}$")
SCHEMA_VERSION = 1
MAX_DAYS = 400  # 一学年约 300 个自然日；超过视为损坏/恶意数据，拒绝解析


def plan_dir(root):
    return Path(root) / "data" / "plan"


# ---------- 课表 ----------

def validate_schedule(payload):
    """整体校验，返回 (ok, 错误信息)。规则对齐小y侧 validateSchedulePayload。"""
    if not isinstance(payload, dict):
        return False, "payload 应该是 JSON 对象"
    if payload.get("schema") not in (None, SCHEMA_VERSION):
        return False, f"不支持的 schema 版本：{payload.get('schema')}"
    try:
        datetime.strptime(str(payload.get("syncedAt") or ""), "%Y-%m-%dT%H:%M:%S.%f%z")
    except ValueError:
        try:
            datetime.fromisoformat(str(payload.get("syncedAt") or ""))
        except ValueError:
            return False, "缺少或非法的 syncedAt"
    for name in ("coverageStart", "coverageEnd"):
        if not DATE_KEY_RE.match(str(payload.get(name) or "")):
            return False, f"{name} 应该是 yyyy-mm-dd"
    if str(payload["coverageStart"]) > str(payload["coverageEnd"]):
        return False, "coverageStart 不能晚于 coverageEnd"
    days = payload.get("days")
    if not isinstance(days, dict) or not days:
        return False, "缺少 days（按日期分组的课程记录）"
    if len(days) > MAX_DAYS:
        return False, f"days 有 {len(days)} 个日期，超过上限 {MAX_DAYS}（疑似损坏数据）"
    for key, day in days.items():
        if not DATE_KEY_RE.match(str(key)) or not isinstance(day, list):
            return False, f"days.{key} 应该是日期键到列表的映射"
        for item in day:
            if not isinstance(item, dict):
                return False, f"days.{key} 里有非对象记录"
            name = str(item.get("name") or "").strip()
            if not name or len(name) > 80:
                return False, f"days.{key} 里有课程缺少 name 或超长"
            if not TIME_RE.match(str(item.get("start") or "")) or \
                    not TIME_RE.match(str(item.get("end") or "")):
                return False, f"days.{key} 的课程「{name[:20]}」缺少 start/end 时间"
            if not isinstance(item.get("courseId"), int):
                return False, f"days.{key} 的课程「{name[:20]}」缺少数字 courseId"
    return True, ""


def _read_json(path):
    if not path.exists():
        return None
    try:
        return json.loads(path.read_text("utf-8"))
    except (ValueError, OSError):
        # 损坏自愈：备份原始文件后当作不存在（与 history/state 的策略一致）
        try:
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            os.replace(path, path.with_name(f"{path.stem}.corrupt-{stamp}{path.suffix}"))
        except OSError:
            pass
        return None


def _write_json_atomic(path, value):
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex[:8]}.tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    os.replace(tmp, path)


def load_schedule(root):
    """返回校验通过的课表 dict；没有/损坏/不合法一律 None。"""
    data = _read_json(plan_dir(root) / "schedule.json")
    if isinstance(data, dict) and validate_schedule(data)[0]:
        return data
    return None


def save_schedule(root, payload):
    """校验通过才落盘；返回 (ok, 错误信息)。失败时旧数据原样保留。"""
    ok, err = validate_schedule(payload)
    if not ok:
        return False, err
    try:
        _write_json_atomic(plan_dir(root) / "schedule.json", payload)
    except OSError as exc:
        return False, f"写入失败：{exc}"
    return True, ""


def import_schedule_file(root, path):
    """从外部 JSON（如手机端导出）导入课表。返回 (ok, 错误信息)。"""
    try:
        payload = json.loads(Path(path).read_text("utf-8"))
    except (ValueError, OSError) as exc:
        return False, f"文件读取失败：{exc}"
    return save_schedule(root, payload)


def make_sample_schedule(root):
    """生成一份近 30 天的示例课表（空态引导用，真实同步会覆盖）。"""
    today = datetime.now().date()
    days = {}
    for offset in range(30):
        date = today.fromordinal(today.toordinal() + offset)
        if date.weekday() >= 5:
            continue
        key = date.isoformat()
        days[key] = [
            {"courseId": 1, "name": "高等数学", "start": "08:00", "end": "09:40",
             "classroom": "教学楼 301", "teacher": "王老师"},
            {"courseId": 2, "name": "大学英语", "start": "10:00", "end": "11:40",
             "classroom": "外语楼 205", "teacher": "李老师"},
        ]
    return {
        "schema": SCHEMA_VERSION,
        "syncedAt": datetime.now().astimezone().isoformat(timespec="seconds"),
        "coverageStart": today.isoformat(),
        "coverageEnd": (today.fromordinal(today.toordinal() + 30)).isoformat(),
        "days": days,
        "sample": True,
    }


# ---------- 提醒规则（契约 v1.3） ----------

def load_reminders(root):
    """提醒规则；损坏/缺失按默认（全部关闭）。"""
    data = _read_json(plan_dir(root) / "reminders.json")
    if not isinstance(data, dict):
        return {"nextClass": {"enabled": False, "leadMinutes": 10}}
    nc = data.get("nextClass")
    if not isinstance(nc, dict):
        nc = {}
    try:
        lead = int(nc.get("leadMinutes", 10))
    except (TypeError, ValueError):
        lead = 10
    return {"nextClass": {"enabled": bool(nc.get("enabled", False)),
                          "leadMinutes": max(1, min(60, lead))}}


def save_reminders(root, next_class_enabled, lead_minutes):
    """保存下节课提醒规则；leadMinutes 钳制 1–60。返回 (ok, 错误信息)。"""
    try:
        lead = int(lead_minutes)
    except (TypeError, ValueError):
        lead = 10
    payload = {"nextClass": {"enabled": bool(next_class_enabled),
                             "leadMinutes": max(1, min(60, lead))}}
    try:
        _write_json_atomic(plan_dir(root) / "reminders.json", payload)
        return True, ""
    except (OSError, TypeError, ValueError) as exc:
        return False, f"写入失败：{exc}"


# ---------- 查询 ----------

def _parse_minutes(value):
    try:
        h, m = str(value).split(":", 1)
        return int(h) * 60 + int(m)
    except (ValueError, TypeError):
        return 0


def courses_on(schedule, date_key):
    """某天的课程按开始时间排序；schedule 为空返回 []。"""
    if not isinstance(schedule, dict):
        return []
    out = []
    for item in (schedule.get("days") or {}).get(date_key) or []:
        out.append(dict(item))
    out.sort(key=lambda c: (_parse_minutes(c.get("start")), str(c.get("name"))))
    return out


def next_course(schedule, now=None):
    """今天（含现在仍在上着的课）里的下一节；没有返回 None。"""
    now = now or datetime.now()
    day = courses_on(schedule, now.strftime("%Y-%m-%d"))
    minutes = now.hour * 60 + now.minute
    for course in day:
        if _parse_minutes(course.get("end")) >= minutes:
            return course
    return None


# ---------- 待办 ----------

def load_todos(root):
    todos = _read_json(plan_dir(root) / "todos.json")
    return todos if isinstance(todos, list) else []


def is_visible_todo(todo):
    """cancelled 仅以布尔 true 表示墓碑；缺省或其他值都按可见条目处理。"""
    return isinstance(todo, dict) and todo.get("cancelled") is not True


def visible_todos(todos):
    """从完整同步列表中取出列表、数量和摘要使用的可见待办。"""
    return [todo for todo in (todos or []) if is_visible_todo(todo)]


def load_visible_todos(root):
    """读取本地待办并排除墓碑；同步仍应使用 load_todos 保留全部记录。"""
    return visible_todos(load_todos(root))


def save_todos(root, todos):
    try:
        _write_json_atomic(plan_dir(root) / "todos.json", todos)
        return True, ""
    except OSError as exc:
        return False, f"写入失败：{exc}"


def _todo_stamp():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _todo_instant(item):
    """把 updatedAt 解析为可比较时刻，兼容服务端截断时区和无时区旧数据。"""
    raw = str(item.get("updatedAt") or "").strip()
    if re.search(r"[+-]\d{2}:$", raw):
        raw += "00"
    elif re.search(r"[+-]\d{2}:\d$", raw):
        raw += "0"
    try:
        value = datetime.fromisoformat(raw.replace("Z", "+00:00"))
    except (TypeError, ValueError):
        return None
    if value.tzinfo is None:
        return value.astimezone()
    return value.astimezone(timezone.utc)


def _compare_todo_stamps(candidate, incumbent):
    """返回 -1/0/1；有效时刻优先，无法解析时保留原字典序作为旧数据兜底。"""
    left, right = _todo_instant(candidate), _todo_instant(incumbent)
    if left is not None and right is not None:
        return (left > right) - (left < right)
    if left is not None:
        return 1
    if right is not None:
        return -1
    a = str(candidate.get("updatedAt") or "")
    b = str(incumbent.get("updatedAt") or "")
    return (a > b) - (a < b)


def _next_todo_stamp(item):
    """编辑时间戳严格推进；同秒操作也不会与旧副本平局。"""
    now = datetime.now().astimezone()
    previous = _todo_instant(item)
    current = _todo_instant({"updatedAt": now.isoformat(timespec="seconds")})
    if previous is not None and current is not None and current <= previous:
        now = previous.astimezone(now.tzinfo) + timedelta(seconds=1)
    return now.isoformat(timespec="seconds")


def add_todo(root, title, due=None, course_id=None):
    """新增待办。成功返回 (True, 新条目id)；失败返回 (False, 原因)。
    （2026-11-12 收集箱需要拿到新 id 以支持撤销；原有调用方只看 ok，不受影响。）"""
    title = str(title or "").strip()
    if not title:
        return False, "待办内容不能为空"
    todos = load_todos(root)
    todo_id = uuid.uuid4().hex[:8]
    todos.append({"id": todo_id, "title": title[:120],
                  "due": due, "done": False, "courseId": course_id,
                  "updatedAt": _todo_stamp()})
    ok, err = save_todos(root, todos)
    return (True, todo_id) if ok else (False, err)


def set_todo_done(root, todo_id, done=True):
    todos = load_todos(root)
    changed = False
    for todo in todos:
        if (isinstance(todo, dict) and todo.get("id") == todo_id
                and todo.get("cancelled") is not True):
            todo["done"] = bool(done)
            todo["updatedAt"] = _next_todo_stamp(todo)
            changed = True
    return save_todos(root, todos) if changed else (True, "")


def update_todo(root, todo_id, title, due=None, course_id=None):
    """编辑待办标题/截止时间/课程关联（2026-11-12，操作闭环补齐——PC 课表 0.2.2
    已有同能力，工作台侧补齐）。规则与契约一致：

    - title 清洗 ≤120 非空，空标题拒绝；
    - due 传 "yyyy-mm-dd HH:MM" 或 None（清除）；
    - 未传（None）的字段保持原值：update_todo(root, id, "新标题") 只改标题；
      显式清除截止时间用 due=""（空串）；
    - 墓碑不可编辑；updatedAt 严格晚于旧值（跨端新者胜语义）。
    返回 (ok, 原因)。
    """
    title = str(title or "").strip()
    if not title:
        return False, "待办内容不能为空"
    todos = load_todos(root)
    changed = False
    for todo in todos:
        if not (isinstance(todo, dict) and todo.get("id") == todo_id
                and todo.get("cancelled") is not True):
            continue
        todo["title"] = title[:120]
        if due is not None:
            clean_due = str(due).strip()
            todo["due"] = clean_due or None
        if course_id is not None:
            todo["courseId"] = course_id
        todo["updatedAt"] = _next_todo_stamp(todo)
        changed = True
    if not changed:
        return False, "待办不存在或已删除"
    return save_todos(root, todos)


def remove_todo(root, todo_id):
    """本地删除写为可同步墓碑；保留原条目，不物理删除。"""
    todos = load_todos(root)
    changed = False
    for todo in todos:
        if isinstance(todo, dict) and todo.get("id") == todo_id and todo.get("cancelled") is not True:
            todo["cancelled"] = True
            todo["updatedAt"] = _next_todo_stamp(todo)
            changed = True
    return save_todos(root, todos) if changed else (True, "")


def merge_todos(local, remote):
    """按 id 合并两边待办，updatedAt 新者胜（四合一契约 v1 的冲突规则）。

    防御：非法条目跳过；重复 id 保留较新一条；本地旧数据缺 updatedAt 视为最旧。
    同秒平局由 cancelled:true 墓碑胜，保证被删除条目的旧副本不能复活。
    返回合并后的列表（按 updatedAt 降序，无时间戳的排最后）。
    """
    merged = {}
    for source in (local or [], remote or []):
        if not isinstance(source, list):
            continue
        for item in source:
            if not isinstance(item, dict):
                continue
            title = str(item.get("title") or "").strip()
            todo_id = str(item.get("id") or "").strip()
            if not title or len(title) > 120 or not todo_id:
                continue
            clean = dict(item)
            clean.update({
                "id": todo_id[:8], "title": title[:120],
                "due": item.get("due") if item.get("due") else None,
                "done": bool(item.get("done")),
                "courseId": item.get("courseId") if isinstance(item.get("courseId"), int) else None,
                "updatedAt": str(item.get("updatedAt") or ""),
            })
            if item.get("cancelled") is True:
                clean["cancelled"] = True
            else:
                clean.pop("cancelled", None)
            existing = merged.get(todo_id)
            comparison = 0 if existing is None else _compare_todo_stamps(clean, existing)
            tie_prefers_candidate = (existing is not None and comparison == 0 and
                                     (clean.get("cancelled") is True or
                                      existing.get("cancelled") is not True))
            if existing is None or comparison > 0 or tie_prefers_candidate:
                merged[todo_id] = clean
    return sorted(merged.values(), key=lambda t: (t["updatedAt"] == "", t["updatedAt"]), reverse=True)


def pending_count(root):
    return sum(1 for t in load_visible_todos(root) if not t.get("done"))
