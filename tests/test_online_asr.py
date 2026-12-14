"""在线转写适配器的测试：全部用假 HTTP，不出网、不需要真 Key。"""
from __future__ import annotations

import json
from pathlib import Path
from typing import Any

import pytest

from backend import online_asr
from backend.asr_audio import AudioChunk, chunk_seconds_for, split_for_upload
from backend.transcript import TranscriptSegment


class FakeResponse:
    def __init__(self, payload: Any = None, status_code: int = 200, text: str = "") -> None:
        self._payload = payload
        self.status_code = status_code
        self.text = text or json.dumps(payload, ensure_ascii=False)
        self.content = self.text.encode("utf-8")

    def json(self) -> Any:
        if self._payload is None:
            raise ValueError("no json")
        return self._payload


class FakeHttp:
    """按 (method, url 片段) 排队回放响应，并记录收到的请求。"""

    def __init__(self, routes: dict[tuple[str, str], list[FakeResponse]]) -> None:
        self.routes = routes
        self.calls: list[dict[str, Any]] = []

    async def __aenter__(self) -> "FakeHttp":
        return self

    async def __aexit__(self, *_exc: Any) -> None:
        return None

    async def request(self, method: str, url: str, **kwargs: Any) -> FakeResponse:
        self.calls.append({"method": method, "url": url, **kwargs})
        for (route_method, fragment), responses in self.routes.items():
            if route_method == method and fragment in url:
                return responses.pop(0) if len(responses) > 1 else responses[0]
        raise AssertionError(f"没有为 {method} {url} 准备响应")


def _chunks(tmp_path: Path) -> list[AudioChunk]:
    paths = []
    for index, (start, duration) in enumerate(((0.0, 10.0), (10.0, 8.0))):
        path = tmp_path / f"chunk-{index:03d}.mp3"
        path.write_bytes(b"audio")
        paths.append(AudioChunk(path, start, duration))
    return paths


def _install(monkeypatch: pytest.MonkeyPatch, http: FakeHttp, chunks: list[AudioChunk]) -> None:
    monkeypatch.setattr(online_asr, "_Http", lambda _timeout: http)
    monkeypatch.setattr(online_asr, "split_for_upload", lambda *args, **kwargs: chunks)


# --------------------------------------------------------------------------
# 音频切段
# --------------------------------------------------------------------------


def _write_tone(path: Path, seconds: int = 60) -> None:
    import av
    import numpy as np

    container = av.open(str(path), "w", format="mp4")
    stream = container.add_stream("aac", rate=44100)
    stream.layout = "stereo"
    stream.bit_rate = 128_000
    rate = 44100
    total = seconds * rate
    for offset in range(0, total, 1024):
        count = min(1024, total - offset)
        wave = (np.sin(2 * np.pi * 440 * (np.arange(offset, offset + count) / rate)) * 8000)
        data = wave.astype("int16")
        frame = av.AudioFrame.from_ndarray(
            np.stack([data, data]).reshape(1, -1), format="s16", layout="stereo"
        )
        frame.sample_rate = rate
        frame.pts = offset
        for packet in stream.encode(frame):
            container.mux(packet)
    for packet in stream.encode(None):
        container.mux(packet)
    container.close()


def test_split_for_upload_respects_the_size_budget(tmp_path: Path) -> None:
    source = tmp_path / "tone.m4a"
    _write_tone(source, seconds=60)

    chunks = split_for_upload(source, tmp_path / "out", max_bytes=60_000)

    assert len(chunks) > 1, "60 秒的音频在这个体积上限下必须被切开"
    assert all(chunk.path.stat().st_size <= 60_000 for chunk in chunks)
    assert chunks[0].start == 0.0
    for previous, current in zip(chunks, chunks[1:]):
        assert current.start == pytest.approx(previous.start + previous.duration, abs=0.05)
    assert sum(chunk.duration for chunk in chunks) == pytest.approx(60.0, abs=0.2)


def test_chunk_seconds_follows_the_byte_budget() -> None:
    assert chunk_seconds_for(4_500_000) > chunk_seconds_for(60_000)
    # 体积上限是硬约束：再小的上限也只能压到一秒一档，不能为了"别切太碎"越线
    assert chunk_seconds_for(1024) == 1.0


# --------------------------------------------------------------------------
# OpenAI 兼容
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_openai_segments_are_offset_by_chunk_start(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)
    http = FakeHttp(
        {
            ("POST", "/audio/transcriptions"): [
                FakeResponse(
                    {
                        "language": "zh",
                        "segments": [
                            {"start": 0.0, "end": 4.0, "text": "第一段"},
                            {"start": 4.0, "end": 9.5, "text": "第二段"},
                        ],
                    }
                ),
                FakeResponse(
                    {
                        "language": "zh",
                        "segments": [{"start": 1.0, "end": 7.0, "text": "第三段"}],
                    }
                ),
            ]
        }
    )
    _install(monkeypatch, http, chunks)

    result = await online_asr.transcribe(
        tmp_path / "audio.m4a",
        provider="openai",
        base_url="https://api.example.com/v1/",
        model="whisper-1",
        api_key="sk-test",
        work_dir=tmp_path,
    )

    assert result["device"] == "云端"
    assert result["language"] == "zh"
    assert result["duration"] == pytest.approx(18.0)
    assert [(s.start, s.end, s.text) for s in result["segments"]] == [
        (0.0, 4.0, "第一段"),
        (4.0, 9.5, "第二段"),
        (11.0, 17.0, "第三段"),
    ]
    assert http.calls[0]["url"] == "https://api.example.com/v1/audio/transcriptions"
    assert http.calls[0]["headers"]["Authorization"] == "Bearer sk-test"


@pytest.mark.asyncio
async def test_openai_falls_back_to_plain_text_when_no_segments(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {("POST", "/audio/transcriptions"): [FakeResponse({"text": "你好世界。这是第二句！"})]}
    )
    _install(monkeypatch, http, chunks)

    result = await online_asr.transcribe(
        tmp_path / "audio.m4a",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="sensevoice",
        api_key="sk-test",
        work_dir=tmp_path,
    )

    segments = result["segments"]
    assert [segment.text for segment in segments] == ["你好世界。", "这是第二句！"]
    assert segments[0].start == 0.0
    assert segments[-1].end == pytest.approx(10.0)


@pytest.mark.asyncio
async def test_openai_retries_without_verbose_json_on_400(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {
            ("POST", "/audio/transcriptions"): [
                FakeResponse({"error": "response_format not supported"}, status_code=400),
                FakeResponse({"text": "只有文本"}),
            ]
        }
    )
    _install(monkeypatch, http, chunks)

    result = await online_asr.transcribe(
        tmp_path / "audio.m4a",
        provider="openai",
        base_url="https://api.example.com/v1",
        model="whisper-1",
        api_key="sk-test",
        work_dir=tmp_path,
    )

    assert [segment.text for segment in result["segments"]] == ["只有文本"]
    assert len(http.calls) == 2
    assert "timestamp_granularities[]" not in http.calls[1]["data"]


@pytest.mark.asyncio
async def test_online_transcription_reports_http_errors_without_leaking_the_key(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {("POST", "/audio/transcriptions"): [FakeResponse({"error": "bad key"}, status_code=401)]}
    )
    _install(monkeypatch, http, chunks)

    with pytest.raises(online_asr.OnlineTranscriptionError) as error:
        await online_asr.transcribe(
            tmp_path / "audio.m4a",
            provider="openai",
            base_url="https://api.example.com/v1",
            model="whisper-1",
            api_key="sk-secret-value",
            work_dir=tmp_path,
        )

    assert "401" in str(error.value)
    assert "sk-secret-value" not in str(error.value)


@pytest.mark.asyncio
async def test_online_transcription_needs_a_key(tmp_path: Path) -> None:
    with pytest.raises(online_asr.OnlineTranscriptionError):
        await online_asr.transcribe(
            tmp_path / "audio.m4a",
            provider="openai",
            base_url="https://api.example.com/v1",
            model="whisper-1",
            api_key="  ",
            work_dir=tmp_path,
        )


# --------------------------------------------------------------------------
# 阿里云 DashScope
# --------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_dashscope_uploads_then_polls_for_sentences(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {
            ("GET", "/api/v1/uploads"): [
                FakeResponse(
                    {
                        "data": {
                            "policy": "p",
                            "signature": "s",
                            "upload_dir": "dir",
                            "upload_host": "https://oss.example.com",
                            "oss_access_key_id": "ak",
                            "x_oss_object_acl": "private",
                        }
                    }
                )
            ],
            ("POST", "https://oss.example.com"): [FakeResponse("", status_code=200)],
            ("POST", "/api/v1/services/audio/asr/transcription"): [
                FakeResponse({"output": {"task_id": "t-1", "task_status": "PENDING"}})
            ],
            ("GET", "/api/v1/tasks/t-1"): [
                FakeResponse(
                    {
                        "output": {
                            "task_status": "SUCCEEDED",
                            "results": [{"transcription_url": "https://result.example.com/r.json"}],
                        }
                    }
                )
            ],
        }
    )
    _install(monkeypatch, http, chunks)
    monkeypatch.setattr(
        online_asr,
        "_fetch_json",
        lambda _url: {
            "transcripts": [
                {
                    "sentences": [
                        {"begin_time": 0, "end_time": 2500, "text": "第一句"},
                        {"begin_time": 2500, "end_time": 6000, "text": "第二句"},
                    ]
                }
            ]
        },
    )

    result = await online_asr.transcribe(
        tmp_path / "audio.m4a",
        provider="dashscope",
        base_url="",
        model="",
        api_key="sk-dashscope",
        work_dir=tmp_path,
    )

    assert [(s.start, s.end, s.text) for s in result["segments"]] == [
        (0.0, 2.5, "第一句"),
        (2.5, 6.0, "第二句"),
    ]
    submit = next(call for call in http.calls if "transcription" in call["url"])
    assert submit["headers"]["X-DashScope-Async"] == "enable"
    assert submit["headers"]["X-DashScope-OssResourceResolve"] == "enable"
    assert submit["json"]["input"]["file_urls"] == ["oss://dir/chunk-000.mp3"]
    assert submit["json"]["model"] == "paraformer-v2"


@pytest.mark.asyncio
async def test_dashscope_reports_a_failed_task(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {
            ("GET", "/api/v1/uploads"): [
                FakeResponse(
                    {
                        "data": {
                            "policy": "p",
                            "signature": "s",
                            "upload_dir": "dir",
                            "upload_host": "https://oss.example.com",
                            "oss_access_key_id": "ak",
                        }
                    }
                )
            ],
            ("POST", "https://oss.example.com"): [FakeResponse("", status_code=200)],
            ("POST", "/api/v1/services/audio/asr/transcription"): [
                FakeResponse({"output": {"task_id": "t-1"}})
            ],
            ("GET", "/api/v1/tasks/t-1"): [
                FakeResponse({"output": {"task_status": "FAILED", "message": "音频损坏"}})
            ],
        }
    )
    _install(monkeypatch, http, chunks)

    with pytest.raises(online_asr.OnlineTranscriptionError) as error:
        await online_asr.transcribe(
            tmp_path / "audio.m4a",
            provider="dashscope",
            base_url="",
            model="paraformer-v2",
            api_key="sk-dashscope",
            work_dir=tmp_path,
        )

    assert "音频损坏" in str(error.value)


# --------------------------------------------------------------------------
# 腾讯云
# --------------------------------------------------------------------------


def test_tencent_signature_has_the_documented_shape() -> None:
    headers = online_asr._tencent_headers(
        "https://asr.tencentcloudapi.com", "AKID-x", "secret-y", "CreateRecTask", "{}"
    )
    authorization = headers["Authorization"]
    assert authorization.startswith("TC3-HMAC-SHA256 Credential=AKID-x/")
    assert "SignedHeaders=content-type;host" in authorization
    assert headers["X-TC-Action"] == "CreateRecTask"
    assert headers["X-TC-Version"] == "2019-06-14"
    assert headers["Host"] == "asr.tencentcloudapi.com"
    other = online_asr._tencent_headers(
        "https://asr.tencentcloudapi.com", "AKID-x", "secret-y", "CreateRecTask", '{"a":1}'
    )
    assert other["Authorization"].split("Signature=")[1] != authorization.split("Signature=")[1]


@pytest.mark.asyncio
async def test_tencent_submits_base64_and_reads_sentence_details(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    chunks = _chunks(tmp_path)[:1]
    http = FakeHttp(
        {
            ("POST", "asr.tencentcloudapi.com"): [
                FakeResponse({"Response": {"Data": {"TaskId": 123}}}),
                FakeResponse(
                    {
                        "Response": {
                            "Data": {
                                "Status": 2,
                                "StatusStr": "success",
                                "ResultDetail": [
                                    {"StartMs": 0, "EndMs": 3000, "FinalSentence": "腾讯云识别"},
                                    {"StartMs": 3000, "EndMs": 8000, "FinalSentence": "第二句"},
                                ],
                            }
                        }
                    }
                ),
            ]
        }
    )
    _install(monkeypatch, http, chunks)

    result = await online_asr.transcribe(
        tmp_path / "audio.m4a",
        provider="tencent",
        base_url="",
        model="16k_zh",
        api_key="AKID-x:secret-y",
        work_dir=tmp_path,
    )

    assert [(s.start, s.end, s.text) for s in result["segments"]] == [
        (0.0, 3.0, "腾讯云识别"),
        (3.0, 8.0, "第二句"),
    ]
    create = http.calls[0]
    assert create["headers"]["X-TC-Action"] == "CreateRecTask"
    body = json.loads(create["content"].decode("utf-8"))
    assert body["SourceType"] == 1
    assert body["DataLen"] == len(b"audio")
    assert body["EngineModelType"] == "16k_zh"


@pytest.mark.asyncio
async def test_tencent_needs_both_parts_of_the_credential(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    _install(monkeypatch, FakeHttp({}), _chunks(tmp_path)[:1])

    with pytest.raises(online_asr.OnlineTranscriptionError) as error:
        await online_asr.transcribe(
            tmp_path / "audio.m4a",
            provider="tencent",
            base_url="",
            model="16k_zh",
            api_key="只有 SecretId",
            work_dir=tmp_path,
        )

    assert "SecretId" in str(error.value)


def test_base_url_normalisation_strips_the_endpoint_path() -> None:
    assert (
        online_asr.normalize_base_url("openai", "https://api.example.com/v1/audio/transcriptions/")
        == "https://api.example.com/v1"
    )
    assert online_asr.normalize_base_url("dashscope", "") == "https://dashscope.aliyuncs.com"
    assert online_asr.is_online_provider(" Tencent ") is True
    assert online_asr.is_online_provider("") is False
