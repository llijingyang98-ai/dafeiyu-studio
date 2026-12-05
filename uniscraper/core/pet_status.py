# -*- coding: utf-8 -*-
"""工作台与桌宠之间的共享状态桥。

只读写 data/pet/ 下的两个 JSON 文件，不启动/结束桌宠进程，不投递提醒，
也不读取或修改桌宠的记忆、聊天等数据。文件损坏时一律退回默认值。
"""
import json
import os
import threading
from datetime import datetime, timedelta
from pathlib import Path

SETTINGS_FILE = "pet-settings.json"
FOCUS_FILE = "focus.json"
ALLOWED_SETTINGS = ("size", "dnd", "pauseAnim", "roam", "snap", "sound")
SIZES = (120, 160, 200)
DEFAULT_SETTINGS = {"size": 160, "dnd": False, "pauseAnim": False,
                    "roam": False, "snap": False, "sound": False}


def _pet_dir(data_dir):
    return Path(data_dir) / "pet"


def _read_json(path):
    try:
        data = json.loads(Path(path).read_text("utf-8"))
    except (OSError, ValueError, UnicodeError):
        return {}
    return data if isinstance(data, dict) else {}


def _as_int(value, default, low=None, high=None):
    if isinstance(value, bool):
        return default
    try:
        number = int(value)
    except (TypeError, ValueError, OverflowError):
        return default
    if low is not None and number < low:
        return default
    if high is not None and number > high:
        return default
    return number


def _as_bool(value, default):
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        text = value.strip().lower()
        if text in ("1", "true", "yes", "on"):
            return True
        if text in ("0", "false", "no", "off"):
            return False
    return default


def _parse_dt(value):
    if isinstance(value, datetime):
        return value
    if isinstance(value, (int, float)) and not isinstance(value, bool):
        try:
            return datetime.fromtimestamp(value)
        except (OSError, OverflowError, ValueError):
            return None
    if not isinstance(value, str) or not value.strip():
        return None
    text = value.strip()
    if text.endswith("Z"):
        text = text[:-1] + "+00:00"
    try:
        return datetime.fromisoformat(text)
    except ValueError:
        return None


def _seconds_until(target, now):
    if target is None:
        return 0
    try:
        if target.tzinfo is None and now.tzinfo is not None:
            now = now.replace(tzinfo=None)
        elif target.tzinfo is not None and now.tzinfo is None:
            now = now.astimezone(target.tzinfo)
        return int((target - now).total_seconds())
    except (TypeError, OverflowError, ValueError):
        return 0


def _normalize_settings(raw):
    size = _as_int(raw.get("size"), 160)
    if size not in SIZES:
        size = 160
    return {
        "size": size,
        "dnd": _as_bool(raw.get("dnd"), False),
        "pauseAnim": _as_bool(raw.get("pauseAnim"), False),
        "roam": _as_bool(raw.get("roam"), False),
        "snap": _as_bool(raw.get("snap"), False),
        "sound": _as_bool(raw.get("sound"), False),
    }


def _normalize_position(raw):
    return {"x": _as_int(raw.get("x"), 80),
            "y": _as_int(raw.get("y"), 80)}


def _normalize_focus(raw, now=None):
    now = now or datetime.now().astimezone()
    minutes = _as_int(raw.get("minutes"), 25, 1, 240)
    starts = _parse_dt(raw.get("startedAt"))
    ends = _parse_dt(raw.get("endsAt"))
    today_minutes = _as_int(raw.get("todayMinutes"), 0, 0, 24 * 60)
    today_date = raw.get("todayDate")
    today_date = today_date if isinstance(today_date, str) and today_date.strip() else None
    if today_date and today_date.strip() != now.date().isoformat():
        today_minutes = 0

    request = raw.get("request")
    if isinstance(request, dict):
        request_kind = request.get("request") or request.get("action")
        request_minutes = _as_int(request.get("minutes"), minutes, 1, 240)
        request_at = request.get("at") or raw.get("at")
    elif isinstance(request, str) and request.strip():
        request_kind = request.strip()
        request_minutes = minutes
        request_at = raw.get("at")
    else:
        request_kind, request_minutes, request_at = None, None, None

    active = _as_bool(raw.get("active"), False)
    remaining = _as_int(raw.get("remainingSeconds"), None, 0)
    if ends is None and starts is not None:
        ends = starts + timedelta(minutes=minutes)
    if ends is not None:
        remaining = max(0, _seconds_until(ends, now))
        if not active and remaining > 0:
            active = True
    if active and remaining is None:
        remaining = 0
    if not active and remaining is None:
        remaining = 0

    return {
        "active": bool(active),
        "minutes": minutes,
        "remainingSeconds": int(remaining),
        "todayMinutes": today_minutes,
        "todayDate": today_date,
        "startedAt": raw.get("startedAt"),
        "endsAt": raw.get("endsAt"),
        "updatedAt": raw.get("updatedAt"),
        "request": request_kind,
        "requestMinutes": request_minutes,
        "requestAt": request_at,
    }


def read_pet_state(data_dir, now=None):
    """读取桌宠设置与专注状态；任何损坏文件都按默认值返回，不抛异常。"""
    base = _pet_dir(data_dir)
    settings_raw = _read_json(base / SETTINGS_FILE)
    focus_raw = _read_json(base / FOCUS_FILE)
    return {
        "settings": _normalize_settings(settings_raw),
        "position": _normalize_position(settings_raw),
        "focus": _normalize_focus(focus_raw, now),
    }


def _atomic_write_json(path, payload):
    tmp = None
    try:
        path = Path(path)
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_name(f"{path.name}.{os.getpid()}.{threading.get_ident()}.tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), "utf-8")
        os.replace(tmp, path)
        return True
    except OSError:
        if tmp is not None:
            try:
                tmp.unlink(missing_ok=True)
            except OSError:
                pass
        return False


def write_pet_settings(data_dir, patch):
    """只合并允许的键并原子写回；保留未知键与 x/y，失败返回 False。"""
    if not isinstance(patch, dict):
        return False
    path = _pet_dir(data_dir) / SETTINGS_FILE
    raw = _read_json(path)
    for key in ALLOWED_SETTINGS:
        if key not in patch:
            continue
        value = patch[key]
        if key == "size":
            size = _as_int(value, None)
            if size not in SIZES:
                continue
            raw[key] = size
        else:
            flag = _as_bool(value, None)
            if flag is None:
                continue
            raw[key] = flag
    return _atomic_write_json(path, raw)


def write_focus_request(data_dir, minutes=25, now=None):
    """写入专注请求，由桌宠消费；不改写桌宠维护的 active/today 等字段。"""
    minutes = _as_int(minutes, None, 1, 180)
    if minutes is None:
        return False
    path = _pet_dir(data_dir) / FOCUS_FILE
    raw = _read_json(path)
    moment = now or datetime.now().astimezone()
    raw["request"] = "start"
    raw["minutes"] = minutes
    raw["at"] = moment.isoformat(timespec="seconds")
    return _atomic_write_json(path, raw)


def write_focus_stop(data_dir, now=None):
    """写入停止专注请求，由桌宠消费；保留 active/today 等桌宠维护的字段。"""
    path = _pet_dir(data_dir) / FOCUS_FILE
    raw = _read_json(path)
    moment = now or datetime.now().astimezone()
    raw["request"] = "stop"
    raw["at"] = moment.isoformat(timespec="seconds")
    return _atomic_write_json(path, raw)


def pet_running():
    """只读检查桌宠窗口是否存在；不聚焦、不启动进程。

    使用 desktop_entry 的窗口识别规则（窗口标题“大肥鱼桌宠”），与工作台
    顶部的“打开桌宠”按钮共用同一套识别口径。
    """
    try:
        import ctypes
        from ctypes import wintypes
        from .desktop_entry import matches_window
    except (ImportError, OSError):
        return False
    found = []
    try:
        user = ctypes.windll.user32
        user.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
        callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

        def visit(hwnd, _):
            title = ctypes.create_unicode_buffer(256)
            user.GetWindowTextW(hwnd, title, 256)
            if matches_window(title.value, "pet"):
                found.append(hwnd)
                return False
            return True

        user.EnumWindows(callback(visit), 0)
    except (AttributeError, OSError, ctypes.ArgumentError):
        return False
    return bool(found)


def format_duration(seconds):
    """把剩余秒数格式化为 mm:ss（满 1 小时为 h:mm:ss）；非法值返回 --:--。"""
    seconds = _as_int(seconds, None, 0)
    if seconds is None:
        return "--:--"
    hours, rest = divmod(seconds, 3600)
    minutes, secs = divmod(rest, 60)
    if hours:
        return f"{hours}:{minutes:02d}:{secs:02d}"
    return f"{minutes:02d}:{secs:02d}"


def format_focus_status(state, now=None):
    """专注状态摘要（纯函数）；接受 read_pet_state 结果或 focus 子字典。"""
    now = now or datetime.now().astimezone()
    if not isinstance(state, dict):
        state = {}
    focus = state.get("focus") if isinstance(state.get("focus"), dict) else state
    info = _normalize_focus(focus, now)
    if info["active"]:
        seconds = info["remainingSeconds"]
        if seconds > 0:
            return f"专注中 · 剩余 {format_duration(seconds)}"
        return "专注已结束 · 等桌宠结算"
    if info["request"] == "start":
        return f"专注请求已发送 · {info['requestMinutes']} 分钟，等桌宠开始"
    if info["request"] == "stop":
        return "停止请求已发送 · 等桌宠处理"
    if info["todayMinutes"]:
        return f"今日专注 {info['todayMinutes']} 分钟"
    return "今日还没有专注"
