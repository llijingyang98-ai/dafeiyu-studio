# -*- coding: utf-8 -*-
"""增量抓取状态库：记录已成功抓取的 URL，二次抓取自动跳过（sqlite）。"""
import logging
import json
import sqlite3
import threading
from datetime import datetime, timezone
from pathlib import Path

log = logging.getLogger("uniscraper.state")


class IncrementalState:
    def __init__(self, path):
        self.path = Path(path)
        self.degraded = ""  # 非空 = 增量状态本次不持久化（采集照常进行）
        self._lock = threading.RLock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.degraded = f"数据目录不可写（{exc}），增量状态本次不保存"
            self.conn = None
            return
        self.conn = self._open()

    @staticmethod
    def _is_locked(exc):
        text = str(exc).lower()
        return "locked" in text or "busy" in text

    def _open(self):
        """打开增量库；损坏（崩溃半写）时备份重建；被占用时降级，不拖垮采集。"""
        try:
            conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        except sqlite3.OperationalError as exc:
            if self._is_locked(exc):
                self.degraded = f"增量库被其他程序占用，本次增量状态不保存：{exc}"
                return None
            raise
        try:
            self._ensure_schema(conn)
            return conn
        except sqlite3.DatabaseError as exc:
            try:
                conn.close()
            except Exception:
                pass
            if self._is_locked(exc):
                # 双开等场景：库活着只是拿不到写锁，不能当损坏删库
                self.degraded = f"增量库被其他程序占用，本次增量状态不保存：{exc}"
                return None
            return self._rebuild(exc)

    @staticmethod
    def _ensure_schema(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS pages("
            "url TEXT PRIMARY KEY, status INTEGER, fetched_at TEXT)")
        conn.execute(
            "CREATE TABLE IF NOT EXISTS discovery("
            "url TEXT PRIMARY KEY, links TEXT NOT NULL, next_url TEXT)")
        conn.commit()

    def _rebuild(self, exc):
        backup = self.path.with_name(
            self.path.name + ".corrupt-" + datetime.now(timezone.utc)
            .astimezone().strftime("%Y%m%d-%H%M%S"))
        try:
            backup.write_bytes(self.path.read_bytes())
            self.path.unlink()  # 连接已关闭，Windows 下才能删除
        except OSError:
            pass
        log.warning("增量库损坏已备份为 %s：%s", backup.name, exc)
        conn = sqlite3.connect(str(self.path), check_same_thread=False, timeout=30)
        self._ensure_schema(conn)
        return conn

    def seen(self, url):
        if self.conn is None:
            return False
        with self._lock:
            row = self.conn.execute("SELECT 1 FROM pages WHERE url=? AND status < 400", (url,)).fetchone()
        return row is not None

    def record(self, url, status=200, links=None, next_url=None):
        if self.conn is None:
            return
        ts = datetime.now(timezone.utc).astimezone().isoformat(timespec="seconds")
        with self._lock:
            self.conn.execute("INSERT OR REPLACE INTO pages(url, status, fetched_at) VALUES(?,?,?)",
                              (url, int(status or 0), ts))
            if links is not None:
                self.conn.execute("INSERT OR REPLACE INTO discovery(url, links, next_url) VALUES(?,?,?)",
                                  (url, json.dumps(list(links), ensure_ascii=False), next_url))
            self.conn.commit()

    def discovered(self, url):
        if self.conn is None:
            return {"links": [], "next": None}
        with self._lock:
            row = self.conn.execute("SELECT links, next_url FROM discovery WHERE url=?", (url,)).fetchone()
        if row is None:
            return {"links": [], "next": None}
        try:
            return {"links": json.loads(row[0]), "next": row[1]}
        except (TypeError, ValueError):
            return {"links": [], "next": None}

    def count(self):
        if self.conn is None:
            return 0
        with self._lock:
            return self.conn.execute("SELECT COUNT(*) FROM pages").fetchone()[0]

    def reset(self):
        if self.conn is None:
            return
        with self._lock:
            self.conn.execute("DELETE FROM pages")
            self.conn.execute("DELETE FROM discovery")
            self.conn.commit()

    def close(self):
        try:
            with self._lock:
                if self.conn is not None:
                    self.conn.close()
        except Exception:
            pass
