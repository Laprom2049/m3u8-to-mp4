# -*- coding: utf-8 -*-
"""把 ffmpeg.exe 取到 bin/ 目录。

为什么不直接下载 ffmpeg 官方包：
    gyan.dev / github release 在国内常常只有几 KB/s，一个 100 MB 的包要等到天亮。
    PyPI 上的 imageio-ffmpeg 轮子里面就打包了完整版 ffmpeg，走镜像通常 2 MB/s 以上。

用法：
    python 获取ffmpeg.py            # 自动选镜像
    python 获取ffmpeg.py --force    # 已存在也重新下载
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import zipfile

MIRRORS = [
    ("清华 TUNA", "https://pypi.tuna.tsinghua.edu.cn/simple"),
    ("阿里云", "https://mirrors.aliyun.com/pypi/simple/"),
    ("腾讯云", "https://mirrors.cloud.tencent.com/pypi/simple"),
    ("PyPI 官方", "https://pypi.org/simple"),
]

PKG = "imageio-ffmpeg"


def human(n: float) -> str:
    for unit in ("B", "KB", "MB", "GB"):
        if n < 1024 or unit == "GB":
            return f"{n:.0f} {unit}" if unit == "B" else f"{n:.1f} {unit}"
        n /= 1024.0
    return f"{n:.1f} GB"


def fetch_wheel(tmpdir: str) -> str | None:
    """用 pip 把轮子下载到 tmpdir，返回轮子路径。"""
    for name, url in MIRRORS:
        print(f"  尝试 {name} …", flush=True)
        cmd = [sys.executable, "-m", "pip", "download", PKG,
               "--only-binary=:all:", "--no-deps", "-d", tmpdir, "-i", url]
        try:
            r = subprocess.run(cmd, capture_output=True, text=True, timeout=600)
        except subprocess.TimeoutExpired:
            print("    超时")
            continue
        if r.returncode != 0:
            tail = (r.stderr or "").strip().splitlines()
            print("    失败：" + (tail[-1] if tail else "未知错误"))
            continue
        wheels = [os.path.join(tmpdir, f) for f in os.listdir(tmpdir)
                  if f.lower().endswith(".whl")]
        if wheels:
            wheels.sort(key=os.path.getsize, reverse=True)
            return wheels[0]
    return None


def extract(wheel: str, dest: str) -> bool:
    """从轮子里解出 ffmpeg 可执行文件。"""
    with zipfile.ZipFile(wheel) as z:
        members = [n for n in z.namelist()
                   if "/binaries/ffmpeg" in n.replace("\\", "/")]
        if not members:
            print("  轮子里没有找到 ffmpeg 可执行文件")
            return False
        src = members[0]
        with z.open(src) as fi, open(dest, "wb") as fo:
            shutil.copyfileobj(fi, fo, 1 << 20)
    return True


def main(argv=None) -> int:
    argv = argv if argv is not None else sys.argv[1:]
    force = "--force" in argv or "-f" in argv

    here = os.path.dirname(os.path.abspath(__file__))
    bin_dir = os.path.join(here, "bin")
    os.makedirs(bin_dir, exist_ok=True)
    exe_name = "ffmpeg.exe" if os.name == "nt" else "ffmpeg"
    dest = os.path.join(bin_dir, exe_name)

    if os.path.isfile(dest) and not force:
        size = human(os.path.getsize(dest))
        print(f"已存在：{dest}（{size}）")
        print("要重新下载请加 --force")
        return 0

    if shutil.which("pip") is None:
        print("找不到 pip，请先确认 Python 环境正常。")
        return 2

    print(f"下载 {PKG}（内含完整版 ffmpeg）…")
    tmpdir = tempfile.mkdtemp(prefix="ffmpeg_dl_")
    try:
        wheel = fetch_wheel(tmpdir)
        if not wheel:
            print("\n所有镜像都失败了。可以手动下载 ffmpeg 后放到 bin\\ 目录：")
            print("  https://www.gyan.dev/ffmpeg/builds/")
            print("  https://github.com/BtbN/FFmpeg-Builds/releases")
            return 1
        print(f"  已下载 {os.path.basename(wheel)}（{human(os.path.getsize(wheel))}）")
        print("  解出 ffmpeg …", flush=True)
        if not extract(wheel, dest):
            return 1
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)

    try:
        os.chmod(dest, 0o755)
    except OSError:
        pass

    print(f"\n完成：{dest}（{human(os.path.getsize(dest))}）")
    try:
        out = subprocess.run([dest, "-version"], capture_output=True,
                             timeout=30)
        first = out.stdout.decode("utf-8", "replace").splitlines()[0]
        print("版本：" + " ".join(first.split()[:4]))
    except Exception:
        pass
    print("\n现在可以双击 启动.bat 了。")
    return 0


if __name__ == "__main__":
    sys.exit(main())
