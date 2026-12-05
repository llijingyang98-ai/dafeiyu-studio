# -*- coding: utf-8 -*-
"""一键备份/恢复：data/ + plugins/ 打包成带清单的 zip，恢复前自动留回滚点。

数据安全规则：
- 备份写入临时文件后原子改名，不会留下半截 zip；
- manifest.json 记录每个文件的 sha256，恢复时逐个校验，损坏 zip 拒绝恢复；
- 恢复前把当前 data/ 原子改名成 data.prev-时间戳（同盘 rename），失败即说明
  文件被占用（另一实例/杀毒/云同步），给出明确提示而不是删一半；
- 恢复成功后保留回滚点，最近 3 份之外的自动清理。
"""
import hashlib
import json
import os
import shutil
import tempfile
import zipfile
from datetime import datetime
from pathlib import Path

from .. import __version__

ROLLBACK_KEEP = 3
AUTO_BACKUP_KEEP = 5
_MANIFEST = "manifest.json"


def _sha256(path):
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def _collect(root):
    """要备份的文件清单：data/** 与 plugins/**（不含 __pycache__、临时文件）。"""
    root = Path(root)
    files = []
    for top in ("data", "plugins"):
        base = root / top
        if not base.exists():
            continue
        for p in sorted(base.rglob("*")):
            if p.is_file() and "__pycache__" not in p.parts and p.suffix != ".tmp":
                files.append(p.relative_to(root))
    return files


def backup(root, out_path):
    """打包 root 下 data/ 与 plugins/。返回 (zip 路径, 文件数) 或 (None, 错误)。"""
    root, out_path = Path(root), Path(out_path)
    files = _collect(root)
    if not files:
        return None, "没有可备份的数据（data 与 plugins 都不存在）"
    out_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(suffix=".zip", dir=str(out_path.parent))
    os.close(fd)
    try:
        with zipfile.ZipFile(tmp_name, "w", zipfile.ZIP_DEFLATED) as zf:
            manifest = {
                "app": "UniScraper",
                "version": __version__,
                "createdAt": datetime.now().astimezone().isoformat(timespec="seconds"),
                "files": [],
            }
            for rel in files:
                src = root / rel
                zf.write(src, str(rel).replace("\\", "/"))
                manifest["files"].append(
                    {"path": str(rel).replace("\\", "/"),
                     "sha256": _sha256(src), "size": src.stat().st_size})
            zf.writestr(_MANIFEST, json.dumps(manifest, ensure_ascii=False, indent=2))
        os.replace(tmp_name, out_path)
    except OSError as exc:
        try:
            os.unlink(tmp_name)
        except OSError:
            pass
        return None, f"备份写入失败：{exc}"
    return out_path, len(files)


def _cleanup_rollback(root):
    stamps = sorted((root).glob("data.prev-*"), key=lambda p: p.name)
    for stale in stamps[:-ROLLBACK_KEEP]:
        shutil.rmtree(stale, ignore_errors=True)


def restore(root, zip_path):
    """从备份 zip 恢复。返回 (恢复文件数, 错误信息)；成功时错误为空字符串。

    任何一步失败都会把现场还原（回滚点改名回去），不会停在半恢复状态。
    """
    root, zip_path = Path(root), Path(zip_path)
    if not zip_path.exists():
        return 0, "备份文件不存在"
    try:
        with zipfile.ZipFile(zip_path) as zf:
            names = set(zf.namelist())
            if _MANIFEST not in names:
                return 0, "不是本程序生成的备份（缺少 manifest.json）"
            manifest = json.loads(zf.read(_MANIFEST).decode("utf-8"))
            listed = manifest.get("files") or []
            if not listed:
                return 0, "备份清单为空"
            for item in listed:
                rel = str(item.get("path") or "")
                if rel not in names or ".." in Path(rel).parts:
                    return 0, f"备份缺少或包含非法条目：{rel[:60]}"
                actual = hashlib.sha256(zf.read(rel)).hexdigest()
                if actual != item.get("sha256"):
                    return 0, f"文件校验不符（备份可能损坏）：{rel[:60]}"
            # 校验全部通过，才动现有数据
            stamp = datetime.now().strftime("%Y%m%d_%H%M%S")
            prev = root / f"data.prev-{stamp}"
            moved = False
            if (root / "data").exists():
                try:
                    os.replace(root / "data", prev)  # 同盘 rename，被占用会抛
                except OSError as exc:
                    return 0, (f"当前数据被占用，无法替换（请关闭正在运行的"
                               f"采集/另一实例后重试）：{exc}")
                moved = True
            try:
                for item in listed:
                    rel = item["path"]
                    target = root / rel
                    target.parent.mkdir(parents=True, exist_ok=True)
                    with zf.open(rel) as src, open(target, "wb") as dst:
                        shutil.copyfileobj(src, dst)
            except OSError as exc:
                # 释放失败：把回滚点改回去，保持恢复前的原样
                if moved:
                    try:
                        os.replace(prev, root / "data")
                    except OSError:
                        pass
                return 0, f"恢复写入失败（已还原现场）：{exc}"
            _cleanup_rollback(root)
            return len(listed), ""
    except (zipfile.BadZipFile, ValueError, KeyError) as exc:
        return 0, f"备份文件无法读取：{exc}"


def latest_rollback(root):
    stamps = sorted(Path(root).glob("data.prev-*"), key=lambda p: p.name)
    return stamps[-1] if stamps else None


def auto_backup_point(root, today=None, keep=AUTO_BACKUP_KEEP):
    """启动自动数据备份点（阶段五 · 2026-11-12）：每天首次启动静默留一份 data/ 副本。

    - 幂等：当天已有 data.prev-<YYYYMMDD>_* 点则直接跳过（重启不重复做）；
    - 只复制 data/**（plugins 是代码，由手动 zip 备份覆盖；restore 回滚点同命名空间）；
    - 复制失败清掉半截副本并返回原因，**绝不影响启动**；
    - 滚动保留最近 keep 个点（与 restore 回滚点共用 data.prev-* 空间）。
    返回 (ok, 说明)；"跳过"也算 ok。
    """
    import logging
    from datetime import date as _date
    root = Path(root)
    today = today or _date.today()
    prefix = f"data.prev-{today:%Y%m%d}_"
    if any(root.glob(prefix + "*")):
        return True, f"今天已有备份点（{today:%m-%d}），跳过"
    src = root / "data"
    if not src.is_dir():
        return False, "还没有 data 目录（首次运行），跳过"
    # 日期取 today（与上面的“当天已备份”判断同一口径），时分秒取当前时间
    stamp = f"{today:%Y%m%d}_{datetime.now():%H%M%S}"
    dest = root / f"data.prev-{stamp}"
    try:
        shutil.copytree(src, dest, dirs_exist_ok=True)
    except OSError as exc:
        shutil.rmtree(dest, ignore_errors=True)   # 半截副本不留坏点
        logging.getLogger("uniscraper.backup").warning("自动备份失败：%s", exc)
        return False, f"自动备份失败（不影响使用）：{exc}"
    points = sorted(root.glob("data.prev-*"), key=lambda p: p.name)
    for stale in points[:-keep]:
        shutil.rmtree(stale, ignore_errors=True)
    logging.getLogger("uniscraper.backup").info("自动备份点已创建：%s", dest.name)
    return True, f"已创建备份点 {dest.name}（自动保留最近 {keep} 个）"
