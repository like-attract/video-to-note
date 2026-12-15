"""笔记块模型与按块插图的单元测试（不碰网络、不碰大模型）。"""
from __future__ import annotations

import json
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient

from backend import main
from backend.notes_edit import (
    Block,
    Section,
    align_blocks,
    block_hash,
    block_image_files,
    block_time_estimates,
    block_time_range,
    blocks_payload,
    dice_similarity,
    insert_image_after_block,
    match_text,
    normalize_list_images,
    parse_blocks,
    parse_clock,
    parse_timestamp,
    remove_image,
    replace_image,
    resolve_block_times,
    section_map,
)
from backend.transcript import TranscriptSegment

SAMPLE = """# 课程标题

第一段正文，讲的是 RAG 的检索链路。

第二段正文。

- 列表第一项
    这是列表项的续行，不该被劈断
- 列表第二项

> 一句引用

| 列 A | 列 B |
| --- | --- |
| 1 | 2 |

```python
print("hi")
```

![已有截图](frames/frame_0000_10s.jpg)
"""


def test_parse_blocks_kinds_and_order():
    blocks = parse_blocks(SAMPLE)
    kinds = [block.kind for block in blocks]
    assert kinds == [
        "heading",
        "paragraph",
        "paragraph",
        "list_item",
        "list_item",
        "quote",
        "table",
        "code",
        "image",
    ]
    assert [block.index for block in blocks] == list(range(len(blocks)))


def test_parse_keeps_list_continuation_in_one_block():
    blocks = parse_blocks(SAMPLE)
    item = next(block for block in blocks if "列表第一项" in block.text)
    assert "续行" in item.text
    assert item.text.count("\n") == 1


def test_parse_table_and_code_are_single_blocks():
    blocks = parse_blocks(SAMPLE)
    table = next(block for block in blocks if block.kind == "table")
    assert table.text.count("\n") == 2
    assert table.line_count == 3
    code = next(block for block in blocks if block.kind == "code")
    assert code.text.startswith("```python") and code.text.endswith("```")


def test_match_text_strips_markdown_noise():
    block = Block(0, "paragraph", "**重点**：见 [链接](https://x) 与 `code`", 0, 1)
    assert match_text(block) == "重点：见与code"


def test_dice_similarity_bounds():
    assert dice_similarity("", "") == 0.0
    assert dice_similarity("检索增强生成", "检索增强生成") == 1.0
    assert dice_similarity("检索增强生成", "完全无关的内容") < 0.1
    symmetric = dice_similarity("RAG 的检索链路", "检索链路与 RAG")
    assert symmetric == pytest.approx(dice_similarity("检索链路与 RAG", "RAG 的检索链路"))


def test_align_blocks_picks_matching_segment_in_order():
    segments = [
        SimpleNamespace(text="开场白，介绍今天的课程"),
        SimpleNamespace(text="第一段正文，讲的是 RAG 的检索链路"),
        SimpleNamespace(text="第二段正文"),
        SimpleNamespace(text="列表第一项 这是列表项的续行 不该被劈断"),
    ]
    blocks = parse_blocks(SAMPLE)
    result = align_blocks(blocks, segments)
    assert result[0] is None  # 标题不参与对齐
    assert result[1] is not None and result[1].segment_index == 1
    assert result[2] is not None and result[2].segment_index == 2
    assert result[3] is not None and result[3].segment_index == 3
    assert result[3].score >= 0.25


def test_align_blocks_returns_none_when_nothing_matches():
    blocks = parse_blocks("这是一段模型自己写的总结，原文里没有。")
    result = align_blocks(blocks, [SimpleNamespace(text="毫不相干的字幕")])
    assert result == [None]


def test_insert_image_after_paragraph_adds_blank_line_then_image():
    blocks = parse_blocks(SAMPLE)
    paragraph_index = next(block.index for block in blocks if "第二段正文" in block.text)
    updated = insert_image_after_block(SAMPLE, paragraph_index, "第二段", "shots/shot_1.jpg")
    assert "第二段正文。\n\n![第二段](shots/shot_1.jpg)" in updated
    assert len(parse_blocks(updated)) == len(blocks) + 1


def test_insert_image_after_list_item_becomes_own_block():
    """截图一律独立成块：块序号是截图与时间对齐的唯一真源。

    这里曾与上游实现相反（上游把图缩进 4 空格续进列表项，避免劈断列表）。改成独立
    块的理由：缩进续行的图在 ``parse_blocks`` 里仍属于列表项那个块，前端按块序号
    ``data-block-index`` 打标记时它和列表项共用一个序号，点列表项截到的图会挂在整段
    文字上；独立成块后每张图有自己的序号，``normalize_list_images`` 负责把旧笔记里
    缩进图的写法搬出来（幂等）。
    """
    notes = "- 第一行\n- 第二行\n\n正文"
    updated = insert_image_after_block(notes, 1, "截图", "frames/a.jpg")
    assert "    ![" not in updated
    blocks = parse_blocks(updated)
    kinds = [block.kind for block in blocks]
    assert kinds == ["list_item", "list_item", "image", "paragraph"]
    assert blocks[2].text == "![截图](frames/a.jpg)"


def test_insert_image_out_of_range_raises():
    with pytest.raises(IndexError):
        insert_image_after_block("# 只有一块", 5, "x", "y.jpg")


def test_remove_image_only_removes_matching_source():
    text = "段落\n\n![a](shots/a.jpg)\n\n![b](shots/b.jpg)\n"
    updated, removed = remove_image(text, "shots/a.jpg")
    assert removed == 1
    assert "a.jpg" not in updated
    assert "b.jpg" in updated
    assert "\n\n\n" not in updated


def test_block_hash_is_stable_and_discriminates_kind():
    first = Block(0, "paragraph", "同样的文字", 0, 1)
    second = Block(1, "paragraph", "同样的文字", 2, 3)
    other = Block(2, "quote", "同样的文字", 4, 5)
    assert block_hash(first) == block_hash(second)
    assert block_hash(first) != block_hash(other)


def test_blocks_payload_includes_alignment_fields_only_when_matched():
    segments = [SimpleNamespace(text="第一段正文，讲的是 RAG 的检索链路")]
    blocks = parse_blocks(SAMPLE)
    payload = blocks_payload(blocks, align_blocks(blocks, segments))
    matched = [entry for entry in payload if "segment_index" in entry]
    assert matched and matched[0]["index"] == 1
    assert matched[0]["score"] > 0
    assert all({"index", "kind", "hash", "text"} <= set(entry) for entry in payload)


def test_block_image_files_finds_following_images() -> None:
    markdown = "# 标题\n\n- 第一项\n    ![截图](frames/shot_1s.jpg)\n\n下一段\n\n![截图](frames/shot_2s.jpg)\n"
    blocks = parse_blocks(markdown)
    assert block_image_files(markdown, blocks[1]) == ["shot_1s.jpg"]
    assert block_image_files(markdown, blocks[3]) == ["shot_2s.jpg"]
    assert block_image_files(markdown, blocks[0]) == []


def test_parse_timestamp_accepts_single_and_range_forms():
    """笔记里的时间戳有两种写法：行内 `[00:16]` 与标题上的区间 `[00:00-00:50]`。"""
    assert parse_timestamp("作者自述……[00:16] 仓库很大") == 16.0
    assert parse_timestamp("## 快递分拣：只有牲口 [00:00-00:50]") == 0.0
    assert parse_timestamp("## 结尾 [01:02:03]") == 3723.0
    assert parse_timestamp("这一段没有时间戳") is None
    # 脚注与普通链接不能被误认成时间戳
    assert parse_timestamp("保守修正[^1] 见[文档](https://example.com)") is None


def test_align_blocks_matches_a_paragraph_to_a_window_of_segments():
    """一段话通常是三五句的改写：只跟单句比会被长度差稀释，窗口拼接才比得出来。

    这条是「全篇未对齐」的回归。真实数据（159 段 / 30 块的笔记）里单句最高只有
    0.21，按 0.25 的阈值 0 命中；窗口拼接后同样这些段落能到 0.3~0.6。
    这里不写死阈值，只钉住两件事：段落能对上、且窗口得分必须高于任何单句。
    """
    segments = [
        SimpleNamespace(text="这里边没有女人"),
        SimpleNamespace(text="也没有男人"),
        SimpleNamespace(text="在这里只有牲口"),
        SimpleNamespace(text="没人把你当人"),
        SimpleNamespace(text="外边来一车货"),
    ]
    block_text = (
        "作者一上来就给快递分拣定性：这里边没有女人，也没有男人，"
        "在这里只有牲口，没人把你当人。"
    )
    blocks = parse_blocks(block_text)
    single = max(dice_similarity(block_text, s.text) for s in segments)
    result = align_blocks(blocks, segments)
    assert result[0] is not None and result[0].segment_index == 0
    assert result[0].score > single, (
        f"窗口拼接没比单句更好：窗口 {result[0].score:.3f} vs 单句 {single:.3f}"
    )


def test_resolve_block_times_prefers_note_timestamps_then_inherits():
    """优先级：笔记自带时间戳 > 对上转写 > 沿用上一块（标题区间能兜住整节）。"""
    markdown = (
        "# 标题\n\n"
        "## 第一节 [00:10-00:40]\n\n"
        "这一节的第一段。[00:12] 细节。\n\n"
        "这一节没写时间戳的第二段，应该沿用上一处。\n\n"
        "## 第二节 [00:50-01:00]\n\n"
        "第二节正文。\n"
    )
    segments = [SimpleNamespace(text="完全无关的字幕内容", start=99.0)]
    times = resolve_block_times(parse_blocks(markdown), segments)
    assert times[0]["seconds"] is None  # 大标题没有时间戳
    assert times[1]["source"] == "note" and times[1]["seconds"] == 10.0
    assert times[2]["source"] == "note" and times[2]["seconds"] == 12.0
    assert times[3]["source"] == "inherited" and times[3]["seconds"] == 12.0
    assert times[4]["source"] == "note" and times[4]["seconds"] == 50.0


# ---- 以下为新增：按「标题时间段」定窗对齐 + 节内估时 ----


def _segments(count: int = 400, step: float = 10.0) -> list[TranscriptSegment]:
    return [
        TranscriptSegment(start=i * step, end=(i + 1) * step, text=f"第{i}段讲的是话题{i}")
        for i in range(count)
    ]


def _make_task(tmp_path: Path, notes: str, segments: list[TranscriptSegment]) -> str:
    task_id = "notes-task"
    directory = tmp_path / task_id
    directory.mkdir()
    (directory / "notes.md").write_text(notes, encoding="utf-8")
    (directory / "task.json").write_text(json.dumps({"task_id": task_id}), encoding="utf-8")
    (directory / "transcript.json").write_text(
        json.dumps({"segments": [segment.to_dict() for segment in segments]}, ensure_ascii=False),
        encoding="utf-8",
    )
    return task_id


@pytest.mark.parametrize(
    ("value", "expected"),
    [
        ("00:19", 19.0),
        ("04:42", 282.0),
        ("1:02:03", 3723.0),
        ("00:00", 0.0),
        ("", None),
        ("abc", None),
        ("1:2:3:4", None),
    ],
)
def test_parse_clock(value: str, expected: float | None) -> None:
    assert parse_clock(value) == expected


def test_block_time_range_reads_heading_stamp() -> None:
    blocks = parse_blocks("## 工具定位与下载 [04:42-06:00]\n\n正文\n")
    assert block_time_range(blocks[0]) == (282.0, 360.0)
    assert block_time_range(parse_blocks("## 纯标题\n\n正文\n")[0]) is None


def test_section_map_covers_heading_and_body() -> None:
    blocks = parse_blocks(
        "# 视频笔记\n\n## 开场 [00:00-00:20]\n\n第一行\n\n## 收尾 [03:20-03:40]\n\n第二行\n"
    )
    sections = section_map(blocks)
    assert sections[0] is None  # 第一个带时间的标题之前不归任何节
    opened = sections[2]  # 「## 开场」标题块
    assert isinstance(opened, Section)
    assert (opened.start, opened.end) == (0.0, 20.0)
    closing = sections[-1]
    assert isinstance(closing, Section)
    assert (closing.start, closing.end) == (200.0, 220.0)


def test_section_map_fills_missing_end_with_next_start() -> None:
    blocks = parse_blocks("## 一节 [01:00]\n\n正文\n\n## 二节 [02:00-02:20]\n\n正文二\n")
    sections = section_map(blocks)
    assert isinstance(sections[0], Section)
    assert sections[0].start == 60.0
    assert sections[0].end == 120.0  # 只写起点时终点取下一节起点


def test_align_blocks_uses_section_window_for_far_jump() -> None:
    # 一条概括跳到 30 分钟处：只看游标后 60 段对不上；按节定窗后应命中第 180 段
    segments = _segments()
    segments[180] = TranscriptSegment(1800.0, 1810.0, "ZEBRA 出现在这里")
    blocks = parse_blocks(
        "# 视频笔记\n\n## 开场 [00:00-00:20]\n\n第0段讲的是话题0\n\n"
        "## 远端 [30:00-30:30]\n\nZEBRA 出现在这里\n"
    )
    alignments = align_blocks(blocks, segments)
    assert alignments[2] is not None and alignments[2].segment_index == 0
    assert alignments[4] is not None and alignments[4].segment_index == 180


def test_align_blocks_without_section_ranges_keeps_lookahead() -> None:
    segments = _segments()
    segments[180] = TranscriptSegment(1800.0, 1810.0, "ZEBRA 出现在这里")
    blocks = parse_blocks("# 视频笔记\n\n第0段讲的是话题0\n\nZEBRA 出现在这里\n")
    alignments = align_blocks(blocks, segments)
    assert alignments[1] is not None and alignments[1].segment_index == 0
    assert alignments[2] is None  # 没有小节区间时仍守 lookahead，旧行为不变


def test_block_time_estimates_interpolate_inside_section() -> None:
    segments = [
        TranscriptSegment(0, 10, "第0段讲的是话题0"),
        TranscriptSegment(10, 20, "第1段讲的是话题1"),
        TranscriptSegment(20, 30, "第2段讲的是话题2"),
    ]
    blocks = parse_blocks(
        "## 一节 [00:00-00:30]\n\n第0段讲的是话题0\n\n模型自己补的一句\n\n第2段讲的是话题2\n"
    )
    alignments = align_blocks(blocks, segments)
    assert alignments[2] is None  # 中间那句对不上原话
    estimates = block_time_estimates(blocks, alignments, segments)
    assert estimates[0] == pytest.approx(0.0)
    assert estimates[1] == pytest.approx(0.0)
    assert estimates[2] == pytest.approx(10.0)  # 0s 与 20s 的中点是 10s
    assert estimates[3] == pytest.approx(20.0)


def test_block_time_estimates_stay_none_before_first_section() -> None:
    blocks = parse_blocks("# 视频笔记\n\n## 一节 [00:10-00:20]\n\n第1段讲的是话题1\n")
    segments = [TranscriptSegment(10, 20, "第1段讲的是话题1")]
    estimates = block_time_estimates(blocks, align_blocks(blocks, segments), segments)
    assert estimates[0] is None  # 第一节之前没有参考时间，交给前端旧兜底
    assert estimates[2] == pytest.approx(10.0)


def test_blocks_endpoint_exposes_section_fallback(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(main, "WORKSPACE_DIR", tmp_path)
    monkeypatch.setattr(main.semantic, "get_scorer", lambda *args, **kwargs: None)  # 测试不加载真模型
    segments = [
        TranscriptSegment(0, 10, "第0段讲的是话题0"),
        TranscriptSegment(10, 20, "第1段讲的是话题1"),
        TranscriptSegment(20, 30, "第2段讲的是话题2"),
    ]
    notes = (
        "# 视频笔记\n\n## 一节 [00:00-00:30]\n\n第0段讲的是话题0\n\n"
        "模型自己补的一句\n\n第2段讲的是话题2\n"
    )
    task_id = _make_task(tmp_path, notes, segments)
    response = TestClient(main.app).get(f"/api/task/{task_id}/blocks")
    assert response.status_code == 200
    payload = {entry["text"].strip(): entry for entry in response.json()["blocks"]}
    first = payload["第0段讲的是话题0"]
    assert first["segment_start"] == 0.0 and first["time_source"] in {"aligned", "note"}
    # 对不上原话的行也给参考时间：本节内插值（这里是 0s 与 20s 的中点 10s），
    # 标成 inherited 让前端按「参考时间」弱化显示，而不是留空按钮不可点。
    middle = payload["模型自己补的一句"]
    assert middle["segment_start"] == pytest.approx(10.0)
    assert middle["time_source"] == "inherited"
    assert middle["segment_fallback"] == pytest.approx(10.0)
    last = payload["第2段讲的是话题2"]
    assert last["segment_start"] == 20.0


def test_normalize_list_images_detaches_indented_image() -> None:
    notes = "- 给每个字编号。\n    ![截图](frames/shot_85s.jpg)\n- 下一行\n"
    updated, moved = normalize_list_images(notes)
    assert moved == 1
    assert "![截图](frames/shot_85s.jpg)" in updated.split("\n")
    kinds = [block.kind for block in parse_blocks(updated)]
    assert "image" in kinds
    # 再跑一次是幂等的
    again, moved_again = normalize_list_images(updated)
    assert moved_again == 0
    assert again == updated
