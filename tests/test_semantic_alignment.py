"""句向量打分器接入对齐：命中、按节定窗、附录行排除、字面命中不因语义改变。"""

from __future__ import annotations

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.notes_edit import Alignment, align_blocks, align_summary, parse_blocks
from backend.transcript import TranscriptSegment


class _FakeScorer:
    """把"哪句像哪句"写死的打分器，避免测试依赖真实模型文件。"""

    def __init__(self, pairs: dict[tuple[str, str], float]) -> None:
        self._pairs = pairs
        self.calls = 0

    def similarities(self, text: str, candidates: list[str]) -> list[float]:
        self.calls += 1
        return [self._pairs.get((text, candidate), 0.1) for candidate in candidates]


def _segments(*texts: str, step: float = 10.0) -> list[TranscriptSegment]:
    return [
        TranscriptSegment(i * step, (i + 1) * step, text) for i, text in enumerate(texts)
    ]


def test_semantic_match_rescues_rewritten_line() -> None:
    # 笔记把口播改写成了一句总结：字面几乎没有重合，靠语义分捞回来
    segments = _segments("这种做法的缺点是什么", "我们接着看下一部分")
    blocks = parse_blocks("## 一节 [00:00-00:20]\n\n局限在哪里\n")
    scorer = _FakeScorer({("局限在哪里", "这种做法的缺点是什么"): 0.82})

    without = align_blocks(blocks, segments)
    assert without[1] is None  # 纯字面：够不到 0.25

    with_semantic = align_blocks(blocks, segments, scorer=scorer)
    assert with_semantic[1] is not None
    assert with_semantic[1].segment_index == 0
    assert with_semantic[1].method == "semantic"
    assert with_semantic[1].semantic == pytest.approx(0.82)


def test_semantic_below_threshold_stays_unmatched() -> None:
    segments = _segments("完全无关的一句话")
    blocks = parse_blocks("## 一节 [00:00-00:10]\n\n局限在哪里\n")
    scorer = _FakeScorer({("局限在哪里", "完全无关的一句话"): 0.4})
    assert align_blocks(blocks, segments, scorer=scorer)[1] is None


def test_lexical_match_wins_even_when_semantic_low() -> None:
    segments = _segments("第0段讲的是话题0")
    blocks = parse_blocks("## 一节 [00:00-00:10]\n\n第0段讲的是话题0\n")
    scorer = _FakeScorer({})
    alignment = align_blocks(blocks, segments, scorer=scorer)[1]
    assert alignment is not None and alignment.method == "text"


def test_section_window_starts_at_section_head_not_cursor() -> None:
    # 小节前的元信息行被语义匹配带到了很靠后的段；进入小节后仍要从节首找，
    # 否则本节靠前的那句（与第 0 段字面相同）会被游标拖过去而丢掉。
    segments = _segments("开场白", "第0段讲的是话题0", "第1段讲的是话题1", "结尾")
    blocks = parse_blocks(
        "# 视频笔记\n\nUP主：某人\n\n## 一节 [00:00-00:30]\n\n第0段讲的是话题0\n"
    )
    scorer = _FakeScorer({("UP主：某人", "结尾"): 0.9})
    alignments = align_blocks(blocks, segments, scorer=scorer)
    assert alignments[1] is not None and alignments[1].segment_index == 3
    assert alignments[3] is not None and alignments[3].segment_index == 1


def test_appendix_section_is_not_aligned() -> None:
    # 「点评与分析」没有时间戳：是软件自己写的评价，不在视频里，即使字面重合也不对齐
    segments = _segments("欢迎大家使用这个软件", "感谢观看")
    blocks = parse_blocks(
        "## 收尾 [00:00-00:20]\n\n欢迎大家使用这个软件\n\n"
        "## 点评与分析\n\n欢迎大家使用这个软件\n"
    )
    alignments = align_blocks(blocks, segments)
    assert alignments[1] is not None and alignments[1].segment_index == 0
    assert alignments[3] is None


def test_alignment_carries_method_and_summary() -> None:
    segments = _segments("这种做法的缺点是什么", "第0段讲的是话题0")
    blocks = parse_blocks("## 一节 [00:00-00:20]\n\n第0段讲的是话题0\n\n局限在哪里\n")
    scorer = _FakeScorer({("局限在哪里", "这种做法的缺点是什么"): 0.8})
    alignments = align_blocks(blocks, segments, scorer=scorer)
    summary = align_summary(alignments)
    assert summary["aligned"] == 2
    assert summary["text_matches"] == 1
    assert summary["semantic_matches"] == 1
    assert isinstance(alignments[2], Alignment)


def _make_task(tmp_path: Path, notes: str, segments: list[TranscriptSegment]) -> str:
    task_id = "align-task"
    directory = tmp_path / task_id
    directory.mkdir()
    (directory / "notes.md").write_text(notes, encoding="utf-8")
    (directory / "task.json").write_text(json.dumps({"task_id": task_id}), encoding="utf-8")
    (directory / "transcript.json").write_text(
        json.dumps({"segments": [segment.to_dict() for segment in segments]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return task_id


def test_blocks_endpoint_reports_alignment_summary(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.semantic, "get_scorer", lambda *args, **kwargs: None)
    segments = _segments("第0段讲的是话题0", "第1段讲的是话题1")
    task_id = _make_task(tmp_path, "## 一节 [00:00-00:20]\n\n第0段讲的是话题0\n", segments)
    response = TestClient(main.app).get(f"/api/task/{task_id}/blocks")
    assert response.status_code == 200
    body = response.json()
    assert body["align"]["aligned"] == 1
    assert "enabled" in body["semantic"]


def test_align_report_endpoint_lists_rows(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.semantic, "get_scorer", lambda *args, **kwargs: None)
    segments = _segments("第0段讲的是话题0", "第1段讲的是话题1")
    task_id = _make_task(
        tmp_path, "## 一节 [00:00-00:20]\n\n第0段讲的是话题0\n\n模型自己补的一句\n", segments
    )
    response = TestClient(main.app).get(f"/api/task/{task_id}/align_report")
    assert response.status_code == 200
    rows = response.json()["rows"]
    assert [row["matched"] for row in rows] == [True, False]
    assert rows[0]["method"] == "text"
    assert rows[0]["start"] == 0.0


def test_embedding_models_endpoint_lists_tiers() -> None:
    client = TestClient(main.app)
    payload = client.get("/api/embedding-models").json()
    ids = {item["id"] for item in payload["models"]}
    assert {"light", "quality"} <= ids
    assert payload["default"] == "light"
    assert payload["gpu"] is False  # 打包内置的是 CPU 版 onnxruntime
    builtin = next(item for item in payload["models"] if item["id"] == "light")
    assert builtin["builtin"] is True


def test_embedding_download_rejects_builtin_model() -> None:
    client = TestClient(main.app)
    response = client.post("/api/embedding-models/download", json={"model": "light"})
    assert response.status_code == 400


def test_blocks_endpoint_accepts_embedding_query(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.semantic, "get_scorer", lambda *args, **kwargs: None)
    task_id = _make_task(tmp_path, "# 视频笔记\n\n第0段讲的是话题0\n", [TranscriptSegment(0, 10, "第0段讲的是话题0")])
    response = TestClient(main.app).get(f"/api/task/{task_id}/blocks?embedding=light")
    assert response.status_code == 200
    assert response.json()["semantic"]["model"] == "light"


def test_embedding_scorer_falls_back_to_light(monkeypatch: pytest.MonkeyPatch) -> None:
    light = object()

    def fake_get_scorer(model_id: str | None = None):
        return light if model_id == "light" else None

    monkeypatch.setattr(main.semantic, "get_scorer", fake_get_scorer)
    scorer, effective, fallback = main._embedding_scorer("quality")
    assert scorer is light
    assert effective == "light"
    assert fallback is True
    scorer, effective, fallback = main._embedding_scorer("light")
    assert (scorer, effective, fallback) == (light, "light", False)
    monkeypatch.setattr(main.semantic, "get_scorer", lambda *args, **kwargs: None)
    scorer, effective, fallback = main._embedding_scorer("quality")
    assert (scorer, effective, fallback) == (None, "quality", False)
