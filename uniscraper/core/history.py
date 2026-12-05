# -*- coding: utf-8 -*-
"""抓取历史（sqlite）：GUI"历史"页与后续功能共用。

线程安全：连接允许跨线程使用（GUI 主线程与队列工作线程都会写入），
所有操作持锁串行。库文件损坏时自动备份原文件并重建，不再让应用无法启动。
"""
import sqlite3
import threading
import time
from datetime import datetime, timezone
from pathlib import Path


class History:
    def __init__(self, path):
        self.path = Path(path)
        self.degraded = ""  # 非空 = 无法持久化，本次运行只存内存（应用仍可用）
        self._lock = threading.RLock()
        try:
            self.path.parent.mkdir(parents=True, exist_ok=True)
        except OSError as exc:
            self.degraded = f"数据目录不可写（{exc}），历史记录本次仅保存在内存"
            self.conn = sqlite3.connect(":memory:", check_same_thread=False)
            self._ensure_schema(self.conn)
            return
        self.conn = self._open()

    @staticmethod
    def _ensure_schema(conn):
        conn.execute(
            "CREATE TABLE IF NOT EXISTS history("
            "id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, mode TEXT,"
            "url TEXT, pages INTEGER, ok INTEGER, out_dir TEXT)")
        try:  # 旧库迁移：补耗时列
            conn.execute("ALTER TABLE history ADD COLUMN duration REAL DEFAULT 0")
        except Exception:
            pass
        conn.commit()

    @staticmethod
    def _is_locked(exc):
        text = str(exc).lower()
        return "locked" in text or "busy" in text

    def _open(self):
        try:
            conn = sqlite3.connect(str(self.path), check_same_thread=False,
                                   timeout=30)
        except sqlite3.OperationalError as exc:
            # 打不开（被另一实例/备份软件锁住）≠ 损坏：绝不删库，降级内存模式
            if self._is_locked(exc):
                self.degraded = f"历史库被其他程序占用，本次运行历史仅保存在内存：{exc}"
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._ensure_schema(conn)
                return conn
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
                # 双开等场景：库文件活着，只是拿不到写锁——不能当损坏重建
                self.degraded = f"历史库被其他程序占用，本次运行历史仅保存在内存：{exc}"
                conn = sqlite3.connect(":memory:", check_same_thread=False)
                self._ensure_schema(conn)
                return conn
            return self._rebuild(exc)

    def _rebuild(self, exc):
        """真损坏：备份原文件后删除重建。Windows 下必须先 close 再 unlink。"""
        backup = self.path.with_name(
            self.path.name + ".corrupt-" + time.strftime("%Y%m%d-%H%M%S"))
        try:
            backup.write_bytes(self.path.read_bytes())
            self.path.unlink()  # 连接已关闭，Windows 下才能删除
        except OSError:
            pass
        conn = sqlite3.connect(str(self.path))
        self._ensure_schema(conn)
        import logging
        logging.getLogger("uniscraper").warning(f"历史库损坏已备份为 {backup.name}：{exc}")
        return conn

    def add(self, mode, url, pages, ok, out_dir="", duration=0.0):
        ts = datetime.now(timezone.utc).astimezone().strftime("%Y-%m-%d %H:%M:%S")
        try:
            with self._lock:
                self.conn.execute(
                    "INSERT INTO history(ts, mode, url, pages, ok, out_dir, duration) "
                    "VALUES(?,?,?,?,?,?,?)",
                    (ts, mode, url, int(pages), 1 if ok else 0, str(out_dir or ""),
                     float(duration or 0)))
                self.conn.commit()
        except sqlite3.DatabaseError as e:
            import logging
            logging.getLogger("uniscraper").warning("历史写入失败（忽略）：%s", e)

    def list(self, limit=300):
        try:
            with self._lock:
                cur = self.conn.execute(
                    "SELECT ts, mode, url, pages, ok, out_dir, duration FROM history "
                    "ORDER BY id DESC LIMIT ?", (int(limit),))
                return cur.fetchall()
        except sqlite3.DatabaseError as e:
            import logging
            logging.getLogger("uniscraper").warning("历史读取失败：%s", e)
            return []

    def clear(self):
        with self._lock:
            self.conn.execute("DELETE FROM history")
            self.conn.commit()

    def close(self):
        try:
            with self._lock:
                self.conn.close()
        except Exception:
            pass
