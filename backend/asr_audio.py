"""把本机音视频压成可以上传给在线语音 API 的小段。

三家在线接口都限制单次上传体积（OpenAI 兼容 25MB、腾讯云本机 base64 5MB、
DashScope 走临时 OSS 放宽到 GB 级），而 B 站/抖音下载下来的是原始码率的 m4a，
一小时就可能几十 MB。这里统一转成 16kHz 单声道 mp3 再按体积切段：16k 单声道
对语音识别没有可感损失，体积只有原来的几分之一；各段时间戳在拼接时按段起点
平移，所以切段不会让时间轴错位。
"""
from __future__ import annotations

import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable

import av

from .whisper_asr import TranscriptionCancelledError

SAMPLE_RATE = 16_000
BIT_RATE = 32_000
# 体积上限是硬约束（腾讯云超了直接报错），所以下限只留一秒防止出现空段
MIN_CHUNK_SECONDS = 1.0
PROGRESS_HEARTBEAT_SECONDS = 2.0


@dataclass(frozen=True)
class AudioChunk:
    path: Path
    start: float
    duration: float


def chunk_seconds_for(max_bytes: int) -> float:
    """按码率折算一段最多放多少秒，留 5% 余量给帧头与编码抖动。"""
    return max(MIN_CHUNK_SECONDS, max_bytes * 8 / BIT_RATE * 0.95)


def probe_duration(media_path: Path) -> float:
    try:
        with av.open(str(media_path)) as container:
            if container.duration:
                return float(container.duration) / av.time_base
            stream = next((item for item in container.streams if item.type == "audio"), None)
            if stream is not None and stream.duration and stream.time_base:
                return float(stream.duration * stream.time_base)
    except Exception:  # noqa: BLE001
        return 0.0
    return 0.0


def split_for_upload(
    media_path: Path,
    out_dir: Path,
    *,
    max_bytes: int,
    cancel_event: threading.Event | None = None,
    progress_callback: Callable[[float, float], None] | None = None,
) -> list[AudioChunk]:
    """转成 16kHz 单声道 mp3 并按 ``max_bytes`` 切段，返回按时间顺序排好的段。"""
    limit_seconds = chunk_seconds_for(max_bytes)
    out_dir.mkdir(parents=True, exist_ok=True)
    total = probe_duration(media_path)
    chunks: list[AudioChunk] = []
    writer: _ChunkWriter | None = None
    elapsed = 0.0
    last_beat = time.monotonic()

    def consume(resampled: Any) -> None:
        nonlocal writer, elapsed, last_beat
        if writer is None or writer.duration >= limit_seconds:
            if writer is not None:
                chunks.append(writer.close())
            writer = _ChunkWriter(out_dir, len(chunks), elapsed)
        writer.write(resampled)
        elapsed = writer.start + writer.duration
        if (
            progress_callback is not None
            and time.monotonic() - last_beat >= PROGRESS_HEARTBEAT_SECONDS
        ):
            last_beat = time.monotonic()
            progress_callback(elapsed, total)

    with av.open(str(media_path)) as container:
        stream = next((item for item in container.streams if item.type == "audio"), None)
        if stream is None:
            raise RuntimeError("这个文件里没有音轨，无法转写")
        resampler = av.AudioResampler(format="s16", layout="mono", rate=SAMPLE_RATE)
        for frame in container.decode(stream):
            if cancel_event is not None and cancel_event.is_set():
                if writer is not None:
                    writer.abort()
                raise TranscriptionCancelledError()
            for resampled in resampler.resample(frame):
                consume(resampled)
        for resampled in resampler.resample(None):
            consume(resampled)

    if writer is not None:
        chunks.append(writer.close())
    if progress_callback is not None:
        progress_callback(elapsed, total)
    return chunks


class _ChunkWriter:
    def __init__(self, out_dir: Path, index: int, start: float) -> None:
        self.path = out_dir / f"chunk-{index:03d}.mp3"
        self.start = start
        self.duration = 0.0
        self._container = av.open(str(self.path), "w", format="mp3")
        self._stream = self._container.add_stream("libmp3lame", rate=SAMPLE_RATE)
        self._stream.bit_rate = BIT_RATE
        self._stream.layout = "mono"

    def write(self, frame: Any) -> None:
        for packet in self._stream.encode(frame):
            self._container.mux(packet)
        self.duration += float(frame.samples) / SAMPLE_RATE

    def close(self) -> AudioChunk:
        for packet in self._stream.encode(None):
            self._container.mux(packet)
        self._container.close()
        return AudioChunk(self.path, self.start, self.duration)

    def abort(self) -> None:
        try:
            self._container.close()
        except Exception:  # noqa: BLE001
            pass
        self.path.unlink(missing_ok=True)
