"""在线语音识别适配器：OpenAI 兼容接口 / 阿里云 DashScope / 腾讯云。

三家都只做一件事：把本机音频交给云端识别，拿回带时间戳的分段。入口
:func:`transcribe` 返回与本地引擎同一份结构（``segments`` / ``language`` /
``duration`` / ``device`` …），任务编排层不需要知道转写是在本机还是云端做的。

本机音频没有公网 URL，所以三条路都先由 :mod:`backend.asr_audio` 压成 16kHz
单声道 mp3 并按各家体积上限切段：

- OpenAI 兼容：直接 multipart 上传每段（``/audio/transcriptions``）
- DashScope：先换官方的临时 ``oss://`` 链接，再提交异步 Paraformer 任务并轮询
- 腾讯云：本机音频只能走 ``SourceType=1`` 的 base64，**单文件必须小于 5MB**，
  所以长音频必须切段逐个提交（否则得先传 COS，那是另一套凭据）

API Key 由调用方解析好传进来（页面内存里的那份，或本机按接口地址加密存的那份）；
本模块不碰密钥存储，也不把密钥写进任何日志。
"""
from __future__ import annotations

import asyncio
import base64
import hashlib
import hmac
import json
import re
import shutil
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable
from urllib.parse import urlparse

from .asr_audio import AudioChunk, split_for_upload
from .transcript import TranscriptSegment
from .whisper_asr import TranscriptionCancelledError

REQUEST_TIMEOUT_SECONDS = 300.0
UPLOAD_TIMEOUT_SECONDS = 600.0
POLL_INTERVAL_SECONDS = 5.0
POLL_TIMEOUT_SECONDS = 3 * 3600.0
_SENTENCE_SPLIT_RE = re.compile(r"(?<=[。！？.!?；;])")


class OnlineTranscriptionError(RuntimeError):
    """在线转写失败；消息面向用户，不含任何密钥。"""


@dataclass(frozen=True)
class ProviderSpec:
    label: str
    default_base_url: str
    default_model: str
    max_bytes: int
    editable_base_url: bool
    key_hint: str


PROVIDERS: dict[str, ProviderSpec] = {
    "openai": ProviderSpec(
        label="OpenAI 兼容接口",
        default_base_url="https://api.openai.com/v1",
        default_model="whisper-1",
        max_bytes=25 * 1024 * 1024,
        editable_base_url=True,
        key_hint="填该接口的 API Key（sk-…）",
    ),
    "dashscope": ProviderSpec(
        label="阿里云 DashScope",
        default_base_url="https://dashscope.aliyuncs.com",
        default_model="paraformer-v2",
        max_bytes=512 * 1024 * 1024,
        editable_base_url=False,
        key_hint="填百炼的 API Key（sk-…）",
    ),
    "tencent": ProviderSpec(
        label="腾讯云语音识别",
        default_base_url="https://asr.tencentcloudapi.com",
        default_model="16k_zh",
        # 官方硬限制是「本地音频文件不能大于 5MB」，留一点余量给 base64 后的 JSON 体
        max_bytes=4_500_000,
        editable_base_url=False,
        key_hint="填 SecretId:SecretKey（用半角冒号隔开）",
    ),
}


def is_online_provider(value: str | None) -> bool:
    return (value or "").strip().lower() in PROVIDERS


def normalize_base_url(provider: str, base_url: str) -> str:
    spec = PROVIDERS[provider]
    value = (base_url or "").strip() or spec.default_base_url
    if "://" not in value:
        value = f"https://{value}"
    value = value.rstrip("/")
    for suffix in ("/audio/transcriptions", "/audio/speech"):
        if value.lower().endswith(suffix):
            value = value[: -len(suffix)]
    return value


async def transcribe(
    media_path: Path,
    *,
    provider: str,
    base_url: str,
    model: str,
    api_key: str,
    work_dir: Path,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[float, float], None] | None = None,
) -> dict[str, Any]:
    """把一个本机媒体文件交给云端转写，返回与本地引擎同结构的结果。"""
    key = (provider or "").strip().lower()
    if key not in PROVIDERS:
        raise OnlineTranscriptionError(f"不支持的在线转写服务：{provider}")
    secret = (api_key or "").strip()
    if not secret:
        raise OnlineTranscriptionError(
            "没有可用的 API Key：请在识别设置里填写，或先保存到本机"
        )
    spec = PROVIDERS[key]
    endpoint = normalize_base_url(key, base_url)
    model_name = (model or "").strip() or spec.default_model

    started = time.monotonic()
    chunk_dir = work_dir / "online_chunks"
    try:
        chunks = await asyncio.to_thread(
            split_for_upload,
            media_path,
            chunk_dir,
            max_bytes=spec.max_bytes,
            cancel_event=cancel_event,
            progress_callback=progress_callback,
        )
        if not chunks:
            raise OnlineTranscriptionError("音频里没有可上传的内容")
        total = sum(chunk.duration for chunk in chunks)
        async with _Http(REQUEST_TIMEOUT_SECONDS) as http:
            if key == "openai":
                segments, language = await _transcribe_openai(
                    http, chunks, endpoint, model_name, secret, cancel_event, progress_callback
                )
            elif key == "dashscope":
                segments, language = await _transcribe_dashscope(
                    http, chunks, endpoint, model_name, secret, cancel_event, progress_callback
                )
            else:
                segments, language = await _transcribe_tencent(
                    http, chunks, endpoint, model_name, secret, cancel_event, progress_callback
                )
    except TranscriptionCancelledError as exc:
        raise asyncio.CancelledError("转写已被用户取消") from exc
    except OnlineTranscriptionError:
        raise
    except asyncio.CancelledError:
        raise
    except Exception as exc:  # noqa: BLE001
        raise OnlineTranscriptionError(f"{spec.label} 转写失败：{exc}") from exc
    finally:
        # 上传完的分段只是中间产物，不留在任务目录里占地方
        shutil.rmtree(chunk_dir, ignore_errors=True)

    return {
        "text": " ".join(segment.text for segment in segments),
        "segments": segments,
        "language": language or "zh",
        "language_probability": None,
        "device": "云端",
        "model": model_name,
        "requested_model": model_name,
        "duration": total,
        "duration_after_vad": total,
        "fallback_note": None,
        "model_load_seconds": 0.0,
        "transcribe_seconds": round(time.monotonic() - started, 1),
    }


# --------------------------------------------------------------------------
# HTTP：先按系统代理发，连不上再直连（与 LLM 通道同一条教训）
# --------------------------------------------------------------------------


class _Http:
    def __init__(self, timeout: float) -> None:
        import httpx

        self._httpx = httpx
        self._timeout = timeout
        self._client = httpx.AsyncClient(timeout=timeout)
        self._direct = False

    async def __aenter__(self) -> "_Http":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        await self._client.aclose()

    async def request(self, method: str, url: str, **kwargs: Any):
        try:
            return await self._client.request(method, url, **kwargs)
        except (self._httpx.ConnectError, self._httpx.ConnectTimeout):
            if self._direct:
                raise
            # 系统代理把连接掐了：换直连重试一次，之后一直走直连
            await self._client.aclose()
            self._client = self._httpx.AsyncClient(timeout=self._timeout, trust_env=False)
            self._direct = True
            return await self._client.request(method, url, **kwargs)


def _describe_response(response: Any, action: str) -> str:
    body = (response.text or "").strip().replace("\n", " ")
    if len(body) > 300:
        body = body[:300] + "…"
    return f"{action}失败（HTTP {response.status_code}）：{body or '响应为空'}"


def _check_cancel(cancel_event: threading.Event | None) -> None:
    if cancel_event is not None and cancel_event.is_set():
        raise TranscriptionCancelledError()


# --------------------------------------------------------------------------
# OpenAI 兼容
# --------------------------------------------------------------------------


async def _transcribe_openai(
    http: _Http,
    chunks: list[AudioChunk],
    base_url: str,
    model: str,
    api_key: str,
    cancel_event: threading.Event | None,
    progress_callback: Callable[[float, float], None] | None,
) -> tuple[list[TranscriptSegment], str]:
    url = f"{base_url}/audio/transcriptions"
    headers = {"Authorization": f"Bearer {api_key}"}
    total = sum(chunk.duration for chunk in chunks)
    segments: list[TranscriptSegment] = []
    language = ""
    done_seconds = 0.0
    for chunk in chunks:
        _check_cancel(cancel_event)
        payload = await _openai_one(http, url, headers, model, chunk)
        language = language or str(payload.get("language") or "")
        segments.extend(_openai_segments(payload, chunk))
        done_seconds += chunk.duration
        if progress_callback is not None:
            progress_callback(done_seconds, total)
    return segments, language


async def _openai_one(
    http: _Http, url: str, headers: dict[str, str], model: str, chunk: AudioChunk
) -> dict[str, Any]:
    """先要分段时间戳；网关不支持 verbose_json 时退回纯文本。"""
    data = {
        "model": model,
        "response_format": "verbose_json",
        "timestamp_granularities[]": "segment",
    }
    files = {"file": (chunk.path.name, chunk.path.read_bytes(), "audio/mpeg")}
    response = await http.request("POST", url, data=data, files=files, headers=headers)
    if response.status_code in (400, 422):
        # 不少兼容网关只认 json / text，直接把 response_format 顶回来
        data.pop("timestamp_granularities[]")
        data["response_format"] = "json"
        response = await http.request("POST", url, data=data, files=files, headers=headers)
    if response.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(response, "在线转写请求"))
    try:
        payload = response.json()
    except ValueError as exc:
        raise OnlineTranscriptionError("在线转写返回的不是 JSON") from exc
    return payload if isinstance(payload, dict) else {}


def _openai_segments(payload: dict[str, Any], chunk: AudioChunk) -> list[TranscriptSegment]:
    raw = payload.get("segments")
    segments: list[TranscriptSegment] = []
    if isinstance(raw, list):
        for item in raw:
            if not isinstance(item, dict):
                continue
            text = str(item.get("text") or "").strip()
            if not text:
                continue
            start = float(item.get("start") or 0.0)
            end = float(item.get("end") or start)
            segments.append(
                TranscriptSegment(chunk.start + start, chunk.start + max(end, start), text)
            )
    if segments:
        return segments
    # 只有整段文本（硅基流动这类网关）：按标点切句、按字数摊时间
    return _segments_from_text(str(payload.get("text") or ""), chunk.start, chunk.duration)


def _segments_from_text(text: str, start: float, duration: float) -> list[TranscriptSegment]:
    pieces = [piece.strip() for piece in _SENTENCE_SPLIT_RE.split(text) if piece.strip()]
    if not pieces:
        return []
    total_characters = sum(len(piece) for piece in pieces)
    segments: list[TranscriptSegment] = []
    cursor = start
    for piece in pieces:
        span = duration * len(piece) / total_characters
        segments.append(TranscriptSegment(cursor, cursor + span, piece))
        cursor += span
    return segments


# --------------------------------------------------------------------------
# 阿里云 DashScope：临时 oss:// 链接 + 异步 Paraformer
# --------------------------------------------------------------------------


async def _transcribe_dashscope(
    http: _Http,
    chunks: list[AudioChunk],
    base_url: str,
    model: str,
    api_key: str,
    cancel_event: threading.Event | None,
    progress_callback: Callable[[float, float], None] | None,
) -> tuple[list[TranscriptSegment], str]:
    headers = {"Authorization": f"Bearer {api_key}"}
    total = sum(chunk.duration for chunk in chunks)
    segments: list[TranscriptSegment] = []
    done_seconds = 0.0
    for chunk in chunks:
        _check_cancel(cancel_event)
        oss_url = await _dashscope_upload(http, base_url, headers, model, chunk)
        task_id = await _dashscope_submit(http, base_url, headers, model, oss_url)
        result = await _dashscope_wait(http, base_url, headers, task_id, cancel_event)
        segments.extend(_dashscope_segments(result, chunk))
        done_seconds += chunk.duration
        if progress_callback is not None:
            progress_callback(done_seconds, total)
    return segments, "zh"


async def _dashscope_upload(
    http: _Http, base_url: str, headers: dict[str, str], model: str, chunk: AudioChunk
) -> str:
    policy_response = await http.request(
        "GET",
        f"{base_url}/api/v1/uploads",
        params={"action": "getPolicy", "model": model},
        headers=headers,
    )
    if policy_response.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(policy_response, "获取上传凭证"))
    try:
        policy = (policy_response.json() or {}).get("data") or {}
    except ValueError as exc:
        raise OnlineTranscriptionError("上传凭证返回的不是 JSON") from exc
    upload_host = str(policy.get("upload_host") or "")
    upload_dir = str(policy.get("upload_dir") or "")
    if not upload_host or not upload_dir:
        raise OnlineTranscriptionError("上传凭证缺少 upload_host / upload_dir")
    object_key = f"{upload_dir}/{chunk.path.name}"
    form = {
        "key": object_key,
        "policy": str(policy.get("policy") or ""),
        "OSSAccessKeyId": str(policy.get("oss_access_key_id") or ""),
        "Signature": str(policy.get("signature") or ""),
        "success_action_status": "200",
    }
    for source, target in (
        ("x_oss_object_acl", "x-oss-object-acl"),
        ("x_oss_forbid_overwrite", "x-oss-forbid-overwrite"),
    ):
        if policy.get(source):
            form[target] = str(policy[source])
    # OSS 要求 file 是最后一个表单域
    files = {"file": (chunk.path.name, chunk.path.read_bytes(), "audio/mpeg")}
    upload = await http.request("POST", upload_host, data=form, files=files)
    if upload.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(upload, "上传音频"))
    return f"oss://{object_key}"


async def _dashscope_submit(
    http: _Http, base_url: str, headers: dict[str, str], model: str, oss_url: str
) -> str:
    response = await http.request(
        "POST",
        f"{base_url}/api/v1/services/audio/asr/transcription",
        headers={
            **headers,
            "X-DashScope-Async": "enable",
            "X-DashScope-OssResourceResolve": "enable",
        },
        json={"model": model, "input": {"file_urls": [oss_url]}},
    )
    if response.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(response, "提交转写任务"))
    try:
        payload = response.json() or {}
    except ValueError as exc:
        raise OnlineTranscriptionError("提交转写任务返回的不是 JSON") from exc
    task_id = str((payload.get("output") or {}).get("task_id") or "")
    if not task_id:
        raise OnlineTranscriptionError("提交转写任务没有拿到 task_id")
    return task_id


async def _dashscope_wait(
    http: _Http,
    base_url: str,
    headers: dict[str, str],
    task_id: str,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    """轮询任务；文档里查询任务 GET / POST 两种写法都有，先 GET，不认再换 POST。"""
    url = f"{base_url}/api/v1/tasks/{task_id}"
    method = "GET"
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while True:
        _check_cancel(cancel_event)
        response = await http.request(method, url, headers=headers)
        if response.status_code in (404, 405) and method == "GET":
            method = "POST"
            continue
        if response.status_code >= 400:
            raise OnlineTranscriptionError(_describe_response(response, "查询转写任务"))
        payload = response.json() if response.content else {}
        output = (payload or {}).get("output") or {}
        status = str(output.get("task_status") or "")
        if status == "SUCCEEDED":
            return output
        if status in {"FAILED", "CANCELED", "UNKNOWN"}:
            message = output.get("message") or (payload or {}).get("message") or status
            raise OnlineTranscriptionError(f"转写任务失败：{message}")
        if time.monotonic() > deadline:
            raise OnlineTranscriptionError("转写任务等待超时（超过 3 小时）")
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


def _dashscope_segments(output: dict[str, Any], chunk: AudioChunk) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    for result in output.get("results") or []:
        if not isinstance(result, dict):
            continue
        url = str(result.get("transcription_url") or "")
        if not url:
            continue
        payload = _fetch_json(url)
        for transcript in payload.get("transcripts") or []:
            if not isinstance(transcript, dict):
                continue
            for sentence in transcript.get("sentences") or []:
                if not isinstance(sentence, dict):
                    continue
                text = str(sentence.get("text") or "").strip()
                if not text:
                    continue
                begin = float(sentence.get("begin_time") or 0) / 1000.0
                end = float(sentence.get("end_time") or 0) / 1000.0
                segments.append(
                    TranscriptSegment(
                        chunk.start + begin, chunk.start + max(end, begin), text
                    )
                )
    return segments


def _fetch_json(url: str) -> dict[str, Any]:
    """取结果文件（DashScope 给的是可下载的 JSON 链接，不带鉴权）。"""
    import httpx

    with httpx.Client(timeout=REQUEST_TIMEOUT_SECONDS, follow_redirects=True) as client:
        response = client.get(url)
    if response.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(response, "下载转写结果"))
    try:
        payload = response.json()
    except ValueError as exc:
        raise OnlineTranscriptionError("转写结果不是 JSON") from exc
    return payload if isinstance(payload, dict) else {}


# --------------------------------------------------------------------------
# 腾讯云：TC3-HMAC-SHA256 签名 + 本机 base64 提交
# --------------------------------------------------------------------------


async def _transcribe_tencent(
    http: _Http,
    chunks: list[AudioChunk],
    base_url: str,
    model: str,
    api_key: str,
    cancel_event: threading.Event | None,
    progress_callback: Callable[[float, float], None] | None,
) -> tuple[list[TranscriptSegment], str]:
    secret_id, _, secret_key = api_key.partition(":")
    if not secret_id.strip() or not secret_key.strip():
        raise OnlineTranscriptionError(
            "腾讯云需要 SecretId 与 SecretKey，请按「SecretId:SecretKey」填写"
        )
    total = sum(chunk.duration for chunk in chunks)
    segments: list[TranscriptSegment] = []
    done_seconds = 0.0
    for chunk in chunks:
        _check_cancel(cancel_event)
        raw = chunk.path.read_bytes()
        task_id = await _tencent_call(
            http,
            base_url,
            secret_id.strip(),
            secret_key.strip(),
            "CreateRecTask",
            {
                "EngineModelType": model,
                "ChannelNum": 1,
                "ResTextFormat": 1,
                "SourceType": 1,
                "Data": base64.b64encode(raw).decode("ascii"),
                "DataLen": len(raw),
            },
        )
        data = await _tencent_wait(
            http, base_url, secret_id.strip(), secret_key.strip(), task_id, cancel_event
        )
        segments.extend(_tencent_segments(data, chunk))
        done_seconds += chunk.duration
        if progress_callback is not None:
            progress_callback(done_seconds, total)
    return segments, "zh"


async def _tencent_call(
    http: _Http,
    base_url: str,
    secret_id: str,
    secret_key: str,
    action: str,
    payload: dict[str, Any],
) -> Any:
    body = json.dumps(payload, ensure_ascii=False, separators=(",", ":"))
    headers = _tencent_headers(base_url, secret_id, secret_key, action, body)
    response = await http.request("POST", base_url, content=body.encode("utf-8"), headers=headers)
    if response.status_code >= 400:
        raise OnlineTranscriptionError(_describe_response(response, f"腾讯云 {action}"))
    try:
        parsed = response.json() or {}
    except ValueError as exc:
        raise OnlineTranscriptionError(f"腾讯云 {action} 返回的不是 JSON") from exc
    error = parsed.get("Response", {}).get("Error")
    if error:
        raise OnlineTranscriptionError(
            f"腾讯云 {action} 报错：{error.get('Code')} {error.get('Message')}"
        )
    return parsed.get("Response", {}).get("Data")


def _tencent_headers(
    base_url: str, secret_id: str, secret_key: str, action: str, body: str
) -> dict[str, str]:
    """TC3-HMAC-SHA256 签名（官方签名方法 v3）。"""
    timestamp = int(time.time())
    date = datetime.fromtimestamp(timestamp, tz=timezone.utc).strftime("%Y-%m-%d")
    host = urlparse(base_url).netloc
    content_type = "application/json; charset=utf-8"
    canonical_headers = f"content-type:{content_type}\nhost:{host}\n"
    signed_headers = "content-type;host"
    hashed_payload = hashlib.sha256(body.encode("utf-8")).hexdigest()
    canonical_request = f"POST\n/\n\n{canonical_headers}\n{signed_headers}\n{hashed_payload}"
    credential_scope = f"{date}/asr/tc3_request"
    string_to_sign = (
        "TC3-HMAC-SHA256\n"
        f"{timestamp}\n{credential_scope}\n"
        f"{hashlib.sha256(canonical_request.encode('utf-8')).hexdigest()}"
    )
    secret_date = hmac.new(
        ("TC3" + secret_key).encode("utf-8"), date.encode("utf-8"), hashlib.sha256
    ).digest()
    secret_service = hmac.new(secret_date, b"asr", hashlib.sha256).digest()
    secret_signing = hmac.new(secret_service, b"tc3_request", hashlib.sha256).digest()
    signature = hmac.new(
        secret_signing, string_to_sign.encode("utf-8"), hashlib.sha256
    ).hexdigest()
    return {
        "Authorization": (
            f"TC3-HMAC-SHA256 Credential={secret_id}/{credential_scope}, "
            f"SignedHeaders={signed_headers}, Signature={signature}"
        ),
        "Content-Type": content_type,
        "Host": host,
        "X-TC-Action": action,
        "X-TC-Version": "2019-06-14",
        "X-TC-Timestamp": str(timestamp),
    }


async def _tencent_wait(
    http: _Http,
    base_url: str,
    secret_id: str,
    secret_key: str,
    task_id: Any,
    cancel_event: threading.Event | None,
) -> dict[str, Any]:
    deadline = time.monotonic() + POLL_TIMEOUT_SECONDS
    while True:
        _check_cancel(cancel_event)
        data = await _tencent_call(
            http, base_url, secret_id, secret_key, "DescribeTaskStatus", {"TaskId": task_id}
        )
        data = data or {}
        status = int(data.get("Status") or 0)
        if status == 2:
            return data
        if status == 3:
            raise OnlineTranscriptionError(
                f"腾讯云转写失败：{data.get('ErrorMsg') or '未给出原因'}"
            )
        if time.monotonic() > deadline:
            raise OnlineTranscriptionError("腾讯云转写等待超时（超过 3 小时）")
        await asyncio.sleep(POLL_INTERVAL_SECONDS)


def _tencent_segments(data: dict[str, Any], chunk: AudioChunk) -> list[TranscriptSegment]:
    segments: list[TranscriptSegment] = []
    for item in data.get("ResultDetail") or []:
        if not isinstance(item, dict):
            continue
        text = str(item.get("FinalSentence") or item.get("SliceSentence") or "").strip()
        if not text:
            continue
        start = float(item.get("StartMs") or 0) / 1000.0
        end = float(item.get("EndMs") or 0) / 1000.0
        segments.append(TranscriptSegment(chunk.start + start, chunk.start + max(end, start), text))
    if segments:
        return segments
    return _segments_from_text(str(data.get("Result") or ""), chunk.start, chunk.duration)
