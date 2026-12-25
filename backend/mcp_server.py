"""VideoToNo MCP Server：把「视频链接 → Markdown 笔记」能力暴露为 MCP 工具。

接入方式（三种传输，工具完全相同）：
- stdio：`python -m backend.mcp_server`，供 Codex CLI、Cherry Studio 等以本地命令方式接入；
- Streamable HTTP：挂载在 FastAPI 的 `/mcp`（见 main.py），**MCP 2025-03-26 起的标准远程
  传输**，DSH / 新版 Codex / Claude Code 这类新客户端只实现它和 stdio，走这条；
- SSE：挂载在 `/mcp/sse`，旧传输（协议里已降级为 legacy），只为 Cherry Studio 等
  老客户端留着——新客户端普遍连 `SSEClientTransport` 都不再 import。

任务实际由本地后端进程执行，MCP 只是访问通道，因此从 UI、Cherry Studio 还是 Codex
提交，看到的都是同一份任务状态；Whisper 模型缓存、任务目录等全部复用本机资源。

LLM 接口 Key 与 B 站凭据可由后端统一保管（workspace/llm_keys.json 与
bili_credentials.json）：调用 summarize_video 时省略 api_key / bilibili_* 参数
即自动使用已保存的配置，无需每次手动提供。Key 与保存时的接口地址绑定，
换网关或换 Provider 时不会借用别的地址的 Key。

自带模型的客户不必配这把 Key：transcribe_video / get_transcript 走
`/api/transcribe` 与 `/api/task/{id}/transcript`，只做字幕抓取或本地转写，
全程不碰大模型，拿到的是带时间轴的原始转录，笔记结构与风格由客户端自己定。
"""
from __future__ import annotations

import asyncio
import os
import warnings
from typing import Any

import httpx
from mcp.server.fastmcp import FastMCP
from mcp.server.transport_security import TransportSecuritySettings

# mcp SDK 的 FastMCP Settings 模型里 lifespan 字段带泛型前向引用，
# pydantic-settings 每次启动都会打印 IncompleteFieldDefinitionWarning。
# 该字段由 SDK 内部直接赋值、不从环境变量读取，告警无实际影响；
# 这里静默掉，避免普通用户把它误当成程序故障（v1.1.5）。
warnings.filterwarnings("ignore", message=r"Field 'lifespan' has an incomplete definition.*")

DEFAULT_BACKEND_URL = "http://127.0.0.1:8000"
PORT_SCAN_RANGE = 20
HTTP_TIMEOUT = httpx.Timeout(20.0)

mcp = FastMCP(
    "VideoToNo",
    # SDK 只在 host 是本机回环时才自动开 DNS rebinding 保护，且允许的主机写成
    # "127.0.0.1:*"（必须带端口）。本服务只监听回环，保护该开——但不能因为客户端
    # 把 Host 写成不带端口的形式就 421，所以两种写法都列进去。
    transport_security=TransportSecuritySettings(
        enable_dns_rebinding_protection=True,
        allowed_hosts=[
            "127.0.0.1:*",
            "localhost:*",
            "[::1]:*",
            "127.0.0.1",
            "localhost",
            "[::1]",
        ],
    ),
    instructions=(
        "VideoToNo 本地视频处理服务：输入 B 站 / YouTube 等视频链接，可拿到带时间轴的转录或成品笔记。\n"
        "**先选路线**：如果你（宿主 agent）本身就有可用的模型，优先用 transcribe_video 提交 + "
        "get_transcript 取正文——这条路不需要 API Key，转录内容由你自己组织结构与风格，"
        "不受内置笔记模板限制；只有用户明确要一份成品笔记、或视频很长希望后台跑完时，"
        "才用 summarize_video（它按本机保存的 Key 调大模型，产出固定风格的 Markdown 笔记）。\n"
        "两条路的任务状态是同一份：提交后用 wait_for_task 等终态（每次最多等待 45 秒，可重复调用），"
        "不要频繁轮询 get_task_status（仅在需要中间进度时用它）。"
        "已经走完转写的任务（包括后来生成笔记失败的）都能用 get_transcript 直接取转录，不必重跑。\n"
        "LLM 配置与 B 站凭据支持保存到本机（save_llm_config / save_bilibili_credentials），"
        "保存后调用 summarize_video 时无需再传 api_key 或 bilibili_* 参数；"
        "Key 按接口地址保管，只会被复用给保存它的那个端点，可用 get_saved_config 或 "
        "list_llm_keys 查看本机已保存哪些地址（脱敏）。若用户已保存过配置，不要重复索要。"
    ),
)


def _extract_detail(response: httpx.Response) -> str:
    try:
        data = response.json()
    except ValueError:
        return response.text[:300]
    return str(
        data.get("detail") or data.get("error") or data.get("message") or response.text[:300]
    )


class BackendClient:
    """stdio 模式后端：通过 HTTP 调用本地 VideoToNo（带端口自动发现）。"""

    def __init__(self, base_url: str = "", transport: Any = None) -> None:
        self.base_url = (base_url or DEFAULT_BACKEND_URL).rstrip("/")
        # trust_env=False：本地回环服务不走系统代理（代理会拦截 localhost 请求）
        self._client = httpx.Client(
            timeout=HTTP_TIMEOUT, transport=transport, trust_env=False
        )

    async def start_summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request, "POST", "/api/summarize", json=payload
        )

    async def start_transcribe(self, payload: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request, "POST", "/api/transcribe", json=payload
        )

    async def get_task(self, task_id: str) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", f"/api/task/{task_id}")

    async def get_transcript(self, task_id: str, output_format: str) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request,
            "GET",
            f"/api/task/{task_id}/transcript",
            params={"output_format": output_format},
        )

    async def whisper_models(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", "/api/whisper-models")

    async def get_llm_config(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", "/api/llm-config")

    async def list_llm_keys(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", "/api/llm-keys")

    async def save_llm_config(self, config: dict[str, Any]) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request, "POST", "/api/llm-config", json=config
        )

    async def get_bili_credentials(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", "/api/bili-credentials")

    async def save_bili_credentials(self, credentials: dict[str, str]) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request, "POST", "/api/bili-credentials", json=credentials
        )

    async def get_youtube_credentials(self) -> dict[str, Any]:
        return await asyncio.to_thread(self._request, "GET", "/api/youtube-credentials")

    async def save_youtube_credentials(self, cookies_txt: str) -> dict[str, Any]:
        return await asyncio.to_thread(
            self._request, "POST", "/api/youtube-credentials", json={"cookies_txt": cookies_txt}
        )

    def _request(self, method: str, path: str, **kwargs: Any) -> dict[str, Any]:
        try:
            response = self._client.request(method, f"{self.base_url}{path}", **kwargs)
        except httpx.HTTPError as exc:
            discovered = _discover_backend_url(self.base_url)
            if discovered == self.base_url:
                raise RuntimeError(
                    f"无法连接本地 VideoToNo 服务（{self.base_url}）。"
                    "请先启动服务（python launcher.py 或 start.ps1）后再试。"
                ) from exc
            # 端口扫描找到实际运行的服务（launcher 会在 8000-8019 之间选端口）
            self.base_url = discovered
            return self._request(method, path, **kwargs)
        if response.status_code >= 400:
            raise RuntimeError(
                f"VideoToNo 后端返回错误（HTTP {response.status_code}）：{_extract_detail(response)}"
            )
        return response.json()


def _discover_backend_url(current: str) -> str:
    """在当前地址连不上时，扫描 8000-8019 寻找正在运行的 VideoToNo 服务。"""
    for port in range(8000, 8000 + PORT_SCAN_RANGE):
        url = f"http://127.0.0.1:{port}"
        if url == current:
            continue
        try:
            response = httpx.get(f"{url}/api/health", timeout=1.0, trust_env=False)
            if response.status_code == 200 and response.json().get("status") == "ok":
                return url
        except Exception:
            continue
    return current


class InProcessBackend:
    """SSE 挂载在 FastAPI 进程内时使用：直接调用同进程端点函数。

    HTTP 自调会被 uvicorn 的 SSE 长连接占用事件循环而互相等待（自调死锁），
    因此挂载模式不走 HTTP，改为进程内调用。任务状态天然与网页端一致。
    """

    async def start_summarize(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .main import SummarizeRequest, start_summarize

        request = SummarizeRequest(**payload)
        return await start_summarize(request)

    async def start_transcribe(self, payload: dict[str, Any]) -> dict[str, Any]:
        from .main import TranscribeRequest, start_transcribe

        return await start_transcribe(TranscribeRequest(**payload))

    async def get_task(self, task_id: str) -> dict[str, Any]:
        from .main import get_task_status

        return await get_task_status(task_id)

    async def get_transcript(self, task_id: str, output_format: str) -> dict[str, Any]:
        from fastapi import HTTPException

        from .main import get_task_transcript

        try:
            return await get_task_transcript(task_id, output_format)
        except HTTPException as exc:
            raise RuntimeError(f"VideoToNo 后端返回错误（HTTP {exc.status_code}）：{exc.detail}") from exc

    async def whisper_models(self) -> dict[str, Any]:
        from .main import whisper_models_status

        return await whisper_models_status()

    async def get_llm_config(self) -> dict[str, Any]:
        from .main import get_llm_config

        return await get_llm_config()

    async def list_llm_keys(self) -> dict[str, Any]:
        from .main import get_llm_keys

        return await get_llm_keys()

    async def save_llm_config(self, config: dict[str, Any]) -> dict[str, Any]:
        from .main import LLMConfigPayload, save_llm_config

        return await save_llm_config(LLMConfigPayload(**config))

    async def get_bili_credentials(self) -> dict[str, Any]:
        from .main import get_bili_credentials

        return await get_bili_credentials()

    async def save_bili_credentials(self, credentials: dict[str, str]) -> dict[str, Any]:
        from .main import BiliCredentialsPayload, save_bili_credentials

        return await save_bili_credentials(BiliCredentialsPayload(**credentials))

    async def get_youtube_credentials(self) -> dict[str, Any]:
        from .main import get_youtube_credentials

        return await get_youtube_credentials()

    async def save_youtube_credentials(self, cookies_txt: str) -> dict[str, Any]:
        from .main import YouTubeCredentialsPayload, save_youtube_credentials

        return await save_youtube_credentials(
            YouTubeCredentialsPayload(cookies_txt=cookies_txt)
        )


_backend: BackendClient | InProcessBackend | None = None


def use_http_backend(base_url: str = "") -> None:
    """stdio 模式：通过 HTTP 调用本地后端（支持端口自动发现）。"""
    global _backend
    _backend = BackendClient(base_url or os.getenv("VIDEOTONOTES_BACKEND_URL", ""))


def use_in_process_backend() -> None:
    """SSE 挂载模式：由 main.py 调用，直接使用同进程端点函数。"""
    global _backend
    _backend = InProcessBackend()


def build_streamable_app() -> Any:
    """构造 Streamable HTTP 子应用（`/mcp`，MCP 2025-03-26 起的标准远程传输）。

    返回的 Starlette 应用把 lifespan 写成 `session_manager.run()`，但 Starlette 的
    Mount 与 FastAPI 都不会执行被挂载子应用的 lifespan——真挂上去以后每个请求都会以
    "Task group is not initialized" 失败。所以这里只负责造应用，session manager 交给
    `streamable_session_manager()` 取出去，由主应用的 lifespan 启动（见 main.py）。
    """
    return mcp.streamable_http_app()


def streamable_session_manager() -> Any:
    """Streamable HTTP 的会话管理器。必须在 `build_streamable_app()` 之后调用。"""
    return mcp.session_manager


def _get_backend() -> BackendClient | InProcessBackend:
    global _backend
    if _backend is None:
        use_http_backend()
    return _backend


async def _resolve_llm_config(
    backend: BackendClient | InProcessBackend,
    api_key: str | None,
    model_type: str | None,
    model: str | None,
    base_url: str | None,
) -> dict[str, Any]:
    """组装 llm_config。

    显式 ``api_key`` 时完全按调用方参数走。省略 ``api_key`` 时，**不再把调用方的
    model_type/base_url 覆盖到已保存的配置上**——那种混合正是"A 端点的 Key 被发给
    B 端点"的来路。改为只透传调用方点名的字段，由后端按接口地址决定能否复用本机 Key。
    """
    if api_key:
        config: dict[str, Any] = {"model_type": model_type or "deepseek", "api_key": api_key}
        if base_url:
            config["base_url"] = base_url
        if model:
            config["model"] = model
        return config
    if model_type or base_url or model:
        targeted: dict[str, Any] = {"model_type": model_type or "deepseek", "api_key": ""}
        if base_url:
            targeted["base_url"] = base_url
        if model:
            targeted["model"] = model
        return targeted
    saved = await backend.get_llm_config()
    if not saved.get("saved"):
        keys = await backend.list_llm_keys()
        raise RuntimeError(
            "未提供 api_key，且本机没有可复用的 LLM 配置。"
            f"本机已保存密钥的接口：{_describe_saved_keys(keys)}。"
            "请先调用 save_llm_config 保存对应接口地址的配置，或在调用中传入 api_key。"
        )
    config = {
        "model_type": saved.get("model_type") or "deepseek",
        # 空串 = 让本地后端在执行时按接口地址取本机已存的 Key；
        # HTTP 状态接口从不返回密钥原文，这里也不返回。
        "api_key": "",
    }
    if saved.get("base_url"):
        config["base_url"] = saved["base_url"]
    if saved.get("model"):
        config["model"] = saved["model"]
    return config


def _describe_saved_keys(status: dict[str, Any]) -> str:
    entries = status.get("entries") or []
    if not entries:
        return "（无）"
    return "、".join(
        f"{entry.get('label') or entry.get('host')}（{entry.get('host')}）"
        for entry in entries
    )


async def _resolve_bili_cookie(
    backend: BackendClient | InProcessBackend,
    sessdata: str | None,
    bili_jct: str | None,
    buvid3: str | None,
) -> dict[str, str] | None:
    """显式传入的凭据优先；否则使用本机已保存的 B 站凭据。"""
    if sessdata or bili_jct or buvid3:
        return {
            "sessdata": sessdata or "",
            "bili_jct": bili_jct or "",
            "buvid3": buvid3 or "",
        }
    saved = await backend.get_bili_credentials()
    if saved.get("saved"):
        # Omitting the cookie lets the local backend resolve its private copy.
        return None
    return None


@mcp.tool()
async def summarize_video(
    video_url: str,
    api_key: str | None = None,
    model_type: str | None = None,
    model: str | None = None,
    base_url: str | None = None,
    summary_style: str = "detailed",
    reasoning_effort: str = "auto",
    whisper_model: str = "base",
    use_gpu: bool = False,
    screenshot_mode: str = "off",
    screenshot_quality: str = "readable",
    include_screenshots: bool = False,
    screenshot_interval: int | None = None,
    prefer_subtitles: bool = True,
    source_preference: str | None = None,
    processing_mode: str = "reuse",
    bilibili_sessdata: str | None = None,
    bilibili_bili_jct: str | None = None,
    bilibili_buvid3: str | None = None,
) -> dict[str, Any]:
    """提交视频总结任务（异步执行，立即返回任务 ID，用 get_task_status 轮询）。

    Args:
        video_url: B 站 / YouTube 等视频链接，必填。
        api_key: 大模型 API Key。可省略：省略时使用本机已保存的配置（save_llm_config）。
        model_type: 模型服务商（deepseek/openai/glm/qwen/moonshot/custom）；省略时用已保存配置。
        model: 模型 ID；省略时用已保存配置或服务商默认模型。
        base_url: 自定义 OpenAI 兼容接口地址（custom 必填）。
        summary_style: detailed=详细笔记+点评分析 / faithful=详细复原 / concise=精简摘要。
        reasoning_effort: auto（模型默认）/ off / high / max。
        whisper_model: 无字幕时的转写模型（tiny/base/small/medium/large-v3/turbo）。
        use_gpu: 是否启用 NVIDIA GPU 转写。
        include_screenshots: 是否附带定时截图（兼容旧参数的简写，等价于
            screenshot_mode="interval"；显式给 screenshot_mode 时以它为准）。
        screenshot_mode: off=不截图 / interval=定时截图（旧行为）/ locate=只准备素材源，
            等用户在网页里点正文块的按钮再抽帧。
        screenshot_quality: preview=360p / readable=720p（默认）/ sharp=1080p，
            仅视频链接源可生效；本地文件源始终用原片。
        screenshot_interval: 截图间隔秒数（5-300），仅 interval 档使用；省略按 30。
        prefer_subtitles: 优先使用平台字幕（默认开启）。
        source_preference: 起点档 auto/up_subtitle/platform_subtitle/ai_subtitle/asr
            （省略=auto；显式给档时优先于 prefer_subtitles）。
        processing_mode: reuse=复用同链接已有转录 / restart=从头处理。
        bilibili_sessdata/bilibili_bili_jct/bilibili_buvid3: B 站凭据（可省略，
            省略时使用已保存凭据；未保存也能处理，只是可能读不到 AI 字幕）。
    """
    backend = _get_backend()
    llm_config = await _resolve_llm_config(backend, api_key, model_type, model, base_url)

    payload: dict[str, Any] = {
        "video_url": video_url,
        "processing_mode": processing_mode,
        "summary_style": summary_style,
        "reasoning_effort": reasoning_effort,
        "prefer_subtitles": prefer_subtitles,
        "source_preference": source_preference,
        "screenshot_mode": screenshot_mode if screenshot_mode != "off" or not include_screenshots
        else "interval",        "screenshot_quality": screenshot_quality,
        "include_screenshots": include_screenshots,
        "screenshot_interval": screenshot_interval,
        "whisper_model": whisper_model,
        "use_gpu": use_gpu,
        "llm_config": llm_config,
    }
    bili_cookie = await _resolve_bili_cookie(
        backend, bilibili_sessdata, bilibili_bili_jct, bilibili_buvid3
    )
    if bili_cookie:
        payload["bilibili_cookie"] = bili_cookie

    data = await backend.start_summarize(payload)
    task_id = data.get("task_id")
    if not task_id:
        raise RuntimeError(f"后端未返回任务 ID：{data}")
    hint = f"任务已提交：{task_id}"
    if data.get("reused_task_id"):
        hint += f"（复用任务 {data['reused_task_id']} 的转录）"
    return {"ok": True, "task_id": task_id, "hint": hint + "，请用 get_task_status 轮询进度。"}


@mcp.tool()
async def transcribe_video(
    video_url: str,
    whisper_model: str = "base",
    use_gpu: bool = False,
    prefer_subtitles: bool = True,
    source_preference: str | None = None,
    processing_mode: str = "reuse",
    bilibili_sessdata: str | None = None,
    bilibili_bili_jct: str | None = None,
    bilibili_buvid3: str | None = None,
) -> dict[str, Any]:
    """只做「视频 → 带时间轴转录」，不调用任何大模型，因此不需要 API Key。

    宿主 agent 自带模型时这是首选路径：本工具负责取字幕或离线转写，
    你拿到原料后自己决定笔记结构、语言与风格，不必先给本机配一把 Key，
    也不会被套进固定笔记模板。要一键成品笔记（或超长视频后台跑批）才用
    summarize_video。提交后同样用 wait_for_task 等终态，再用 get_transcript 取正文。

    Args:
        video_url: B 站 / YouTube 等视频链接，必填。
        whisper_model: 无字幕时的本地转写模型（tiny/base/small/medium/large-v3/turbo）。
        use_gpu: 是否启用 NVIDIA GPU 转写。
        prefer_subtitles: 优先使用平台字幕（默认开启，命中时不跑转写、几乎秒回）。
        source_preference: 起点档 auto/up_subtitle/platform_subtitle/ai_subtitle/asr
            （省略=auto；显式给档时优先于 prefer_subtitles）。        processing_mode: reuse=复用同链接已有转录 / restart=从头处理。
        bilibili_sessdata/bilibili_bili_jct/bilibili_buvid3: B 站凭据（可省略，
            省略时使用本机已保存凭据；未保存也能处理，只是可能读不到 AI 字幕）。
    """
    backend = _get_backend()
    payload: dict[str, Any] = {
        "video_url": video_url,
        "processing_mode": processing_mode,
        "prefer_subtitles": prefer_subtitles,
        "source_preference": source_preference,
        "whisper_model": whisper_model,
        "use_gpu": use_gpu,
    }
    bili_cookie = await _resolve_bili_cookie(
        backend, bilibili_sessdata, bilibili_bili_jct, bilibili_buvid3
    )
    if bili_cookie:
        payload["bilibili_cookie"] = bili_cookie

    data = await backend.start_transcribe(payload)
    task_id = data.get("task_id")
    if not task_id:
        raise RuntimeError(f"后端未返回任务 ID：{data}")
    hint = f"转录任务已提交：{task_id}"
    if data.get("reused_task_id"):
        hint += f"（复用任务 {data['reused_task_id']} 的转录）"
    return {
        "ok": True,
        "task_id": task_id,
        "hint": hint + "，请用 wait_for_task 等待完成，再用 get_transcript 取带时间轴的转录。",
    }


@mcp.tool()
async def wait_for_task(
    task_id: str,
    timeout_seconds: int = 45,
    include_markdown: bool = True,
) -> dict[str, Any]:
    """等待视频总结任务达到终态（completed / failed / cancelled），最长等待 timeout_seconds 秒。

    任务仍在处理中时本工具会持续等待，到终态或超时才返回；
    建议用它代替频繁轮询 get_task_status（一次等待最多 45 秒，可重复调用）。

    Args:
        task_id: summarize_video 返回的任务 ID。
        timeout_seconds: 最长等待秒数（5-60）。
        include_markdown: 为 False 时省略笔记正文。
    """
    timeout_seconds = max(5, min(timeout_seconds, 60))
    backend = _get_backend()
    loop = asyncio.get_running_loop()
    deadline = loop.time() + timeout_seconds
    waited = 0.0
    while True:
        data = await backend.get_task(task_id)
        if data.get("status") in {"completed", "failed", "cancelled"}:
            break
        remaining = deadline - loop.time()
        if remaining <= 0:
            break
        await asyncio.sleep(min(2.0, remaining))
        waited += min(2.0, remaining)
    data["waited_seconds"] = round(waited, 1)
    if data.get("status") not in {"completed", "failed", "cancelled"}:
        data["hint"] = "任务仍在处理中，可再次调用 wait_for_task 继续等待。"
    if not include_markdown and data.get("result") and "markdown" in data["result"]:
        data = {
            **data,
            "result": {key: value for key, value in data["result"].items() if key != "markdown"},
        }
    return _annotate_task_payload(data)


def _annotate_task_payload(data: dict[str, Any]) -> dict[str, Any]:
    """纯转录任务的 result 里没有 markdown，明示下一步该取转录而不是以为失败。"""
    result = data.get("result")
    if isinstance(result, dict) and result.get("output") == "transcript":
        hint = data.get("hint") or ""
        next_step = "该任务只做到转录为止（没有笔记正文），请用 get_transcript 取正文。"
        data["hint"] = f"{hint} {next_step}".strip()
    return data


@mcp.tool()
async def get_task_status(task_id: str, include_markdown: bool = True) -> dict[str, Any]:
    """查询视频总结任务的进度与结果。

    Args:
        task_id: summarize_video 返回的任务 ID。
        include_markdown: 为 False 时省略笔记正文，只返回状态概要（减少输出量）。
    """
    data = await _get_backend().get_task(task_id)
    if not include_markdown and data.get("result") and "markdown" in data["result"]:
        data = {
            **data,
            "result": {key: value for key, value in data["result"].items() if key != "markdown"},
        }
    return _annotate_task_payload(data)


@mcp.tool()
async def get_transcript(task_id: str, output_format: str = "markdown") -> dict[str, Any]:
    """取某个任务的带时间轴转录正文（不调用大模型，纯粹的字幕/转写结果）。

    任何已经走完转写阶段的任务都能取，包括后来生成笔记失败的任务——转录在盘上，
    不需要重跑。超长视频可以用 `output_format="json"` 拿分段，或直接读
    `get_task_status` 里 `result.output_directory` 下的 transcript.json 自行切片。

    Args:
        task_id: 任务 ID（transcribe_video 提交的，或历史笔记任务的）。
        output_format: markdown=整篇人读版（每行 `[MM:SS-MM:SS] 正文`）/
            json=分段数组（时间为秒）/ srt=SubRip 字幕正文（可直接落盘进播放器）。
    """
    return await _get_backend().get_transcript(task_id, output_format)


@mcp.tool()
async def list_whisper_models() -> dict[str, Any]:
    """列出 Whisper 语音模型在本机的缓存状态（cached 已缓存 / incomplete 不完整 / missing 未下载）。"""
    return await _get_backend().whisper_models()


@mcp.tool()
async def save_llm_config(
    api_key: str,
    model_type: str = "deepseek",
    model: str | None = None,
    base_url: str | None = None,
    label: str | None = None,
) -> dict[str, Any]:
    """把某个接口地址的大模型配置保存到本机（Windows 下用 DPAPI 加密，其他平台明文并如实上报）。

    Key 与"接口地址"绑定：只有调用 summarize_video 时的 provider/base_url 指向同一个
    端点，才会复用这把 Key，不会把它发给别的网关。保存后调用 summarize_video
    可省略 api_key / model_type / model。
    """
    config: dict[str, Any] = {"model_type": model_type, "api_key": api_key}
    if model:
        config["model"] = model
    if base_url:
        config["base_url"] = base_url
    if label:
        config["label"] = label
    saved = await _get_backend().save_llm_config(config)
    return {
        "saved": True,
        "model_type": model_type,
        "model": model,
        "label": saved.get("label") or label,
        "hint": "已保存到本机。之后对该接口调用 summarize_video 可省略 api_key。",
    }


@mcp.tool()
async def list_llm_keys() -> dict[str, Any]:
    """列出本机已保存密钥的接口地址（只返回掩码，绝不返回 Key 原文）与加密方式。"""
    return await _get_backend().list_llm_keys()


@mcp.tool()
async def save_bilibili_credentials(
    sessdata: str,
    bili_jct: str = "",
    buvid3: str = "",
) -> dict[str, Any]:
    """把 B 站访问凭据保存到本机（与 API Key 同一套本机加密）。

    保存后处理 B 站视频会自动携带这些凭据（优先使用 AI 字幕），无需每次传入。
    SESSDATA / bili_jct 用信封加密写入 workspace/bili_credentials.json，
    Windows 上绑定当前登录账户（换机器或换账户就解不开，需重新保存）；
    非 Windows 回退明文。实际存储方式看 /api/health 的 llm_key_storage。
    服务仅本机回环可访问，但仍不要把该文件或整个工作目录分享给别人。
    """
    await _get_backend().save_bili_credentials(
        {"sessdata": sessdata, "bili_jct": bili_jct, "buvid3": buvid3}
    )
    return {"saved": True, "hint": "已保存。之后处理 B 站视频将自动使用这些凭据。"}


@mcp.tool()
async def save_youtube_cookies(cookies_txt: str) -> dict[str, Any]:
    """把 YouTube 的 Netscape 格式 cookies.txt 保存到本机（与 API Key 同一套本机加密）。

    用于解决 YouTube 触发机器人验证（Sign in to confirm you're not a bot）或年龄限制。
    仅提取并保留 youtube.com / google.com 域名条目，使用 DPAPI 加密写入
    workspace/youtube_credentials.json（绝不回显原文）；保存后处理 YouTube 视频自动携带。
    """
    status = await _get_backend().save_youtube_credentials(cookies_txt)
    return {
        "saved": bool(status.get("saved", True)),
        "cookie_count": int(status.get("cookie_count") or 0),
        "has_login_cookies": bool(status.get("has_login_cookies")),
        "hint": (
            "已加密保存到本机，之后处理 YouTube 视频将自动携带。"
            if status.get("has_login_cookies")
            else "已保存到本机，但未检测到登录态 Cookie（SID/LOGIN_INFO）；如仍触发机器人验证请登录 YouTube 后重新导出。"
        ),
    }


@mcp.tool()
async def get_saved_config() -> dict[str, Any]:
    """查看本机已保存的 LLM 配置、B 站与 YouTube 凭据状态（敏感信息脱敏显示）。"""
    backend = _get_backend()
    llm = await backend.get_llm_config()
    keys = await backend.list_llm_keys()
    bili = await backend.get_bili_credentials()
    yt_getter = getattr(backend, "get_youtube_credentials", None)
    youtube = await yt_getter() if callable(yt_getter) else {"saved": False}
    return {
        "llm_config": {
            "saved": bool(llm.get("saved")),
            "model_type": llm.get("model_type"),
            "model": llm.get("model"),
            "api_key_masked": llm.get("api_key_masked"),
        },
        # 本机可免传参复用 Key 的所有接口；llm_config 只是其中最近保存的那一条。
        "endpoints": [
            {
                "label": entry.get("label"),
                "host": entry.get("host"),
                "provider": entry.get("provider"),
                "model": entry.get("model"),
                "api_key_masked": entry.get("api_key_masked"),
            }
            for entry in (keys.get("entries") or [])
        ],
        "key_storage": (keys.get("storage") or {}).get("algorithm"),
        "bilibili_credentials": {
            "saved": bool(bili.get("saved")),
            "sessdata_masked": bili.get("sessdata_masked"),
        },
        "youtube_credentials": {
            "saved": bool(youtube.get("saved")),
            "cookie_count": int(youtube.get("cookie_count") or 0),
            "has_login_cookies": bool(youtube.get("has_login_cookies")),
            "source": youtube.get("source"),
        },
    }


def main() -> None:
    mcp.run(transport="stdio")


if __name__ == "__main__":
    main()
