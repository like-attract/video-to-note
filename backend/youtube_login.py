"""本机 YouTube 浏览器登录态管理。

使用独立浏览器 profile 与 CDP 调试端口打开 YouTube 页面，用户完成登录后自动提取
`.youtube.com` / `.google.com` 的 Cookie，转为标准 Netscape cookies.txt 并交由
``save_cookies`` 回调加密落盘到本机（DPAPI），随后立刻关闭浏览器窗口，避免活跃
标签页持续轮换 `__Secure-1PSIDTS` / `__Secure-3PSIDTS` 导致 Cookie 很快失效。
"""
from __future__ import annotations

import asyncio
import json
import logging
import os
import shutil
import socket
import subprocess
import time
import urllib.request
from collections.abc import Callable
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import websockets

from .config_store import normalize_youtube_cookies_txt

LOGGER = logging.getLogger(__name__)

LOGIN_URL = "https://www.youtube.com/"
SESSION_TTL_SECONDS = 300
CDP_PORT_START = 9353
CDP_PORT_COUNT = 10
# 检测到 .youtube.com 出现 LOGIN_INFO + SAPISID 后额外等待的落稳时间（秒），
# 让重定向尾部的 SIDCC / __Secure-*PSIDTS / PREF 等伴生 Cookie 全部落完再关窗。
SETTLE_DELAY_SECONDS = 1.5


# 同 bili_login / douyin_login：urllib 在 Windows 会读注册表系统代理，
# CDP 调用绝不能走代理，否则死掉的本地代理会劫走 127.0.0.1 调试端口。
def _no_proxy_opener() -> urllib.request.OpenerDirector:
    return urllib.request.build_opener(urllib.request.ProxyHandler({}))


_CDP_OPENER = _no_proxy_opener()
BROWSER_PATHS = [
    r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Microsoft\Edge\Application\msedge.exe",
    r"C:\Program Files\Google\Chrome\Application\chrome.exe",
    r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe",
    "/Applications/Google Chrome.app/Contents/MacOS/Google Chrome",
    "/Applications/Microsoft Edge.app/Contents/MacOS/Microsoft Edge",
    "/Applications/Chromium.app/Contents/MacOS/Chromium",
]


def find_browser() -> str | None:
    return next((path for path in BROWSER_PATHS if os.path.isfile(path)), None)


def free_cdp_port() -> int | None:
    for port in range(CDP_PORT_START, CDP_PORT_START + CDP_PORT_COUNT):
        try:
            with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
                sock.setsockopt(socket.SOL_SOCKET, socket.SO_REUSEADDR, 1)
                sock.bind(("127.0.0.1", port))
                return port
        except OSError:
            continue
    return None


def cdp_cookies_to_netscape(cookies: list[dict[str, Any]]) -> str:
    """把 CDP `Storage.getCookies` 返回的条目转为 Netscape cookies.txt 原文。"""
    lines = ["# Netscape HTTP Cookie File"]
    for item in cookies:
        domain = str(item.get("domain") or "").strip()
        name = str(item.get("name") or "").strip()
        value = str(item.get("value") or "")
        if not domain or not name or not value:
            continue
        include_subdomains = "TRUE" if domain.startswith(".") else "FALSE"
        path = str(item.get("path") or "/")
        secure = "TRUE" if item.get("secure") else "FALSE"
        raw_expires = item.get("expires")
        try:
            expires = max(0, int(float(raw_expires))) if raw_expires else 0
        except (TypeError, ValueError):
            expires = 0
        domain_field = f"#HttpOnly_{domain}" if item.get("httpOnly") else domain
        clean_value = value.replace("\t", "").replace("\r", "").replace("\n", "")
        lines.append(
            "\t".join(
                (domain_field, include_subdomains, path, secure, str(expires), name, clean_value)
            )
        )
    return "\n".join(lines) + "\n"


@dataclass
class YouTubeLoginSession:
    browser_path: str
    profile_dir: Path
    cdp_port: int
    started_at: float
    process: subprocess.Popen[Any] | None = field(default=None)
    state: str = "waiting"  # waiting | ready | failed | timeout
    message: str = "请在打开的浏览器窗口中登录 YouTube（Google 账号）"
    cookie_count: int = 0
    saved: bool = False
    save_error: str = ""


class YouTubeLoginManager:
    def __init__(
        self,
        profile_root: Path,
        save_cookies: Callable[[str], dict[str, Any] | None] | None = None,
    ) -> None:
        self.profile_root = profile_root
        self.save_cookies = save_cookies
        self.session: YouTubeLoginSession | None = None

    def _mark_ready(
        self,
        session: YouTubeLoginSession,
        cookies_txt: str,
        cookie_count: int,
        message: str,
    ) -> None:
        session.state = "ready"
        session.cookie_count = cookie_count
        session.message = message
        session.saved = False
        session.save_error = ""
        if self.save_cookies is None:
            return
        try:
            self.save_cookies(cookies_txt)
            session.saved = True
        except Exception as exc:  # noqa: BLE001
            session.save_error = str(exc) or type(exc).__name__
            LOGGER.warning("保存 YouTube 登录凭据到本机失败：%s", exc)

    async def start(self, force: bool = False) -> dict[str, Any]:
        profile_dir = self.profile_root / "_youtube_profile"
        if force:
            self._terminate_browser()
            await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
            await asyncio.to_thread(shutil.rmtree, profile_dir, ignore_errors=True)

        existing = self.session
        if not force and existing and self._alive() and existing.state != "timeout":
            return self._describe()
        self._terminate_browser()

        browser = await asyncio.to_thread(find_browser)
        if not browser:
            return {"ok": False, "error": "未找到 Edge 或 Chrome，可改为手动导入 cookies.txt"}
        port = free_cdp_port()
        if port is None:
            return {"ok": False, "error": "没有可用的调试端口，请稍后重试"}

        profile_dir.mkdir(parents=True, exist_ok=True)
        await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
        args = [
            browser,
            f"--user-data-dir={profile_dir}",
            f"--remote-debugging-port={port}",
            "--no-first-run",
            "--no-default-browser-check",
            "--disable-sync",
            "--disable-extensions",
            "--disable-component-update",
            "--disable-background-networking",
            "--window-size=1100,820",
            LOGIN_URL,
        ]
        found: tuple[str, int] | None = None
        for retry in range(2):
            try:
                process = subprocess.Popen(args)
            except OSError as exc:
                return {"ok": False, "error": f"启动浏览器失败：{exc}"}

            self.session = YouTubeLoginSession(
                browser_path=browser,
                profile_dir=profile_dir,
                cdp_port=port,
                started_at=time.time(),
                process=process,
            )
            for _ in range(24):
                if process.poll() is not None:
                    break
                found = await self._fetch_logged_in_cookies()
                if found:
                    break
                await asyncio.sleep(0.25)
            if found:
                break
            if process.poll() is None:
                break
            if retry == 0:
                await asyncio.to_thread(self._kill_profile_browsers, profile_dir)
                await asyncio.sleep(1)

        if found and self.session is not None:
            settled = await self._settle_logged_in_cookies(found)
            cookies_txt, count = settled
            self._mark_ready(
                self.session,
                cookies_txt,
                count,
                "已从本机浏览器配置恢复 YouTube 登录态",
            )
            asyncio.create_task(self.cancel())
        return self._describe()

    async def _settle_logged_in_cookies(
        self, initial: tuple[str, int]
    ) -> tuple[str, int]:
        """拿到首个满足认证要求的快照后短暂等待再重抓一次，补齐尾部伴生 Cookie。"""
        if SETTLE_DELAY_SECONDS > 0:
            await asyncio.sleep(SETTLE_DELAY_SECONDS)
            refreshed = await self._fetch_logged_in_cookies()
            if refreshed is not None:
                return refreshed
        return initial

    def _alive(self) -> bool:
        return bool(self.session and self.session.process and self.session.process.poll() is None)

    def _terminate_browser(self) -> None:
        session = self.session
        if session and self._alive():
            try:
                session.process.terminate()
            except OSError:
                pass
            self._kill_profile_browsers(session.profile_dir)
        self.session = None

    @staticmethod
    def _kill_profile_browsers(profile_dir: Path) -> None:
        if os.name == "nt":
            marker = str(profile_dir).replace("'", "''")
            script = (
                "Get-CimInstance Win32_Process | "
                "Where-Object { ($_.Name -eq 'msedge.exe' -or $_.Name -eq 'chrome.exe') "
                f"-and $_.CommandLine -like '*{marker}*' }} | "
                "ForEach-Object { Stop-Process -Id $_.ProcessId -Force -ErrorAction SilentlyContinue }"
            )
            try:
                subprocess.run(
                    ["powershell", "-NoProfile", "-Command", script],
                    capture_output=True,
                    timeout=15,
                )
            except Exception:
                pass
            return
        try:
            result = subprocess.run(
                ["ps", "-axo", "pid=,command="], capture_output=True, text=True, timeout=10
            )
        except Exception:
            return
        marker = str(profile_dir)
        for line in result.stdout.splitlines():
            parts = line.strip().split(" ", 1)
            if len(parts) == 2 and marker in parts[1] and (
                "Chrome" in parts[1] or "Edge" in parts[1]
            ):
                try:
                    os.kill(int(parts[0]), 9)
                except (OSError, ValueError):
                    pass

    def _describe(self) -> dict[str, Any]:
        session = self.session
        if not session:
            return {
                "ok": False,
                "state": "idle",
                "cookie_count": 0,
                "saved": False,
                "save_error": "",
                "message": "无进行中的 YouTube 登录会话",
            }
        return {
            "ok": True,
            "state": session.state,
            "cookie_count": session.cookie_count,
            "saved": session.saved,
            "save_error": session.save_error,
            "message": session.message,
            "browser": os.path.basename(session.browser_path),
        }

    async def status(self) -> dict[str, Any]:
        session = self.session
        if not session:
            return self._describe()
        if session.state == "ready":
            return self._describe()
        if not self._alive():
            session.state = "failed"
            session.message = "浏览器窗口已被关闭，未检测到 YouTube 登录态"
            return self._describe()
        if time.time() - session.started_at > SESSION_TTL_SECONDS:
            self._terminate_browser()
            return {
                "ok": False,
                "state": "timeout",
                "cookie_count": 0,
                "saved": False,
                "save_error": "",
                "message": "登录超时，请重新打开浏览器窗口或改为导入 cookies.txt",
            }
        try:
            found = await asyncio.wait_for(self._fetch_logged_in_cookies(), timeout=5)
        except asyncio.TimeoutError:
            return self._describe()
        if found:
            settled = await self._settle_logged_in_cookies(found)
            cookies_txt, count = settled
            self._mark_ready(
                session,
                cookies_txt,
                count,
                "YouTube 登录成功，凭据已加密保存到本机",
            )
            asyncio.create_task(self.cancel())
        return self._describe()

    async def _fetch_logged_in_cookies(self) -> tuple[str, int] | None:
        session = self.session
        if not session:
            return None
        try:
            with _CDP_OPENER.open(
                f"http://127.0.0.1:{session.cdp_port}/json/version", timeout=2
            ) as response:
                version = json.loads(response.read().decode("utf-8"))
        except Exception:
            return None
        try:
            async with websockets.connect(version["webSocketDebuggerUrl"], proxy=None) as ws:
                await ws.send(json.dumps({"id": 1, "method": "Storage.getCookies"}))
                while True:
                    message = json.loads(await asyncio.wait_for(ws.recv(), timeout=4))
                    if message.get("id") == 1:
                        cookies = (message.get("result") or {}).get("cookies", [])
                        break
        except Exception:
            return None
        if not isinstance(cookies, list) or not cookies:
            return None
        raw_txt = cdp_cookies_to_netscape(cookies)
        try:
            normalized, meta = normalize_youtube_cookies_txt(raw_txt)
        except ValueError:
            return None
        if not meta.get("has_login_cookies"):
            return None
        return normalized, int(meta["cookie_count"])

    async def cancel(self) -> dict[str, Any]:
        session = self.session
        if not session:
            return {"ok": True, "message": "无进行中的 YouTube 登录会话"}
        process = session.process
        if process and process.poll() is None:
            try:
                with _CDP_OPENER.open(
                    f"http://127.0.0.1:{session.cdp_port}/json/version", timeout=2
                ) as response:
                    version = json.loads(response.read().decode("utf-8"))
                async with websockets.connect(version["webSocketDebuggerUrl"], proxy=None) as ws:
                    await ws.send(json.dumps({"id": 1, "method": "Browser.close"}))
                    await asyncio.sleep(0.3)
            except Exception:
                pass
            if process.poll() is None:
                try:
                    process.terminate()
                except OSError:
                    pass
        self._kill_profile_browsers(session.profile_dir)
        if session.state != "ready":
            self.session = None
        return {"ok": True, "message": "YouTube 登录会话已结束"}
