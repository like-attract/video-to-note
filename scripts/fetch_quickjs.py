"""下载内置 QuickJS-ng（qjs.exe）到 bin/，供打包时打进 exe 解决 YouTube JS 挑战。

仓库不带二进制文件（与 models/ 下句向量模型同理）；构建前跑一次，`build_exe.ps1` 会把
`bin/qjs.exe` 收进包。普通用户机器上没有 Node.js / Deno 时，登录 YouTube 后 yt-dlp
会切到依赖 JS 运行时的 tv_downgraded / web 客户端，内置约 1.8MB 的 QuickJS-ng 能保证
开箱即用。

用法：python scripts/fetch_quickjs.py [--check]
  --check  只检查 bin/qjs.exe 是否已就位且校验通过，不下载（缺失时退出码 1）
"""

from __future__ import annotations

import argparse
import hashlib
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
USER_AGENT = "VideoToNo-build"

QUICKJS_VERSION = "v0.18.0"
QUICKJS_URL = (
    f"https://github.com/quickjs-ng/quickjs/releases/download/"
    f"{QUICKJS_VERSION}/qjs-windows-x86_64.exe"
)
QUICKJS_SHA256 = "ff03398d74ea6e6bd3a8e58058f7003225abcac229d7d57775b7aaae812a49c7"
TARGET_REL = Path("bin") / "qjs.exe"


def _force_utf8_stdio() -> None:
    """Windows 控制台 / GitHub runner 可能是 cp1252，统一改成 UTF-8 输出。"""
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def _file_sha256(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as handle:
        while True:
            chunk = handle.read(1 << 20)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


def quickjs_ready(root: Path = ROOT) -> bool:
    target = root / TARGET_REL
    if not target.is_file() or target.stat().st_size == 0:
        return False
    return _file_sha256(target) == QUICKJS_SHA256


def ensure_quickjs(root: Path = ROOT) -> Path:
    target = root / TARGET_REL
    if quickjs_ready(root):
        return target
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(QUICKJS_URL, headers={"User-Agent": USER_AGENT})
    with urllib.request.urlopen(request, timeout=60) as response:
        expected = int(response.headers.get("Content-Length") or 0)
        done = 0
        with part.open("wb") as handle:
            while True:
                chunk = response.read(1 << 20)
                if not chunk:
                    break
                handle.write(chunk)
                done += len(chunk)
        if expected and done != expected:
            part.unlink(missing_ok=True)
            raise RuntimeError(f"体积不符：期望 {expected} 字节，实际 {done} 字节")
    actual_sha = _file_sha256(part)
    if actual_sha != QUICKJS_SHA256:
        part.unlink(missing_ok=True)
        raise RuntimeError(
            f"SHA256 校验失败：期望 {QUICKJS_SHA256}，实际 {actual_sha}"
        )
    part.replace(target)
    print(f"[quickjs] 已下载 QuickJS-ng {QUICKJS_VERSION} -> {target}", flush=True)
    return target


def main() -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查，不下载")
    args = parser.parse_args()

    target = ROOT / TARGET_REL
    if args.check:
        ok = quickjs_ready(ROOT)
        print(f"[quickjs] {'就位' if ok else '缺失或校验不通过'}：{target}")
        return 0 if ok else 1
    try:
        dest = ensure_quickjs(ROOT)
    except Exception as exc:
        print(f"[quickjs] 下载内置 QuickJS-ng 失败：{exc}", file=sys.stderr)
        return 1
    print(f"[quickjs] 内置 JS 运行时已就位：{dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
