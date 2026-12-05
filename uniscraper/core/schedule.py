# -*- coding: utf-8 -*-
"""定时任务存储（GUI"定时"页用）：应用打开时到点自动抓取，不常驻后台。

可靠性：写入走 tmp + os.replace 原子替换（断电/崩溃不会留半截文件），
覆盖前把上一份存为 .bak；主文件损坏时自动从 .bak 恢复，不再静默丢任务。
数据目录不可写时降级为仅内存模式并打标记，不阻断应用启动。
"""
import json
import logging
import os
import shutil
import uuid
from pathlib import Path

log = logging.getLogger("uniscraper.schedule")


class ScheduleStore:
    def __init__(self, path):
        self.path = Path(path)
        self.degraded = ""
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.degraded = f"数据目录不可写（{exc}），定时任务仅本次运行有效"
            self.tasks = []
            return
        self.tasks = self._load()

    def _read(self, path):
        try:
            data = json.loads(Path(path).read_text("utf-8"))
            return data if isinstance(data, list) else None
        except (OSError, ValueError):
            return None

    def _load(self):
        data = self._read(self.path)
        if data is not None:
            return data
        # 主文件缺失或损坏：尝试上一份备份
        backup = self._read(self.path.with_name(self.path.name + ".bak"))
        if backup is not None:
            log.warning("定时任务文件损坏，已从 %s.bak 恢复 %d 个任务",
                        self.path.name, len(backup))
            return backup
        if self.path.exists():
            log.warning("定时任务文件损坏且无可用备份，按空列表处理")
        return []

    def save(self):
        """原子写；失败返回 False 并记录日志，不抛异常打断调用方。"""
        if self.degraded:
            return False
        try:
            if self.path.exists():
                shutil.copyfile(self.path, self.path.with_name(self.path.name + ".bak"))
            tmp = self.path.with_name(f"{self.path.name}.{uuid.uuid4().hex[:8]}.tmp")
            tmp.write_text(json.dumps(self.tasks, ensure_ascii=False, indent=2), "utf-8")
            os.replace(tmp, self.path)
            return True
        except OSError as exc:
            log.warning("定时任务保存失败（本次改动未落盘）：%s", exc)
            return False

    def add(self, url, interval_min):
        url = url.strip()
        self.tasks = [t for t in self.tasks if t.get("url") != url]
        self.tasks.append({"url": url, "interval_min": int(interval_min),
                           "next_ts": self._now() + int(interval_min) * 60,
                           "enabled": True})
        self.save()

    def remove(self, url):
        self.tasks = [t for t in self.tasks if t.get("url") != url]
        self.save()

    def set_enabled(self, url, enabled):
        for t in self.tasks:
            if t.get("url") == url:
                t["enabled"] = bool(enabled)
                if enabled:
                    t["next_ts"] = self._now() + t.get("interval_min", 60) * 60
        self.save()

    def due(self, now=None):
        now = self._now() if now is None else now
        out = []
        for t in self.tasks:
            if not t.get("enabled"):
                continue
            try:
                expired = float(t.get("next_ts", 0)) <= now
            except (TypeError, ValueError):
                expired = True  # 损坏的 next_ts 视为已到期，走正常补跑而不是卡死
            if expired:
                out.append(t)
        return out

    def mark_run(self, url, now=None):
        now = self._now() if now is None else now
        for t in self.tasks:
            if t.get("url") == url:
                t["next_ts"] = now + t.get("interval_min", 60) * 60
        self.save()

    @staticmethod
    def _now():
        import time
        return time.time()
