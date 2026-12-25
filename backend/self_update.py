"""应用内自更新引擎（Windows 便携 zip 形态：VideoToNo-X.Y.Z-windows-x64.zip 内含固定名 VideoToNo.exe）。

设计要点：
- 两跳下载：先请求 GitHub `browser_download_url` 拿到 302 后的签名 CDN 地址（GitHub 的
  `download_count` 正常计一次），后续 Range 断点续传优先复用该 CDN 地址，只有 CDN 令牌
  过期（401/403/410）才回源重取，既抗断线又不刷爆 Release 下载统计；
- 强校验：比对 GitHub API 返回的资产 `size` 与 `digest`（SHA-256），安全解压单一
  `VideoToNo.exe`（防 Zip Slip、检查 PE `MZ` 魔数），再把已校验产物落盘到
  `workspace/_updates/`；
- 同卷原子替换：Windows 允许对运行中的 `.exe` 同目录重命名，因此先拷贝新包到目标 exe
  同目录再验证 SHA-256，随后将旧 exe 改名为 `*.old` 并把新 exe 顶到原位；任一步骤失败
  自动回滚，绝不留下残缺 exe。
"""
from __future__ import annotations

import hashlib
import hmac
import json
import os
import shutil
import sys
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
import zipfile
from pathlib import Path
from typing import Any, Callable

from . import update_check

PORTABLE_EXE_NAME = "VideoToNo.exe"
MAX_EXTRACTED_EXE_BYTES = 1024 * 1024 * 1024  # 1 GB 上限，防止异常压缩炸弹
_CHUNK_BYTES = 256 * 1024
_PROGRESS_INTERVAL_SECONDS = 0.35

_TRUSTED_GITHUB_HOSTS = {
    "github.com",
    "api.github.com",
    "objects.githubusercontent.com",
    "release-assets.githubusercontent.com",
}


class UpdateCancelledError(Exception):
    """用户主动取消应用内更新下载。"""


class UpdateApplyBlockedError(RuntimeError):
    """当前状态不允许立刻重启替换（例如存在运行中的视频任务）。"""


def is_trusted_release_url(url: str) -> bool:
    """只接受 GitHub 官方域名的 HTTPS 下载链接。"""
    parsed = urllib.parse.urlparse(str(url or "").strip())
    if parsed.scheme != "https" or not parsed.hostname:
        return False
    host = parsed.hostname.lower()
    if host in _TRUSTED_GITHUB_HOSTS:
        return True
    return host.endswith(".githubusercontent.com") or host.endswith(".github.com")


def _dir_writable(directory: Path) -> bool:
    probe = directory / f".videotono_update_probe_{os.getpid()}"
    try:
        probe.write_text("", encoding="utf-8")
        probe.unlink(missing_ok=True)
        return True
    except OSError:
        try:
            probe.unlink(missing_ok=True)
        except OSError:
            pass
        return False


def update_capability(exe_path: Path | None = None) -> dict[str, Any]:
    """判断当前运行态是否允许应用内自动替换更新。"""
    frozen = bool(getattr(sys, "frozen", False))
    if not frozen and exe_path is None:
        return {
            "supported": False,
            "reason": "源码开发模式请通过 git pull 更新。",
            "exe_path": "",
        }
    if sys.platform != "win32" and exe_path is None:
        return {
            "supported": False,
            "reason": "当前平台不支持应用内替换，请前往 Release 页面手动更新。",
            "exe_path": "",
        }
    if os.environ.get("VIDEOTONOTES_HEADLESS") == "1":
        return {
            "supported": False,
            "reason": "无头后台模式不执行应用内自更新。",
            "exe_path": str(exe_path or sys.executable),
        }
    resolved = (exe_path or Path(sys.executable)).resolve()
    if not resolved.parent.is_dir() or not _dir_writable(resolved.parent):
        return {
            "supported": False,
            "reason": "程序所在目录不可写，请前往 Release 页面手动下载覆盖。",
            "exe_path": str(resolved),
        }
    return {
        "supported": True,
        "reason": "",
        "exe_path": str(resolved),
    }


def sha256_file(path: Path, cancel_event: threading.Event | None = None) -> str:
    digest = hashlib.sha256()
    with open(path, "rb") as handle:
        while True:
            if cancel_event is not None and cancel_event.is_set():
                raise UpdateCancelledError("下载已取消")
            chunk = handle.read(1024 * 1024)
            if not chunk:
                break
            digest.update(chunk)
    return digest.hexdigest().lower()


class _CaptureRedirectHandler(urllib.request.HTTPRedirectHandler):
    """拦截 30x 跳转，不自动跟随，把签名后的 CDN 地址交给续传循环复用。"""

    def redirect_request(self, req, fp, code, msg, headers, newurl):  # noqa: ANN001
        return None


def _resolve_cdn_url(
    url: str,
    headers: dict[str, str],
    timeout: float,
) -> tuple[str, bool]:
    """向 GitHub 资产链接请求一次跳转地址。

    返回 ``(download_url, redirected)``：
    - 若收到 30x，返回 Location 中的临时 CDN 链接（GitHub `download_count` 此时已正常 +1）；
    - 若目标直接回 200（例如本地测试桩），关闭响应并返回原 URL。
    """
    opener = urllib.request.build_opener(_CaptureRedirectHandler())
    request = urllib.request.Request(url, headers=headers)
    try:
        with opener.open(request, timeout=timeout):
            return url, False
    except urllib.error.HTTPError as exc:
        location = exc.headers.get("Location") if exc.headers else None
        try:
            exc.close()
        except Exception:
            pass
        if exc.code in (301, 302, 303, 307, 308) and location:
            resolved = urllib.parse.urljoin(url, location)
            return resolved, True
        raise


def download_release_asset(
    url: str,
    target: Path,
    *,
    expected_size: int = 0,
    headers: dict[str, str] | None = None,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[int, int, float], None] | None = None,
    max_attempts: int = 6,
    max_resolves: int = 2,
    timeout: float = 90.0,
) -> Path:
    """下载 Release 压缩包到 target（断点续传复用签名 CDN URL，不刷高 GitHub 下载统计）。"""
    target.parent.mkdir(parents=True, exist_ok=True)
    part = target.with_suffix(target.suffix + ".part")
    base_headers = dict(headers or {})
    base_headers.setdefault("Accept", "application/octet-stream")

    cdn_url: str | None = None
    was_redirected = False
    resolves = 0
    last_error: Exception | None = None

    for attempt in range(max_attempts):
        if cancel_event is not None and cancel_event.is_set():
            raise UpdateCancelledError("下载已取消")
        try:
            if cdn_url is None:
                if resolves >= max_resolves:
                    raise RuntimeError("下载链接多次过期，请稍后重试或前往 Release 页面手动下载")
                resolves += 1
                cdn_url, was_redirected = _resolve_cdn_url(url, base_headers, timeout=min(timeout, 20.0))

            resume = part.stat().st_size if part.is_file() else 0
            if expected_size > 0 and resume > expected_size:
                part.unlink(missing_ok=True)
                resume = 0
            if expected_size > 0 and resume == expected_size:
                if target.exists():
                    target.unlink()
                part.rename(target)
                if progress_callback is not None:
                    progress_callback(expected_size, expected_size, 0.0)
                return target

            req_headers = dict(base_headers)
            if resume > 0:
                req_headers["Range"] = f"bytes={resume}-"
            request = urllib.request.Request(cdn_url, headers=req_headers)
            with urllib.request.urlopen(request, timeout=timeout) as response:
                content_type = str(response.headers.get("Content-Type") or "").lower()
                if content_type.startswith("text/html"):
                    raise RuntimeError("下载源返回了网页而非安装包（可能被代理或网络拦截）")

                status = getattr(response, "status", 200)
                if status == 200 and resume > 0:
                    part.unlink(missing_ok=True)
                    resume = 0

                content_length = response.headers.get("Content-Length")
                total_bytes = expected_size
                if content_length and content_length.isdigit():
                    header_total = int(content_length) + resume
                    if total_bytes <= 0:
                        total_bytes = header_total

                mode = "ab" if resume > 0 else "wb"
                downloaded = resume
                session_start = time.monotonic()
                session_bytes = 0
                last_report = 0.0

                with open(part, mode) as out:
                    while True:
                        if cancel_event is not None and cancel_event.is_set():
                            raise UpdateCancelledError("下载已取消")
                        chunk = response.read(_CHUNK_BYTES)
                        if not chunk:
                            break
                        out.write(chunk)
                        downloaded += len(chunk)
                        session_bytes += len(chunk)
                        if progress_callback is not None:
                            now = time.monotonic()
                            if (
                                now - last_report >= _PROGRESS_INTERVAL_SECONDS
                                or (total_bytes > 0 and downloaded >= total_bytes)
                            ):
                                elapsed = max(now - session_start, 0.05)
                                speed = session_bytes / elapsed
                                last_report = now
                                progress_callback(downloaded, total_bytes, speed)

            actual_size = part.stat().st_size if part.is_file() else 0
            if actual_size <= 0:
                part.unlink(missing_ok=True)
                raise RuntimeError("下载内容为空")
            if expected_size > 0 and actual_size != expected_size:
                last_error = RuntimeError(
                    f"下载中断：已接收 {actual_size} 字节，预期 {expected_size} 字节"
                )
                if progress_callback is not None:
                    progress_callback(actual_size, expected_size, 0.0)
                time.sleep(min(1.5 * (attempt + 1), 6.0))
                continue

            if target.exists():
                target.unlink()
            part.rename(target)
            if progress_callback is not None:
                progress_callback(actual_size, expected_size or actual_size, 0.0)
            return target
        except UpdateCancelledError:
            raise
        except urllib.error.HTTPError as exc:
            last_error = exc
            if exc.code == 404:
                raise RuntimeError("Release 中未找到安装包资产（404）") from exc
            if exc.code == 416:
                resume_now = part.stat().st_size if part.is_file() else 0
                if expected_size > 0 and resume_now == expected_size:
                    if target.exists():
                        target.unlink()
                    part.rename(target)
                    return target
                part.unlink(missing_ok=True)
            elif exc.code in (401, 403, 410) and was_redirected:
                # 临时 CDN 签名过期：清空 cdn_url，下一轮重新向 GitHub 拿新跳转地址
                cdn_url = None
            time.sleep(min(1.5 * (attempt + 1), 6.0))
        except Exception as exc:
            last_error = exc
            time.sleep(min(1.5 * (attempt + 1), 6.0))

    raise RuntimeError(f"安装包下载失败：{last_error}")


def _find_exe_member(zf: zipfile.ZipFile) -> zipfile.ZipInfo:
    """安全查找压缩包内的固定名 VideoToNo.exe（防 Zip Slip，拒绝多候选歧义）。"""
    root_match: zipfile.ZipInfo | None = None
    nested_matches: list[zipfile.ZipInfo] = []
    for info in zf.infolist():
        if info.is_dir():
            continue
        raw_name = info.filename.replace("\\", "/")
        if raw_name.startswith("/") or ":" in raw_name:
            continue
        parts = [part for part in raw_name.split("/") if part and part != "."]
        if not parts or any(part == ".." for part in parts):
            continue
        if parts[-1].lower() != PORTABLE_EXE_NAME.lower():
            continue
        if len(parts) == 1:
            root_match = info
            break
        if len(parts) == 2:
            nested_matches.append(info)
    if root_match is not None:
        return root_match
    if len(nested_matches) == 1:
        return nested_matches[0]
    raise RuntimeError(f"更新压缩包中未找到有效的 {PORTABLE_EXE_NAME}")


def extract_portable_exe(
    zip_path: Path,
    dest_exe: Path,
    *,
    cancel_event: threading.Event | None = None,
) -> str:
    """从 zip 解压出 VideoToNo.exe，校验 PE 头并原子落盘，返回解压后 exe 的 SHA-256。"""
    dest_exe.parent.mkdir(parents=True, exist_ok=True)
    tmp_exe = dest_exe.with_suffix(dest_exe.suffix + ".tmp")
    digest = hashlib.sha256()
    first_two = b""
    written = 0

    try:
        with zipfile.ZipFile(zip_path, "r") as zf:
            member = _find_exe_member(zf)
            if member.file_size <= 0 or member.file_size > MAX_EXTRACTED_EXE_BYTES:
                raise RuntimeError("更新压缩包内可执行文件大小异常")
            with zf.open(member, "r") as src, open(tmp_exe, "wb") as out:
                while True:
                    if cancel_event is not None and cancel_event.is_set():
                        raise UpdateCancelledError("下载已取消")
                    chunk = src.read(_CHUNK_BYTES)
                    if not chunk:
                        break
                    if len(first_two) < 2:
                        need = 2 - len(first_two)
                        first_two += chunk[:need]
                    written += len(chunk)
                    if written > MAX_EXTRACTED_EXE_BYTES:
                        raise RuntimeError("解压后的可执行文件超出安全上限")
                    out.write(chunk)
                    digest.update(chunk)
        if written <= 0 or first_two != b"MZ":
            raise RuntimeError("解压出的文件不是有效的 Windows 可执行程序")
        os.replace(tmp_exe, dest_exe)
        return digest.hexdigest().lower()
    except Exception:
        tmp_exe.unlink(missing_ok=True)
        raise


def cleanup_old_executables(exe_dir: Path, exe_name: str = PORTABLE_EXE_NAME) -> int:
    """清理上一次自更新遗留的 `.old` / `.new` 临时文件（删不掉时静默跳过）。"""
    removed = 0
    if not exe_dir.is_dir():
        return 0
    old_prefix = f"{exe_name}.old"
    new_prefix = f".{exe_name}.new."
    try:
        entries = list(exe_dir.iterdir())
    except OSError:
        return 0
    for entry in entries:
        name = entry.name
        if not (name == old_prefix or name.startswith(old_prefix + ".") or name.startswith(new_prefix)):
            continue
        if not entry.is_file():
            continue
        try:
            entry.unlink()
            removed += 1
        except OSError:
            pass
    return removed


def swap_executable(
    staged_exe: Path,
    expected_sha256: str,
    target_exe: Path,
) -> Path:
    """同卷重命名替换运行中的可执行文件；第二步失败时自动回滚旧文件。"""
    if not staged_exe.is_file():
        raise RuntimeError("已下载的更新文件不存在，请重新下载")
    actual_staged = sha256_file(staged_exe)
    if expected_sha256 and not hmac.compare_digest(actual_staged, expected_sha256.lower()):
        raise RuntimeError("已暂存的更新文件校验失败，请重新下载")

    target_exe = target_exe.resolve()
    if not target_exe.is_file():
        raise RuntimeError(f"当前程序文件不存在：{target_exe}")

    same_vol_new = target_exe.parent / f".{target_exe.name}.new.{os.getpid()}"
    try:
        shutil.copyfile(staged_exe, same_vol_new)
        copied_sha = sha256_file(same_vol_new)
        if not hmac.compare_digest(copied_sha, actual_staged):
            raise RuntimeError("更新文件复制到程序目录后校验不一致（可能被安全软件拦截）")

        backup_path = target_exe.with_name(f"{target_exe.name}.old")
        if backup_path.exists():
            try:
                backup_path.unlink()
            except OSError:
                backup_path = target_exe.with_name(f"{target_exe.name}.old.{int(time.time())}")

        os.rename(target_exe, backup_path)
        try:
            os.replace(same_vol_new, target_exe)
        except Exception:
            try:
                if not target_exe.exists() and backup_path.exists():
                    os.rename(backup_path, target_exe)
            except OSError:
                pass
            raise
        return backup_path
    finally:
        same_vol_new.unlink(missing_ok=True)


class SelfUpdateManager:
    """管理应用内更新的下载、校验、暂存与应用状态。"""

    def __init__(self, get_workspace_dir: Callable[[], Path]) -> None:
        self._get_workspace_dir = get_workspace_dir
        self._lock = threading.Lock()
        self._cancel_event: threading.Event | None = None
        self._thread: threading.Thread | None = None
        self._job: dict[str, Any] = {
            "state": "idle",
            "target_version": "",
            "asset_name": "",
            "downloaded": 0,
            "total": 0,
            "percent": 0.0,
            "speed_bps": 0.0,
            "message": "",
            "error": "",
            "release_url": update_check.DEFAULT_RELEASE_URL,
        }

    def updates_dir(self) -> Path:
        return self._get_workspace_dir() / "_updates"

    def check_cache_path(self) -> Path:
        return self.updates_dir() / "check_cache.json"

    def staged_meta_path(self) -> Path:
        return self.updates_dir() / "staged.json"

    def prefs_path(self) -> Path:
        return self.updates_dir() / "prefs.json"

    def get_ignored_version(self) -> str:
        path = self.prefs_path()
        try:
            if not path.is_file():
                return ""
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("ignored_version"), str):
                return data["ignored_version"].strip()
        except Exception:
            pass
        return ""

    def set_ignored_version(self, version: str) -> str:
        cleaned = str(version or "").strip()[:64]
        path = self.prefs_path()
        path.parent.mkdir(parents=True, exist_ok=True)
        tmp = path.with_suffix(".json.tmp")
        tmp.write_text(
            json.dumps(
                {"ignored_version": cleaned, "updated_at": time.time()},
                ensure_ascii=False,
                indent=2,
            ),
            encoding="utf-8",
        )
        os.replace(tmp, path)
        return cleaned

    def load_staged(self, *, verify_hash: bool = False) -> dict[str, Any] | None:
        meta_path = self.staged_meta_path()
        try:
            if not meta_path.is_file():
                return None
            data = json.loads(meta_path.read_text(encoding="utf-8"))
        except Exception:
            return None
        if not isinstance(data, dict):
            return None
        exe_path = Path(str(data.get("exe_path") or ""))
        if not exe_path.is_file():
            return None
        expected = str(data.get("exe_sha256") or "").lower()
        if verify_hash and expected:
            try:
                if not hmac.compare_digest(sha256_file(exe_path), expected):
                    return None
            except Exception:
                return None
        return data

    def _save_staged(self, meta: dict[str, Any]) -> None:
        meta_path = self.staged_meta_path()
        meta_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = meta_path.with_suffix(".json.tmp")
        tmp.write_text(json.dumps(meta, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, meta_path)

    def _clear_staged_files(self, staged_exe: Path | None = None) -> None:
        try:
            self.staged_meta_path().unlink(missing_ok=True)
        except OSError:
            pass
        if staged_exe is not None:
            try:
                staged_exe.unlink(missing_ok=True)
            except OSError:
                pass
        try:
            self.check_cache_path().unlink(missing_ok=True)
        except OSError:
            pass

    def _set_job(self, **fields: Any) -> None:
        with self._lock:
            self._job.update(fields)

    def status(
        self,
        *,
        current_version: str = "",
        has_active_task: bool = False,
        exe_path: Path | None = None,
    ) -> dict[str, Any]:
        cap = update_capability(exe_path=exe_path)
        staged = self.load_staged(verify_hash=False)
        staged_version = ""
        if staged is not None:
            candidate = str(staged.get("version") or "")
            if not current_version or update_check.version_tuple(candidate) > update_check.version_tuple(current_version):
                staged_version = candidate
        with self._lock:
            snap = dict(self._job)
        if snap["state"] == "idle" and staged_version:
            snap["state"] = "ready"
            snap["target_version"] = staged_version
            snap["asset_name"] = str(staged.get("asset_name") or "")
            snap["percent"] = 100.0
            snap["message"] = f"新版本 {staged_version} 已准备就绪，点击「立即重启更新」即可切换。"
            snap["release_url"] = str(staged.get("release_url") or update_check.DEFAULT_RELEASE_URL)
        snap["staged_version"] = staged_version
        snap["can_auto_update"] = bool(cap["supported"])
        snap["auto_update_reason"] = cap["reason"]
        snap["has_active_task"] = bool(has_active_task)
        return snap

    def start_download(
        self,
        release_summary: dict[str, Any],
        current_version: str,
        *,
        exe_path: Path | None = None,
    ) -> dict[str, Any]:
        cap = update_capability(exe_path=exe_path)
        if not cap["supported"]:
            raise RuntimeError(cap["reason"])
        if not release_summary.get("ok") or not release_summary.get("update_available"):
            raise RuntimeError("当前没有可更新的新版本")
        asset = release_summary.get("asset")
        if not isinstance(asset, dict) or not asset.get("url"):
            raise RuntimeError("最新版本未提供 Windows zip 便携包，请前往 Release 页面手动更新")
        asset_url = str(asset["url"])
        if not is_trusted_release_url(asset_url):
            raise RuntimeError("更新包地址不在受信任的 GitHub 域名下，已拒绝下载")

        target_version = str(release_summary.get("latest_version") or "").strip()
        asset_name = str(asset.get("name") or f"VideoToNo-{target_version.lstrip('vV')}-windows-x64.zip")
        asset_size = int(asset.get("size") or 0)
        asset_sha256 = str(asset.get("sha256") or "").lower()
        release_url = str(release_summary.get("release_url") or update_check.DEFAULT_RELEASE_URL)

        with self._lock:
            if self._job["state"] in ("downloading", "verifying", "extracting", "applying"):
                return dict(self._job)

        staged = self.load_staged(verify_hash=True)
        if staged is not None and str(staged.get("version") or "") == target_version:
            self._set_job(
                state="ready",
                target_version=target_version,
                asset_name=asset_name,
                downloaded=asset_size,
                total=asset_size,
                percent=100.0,
                speed_bps=0.0,
                message=f"新版本 {target_version} 已准备就绪，点击「立即重启更新」即可切换。",
                error="",
                release_url=release_url,
            )
            return self.status(current_version=current_version, exe_path=exe_path)

        cancel_event = threading.Event()
        with self._lock:
            self._cancel_event = cancel_event
            self._job = {
                "state": "downloading",
                "target_version": target_version,
                "asset_name": asset_name,
                "downloaded": 0,
                "total": asset_size,
                "percent": 0.0,
                "speed_bps": 0.0,
                "message": f"正在连接 GitHub 下载 {asset_name}…",
                "error": "",
                "release_url": release_url,
            }

        def worker() -> None:
            updates_dir = self.updates_dir()
            safe_tag = "".join(ch if ch.isalnum() or ch in ".-_" else "_" for ch in target_version) or "latest"
            zip_target = updates_dir / f"VideoToNo-{safe_tag}-windows-x64.zip"
            staged_exe = updates_dir / f"VideoToNo-{safe_tag}.exe"
            try:
                def on_progress(done: int, total: int, speed: float) -> None:
                    pct = round(min(100.0, done * 100.0 / total), 1) if total > 0 else 0.0
                    self._set_job(
                        state="downloading",
                        downloaded=done,
                        total=total,
                        percent=pct,
                        speed_bps=round(speed, 1),
                        message=f"正在下载 {asset_name}…",
                    )

                download_release_asset(
                    asset_url,
                    zip_target,
                    expected_size=asset_size,
                    headers={"User-Agent": f"VideoToNo/{current_version}"},
                    cancel_event=cancel_event,
                    progress_callback=on_progress,
                )

                self._set_job(
                    state="verifying",
                    percent=100.0,
                    speed_bps=0.0,
                    message="正在校验安装包完整性（SHA-256）…",
                )
                actual_zip_sha = sha256_file(zip_target, cancel_event=cancel_event)
                if asset_sha256 and not hmac.compare_digest(actual_zip_sha, asset_sha256):
                    zip_target.unlink(missing_ok=True)
                    raise RuntimeError(
                        "安装包 SHA-256 校验失败，已清理损坏文件；请重试或前往 Release 页面手动下载。"
                    )

                self._set_job(
                    state="extracting",
                    message=f"正在解压 {PORTABLE_EXE_NAME}…",
                )
                exe_sha = extract_portable_exe(zip_target, staged_exe, cancel_event=cancel_event)
                self._save_staged(
                    {
                        "version": target_version,
                        "exe_path": str(staged_exe),
                        "exe_sha256": exe_sha,
                        "zip_sha256": actual_zip_sha,
                        "asset_name": asset_name,
                        "release_url": release_url,
                        "staged_at": time.time(),
                    }
                )
                # 解压校验完成后删掉压缩包，省约 150MB 磁盘空间
                zip_target.unlink(missing_ok=True)
                self._set_job(
                    state="ready",
                    percent=100.0,
                    speed_bps=0.0,
                    message=f"新版本 {target_version} 已就绪，点击「立即重启更新」即可切换。",
                    error="",
                )
            except UpdateCancelledError:
                self._set_job(
                    state="cancelled",
                    speed_bps=0.0,
                    message="已取消下载（已保留断点，下次可续传）。",
                    error="",
                )
            except Exception as exc:
                self._set_job(
                    state="error",
                    speed_bps=0.0,
                    message="自动更新失败",
                    error=str(exc) or f"{type(exc).__name__}",
                )

        thread = threading.Thread(target=worker, name="VideoToNoSelfUpdate", daemon=True)
        with self._lock:
            self._thread = thread
        thread.start()
        return self.status(current_version=current_version, exe_path=exe_path)

    def cancel_download(self) -> dict[str, Any]:
        with self._lock:
            ev = self._cancel_event
            if ev is not None and self._job["state"] in ("downloading", "verifying", "extracting"):
                ev.set()
                self._job["message"] = "正在取消下载…"
            return dict(self._job)

    def apply_staged(
        self,
        *,
        has_active_task: bool = False,
        target_exe: Path | None = None,
    ) -> dict[str, Any]:
        if has_active_task:
            raise UpdateApplyBlockedError("当前有正在处理的任务，请等任务完成后再点击「立即重启更新」。")
        cap = update_capability(exe_path=target_exe)
        if not cap["supported"]:
            raise RuntimeError(cap["reason"])

        staged = self.load_staged(verify_hash=False)
        if staged is None:
            raise RuntimeError("没有已就绪的更新包，请先重新下载。")

        staged_exe = Path(str(staged["exe_path"]))
        expected_sha = str(staged.get("exe_sha256") or "")
        resolved_target = Path(cap["exe_path"])

        self._set_job(state="applying", message="正在替换程序文件并准备重启…", error="")
        try:
            backup_path = swap_executable(staged_exe, expected_sha, resolved_target)
        except Exception as exc:
            self._set_job(
                state="error",
                message="替换程序文件失败",
                error=f"替换程序文件失败：{exc}（可点击「查看 Release 页」手动替换）",
            )
            raise

        self._clear_staged_files(staged_exe)
        target_version = str(staged.get("version") or "")
        self._set_job(
            state="restarting",
            target_version=target_version,
            message=f"已完成替换，正在重启并切换到 {target_version}…",
            error="",
        )
        return {
            "ok": True,
            "restarting": True,
            "target_version": target_version,
            "exe_path": str(resolved_target),
            "backup_path": str(backup_path),
        }
