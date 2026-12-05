# -*- coding: utf-8 -*-
"""运行日志落盘：data/logs/run-YYYYMMDD.log（按天一个文件，追加写入）。

崩溃/报错事后可追溯；GUI 与 CLI 启动时各挂一次，同一天重复调用只挂一次。
"""
import logging
from datetime import datetime
from pathlib import Path

_configured = set()


def setup_file_logging(logs_dir):
    logs_dir = Path(logs_dir)
    logs_dir.mkdir(parents=True, exist_ok=True)
    path = logs_dir / ("run-" + datetime.now().strftime("%Y%m%d") + ".log")
    key = str(path.resolve())
    if key in _configured:
        return path
    handler = logging.FileHandler(path, encoding="utf-8")
    handler.setFormatter(logging.Formatter(
        "%(asctime)s %(levelname).1s %(name)s %(message)s"))
    root = logging.getLogger()
    root.addHandler(handler)
    if root.level == logging.NOTSET or root.level > logging.INFO:
        root.setLevel(logging.INFO)
    _configured.add(key)
    return path
