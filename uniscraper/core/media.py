# -*- coding: utf-8 -*-
"""媒体下载：直链(mp4/webm/flv/音频) + HLS(m3u8) + DASH(mpd)。

- HLS/DASH：本机有 ffmpeg 时用它直接合成 mp4（支持加密流、多码率）；
  没有 ffmpeg 时 HLS 走纯 Python 分片下载合成 .ts（不支持 AES-128 加密流）。
- 直链一律流式下载，自动带 Referer 防盗链。
提取在 extract.py 的 page["media"]；这里只管下载。
"""
import hashlib
import atexit
import logging
import os
import re
import shutil
import subprocess
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from urllib.parse import urljoin, urlsplit

from .http import DEFAULT_UA, FetchCancelled

log = logging.getLogger("uniscraper.media")
_FFMPEG_PROCESSES = set()
_FFMPEG_LOCK = threading.Lock()
_FFMPEG_SHUTDOWN = threading.Event()


def _terminate_ffmpeg(proc):
    """只回收本模块持有的子进程句柄，不按进程名终止其他程序。"""
    if proc.poll() is not None:
        return
    try:
        proc.terminate()
        proc.wait(timeout=1)
    except subprocess.TimeoutExpired:
        proc.kill()
        proc.wait(timeout=2)
    except OSError:
        pass  # 子进程可能在检查后自行结束。


def stop_active_ffmpeg():
    """应用退出时回收本应用创建的 ffmpeg；可安全重复调用。"""
    _FFMPEG_SHUTDOWN.set()
    with _FFMPEG_LOCK:
        processes = list(_FFMPEG_PROCESSES)
    for proc in processes:
        try:
            _terminate_ffmpeg(proc)
        except (OSError, subprocess.TimeoutExpired):
            pass


atexit.register(stop_active_ffmpeg)


def _wait_media_ready(should_stop, pause_event, url):
    while True:
        if should_stop and should_stop():
            raise FetchCancelled(url, reason="已停止媒体下载")
        if pause_event is None or not pause_event.is_set():
            return
        time.sleep(0.05)

_EXTRA_FFMPEG = (
    "D:/ffmpeg/bin/ffmpeg.exe", "E:/ffmpeg/bin/ffmpeg.exe",
    "D:/软件/ffmpeg/bin/ffmpeg.exe", "E:/软件/ffmpeg/bin/ffmpeg.exe",
)


class MediaError(Exception):
    pass


WEB_PAGE_EXTS = {".html", ".htm", ".xhtml", ".shtml", ".php", ".asp", ".aspx",
                 ".jsp", ".cgi", ".pl", ".py", ".do", ".action"}


def collect_file_items(page, fetcher, referer=None, probe_limit=40):
    """任意文件模式：探测页面链接，把"非网页资源"补充为 kind=file 项。

    用于链接没有扩展名的情况（如 /download?id=1 直接吐 PDF）：
    HEAD 探测 Content-Type / Content-Disposition 判定，返回补充数量。
    """
    items = (page.get("media") or {}).get("items")
    if items is None:
        page["media"] = {"items": [], "embeds": []}
        items = page["media"]["items"]
    known = {it["url"] for it in items}
    added = 0
    for link in page.get("links") or []:
        _wait_media_ready(getattr(fetcher, "should_stop", None),
                          getattr(fetcher, "pause_event", None), page.get("final_url", ""))
        if added >= probe_limit:
            break
        u = link.get("href") or ""
        if not u or u in known or not u.startswith(("http://", "https://")):
            continue
        ext = _suffix(u)
        if ext in WEB_PAGE_EXTS:
            continue
        info = fetcher.probe(u, referer=referer)
        if not info:
            continue
        ct = info.get("content_type") or ""
        disp = (info.get("disposition") or "").lower()
        if "attachment" in disp:
            kind, fmt = "file", (ext[1:] if ext else "")
        elif ct.startswith("video/"):
            kind, fmt = "video", ct.split("/", 1)[1]
        elif ct.startswith("audio/"):
            kind, fmt = "audio", ct.split("/", 1)[1]
        elif ct and ct not in ("text/html", "application/xhtml+xml") \
                and not ct.startswith("image/"):
            kind, fmt = "file", ct.split("/", 1)[1]
        else:
            continue  # 普通网页/图片，不收
        known.add(u)
        items.append({"url": u, "fmt": fmt or "file", "kind": kind,
                      "source": "<probe>", "ct": ct})
        added += 1
    if added:
        log.info("任意文件模式：探测补充 %d 个文件", added)
    return added


def ffmpeg_path():
    p = shutil.which("ffmpeg")
    if p:
        return p
    for c in _EXTRA_FFMPEG:
        if Path(c).exists():
            return c
    return None


def _suffix(url):
    return Path(urlsplit(url).path).suffix.lower()


def _pick_quality(qualities, quality="best"):
    """从清晰度列表（已从高到低）里挑一个 URL。

    quality: best=最高 / lowest=最低 / "1080"|"720" 等（label 前缀匹配，再按数值就近）
    """
    if not qualities:
        return None
    if quality in (None, "best", ""):
        return qualities[0]["url"]
    if quality == "lowest":
        return qualities[-1]["url"]
    q = str(quality)
    for v in qualities:
        if str(v.get("id")) == q:
            return v["url"]
    for v in qualities:
        if str(v.get("label", "")).lower().startswith(q.lower()):
            return v["url"]
    try:  # 数值就近（如要 720 有 720P60/720P 都算）
        want = int(q)
        best = min(qualities, key=lambda v: abs(int(str(v.get("id") or 0)) - want))
        return best["url"]
    except Exception:
        return qualities[0]["url"]


def download_pages_media(results, fetcher, out_dir, limit=50, use_ffmpeg="auto",
                         track="both", quality="best", progress=None, kinds=None,
                         any_file=False, max_mb=2048):
    """批量下载结果里的媒体，返回成功数量。失败的逐条告警不中断。

    track: both=完整(画面+声音) / video=只要画面 / audio=只要声音
    quality: best / lowest / 清晰度数字（如 1080/720）
    progress: 回调 progress(fraction|None)，None 表示不确定进度（ffmpeg 合成中）
    kinds: 要下载的类别元组，如 ("video","audio") 或 ("file",)；None=全部
    any_file: 任意文件模式——探测页面链接，无扩展名的附件也收进来
    max_mb: 单个媒体文件大小上限（MB）
    """
    if any_file:
        for page in results:
            try:
                collect_file_items(page, fetcher, referer=page.get("final_url"))
            except FetchCancelled:
                raise
            except Exception as e:
                log.warning("任意文件探测出错（跳过该页）：%s", e)
    out = Path(out_dir) / "media"
    n = 0
    for page in results:
        for it in (page.get("media") or {}).get("items") or []:
            if it.get("is_preview"):
                log.warning("网站仅提供试看视频（完整时长 %.0f 秒）；请登录有观看权限的账号后重试。当前下载为试看内容。",
                            it.get("full_duration") or 0)
            if n >= limit:
                return n
            if kinds and it.get("kind") not in kinds:
                continue
            try:
                p = download_media(it, out, fetcher,
                                   referer=page.get("final_url"),
                                   use_ffmpeg=use_ffmpeg, track=track,
                                   quality=quality, progress=progress,
                                   max_mb=max_mb)
            except FetchCancelled:
                raise
            except MediaError as e:
                log.warning("媒体跳过：%s（%s）", it.get("url"), e)
                continue
            except Exception as e:
                log.warning("媒体下载失败：%s（%s）", it.get("url"), e)
                continue
            if p:
                it["saved"] = str(p)
                n += 1
                log.info("已下载媒体(%d/%d) [%s/%s] → %s", n, limit,
                         it.get("fmt"), track, p.name)
    return n


def download_media(item, dest_dir, fetcher, referer=None, use_ffmpeg="auto",
                   max_mb=2048, track="both", quality="best", progress=None):
    """下载单个媒体项，返回本地文件路径；失败返回 None / 抛 MediaError。

    track: both=完整 / video=只要画面 / audio=只要声音（分轨需要 ffmpeg）
    quality: best / lowest / 清晰度数字
    progress: progress(fraction|None) 进度回调
    """
    url = item["url"]
    controls = {"should_stop": getattr(fetcher, "should_stop", None),
                "pause_event": getattr(fetcher, "pause_event", None)}
    _wait_media_ready(controls["should_stop"], controls["pause_event"], url)
    fmt = (item.get("fmt") or "video").lower()
    if item.get("kind") == "file":
        track = "both"  # 文档/压缩包没有轨道概念，走直链下载
    dest_dir = Path(dest_dir)
    dest_dir.mkdir(parents=True, exist_ok=True)
    stem = hashlib.sha1(url.encode("utf-8")).hexdigest()[:12] + \
        ("" if track == "both" else f"_{track}")
    ff = ffmpeg_path() if use_ffmpeg != "never" else None

    if fmt in ("hls", "dash"):
        if ff:
            dest = dest_dir / f"{stem}{'.m4a' if track == 'audio' else '.mp4'}"
            _ffmpeg_get(ff, url, dest, referer, hls=(fmt == "hls"),
                        video_only=(track == "video"), audio_only=(track == "audio"),
                        progress=progress, **controls)
            return dest
        if fmt == "hls" and track == "both":
            return _hls_download(url, dest_dir / f"{stem}.ts", fetcher, referer,
                                 quality=quality, progress=progress)
        raise MediaError("HLS 分轨/ DASH 流需要安装 ffmpeg 才能下载")

    if fmt == "dash-av":
        # 音视频分离的 DASH（B站 playinfo 等）：按 track 只拉对应轨道
        if not ff:
            raise MediaError("音视频分离的 DASH 需要安装 ffmpeg 才能合成")
        target = _pick_quality(item.get("qualities") or [], quality)
        if target:
            url = target
        audio_url = item.get("audio_url")
        if track == "audio":
            if not audio_url:
                raise MediaError("该流没有独立音轨地址")
            dest = dest_dir / f"{stem}.m4a"
            _ffmpeg_get(ff, audio_url, dest, referer, audio_only=True,
                        progress=progress, **controls)
            return dest
        dest = dest_dir / f"{stem}.mp4"
        _ffmpeg_get(ff, url, dest, referer,
                    audio_url=audio_url if track == "both" else None,
                    video_only=(track == "video"), progress=progress, **controls)
        return dest

    if track == "both":
        ext = _suffix(url)
        if not ext:
            import mimetypes
            ext = mimetypes.guess_extension(item.get("ct") or "") or \
                (".mp4" if fmt == "video" else ".bin")
        dest = dest_dir / f"{stem}{ext}"
        if fetcher.download_to(url, dest, max_mb=max_mb, referer=referer,
                               progress=progress):
            return dest
        return None
    # 直链分轨：ffmpeg 过滤流
    if not ff:
        raise MediaError("单独下载画面/音轨需要安装 ffmpeg")
    if track == "audio":
        dest = dest_dir / f"{stem}.m4a"
        _ffmpeg_get(ff, url, dest, referer, audio_only=True, progress=progress, **controls)
        return dest
    dest = dest_dir / f"{stem}.mp4"
    _ffmpeg_get(ff, url, dest, referer, video_only=True, progress=progress, **controls)
    return dest


def _ffmpeg_get(ff, url, dest, referer, hls=False, audio_url=None,
                video_only=False, audio_only=False, progress=None,
                should_stop=None, pause_event=None, timeout=7200):
    dest = Path(dest)
    temporary = dest.with_name(dest.stem + ".part" + dest.suffix)
    def input_opts(u):
        opts = ["-user_agent", DEFAULT_UA]
        if referer:
            opts += ["-referer", referer]
        return opts + ["-i", u]

    def build(reencode_audio=False):
        cmd = [ff, "-y", "-nostdin", "-loglevel", "error",
               "-progress", "pipe:1", "-nostats"]
        cmd += input_opts(url)
        if audio_url:
            cmd += input_opts(audio_url)
        if reencode_audio:
            cmd += ["-vn", "-c:a", "aac", "-b:a", "192k"]
        else:
            cmd += ["-c", "copy"]
            if hls:
                cmd += ["-bsf:a", "aac_adtstoasc"]
            if audio_url:
                cmd += ["-movflags", "+faststart"]
            if video_only:
                cmd += ["-an"]
            if audio_only:
                cmd += ["-vn"]
        cmd += [str(temporary)]
        return cmd

    mode = "音轨" if audio_only else ("画面" if video_only else
                                      ("音轨合成" if audio_url else "完整"))
    log.info("ffmpeg 下载中[%s]：%s", mode, url)
    stderr_tail = ""
    try:
        for reencode in (False, True):
            _wait_media_ready(should_stop, pause_event, url)
            try:
                with _FFMPEG_LOCK:
                    if _FFMPEG_SHUTDOWN.is_set():
                        raise FetchCancelled(url, reason="应用正在退出")
                    proc = subprocess.Popen(build(reencode), stdout=subprocess.PIPE,
                                            stderr=subprocess.PIPE, text=True, errors="replace",
                                            creationflags=subprocess.CREATE_NO_WINDOW if os.name == "nt" else 0)
                    _FFMPEG_PROCESSES.add(proc)
            except FetchCancelled:
                raise
            except Exception as e:
                raise MediaError(f"ffmpeg 启动失败：{e}") from e
            deadline = time.monotonic() + timeout
            try:
                while True:
                    if _FFMPEG_SHUTDOWN.is_set() or (should_stop and should_stop()):
                        raise FetchCancelled(url, reason="已停止媒体下载")
                    remaining = deadline - time.monotonic()
                    if remaining <= 0:
                        raise MediaError(f"ffmpeg 超时（{timeout:g} 秒上限）")
                    try:
                        _stdout, err = proc.communicate(timeout=min(0.2, remaining))
                        break
                    except subprocess.TimeoutExpired:
                        if progress:
                            try:
                                progress(None)
                            except Exception:
                                pass
                if should_stop and should_stop():
                    raise FetchCancelled(url, reason="已停止媒体下载")
            finally:
                try:
                    _terminate_ffmpeg(proc)
                    # communicate 同时排空两条管道，避免错误输出填满后死锁。
                    proc.communicate(timeout=2)
                finally:
                    for stream in (proc.stdout, proc.stderr):
                        if stream is not None:
                            stream.close()
                    with _FFMPEG_LOCK:
                        _FFMPEG_PROCESSES.discard(proc)
            if proc.returncode == 0 and temporary.exists() and temporary.stat().st_size > 0:
                temporary.replace(dest)
                if progress:
                    try:
                        progress(1.0)
                    except Exception:
                        pass
                return
            stderr_tail = (err or "")[-300:]
            # 仅音频提取在复制失败时再尝试 AAC 编码。
            if not (audio_only and not reencode):
                break
        raise MediaError(f"ffmpeg 失败：{stderr_tail}")
    finally:
        try:
            temporary.unlink(missing_ok=True)
        except OSError:
            pass


def _pick_variant(variants, quality="best"):
    """variants: [(bandwidth, uri)] 按带宽降序。quality: best/lowest/数字(kbps 预算)。"""
    if quality == "lowest":
        return variants[-1][1]
    if quality not in (None, "best", ""):
        try:
            want = int(quality) * 1000
            under = [v for v in variants if v[0] <= want]
            if under:
                return under[0][1]  # 列表已降序，取不超预算里最大的
            return variants[-1][1]
        except ValueError:
            pass
    return variants[0][1]


def _parse_m3u8_text(text, base):
    """master 播放列表返回 ([(bandwidth, uri)], None, False)；媒体列表返回 (segments, init, encrypted)。"""
    if "#EXT-X-STREAM-INF" in text:
        variants = []
        lines = text.splitlines()
        for i, ln in enumerate(lines):
            if not ln.startswith("#EXT-X-STREAM-INF"):
                continue
            m = re.search(r"BANDWIDTH=(\d+)", ln)
            bw = int(m.group(1)) if m else 0
            for nxt in lines[i + 1:i + 3]:
                nxt = nxt.strip()
                if nxt and not nxt.startswith("#"):
                    variants.append((bw, urljoin(base, nxt)))
                    break
        variants.sort(key=lambda v: -v[0])
        return variants, None, False
    init, segs, encrypted = None, [], False
    for ln in text.splitlines():
        ln = ln.strip()
        if ln.startswith("#EXT-X-KEY"):
            if "METHOD=NONE" not in ln and re.search(r"METHOD=AES-128", ln, re.I):
                encrypted = True
        elif ln.startswith("#EXT-X-MAP"):
            mm = re.search(r'URI="([^"]+)"', ln)
            if mm:
                init = urljoin(base, mm.group(1))
        elif ln and not ln.startswith("#"):
            segs.append(urljoin(base, ln))
    return segs, init, encrypted


def _hls_download(url, dest, fetcher, referer, max_segments=2000,
                  quality="best", progress=None):
    """纯 Python HLS：并发下载分片按序合成 .ts（不支持 AES-128 加密流）。"""
    fr = fetcher.fetch(url, referer=referer)
    if "#EXTM3U" not in fr.text:
        raise MediaError("不是有效的 m3u8 播放列表")
    parsed, init, encrypted = _parse_m3u8_text(fr.text, url)
    if isinstance(parsed, list) and parsed and isinstance(parsed[0], tuple):
        # master：按 quality 选变体后递归
        return _hls_download(_pick_variant(parsed, quality), dest, fetcher,
                             referer, max_segments, quality=quality,
                             progress=progress)
    if encrypted:
        raise MediaError("HLS 流已加密(AES-128)：请安装 ffmpeg 后重试（自动转 mp4）")
    if not parsed:
        raise MediaError("m3u8 里没有分片")
    if len(parsed) > max_segments:
        raise MediaError(f"分片过多({len(parsed)} > {max_segments})")

    workers = 4
    fs = []
    for _ in range(workers):
        f = fetcher.clone()
        f.delay = 0
        fs.append(f)

    def get(iu):
        i, u = iu
        return i, fs[i % workers].fetch(u, referer=referer).content

    parts = []
    if init:
        parts.append((-1, fs[0].fetch(init, referer=referer).content))  # init 分片排最前
    jobs = list(enumerate(parsed))
    done_n = 0
    with ThreadPoolExecutor(max_workers=workers) as ex:
        for i, data in sorted(ex.map(get, jobs)):
            parts.append((i, data))
            done_n += 1
            if progress:
                try:
                    progress(done_n / len(parsed))
                except Exception:
                    pass
            if done_n % 50 == 0:
                log.info("HLS 分片 {}/{}…".format(done_n, len(parsed)))
    parts.sort()
    dest.write_bytes(b"".join(d for _, d in parts))
    log.info("HLS 合成完成：%s（%d 分片，%.1f MB）",
             dest.name, len(parsed), dest.stat().st_size / 1048576)
    return dest
