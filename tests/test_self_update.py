"""应用内自更新、冷却缓存、CDN 复用续传、安全解压与同卷替换回滚测试。"""
from __future__ import annotations

import email.message
import hashlib
import http.server
import io
import json
import socketserver
import threading
import time
import urllib.error
import zipfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main, self_update, update_check


def _make_zip_bytes(exe_payload: bytes, arcname: str = "VideoToNo.exe") -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr(arcname, exe_payload)
    return buf.getvalue()


def test_select_windows_zip_asset_picks_portable_zip_and_parses_digest() -> None:
    digest_hex = "a" * 64
    assets = [
        {
            "name": "faster-whisper-base.zip",
            "browser_download_url": "https://github.com/like-attract/video-to-note/releases/download/v1.5.4/faster-whisper-base.zip",
            "size": 133_000_000,
            "digest": f"sha256:{'b' * 64}",
        },
        {
            "name": "VideoToNo-1.5.4-windows-x64.zip",
            "browser_download_url": "https://github.com/like-attract/video-to-note/releases/download/v1.5.4/VideoToNo-1.5.4-windows-x64.zip",
            "size": 155_000_000,
            "digest": f"sha256:{digest_hex.upper()}",
        },
    ]

    chosen = update_check.select_windows_zip_asset(assets, "v1.5.4")
    assert chosen == {
        "name": "VideoToNo-1.5.4-windows-x64.zip",
        "url": "https://github.com/like-attract/video-to-note/releases/download/v1.5.4/VideoToNo-1.5.4-windows-x64.zip",
        "size": 155_000_000,
        "sha256": digest_hex,
    }
    # 仅有旧版单 exe 资产时不误匹配
    assert update_check.select_windows_zip_asset(
        [{"name": "VideoToNo-1.5.2-portable.exe", "browser_download_url": "https://github.com/x/y.exe"}],
        "v1.5.2",
    ) is None


def test_check_summary_uses_cooldown_cache_and_respects_force_and_version_change(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "_updates" / "check_cache.json"
    calls = 0

    def fake_fetch(current_version: str, timeout: float = 5.0):
        nonlocal calls
        calls += 1
        return {
            "tag_name": "v1.6.0",
            "html_url": "https://github.com/like-attract/video-to-note/releases/tag/v1.6.0",
            "update_available": update_check.version_tuple("v1.6.0") > update_check.version_tuple(current_version),
            "notes": "新版本说明",
            "asset": None,
        }

    monkeypatch.setattr(update_check, "fetch_latest_release", fake_fetch)

    first = update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600)
    second = update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600)
    assert calls == 1
    assert first["cached"] is False
    assert second["cached"] is True
    assert second["latest_version"] == "v1.6.0"

    # 手动强制检查绕过冷却缓存
    forced = update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600, force=True)
    assert calls == 2
    assert forced["cached"] is False

    # 升级到新版本后，旧版本的缓存自动失效
    upgraded = update_check.check_summary("1.6.0", cache_path=cache_path, cooldown_seconds=3600)
    assert calls == 3
    assert upgraded["update_available"] is False


def test_check_summary_backs_off_after_github_rate_limit(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    cache_path = tmp_path / "_updates" / "check_cache.json"
    calls = 0

    def rate_limited(_current_version: str, timeout: float = 5.0):
        nonlocal calls
        calls += 1
        headers = email.message.Message()
        headers["X-RateLimit-Remaining"] = "0"
        headers["X-RateLimit-Reset"] = str(int(time.time()) + 600)
        raise urllib.error.HTTPError(
            update_check.GITHUB_LATEST_RELEASE_API, 403, "rate limit exceeded", headers, None
        )

    monkeypatch.setattr(update_check, "fetch_latest_release", rate_limited)

    first = update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600)
    second = update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600)
    assert first["ok"] is False
    assert second["ok"] is False
    assert second.get("rate_limited") is True
    assert calls == 1  # 第二次走退避缓存，不再打 GitHub API

    # force=True 允许用户手动重试
    update_check.check_summary("1.5.3", cache_path=cache_path, cooldown_seconds=3600, force=True)
    assert calls == 2


def test_download_release_asset_reuses_cdn_on_range_resume_without_double_counting(
    tmp_path: Path,
) -> None:
    """两跳续传：首次向 GitHub 入口拿 302 跳转，中断后续传直接打 CDN，不重复刷 GitHub download_count。"""
    payload = b"MZ" + (b"VideoToNoPayload" * 4096)
    state = {"github_hits": 0, "cdn_hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002, ANN001
            pass

        def do_GET(self) -> None:
            if self.path == "/releases/download/v1.5.4/VideoToNo-1.5.4-windows-x64.zip":
                state["github_hits"] += 1
                self.send_response(302)
                self.send_header("Location", "/cdn/signed-v1")
                self.end_headers()
                return
            if self.path == "/cdn/signed-v1":
                state["cdn_hits"] += 1
                range_header = self.headers.get("Range")
                if state["cdn_hits"] == 1:
                    # 第一次只发送一半就断流，模拟国内连接中途断线
                    half = len(payload) // 2
                    self.send_response(200)
                    self.send_header("Content-Type", "application/octet-stream")
                    self.send_header("Content-Length", str(len(payload)))
                    self.end_headers()
                    self.wfile.write(payload[:half])
                    self.wfile.flush()
                    return
                assert range_header and range_header.startswith("bytes=")
                start = int(range_header.split("=")[1].split("-")[0])
                rest = payload[start:]
                self.send_response(206)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(rest)))
                self.send_header("Content-Range", f"bytes {start}-{len(payload) - 1}/{len(payload)}")
                self.end_headers()
                self.wfile.write(rest)
                return
            self.send_response(404)
            self.end_headers()

    class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = ThreadedServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        target = tmp_path / "VideoToNo-1.5.4-windows-x64.zip"
        result = self_update.download_release_asset(
            f"http://127.0.0.1:{port}/releases/download/v1.5.4/VideoToNo-1.5.4-windows-x64.zip",
            target,
            expected_size=len(payload),
            max_attempts=4,
            timeout=5.0,
        )
        assert result == target
        assert target.read_bytes() == payload
        # 核心断言：GitHub 入口只被命中 1 次（download_count 不虚增），续传复用 CDN！
        assert state["github_hits"] == 1
        assert state["cdn_hits"] == 2
    finally:
        server.shutdown()
        server.server_close()


def test_extract_portable_exe_validates_pe_and_blocks_zip_slip(tmp_path: Path) -> None:
    good_exe = b"MZ" + b"\x90" * 512
    good_zip = tmp_path / "good.zip"
    good_zip.write_bytes(_make_zip_bytes(good_exe, "VideoToNo.exe"))
    out_exe = tmp_path / "extracted.exe"

    sha = self_update.extract_portable_exe(good_zip, out_exe)
    assert out_exe.read_bytes() == good_exe
    assert sha == hashlib.sha256(good_exe).hexdigest()

    # Zip Slip 必须拒绝
    evil_zip = tmp_path / "evil.zip"
    evil_zip.write_bytes(_make_zip_bytes(good_exe, "../VideoToNo.exe"))
    with pytest.raises(RuntimeError, match="VideoToNo.exe"):
        self_update.extract_portable_exe(evil_zip, tmp_path / "bad1.exe")

    # 非 PE 文件必须拒绝
    non_pe_zip = tmp_path / "non_pe.zip"
    non_pe_zip.write_bytes(_make_zip_bytes(b"NOT_A_PE_BINARY", "VideoToNo.exe"))
    with pytest.raises(RuntimeError, match="Windows 可执行程序"):
        self_update.extract_portable_exe(non_pe_zip, tmp_path / "bad2.exe")


def test_swap_executable_replaces_and_rolls_back_on_error(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    app_dir = tmp_path / "app"
    app_dir.mkdir()
    target = app_dir / "VideoToNo.exe"
    old_bytes = b"MZOLD_VERSION_153"
    new_bytes = b"MZNEW_VERSION_154"
    target.write_bytes(old_bytes)

    staged = tmp_path / "ws" / "_updates" / "VideoToNo-v1.5.4.exe"
    staged.parent.mkdir(parents=True)
    staged.write_bytes(new_bytes)
    new_sha = hashlib.sha256(new_bytes).hexdigest()

    # 模拟第二步 os.replace 失败（如安全软件拦截），旧程序必须自动回滚完好无损
    real_replace = self_update.os.replace

    def broken_replace(src, dst):
        if Path(dst) == target.resolve():
            raise PermissionError("模拟安全软件拦截")
        return real_replace(src, dst)

    monkeypatch.setattr(self_update.os, "replace", broken_replace)
    with pytest.raises(PermissionError):
        self_update.swap_executable(staged, new_sha, target)
    assert target.read_bytes() == old_bytes

    # 恢复正常后，同卷替换成功，并留下 .old 供下次启动清理
    monkeypatch.setattr(self_update.os, "replace", real_replace)
    backup = self_update.swap_executable(staged, new_sha, target)
    assert target.read_bytes() == new_bytes
    assert backup.read_bytes() == old_bytes

    # 清理函数只删 .old / .new，绝不动正式 VideoToNo.exe
    (app_dir / ".VideoToNo.exe.new.9999").write_bytes(b"tmp")
    removed = self_update.cleanup_old_executables(app_dir, "VideoToNo.exe")
    assert removed == 2
    assert target.is_file()
    assert not backup.exists()


def test_self_update_api_endpoints_download_guard_and_apply(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    app_dir = tmp_path / "dist"
    app_dir.mkdir()
    fake_exe = app_dir / "VideoToNo.exe"
    fake_exe.write_bytes(b"MZ_OLD_153")

    new_exe_bytes = b"MZ_NEW_154" * 200
    zip_bytes = _make_zip_bytes(new_exe_bytes, "VideoToNo.exe")
    zip_sha = hashlib.sha256(zip_bytes).hexdigest()

    monkeypatch.setattr(main, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(main, "tasks", {})
    monkeypatch.setattr(
        main,
        "self_update_manager",
        self_update.SelfUpdateManager(lambda: ws),
    )
    monkeypatch.setattr(
        self_update,
        "update_capability",
        lambda exe_path=None: {"supported": True, "reason": "", "exe_path": str(fake_exe)},
    )
    monkeypatch.setattr(
        main.update_check,
        "fetch_latest_release",
        lambda current, timeout=5.0: {
            "tag_name": "v9.9.9",
            "html_url": "https://github.com/like-attract/video-to-note/releases/tag/v9.9.9",
            "update_available": True,
            "notes": "支持应用内更新",
            "asset": {
                "name": "VideoToNo-9.9.9-windows-x64.zip",
                "url": "https://github.com/like-attract/video-to-note/releases/download/v9.9.9/VideoToNo-9.9.9-windows-x64.zip",
                "size": len(zip_bytes),
                "sha256": zip_sha,
            },
        },
    )

    def fake_download(url, target, **kwargs):
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_bytes(zip_bytes)
        cb = kwargs.get("progress_callback")
        if cb:
            cb(len(zip_bytes), len(zip_bytes), 1024 * 1024)
        return target

    monkeypatch.setattr(self_update, "download_release_asset", fake_download)

    restarted: list[tuple[Path, bool]] = []
    monkeypatch.setattr(main, "_app_restart_hook", lambda exe, open_b: restarted.append((exe, open_b)))

    client = TestClient(main.app)

    check = client.get("/api/update/check")
    assert check.status_code == 200
    check_body = check.json()
    assert check_body["can_auto_update"] is True
    assert check_body["asset"]["name"] == "VideoToNo-9.9.9-windows-x64.zip"

    dl = client.post("/api/update/download")
    assert dl.status_code == 200

    # 等待后台下载线程完成校验与解压
    deadline = time.monotonic() + 5.0
    status_body = {}
    while time.monotonic() < deadline:
        status_body = client.get("/api/update/status").json()
        if status_body["state"] in ("ready", "error"):
            break
        time.sleep(0.05)
    assert status_body["state"] == "ready"
    assert status_body["staged_version"] == "v9.9.9"

    # 有活跃任务时禁止重启替换（409），且保留已就绪的新包
    monkeypatch.setattr(main, "tasks", {"t1": {"status": "processing"}})
    blocked = client.post("/api/update/apply")
    assert blocked.status_code == 409
    assert fake_exe.read_bytes() == b"MZ_OLD_153"

    # 任务结束后执行应用替换 + 调度重启回调
    monkeypatch.setattr(main, "tasks", {})
    applied = client.post("/api/update/apply")
    assert applied.status_code == 200
    assert applied.json()["restarting"] is True
    assert fake_exe.read_bytes() == new_exe_bytes
    time.sleep(0.55)
    assert restarted == [(fake_exe.resolve(), False)]


def test_download_release_asset_re_resolves_expired_cdn_and_rejects_html(
    tmp_path: Path,
) -> None:
    payload = b"MZ" + (b"RefreshedTokenData" * 1024)
    state = {"github_hits": 0, "v1_hits": 0, "v2_hits": 0}

    class Handler(http.server.BaseHTTPRequestHandler):
        def log_message(self, format, *args):  # noqa: A002, ANN001
            pass

        def do_GET(self) -> None:
            if self.path == "/releases/download/v1.5.4/app.zip":
                state["github_hits"] += 1
                self.send_response(302)
                location = "/cdn/v1" if state["github_hits"] == 1 else "/cdn/v2"
                self.send_header("Location", location)
                self.end_headers()
                return
            if self.path == "/cdn/v1":
                state["v1_hits"] += 1
                self.send_response(403)
                self.end_headers()
                return
            if self.path == "/cdn/v2":
                state["v2_hits"] += 1
                self.send_response(200)
                self.send_header("Content-Type", "application/octet-stream")
                self.send_header("Content-Length", str(len(payload)))
                self.end_headers()
                self.wfile.write(payload)
                return
            if self.path == "/html-trap":
                self.send_response(200)
                self.send_header("Content-Type", "text/html; charset=utf-8")
                self.end_headers()
                self.wfile.write(b"<html>login</html>")
                return
            self.send_response(404)
            self.end_headers()

    class ThreadedServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
        daemon_threads = True

    server = ThreadedServer(("127.0.0.1", 0), Handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        out = tmp_path / "app.zip"
        self_update.download_release_asset(
            f"http://127.0.0.1:{port}/releases/download/v1.5.4/app.zip",
            out,
            expected_size=len(payload),
            max_attempts=4,
            max_resolves=2,
            timeout=5.0,
        )
        assert out.read_bytes() == payload
        assert state == {"github_hits": 2, "v1_hits": 1, "v2_hits": 1}

        with pytest.raises(RuntimeError, match="网页而非安装包"):
            self_update.download_release_asset(
                f"http://127.0.0.1:{port}/html-trap",
                tmp_path / "trap.zip",
                max_attempts=1,
                timeout=5.0,
            )
    finally:
        server.shutdown()
        server.server_close()


def test_self_update_manager_rejects_corrupt_zip_sha256(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    fake_exe = tmp_path / "VideoToNo.exe"
    fake_exe.write_bytes(b"MZ_OLD")
    zip_bytes = _make_zip_bytes(b"MZ_NEW", "VideoToNo.exe")

    manager = self_update.SelfUpdateManager(lambda: ws)
    monkeypatch.setattr(
        self_update,
        "download_release_asset",
        lambda url, target, **kwargs: (target.parent.mkdir(parents=True, exist_ok=True), target.write_bytes(zip_bytes), target)[2],
    )

    manager.start_download(
        {
            "ok": True,
            "update_available": True,
            "latest_version": "v9.9.9",
            "release_url": "https://github.com/like-attract/video-to-note/releases/tag/v9.9.9",
            "asset": {
                "name": "VideoToNo-9.9.9-windows-x64.zip",
                "url": "https://github.com/like-attract/video-to-note/releases/download/v9.9.9/VideoToNo-9.9.9-windows-x64.zip",
                "size": len(zip_bytes),
                "sha256": "0" * 64,  # 刻意给错哈希
            },
        },
        "1.5.3",
        exe_path=fake_exe,
    )

    deadline = time.monotonic() + 5.0
    snap = {}
    while time.monotonic() < deadline:
        snap = manager.status(current_version="1.5.3", exe_path=fake_exe)
        if snap["state"] in ("error", "ready"):
            break
        time.sleep(0.05)
    assert snap["state"] == "error"
    assert "SHA-256" in snap["error"]
    assert not (ws / "_updates" / "VideoToNo-v9.9.9-windows-x64.zip").exists()


def test_update_ignore_endpoint_persists_across_checks(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    ws = tmp_path / "ws"
    ws.mkdir()
    monkeypatch.setattr(main, "WORKSPACE_DIR", ws)
    monkeypatch.setattr(
        main,
        "self_update_manager",
        self_update.SelfUpdateManager(lambda: ws),
    )
    monkeypatch.setattr(
        main.update_check,
        "fetch_latest_release",
        lambda current, timeout=5.0: {
            "tag_name": "v1.5.4",
            "html_url": "https://github.com/like-attract/video-to-note/releases/tag/v1.5.4",
            "update_available": True,
            "notes": "",
            "asset": None,
        },
    )

    client = TestClient(main.app)
    before = client.get("/api/update/check").json()
    assert before["ignored_version"] == ""

    saved = client.post("/api/update/ignore", json={"version": "v1.5.4"})
    assert saved.status_code == 200
    assert saved.json() == {"ok": True, "ignored_version": "v1.5.4"}

    after = client.get("/api/update/check").json()
    assert after["ignored_version"] == "v1.5.4"
    assert after["latest_version"] == "v1.5.4"
