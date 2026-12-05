# -*- coding: utf-8 -*-
"""小y同步客户端（四合一契约 v1，M1/M2）：从配对的 DSH 小y服务拉取课表与资料收藏。

- 地址/令牌存 data/plan/sync.json；同步结果状态存 data/plan/sync-state.json；
- 所有请求带超时并区分失败原因（超时/拒绝连接/令牌不对/还没有课表），绝不抛异常穿透；
- 同步回来的课表先整体校验再落盘，失败保留上次数据；
- 调用方（GUI）负责放到后台线程，这里不做任何 Tk 操作。
"""
import json
import logging
import time
import urllib.error
import urllib.parse
import urllib.request
import uuid
from pathlib import Path

from . import plan as plan_store

log = logging.getLogger("uniscraper.sync")

DEFAULT_URL = "http://127.0.0.1:39391"
TIMEOUT = 8
MAX_TODOS = 500  # 与小y侧 POST 上限一致（契约 v1.1）


def _plan_dir(root):
    return plan_store.plan_dir(root)


def load_config(root):
    data = {}
    path = _plan_dir(root) / "sync.json"
    try:
        data = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        data = {}
    if not isinstance(data, dict):
        data = {}
    first_run = not data.get("deviceId")
    config = {"url": str(data.get("url") or DEFAULT_URL),
              "token": str(data.get("token") or ""),
              "deviceId": str(data.get("deviceId") or uuid.uuid4().hex[:8]),
              "deviceName": str(data.get("deviceName") or "大肥鱼工作台")}
    if first_run:
        try:
            save_config(root, config["url"], config["token"], device_id=config["deviceId"])
        except OSError:
            pass
    return config


def save_config(root, url, token, device_id=None, device_name=None):
    path = _plan_dir(root) / "sync.json"
    existing = {}
    try:
        existing = json.loads(path.read_text("utf-8"))
        if not isinstance(existing, dict):
            existing = {}
    except (OSError, ValueError):
        existing = {}
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(
        {"url": (url or DEFAULT_URL).strip().rstrip("/"),
         "token": (token or "").strip(),
         "deviceId": (device_id or existing.get("deviceId") or uuid.uuid4().hex[:8]),
         "deviceName": (device_name or existing.get("deviceName") or "大肥鱼工作台")},
        ensure_ascii=False, indent=2), "utf-8")


def load_state(root):
    path = _plan_dir(root) / "sync-state.json"
    try:
        state = json.loads(path.read_text("utf-8"))
    except (OSError, ValueError):
        state = {}
    return state if isinstance(state, dict) else {}


def _save_state(root, **patch):
    state = load_state(root)
    state.update(patch)
    try:
        path = _plan_dir(root) / "sync-state.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(json.dumps(state, ensure_ascii=False, indent=2), "utf-8")
    except OSError as exc:
        log.warning("同步状态写入失败：%s", exc)


def _open_request(req, timeout=TIMEOUT):
    # 本机服务不能交给系统代理；其余地址保留用户原有代理行为。
    if urllib.parse.urlsplit(req.full_url).hostname in ("localhost", "127.0.0.1", "::1"):
        return urllib.request.build_opener(urllib.request.ProxyHandler({})).open(req, timeout=timeout)
    return urllib.request.urlopen(req, timeout=timeout)


def _get(url_base, token, path, timeout=TIMEOUT, cfg=None):
    """GET 一个接口（自动带设备身份头）。返回 (http 状态码, 解析后的 JSON 或 None, 错误信息)。"""
    headers = {"x-xiaoy-token": token, "User-Agent": "uniscraper-sync"}
    if cfg:
        # 契约 v1.2：设备名 percent-encode（HTTP 头不允许非 ASCII）
        headers["x-xiaoy-device"] = cfg["deviceId"]
        headers["x-xiaoy-device-name"] = urllib.parse.quote(cfg["deviceName"])
    req = urllib.request.Request(
        (url_base.rstrip("/") or DEFAULT_URL) + path, headers=headers)
    try:
        with _open_request(req, timeout=timeout) as resp:
            body = resp.read().decode("utf-8", errors="replace")
            try:
                return resp.status, json.loads(body), ""
            except ValueError:
                return resp.status, None, "返回内容不是合法 JSON"
    except urllib.error.HTTPError as exc:
        detail = ""
        try:
            detail = json.loads(exc.read().decode("utf-8", errors="replace")).get("error", "")
        except Exception:
            pass
        return exc.code, None, detail or f"HTTP {exc.code}"
    except urllib.error.URLError as exc:
        reason = str(getattr(exc, "reason", exc))
        if "timed out" in reason.lower() or "timeout" in reason.lower():
            return 0, None, f"连接超时（{timeout} 秒）——请确认小y服务已启动"
        return 0, None, f"无法连接小y服务：{reason}"
    except OSError as exc:
        return 0, None, f"网络错误：{exc}"


def test_connection(root, url=None, token=None):
    """GET /xiaoy-lan/status 验证地址与令牌。返回 (ok, 描述)。"""
    cfg = load_config(root)
    url = (url or cfg["url"]).strip()
    token = (token if token is not None else cfg["token"]).strip()
    status, data, err = _get(url, token, "/xiaoy-lan/status", cfg=cfg)
    if status == 200 and isinstance(data, dict) and data.get("ok"):
        days = data.get("dayCount", "?")
        return True, f"已连接 · 课表 {days} 天"
    if status == 401:
        return False, "令牌不匹配——到小y配对页核对后重新填写"
    if status == 0:
        return False, err
    return False, f"服务响应异常：HTTP {status} {err}"


def sync_schedule(root, url=None, token=None, timeout=TIMEOUT):
    """拉取课表镜像。返回 (ok, 面向用户的说明)。"""
    cfg = load_config(root)
    url = (url or cfg["url"]).strip()
    token = (token if token is not None else cfg["token"]).strip()
    if not token:
        _save_state(root, lastError="未配置配对令牌", lastAt=_now())
        return False, "先在设置页填写配对令牌"
    status, data, err = _get(url, token, "/xiaoy-lan/schedule", timeout, cfg=cfg)
    if status == 404:
        _save_state(root, lastError="小y还没有课表", lastAt=_now())
        return False, "小y还没收到手机同步的课表，先在手机上同步一次"
    if status == 401:
        _save_state(root, lastError="令牌不匹配", lastAt=_now())
        return False, "令牌不匹配——到小y配对页核对后重新填写"
    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        _save_state(root, lastError=err or f"HTTP {status}", lastAt=_now())
        return False, err or f"服务响应异常：HTTP {status}"
    payload = data.get("schedule")
    ok, verr = plan_store.save_schedule(root, payload)
    if not ok:
        _save_state(root, lastError=f"课表校验失败：{verr}", lastAt=_now())
        return False, f"同步的课表未通过校验（已保留本地旧数据）：{verr}"
    days = len((payload or {}).get("days") or {})
    records = sum(len(v) for v in (payload or {}).get("days", {}).values())
    _save_state(root, lastOk=_now(), lastError="", lastResult=f"{days} 天 {records} 条")
    return True, f"课表已同步：{days} 天 {records} 条课程"


def fetch_materials(root, url=None, token=None, timeout=TIMEOUT):
    """拉取小y收藏的课程资料。返回 (ok, items 列表或错误说明)。"""
    cfg = load_config(root)
    url = (url or cfg["url"]).strip()
    token = (token if token is not None else cfg["token"]).strip()
    if not token:
        return False, "先在设置页填写配对令牌"
    status, data, err = _get(url, token, "/xiaoy-lan/materials", timeout, cfg=cfg)
    if status == 401:
        return False, "令牌不匹配——到小y配对页核对后重新填写"
    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        return False, err or f"服务响应异常：HTTP {status}"
    items = data.get("items")
    if not isinstance(items, list):
        return False, "返回的资料列表格式异常"
    try:
        path = _plan_dir(root) / "materials.json"
        path.parent.mkdir(parents=True, exist_ok=True)
        # 2026-11-12 收集箱（工具1）：改为按 id 并集合并——同 id 远端胜，本地独有
        # 条目（如工作台收集箱转资料 source=desktop）保留，不再被拉取整包覆盖；
        # 同 URL 视为同一条，以远端为准。materials 无删除语义，此合并不会复活任何条目。
        local = []
        if path.is_file():
            try:
                parsed = json.loads(path.read_text("utf-8"))
                if isinstance(parsed, list):
                    local = [it for it in parsed if isinstance(it, dict)]
            except ValueError:
                local = []
        remote_urls = {str(it.get("url")) for it in items
                       if isinstance(it, dict) and it.get("url")}
        remote_ids = {str(it.get("id")) for it in items
                      if isinstance(it, dict) and it.get("id")}
        merged = list(items) + [
            it for it in local
            if it.get("id") and str(it.get("id")) not in remote_ids
            and (not it.get("url") or str(it.get("url")) not in remote_urls)
        ]
        path.write_text(json.dumps(merged, ensure_ascii=False, indent=2), "utf-8")
    except OSError as exc:
        return False, f"资料列表保存失败：{exc}"
    return True, merged


def fetch_devices(root, url=None, token=None, timeout=TIMEOUT):
    """小y侧已见设备列表（配对可观测）。返回 (ok, items 或错误说明)。"""
    cfg = load_config(root)
    url = (url or cfg["url"]).strip()
    token = (token if token is not None else cfg["token"]).strip()
    if not token:
        return False, "先在设置页填写配对令牌"
    status, data, err = _get(url, token, "/xiaoy-lan/devices", timeout, cfg=cfg)
    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        return False, err or f"服务响应异常：HTTP {status}"
    items = data.get("items")
    return (True, items) if isinstance(items, list) else (False, "设备列表格式异常")


def load_materials(root, query=None):
    """本地镜像的资料收藏（没有则空列表）。query 非空时按课程名/标题/链接过滤。"""
    path = _plan_dir(root) / "materials.json"
    try:
        items = json.loads(path.read_text("utf-8"))
        items = items if isinstance(items, list) else []
    except (OSError, ValueError):
        return []
    if query:
        q = str(query).strip().lower()
        if q:
            items = [it for it in items
                     if q in str(it.get("courseName") or "").lower()
                     or q in str(it.get("title") or "").lower()
                     or q in str(it.get("url") or "").lower()]
    return items


def sync_todos(root, url=None, token=None, timeout=TIMEOUT):
    """待办双向同步（四合一契约 v1）：拉远端 → 按 id+updatedAt 合并 → 推回远端。

    失败补偿：推送失败时本地不写回（两边保持一致，下次重试），返回明确原因。
    返回 (ok, 说明)。
    """
    cfg = load_config(root)
    url = (url or cfg["url"]).strip()
    token = (token if token is not None else cfg["token"]).strip()
    if not token:
        return False, "先在设置页填写配对令牌"
    status, data, err = _get(url, token, "/xiaoy-lan/todos", timeout, cfg=cfg)
    if status == 401:
        return False, "令牌不匹配——到小y配对页核对后重新填写"
    if status != 200 or not isinstance(data, dict) or not data.get("ok"):
        return False, err or f"拉取待办失败：HTTP {status}"
    remote = data.get("items")
    if not isinstance(remote, list):
        return False, "远端待办列表格式异常（已保留本地数据）"
    local = plan_store.load_todos(root)
    merged = plan_store.merge_todos(local, remote)
    if len(merged) > MAX_TODOS:
        return False, (f"合并后待办记录达到 {len(merged)} 条（含已删除墓碑），超过上限 {MAX_TODOS}；"
                       "请先备份 data/plan/todos.json，再按归档方式处理历史删除记录。"
                       "不会自动清理墓碑。")
    # 先推后写：推送失败就保持两边原状，避免"本地合并了、远端没有"的分裂
    push = {"items": merged}
    headers = {"x-xiaoy-token": token, "Content-Type": "application/json; charset=utf-8",
               "User-Agent": "uniscraper-sync"}
    if cfg:
        headers["x-xiaoy-device"] = cfg["deviceId"]
        headers["x-xiaoy-device-name"] = urllib.parse.quote(cfg["deviceName"])
    req = urllib.request.Request(
        url.rstrip("/") + "/xiaoy-lan/todos", method="POST",
        data=json.dumps(push, ensure_ascii=False).encode("utf-8"), headers=headers)
    try:
        with _open_request(req, timeout=timeout) as resp:
            body = json.loads(resp.read().decode("utf-8"))
            if not (isinstance(body, dict) and body.get("ok")):
                return False, f"推送待办被拒绝：{body.get('error', '未知原因')}"
    except urllib.error.HTTPError as exc:
        return False, f"推送待办失败：HTTP {exc.code}（本地未改动）"
    except (urllib.error.URLError, OSError) as exc:
        return False, f"推送待办失败（本地未改动）：{exc}"
    ok, werr = plan_store.save_todos(root, merged)
    if not ok:
        return False, f"远端已更新，但本地写入失败：{werr}"
    visible = plan_store.visible_todos(merged)
    new_ids = {t["id"] for t in visible} - {t.get("id") for t in plan_store.visible_todos(local)}
    # 2026-11-11 待办自动同步后，同步状态时间（lastOk/lastResult）也要跟上：
    # 桌宠气泡「同步 HH:MM」与工作台健康卡都读 lastOk。仍走原 _save_state 既有写入路径。
    _save_state(root, todosAt=_now(), todosCount=len(visible),
                lastOk=_now(), lastError="", lastResult=f"待办 {len(visible)} 条")
    detail = f"待办已双向同步：可见 {len(visible)} 条"
    if new_ids:
        detail += f"（新收 {len(new_ids)} 条）"
    return True, detail


def _now():
    return time.strftime("%Y-%m-%d %H:%M:%S")
