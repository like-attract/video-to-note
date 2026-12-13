from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend.main import SummarizeRequest, TranscribeRequest, source_preference_level
from backend.transcript import (
    cached_source_below_preference,
    transcript_source_label,
    transcript_source_level,
)
from backend.video_processor import VideoProcessor


def test_source_levels_follow_quality_order() -> None:
    assert transcript_source_level("subtitle_import") == 1
    assert transcript_source_level("platform_subtitle") == 2
    assert transcript_source_level("platform_auto_caption") == 3
    assert transcript_source_level("bilibili_ai_subtitle") == 3
    assert transcript_source_level("paraformer") == 4
    assert transcript_source_level("whisper") == 4
    assert transcript_source_level(None) == 0
    assert transcript_source_level("unknown") == 0


def test_source_labels_are_human_readable() -> None:
    assert transcript_source_label("subtitle_import") == "导入字幕"
    assert transcript_source_label("platform_subtitle") == "平台字幕"
    assert transcript_source_label("platform_auto_caption") == "AI字幕"
    assert transcript_source_label("paraformer") == "音频ASR"
    # 未知值原样显示，别在界面里消失
    assert transcript_source_label("mystery") == "mystery"
    assert transcript_source_label(None) == "未知"


@pytest.mark.parametrize(
    ("source", "requested", "expected"),
    [
        ("platform_subtitle", 4, True),
        ("platform_subtitle", 3, True),
        ("platform_subtitle", 2, False),
        ("platform_auto_caption", 3, False),
        ("subtitle_import", 2, True),
        ("subtitle_import", 1, False),
        ("paraformer", 4, False),
        (None, 4, True),
        (None, 0, False),
    ],
)
def test_cached_source_below_preference(
    source: str | None, requested: int, expected: bool
) -> None:
    assert cached_source_below_preference(source, requested) is expected


def test_source_preference_level_mapping() -> None:
    assert source_preference_level("auto") == 0
    assert source_preference_level("up_subtitle") == 1
    assert source_preference_level("platform_subtitle") == 2
    assert source_preference_level("ai_subtitle") == 3
    assert source_preference_level("asr") == 4
    # 旧前端只传 prefer_subtitles：False 等价音频 ASR，没传等价自动
    assert source_preference_level(None, prefer_subtitles=False) == 4
    assert source_preference_level(None, prefer_subtitles=True) == 0


def test_requests_accept_all_levels_and_reject_unknown() -> None:
    llm = {"model_type": "deepseek"}
    for value in ("auto", "up_subtitle", "platform_subtitle", "ai_subtitle", "asr"):
        summarize = SummarizeRequest(
            video_url="https://example.com/v", source_preference=value, llm_config=llm
        )
        assert summarize.source_preference == value
        transcribe = TranscribeRequest(
            video_url="https://example.com/v", source_preference=value
        )
        assert transcribe.source_preference == value
    with pytest.raises(ValidationError):
        SummarizeRequest(
            video_url="https://example.com/v",
            source_preference="subtitles",
            llm_config=llm,
        )


def test_subtitle_candidates_filter_by_level() -> None:
    info = {
        "subtitles": {"zh-CN": [{"ext": "json3", "url": "u"}]},
        "automatic_captions": {"ai-zh": [{"ext": "json3", "url": "u"}]},
    }
    # 平台字幕档：只收人工字幕轨，AI 轨不参与（同一轨可能因多个语言别名重复产出，去重后比对）
    only_platform = {
        source
        for _, _, source in VideoProcessor._subtitle_candidates(
            info, allow_sources=("platform_subtitle",)
        )
    }
    assert only_platform == {"platform_subtitle"}
    # AI 字幕档：只收自动字幕轨
    only_ai = {
        source
        for _, _, source in VideoProcessor._subtitle_candidates(
            info, allow_sources=("platform_auto_caption",)
        )
    }
    assert only_ai == {"platform_auto_caption"}
    # 不限档（auto）：两条轨都可用
    everything = {
        source for _, _, source in VideoProcessor._subtitle_candidates(info)
    }
    assert everything == {"platform_subtitle", "platform_auto_caption"}
