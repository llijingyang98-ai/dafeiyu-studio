# -*- coding: utf-8 -*-
"""插件系统：发现、加载、启用/停用、安装/删除、钩子分发。

插件就是一个带 MANIFEST 的 .py 文件（或含 __init__.py 的目录），
放进插件目录即可被自动加载。可用钩子见 TEMPLATE。
"""
import importlib.util
import json
import logging
import re
import shutil
import subprocess
import sys
import tempfile
import zipfile
from pathlib import Path
from urllib.parse import urlparse

import requests

log = logging.getLogger("uniscraper.plugins")

HOOK_NAMES = ("before_request", "after_response", "extract", "on_result", "on_error")


class SkipPage(Exception):
    """插件在 after_response 里抛出，表示丢弃当前页面。"""


class PluginError(Exception):
    pass


class Context:
    """传给插件钩子的第一个参数：ctx 上可以随意挂属性。"""

    def __init__(self, **kw):
        self.__dict__.update(kw)


class Plugin:
    def __init__(self, name, version, description, author, match, module, path, enabled=True):
        self.name = name
        self.version = version
        self.description = description
        self.author = author
        self.match = match            # 可选：URL 正则列表
        self.module = module
        self.path = path
        self.enabled = enabled

    def handles(self, url):
        if not self.match:
            return True
        return any(re.search(m, url) for m in self.match)


TEMPLATE = '''# -*- coding: utf-8 -*-
"""TODO: 插件说明。用不到的钩子直接删掉即可。"""
MANIFEST = {{
    "name": "{name}",
    "version": "0.1.0",
    "description": "TODO: 一句话说明这个插件做什么",
    "author": "you",
    # 可选：只对 URL 匹配这些正则的页面生效（配合 extract 钩子做站点定制）
    # "match": [r"example\\.com"],
}}


def before_request(ctx, req):
    """请求发出前。req = {{"url": ..., "method": ..., "headers": {{}}, "data": ...}}，可直接改。"""
    pass


def after_response(ctx, res):
    """拿到响应后。res.content / res.encoding 可改；抛 uniscraper.core.plugins.SkipPage 丢弃本页。"""
    pass


def extract(ctx, page, html):
    """页面解析后。page 是结果 dict，html 是原始源码；适合按站点抽结构化数据到 page["data"]。"""
    pass


def on_result(ctx, page):
    """每页最终结果产出后（正文/链接等都已就绪）。"""
    pass


def on_error(ctx, err):
    """某页抓取失败时，err 是 FetchError。"""
    pass
'''


class PluginManager:
    def __init__(self, plugin_dir):
        self.dir = Path(plugin_dir)
        self.state_file = self.dir / "_state.json"
        self.plugins = {}
        self.ctx = None
        self._state = {"disabled": []}

    # ---------- 状态持久化 ----------
    def _load_state(self):
        if self.state_file.exists():
            try:
                data = json.loads(self.state_file.read_text(encoding="utf-8"))
                if isinstance(data, dict):
                    self._state = data
            except Exception as e:
                log.warning("插件状态文件读取失败：%s", e)
        self._state.setdefault("disabled", [])

    def _save_state(self):
        self.dir.mkdir(parents=True, exist_ok=True)
        self.state_file.write_text(
            json.dumps(self._state, ensure_ascii=False, indent=2), encoding="utf-8")

    # ---------- 加载 ----------
    def discover(self):
        self.plugins = {}
        self._load_state()
        disabled = set(self._state.get("disabled", []))
        if not self.dir.is_dir():
            return
        for f in sorted(self.dir.glob("*.py")):
            if f.name.startswith("_"):
                continue
            try:
                self._load_file(f, disabled)
            except Exception as e:
                log.warning("插件加载失败 %s：%s", f.name, e)
        try:
            pkgs = sorted(p for p in self.dir.iterdir()
                          if p.is_dir() and (p / "__init__.py").exists())
        except OSError:
            pkgs = []
        for pkg in pkgs:
            try:
                self._load_file(pkg / "__init__.py", disabled, modname=pkg.name)
            except Exception as e:
                log.warning("插件包加载失败 %s：%s", pkg.name, e)

    def _load_file(self, path, disabled=(), modname=None):
        path = Path(path)
        modname = modname or ("uniscraper_plugin_" + re.sub(r"\W", "_", path.stem))
        spec = importlib.util.spec_from_file_location(modname, str(path))
        mod = importlib.util.module_from_spec(spec)
        sys.modules[modname] = mod
        spec.loader.exec_module(mod)
        manifest = getattr(mod, "MANIFEST", None) or {}
        name = str(manifest.get("name") or path.stem)
        pl = Plugin(
            name=name,
            version=str(manifest.get("version", "0.0.0")),
            description=str(manifest.get("description", "")),
            author=str(manifest.get("author", "")),
            match=manifest.get("match"),
            module=mod,
            path=path,
            enabled=name not in disabled,
        )
        self.plugins[name] = pl
        log.debug("插件已加载：%s（%s）", name, "启用" if pl.enabled else "停用")
        return pl

    def hooks_of(self, pl):
        return [h for h in HOOK_NAMES if callable(getattr(pl.module, h, None))]

    # ---------- 钩子分发 ----------
    def emit(self, hook, url, *args):
        """按 URL 匹配调用启用插件的某个钩子。签名：fn(ctx, *args)。"""
        for pl in list(self.plugins.values()):
            if not pl.enabled or not pl.handles(url):
                continue
            fn = getattr(pl.module, hook, None)
            if not callable(fn):
                continue
            try:
                fn(self.ctx, *args)
            except SkipPage:
                raise
            except Exception as e:
                log.warning("插件 %s 的 %s 出错：%s", pl.name, hook, e)

    # ---------- 管理操作 ----------
    def new(self, name):
        if not re.fullmatch(r"[A-Za-z_][A-Za-z0-9_\-]*", name or ""):
            raise PluginError("插件名只能是字母/数字/下划线/中划线，且以字母开头")
        self.dir.mkdir(parents=True, exist_ok=True)
        path = self.dir / f"{name}.py"
        if path.exists():
            raise PluginError(f"文件已存在：{path}")
        path.write_text(TEMPLATE.format(name=name), encoding="utf-8")
        self.discover()
        return path

    def set_enabled(self, name, enabled):
        self.discover()
        if name not in self.plugins:
            raise PluginError(f"没有找到插件：{name}")
        disabled = set(self._state.get("disabled", []))
        if enabled:
            disabled.discard(name)
        else:
            disabled.add(name)
        self._state["disabled"] = sorted(disabled)
        self._save_state()
        self.plugins[name].enabled = enabled

    def remove(self, name):
        self.discover()
        pl = self.plugins.get(name)
        if not pl:
            raise PluginError(f"没有找到插件：{name}")
        path = Path(pl.path).resolve()
        root = self.dir.resolve()
        if root not in path.parents:
            raise PluginError(f"插件不在插件目录里，请手动处理：{path}")
        if path.name == "__init__.py":
            shutil.rmtree(path.parent)
        else:
            path.unlink()
        self.discover()

    # ---------- 安装 ----------
    def install(self, source):
        """从本地 .py/目录/zip、http(s) 直链/zip、git 仓库安装插件。"""
        self.dir.mkdir(parents=True, exist_ok=True)
        src = str(source).strip()
        tmp = tempfile.mkdtemp(prefix="uniscraper_plugin_")
        try:
            tmpp = Path(tmp)
            if re.match(r"^https?://", src, re.I):
                if src.endswith(".git"):
                    copied = self._copy_from_tree(self._git_clone(src, tmpp))
                elif src.endswith(".py"):
                    fname = Path(urlparse(src).path).name or "plugin.py"
                    dest = self.dir / fname
                    self._download(src, dest)
                    copied = [dest]
                else:  # 当作 zip 处理
                    z = tmpp / "plugin.zip"
                    self._download(src, z)
                    ext = tmpp / "unzipped"
                    with zipfile.ZipFile(z) as zf:
                        zf.extractall(ext)
                    copied = self._copy_from_tree(ext)
            elif src.endswith(".zip") and Path(src).is_file():
                ext = tmpp / "unzipped"
                with zipfile.ZipFile(src) as zf:
                    zf.extractall(ext)
                copied = self._copy_from_tree(ext)
            elif Path(src).is_file() and src.endswith(".py"):
                dest = self.dir / Path(src).name
                shutil.copy2(src, dest)
                copied = [dest]
            elif Path(src).is_dir():
                copied = self._copy_from_tree(Path(src))
            else:
                raise PluginError(
                    f"无法识别的来源（支持 .py 文件/目录/zip/http 链接/git 仓库）：{src}")
            if not copied:
                raise PluginError("来源里没有可安装的插件文件")
            self.discover()
            copied_res = {Path(c).resolve() for c in copied}
            found = [pl for pl in self.plugins.values()
                     if Path(pl.path).resolve() in copied_res]
            if not found:
                raise PluginError("复制完成，但没识别到插件（检查 MANIFEST.name）")
            return found
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def _git_clone(self, url, tmpp):
        repo = tmpp / "repo"
        try:
            subprocess.run(["git", "clone", "--depth", "1", url, str(repo)],
                           check=True, capture_output=True, timeout=120)
        except FileNotFoundError:
            raise PluginError("本机没有 git 命令，无法从 git 仓库安装；可改用 zip/直链")
        except subprocess.CalledProcessError as e:
            msg = e.stderr.decode(errors="replace")[:300] if e.stderr else str(e)
            raise PluginError(f"git clone 失败：{msg}")
        return repo

    @staticmethod
    def _download(url, dest):
        r = requests.get(url, timeout=30, headers={"User-Agent": "uniscraper-plugin-installer"})
        r.raise_for_status()
        Path(dest).write_bytes(r.content)

    def _copy_from_tree(self, tree):
        """把一个目录里的插件文件/包复制进插件目录，返回复制目标列表。"""
        tree = Path(tree)
        tops = [f for f in sorted(tree.glob("*.py")) if not f.name.startswith("_")]
        try:
            pkgs = [p for p in sorted(tree.iterdir())
                    if p.is_dir() and (p / "__init__.py").exists()]
        except OSError:
            pkgs = []
        if not tops and not pkgs:
            # git 仓库常见：插件在子目录里，往下找一层
            for sub in sorted(tree.iterdir()):
                if sub.is_dir() and not sub.name.startswith("."):
                    s_tops = [f for f in sorted(sub.glob("*.py")) if not f.name.startswith("_")]
                    try:
                        s_pkgs = [p for p in sorted(sub.iterdir())
                                  if p.is_dir() and (p / "__init__.py").exists()]
                    except OSError:
                        s_pkgs = []
                    if s_tops or s_pkgs:
                        tree, tops, pkgs = sub, s_tops, s_pkgs
                        break
        copied = []
        for f in tops:
            dest = self.dir / f.name
            shutil.copy2(f, dest)
            copied.append(dest)
        for pkg in pkgs:
            dest = self.dir / pkg.name
            if dest.exists():
                shutil.rmtree(dest)
            shutil.copytree(pkg, dest,
                            ignore=shutil.ignore_patterns("__pycache__", ".git"))
            copied.append(dest / "__init__.py")
        return copied
