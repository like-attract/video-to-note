"""GitHub Release 更新检查：网页端启动自检（/api/update/check）与托盘菜单共用。

版本比较、资产挑选、冷却缓存与接口地址在这里只有一份。launcher 的
``latest_release_info`` 委托到 ``fetch_latest_release``——它的测试钉住了
urlopen 的调用点（launcher 命名空间）和 timeout=5，所以委托时不能再包一层
自己的网络调用。
"""
from __future__ import annotations

import json
import os
import re
import time
import urllib.error
import urllib.request
from pathlib import Path
from typing import Any

GITHUB_LATEST_RELEASE_API = "https://api.github.com/repos/like-attract/video-to-note/releases/latest"
DEFAULT_RELEASE_URL = "https://github.com/like-attract/video-to-note/releases/latest"

# 未认证 GitHub API 限流 60 次/小时/IP；启动自检默认冷却 12 小时，手动检查传 force=True 绕过。
DEFAULT_CHECK_COOLDOWN_SECONDS = 12 * 3600
RATE_LIMIT_BACKOFF_SECONDS = 30 * 60

_WINDOWS_ZIP_ASSET_RE = re.compile(r"^VideoToNo-.*-windows-x64\.zip$", re.IGNORECASE)
_SHA256_DIGEST_RE = re.compile(r"^sha256:([0-9a-fA-F]{64})$")


def version_tuple(value: str) -> tuple[int, ...]:
    """把 v1.2.3 或 1.2.3-rc1 转成可比较的版本元组。"""
    text = str(value or "").strip().lstrip("vV")
    parts: list[int] = []
    for part in text.split("."):
        digits = ""
        for character in part:
            if not character.isdigit():
                break
            digits += character
        if not digits:
            break
        parts.append(int(digits))
    return tuple(parts or [0])


def _parse_sha256_digest(value: Any) -> str:
    match = _SHA256_DIGEST_RE.match(str(value or "").strip())
    return match.group(1).lower() if match else ""


def select_windows_zip_asset(assets: Any, tag_name: str = "") -> dict[str, Any] | None:
    """从 GitHub Release assets 里选出 Windows x64 便携压缩包（忽略模型 zip 等附加资产）。"""
    if not isinstance(assets, list):
        return None
    normalized_tag = str(tag_name or "").strip().lstrip("vV")
    preferred_name = f"VideoToNo-{normalized_tag}-windows-x64.zip".lower() if normalized_tag else ""
    fallback: dict[str, Any] | None = None
    for item in assets:
        if not isinstance(item, dict):
            continue
        name = str(item.get("name") or "").strip()
        if not name or not _WINDOWS_ZIP_ASSET_RE.match(name):
            continue
        url = str(item.get("browser_download_url") or "").strip()
        if not url.startswith("https://"):
            continue
        raw_size = item.get("size")
        size = int(raw_size) if isinstance(raw_size, int) and raw_size >= 0 else 0
        parsed = {
            "name": name,
            "url": url,
            "size": size,
            "sha256": _parse_sha256_digest(item.get("digest")),
        }
        if preferred_name and name.lower() == preferred_name:
            return parsed
        if fallback is None:
            fallback = parsed
    return fallback


def fetch_latest_release(current_version: str, timeout: float = 5.0) -> dict[str, Any]:
    """查询 GitHub 最新 Release；网络/解析失败抛异常，由调用方决定怎么呈现。"""
    request = urllib.request.Request(
        GITHUB_LATEST_RELEASE_API,
        headers={
            "Accept": "application/vnd.github+json",
            "User-Agent": f"VideoToNo/{current_version}",
        },
    )
    with urllib.request.urlopen(request, timeout=timeout) as response:
        payload = json.loads(response.read().decode("utf-8"))
    tag = str(payload.get("tag_name") or "").strip()
    if not tag:
        raise RuntimeError("GitHub 未返回有效版本号")
    return {
        "tag_name": tag,
        "html_url": str(payload.get("html_url") or DEFAULT_RELEASE_URL),
        "update_available": version_tuple(tag) > version_tuple(current_version),
        "notes": str(payload.get("body") or "")[:600],
        "asset": select_windows_zip_asset(payload.get("assets"), tag),
    }


def _resolve_cooldown_seconds(cooldown_seconds: float | None) -> float:
    if cooldown_seconds is not None:
        return max(0.0, float(cooldown_seconds))
    raw = os.environ.get("VIDEOTONOTES_UPDATE_CACHE_TTL", "").strip()
    if raw:
        try:
            return max(0.0, float(raw))
        except ValueError:
            pass
    return float(DEFAULT_CHECK_COOLDOWN_SECONDS)


def _read_cache(cache_path: Path) -> dict[str, Any] | None:
    try:
        if not cache_path.is_file():
            return None
        data = json.loads(cache_path.read_text(encoding="utf-8"))
        return data if isinstance(data, dict) else None
    except Exception:
        return None


def _write_cache(cache_path: Path, payload: dict[str, Any]) -> None:
    try:
        cache_path.parent.mkdir(parents=True, exist_ok=True)
        tmp = cache_path.with_suffix(cache_path.suffix + ".tmp")
        tmp.write_text(json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8")
        os.replace(tmp, cache_path)
    except OSError:
        # 缓存写失败绝不阻断更新检查
        pass


def _rate_limit_reset_time(exc: Exception, now: float) -> float | None:
    if not isinstance(exc, urllib.error.HTTPError) or exc.code != 403:
        return None
    headers = exc.headers
    remaining = headers.get("X-RateLimit-Remaining") if headers else None
    reset_raw = headers.get("X-RateLimit-Reset") if headers else None
    is_rate_limit = remaining == "0" or "rate limit" in str(exc).lower()
    if not is_rate_limit:
        return None
    if reset_raw and str(reset_raw).isdigit():
        reset_ts = float(int(reset_raw))
        return min(max(reset_ts, now + 60.0), now + 3600.0)
    return now + RATE_LIMIT_BACKOFF_SECONDS


def check_summary(
    current_version: str,
    timeout: float = 5.0,
    *,
    cache_path: Path | None = None,
    cooldown_seconds: float | None = None,
    force: bool = False,
) -> dict[str, Any]:
    """端点用的安全封装：失败不抛，返回 ok=False 让前端静默；支持本地冷却缓存。"""
    now = time.time()
    ttl = _resolve_cooldown_seconds(cooldown_seconds)
    cached_doc = _read_cache(cache_path) if (cache_path is not None and not force) else None

    if cached_doc is not None and ttl > 0:
        rate_limited_until = cached_doc.get("rate_limited_until")
        if isinstance(rate_limited_until, (int, float)) and now < float(rate_limited_until):
            return {
                "ok": False,
                "error": "GitHub API 访问受限，稍后自动重试",
                "current_version": current_version,
                "cached": True,
                "rate_limited": True,
            }
        checked_at = cached_doc.get("checked_at")
        summary = cached_doc.get("summary")
        if (
            cached_doc.get("current_version") == current_version
            and isinstance(checked_at, (int, float))
            and isinstance(summary, dict)
            and summary.get("ok") is True
            and 0 <= (now - float(checked_at)) < ttl
        ):
            latest = str(summary.get("latest_version") or "")
            result = dict(summary)
            result["current_version"] = current_version
            result["update_available"] = version_tuple(latest) > version_tuple(current_version)
            result["cached"] = True
            result["checked_at"] = float(checked_at)
            return result

    try:
        info = fetch_latest_release(current_version, timeout)
    except Exception as exc:
        if cache_path is not None:
            reset_at = _rate_limit_reset_time(exc, now)
            if reset_at is not None:
                preserved = _read_cache(cache_path) or {}
                preserved["rate_limited_until"] = reset_at
                _write_cache(cache_path, preserved)
        reason = f"{type(exc).__name__}: {exc}".encode("utf-8", "replace").decode("utf-8", "replace")
        return {
            "ok": False,
            "error": reason[:200],
            "current_version": current_version,
            "cached": False,
        }

    summary = {
        "ok": True,
        "current_version": current_version,
        "latest_version": info["tag_name"],
        "update_available": bool(info["update_available"]),
        "release_url": info["html_url"],
        "notes": info.get("notes", ""),
        "asset": info.get("asset"),
        "cached": False,
        "checked_at": now,
    }
    if cache_path is not None:
        _write_cache(
            cache_path,
            {
                "checked_at": now,
                "current_version": current_version,
                "summary": summary,
            },
        )
    return summary
