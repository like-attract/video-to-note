"""下载内置句向量模型（bge-small-zh-v1.5 int8）到 models/，供打包时打进 exe。

仓库不带这 24MB 模型（与 release-assets 里的模型 zip 一个道理）；构建前跑一次，
`build_exe.ps1` 会把 `models/bge-small-zh-v1.5` 连同 onnxruntime / tokenizers 收进包。

模型缺失时 `backend.semantic.available()` 返回 False，对齐会**静默退回字面相似度**——
界面上却还写着「轻量 · bge-small（内置）」。所以打包脚本里这一步失败必须直接报错，
不要发出一个「说有内置模型、实际没有」的包。

用法：python scripts/fetch_embedding_model.py [--check]
  --check  只检查模型是否已就位，不下载（缺失时退出码 1）
"""

from __future__ import annotations

import argparse
import sys
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from backend import semantic  # noqa: E402

MODEL_ID = "light"
USER_AGENT = "VideoToNo-build"


def _remote_urls(repo: str, name: str) -> list[str]:
    return [f"{base}/{repo}/resolve/main/{name}" for base in semantic.DOWNLOAD_MIRRORS]


def _download(url: str, target: Path) -> None:
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    request = urllib.request.Request(url, headers={"User-Agent": USER_AGENT})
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
    part.replace(target)


def _force_utf8_stdio() -> None:
    """Windows 控制台/CI 捕获时 stdout 可能是 cp1252，打印中文会抛 UnicodeEncodeError。

    GitHub Actions 的 Windows runner 上就踩过：成功下载后的进度 print 抛出编码错，
    又被外层 except 当成「镜像不通」，两个镜像试完报下载失败。统一改成 UTF-8 输出，
    真的编码不了就替换成 ?，绝不让日志打印把构建弄挂。
    """
    for stream in (sys.stdout, sys.stderr):
        try:
            stream.reconfigure(encoding="utf-8", errors="replace")
        except Exception:
            pass


def ensure_model(target_root: Path) -> Path:
    model = semantic.spec(MODEL_ID)
    dest = target_root / model.dirname
    for name in model.files:
        target = dest / name
        if target.is_file() and target.stat().st_size > 0:
            continue
        errors: list[str] = []
        for url in _remote_urls(model.repo, name):
            try:
                _download(url, target)
            except Exception as exc:  # 镜像不通就换下一个（只包下载本身，打印不能进这里）
                errors.append(f"{url}: {exc}")
                continue
            print(f"[embedding] 已下载 {name} -> {target}", flush=True)
            break
        else:
            raise RuntimeError(f"下载 {name} 失败：\n  " + "\n  ".join(errors))
    return dest


def model_ready(target_root: Path) -> bool:
    model = semantic.spec(MODEL_ID)
    dest = target_root / model.dirname
    if not all((dest / name).is_file() for name in model.files):
        return False
    return any(
        (dest / rel).is_file()
        for rel in (semantic.MODEL_FILENAME, f"onnx/{semantic.MODEL_FILENAME}")
    )


def main() -> int:
    _force_utf8_stdio()
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--check", action="store_true", help="只检查，不下载")
    args = parser.parse_args()

    target_root = ROOT / "models"
    if args.check:
        ok = model_ready(target_root)
        print(f"[embedding] {'就位' if ok else '缺失'}：{target_root}")
        return 0 if ok else 1
    try:
        dest = ensure_model(target_root)
    except Exception as exc:
        print(f"[embedding] 下载内置句向量模型失败：{exc}", file=sys.stderr)
        return 1
    print(f"[embedding] 内置模型已就位：{dest}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
