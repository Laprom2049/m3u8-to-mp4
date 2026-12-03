# -*- coding: utf-8 -*-
"""HLS(.m3u8) → MP4 核心逻辑。

只做三件事：
1. 在输入（m3u8 文件 / 迅雷下载出来的目录 / http 地址）里找到真正的 media playlist；
2. 按播放列表原始顺序生成 concat 清单，交给 ffmpeg 无损封装（不重编码）；
3. 解析进度、探测成品，返回结构化结果。

不依赖 ffprobe（用 `ffmpeg -i` 的 stderr 解析流信息）。
"""

from __future__ import annotations

import collections
import os
import re
import shutil
import subprocess
import tempfile
import threading
import time
import urllib.parse
import urllib.request
from dataclasses import dataclass, field

WIN = os.name == "nt"
CREATE_NO_WINDOW = 0x08000000 if WIN else 0

VIDEO_EXT_OK = (".mp4",)


# ---------------------------------------------------------------- 基础工具

def is_url(s: str) -> bool:
    return s.lower().startswith(("http://", "https://"))


def _read_text(src: str, timeout: int = 30) -> str:
    if is_url(src):
        req = urllib.request.Request(src, headers={"User-Agent": "Mozilla/5.0"})
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw = r.read()
    else:
        with open(src, "rb") as f:
            raw = f.read()
    for enc in ("utf-8-sig", "utf-8", "gb18030"):
        try:
            return raw.decode(enc)
        except UnicodeDecodeError:
            continue
    return raw.decode("utf-8", "replace")


def _join(src: str, uri: str) -> str:
    """把播放列表里的相对 URI 解析成绝对路径 / 绝对 URL。"""
    if is_url(uri):
        return uri
    if is_url(src):
        return urllib.parse.urljoin(src, uri)
    base = os.path.dirname(os.path.abspath(src))
    rel = uri.replace("/", os.sep)
    return os.path.normpath(os.path.join(base, rel))


def _attrs(line: str) -> dict:
    out = {}
    for m in re.finditer(r'([A-Za-z0-9-]+)=("[^"]*"|[^,]*)', line):
        k, v = m.group(1), m.group(2)
        if len(v) >= 2 and v.startswith('"') and v.endswith('"'):
            v = v[1:-1]
        out[k] = v
    return out


def human_size(n: float) -> str:
    if n is None or n <= 0:
        return "—"
    for unit in ("B", "KB", "MB", "GB", "TB"):
        if n < 1024 or unit == "TB":
            return f"{n:.1f} {unit}" if unit != "B" else f"{int(n)} B"
        n /= 1024.0
    return f"{n:.1f} TB"


def human_duration(sec: float | None) -> str:
    if not sec or sec <= 0:
        return "—"
    sec = int(round(sec))
    h, rem = divmod(sec, 3600)
    m, s = divmod(rem, 60)
    if h:
        return f"{h}:{m:02d}:{s:02d}"
    return f"{m}:{s:02d}"


# ---------------------------------------------------------------- 数据结构

@dataclass
class Segment:
    uri: str            # 已解析：本地绝对路径 或 http URL
    duration: float
    byte_range: str | None = None
    discontinuity: bool = False


@dataclass
class Analysis:
    entry: str                      # 用户给的入口（文件/目录/URL）
    playlist: str = ""              # 最终使用的 media playlist
    kind: str = "local"             # local | remote
    segments: list = field(default_factory=list)
    total_duration: float = 0.0
    encrypted: str | None = None    # 加密方式；None 表示未加密
    map_uri: str | None = None      # fMP4 的 init segment
    ended: bool = True
    missing: list = field(default_factory=list)
    total_size: int = 0
    video: str = ""
    audio: str = ""
    width: int = 0
    height: int = 0
    fps: float = 0.0
    notes: list = field(default_factory=list)
    variants: list = field(default_factory=list)

    @property
    def ok(self) -> bool:
        return bool(self.segments) and not self.missing

    def summary(self) -> str:
        return (f"{len(self.segments)} 段 / {human_duration(self.total_duration)} / "
                f"{human_size(self.total_size)}")


# ---------------------------------------------------------------- 解析

def _parse_variants(text: str) -> list:
    variants, lines = [], text.splitlines()
    for i, raw in enumerate(lines):
        ln = raw.strip()
        if not ln.startswith("#EXT-X-STREAM-INF"):
            continue
        a = _attrs(ln)
        try:
            bw = int(a.get("BANDWIDTH") or 0)
        except ValueError:
            bw = 0
        for j in range(i + 1, len(lines)):
            u = lines[j].strip()
            if not u or u.startswith("#"):
                continue
            variants.append({"bandwidth": bw,
                             "resolution": a.get("RESOLUTION", ""),
                             "uri": u})
            break
    return variants


def _parse_media(text: str):
    segs = []
    key_method = None
    map_uri = None
    pending_dur = None
    pending_range = None
    disc = False
    last_dur = 0.0
    for raw in text.splitlines():
        ln = raw.strip()
        if not ln:
            continue
        if ln.startswith("#EXTINF:"):
            m = re.match(r"#EXTINF:\s*([0-9.]+)", ln)
            pending_dur = float(m.group(1)) if m else last_dur
            if pending_dur <= 0:
                pending_dur = last_dur
            last_dur = pending_dur
        elif ln.startswith("#EXT-X-BYTERANGE:"):
            pending_range = ln.split(":", 1)[1].strip()
        elif ln.startswith("#EXT-X-DISCONTINUITY"):
            disc = True
        elif ln.startswith("#EXT-X-KEY:"):
            a = _attrs(ln)
            m = (a.get("METHOD") or "").upper()
            if m in ("", "NONE"):
                key_method = None
            else:
                key_method = m
        elif ln.startswith("#EXT-X-MAP:"):
            map_uri = _attrs(ln).get("URI")
        elif ln.startswith("#"):
            continue
        else:
            segs.append(Segment(uri=ln,
                                duration=pending_dur if pending_dur is not None else last_dur,
                                byte_range=pending_range,
                                discontinuity=disc))
            pending_dur = None
            pending_range = None
            disc = False
    return segs, key_method, map_uri


def find_playlist(path: str) -> str:
    """把用户输入（m3u8 文件 / 目录 / URL）归一成入口 m3u8。"""
    if is_url(path):
        return path
    p = os.path.abspath(path)
    if os.path.isfile(p):
        return p
    if not os.path.isdir(p):
        raise FileNotFoundError(f"路径不存在：{path}")

    base = os.path.basename(p.rstrip("\\/"))
    stem = re.sub(r"\.m3u8$", "", base, flags=re.I)

    # 优先级：迅雷的 index.m3u8 > 与目录同名的 m3u8 > 常见命名 > 目录内任意 m3u8
    candidates = ["index.m3u8", f"{stem}.m3u8", "playlist.m3u8", "master.m3u8", "prog_index.m3u8"]
    for name in candidates:
        cand = os.path.join(p, name)
        if os.path.isfile(cand):
            return cand

    loose = []
    for name in sorted(os.listdir(p)):
        full = os.path.join(p, name)
        if os.path.isfile(full) and name.lower().endswith(".m3u8"):
            loose.append(full)
    if loose:
        # 主播放列表通常更小，优先当入口（解析时会自动跳转到真正的 media playlist）
        loose.sort(key=lambda x: os.path.getsize(x))
        return loose[0]
    raise FileNotFoundError(f"目录里没有找到 .m3u8 播放列表：{p}")


def analyze(entry: str, ffmpeg: str | None = None, probe: bool = True,
            log=None) -> Analysis:
    """完整解析入口，得到分段清单与元信息。"""
    a = Analysis(entry=entry)
    src = find_playlist(entry)
    a.playlist = src
    a.kind = "remote" if is_url(src) else "local"

    # 主播放列表（多码率）→ 选最高码率，最多跳 4 层
    text = ""
    for _ in range(4):
        text = _read_text(src)
        if "#EXT-X-STREAM-INF" not in text:
            break
        variants = _parse_variants(text)
        if not variants:
            break
        a.variants = variants
        best = max(variants, key=lambda v: v["bandwidth"])
        src = _join(src, best["uri"])
        a.playlist = src
        a.kind = "remote" if is_url(src) else "local"
        a.notes.append((f"多码率播放列表，已选最高档 "
                        f"{best['bandwidth'] // 1000} kbps {best['resolution']}").strip())

    segs, key_method, map_uri = _parse_media(text)
    if not segs:
        raise ValueError("播放列表里没有解析到任何分片，可能不是 HLS 媒体列表。")

    a.encrypted = key_method
    a.map_uri = _join(src, map_uri) if map_uri else None
    a.ended = "#EXT-X-ENDLIST" in text

    total = 0.0
    missing, size = [], 0
    for s in segs:
        s.uri = _join(src, s.uri)
        total += s.duration
        if a.kind == "local":
            if os.path.isfile(s.uri):
                try:
                    size += os.path.getsize(s.uri)
                except OSError:
                    pass
            else:
                missing.append(s.uri)
    a.segments = segs
    a.total_duration = total
    a.total_size = size
    a.missing = missing

    if a.encrypted and a.kind == "local":
        a.notes.append(f"检测到 {a.encrypted} 加密；ffmpeg 直接拼接可能失败。")
    if any(s.byte_range for s in segs):
        a.notes.append("播放列表使用 BYTERANGE 写法，本地拼接可能不准。")
    if not a.ended:
        a.notes.append("播放列表没有 ENDLIST（可能是直播流），成品可能不完整。")

    if probe and ffmpeg and a.kind == "local" and segs:
        first = segs[0].uri
        info = probe_streams(ffmpeg, first)
        a.video = info.get("video", "")
        a.audio = info.get("audio", "")
        a.width = info.get("width", 0)
        a.height = info.get("height", 0)
        a.fps = info.get("fps", 0.0)
    elif probe and ffmpeg and a.kind == "remote":
        a.notes.append("远程地址：转换时需要联网拉流。")
    return a


# ---------------------------------------------------------------- 探测

_DUR_RE = re.compile(r"Duration:\s*(\d+):(\d+):(\d+(?:\.\d+)?)")
_VID_RE = re.compile(r"Stream #\S+.*?Video:\s*([A-Za-z0-9_]+).*?(?<![\d])(\d{2,5})x(\d{2,5})")
_FPS_RE = re.compile(r"(\d+(?:\.\d+)?)\s*fps")
_AUD_RE = re.compile(r"Stream #\S+.*?Audio:\s*([A-Za-z0-9_]+)")


def probe_streams(ffmpeg: str, path: str) -> dict:
    """用 `ffmpeg -i` 的 stderr 取时长与流信息（不需要 ffprobe）。"""
    info = {}
    try:
        r = subprocess.run([ffmpeg, "-hide_banner", "-i", path],
                           capture_output=True, timeout=60,
                           creationflags=CREATE_NO_WINDOW)
        text = (r.stderr or b"").decode("utf-8", "replace")
    except Exception:
        return info
    m = _DUR_RE.search(text)
    if m:
        h, mi, s = m.groups()
        info["duration"] = int(h) * 3600 + int(mi) * 60 + float(s)
    m = _VID_RE.search(text)
    if m:
        info["video"] = m.group(1)
        info["width"] = int(m.group(2))
        info["height"] = int(m.group(3))
        fm = _FPS_RE.search(text)
        if fm:
            info["fps"] = float(fm.group(1))
    m = _AUD_RE.search(text)
    if m:
        info["audio"] = m.group(1)
    return info


# ---------------------------------------------------------------- 输出命名

_BAD_CHARS = re.compile(r'[<>:"/\\|?*\x00-\x1f]')


def safe_name(name: str) -> str:
    name = _BAD_CHARS.sub("_", name).strip()
    name = name.rstrip(". ")
    return name or "output"


def default_output(entry: str) -> str:
    """默认输出：放在输入旁边的同名 .mp4。

    迅雷把下载包存成 `片名.m3u8/` 目录 → 输出 `片名.mp4`，与目录同级。
    """
    if is_url(entry):
        tail = urllib.parse.urlparse(entry).path.rstrip("/").split("/")[-1]
        stem = re.sub(r"\.m3u8$", "", tail, flags=re.I) or "output"
        return os.path.join(os.getcwd(), safe_name(stem) + ".mp4")

    p = os.path.abspath(entry)
    if os.path.isdir(p):
        base = os.path.basename(p.rstrip("\\/"))
        stem = re.sub(r"\.m3u8$", "", base, flags=re.I)
        parent = os.path.dirname(p.rstrip("\\/"))
        return os.path.join(parent, safe_name(stem) + ".mp4")
    stem = os.path.splitext(os.path.basename(p))[0]
    return os.path.join(os.path.dirname(p), safe_name(stem) + ".mp4")


# ---------------------------------------------------------------- 转换

@dataclass
class Options:
    reencode: bool = False
    faststart: bool = True
    crf: int = 21
    preset: str = "veryfast"


@dataclass
class Result:
    ok: bool
    out_path: str = ""
    size: int = 0
    duration: float = 0.0
    elapsed: float = 0.0
    message: str = ""
    stderr_tail: str = ""
    probed: dict = field(default_factory=dict)


def _write_concat_list(segments, dirpath: str) -> str:
    path = os.path.join(dirpath, "concat.txt")
    with open(path, "w", encoding="utf-8", newline="\n") as f:
        for s in segments:
            p = s.uri.replace("\\", "/")
            p = p.replace("'", "'\\''")          # concat demuxer 的单引号转义
            f.write("file '%s'\n" % p)
    return path


def _byte_concat(segments, dest: str, on_tick=None, cancel=None) -> int:
    """把分片按字节首尾相接。

    TS 流本身允许直接拼接，这样得到的时间轴与播放列表完全一致；
    用 concat demuxer 反而会按每段的流时长累加，上千段能多出好几分钟空隙。
    """
    n = len(segments)
    written = 0
    chunk = 1 << 20
    with open(dest, "wb") as out:
        for i, s in enumerate(segments):
            if cancel is not None and cancel.is_set():
                raise InterruptedError("cancelled")
            with open(s.uri, "rb") as f:
                while True:
                    buf = f.read(chunk)
                    if not buf:
                        break
                    out.write(buf)
                    written += len(buf)
            if on_tick:
                on_tick(i + 1, n, written)
    return written


def build_command(ffmpeg: str, a: Analysis, out_path: str, opts: Options,
                  input_path: str | None, input_fmt: str = "concat") -> list:
    cmd = [ffmpeg, "-hide_banner", "-nostdin", "-y", "-loglevel", "info"]

    if a.kind == "local":
        if input_fmt == "concat":
            cmd += ["-f", "concat", "-safe", "0", "-i", input_path]
        else:
            cmd += ["-i", input_path]
    else:
        cmd += ["-user_agent", "Mozilla/5.0",
                "-allowed_extensions", "ALL",
                "-i", a.playlist]

    if opts.reencode:
        cmd += ["-c:v", "libx264", "-preset", opts.preset, "-crf", str(opts.crf),
                "-pix_fmt", "yuv420p", "-c:a", "aac", "-b:a", "160k"]
    else:
        cmd += ["-c", "copy"]

    cmd += ["-map", "0:v:0?", "-map", "0:a:0?", "-dn", "-sn", "-map_chapters", "-1"]

    # TS 里的 AAC 是 ADTS 封装，进 MP4 需要转 ADTS→ASC；仅 AAC 才加，避免误伤其它编码
    if not opts.reencode and (a.audio or "").lower() == "aac":
        cmd += ["-bsf:a", "aac_adtstoasc"]

    if opts.faststart:
        cmd += ["-movflags", "+faststart"]

    cmd += ["-progress", "pipe:1", "-nostats", out_path]
    return cmd


def convert(ffmpeg: str, a: Analysis, out_path: str,
            opts: Options | None = None,
            on_progress=None, on_log=None, cancel: threading.Event | None = None) -> Result:
    """执行转换。

    on_progress(fraction, seconds_done, total_seconds) —— 全程 0→1
    on_log(line)                                       —— 过程日志
    """
    opts = opts or Options()
    t0 = time.time()
    tmpdir = None
    try:
        out_dir = os.path.dirname(os.path.abspath(out_path))
        if out_dir and not os.path.isdir(out_dir):
            os.makedirs(out_dir, exist_ok=True)

        total = a.total_duration or 0.0
        input_path = None
        input_fmt = "concat"

        if a.kind == "local":
            tmpdir = tempfile.mkdtemp(prefix="m3u8mp4_",
                                      dir=out_dir if os.path.isdir(out_dir) else None)
            if a.map_uri or a.encrypted:
                # fMP4 / 加密流：只能交给 concat demuxer 处理
                input_path = _write_concat_list(a.segments, tmpdir)
            else:
                need = int(a.total_size * 1.02) + (64 << 20)
                try:
                    free = shutil.disk_usage(tmpdir).free
                except Exception:
                    free = need
                if free < need:
                    return Result(False, out_path, 0, 0, time.time() - t0,
                                  f"磁盘空间不足：需要约 {human_size(need)}，"
                                  f"当前可用 {human_size(free)}。")
                merged = os.path.join(tmpdir, "merged.ts")
                if on_log:
                    on_log(f"合并 {len(a.segments)} 个分片（共 {human_size(a.total_size)}）")
                _byte_concat(
                    a.segments, merged,
                    on_tick=(lambda i, n, w: on_progress(0.15 * i / n,
                                                         total * i / n, total))
                    if on_progress else None,
                    cancel=cancel)
                if cancel is not None and cancel.is_set():
                    return Result(False, out_path, 0, 0, time.time() - t0, "已取消。", "")
                input_path = merged
                input_fmt = "plain"
                if on_log:
                    on_log("分片合并完成，开始封装 MP4")

        cmd = build_command(ffmpeg, a, out_path, opts, input_path, input_fmt)
        if on_log:
            on_log("执行：" + " ".join(cmd))

        proc = subprocess.Popen(
            cmd, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            universal_newlines=True, encoding="utf-8", errors="replace",
            bufsize=1, creationflags=CREATE_NO_WINDOW)

        tail = collections.deque(maxlen=120)
        # 分片合并已占掉进度条的前 15%，封装阶段从 15% 走到 100%
        p_base = 0.15 if input_fmt == "plain" else 0.0

        def pump_stderr():
            try:
                for line in proc.stderr:
                    line = line.rstrip("\r\n")
                    if not line:
                        continue
                    tail.append(line)
                    if on_log:
                        on_log(line)
            except Exception:
                pass

        def watch_cancel():
            while proc.poll() is None:
                if cancel is not None and cancel.is_set():
                    try:
                        proc.terminate()
                    except Exception:
                        pass
                    return
                time.sleep(0.2)

        th_err = threading.Thread(target=pump_stderr, daemon=True)
        th_err.start()
        th_cancel = threading.Thread(target=watch_cancel, daemon=True)
        th_cancel.start()

        last_emit = 0.0
        for line in proc.stdout:
            line = line.strip()
            if not line:
                continue
            if line.startswith("out_time_us=") or line.startswith("out_time_ms="):
                try:
                    us = int(line.split("=", 1)[1])
                except ValueError:
                    continue
                if us < 0:
                    continue
                sec = us / 1_000_000.0
                if on_progress and total > 0:
                    now = time.time()
                    if now - last_emit > 0.15:
                        last_emit = now
                        frac = p_base + (1.0 - p_base) * min(1.0, sec / total)
                        on_progress(min(0.999, frac), sec, total)
            elif line.startswith("progress=end"):
                if on_progress and total > 0:
                    on_progress(1.0, total, total)

        rc = proc.wait()
        th_err.join(timeout=2.0)
        elapsed = time.time() - t0

        if cancel is not None and cancel.is_set():
            return Result(False, out_path, 0, 0, elapsed, "已取消。",
                          "\n".join(list(tail)[-8:]))

        if rc != 0:
            msg = "ffmpeg 返回错误。" if not a.encrypted else "ffmpeg 失败（播放列表已加密）。"
            hint = ""
            joined = "\n".join(tail)
            if "Impossible to open" in joined:
                hint = " 有分片文件缺失或路径过长。"
            elif "Invalid data" in joined or "moov atom not found" in joined:
                hint = " 分片可能未下载完整。"
            elif "does not support" in joined or "not supported" in joined:
                hint = " 编码不被 MP4 支持，可勾选「重新编码」再试。"
            return Result(False, out_path, 0, 0, elapsed, msg + hint,
                          "\n".join(list(tail)[-25:]))

        size = os.path.getsize(out_path) if os.path.isfile(out_path) else 0
        probed = probe_streams(ffmpeg, out_path)
        dur = probed.get("duration") or total
        return Result(True, out_path, size, dur, elapsed,
                      "转换完成。", "\n".join(list(tail)[-12:]), probed)

    except InterruptedError:
        return Result(False, out_path, 0, 0, time.time() - t0, "已取消。", "")
    except Exception as e:  # noqa: BLE001
        return Result(False, out_path, 0, 0, time.time() - t0,
                      f"{type(e).__name__}: {e}", "")
    finally:
        if tmpdir:
            try:
                shutil.rmtree(tmpdir, ignore_errors=True)
            except Exception:
                pass


# ---------------------------------------------------------------- ffmpeg 定位

def find_ffmpeg(hint: str | None = None) -> str | None:
    """优先用工具目录里自带的 bin/ffmpeg.exe，其次 PATH。"""
    here = os.path.dirname(os.path.abspath(__file__))
    candidates = []
    if hint:
        candidates.append(hint)
    candidates += [
        os.path.join(here, "bin", "ffmpeg.exe"),
        os.path.join(here, "bin", "ffmpeg"),
    ]
    for c in candidates:
        if c and os.path.isfile(c):
            return c
    import shutil
    return shutil.which("ffmpeg")
