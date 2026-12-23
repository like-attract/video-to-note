"""本地配置存储：按接口地址保管的模型 API Key 与 B 站凭据。

服务于 MCP 客户端与网页端「保存到本机」：调用方无需每次提供 API Key，
由后端统一保管；B 站凭据同理。

文件位置：
- workspace/llm_keys.json          按接口地址（host + path）保管的 API Key，
                                   Windows 下用 DPAPI 加密，其他平台明文并如实上报存储方式
- workspace/llm_config.json        旧版单份明文配置：仅作一次性迁移的来源，迁移后只留设置与说明
- workspace/bili_credentials.json  B 站凭据：SESSDATA / bili_jct 用同一套信封加密，
                                   buvid3 是设备标识（请求里本就明文）保持明文

三个文件都在工作目录（workspace/）下，已被 .gitignore 整目录排除，不会进入 Git 仓库；
请在开发中保持该约定，不要把它们放到仓库目录内。

安全约定：Key 以"接口地址"为身份保管，只有请求的目标地址与保存时一致才会复用，
因此切换 Provider / 换网关时不可能把 A 站点的 Key 发给 B 站点。地址无法识别
（空、非 http/https）时一律拒绝复用。所有对外读取只返回掩码，绝不返回密钥原文。

B 站凭据同一条路：状态视图只用保存时写死的掩码、从不解密，因此换机器解不开时
仍然知道"存过什么"；取回原文失败一律抛 ``BiliCredentialsUnavailable``，
绝不静默返回 ``None``——那等于把用户悄悄降级成未登录，报错会漂到下游风控上。
"""
from __future__ import annotations

import json
import logging
import threading
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from . import secret_box
from .llm_summarizer import default_base_url, normalize_endpoint_host

LOGGER = logging.getLogger(__name__)

LLM_KEYS_FILE = "llm_keys.json"
LLM_CONFIG_FILE = "llm_config.json"
BILI_CREDENTIALS_FILE = "bili_credentials.json"
YOUTUBE_CREDENTIALS_FILE = "youtube_credentials.json"
KEYS_SCHEMA_VERSION = 1
BILI_SCHEMA_VERSION = 1
YOUTUBE_SCHEMA_VERSION = 2

_YOUTUBE_ALLOWED_DOMAINS = ("youtube.com", "youtu.be", "google.com")
# 严格对齐 yt-dlp `YoutubeBaseInfoExtractor._has_auth_cookies`：
# yt-dlp 只看 `.youtube.com` 域名，且必须同时存在 LOGIN_INFO 与 SAPISID 之一。
# 1.5.3 首个测试包曾把 `.google.com` 的 SID+SAPISID 也算作已登录，导致用户在
# accounts.google.com 刚输完密码、还没跳回 youtube.com 时窗口就被提前关闭，
# 存下来的 Cookie 缺少 .youtube.com 认证项，yt-dlp 仍按未登录发请求。
_YOUTUBE_SAPISID_COOKIES = frozenset(
    {"SAPISID", "__Secure-1PAPISID", "__Secure-3PAPISID"}
)


def _now() -> str:
    return datetime.now(timezone.utc).isoformat()


class BiliCredentialsUnavailable(RuntimeError):
    """本机存过 B 站凭据但解不开（换机器 / 换 Windows 账户 / 盐值丢失）。

    与"从未保存过"必须区分：静默当成未登录会让任务改用匿名请求，
    失败原因漂到 412 风控上，用户完全看不出是凭据的问题。
    """


class YouTubeCredentialsUnavailable(RuntimeError):
    """本机存过 YouTube 凭据但解不开（换机器 / 换 Windows 账户 / 盐值丢失）。

    与"从未保存过"必须区分：静默退回匿名会把报错漂到机器人验证风控上。
    """


def _is_youtube_cookie_domain(domain: str) -> bool:
    host = domain.strip().lower().lstrip(".")
    if not host:
        return False
    return any(host == base or host.endswith("." + base) for base in _YOUTUBE_ALLOWED_DOMAINS)


def normalize_youtube_cookies_txt(raw: str) -> tuple[str, dict[str, Any]]:
    """清洗并校验 Netscape 格式的 YouTube cookies.txt。

    仅保留 youtube.com / youtu.be / google.com 域名下的条目（过滤掉用户导出的无关网站
    Cookie，减少隐私暴露）；保留 `#HttpOnly_` 前缀以兼容浏览器扩展导出格式。
    """
    text = (raw or "").lstrip("\ufeff")
    ordered: dict[tuple[str, str, str], tuple[str, str, str, str, str, str, str]] = {}
    youtube_domain_cookies: dict[str, str] = {}
    all_cookies: dict[str, str] = {}

    for raw_line in text.replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        http_only = False
        if line.startswith("#HttpOnly_"):
            http_only = True
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        domain = parts[0].strip()
        if not _is_youtube_cookie_domain(domain):
            continue
        include_subdomains = "TRUE" if parts[1].strip().upper() == "TRUE" or domain.startswith(".") else "FALSE"
        path = parts[2].strip() or "/"
        secure = "TRUE" if parts[3].strip().upper() == "TRUE" else "FALSE"
        raw_expires = parts[4].strip()
        try:
            expires_int = max(0, int(float(raw_expires))) if raw_expires else 0
        except ValueError:
            expires_int = 0
        name = parts[5].strip().replace("\t", "").replace("\r", "").replace("\n", "")
        value = "\t".join(parts[6:]).replace("\t", "").replace("\r", "").replace("\n", "")
        if not name or not value:
            continue
        domain_field = f"#HttpOnly_{domain}" if http_only else domain
        key = (domain.lower(), path, name)
        ordered[key] = (
            domain_field,
            include_subdomains,
            path,
            secure,
            str(expires_int),
            name,
            value,
        )
        all_cookies[name] = value
        bare_host = domain.lower().lstrip(".")
        if bare_host == "youtube.com" or bare_host.endswith(".youtube.com"):
            youtube_domain_cookies[name] = value

    if not ordered or not youtube_domain_cookies:
        raise ValueError(
            "未识别到有效的 YouTube Cookie（请导入 Netscape 格式的 cookies.txt，并确保包含 youtube.com 域名条目）"
        )

    login_info = youtube_domain_cookies.get("LOGIN_INFO", "")
    has_login_info = bool(login_info and login_info.lower() != "deleted" and len(login_info) > 8)
    has_yt_sapisid = any(
        youtube_domain_cookies.get(name, "").lower() not in {"", "deleted"}
        for name in _YOUTUBE_SAPISID_COOKIES
    )
    has_login_cookies = has_login_info and has_yt_sapisid

    lines = ["# Netscape HTTP Cookie File"]
    for fields in ordered.values():
        lines.append("\t".join(fields))
    normalized = "\n".join(lines) + "\n"
    meta = {
        "cookie_count": len(ordered),
        "youtube_cookie_count": len(youtube_domain_cookies),
        "has_login_cookies": has_login_cookies,
    }
    return normalized, meta


def extract_youtube_cookie_header(cookies_txt: str) -> str:
    """从 Netscape cookies.txt 提取 `.youtube.com` 的 Cookie 请求头（用于直拉字幕）。"""
    pairs: dict[str, str] = {}
    for raw_line in (cookies_txt or "").replace("\r\n", "\n").replace("\r", "\n").split("\n"):
        line = raw_line.strip()
        if not line:
            continue
        if line.startswith("#HttpOnly_"):
            line = line[len("#HttpOnly_"):]
        elif line.startswith("#"):
            continue
        parts = line.split("\t")
        if len(parts) < 7:
            continue
        bare_host = parts[0].strip().lower().lstrip(".")
        if bare_host != "youtube.com" and not bare_host.endswith(".youtube.com"):
            continue
        name = parts[5].strip()
        value = parts[6].strip()
        if name and value:
            pairs[name] = value
    return "; ".join(f"{name}={value}" for name, value in pairs.items())


class ConfigStore:
    def __init__(self, workspace: Path) -> None:
        self.workspace = workspace
        # 现有调用点都在同一事件循环上、方法内部无 await，事实上已串行；
        # 这把锁是为了让"读-改-写"在任何调用方式下都成立。
        self._lock = threading.RLock()

    def _read(self, filename: str) -> dict[str, Any] | None:
        path = self.workspace / filename
        if not path.is_file():
            return None
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return None
        return payload if isinstance(payload, dict) else None

    def _write(self, filename: str, payload: dict[str, Any]) -> None:
        path = self.workspace / filename
        self.workspace.mkdir(parents=True, exist_ok=True)
        temporary = path.with_suffix(path.suffix + ".tmp")
        temporary.write_text(
            json.dumps(payload, ensure_ascii=False, indent=2), encoding="utf-8"
        )
        try:
            temporary.chmod(0o600)
        except OSError:
            pass
        temporary.replace(path)

    def _clear(self, filename: str) -> None:
        try:
            (self.workspace / filename).unlink()
        except FileNotFoundError:
            pass

    def _entropy_path(self) -> Path:
        return self.workspace / secret_box.ENTROPY_FILE_NAME

    # ---- 按接口地址保管的 API Key ----

    def keys_are_corrupt(self) -> bool:
        """密钥文件存在但解析不了。损坏时只报错，绝不自动重置（那会静默清空用户的 Key）。"""
        _, corrupt = self._read_keys()
        return corrupt

    def list_keys(self) -> list[dict[str, Any]]:
        """公开视图，不含任何密钥材料（掩码是保存时就写死的）。"""
        entries, _ = self._read_keys()
        return [self._public(entry) for entry in entries]

    def most_recent_entry(self) -> dict[str, Any] | None:
        entries, _ = self._read_keys()
        if not entries:
            return None
        return self._public(max(entries, key=lambda item: str(item.get("updated_at") or "")))

    def put_key(
        self,
        *,
        provider: str,
        base_url: str,
        api_key: str,
        label: str | None = None,
        model: str | None = None,
    ) -> dict[str, Any]:
        """把某个接口地址的 Key 加密保存到本机。"""
        secret = (api_key or "").strip()
        if not secret:
            raise ValueError("API Key 为空，未保存到本机")
        identity = self._endpoint(provider, base_url)
        envelope = secret_box.protect(secret, entropy_file=self._entropy_path())
        envelope["masked"] = secret_box.mask_secret(secret)
        with self._lock:
            entries, corrupt = self._read_keys()
            if corrupt:
                raise ValueError("本机密钥文件已损坏，请先清除本机配置后重试")
            public = self._upsert(entries, identity=identity, label=label, model=model, envelope=envelope)
            self._write(LLM_KEYS_FILE, {"version": KEYS_SCHEMA_VERSION, "entries": entries})
        return public

    def delete_key(self, *, base_url: str | None = None, model_type: str = "") -> bool:
        identity_host = normalize_endpoint_host(base_url or "", model_type)
        if not identity_host:
            return False
        with self._lock:
            entries, corrupt = self._read_keys()
            if corrupt:
                return False
            remaining = [entry for entry in entries if entry.get("host") != identity_host]
            if len(remaining) == len(entries):
                return False
            self._write(LLM_KEYS_FILE, {"version": KEYS_SCHEMA_VERSION, "entries": remaining})
        return True

    def resolve_stored_key(self, *, model_type: str = "", base_url: str | None = None) -> dict[str, Any]:
        """按接口地址取回本机 Key；解不到时返回 ``reason`` 说明原因，绝不退回到别的地址的 Key。"""
        host = normalize_endpoint_host(base_url or "", model_type)
        if not host:
            return {"api_key": "", "reason": "unknown_endpoint"}
        entries, corrupt = self._read_keys()
        if corrupt:
            return {"api_key": "", "reason": "corrupt_keys_file"}
        entry = _entry_by_host(entries, host)
        if not entry or not isinstance(entry.get("key"), dict):
            return {"api_key": "", "reason": "no_saved_key", "host": host}
        try:
            api_key = secret_box.unprotect(entry["key"], entropy_file=self._entropy_path())
        except secret_box.SecretBoxError as error:
            LOGGER.warning("本机 Key 解密失败（%s）：%s", error.code, error)
            return {
                "api_key": "",
                "reason": error.code,
                "message": str(error),
                "host": host,
                "entry": self._public(entry),
            }
        return {"api_key": api_key, "reason": "", "host": host, "entry": self._public(entry)}

    @staticmethod
    def _endpoint(provider: str, base_url: str) -> dict[str, str]:
        provider_slug = (provider or "").strip().lower()
        url = (base_url or "").strip() or default_base_url(provider_slug)
        host = normalize_endpoint_host(url, provider_slug)
        if not host:
            raise ValueError("接口地址无法识别，未保存到本机")
        return {"provider": provider_slug, "base_url": url, "host": host}

    def _upsert(
        self,
        entries: list[dict[str, Any]],
        *,
        identity: dict[str, str],
        label: str | None,
        model: str | None,
        envelope: dict[str, Any] | None,
    ) -> dict[str, Any]:
        now = _now()
        entry = _entry_by_host(entries, identity["host"])
        if entry is None:
            entry = {
                "id": f"e-{uuid.uuid4().hex[:8]}",
                "host": identity["host"],
                "created_at": now,
            }
            entries.append(entry)
        entry["provider"] = identity["provider"] or str(entry.get("provider") or "")
        entry["base_url"] = identity["base_url"] or str(entry.get("base_url") or "")
        entry["label"] = (label or "").strip() or str(entry.get("label") or identity["host"])
        if model is not None:
            entry["model"] = str(model).strip() or None
        if envelope is not None:
            entry["key"] = envelope
        entry["updated_at"] = now
        return self._public(entry)

    def _read_keys(self) -> tuple[list[dict[str, Any]], bool]:
        path = self.workspace / LLM_KEYS_FILE
        if not path.is_file():
            return self._import_legacy_config(), False
        try:
            payload = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return [], True
        if not isinstance(payload, dict) or not isinstance(payload.get("entries"), list):
            return [], True
        entries = [entry for entry in payload["entries"] if _is_usable_entry(entry)]
        return _dedupe(entries), False

    def _public(self, entry: dict[str, Any]) -> dict[str, Any]:
        key = entry.get("key") if isinstance(entry.get("key"), dict) else {}
        return {
            "id": str(entry.get("id") or ""),
            "host": str(entry.get("host") or ""),
            "base_url": str(entry.get("base_url") or ""),
            "provider": str(entry.get("provider") or ""),
            "label": str(entry.get("label") or entry.get("host") or ""),
            "model": entry.get("model") or None,
            "has_key": bool(key),
            "api_key_masked": str(key.get("masked") or ""),
            "key_algorithm": str(key.get("alg") or ""),
            "key_saved_at": str(key.get("saved_at") or ""),
            "updated_at": str(entry.get("updated_at") or ""),
        }

    # ---- 旧版单份配置：一次性迁移 ----

    def _import_legacy_config(self) -> list[dict[str, Any]]:
        """一次性迁移旧版明文配置：能加密才抹掉明文，加密失败就什么都不动。"""
        legacy = self._read(LLM_CONFIG_FILE)
        if not legacy:
            return []
        try:
            identity = self._endpoint(
                str(legacy.get("model_type") or ""), str(legacy.get("base_url") or "")
            )
        except ValueError:
            return []
        api_key = str(legacy.get("api_key") or "").strip()
        envelope: dict[str, Any] | None = None
        if api_key:
            try:
                envelope = secret_box.protect(api_key, entropy_file=self._entropy_path())
                envelope["masked"] = secret_box.mask_secret(api_key)
            except secret_box.SecretBoxError as error:
                LOGGER.warning("旧配置密钥加密失败，保留 %s 不迁移：%s", LLM_CONFIG_FILE, error)
                return []
        entries: list[dict[str, Any]] = []
        self._upsert(
            entries,
            identity=identity,
            label="已迁移配置",
            model=legacy.get("model"),
            envelope=envelope,
        )
        self._write(LLM_KEYS_FILE, {"version": KEYS_SCHEMA_VERSION, "entries": entries})
        if envelope is not None and not self._legacy_key_moved(identity["host"], api_key):
            # 新文件没读回同一把 Key 就不碰旧文件：宁可留一份明文，也不能丢用户的 Key。
            LOGGER.warning("迁移校验未通过，保留 %s 原文", LLM_CONFIG_FILE)
            return entries
        if envelope is not None:
            self._scrub_legacy(legacy)
        return entries

    def _legacy_key_moved(self, host: str, api_key: str) -> bool:
        entries, corrupt = self._read_keys()
        if corrupt:
            return False
        entry = _entry_by_host(entries, host)
        if not entry or not isinstance(entry.get("key"), dict):
            return False
        try:
            return secret_box.unprotect(entry["key"], entropy_file=self._entropy_path()) == api_key
        except secret_box.SecretBoxError:
            return False

    def _scrub_legacy(self, legacy: dict[str, Any]) -> None:
        scrubbed = {key: value for key, value in legacy.items() if key != "api_key"}
        scrubbed["note"] = f"api_key 已迁移并加密保存到 {LLM_KEYS_FILE}（本文件不再含密钥）"
        self._write(LLM_CONFIG_FILE, scrubbed)

    # ---- B 站凭据 ----

    def bili_credentials_status(self) -> dict[str, Any]:
        """对外视图：只用保存时写死的掩码，从不解密。

        因此换机器导致解不开时，这里照样能报"存过哪份凭据"，不会整页空白。
        """
        payload = self._read(BILI_CREDENTIALS_FILE)
        if not payload or not payload.get("sessdata"):
            return {"saved": False}
        return {
            "saved": True,
            "sessdata_masked": _bili_mask(payload["sessdata"]),
            "has_bili_jct": bool(payload.get("bili_jct")),
            "has_buvid3": bool(payload.get("buvid3")),
        }

    def load_bili_credentials(self) -> dict[str, str] | None:
        payload = self._read(BILI_CREDENTIALS_FILE)
        if not payload or not str(payload.get("sessdata") or "").strip():
            return None
        if isinstance(payload.get("sessdata"), str):
            # 旧版明文文件：能加密才改写，否则这次照旧用明文（宁可留明文也不丢登录态）
            migrated = self._migrate_bili_plaintext(payload)
            if migrated is None:
                return _plain_bili(payload)
            payload = migrated
        try:
            return _unseal_bili(payload, entropy_file=self._entropy_path())
        except secret_box.SecretBoxError as error:
            LOGGER.warning("本机 B 站凭据解密失败（%s）：%s", error.code, error)
            raise BiliCredentialsUnavailable(
                f"本机 B 站凭据无法解密（{error.code}），可能来自其他机器或另一个 Windows 账户。"
                "请重新扫码登录导入，或用 save_bilibili_credentials 再保存一次"
            ) from error

    def save_bili_credentials(self, credentials: dict[str, str]) -> None:
        payload = self._seal_bili(
            str(credentials.get("sessdata") or ""),
            str(credentials.get("bili_jct") or ""),
            str(credentials.get("buvid3") or ""),
        )
        with self._lock:
            self._write(BILI_CREDENTIALS_FILE, payload)

    def clear_bili_credentials(self) -> None:
        self._clear(BILI_CREDENTIALS_FILE)

    # ---- YouTube 凭据 ----

    def youtube_credentials_status(self) -> dict[str, Any]:
        """对外视图：只读保存时记下的元数据，从不解密 cookies_txt 原文。

        若遇到早期 v1 格式落盘的文件（尚未按 yt-dlp 严格条件校验 .youtube.com 认证态），
        不盲信旧的 has_login_cookies 标记，提示用户重新登录确认。
        """
        payload = self._read(YOUTUBE_CREDENTIALS_FILE)
        if not payload or not payload.get("cookies_txt"):
            return {"saved": False}
        schema_ver = int(payload.get("version") or 1)
        return {
            "saved": True,
            "cookie_count": int(payload.get("cookie_count") or 0),
            "has_login_cookies": bool(payload.get("has_login_cookies"))
            if schema_ver >= YOUTUBE_SCHEMA_VERSION
            else False,
            "source": str(payload.get("source") or "cookies_txt"),
            "updated_at": str(payload.get("updated_at") or ""),
        }

    def load_youtube_credentials(self) -> dict[str, Any] | None:
        payload = self._read(YOUTUBE_CREDENTIALS_FILE)
        if not payload or not payload.get("cookies_txt"):
            return None
        envelope = payload.get("cookies_txt")
        if isinstance(envelope, str):
            text = envelope
        elif isinstance(envelope, dict):
            try:
                text = secret_box.unprotect(envelope, entropy_file=self._entropy_path())
            except secret_box.SecretBoxError as error:
                LOGGER.warning("本机 YouTube 凭据解密失败（%s）：%s", error.code, error)
                raise YouTubeCredentialsUnavailable(
                    f"本机 YouTube 凭据无法解密（{error.code}），可能来自其他机器或另一个 Windows 账户。"
                    "请在「YouTube 访问凭据」中重新登录或重新导入 cookies.txt"
                ) from error
        else:
            return None
        if not text.strip():
            return None
        # 从解密后的 cookies_txt 现算真实认证态与条目数，避免早期 v1 旧文件里的陈旧标记误导
        try:
            _, meta = normalize_youtube_cookies_txt(text)
            has_login = bool(meta["has_login_cookies"])
            cookie_count = int(meta["cookie_count"])
        except ValueError:
            has_login = False
            cookie_count = int(payload.get("cookie_count") or 0)
        return {
            "cookies_txt": text,
            "source": str(payload.get("source") or "cookies_txt"),
            "has_login_cookies": has_login,
            "cookie_count": cookie_count,
        }

    def save_youtube_credentials(
        self, cookies_txt: str, *, source: str = "cookies_txt"
    ) -> dict[str, Any]:
        normalized, meta = normalize_youtube_cookies_txt(cookies_txt)
        envelope = secret_box.protect(normalized, entropy_file=self._entropy_path())
        payload: dict[str, Any] = {
            "version": YOUTUBE_SCHEMA_VERSION,
            "cookies_txt": envelope,
            "cookie_count": meta["cookie_count"],
            "has_login_cookies": meta["has_login_cookies"],
            "source": source if source in {"browser", "cookies_txt"} else "cookies_txt",
            "updated_at": _now(),
        }
        with self._lock:
            self._write(YOUTUBE_CREDENTIALS_FILE, payload)
        return self.youtube_credentials_status()

    def clear_youtube_credentials(self) -> None:
        self._clear(YOUTUBE_CREDENTIALS_FILE)

    def _seal_bili(
        self, sessdata: str, bili_jct: str, buvid3: str
    ) -> dict[str, Any]:
        """sessdata / bili_jct 进信封；buvid3 是设备标识（每个请求本就明文带），保持明文。"""
        if not sessdata.strip():
            raise ValueError("SESSDATA 为空，未保存到本机")
        sealed: dict[str, Any] = {
            "version": BILI_SCHEMA_VERSION,
            "sessdata": self._seal(sessdata.strip()),
            "updated_at": _now(),
        }
        if bili_jct.strip():
            sealed["bili_jct"] = self._seal(bili_jct.strip())
        if buvid3.strip():
            sealed["buvid3"] = buvid3.strip()
        return sealed

    def _seal(self, secret: str) -> dict[str, Any]:
        envelope = secret_box.protect(secret, entropy_file=self._entropy_path())
        # 掩码在保存时就写死：列状态不需要解密，也就不需要冒"解密失败显示空白"的风险。
        envelope["masked"] = secret_box.mask_secret(secret)
        return envelope

    def _migrate_bili_plaintext(self, legacy: dict[str, Any]) -> dict[str, Any] | None:
        plain = _plain_bili(legacy)
        try:
            sealed = self._seal_bili(**plain)
        except (ValueError, secret_box.SecretBoxError) as error:
            LOGGER.warning("旧版 B 站凭据加密失败，暂不迁移：%s", error)
            return None
        with self._lock:
            self._write(BILI_CREDENTIALS_FILE, sealed)
        LOGGER.info("旧版明文 B 站凭据已加密改写")
        return sealed


def _is_usable_entry(entry: Any) -> bool:
    return isinstance(entry, dict) and bool(str(entry.get("host") or "")) and bool(str(entry.get("id") or ""))


def _plain_bili(payload: dict[str, Any]) -> dict[str, str]:
    """旧版明文书写格式 → 值字典（也用于迁移时取原文）。"""
    return {
        "sessdata": str(payload.get("sessdata") or ""),
        "bili_jct": str(payload.get("bili_jct") or ""),
        "buvid3": str(payload.get("buvid3") or ""),
    }


def _bili_mask(value: Any) -> str | None:
    text = str(value.get("masked") or "") if isinstance(value, dict) else secret_box.mask_secret(str(value))
    return text or None


def _unseal_bili(payload: dict[str, Any], *, entropy_file: Path) -> dict[str, str]:
    sessdata = payload.get("sessdata")
    if not isinstance(sessdata, dict):
        return {"sessdata": "", "bili_jct": "", "buvid3": ""}
    bili_jct = payload.get("bili_jct")
    return {
        "sessdata": secret_box.unprotect(sessdata, entropy_file=entropy_file),
        "bili_jct": (
            secret_box.unprotect(bili_jct, entropy_file=entropy_file)
            if isinstance(bili_jct, dict)
            else ""
        ),
        "buvid3": str(payload.get("buvid3") or ""),
    }


def _dedupe(entries: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """同一 host 只保留最后写入的一条：手工编辑或目录合并都不应产生歧义匹配。"""
    by_host: dict[str, dict[str, Any]] = {}
    for entry in entries:
        by_host[str(entry["host"])] = entry
    return list(by_host.values())


def _entry_by_host(entries: list[dict[str, Any]], host: str) -> dict[str, Any] | None:
    for entry in entries:
        if str(entry.get("host") or "") == host:
            return entry
    return None
