"""导出用字体可用性检测：缺失时提示替代字体，不阻断导出。

规范要求的字体（公文：仿宋_GB2312 / 方正小标宋）在不少机器上没装，
Word 会静默回落，版式就走样。这里读注册表拿已安装字体名，按候选链
挑第一个可用的，并把"缺了哪个"报给前端做一次性提示。
"""

from __future__ import annotations

from functools import lru_cache
import re
from pathlib import Path

# 每个角色一条候选链：第一个是规范字体，后面按优先级排替代字体。
FONT_CHAINS: dict[str, tuple[str, ...]] = {
    "note_body": ("微软雅黑", "Microsoft YaHei", "宋体", "SimSun"),
    "note_heading": ("微软雅黑", "Microsoft YaHei", "宋体", "SimSun"),
    "gongwen_body": ("仿宋_GB2312", "仿宋", "FangSong", "宋体", "SimSun"),
    "gongwen_heading": ("方正小标宋简体", "方正小标宋_GBK", "宋体", "SimSun"),
}

FONT_ROLES: dict[str, tuple[str, str]] = {
    "note": ("note_body", "note_heading"),
    "gongwen": ("gongwen_body", "gongwen_heading"),
}

# 中英别名：注册表有时只登记英文族名（如 Microsoft YaHei），用户认的是中文名
FONT_ALIASES: dict[str, tuple[str, ...]] = {
    "微软雅黑": ("Microsoft YaHei", "Microsoft YaHei UI"),
    "宋体": ("SimSun", "NSimSun"),
    "黑体": ("SimHei",),
    "仿宋": ("FangSong",),
    "楷体": ("KaiTi",),
    "仿宋_GB2312": ("FangSong_GB2312",),
    "方正小标宋简体": ("方正小标宋_GBK", "FZXiaoBiaoSong-B05S"),
    "Microsoft YaHei": ("微软雅黑",),
    "SimSun": ("宋体",),
    "SimHei": ("黑体",),
    "FangSong": ("仿宋",),
}

_REGISTRY_KEY = r"SOFTWARE\Microsoft\Windows NT\CurrentVersion\Fonts"


@lru_cache(maxsize=1)
def installed_fonts() -> set[str] | None:
    """已安装字体名集合；非 Windows / 注册表读不了时返回 None（状态未知）。"""
    try:
        import winreg
    except ImportError:  # pragma: no cover - 非 Windows 才走到
        return None
    names: set[str] = set()
    try:
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, _REGISTRY_KEY) as key:
            index = 0
            while True:
                try:
                    value_name, value, _ = winreg.EnumValue(key, index)
                except OSError:
                    break
                index += 1
                if not isinstance(value_name, str):
                    continue
                # 注册表值形如 "仿宋_GB2312 (TrueType)"，字面名在括号前
                names.add(value_name.split(" (")[0].strip())
                stem = Path(str(value)).stem
                if stem:
                    names.add(stem)
    except OSError:  # pragma: no cover - 注册表路径异常
        return None
    expanded: set[str] = set()
    for name in names:
        if not name:
            continue
        expanded.add(name)
        # 注册表常把字体族写成 "Microsoft YaHei & Microsoft YaHei UI"，
        # 逐段拆开才认得出单个字名
        for part in re.split(r"\s*&\s*", name):
            part = part.strip()
            if part:
                expanded.add(part)
    return expanded


def resolve_font(role: str) -> tuple[str, list[str]]:
    """按候选链挑第一个已装字体，返回 (字体名, 缺失的优先字体列表)。"""
    chain = FONT_CHAINS[role]
    installed = installed_fonts()
    if installed is None or not installed:
        # 不知道装了什么：保持规范字体，让 Word 自己回落，避免误报
        return chain[0], []
    lowered = {name.lower() for name in installed}
    for index, name in enumerate(chain):
        if name.lower() in lowered:
            return name, list(chain[:index])
        if any(alias.lower() in lowered for alias in FONT_ALIASES.get(name, ())):
            return name, list(chain[:index])
    return chain[-1], list(chain[:-1])


def resolve_font_name(name: str) -> str:
    """单个字体名：装了就用，没装按别名/宋体回落，避免 Word 静默换成别的字形。"""
    installed = installed_fonts()
    if installed is None or not installed:
        return name
    lowered = {item.lower() for item in installed}
    candidates = [name, *FONT_ALIASES.get(name, ())]
    if any(candidate.lower() in lowered for candidate in candidates):
        return name
    return "宋体"


def check() -> dict:
    """前端用：每档缺少哪些字体、实际会用哪个。"""
    installed = installed_fonts()
    styles: dict[str, dict] = {}
    for style, (body_role, heading_role) in FONT_ROLES.items():
        body, body_missing = resolve_font(body_role)
        heading, heading_missing = resolve_font(heading_role)
        styles[style] = {
            "body": {"preferred": FONT_CHAINS[body_role][0], "using": body},
            "heading": {"preferred": FONT_CHAINS[heading_role][0], "using": heading},
            "missing": sorted({*body_missing, *heading_missing}),
        }
    return {"known": installed is not None, "styles": styles}
