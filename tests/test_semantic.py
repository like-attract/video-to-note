"""semantic 模块的降级与缓存行为：模型缺失/被关掉时必须安静地退回字面算法。"""

from __future__ import annotations

from pathlib import Path

import pytest

from backend import semantic


def test_disabled_env_turns_everything_off(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv(semantic.DISABLE_ENV, "1")
    assert semantic.available() is False
    assert semantic.get_scorer() is None
    assert semantic.status()["enabled"] is False


def test_catalog_lists_both_tiers() -> None:
    entries = {item["id"]: item for item in semantic.catalog()}
    assert set(entries) == {"light", "quality"}
    assert entries["light"]["builtin"] is True
    assert entries["light"]["default"] is True
    assert entries["quality"]["builtin"] is False


def test_missing_model_dir_is_not_available(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.delenv(semantic.DISABLE_ENV, raising=False)
    monkeypatch.setenv(semantic.MODEL_DIR_ENV, str(tmp_path / "nowhere"))
    monkeypatch.setattr(semantic, "_builtin_dirs", lambda dirname: [tmp_path / "nowhere"])
    monkeypatch.setattr(semantic, "_cache_root", None)
    assert semantic.available() is False
    assert semantic.get_scorer() is None
    assert semantic.status()["model_dir"] is None


@pytest.mark.skipif(not semantic.available(), reason="本机没有句向量模型文件")
def test_encoder_is_deterministic_and_cached() -> None:
    scorer = semantic.get_scorer()
    assert scorer is not None
    first = scorer.similarities("静态查表的问题", ["静态查表最大的问题是表是固定的"])
    second = scorer.similarities("静态查表的问题", ["静态查表最大的问题是表是固定的"])
    assert first[0] == pytest.approx(second[0], abs=1e-6)


@pytest.mark.skipif(not semantic.available(), reason="本机没有句向量模型文件")
def test_paraphrase_scores_higher_than_unrelated() -> None:
    scorer = semantic.get_scorer()
    assert scorer is not None
    note = "静态查表的问题"
    scores = scorer.similarities(
        note, ["静态查表最大的问题是表是固定的", "今天天气不错适合出去走走"]
    )
    assert scores[0] > scores[1] + 0.2
