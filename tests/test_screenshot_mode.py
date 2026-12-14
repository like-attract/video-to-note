"""截图三档的请求契约（P1 验收）。

1.4.8 只发 ``include_screenshots`` 一个布尔值，且 ``screenshot_interval`` 是必填 5–300。
三档制把间隔改成只有「定时截图」才用，若仍按旧写法声明必填，``locate`` / ``off``
不带间隔就会在每个请求上撞 422——这正是本文件要钉住的回归。
"""
from __future__ import annotations

import pytest
from pydantic import ValidationError

from backend import main


def _req(**kwargs) -> main.SummarizeRequest:
    payload = {"llm_config": {"model_type": "deepseek", "api_key": "test-key"}}
    payload.update(kwargs)
    return main.SummarizeRequest(**payload)


def test_defaults_to_off() -> None:
    """不勾截图就是 off：产物与 1.4.8 不勾选逐字节一致，这是默认语义。"""
    assert _req().screenshot_mode == "off"
    assert _req().screenshot_quality == "readable"


def test_legacy_checkbox_maps_to_interval() -> None:
    """老客户端只发 include_screenshots=true：按「定时截图」继续，不能静默丢截图。"""
    assert _req(include_screenshots=True).screenshot_mode == "interval"
    assert _req(include_screenshots=False).screenshot_mode == "off"


def test_explicit_mode_beats_legacy_checkbox() -> None:
    assert _req(screenshot_mode="off", include_screenshots=True).screenshot_mode == "off"
    assert _req(screenshot_mode="locate", include_screenshots=False).screenshot_mode == "locate"


@pytest.mark.parametrize("mode", ["off", "locate"])
def test_non_interval_modes_accept_missing_interval(mode: str) -> None:
    """off / locate 不带间隔必须能过：否则三档制一上线全网 422。"""
    request = _req(screenshot_mode=mode)
    assert request.screenshot_interval is None


def test_interval_without_value_falls_back_to_30() -> None:
    request = _req(screenshot_mode="interval")
    assert request._effective_screenshot_interval() == 30
    assert _req(screenshot_mode="interval", screenshot_interval=15)._effective_screenshot_interval() == 15


@pytest.mark.parametrize("value", [1, 4, 301, 1000])
def test_interval_range_is_still_enforced(value: int) -> None:
    with pytest.raises(ValidationError):
        _req(screenshot_mode="interval", screenshot_interval=value)


def test_unknown_values_are_rejected() -> None:
    with pytest.raises(ValidationError):
        _req(screenshot_mode="whenever")
    with pytest.raises(ValidationError):
        _req(screenshot_quality="4k")
