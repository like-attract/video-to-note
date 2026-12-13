"""确定性截图定位：不跑 OCR、不调视觉模型，按版式规则裁出"文字带"。

定位档（``screenshot_mode == "locate"``）的目标不是"框出字幕的精确坐标"，而是把
交还给多模态模型看的图像从整帧缩成"大概率含文字的那一条"：体积小、跑得快、
结果可复现——同样的视频、同样的参数，裁出来的区域永远一样。

规则只有一条：竖屏/横屏课程视频的字幕几乎都贴在画面下方，因此默认取画面高度的
60%~100% 作为候选带；带内像素灰度标准差过低（纯色、纯 PPT 背景）时回退整帧，
避免把"整块背景"当成内容送出去。
"""
from __future__ import annotations

from dataclasses import dataclass

# 版式规则：名字 -> (起始高度比例, 结束高度比例)
LAYOUTS: dict[str, tuple[float, float]] = {
    "bottom": (0.60, 1.00),  # 课程/口播视频的字幕带
    "middle": (0.30, 0.75),  # 中间大字幕的剪辑
    "top": (0.00, 0.42),     # 顶部标题带（少见，留作扩展）
}

# 画质档：名字 -> (长边像素上限, JPEG 质量)
QUALITY_PROFILES: dict[str, tuple[int, int]] = {
    "preview": (640, 70),
    "readable": (1024, 80),
    "sharp": (1600, 88),
}

# 灰度标准差低于这个值就认为带宽里没有文字，回退整帧
MIN_CONTENT_SCORE = 6.0


@dataclass(frozen=True)
class LocatedRegion:
    left: int
    top: int
    right: int
    bottom: int
    fallback: bool = False

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)


def band_region(width: int, height: int, layout: str = "bottom") -> LocatedRegion:
    """按版式规则算出候选带（像素坐标，右下开区间）。"""
    if width <= 0 or height <= 0:
        raise ValueError("画面尺寸必须为正")
    start_ratio, end_ratio = LAYOUTS.get(layout, LAYOUTS["bottom"])
    top = max(0, min(height, int(round(height * start_ratio))))
    bottom = max(top + 1, min(height, int(round(height * end_ratio))))
    return LocatedRegion(left=0, top=top, right=width, bottom=bottom)


def full_region(width: int, height: int) -> LocatedRegion:
    return LocatedRegion(left=0, top=0, right=width, bottom=height)


def content_score(image) -> float:
    """裁剪区域的信息量：转灰度后的标准差。纯色背景接近 0，有字/图时更高。"""
    histogram = image.convert("L").histogram()
    total = sum(histogram)
    if not total:
        return 0.0
    mean = sum(level * count for level, count in enumerate(histogram)) / total
    variance = sum(
        (level - mean) ** 2 * count for level, count in enumerate(histogram)
    ) / total
    return variance ** 0.5


def crop(image, region: LocatedRegion):
    return image.crop((region.left, region.top, region.right, region.bottom))


def locate_and_crop(
    image, layout: str = "bottom", min_score: float = MIN_CONTENT_SCORE
) -> tuple[object, LocatedRegion]:
    """裁出文字带；带内太空时回退整帧，并在 region.fallback 上留痕。"""
    width, height = image.size
    band = band_region(width, height, layout)
    cropped = crop(image, band)
    if content_score(cropped) >= min_score:
        return cropped, band
    fallback = LocatedRegion(left=0, top=0, right=width, bottom=height, fallback=True)
    return image, fallback


def resize_to_profile(image, quality: str = "readable"):
    """按画质档缩放（只缩不放），保持长宽比。"""
    max_edge, _ = QUALITY_PROFILES.get(quality, QUALITY_PROFILES["readable"])
    width, height = image.size
    longest = max(width, height)
    if longest <= max_edge:
        return image
    scale = max_edge / longest
    return image.resize(
        (max(1, int(round(width * scale))), max(1, int(round(height * scale)))),
        resample=1,  # PIL.Image.LANCZOS，避免引入 Image 常量依赖
    )


def resolve_profile(quality: str | None) -> tuple[int, int]:
    return QUALITY_PROFILES.get(str(quality or "readable"), QUALITY_PROFILES["readable"])
