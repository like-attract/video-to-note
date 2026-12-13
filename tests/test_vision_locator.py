"""定位档的确定性规则测试：只依赖 Pillow，不碰 ffmpeg / 网络 / 大模型。"""
from __future__ import annotations

import pytest

PIL_Image = pytest.importorskip("PIL.Image", reason="定位档测试需要 Pillow")

from backend.vision_locator import (  # noqa: E402
    LAYOUTS,
    MIN_CONTENT_SCORE,
    QUALITY_PROFILES,
    band_region,
    content_score,
    full_region,
    locate_and_crop,
    resize_to_profile,
    resolve_profile,
)


def make_frame(width=1280, height=720, bar=True):
    """白底画面，底部一条黑色"字幕带"。"""
    image = PIL_Image.new("RGB", (width, height), "white")
    if bar:
        top = int(height * 0.88)
        for y in range(top, height):
            for x in range(0, width):
                image.putpixel((x, y), (20, 20, 20))
    return image


def test_band_region_bottom_ratios():
    region = band_region(1280, 720)
    assert region.left == 0 and region.right == 1280
    assert region.top == 432  # 720 * 0.6
    assert region.bottom == 720
    assert region.width == 1280 and region.height == 288


def test_band_region_clamps_and_rejects_bad_size():
    assert band_region(100, 100, "top").top == 0
    assert band_region(100, 100, "top").bottom == 42
    with pytest.raises(ValueError):
        band_region(0, 100)


def test_blank_frame_scores_near_zero_and_text_band_scores_higher():
    blank = PIL_Image.new("RGB", (640, 360), "white")
    texty = make_frame(640, 360)
    band = band_region(640, 360)
    assert content_score(blank.crop((0, band.top, 640, band.bottom))) < MIN_CONTENT_SCORE
    assert content_score(texty.crop((0, band.top, 640, band.bottom))) >= MIN_CONTENT_SCORE


def test_locate_and_crop_keeps_text_band():
    image = make_frame()
    cropped, region = locate_and_crop(image)
    assert region.fallback is False
    assert (region.top, region.bottom) == (432, 720)
    assert cropped.size == (1280, 288)


def test_locate_and_crop_falls_back_to_full_frame_when_band_is_empty():
    blank = PIL_Image.new("RGB", (800, 600), "white")
    cropped, region = locate_and_crop(blank)
    assert region.fallback is True
    assert (region.left, region.top, region.right, region.bottom) == (0, 0, 800, 600)
    assert cropped.size == (800, 600)
    assert (region.left, region.top, region.right, region.bottom) == (
        full_region(800, 600).left,
        full_region(800, 600).top,
        full_region(800, 600).right,
        full_region(800, 600).bottom,
    )


def test_resize_to_profile_only_shrinks_and_keeps_aspect():
    big = PIL_Image.new("RGB", (2000, 1000), "white")
    small = PIL_Image.new("RGB", (300, 200), "white")
    assert resize_to_profile(big, "preview").size == (640, 320)
    assert resize_to_profile(big, "readable").size == (1024, 512)
    assert resize_to_profile(big, "sharp").size == (1600, 800)
    assert resize_to_profile(small, "sharp").size == (300, 200)


def test_resolve_profile_defaults_to_readable():
    assert resolve_profile(None) == QUALITY_PROFILES["readable"]
    assert resolve_profile("nonsense") == QUALITY_PROFILES["readable"]
    assert resolve_profile("preview") == QUALITY_PROFILES["preview"]


def test_layouts_are_monotonic():
    for name, (start, end) in LAYOUTS.items():
        assert 0.0 <= start < end <= 1.0, name
