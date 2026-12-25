"""把便携版 VideoToNo.exe 打包为 VideoToNo-<版本>-windows-x64.zip 并输出 SHA-256。

独立成脚本供 scripts/build_exe.ps1 调用：规避 Windows PowerShell 5.1 通过
`python -c` 传多行双引号脚本时的参数剥离差异，同时便于直接复验。
"""
from __future__ import annotations

import hashlib
import sys
import zipfile
from pathlib import Path

ARCNAME = "VideoToNo.exe"


def pack_release_zip(exe_path: Path, zip_path: Path) -> str:
    if not exe_path.is_file():
        raise FileNotFoundError(f"找不到可执行文件：{exe_path}")
    with open(exe_path, "rb") as handle:
        if handle.read(2) != b"MZ":
            raise ValueError(f"不是有效的 Windows 可执行文件：{exe_path}")

    zip_path.parent.mkdir(parents=True, exist_ok=True)
    tmp_path = zip_path.with_suffix(".zip.tmp")
    try:
        with zipfile.ZipFile(tmp_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            zf.write(exe_path, arcname=ARCNAME)
        with zipfile.ZipFile(tmp_path, "r") as zf:
            names = zf.namelist()
            if names != [ARCNAME]:
                raise RuntimeError(f"zip 内容异常：{names}")
        tmp_path.replace(zip_path)
    except Exception:
        tmp_path.unlink(missing_ok=True)
        raise

    digest = hashlib.sha256()
    with open(zip_path, "rb") as handle:
        while True:
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest()


def main(argv: list[str] | None = None) -> int:
    args = sys.argv[1:] if argv is None else argv
    if len(args) != 2:
        print("用法：python scripts/pack_release_zip.py <exe_path> <zip_path>", file=sys.stderr)
        return 2
    sha256 = pack_release_zip(Path(args[0]), Path(args[1]))
    print(sha256)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
