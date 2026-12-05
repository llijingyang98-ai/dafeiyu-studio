# -*- coding: utf-8 -*-
"""快速收集箱（四合一 阶段三 工具1 · 第一片，2026-11-12）。

收集箱是本机暂存区：粘贴/输入一段文字或链接，先落 `data/inbox.json`，再决定转成
待办或资料收藏。设计约束：

- 只写本机 `data/inbox.json`，不联网、不动小y服务端；
- 转待办复用 `core.plan.add_todo`（契约 v1.3 同一套待办数据，工作台「与小y同步」自然推送）；
- 转资料写入共享 `data/plan/materials.json`（source="desktop"），配套 `core.sync.fetch_materials`
  已改为按 id 并集合并，本地新增不会被服务端拉取覆盖（契约 §3 materials 合并语义 2026-11-12）；
- 撤销：转待办的撤销 = 删除刚创建的待办（契约墓碑语义，非物理删除）；转资料的撤销 = 移除本地
  追加条目（远端没有这条，直接移除即完全还原）；
- 收集箱条目只存在于本机，删除即物理移除，不参与跨端同步。
"""
import json
import re
import shutil
import uuid
from datetime import datetime
from pathlib import Path

_URL_RE = re.compile(r"https?://\S+", re.IGNORECASE)
# 防止无上限增长：超过该数量拒绝新增并提示整理
MAX_ITEMS = 200


def _inbox_path(root):
    return Path(root) / "data" / "inbox.json"


def _now_iso():
    return datetime.now().astimezone().isoformat(timespec="seconds")


def _write_atomic(path: Path, value):
    """temp + replace 原子落盘，失败保留旧文件（与 core.plan 同一模式）。"""
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(value, ensure_ascii=False, indent=2), "utf-8")
    tmp.replace(path)


def load_inbox(root, include_done=True):
    """读取收集箱条目（损坏/缺失按空列表处理）。include_done=False 只看待整理。"""
    try:
        items = json.loads(_inbox_path(root).read_text("utf-8"))
        items = [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
    except (OSError, ValueError):
        return []
    if not include_done:
        items = [it for it in items if it.get("status") == "inbox"]
    return items


def classify(text):
    """纯函数：返回 (kind, url)。kind ∈ {"link", "text"}；链接取第一段 http(s) 地址。

    2026-11-12 边界修正：无主机名的伪链接（"https://"、"https:///path"）按纯文字
    收集——转资料时它们只会变成打不开的坏条目。
    """
    text = str(text or "").strip()
    match = _URL_RE.search(text)
    if match:
        from urllib.parse import urlsplit
        url = match.group(0).rstrip("，。、）】》\"'")
        if urlsplit(url).netloc:
            return "link", url
    return "text", None


def add_item(root, text, source="workbench", file_path=None):
    """新增一条收集（2026-11-12 支持文件）。返回 (ok, 说明)。

    file_path 非空时：kind="file"，把文件**复制**一份到 data/inbox/files/<id>__<名>
    （原文件不动）；text 为空时用文件名占位。
    """
    items = load_inbox(root)
    if len([it for it in items if it.get("status") == "inbox"]) >= MAX_ITEMS:
        return False, f"收集箱已到 {MAX_ITEMS} 条上限，先整理几条再收集"
    text = str(text or "").strip()
    if file_path:
        src = Path(file_path)
        if not src.is_file():
            return False, f"文件不存在：{src}"
        item_id = uuid.uuid4().hex[:8]
        try:
            dest_dir = Path(root) / "data" / "inbox" / "files"
            dest_dir.mkdir(parents=True, exist_ok=True)
            safe = "".join(ch if ch not in '\\/:*?"<>|' else "_" for ch in src.name)
            dest = dest_dir / f"{item_id}__{safe}"
            shutil.copyfile(src, dest)
        except OSError as exc:
            return False, f"文件复制失败：{exc}"
        text = text or src.name
        item = {"id": item_id, "text": text[:2000], "kind": "file", "url": None,
                "filePath": str(dest), "fileName": src.name,
                "addedAt": _now_iso(), "source": source, "status": "inbox",
                "converted": None}
    else:
        if not text:
            return False, "先输入或粘贴内容"
        if len(text) > 2000:
            text = text[:2000]
        kind, url = classify(text)
        if url and any(it.get("url") == url and it.get("status") == "inbox" for it in items):
            return False, "这条链接已经在待整理区了"
        item = {"id": uuid.uuid4().hex[:8], "text": text, "kind": kind,
                "url": url, "addedAt": _now_iso(), "source": source, "status": "inbox",
                "converted": None}
    items.append(item)
    try:
        _write_atomic(_inbox_path(root), items)
    except OSError as exc:
        return False, f"保存失败：{exc}"
    return True, item


def _find(items, item_id):
    return next((it for it in items if it.get("id") == item_id), None)


def convert_to_todo(root, item_id, due=None, course_id=None):
    """把收集条目转成待办（复用契约待办，随「与小y同步」推送）。返回 (ok, 说明)。"""
    items = load_inbox(root)
    item = _find(items, item_id)
    if not item or item.get("status") != "inbox":
        return False, "条目不存在或已整理"
    ok, result = _plan_add_todo(root, item["text"], due=due, course_id=course_id)
    if not ok:
        return False, result
    item["status"] = "done"
    item["converted"] = {"type": "todo", "id": result, "at": _now_iso()}
    try:
        _write_atomic(_inbox_path(root), items)
    except OSError as exc:
        return False, f"待办已创建（{result}），但收集箱状态保存失败：{exc}"
    return True, f"已转为待办（{result}）"


def convert_to_material(root, item_id, course_id=None, course_name="", title=None):
    """把链接收集条目转成课程资料收藏（写共享 materials.json，source=desktop）。"""
    items = load_inbox(root)
    item = _find(items, item_id)
    if not item or item.get("status") != "inbox":
        return False, "条目不存在或已整理"
    if not item.get("url"):
        return False, "只有链接才能转为资料收藏，纯文字请转待办"
    ok, err = _materials_append(root, url=item["url"], title=title or item["text"],
                                course_id=course_id, course_name=course_name)
    if not ok:
        return False, err
    item["status"] = "done"
    item["converted"] = {"type": "material", "id": err, "at": _now_iso()}
    try:
        _write_atomic(_inbox_path(root), items)
    except OSError as exc:
        return False, f"资料已收藏，但收集箱状态保存失败：{exc}"
    return True, "已收藏到课程资料"


def undo_convert(root, item_id):
    """撤销整理：待办 → 墓碑删除该待办；资料 → 移除本地追加条目。条目回到待整理区。"""
    items = load_inbox(root)
    item = _find(items, item_id)
    if not item or item.get("status") != "done":
        return False, "条目不在已整理状态"
    converted = item.get("converted") or {}
    if converted.get("type") == "todo":
        ok, err = _plan_remove_todo(root, converted.get("id"))
        if not ok:
            return False, f"撤销待办失败：{err}"
    elif converted.get("type") == "material":
        ok, err = _materials_remove(root, converted.get("id"))
        if not ok:
            return False, f"撤销收藏失败：{err}"
    else:
        return False, "没有可撤销的整理记录"
    item["status"] = "inbox"
    item["converted"] = None
    try:
        _write_atomic(_inbox_path(root), items)
    except OSError as exc:
        return False, f"保存失败：{exc}"
    return True, "已撤销，条目回到待整理区"


def remove_item(root, item_id):
    """从收集箱移除条目（本机暂存数据，物理移除；不涉及跨端契约）。

    文件条目同时删除**收集箱里的副本**（原文件从不动）；转出过的文件副本保留。
    """
    items = load_inbox(root)
    target = _find(items, item_id)
    if not target:
        return False, "条目不存在"
    remaining = [it for it in items if it.get("id") != item_id]
    try:
        _write_atomic(_inbox_path(root), remaining)
    except OSError as exc:
        return False, f"保存失败：{exc}"
    if target.get("kind") == "file" and target.get("status") == "inbox":
        try:
            Path(target["filePath"]).unlink(missing_ok=True)
        except OSError:
            pass  # 副本清理失败不影响条目移除
    return True, "已移除"


# ---------- 延迟导入：避免 core 循环依赖（plan/sync 都比较重） ----------

def _plan_add_todo(root, title, due=None, course_id=None):
    from . import plan
    return plan.add_todo(root, title, due=due, course_id=course_id)


def _plan_remove_todo(root, todo_id):
    from . import plan
    return plan.remove_todo(root, todo_id)


def _materials_append(root, url, title, course_id=None, course_name=""):
    """追加到共享 materials.json（契约 §3 字段；source=desktop）。同 URL 去重。"""
    from .sync import load_materials
    existing = load_materials(root)
    if any(str(it.get("url") or "") == url for it in existing):
        return False, "这条链接已经在资料收藏里了"
    material = {"id": uuid.uuid4().hex[:8], "courseId": course_id,
                "courseName": course_name or "", "title": str(title or "")[:120],
                "url": url, "addedAt": _now_iso(), "source": "desktop"}
    try:
        _write_atomic(Path(root) / "data" / "plan" / "materials.json",
                      existing + [material])
    except OSError as exc:
        return False, f"资料列表保存失败：{exc}"
    return True, material["id"]


def _materials_remove(root, material_id):
    """从共享 materials.json 移除本地追加条目（仅撤销 desktop 来源的撤销使用）。"""
    path = Path(root) / "data" / "plan" / "materials.json"
    try:
        items = json.loads(path.read_text("utf-8"))
        items = [it for it in items if isinstance(it, dict)] if isinstance(items, list) else []
    except (OSError, ValueError):
        return False, "资料列表不存在或已损坏"
    remaining = [it for it in items if str(it.get("id")) != str(material_id)]
    if len(remaining) == len(items):
        return True, "条目已不在资料列表（可能被服务端拉取覆盖），无需移除"
    try:
        _write_atomic(path, remaining)
    except OSError as exc:
        return False, f"资料列表保存失败：{exc}"
    return True, "已移除"
