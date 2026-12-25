"""YouTube 适配回归测试：凭据加密持久化、CDP 登录管理、yt-dlp 选项与防风控、字幕/截图选路、MCP。"""
from __future__ import annotations

import json
import urllib.error
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from backend import main, mcp_server
from backend.config_store import (
    YOUTUBE_CREDENTIALS_FILE,
    ConfigStore,
    YouTubeCredentialsUnavailable,
    extract_youtube_cookie_header,
    normalize_youtube_cookies_txt,
)
from backend.video_processor import (
    YOUTUBE_AUDIO_FORMAT,
    YOUTUBE_SHOT_QUALITY_FORMATS,
    VideoProcessor,
    VideoSource,
    normalize_video_input,
)
from backend.youtube_login import YouTubeLoginManager, cdp_cookies_to_netscape


SAMPLE_YT_COOKIES_TXT = (
    "# Netscape HTTP Cookie File\n"
    "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tLOGIN_INFO\tAFmmF2swRAIgSUPERSECRETTOKEN123456\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1893456000\t__Secure-1PSID\tg.a000secretpsidvalue\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tSAPISID\tsapisid_secret_value\n"
    ".google.com\tTRUE\t/\tTRUE\t1893456000\tSOCS\tCAESHAgBEhJnd3NfMjAyNjEyMTAtMF9SQzIaAnpoIAEaBgiA\n"
    ".unrelated-bank.example\tTRUE\t/\tTRUE\t1893456000\tSESSION\tDO_NOT_KEEP_ME\n"
)

VISITOR_ONLY_YT_COOKIES_TXT = (
    "# Netscape HTTP Cookie File\n"
    ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tVISITOR_INFO1_LIVE\tabcdef12345\n"
)


# ---- Netscape Cookie 清洗与持久化 ----


def test_normalize_youtube_cookies_filters_unrelated_domains_and_keeps_httponly() -> None:
    normalized, meta = normalize_youtube_cookies_txt(SAMPLE_YT_COOKIES_TXT)
    assert "unrelated-bank.example" not in normalized
    assert "DO_NOT_KEEP_ME" not in normalized
    assert "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tLOGIN_INFO\t" in normalized
    assert meta["cookie_count"] == 4
    assert meta["has_login_cookies"] is True


def test_normalize_youtube_cookies_detects_missing_login_cookies() -> None:
    normalized, meta = normalize_youtube_cookies_txt(VISITOR_ONLY_YT_COOKIES_TXT)
    assert "VISITOR_INFO1_LIVE" in normalized
    assert meta["cookie_count"] == 1
    assert meta["has_login_cookies"] is False


def test_google_domain_cookies_alone_do_not_count_as_youtube_login() -> None:
    """复现 1.5.3 首个测试包群测踩到的提前关窗 Bug：
    accounts.google.com 刚写下 .google.com 的 SID/SAPISID、尚未跳回 youtube.com 落
    LOGIN_INFO + SAPISID 时，绝不能判为已登录。
    """
    half_logged_in = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tVISITOR_INFO1_LIVE\tvisitor123\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1893456000\tYSC\tysc123\n"
        ".google.com\tTRUE\t/\tTRUE\t1893456000\tSID\tgoogle_sid_value\n"
        ".google.com\tTRUE\t/\tTRUE\t1893456000\tSAPISID\tgoogle_sapisid_value\n"
    )
    _, meta = normalize_youtube_cookies_txt(half_logged_in)
    assert meta["cookie_count"] == 4
    assert meta["has_login_cookies"] is False


def test_login_info_without_youtube_sapisid_does_not_count_as_login() -> None:
    """严格对齐 yt-dlp `_has_auth_cookies`：.youtube.com 须同时有 LOGIN_INFO 与 SAPISID 之一。"""
    only_login_info = (
        "# Netscape HTTP Cookie File\n"
        "#HttpOnly_.youtube.com\tTRUE\t/\tTRUE\t1893456000\tLOGIN_INFO\tAFmmF2swLONG_TOKEN_VALUE\n"
    )
    _, meta = normalize_youtube_cookies_txt(only_login_info)
    assert meta["has_login_cookies"] is False

    only_sapisid = (
        "# Netscape HTTP Cookie File\n"
        ".youtube.com\tTRUE\t/\tTRUE\t1893456000\t__Secure-3PAPISID\tsapisid_only\n"
    )
    _, meta2 = normalize_youtube_cookies_txt(only_sapisid)
    assert meta2["has_login_cookies"] is False


def test_v1_youtube_credentials_status_and_load_recheck(tmp_path: Path) -> None:
    """旧版 v1 落盘的半成品凭据：status 不盲信旧的 has_login_cookies=True，load 现算真值。"""
    store = ConfigStore(tmp_path)
    store.save_youtube_credentials(VISITOR_ONLY_YT_COOKIES_TXT, source="browser")
    cred_file = tmp_path / YOUTUBE_CREDENTIALS_FILE
    record = json.loads(cred_file.read_text(encoding="utf-8"))
    record["version"] = 1
    record["has_login_cookies"] = True  # 模拟 1.5.3 首个测试包的误判标记
    cred_file.write_text(json.dumps(record), encoding="utf-8")

    assert store.youtube_credentials_status()["has_login_cookies"] is False
    loaded = store.load_youtube_credentials()
    assert loaded is not None
    assert loaded["has_login_cookies"] is False


def test_normalize_youtube_cookies_rejects_empty_or_non_youtube_text() -> None:
    with pytest.raises(ValueError):
        normalize_youtube_cookies_txt("")
    with pytest.raises(ValueError):
        normalize_youtube_cookies_txt(".example.com\tTRUE\t/\tFALSE\t0\tfoo\tbar\n")


def test_extract_youtube_cookie_header_only_includes_youtube_domain() -> None:
    normalized, _ = normalize_youtube_cookies_txt(SAMPLE_YT_COOKIES_TXT)
    header = extract_youtube_cookie_header(normalized)
    assert "LOGIN_INFO=AFmmF2swRAIgSUPERSECRETTOKEN123456" in header
    assert "__Secure-1PSID=g.a000secretpsidvalue" in header
    assert "SOCS=" not in header


def test_config_store_youtube_credentials_roundtrip_and_fail_loud(tmp_path: Path) -> None:
    store = ConfigStore(tmp_path)
    assert store.youtube_credentials_status() == {"saved": False}
    assert store.load_youtube_credentials() is None

    status = store.save_youtube_credentials(SAMPLE_YT_COOKIES_TXT, source="browser")
    assert status["saved"] is True
    assert status["cookie_count"] == 4
    assert status["has_login_cookies"] is True
    assert status["source"] == "browser"

    loaded = store.load_youtube_credentials()
    assert loaded is not None
    assert "LOGIN_INFO" in loaded["cookies_txt"]
    assert "DO_NOT_KEEP_ME" not in loaded["cookies_txt"]

    # 损坏信封（模拟换机器/换账户）：status 仍可读元数据，load 必须显式抛错而不是静默返回 None
    cred_file = tmp_path / YOUTUBE_CREDENTIALS_FILE
    record = json.loads(cred_file.read_text(encoding="utf-8"))
    record["cookies_txt"] = {
        "alg": "aes-256-gcm-v2",
        "ciphertext": "deadbeef",
        "saved_at": "2026-12-23T00:00:00Z",
    }
    cred_file.write_text(json.dumps(record), encoding="utf-8")

    assert store.youtube_credentials_status()["saved"] is True
    with pytest.raises(YouTubeCredentialsUnavailable):
        store.load_youtube_credentials()

    store.clear_youtube_credentials()
    assert store.youtube_credentials_status() == {"saved": False}


# ---- YouTube 浏览器登录管理 ----


def test_cdp_cookies_to_netscape_roundtrips_through_normalizer() -> None:
    raw = cdp_cookies_to_netscape(
        [
            {
                "domain": ".youtube.com",
                "path": "/",
                "secure": True,
                "httpOnly": True,
                "expires": 1893456000.5,
                "name": "LOGIN_INFO",
                "value": "AFmmF2swLONG_TOKEN_VALUE",
            },
            {
                "domain": ".youtube.com",
                "path": "/",
                "secure": True,
                "httpOnly": False,
                "expires": 1893456000.5,
                "name": "__Secure-3PAPISID",
                "value": "sapisid_3p_value",
            },
            {
                "domain": ".example.com",
                "path": "/",
                "secure": False,
                "httpOnly": False,
                "expires": 0,
                "name": "ignore",
                "value": "x",
            },
        ]
    )
    normalized, meta = normalize_youtube_cookies_txt(raw)
    assert meta["cookie_count"] == 2
    assert meta["has_login_cookies"] is True
    assert "#HttpOnly_.youtube.com" in normalized


@pytest.mark.asyncio
async def test_youtube_login_manager_saves_on_ready_and_force_clears_profile(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_payloads: list[str] = []
    manager = YouTubeLoginManager(
        tmp_path, save_cookies=lambda txt: saved_payloads.append(txt)
    )
    profile_dir = tmp_path / "_youtube_profile"
    profile_dir.mkdir(parents=True)
    stale_marker = profile_dir / "stale.txt"
    stale_marker.write_text("old", encoding="utf-8")

    class FakeProc:
        def poll(self) -> int | None:
            return None

        def terminate(self) -> None:
            pass

    monkeypatch.setattr("backend.youtube_login.find_browser", lambda: "msedge.exe")
    monkeypatch.setattr("backend.youtube_login.free_cdp_port", lambda: 9353)
    monkeypatch.setattr("backend.youtube_login.subprocess.Popen", lambda args: FakeProc())
    monkeypatch.setattr("backend.youtube_login.SETTLE_DELAY_SECONDS", 0.0)
    monkeypatch.setattr(YouTubeLoginManager, "_kill_profile_browsers", staticmethod(lambda _p: None))

    normalized, _ = normalize_youtube_cookies_txt(SAMPLE_YT_COOKIES_TXT)
    fetch_calls = 0

    async def fake_fetch(self: YouTubeLoginManager) -> tuple[str, int] | None:
        nonlocal fetch_calls
        fetch_calls += 1
        return normalized, 4 if fetch_calls == 1 else 6

    monkeypatch.setattr(YouTubeLoginManager, "_fetch_logged_in_cookies", fake_fetch)

    result = await manager.start(force=True)
    assert result["ok"] is True
    assert result["state"] == "ready"
    assert result["saved"] is True
    assert result["cookie_count"] == 4
    assert len(saved_payloads) == 1
    assert not stale_marker.exists()


@pytest.mark.asyncio
async def test_youtube_login_manager_settles_and_refreshes_trailing_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    saved_payloads: list[str] = []
    manager = YouTubeLoginManager(
        tmp_path, save_cookies=lambda txt: saved_payloads.append(txt)
    )
    monkeypatch.setattr("backend.youtube_login.SETTLE_DELAY_SECONDS", 0.01)
    calls = 0

    async def fake_fetch(self: YouTubeLoginManager) -> tuple[str, int] | None:
        nonlocal calls
        calls += 1
        return ("# Netscape HTTP Cookie File\nsettled\n", 12)

    monkeypatch.setattr(YouTubeLoginManager, "_fetch_logged_in_cookies", fake_fetch)
    txt, count = await manager._settle_logged_in_cookies(("initial", 2))
    assert calls == 1
    assert count == 12
    assert "settled" in txt


def test_bundled_quickjs_detection_and_sanitized_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    fake_qjs = tmp_path / "qjs.exe"
    fake_qjs.write_bytes(b"MZ")
    monkeypatch.setattr(VideoProcessor, "_bundled_quickjs_path", staticmethod(lambda: fake_qjs))
    monkeypatch.setattr("backend.video_processor.shutil.which", lambda _name: None)
    monkeypatch.setattr("backend.video_processor.Path.is_file", lambda self: self == fake_qjs)

    runtimes = VideoProcessor._detect_js_runtimes()
    assert runtimes == {"quickjs": {"path": str(fake_qjs)}}
    summary = VideoProcessor.describe_js_runtimes()
    assert summary == "quickjs(内置)"
    assert str(tmp_path) not in summary


# ---- VideoProcessor YouTube 专项适配 ----


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("https://www.youtube.com/watch?v=HMF82TdltIk", "https://www.youtube.com/watch?v=HMF82TdltIk"),
        ("youtu.be/HMF82TdltIk", "https://youtu.be/HMF82TdltIk"),
        ("看看这个视频 https://youtu.be/HMF82TdltIk。", "https://youtu.be/HMF82TdltIk"),
        ("推荐 m.youtube.com/watch?v=HMF82TdltIk！", "https://m.youtube.com/watch?v=HMF82TdltIk"),
        ("music.youtube.com/watch?v=HMF82TdltIk", "https://music.youtube.com/watch?v=HMF82TdltIk"),
    ],
)
def test_normalize_video_input_accepts_youtube_variants(raw: str, expected: str) -> None:
    assert normalize_video_input(raw) == expected


def test_youtube_ydl_options_preserve_default_ua_and_attach_js_runtimes_and_cookies(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    processor = VideoProcessor(tmp_path)
    monkeypatch.setattr(
        VideoProcessor,
        "_detect_js_runtimes",
        staticmethod(lambda: {"node": {"path": "node"}}),
    )
    captured: dict[str, Any] = {}
    cookie_file_contents: list[str] = []

    class FakeYdl:
        def __init__(self, opts: dict[str, Any]) -> None:
            captured.update(opts)
            if opts.get("cookiefile"):
                cookie_file_contents.append(Path(opts["cookiefile"]).read_text(encoding="utf-8"))

        def __enter__(self) -> "FakeYdl":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

    monkeypatch.setattr("backend.video_processor.yt_dlp.YoutubeDL", FakeYdl)

    url = "https://www.youtube.com/watch?v=HMF82TdltIk"
    assert processor._cookie_domain_for_url(url) == ".youtube.com"
    assert processor._cookie_domain_for_url("https://youtu.be/HMF82TdltIk") == ".youtube.com"

    normalized, _ = normalize_youtube_cookies_txt(SAMPLE_YT_COOKIES_TXT)
    with processor._ydl({"cookies_txt": normalized}, cookie_domain=".youtube.com"):
        pass

    assert "http_headers" not in captured
    assert captured["js_runtimes"] == {"node": {"path": "node"}}
    assert cookie_file_contents and "LOGIN_INFO" in cookie_file_contents[0]
    assert not Path(captured["cookiefile"]).exists()


@pytest.mark.asyncio
async def test_youtube_download_audio_and_preview_prefer_direct_http_formats(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    processor = VideoProcessor(tmp_path)
    seen_formats: list[str] = []

    class FakeYdl:
        def __init__(self, opts: dict[str, Any]) -> None:
            self.opts = opts
            seen_formats.append(str(opts.get("format") or ""))

        def __enter__(self) -> "FakeYdl":
            return self

        def __exit__(self, *_args: Any) -> None:
            return None

        def extract_info(self, _url: str, download: bool = False) -> dict[str, Any]:
            if download:
                outtmpl = str(self.opts["outtmpl"]).replace("%(ext)s", "mp4")
                Path(outtmpl).write_bytes(b"fake-media")
            return {}

    monkeypatch.setattr("backend.video_processor.yt_dlp.YoutubeDL", FakeYdl)

    url = "https://www.youtube.com/watch?v=HMF82TdltIk"
    await processor.download_audio(url, "t1")
    await processor.download_preview_video(url, "t1", quality="preview")
    await processor.download_preview_video(url, "t1", quality="readable")

    assert seen_formats == [
        YOUTUBE_AUDIO_FORMAT,
        YOUTUBE_SHOT_QUALITY_FORMATS["preview"],
        YOUTUBE_SHOT_QUALITY_FORMATS["readable"],
    ]


def test_youtube_subtitle_candidates_prefer_original_auto_caption_and_dedupe() -> None:
    info = {
        "subtitles": {},
        "automatic_captions": {
            "zh-Hans": [
                {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=1&tlang=zh-Hans&fmt=json3"},
            ],
            "zh-CN": [
                {"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=1&tlang=zh-CN&fmt=vtt"},
            ],
            "en-orig": [
                {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=1&lang=en&fmt=json3"},
            ],
        },
    }
    candidates = list(VideoProcessor._subtitle_candidates(info, allow_sources=("platform_auto_caption",)))
    langs = [lang for lang, _entry, _src in candidates]
    urls = [entry["url"] for _lang, entry, _src in candidates]
    # 原语言 en-orig 排在机翻 tlang=zh-Hans 之前，且没有重复 URL
    assert langs[0] == "en-orig"
    assert len(urls) == len(set(urls))


def test_subtitle_candidates_fall_back_to_other_manual_languages() -> None:
    info = {
        "subtitles": {
            "ja": [{"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=1&lang=ja&fmt=json3"}],
        },
        "automatic_captions": {},
    }
    selected = VideoProcessor._select_subtitle(info)
    assert selected is not None
    assert selected[0] == "ja"
    assert selected[2] == "platform_subtitle"


@pytest.mark.asyncio
async def test_fetch_subtitles_skips_remaining_tlang_after_429(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    processor = VideoProcessor(tmp_path)
    calls: list[tuple[str, bool]] = []

    def fake_download(
        subtitle_url: str,
        referer: str,
        cookie: dict[str, Any] | None,
        extra_headers: dict[str, str] | None = None,
        *,
        youtube: bool = False,
    ) -> str:
        calls.append((subtitle_url, youtube))
        if "tlang=" in subtitle_url:
            raise urllib.error.HTTPError(subtitle_url, 429, "Too Many Requests", {}, None)
        return json.dumps({"events": [{"tStartMs": 0, "dDurationMs": 2000, "segs": [{"utf8": "hello"}]}]})

    monkeypatch.setattr(VideoProcessor, "_download_text", staticmethod(fake_download))

    info = {
        "subtitles": {},
        "automatic_captions": {
            "zh-Hans": [
                {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=1&tlang=zh-Hans&fmt=json3"},
                {"ext": "vtt", "url": "https://www.youtube.com/api/timedtext?v=1&tlang=zh-Hans&fmt=vtt"},
            ],
            "zh-Hant": [
                {"ext": "json3", "url": "https://www.youtube.com/api/timedtext?v=1&tlang=zh-Hant&fmt=json3"},
            ],
        },
    }
    res = await processor.fetch_subtitles(
        "https://www.youtube.com/watch?v=HMF82TdltIk", info, {"cookies_txt": SAMPLE_YT_COOKIES_TXT}
    )
    assert res is None
    # 首个 tlang 返回 429 后立刻停掉其余 tlang 尝试，不连续打爆 YouTube
    assert len(calls) == 1
    assert calls[0][1] is True


@pytest.mark.parametrize(
    ("raw", "expected"),
    [
        ("ERROR: [youtube] HMF82TdltIk: Sign in to confirm you're not a bot.", "bot_check"),
        ("Sign in to confirm you\u2019re not a bot", "bot_check"),
        ("Sign in to confirm your age", "age_restricted"),
        ("Join this channel to get access to members-only content", "members_only"),
        ("This video is private", "private_video"),
        ("HTTP Error 429: Too Many Requests", "rate_limit"),
        ("ERROR: unable to download video data: HTTP Error 403: Forbidden", "forbidden"),
        ("ERROR: [youtube] Requested format is not available", "format_unavailable"),
        ("some unrelated error", None),
    ],
)
def test_youtube_blocked_reason_classification(raw: str, expected: str | None) -> None:
    assert VideoProcessor.youtube_blocked_reason(raw) == expected


# ---- FastAPI 端点、友好文案与凭据隔离 ----


def test_youtube_credentials_api_endpoints_and_friendly_errors(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    store = ConfigStore(tmp_path)
    monkeypatch.setattr(main, "config_store", store)
    client = TestClient(main.app)

    assert client.get("/api/youtube-credentials").json() == {"saved": False}

    bad = client.post("/api/youtube-credentials", json={"cookies_txt": "not a cookie file"})
    assert bad.status_code == 400

    saved = client.post(
        "/api/youtube-credentials", json={"cookies_txt": SAMPLE_YT_COOKIES_TXT}
    )
    assert saved.status_code == 200
    body = saved.json()
    assert body["saved"] is True
    assert body["cookie_count"] == 4
    assert body["has_login_cookies"] is True
    # 响应绝不泄露 cookie 原文
    assert "SUPERSECRETTOKEN" not in saved.text

    cleared = client.delete("/api/youtube-credentials")
    assert cleared.status_code == 200
    assert cleared.json() == {"saved": False}

    # 友好报错区分未登录 vs 已存登录态失效
    msg_anon = main.friendly_task_error(
        "ERROR: [youtube] HMF82TdltIk: Sign in to confirm you're not a bot.",
        source=VideoSource.YOUTUBE,
        has_youtube_credentials=False,
    )
    assert "浏览器登录导入" in msg_anon and "cookies.txt" in msg_anon

    msg_authed = main.friendly_task_error(
        "ERROR: [youtube] HMF82TdltIk: Sign in to confirm you're not a bot.",
        source=VideoSource.YOUTUBE,
        has_youtube_credentials=True,
    )
    assert "重新登录（换账号）" in msg_authed

    # 非 B 站低分辨率告警不得误报成「B 站没有下发更高清晰度」
    yt_warn = main._shot_quality_warning(480, "readable", source_kind=VideoSource.YOUTUBE)
    assert yt_warn is not None and "B 站" not in yt_warn
    bili_warn = main._shot_quality_warning(480, "readable", source_kind=VideoSource.BILIBILI)
    assert bili_warn is not None and "B 站" in bili_warn


@pytest.mark.asyncio
async def test_corrupt_bili_credentials_do_not_break_youtube_task(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    """B 站凭据损坏不能误伤 YouTube 任务；YouTube 凭据损坏则必须显式失败落盘。"""
    store = ConfigStore(tmp_path)
    store.save_bili_credentials({"sessdata": "s1", "bili_jct": "j1", "buvid3": "b1"})
    bili_file = tmp_path / "bili_credentials.json"
    record = json.loads(bili_file.read_text(encoding="utf-8"))
    record["sessdata"]["alg"] = "aes-256-gcm-v2"
    bili_file.write_text(json.dumps(record), encoding="utf-8")

    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main, "config_store", store)
    monkeypatch.setattr(main, "tasks", {})
    monkeypatch.setattr(main, "_task_notify_hook", lambda _t, _b: None)

    class FakeProcessor:
        detect_source = staticmethod(VideoProcessor.detect_source)

        async def get_video_info(self, url: str, cookie: Any = None, **_kw: Any) -> dict[str, Any]:
            assert cookie is None
            return {
                "title": "YT Demo",
                "source": "youtube",
                "duration": 10,
                "subtitles": {
                    "en": [{"ext": "srt", "data": "1\n00:00:00,000 --> 00:00:02,000\nhello youtube\n"}]
                },
                "automatic_captions": {},
            }

        async def fetch_subtitles(self, url: str, info: dict[str, Any], cookie: Any = None, **_kw: Any):
            return await VideoProcessor(tmp_path).fetch_subtitles(url, info, cookie)

    monkeypatch.setattr(main, "video_processor", FakeProcessor())

    tid = "yt-isolated-task"
    main.tasks[tid] = main.new_task(task_id=tid)
    (tmp_path / tid).mkdir(parents=True)
    req = main.SummarizeRequest(
        video_url="https://www.youtube.com/watch?v=HMF82TdltIk",
        output="transcript",
        llm_config=main.LLMConfig(),
    )
    await main.process_video_task(tid, req)
    assert main.tasks[tid]["status"] == "completed"
    # 日志中必须带一行脱敏的 YouTube 环境诊断信息（凭据状态 + JS 运行时），绝不含明文 token
    diag_lines = [line for line in main.tasks[tid]["logs"] if line.startswith("YouTube 环境：")]
    assert len(diag_lines) == 1
    assert "未配置凭据（匿名）" in diag_lines[0]
    assert "JS 运行时=" in diag_lines[0]


# ---- MCP 工具 ----


@pytest.mark.asyncio
async def test_mcp_save_youtube_cookies_and_get_saved_config(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    saved_yt: dict[str, Any] = {"saved": False}

    class StubBackend:
        async def get_llm_config(self) -> dict[str, Any]:
            return {"saved": False}

        async def list_llm_keys(self) -> dict[str, Any]:
            return {"entries": [], "storage": {"algorithm": "dpapi"}}

        async def get_bili_credentials(self) -> dict[str, Any]:
            return {"saved": False}

        async def get_youtube_credentials(self) -> dict[str, Any]:
            return dict(saved_yt)

        async def save_youtube_credentials(self, cookies_txt: str) -> dict[str, Any]:
            _, meta = normalize_youtube_cookies_txt(cookies_txt)
            saved_yt.update(
                saved=True,
                cookie_count=meta["cookie_count"],
                has_login_cookies=meta["has_login_cookies"],
                source="cookies_txt",
            )
            return dict(saved_yt)

    monkeypatch.setattr(mcp_server, "_get_backend", lambda: StubBackend())

    res = await mcp_server.save_youtube_cookies(SAMPLE_YT_COOKIES_TXT)
    assert res["saved"] is True
    assert res["cookie_count"] == 4
    assert res["has_login_cookies"] is True

    cfg = await mcp_server.get_saved_config()
    assert cfg["youtube_credentials"] == {
        "saved": True,
        "cookie_count": 4,
        "has_login_cookies": True,
        "source": "cookies_txt",
    }
