"""MCP server 测试：工具参数构建、保存配置回退、错误处理与端口发现。"""
import asyncio

import httpx
import pytest

from backend import mcp_server


class FakeBackend:
    def __init__(self, response=None, captured=None, llm_config=None, bili_config=None,
                 keys=None):
        self.response = response or {"ok": True, "task_id": "task-1", "reused_task_id": None}
        self.captured = captured or {}
        self.llm_config = llm_config or {"saved": False}
        self.bili_config = bili_config or {"saved": False}
        self.keys = keys or {"storage": {"algorithm": "plain-v1", "secure": False}, "entries": []}
        self.llm_config_reads = 0
        self.saved_llm = None
        self.saved_bili = None

    async def start_summarize(self, payload):
        self.captured["payload"] = payload
        return self.response

    async def start_transcribe(self, payload):
        self.captured["payload"] = payload
        return self.response

    async def get_transcript(self, task_id, output_format):
        self.captured["transcript_request"] = (task_id, output_format)
        return {
            "task_id": task_id,
            "format": output_format,
            "text": "[00:00-00:12] 转录内容",
        }

    async def get_task(self, task_id):
        return {"status": "completed", "result": {"title": "T", "markdown": "# 笔记"}}

    async def whisper_models(self):
        return {"models": [{"id": "base", "status": "cached"}]}

    async def get_llm_config(self):
        self.llm_config_reads += 1
        return self.llm_config

    async def list_llm_keys(self):
        return self.keys

    async def save_llm_config(self, config):
        self.saved_llm = config
        return {"saved": True, "label": config.get("label")}

    async def get_bili_credentials(self):
        return self.bili_config

    async def save_bili_credentials(self, credentials):
        self.saved_bili = credentials
        return {"saved": True}


SAVED_LLM = {
    "saved": True,
    "model_type": "deepseek",
    "api_key_masked": "sk-s****",
}
SAVED_BILI = {"saved": True, "sessdata_masked": "sess****"}


@pytest.mark.asyncio
async def test_summarize_video_builds_payload_with_optional_fields(monkeypatch) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.summarize_video(
        "https://www.bilibili.com/video/BV1xx",
        api_key="sk-test",
        model_type="custom",
        model="my-model",
        base_url="https://api.example.com/v1",
        summary_style="concise",
        whisper_model="small",
        bilibili_sessdata="sess",
        bilibili_bili_jct="jct",
        bilibili_buvid3="buvid",
    )

    assert result["ok"] is True
    assert result["task_id"] == "task-1"
    payload = fake.captured["payload"]
    assert payload["video_url"] == "https://www.bilibili.com/video/BV1xx"
    assert payload["llm_config"] == {
        "model_type": "custom",
        "api_key": "sk-test",
        "base_url": "https://api.example.com/v1",
        "model": "my-model",
    }
    assert payload["summary_style"] == "concise"
    assert payload["whisper_model"] == "small"
    assert payload["bilibili_cookie"] == {
        "sessdata": "sess",
        "bili_jct": "jct",
        "buvid3": "buvid",
    }


@pytest.mark.asyncio
async def test_summarize_video_omits_optional_keys_when_unset(monkeypatch) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    await mcp_server.summarize_video("https://www.youtube.com/watch?v=abc", api_key="sk-test")

    payload = fake.captured["payload"]
    assert "base_url" not in payload["llm_config"]
    assert "model" not in payload["llm_config"]
    assert "bilibili_cookie" not in payload


@pytest.mark.asyncio
async def test_summarize_video_raises_when_backend_misses_task_id(monkeypatch) -> None:
    fake = FakeBackend(response={"ok": False})
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    with pytest.raises(RuntimeError, match="未返回任务 ID"):
        await mcp_server.summarize_video("https://www.bilibili.com/video/BV1xx", api_key="sk-test")


@pytest.mark.asyncio
async def test_summarize_video_uses_saved_llm_config_when_api_key_omitted(
    monkeypatch,
) -> None:
    fake = FakeBackend(llm_config=SAVED_LLM, bili_config=SAVED_BILI)
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    await mcp_server.summarize_video("https://www.bilibili.com/video/BV1xx")

    payload = fake.captured["payload"]
    assert payload["llm_config"] == {"model_type": "deepseek", "api_key": ""}
    assert "bilibili_cookie" not in payload


@pytest.mark.asyncio
async def test_summarize_video_explicit_args_override_saved_config(monkeypatch) -> None:
    fake = FakeBackend(llm_config=SAVED_LLM)
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    await mcp_server.summarize_video(
        "https://www.bilibili.com/video/BV1xx", model_type="glm", model="glm-5.2"
    )

    payload = fake.captured["payload"]
    assert payload["llm_config"] == {
        "model_type": "glm",
        "api_key": "",
        "model": "glm-5.2",
    }
    # 点名了通道就绝不读已存配置：把已存的 Key 配到别的 provider 上正是漏洞本身。
    assert fake.llm_config_reads == 0


@pytest.mark.asyncio
async def test_summarize_video_raises_when_no_key_and_nothing_saved(monkeypatch) -> None:
    fake = FakeBackend(
        keys={
            "storage": {"algorithm": "plain-v1", "secure": False},
            "entries": [
                {"label": "公司代理", "host": "gateway.corp.example/v1"},
                {"label": "DeepSeek", "host": "api.deepseek.com"},
            ],
        }
    )
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    with pytest.raises(RuntimeError, match="save_llm_config") as error:
        await mcp_server.summarize_video("https://www.bilibili.com/video/BV1xx")

    # 报错里要能看见本机到底存了哪些地址，否则调用方只能瞎猜。
    assert "gateway.corp.example/v1" in str(error.value)
    assert "api.deepseek.com" in str(error.value)


@pytest.mark.asyncio
async def test_summarize_video_named_endpoint_never_reads_saved_config(
    monkeypatch,
) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    await mcp_server.summarize_video(
        "https://www.bilibili.com/video/BV1xx", base_url="https://api.example.com/v1"
    )

    assert fake.captured["payload"]["llm_config"] == {
        "model_type": "deepseek",
        "api_key": "",
        "base_url": "https://api.example.com/v1",
    }
    assert fake.llm_config_reads == 0


@pytest.mark.asyncio
async def test_save_tools_store_config_and_get_saved_config_masks_secrets(
    monkeypatch,
) -> None:
    fake = FakeBackend(
        llm_config=SAVED_LLM,
        bili_config=SAVED_BILI,
        keys={
            "storage": {"algorithm": "dpapi-cryptprotect-v1", "secure": True},
            "entries": [
                {
                    "label": "公司代理",
                    "host": "gateway.corp.example/v1",
                    "provider": "custom",
                    "model": "kimi-k2.6",
                    "api_key_masked": "sk-c****",
                }
            ],
        },
    )
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    saved = await mcp_server.save_llm_config(
        "sk-new", model_type="qwen", model="qwen3.7-plus", label="我的 Qwen"
    )
    assert saved["saved"] is True
    assert saved["label"] == "我的 Qwen"
    assert fake.saved_llm == {
        "model_type": "qwen",
        "api_key": "sk-new",
        "model": "qwen3.7-plus",
        "label": "我的 Qwen",
    }

    saved_bili = await mcp_server.save_bilibili_credentials("sess-1", "jct-1", "buvid-1")
    assert saved_bili["saved"] is True
    assert fake.saved_bili == {"sessdata": "sess-1", "bili_jct": "jct-1", "buvid3": "buvid-1"}

    status = await mcp_server.get_saved_config()
    assert status["llm_config"]["api_key_masked"] == "sk-s****"
    assert status["bilibili_credentials"]["sessdata_masked"] == "sess****"
    assert status["key_storage"] == "dpapi-cryptprotect-v1"
    assert status["endpoints"] == [
        {
            "label": "公司代理",
            "host": "gateway.corp.example/v1",
            "provider": "custom",
            "model": "kimi-k2.6",
            "api_key_masked": "sk-c****",
        }
    ]


@pytest.mark.asyncio
async def test_list_llm_keys_passes_masked_listing_through(monkeypatch) -> None:
    fake = FakeBackend(
        keys={
            "storage": {"algorithm": "plain-v1", "secure": False},
            "entries": [{"host": "api.deepseek.com", "api_key_masked": "sk-a****"}],
        }
    )
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    listing = await mcp_server.list_llm_keys()

    assert listing["storage"] == {"algorithm": "plain-v1", "secure": False}
    assert listing["entries"][0]["api_key_masked"] == "sk-a****"


class WaitingBackend(FakeBackend):
    def __init__(self, terminal_status="completed", calls_to_terminal=3):
        super().__init__()
        self.calls = 0
        self.terminal_status = terminal_status
        self.calls_to_terminal = calls_to_terminal

    async def get_task(self, task_id):
        self.calls += 1
        if self.calls < self.calls_to_terminal:
            return {"status": "processing", "progress": 30}
        return {
            "status": self.terminal_status,
            "result": {"title": "T", "markdown": "# 笔记"},
        }


@pytest.mark.asyncio
async def test_wait_for_task_polls_until_terminal(monkeypatch) -> None:
    fake = WaitingBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.wait_for_task("task-1", timeout_seconds=10)
    assert result["status"] == "completed"
    assert result["result"]["markdown"] == "# 笔记"
    assert result["waited_seconds"] > 0
    assert fake.calls == 3


@pytest.mark.asyncio
async def test_wait_for_task_times_out_with_hint(monkeypatch) -> None:
    fake = WaitingBackend(calls_to_terminal=999)
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.wait_for_task("task-1", timeout_seconds=5)
    assert result["status"] == "processing"
    assert "再次调用 wait_for_task" in result["hint"]


@pytest.mark.asyncio
async def test_wait_for_task_strips_markdown_when_requested(monkeypatch) -> None:
    fake = WaitingBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.wait_for_task("task-1", timeout_seconds=10, include_markdown=False)
    assert result["status"] == "completed"
    assert "markdown" not in result["result"]


@pytest.mark.asyncio
async def test_get_task_status_strips_markdown_when_requested(monkeypatch) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    summary = await mcp_server.get_task_status("task-1", include_markdown=False)
    assert summary["result"]["title"] == "T"
    assert "markdown" not in summary["result"]

    full = await mcp_server.get_task_status("task-1")
    assert full["result"]["markdown"] == "# 笔记"


def test_backend_client_parses_api_error_detail() -> None:
    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(422, json={"detail": "不支持的 Whisper 模型"})

    client = mcp_server.BackendClient(
        base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    )
    with pytest.raises(RuntimeError, match="不支持的 Whisper 模型"):
        client._request("POST", "/api/summarize", json={})


def test_backend_client_falls_back_to_scanned_port(monkeypatch) -> None:
    """默认端口连不上时，自动扫描 8000-8019 找到实际运行的服务。"""
    healthy_port = {"port": None}

    def request(self, method, url, **kwargs):
        parsed = httpx.URL(str(url))
        if parsed.path == "/api/health":
            if parsed.port == 8005:
                healthy_port["port"] = parsed.port
                return httpx.Response(200, json={"status": "ok"})
            raise httpx.ConnectError("refused")
        if parsed.port == 8005:
            return httpx.Response(200, json={"task_id": "found"})
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx.Client, "request", request)
    client = mcp_server.BackendClient(base_url="http://127.0.0.1:8000")

    result = client._request("POST", "/api/summarize", json={})
    assert result["task_id"] == "found"
    assert healthy_port["port"] == 8005
    assert client.base_url == "http://127.0.0.1:8005"


def test_backend_client_raises_friendly_error_when_unreachable(monkeypatch) -> None:
    def failing_request(self, method, url, **kwargs):
        raise httpx.ConnectError("refused")

    monkeypatch.setattr(httpx.Client, "request", failing_request)
    client = mcp_server.BackendClient(base_url="http://127.0.0.1:8000")

    with pytest.raises(RuntimeError, match="请先启动服务"):
        client._request("GET", "/api/task/task-1")


def test_mcp_endpoint_mounted_on_fastapi_app() -> None:
    from starlette.routing import Mount

    from backend import main

    mounts = [route for route in main.app.routes if isinstance(route, Mount)]
    assert any(getattr(route, "path", "") == "/mcp" for route in mounts)


# ------------------------------------------------------------------ 转录出口（无 Key 路线）


@pytest.mark.asyncio
async def test_transcribe_video_sends_no_llm_config_and_never_reads_saved_keys(
    monkeypatch,
) -> None:
    """这条路线不要求本机存有 Key：payload 里没有 llm_config，连读都不读。"""
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.transcribe_video(
        video_url="https://www.bilibili.com/video/BV1xx", whisper_model="small"
    )

    payload = fake.captured["payload"]
    assert result["ok"] is True and result["task_id"] == "task-1"
    assert "llm_config" not in payload
    assert fake.llm_config_reads == 0
    assert payload["whisper_model"] == "small"
    assert payload["processing_mode"] == "reuse"
    assert "bilibili_cookie" not in payload


@pytest.mark.asyncio
async def test_transcribe_video_passes_explicit_bilibili_credentials(monkeypatch) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    await mcp_server.transcribe_video(
        video_url="https://www.bilibili.com/video/BV1xx", bilibili_sessdata="sess-1"
    )

    assert fake.captured["payload"]["bilibili_cookie"]["sessdata"] == "sess-1"


@pytest.mark.asyncio
async def test_get_transcript_forwards_task_and_format(monkeypatch) -> None:
    fake = FakeBackend()
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: fake)

    result = await mcp_server.get_transcript("task-9", output_format="json")

    assert fake.captured["transcript_request"] == ("task-9", "json")
    assert result["format"] == "json"


class TranscriptTaskBackend(FakeBackend):
    async def get_task(self, task_id):
        return {
            "status": "completed",
            "result": {"title": "T", "output": "transcript", "segment_count": 3},
        }


@pytest.mark.asyncio
async def test_transcript_task_status_points_at_get_transcript(monkeypatch) -> None:
    """`result` 里没有 markdown 不是失败，要明示下一步取转录。"""
    monkeypatch.setattr(mcp_server, "_get_backend", lambda: TranscriptTaskBackend())

    status = await mcp_server.get_task_status("task-1")
    waited = await mcp_server.wait_for_task("task-1", timeout_seconds=5)

    for payload in (status, waited):
        assert "markdown" not in payload["result"]
        assert "get_transcript" in payload["hint"]


def test_in_process_backend_transcript_paths_match_http_backend(monkeypatch) -> None:
    from fastapi import HTTPException

    from backend import main

    captured: dict = {}

    async def fake_start_transcribe(request):
        captured["request"] = request
        return {"task_id": "task-7", "reused_task_id": None}

    async def failing_transcript(task_id, output_format):
        raise HTTPException(status_code=409, detail="该任务还没有转录产物")

    monkeypatch.setattr(main, "start_transcribe", fake_start_transcribe)
    monkeypatch.setattr(main, "get_task_transcript", failing_transcript)
    backend = mcp_server.InProcessBackend()

    asyncio.run(backend.start_transcribe({"video_url": "https://b.cn/x"}))
    assert isinstance(captured["request"], main.TranscribeRequest)
    assert captured["request"].video_url == "https://b.cn/x"

    with pytest.raises(RuntimeError, match="HTTP 409"):
        asyncio.run(backend.get_transcript("task-7", "markdown"))


def test_backend_client_calls_transcribe_and_transcript_routes() -> None:
    seen: list = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append((request.method, str(request.url)))
        return httpx.Response(200, json={"task_id": "task-1"})

    client = mcp_server.BackendClient(
        base_url="http://127.0.0.1:8000", transport=httpx.MockTransport(handler)
    )
    asyncio.run(client.start_transcribe({"video_url": "https://b.cn/x"}))
    asyncio.run(client.get_transcript("task-1", "markdown"))

    assert seen == [
        ("POST", "http://127.0.0.1:8000/api/transcribe"),
        (
            "GET",
            "http://127.0.0.1:8000/api/task/task-1/transcript?output_format=markdown",
        ),
    ]


# ---- HTTP 传输层 ----
# 背景：MCP 2025-03-26 起用 Streamable HTTP 取代 HTTP+SSE，新客户端（DSH、新版
# Codex、Claude Code）只实现 streamable-http + stdio，连 SSEClientTransport 都
# 不再 import。所以 /mcp 必须是 Streamable HTTP，/mcp/sse 只为老客户端保留。

INITIALIZE_PAYLOAD = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "pytest", "version": "0"},
    },
}
STREAMABLE_HEADERS = {
    "Accept": "application/json, text/event-stream",
    "Content-Type": "application/json",
    # TestClient 默认 Host 是 testserver，会被 MCP 的 DNS rebinding 保护 421 掉
    "Host": "127.0.0.1:8000",
}


def test_streamable_route_is_mounted_before_sse_mount() -> None:
    """精确路径那条必须排在 Mount 前面。

    Starlette 的 Mount 是前缀匹配，且子应用回 404 后不会回落到下一条路由——
    /mcp/ 这种带尾斜杠的请求会先被 SSE 子应用吃掉（实测 404），所以顺序是有意义的。
    """
    from backend import main

    paths = [
        (type(route).__name__, getattr(route, "path", None))
        for route in main.app.router.routes
        if getattr(route, "path", None) == "/mcp"
    ]
    assert ("ExactPathMount", "/mcp") in paths, "Streamable HTTP 没挂到 /mcp"
    assert ("Mount", "/mcp") in paths, "旧 SSE 端点 /mcp/sse 被拿掉了，老客户端会断"
    assert paths.index(("ExactPathMount", "/mcp")) < paths.index(("Mount", "/mcp"))


def test_streamable_http_handshake_and_tools_list() -> None:
    """真握手一次再列工具：新客户端只走这条路，连不上等于整个功能不存在。

    走的是主应用的 lifespan（session manager 在那里启动）——挂载子应用的 lifespan
    不会被执行，漏了这一步每个请求都会以 "Task group is not initialized" 失败。
    """
    from fastapi.testclient import TestClient

    from backend import main

    with TestClient(main.app) as client:
        # /mcp/ 带尾斜杠也要通：客户端填地址时常手滑带上
        for path in ("/mcp", "/mcp/"):
            response = client.post(path, json=INITIALIZE_PAYLOAD, headers=STREAMABLE_HEADERS)
            assert response.status_code == 200, response.text
            assert response.headers["content-type"].startswith("text/event-stream")
            assert '"serverInfo"' in response.text
            assert "VideoToNo" in response.text

        session_id = response.headers.get("mcp-session-id")
        assert session_id, "初始化响应没给 session id，会话没法续下去"

        listed = client.post(
            "/mcp",
            json={"jsonrpc": "2.0", "id": 2, "method": "tools/list", "params": {}},
            headers={**STREAMABLE_HEADERS, "mcp-session-id": session_id},
        )
        assert listed.status_code == 200, listed.text
        assert "transcribe_video" in listed.text
        assert "get_transcript" in listed.text
